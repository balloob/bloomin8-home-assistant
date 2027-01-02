"""Data update coordinator for BLOOMIN8 E-Ink Canvas.

This coordinator manages device info snapshots WITHOUT periodic polling.
The Canvas is a battery-powered device that sleeps for hours/days — any HTTP
request resets its idle timer and prevents sleep, causing severe battery drain.

Instead of polling, we use a push-based model:
- Services (upload, show_next, clear_screen, etc.) push fresh data after actions.
- Refresh Info requests a snapshot and can wake the device.
- Entities show the last known value when the device is offline.

Callers may push fresh snapshots via async_set_updated_data() or trigger a
one-off refresh via async_request_refresh().

Data is persisted to disk so that after a Home Assistant restart, the last
known device state is immediately available (even if the device is asleep).
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .api_client import EinkCanvasApiClient, keep_awake_during_sync
from .const import DOMAIN, supports_playlist_fixes
from .playlist_timing import MAX_FRAME_TIME, clamp_durations, position_at

if TYPE_CHECKING:
    from . import EinkCanvasConfigEntry

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 2
STORAGE_KEY_PREFIX = f"{DOMAIN}.coordinator_cache"
_PLAYLIST_CACHE_TTL = 24 * 60 * 60
_PLAYLIST_CHECK_WINDOW = 90


_CACHE_FIELDS = {
    "battery", "beep_on", "board_model", "free_size", "fs_ready", "height", "idx_wake_sens",
    "image", "max_idle", "next_time", "play_duration", "play_type", "playback_estimated",
    "playlist", "screen_model", "sleep_duration", "version", "width",
}


def _playlist_paths(playlist: dict[str, Any]) -> list[str | None]:
    return [item.get("name") if isinstance(item, dict) else None for item in playlist.get("list", [])]


class EinkCanvasDeviceInfoCoordinator(DataUpdateCoordinator[dict[str, Any] | None]):
    """Coordinator that manages device info snapshots (no polling).

    Supports persistent caching: last known device data survives HA restarts.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        api_client: EinkCanvasApiClient,
        entry: EinkCanvasConfigEntry,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="BLOOMIN8 E-Ink Canvas",
            config_entry=entry,
            update_interval=None,  # No polling — push-only
            always_update=True,  # Contact status can change even when the snapshot is identical.
        )
        self._api = api_client
        self._store: Store[dict[str, Any]] = Store(
            hass,
            STORAGE_VERSION,
            f"{STORAGE_KEY_PREFIX}.{entry.entry_id}",
        )
        self._last_successful_update: datetime | None = None
        self._playlists: dict[str, dict[str, Any]] | None = None
        self._playlist_details: dict[str, dict[str, Any]] = {}
        self._playlists_last_attempt = 0.0
        self._playlists_updated_at = 0.0
        self._playlist_lock = asyncio.Lock()
        self._playlist_to_reload: str | None = None

        self._playlist_index = -1
        self._playlist_deadline = 0
        self._deadline_known = False
        self._cancel_advance: Callable[[], None] | None = None
        self._cancel_playlist_check: Callable[[], None] | None = None
        self._check_from = 0.0
        self.playlist_checks: list[dict[str, Any]] = []
        self.wake_reason: str | None = None
        self.sync_library_if_online: Callable[[], Awaitable[None]] | None = None
        self.last_contact_success = False
        self._next_wake = 0
        self._cancel_wake: Callable[[], None] | None = None

    def _schedule_wake(self, epoch: int) -> None:
        if self._shutdown_requested or (epoch == self._next_wake and self._cancel_wake):
            return
        if self._cancel_wake:
            self._cancel_wake()
            self._cancel_wake = None
        self._next_wake = 0
        if type(epoch) is not int or not dt_util.utcnow().timestamp() < epoch <= MAX_FRAME_TIME:
            return

        async def refresh_after_wake(now: datetime) -> None:
            self._cancel_wake = None
            self._next_wake = 0
            await self.async_refresh()

        # Give Wi-Fi time to reconnect after the frame's own scheduled wake.
        self._next_wake = epoch
        self._cancel_wake = async_track_point_in_utc_time(
            self.hass, refresh_after_wake, datetime.fromtimestamp(epoch, UTC) + timedelta(seconds=5)
        )

    async def async_shutdown(self) -> None:
        if self._cancel_wake:
            self._cancel_wake()
            self._cancel_wake = None
        if self._cancel_advance:
            self._cancel_advance()
            self._cancel_advance = None
        if self._cancel_playlist_check:
            self._cancel_playlist_check()
            self._cancel_playlist_check = None
        await super().async_shutdown()

    @property
    def last_successful_update(self) -> datetime | None:
        """Return the datetime of the last successful device info fetch."""
        return self._last_successful_update

    async def async_load_cached_data(self) -> None:
        """Load previously cached data from disk (call once during setup)."""
        cached = await self._store.async_load()
        if cached is not None:
            self.logger.debug("Restored cached device info from disk")
            self._schedule_wake(cached.pop("_next_pull_wake", 0))
            playlist_cache = cached.pop("_playlist_cache", {})
            self._playlists = playlist_cache.get("summaries")
            self._playlist_details = playlist_cache.get("details", {})
            for playlist in self._playlist_details.values():
                clamp_durations(playlist)
            self._playlists_last_attempt = playlist_cache.get("last_attempt", 0.0)
            self._playlists_updated_at = playlist_cache.get("updated_at", 0.0)
            # Extract and restore the timestamp if present.
            if "_last_update_iso" in cached:
                try:
                    self._last_successful_update = dt_util.parse_datetime(
                        cached.pop("_last_update_iso")
                    )
                except (ValueError, TypeError):
                    pass
            # Restoring playback must preserve the last frame contact time.
            self._playlist_to_reload = cached.pop("_playlist_to_reload", None)
            self.playlist_checks = cached.pop("_playlist_checks", [])
            self.wake_reason = cached.pop("_wake_reason", None)
            self._playlist_index = cached.pop("_playlist_index", -1)
            self._playlist_deadline = cached.pop("_playlist_deadline", 0)
            self._deadline_known = cached.pop("_deadline_known", False)
            trimmed = cached.keys() - _CACHE_FIELDS
            for field in trimmed:
                del cached[field]
            self._track_playlist(cached, restore=True)
            super().async_set_updated_data(cached)
            if self._playlist_deadline or trimmed:
                self._store.async_delay_save(self._cache_contents, 1)

    def _cache_contents(self) -> dict[str, Any]:
        cached = {
            **{key: value for key, value in (self.data or {}).items() if key in _CACHE_FIELDS},
            "_next_pull_wake": self._next_wake,
            "_playlist_to_reload": self._playlist_to_reload,
            "_playlist_checks": self.playlist_checks,
            "_wake_reason": self.wake_reason,
            "_playlist_index": self._playlist_index,
            "_playlist_deadline": self._playlist_deadline,
            "_deadline_known": self._deadline_known,
            "_playlist_cache": {
                "summaries": self._playlists,
                "details": self._playlist_details,
                "updated_at": self._playlists_updated_at,
                "last_attempt": self._playlists_last_attempt,
            },
        }
        if self._last_successful_update is not None:
            cached["_last_update_iso"] = self._last_successful_update.isoformat()
        return cached

    async def async_list_playlists(
        self, *, use_cache: bool = False, wake: bool = True
    ) -> list[dict[str, Any]] | None:
        async with self._playlist_lock:
            if use_cache and self._playlists is not None:
                return list(self._playlists.values())
            playlists = await self._api.get_playlists(wake=wake)
            if playlists is None:
                return None
            previous = self._playlists
            self._playlists = {playlist["name"]: playlist for playlist in playlists}
            # Keep image order for playlists whose modification time did not change.
            self._playlist_details = {
                name: detail
                for name, detail in self._playlist_details.items()
                if name in self._playlists
                and (
                    previous is None
                    or (
                        self._playlists[name].get("time") is not None
                        and self._playlists[name] == previous.get(name)
                    )
                )
            }
            if (self.data or {}).get("playlist") not in self._playlist_details:
                self._stop_playlist_clock()
            self._playlists_updated_at = time.time()
            self._store.async_delay_save(self._cache_contents, 1)
            return playlists

    @property
    def playlists_cached(self) -> bool:
        return self._playlists is not None and all(
            name in self._playlist_details or summary.get("unreadable")
            for name, summary in self._playlists.items()
        )

    def cached_playlists(self) -> list[dict[str, Any]]:
        cached = self._playlists or {}
        return [
            *cached.values(),
            *({"name": name} for name in self._playlist_details if name not in cached),
        ]

    def cached_playlist(self, name: str | None) -> dict[str, Any] | None:
        return self._playlist_details.get(name) if name else None

    async def async_refresh_playlists(self) -> None:
        async with self._playlist_lock:
            playlists = await self._api.get_playlists(wake=False)
            if playlists is None:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="list_playlists")
            details = {}
            summaries = {item["name"]: dict(item) for item in playlists}
            async with keep_awake_during_sync(self._api):
                for item in playlists:
                    name = item["name"]
                    definition = await self._api.get_playlist(name, wake=False)
                    if definition is None:
                        summaries[name]["unreadable"] = True
                        _LOGGER.warning("Frame lists playlist %s but could not return its contents", name)
                        definition = self.cached_playlist(name)
                    if definition is not None:
                        details[name] = definition
            self._playlists = summaries
            active = (self.data or {}).get("playlist")
            changed = self.cached_playlist(active) != details.get(active)
            self._playlist_details = details
            if changed:
                self._restart_playlist_clock(active)
            self._playlists_updated_at = time.time()
            self._store.async_delay_save(self._cache_contents, 1)

    async def async_get_playlist(
        self, name: str, *, use_cache: bool = False
    ) -> dict[str, Any] | None:
        async with self._playlist_lock:
            if use_cache and name in self._playlist_details:
                return self._playlist_details[name]
            playlist = await self._api.get_playlist(name)
            if playlist is not None:
                changed = self.cached_playlist(name) != playlist
                self._playlist_details[name] = playlist
                if changed:
                    self._restart_playlist_clock(name)
                self._store.async_delay_save(self._cache_contents, 1)
            return playlist

    def _invalid_playlist_spacing(self, name: str) -> bool:
        if supports_playlist_fixes(self.data):
            return name.strip() != name or not name.isprintable()
        return any(char.isspace() for char in name)

    async def async_put_playlist(self, playlist: dict[str, Any]) -> bool:
        name = playlist["name"]
        async with self._playlist_lock:
            # Older clients send an upsert without identifying the original playlist.
            if self._invalid_playlist_spacing(name):
                summaries = await self._api.get_playlists()
                if summaries is None:
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="list_playlists")
                if not any(item["name"] == name for item in summaries):
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="playlist_name_spaces")
            return await self._async_write_playlist(playlist)

    async def async_save_playlist(self, playlist: dict[str, Any], *, original_name: str | None) -> bool:
        name = playlist["name"]
        if name != original_name and self._invalid_playlist_spacing(name):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="playlist_name_spaces")
        async with self._playlist_lock:
            if original_name == name:
                if self.cached_playlist(name) is None:
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="load_playlist")
                return await self._async_write_playlist(playlist)
            summaries = await self._api.get_playlists()
            if summaries is None:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="list_playlists")
            names = {item["name"] for item in summaries}
            if original_name is not None and original_name not in names:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="load_playlist")
            if any(existing.casefold() == name.casefold() for existing in names if existing != original_name):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="playlist_name_taken")
            if original_name is None:
                return await self._async_write_playlist(playlist)

            # The frame keys playlists by name. Confirm the new entry before deleting the source.
            if not await self._async_put_or_verify(playlist):
                return False
            summaries = await self._api.get_playlists(wake=False)
            if summaries is None or not any(item["name"] == name for item in summaries):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="verify_playlist_rename")
            self._cache_written_playlist(playlist)
            if any(item["name"] == original_name for item in summaries) and not await self._api.delete_playlist(original_name):
                # The DELETE response can be lost after the frame applies it.
                summaries = await self._api.get_playlists(wake=False)
                if summaries is None or any(item["name"] == original_name for item in summaries):
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="finish_playlist_rename")
            self._forget_playlist(original_name)
            if (self.data or {}).get("playlist") == original_name:
                await self._publish_playback(None, None)
            return True

    async def _async_put_or_verify(self, playlist: dict[str, Any]) -> bool:
        if await self._api.put_playlist(playlist):
            return True
        saved = await self._api.get_playlist(playlist["name"], wake=False)
        return saved is not None and all(saved.get(key) == value for key, value in playlist.items())

    async def _async_write_playlist(self, playlist: dict[str, Any]) -> bool:
        if not await self._async_put_or_verify(playlist):
            return False
        self._cache_written_playlist(playlist)
        return True

    def _cache_written_playlist(self, playlist: dict[str, Any]) -> None:
        name = playlist["name"]
        if self._playlists is not None:
            self._playlists[name] = {"name": name}
        info = self.data or {}
        if (
            info.get("play_type") in (2, "2") and info.get("playlist") == name
            and not supports_playlist_fixes(info)
            and _playlist_paths(self.cached_playlist(name) or {}) != _playlist_paths(playlist)
        ):
            # The frame can keep using its in-memory order after it saves the edited list.
            self._playlist_to_reload = name
        self._playlist_details[name] = playlist
        self._restart_playlist_clock(name)
        self._store.async_delay_save(self._cache_contents, 1)

    async def async_add_photo_to_playlist(self, name: str, path: str, at: str | None) -> bool:
        async with self._playlist_lock:
            playlist = self.cached_playlist(name)
            if playlist is None:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="load_playlist")
            items = playlist["list"]
            if not all(isinstance(item, dict) for item in items):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_playlist")
            if any(item.get("name") == path for item in items):
                return False
            item: dict[str, Any]
            if playlist.get("type", "duration") == "time":
                if not at:
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="choose_time")
                item = {"name": path, "time": at}
            else:
                durations = {row.get("duration") for row in items}
                duration = durations.pop() if len(durations) == 1 else None
                item = {"name": path, "duration": duration if isinstance(duration, int) else 3 * 3600}
            if not await self._async_write_playlist({**playlist, "name": name, "list": [*items, item]}):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="save_playlist")
            return True

    async def async_remove_photo_from_playlist(self, name: str, index: int, path: str) -> None:
        async with self._playlist_lock:
            playlist = self.cached_playlist(name)
            if playlist is None:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="load_playlist")
            items = playlist["list"]
            if not (0 <= index < len(items) and isinstance(items[index], dict) and items[index].get("name") == path):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="playlist_changed")
            if not await self._async_write_playlist({**playlist, "name": name, "list": items[:index] + items[index + 1:]}):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="save_playlist")

    def _restart_playlist_clock(self, name: str | None) -> None:
        if self.data and self.data.get("playlist") == name:
            self._stop_playlist_clock()
            self._track_playlist(self.data)

    def _stop_playlist_clock(self) -> None:
        if self._cancel_advance:
            self._cancel_advance()
            self._cancel_advance = None
        if self._cancel_playlist_check:
            self._cancel_playlist_check()
            self._cancel_playlist_check = None
        self._check_from = 0.0
        self._playlist_index = -1
        self._playlist_deadline = 0
        self._deadline_known = False

    def _track_playlist(self, info: dict[str, Any], *, index: int | None = None, restore: bool = False) -> None:
        old_index, deadline = self._playlist_index, self._playlist_deadline
        if type(deadline) is not int or not 0 <= deadline <= MAX_FRAME_TIME:
            deadline = 0
        known = self._deadline_known and bool(deadline)
        self._stop_playlist_clock()
        if self._shutdown_requested or info.get("play_type") not in (2, "2"):
            return
        name = info.get("playlist")
        if supports_playlist_fixes(info):
            self._playlist_to_reload = None
        if self._playlist_to_reload and name == self._playlist_to_reload:
            return
        playlist = self.cached_playlist(name) or {}
        items = playlist.get("list", [])
        paths = _playlist_paths(playlist)
        path = info.get("image")
        now = int(time.time())
        reported = info.get("next_time")
        idle = info.get("max_idle")
        # Frequent HTTP reads would keep the frame awake through short intervals.
        last_check = self.playlist_checks[-1]["checked"] if self.playlist_checks else 0
        if (
            supports_playlist_fixes(info)
            and type(reported) is int and 0 < reported <= MAX_FRAME_TIME
            and (now < reported or (restore and now < reported + _PLAYLIST_CHECK_WINDOW))
            and reported - last_check > max(60, idle if isinstance(idle, int) else 0)
        ):
            # The frame knows its next change even if the local playlist is incomplete.
            self._playlist_deadline = reported
            self._deadline_known = True
            if index is not None:
                self._playlist_index = index
            elif path and paths.count(path) == 1:
                self._playlist_index = paths.index(path)
            self._schedule_playlist_check(datetime.fromtimestamp(reported, UTC), source="frame")
            return
        if not path or path not in paths:
            return
        if index is None:
            same_playlist = restore or (self.data or {}).get("playlist") == name
            if same_playlist and type(old_index) is int and 0 <= old_index < len(paths) and paths[old_index] == path:
                index = old_index
            else:
                if paths.count(path) != 1:
                    return
                index = paths.index(path)
                deadline = 0
                known = False
        else:
            deadline = 0
            known = True
        if (not restore or not deadline) and type(reported) is int and now < reported <= MAX_FRAME_TIME:
            deadline = reported
            known = True
        elif not deadline or (not restore and deadline <= now):
            if deadline:
                known = False
            duration = items[index].get("duration")
            deadline = now + duration if type(duration) is int and duration > 0 else 0
        position = position_at(playlist, index, deadline, now)
        if position is None:
            return
        item_index, next_deadline = position
        next_deadline = min(next_deadline, MAX_FRAME_TIME)
        try:
            scheduled = datetime.fromtimestamp(next_deadline, UTC)
        except (ValueError, OSError, OverflowError):
            return
        self._playlist_index, self._playlist_deadline = item_index, next_deadline
        self._deadline_known = known
        if deadline and now >= deadline:
            item = items[self._playlist_index]
            info.update(image=item["name"], play_duration=item.get("duration"), playback_estimated=True)
        self._cancel_advance = async_track_point_in_utc_time(
            self.hass, self._advance_playlist_clock, scheduled
        )

    @callback
    def _advance_playlist_clock(self, now: datetime, *, checked: bool = False) -> None:
        self._cancel_advance = None
        info = dict(self.data or {})
        self._track_playlist(info, restore=True)
        # A local timer does not establish contact with the frame.
        super().async_set_updated_data(info)
        self._store.async_delay_save(self._cache_contents, 1)
        # Repeated HTTP reads can keep the frame awake through short photo intervals.
        idle = info.get("max_idle")
        if not checked and self._playlist_deadline - now.timestamp() > max(60, idle if isinstance(idle, int) else 0) + 5:
            self._schedule_playlist_check(now, source="estimate")

    @callback
    def async_frame_woke(self) -> None:
        """Account for the frame restarting its duration timer when it wakes."""
        self.wake_reason = "home_assistant"
        if self._shutdown_requested or not self.data or self.data.get("play_type") not in (2, "2"):
            return
        self._restart_playlist_clock(self.data.get("playlist"))
        self._store.async_delay_save(self._cache_contents, 1)
        self._schedule_playlist_check(dt_util.utcnow(), source="wake")

    @callback
    def async_frame_joined_wifi(self) -> None:
        """Follow a wake that Home Assistant did not expect."""
        if self._shutdown_requested or not self.data:
            return
        if 0 <= time.time() - self._check_from < _PLAYLIST_CHECK_WINDOW:
            # The scheduled check is already looking for the frame.
            return
        index = self._playlist_index
        self._stop_playlist_clock()
        if self.data.get("play_type") in (2, "2"):
            # Every wake restarts the frame's timer, so its last report is out of date.
            # Keep the snapshot object: reads in progress compare it to detect newer data.
            self.data["next_time"] = 0
            self._track_playlist(self.data, index=index if index >= 0 else None)
        self.wake_reason = None
        self._store.async_delay_save(self._cache_contents, 1)
        self._schedule_playlist_check(dt_util.utcnow(), source="dhcp")

    def _schedule_playlist_check(
        self, when: datetime, *, source: Literal["frame", "estimate", "wake", "dhcp"]
    ) -> None:
        async def check_photo(_now: datetime) -> None:
            if source == "frame":
                self._cancel_advance = None
            else:
                self._cancel_playlist_check = None
            previous = self.data
            if self._shutdown_requested or not previous or (source != "frame" and self._playlist_lock.locked()):
                return

            # Playlist wakes can drift later each cycle. TCP probes leave the idle timer alone.
            online = source in ("wake", "dhcp")
            deadline = when.timestamp() + _PLAYLIST_CHECK_WINDOW
            while not online and (started := time.time()) < deadline:
                if self._shutdown_requested or previous is not self.data:
                    return
                online = await self._api.async_is_reachable(
                    timeout_seconds=min(3, math.ceil(deadline - started))
                )
                if online:
                    # The frame can accept connections before it advances the playlist.
                    await asyncio.sleep(15)
                else:
                    await asyncio.sleep(max(0, min(started + 3, deadline) - time.time()))

            async with self._playlist_lock:
                if self._shutdown_requested or previous is not self.data:
                    return
                info = await self._api.get_device_info(wake=False) if online else None
                if self._shutdown_requested or previous is not self.data:
                    return
                checked = int(time.time())
                if source != "wake":
                    check: dict[str, Any] = {
                        "scheduled": int(when.timestamp()), "checked": checked,
                        "source": source,
                        "result": "confirmed" if info else "read_failed" if online else "offline",
                    }
                    if info:
                        same = info.get("image") == previous.get("image")
                        if source == "estimate":
                            check["estimate_correct"] = same
                        else:
                            check["photo_changed"] = not same
                    self.playlist_checks = [*self.playlist_checks[-9:], check]
                    _LOGGER.debug("Scheduled playlist check: %s", check)
                    self._store.async_delay_save(self._cache_contents, 1)
                if not info:
                    self.last_contact_success = False
                    if source == "frame":
                        self._advance_playlist_clock(datetime.fromtimestamp(checked, UTC), checked=True)
                    return
                self._track_playlist(info)
                self.async_set_updated_data(info)
            self.wake_reason = await self._api.async_wake_reason()
            if source != "wake":
                check["wake_reason"] = self.wake_reason
            self.async_update_listeners()
            if source != "wake" and self.sync_library_if_online and self._claim_daily_refresh():
                await self.sync_library_if_online()

        if source in ("frame", "estimate"):
            self._check_from = when.timestamp()
        delay = 15 if source == "dhcp" else 5
        cancel = async_track_point_in_utc_time(self.hass, check_photo, when + timedelta(seconds=delay))
        if source == "frame":
            self._cancel_advance = cancel
        else:
            self._cancel_playlist_check = cancel

    async def _publish_playback(self, name: str | None, index: int | None) -> None:
        items = (self.cached_playlist(name) or {}).get("list", [])
        item = items[index] if index is not None and 0 <= index < len(items) else None
        native = supports_playlist_fixes(self.data)
        if native or not isinstance(item, dict) or not item.get("name"):
            if info := await self._api.get_device_info(wake=False):
                self._stop_playlist_clock()
                confirmed = isinstance(item, dict) and info.get("playlist") == name and info.get("image") == item.get("name")
                self._track_playlist(info, index=index if confirmed else None)
                self.async_set_updated_data(info)
                return
        if isinstance(item, dict) and item.get("name"):
            info = {
                **(self.data or {}),
                "play_type": 2,
                "playlist": name,
                "image": item["name"],
                "play_duration": item.get("duration"),
                "next_time": 0,
            }
            if native:
                info["playback_estimated"] = True
            else:
                info.pop("playback_estimated", None)
            self._track_playlist(info, index=index)
            self.async_set_updated_data(info)
        else:
            self._stop_playlist_clock()
            self._store.async_delay_save(self._cache_contents, 1)

    async def async_start_playlist(self, name: str) -> bool:
        async with self._playlist_lock:
            if not await self._api.show_playlist(name):
                return False
            self._playlist_to_reload = None
            await self._publish_playback(name, 0)
            return True

    async def async_next_photo(self) -> bool:
        async with self._playlist_lock:
            if self._playlist_to_reload:
                # A timer may have changed the displayed photo since the edit.
                current = await self._api.get_device_info(wake=True)
                if not current:
                    return False
                self.async_set_updated_data(current)
                if (edited := self._playlist_to_reload) is not None:
                    paths = await self._async_playback_paths(edited, wake=False)
                    path = current.get("image")
                    target = (paths.index(path) + 1) % len(paths) if path in paths else 0
                    if not paths or not (target_path := paths[target]):
                        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_playlist")
                    await self._async_play_from_position(edited, target, target_path)
                    return True
            if not await self._api.show_next():
                return False
            info = self.data or {}
            name = info.get("playlist")
            playlist = self.cached_playlist(name) or {}
            items = playlist.get("list", [])
            index = None
            if (
                self._deadline_known
                and not info.get("playback_estimated")
                and self._playlist_deadline > time.time()
                and playlist.get("type", "duration") == "duration"
                and 0 <= self._playlist_index < len(items)
                and isinstance(item := items[self._playlist_index], dict)
                and item.get("name") == info.get("image")
            ):
                index = (self._playlist_index + 1) % len(items)
            await self._publish_playback(name, index)
            return True

    async def _async_playback_paths(self, name: str, *, wake: bool) -> list[str | None]:
        playlist = self.cached_playlist(name)
        if playlist is None:
            playlist = await self._api.get_playlist(name, wake=wake)
            if playlist is None:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="read_playlist_failed")
            self._playlist_details[name] = playlist
        return _playlist_paths(playlist)

    async def async_play_from_photo(self, name: str, index: int, path: str) -> None:
        async with self._playlist_lock:
            paths = await self._async_playback_paths(name, wake=True)
            if not 0 <= index < len(paths) or paths[index] != path:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="playlist_changed")

            await self._async_play_from_position(name, index, path)

    async def _async_play_from_position(self, name: str, index: int, path: str) -> None:
        # A path alone cannot select a later occurrence of the same photo.
        paths = _playlist_paths(self.cached_playlist(name) or {})
        if supports_playlist_fixes(self.data) and path not in paths[:index]:
            position = index
            accepted = await self._api.show_playlist(name, image=path)
        else:
            position = 0
            accepted = await self._api.show_playlist(name)
            while accepted and position < index:
                position += 1
                accepted = await self._api.show_next()

        info = await self._api.get_device_info(wake=False)
        if info:
            self._stop_playlist_clock()
            confirmed = accepted and info.get("playlist") == name and info.get("image") == path
            if confirmed:
                self._playlist_to_reload = None
            self._track_playlist(info, index=index if confirmed else None)
            self.async_set_updated_data(info)
        else:
            self._stop_playlist_clock()
            self._store.async_delay_save(self._cache_contents, 1)
        if not accepted:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="play_position",
                translation_placeholders={"position": str(position + 1)},
            )
        if (
            not info
            or info.get("play_type") not in (2, "2")
            or info.get("playlist") != name
            or info.get("image") != path
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="confirm_position",
                translation_placeholders={"position": str(index + 1)},
            )

    async def async_delete_playlist(self, name: str) -> bool:
        async with self._playlist_lock:
            if not await self._api.delete_playlist(name):
                summaries = await self._api.get_playlists(wake=False)
                if summaries is None:
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="unconfirmed_playlist_delete")
                if any(item["name"].casefold() == name.casefold() for item in summaries):
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="playlist_still_listed",
                        translation_placeholders={"name": name},
                    )
            self._forget_playlist(name)
            return True

    def _forget_playlist(self, name: str) -> None:
        if self._playlists is not None:
            self._playlists.pop(name, None)
        self._playlist_details.pop(name, None)
        if self._playlist_to_reload == name:
            self._playlist_to_reload = None
        self._restart_playlist_clock(name)
        self._store.async_delay_save(self._cache_contents, 1)

    def async_set_updated_data(self, data: dict[str, Any] | None) -> None:
        self.last_contact_success = data is not None
        if data is not None:
            self._last_successful_update = dt_util.utcnow()
            if (
                data.get("playlist") != self._playlist_to_reload
                or data.get("play_type") not in (2, "2")
                or supports_playlist_fixes(data)
            ):
                self._playlist_to_reload = None
        super().async_set_updated_data(data)
        self._store.async_delay_save(self._cache_contents, 1)

    def _claim_daily_refresh(self) -> bool:
        now = time.time()
        if now - max(self._playlists_last_attempt, self._playlists_updated_at) < _PLAYLIST_CACHE_TTL:
            return False
        self._playlists_last_attempt = now
        self._store.async_delay_save(self._cache_contents, 1)
        return True

    async def _read_frame(self, *, wake: bool, refresh_playlists: bool = True) -> dict[str, Any] | None:
        previous = self.data
        data = await self._api.get_device_info(wake=wake)
        self.last_contact_success = data is not None
        if data is not None:
            self._last_successful_update = dt_util.utcnow()
            when = await self._api.get_next_pull_wake()
            if when is not None:
                self._schedule_wake(when)
            if refresh_playlists and not self._playlist_lock.locked() and self._claim_daily_refresh():
                if self.playlists_cached:
                    try:
                        await self.async_refresh_playlists()
                    except HomeAssistantError as err:
                        self.logger.debug("Could not refresh cached playlists: %s", err)
                else:
                    await self.async_list_playlists(wake=False)
            # A command or playlist tick may have published a newer photo during the read.
            if self.data is not previous:
                return self.data
            self._track_playlist(data)
        return data

    async def async_refresh_frame(self, *, refresh_playlists: bool = True) -> dict[str, Any] | None:
        """Fetch and publish a user-requested snapshot, waking the frame if needed."""
        data = await self._read_frame(wake=True, refresh_playlists=refresh_playlists)
        if data is not None:
            self.async_set_updated_data(data)
        else:
            self.async_update_listeners()
        return data

    async def _async_update_data(self) -> dict[str, Any] | None:
        data = await self._read_frame(wake=False)
        if data is None:
            return self.data
        self._store.async_delay_save(self._cache_contents, 1)
        return data
