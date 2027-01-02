"""API Client for BLOOMIN8 E-Ink Canvas.

This client implements the official Bloomin8 E-Ink Canvas API as documented in openapi.yaml.
The device returns some responses with incorrect content-types (e.g., text/json, text/javascript
instead of application/json), so we handle JSON parsing manually where needed.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
import zlib
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .playlist_timing import clamp_durations
from .media_input import MAX_IMAGE_BYTES, MAX_RESPONSE_BYTES, read_bounded
from .ble_wake import async_ble_wake

from .const import (
    DOMAIN,
    MAX_RIPPLE_BYTES,
    RIPPLE_NAME,
    WAKE_REASONS,
    normalize_bt_mac,
    firmware_version,
    is_private_frame_ip,
    is_path_segment,
    ENDPOINT_SHOW,
    ENDPOINT_SHOW_NEXT,
    ENDPOINT_SLEEP,
    ENDPOINT_REBOOT,
    ENDPOINT_CLEAR_SCREEN,
    ENDPOINT_SETTINGS,
    ENDPOINT_WHISTLE,
    ENDPOINT_DEVICE_INFO,
    ENDPOINT_UPLOAD,
    ENDPOINT_UPLOAD_MULTI,
    ENDPOINT_DATA_UPLOAD,
    ENDPOINT_DELETE_IMAGE,
    ENDPOINT_GALLERY,
    ENDPOINT_PLAYLIST,
    ENDPOINT_PLAYLIST_LIST,
    ENDPOINT_STATUS,
)

_LOGGER = logging.getLogger(__name__)


# Auto-wake tuning:
# - Cooldown avoids repeated BLE connects in tight loops.
# - A small post-wake settle delay prevents an immediate HTTP probe while the
#   device is still bringing up Wi-Fi.
# Keep these values conservative to avoid battery drain.
_BLE_AUTO_WAKE_COOLDOWN_SECONDS = 5
_BLE_POST_WAKE_SETTLE_SECONDS = 0.5
_HTTP_ONLINE_POLL_INTERVAL_SECONDS = 1.0
_LOG_FILENAME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\.log")
_LOG_WAKE = re.compile(r"^\[([^\]]+)\].* event=wake reason=(\w+)", re.M)
_DEFAULT_RIPPLE_URL = "https://einkshot-349134901638.us-central1.run.app/ripples/default"
_RIPPLE_HASHES = {
    "/bloomin8-release.appspot.com/ripples/EL285TW2/ripple_logo_1.0.0.bin.gz":
        "f04464b4c87f3fa6255fc59092dabac2c5f068194ea0ce0c4c3f10fee3155bf0",
    "/bloomin8-release.appspot.com/ripples/EL100UF1/Logo_Ripple_1.0.0.bin":
        "505ef6b4d4d46f5e5e7a03922f27dd2f089d3907a52e6258b5096d9b0d7ace2f",
}


@asynccontextmanager
async def keep_awake_during_sync(api: EinkCanvasApiClient) -> AsyncIterator[None]:
    task = asyncio.create_task(api.async_keep_alive_for_sync())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


class EinkCanvasApiClient:
    """API client for BLOOMIN8 E-Ink Canvas device."""

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        *,
        session: aiohttp.ClientSession | None = None,
        mac_address: str | None = None,
        on_ble_connected: Callable[[str], None] | None = None,
        on_host_changed: Callable[[str], None] | None = None,
        ble_wake_wait_seconds: int = 10,
        http_online_timeout_seconds: int = 30,
    ) -> None:
        """Initialize the API client."""
        self._hass = hass
        self._host = host
        self._ripple_lock = asyncio.Lock()
        self._session = session if session is not None else async_get_clientsession(hass)

        self.on_woke: Callable[[], None] | None = None
        self._on_host_changed = on_host_changed
        self._on_ble_connected = on_ble_connected
        self._mac_address = (mac_address or "").strip()
        self._ble_wake_wait_seconds = int(ble_wake_wait_seconds)
        self._http_online_timeout_seconds = int(http_online_timeout_seconds)

        # Prevent multiple concurrent wake attempts.
        self._ble_wake_lock = asyncio.Lock()
        # Rate limit: avoid spamming BLE wake on repeated calls.
        self._last_ble_wake_attempt = 0.0
        self.max_idle_seconds = 10
        self.supports_gallery_spaces = False
        self._last_idle_reset: float | None = None
        self._keepalive_lock = asyncio.Lock()

        # Some device firmwares send invalid HTTP response headers (e.g., duplicate
        # Content-Length) on /upload responses. Once detected, we switch to a lenient
        # raw-socket implementation for subsequent uploads.
        self._upload_requires_lenient_http = False

        # Track last-known request health per endpoint to avoid log spam during polling.
        # Keyed by a short identifier like "GET /deviceInfo".
        self._request_last_ok: dict[str, bool] = {}

    def use_host(self, host: str) -> None:
        """Reach the frame at an address that was checked to be this frame."""
        self._host = host
        if self._on_host_changed is not None:
            self._on_host_changed(host)

    def _request_key(self, method: str, endpoint: str) -> str:
        return f"{method.upper()} {endpoint}"

    def _resolve_wake_policy(self, wake: bool | None) -> tuple[bool, bool]:
        """Return whether to try HTTP directly and whether to wake an offline frame."""
        do_ble_wake = bool(self._mac_address) and wake is not False
        attempt_http_anyway = bool(wake is True)
        return attempt_http_anyway, do_ble_wake

    def _sanitize_gallery(self, gallery: str) -> str:
        """Make gallery names safe for the device API."""
        g = (gallery or "").strip()
        if not g:
            return "default"
        if self.supports_gallery_spaces and is_path_segment(g):
            return g
        g = re.sub(r"\s+", "_", g)
        g = re.sub(r"[^A-Za-z0-9._-]", "_", g)
        g = re.sub(r"_+", "_", g).strip("._-")
        return g or "default"

    @staticmethod
    def _sanitize_filename(filename: str) -> str:
        """Make filenames safe for the device API.

        The device firmware appears to reject filenames with spaces and certain
        characters. We also default to .jpg because we always upload JPEG bytes.
        """
        name = (filename or "").strip()
        name = name.replace("/", "_").replace("\\", "_")
        name = re.sub(r"\s+", "_", name)
        name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
        name = re.sub(r"_+", "_", name).strip("._-")

        if not name:
            name = f"ha_{int(time.time() * 1000)}"

        # Enforce a JPEG extension (we upload JPEG bytes).
        lower = name.lower()
        if lower.endswith(".jpeg"):
            name = name[:-5] + ".jpg"
        elif not lower.endswith(".jpg"):
            # Strip any other extension and replace with .jpg
            if "." in name:
                name = name.rsplit(".", 1)[0]
            name = f"{name}.jpg"

        # Best-effort limit (some firmwares are picky).
        if len(name) > 80:
            stem, ext = name.rsplit(".", 1)
            name = f"{stem[:75]}.{ext}"
        return name

    def _log_request_state_change(
        self,
        key: str,
        *,
        ok: bool,
        fail_level: int,
        fail_message: str,
        recover_level: int = logging.INFO,
        recover_message: str | None = None,
    ) -> None:
        """Log only when a request transitions between success and failure.

        - First failure (ok->fail): log at fail_level.
        - Continued failure (fail->fail): no log.
        - Recovery (fail->ok): log once at recover_level.
        """
        prev_ok = self._request_last_ok.get(key, True)
        self._request_last_ok[key] = ok

        if not ok and prev_ok:
            _LOGGER.log(fail_level, "%s", fail_message)
        elif ok and not prev_ok and recover_message:
            _LOGGER.log(recover_level, "%s", recover_message)

    async def async_is_reachable(self, timeout_seconds: int = 3) -> bool:
        """Quickly check if device is reachable without sending an HTTP request.

        Why not HTTP?
        The Canvas firmware uses HTTP traffic to reset its idle timer. Even a small
        "ping" request (like GET /state) can keep the device awake and defeat
        max_idle. For battery devices we therefore probe reachability via a short
        TCP connect only.

        We treat a successful TCP connect as "reachable".
        """
        try:
            timeout_seconds = max(1, int(timeout_seconds))
        except (TypeError, ValueError):
            timeout_seconds = 3

        try:
            async with asyncio.timeout(timeout_seconds):
                reader, writer = await asyncio.open_connection(self._host, 80)
                try:
                    # No data is sent. We only care that the TCP handshake succeeded.
                    return True
                finally:
                    writer.close()
                    try:
                        await writer.wait_closed()
                    except Exception:  # noqa: BLE001 - best-effort close
                        pass
        except Exception:
            return False

    async def get_image_bytes(
        self,
        image_path: str,
        *,
        wake: bool | None = None,
        check_reachable: bool = True,
        timeout: int = 10,
    ) -> bytes | None:
        """Fetch raw image bytes from the device.

        This is used by the media_player proxy implementation to avoid handing
        out direct device URLs to clients.

        Important behavior:
        - By default (wake=False) this will NOT wake the device via BLE.
        - If the device is asleep/offline, returns None without error spam.
        - Only accepts absolute device paths (must start with "/") to avoid SSRF.
        """
        if not image_path or not isinstance(image_path, str):
            return None
        if not image_path.startswith("/"):
            _LOGGER.debug("Invalid frame image path")
            return None

        attempt_http_anyway, do_ble_wake = self._resolve_wake_policy(wake)
        if do_ble_wake:
            await self.async_ensure_awake(force_ble=False)
        elif check_reachable and not attempt_http_anyway:
            if not await self.async_is_reachable():
                return None

        url = f"http://{self._host}{image_path}"
        try:
            async with asyncio.timeout(timeout):
                async with self._session.get(url, allow_redirects=False, auto_decompress=False) as response:
                    if response.status == 200:
                        return await read_bounded(response, MAX_IMAGE_BYTES)

                    return None
        except Exception as err:
            _LOGGER.debug("Frame image unavailable: %s", type(err).__name__)
            return None

    async def async_ensure_awake(self, *, force_ble: bool = False, keep_alive: bool = False) -> bool:
        """Return whether Wi-Fi is reachable after a possible Bluetooth wake."""
        log_prefix = "BLE wake" if force_ble else "BLE auto-wake"
        if await self.async_is_reachable():
            return await self.whistle() if keep_alive else True
        if not self._mac_address:
            return False

        now = time.monotonic()
        # Cooldown by default; explicit forced wakes bypass the cooldown.
        if not force_ble:
            if (now - self._last_ble_wake_attempt) < _BLE_AUTO_WAKE_COOLDOWN_SECONDS:
                _LOGGER.debug(
                        "%s skipped due to cooldown (host=%s, mac=%s, cooldown_remaining=%.1fs)",
                        log_prefix,
                        self._host,
                        self._mac_address,
                        _BLE_AUTO_WAKE_COOLDOWN_SECONDS - (now - self._last_ble_wake_attempt),
                    )
                return False

        async with self._ble_wake_lock:
            # Another task may have woken it while we waited for the lock.
            if await self.async_is_reachable():
                return await self.whistle() if keep_alive else True

            now = time.monotonic()
            if not force_ble:
                if (now - self._last_ble_wake_attempt) < _BLE_AUTO_WAKE_COOLDOWN_SECONDS:
                    _LOGGER.debug(
                            "%s skipped due to cooldown after lock wait (host=%s, mac=%s, cooldown_remaining=%.1fs)",
                            log_prefix,
                        self._host,
                        self._mac_address,
                        _BLE_AUTO_WAKE_COOLDOWN_SECONDS - (now - self._last_ble_wake_attempt),
                    )
                    return False
            self._last_ble_wake_attempt = now

            if force_ble:
                _LOGGER.debug("Waking device via BLE (forced): %s", self._mac_address)
            else:
                _LOGGER.debug("Auto-waking device via BLE: %s", self._mac_address)

            result = await async_ble_wake(
                self._hass, self._mac_address, read_ip=True, on_connected=self._on_ble_connected
            )
            if result.ok:
                self._last_idle_reset = now
            candidate = result.ip_address if result.ok and result.ip_address != self._host else None
            if candidate and not is_private_frame_ip(candidate):
                return False
            if not result.attempted:
                _LOGGER.debug(
                    "%s skipped: %s",
                    log_prefix,
                    result.error or "BLE wake not possible",
                )
                return False

            if result.attempted and not result.ok:
                _LOGGER.warning(
                    "%s failed for %s: %s",
                    log_prefix,
                    self._mac_address,
                    result.error or "unknown error",
                )

            # Small settle delay to avoid probing HTTP while Wi‑Fi is still coming up.
            if result.attempted:
                if self._ble_wake_wait_seconds <= 0:
                    settle = 0.0
                else:
                    settle = min(float(self._ble_wake_wait_seconds), _BLE_POST_WAKE_SETTLE_SECONDS)
                if settle > 0:
                    await asyncio.sleep(settle)

            # Wait for device to come online over Wi-Fi.
            start = time.monotonic()
            while (time.monotonic() - start) < self._http_online_timeout_seconds:
                if candidate:
                    try:
                        async with self._session.get(
                            f"http://{candidate}{ENDPOINT_DEVICE_INFO}", allow_redirects=False, auto_decompress=False,
                            timeout=aiohttp.ClientTimeout(total=3),
                        ) as response:
                            if response.status != 200:
                                return False
                            identity = json.loads(await read_bounded(response))
                        mac = normalize_bt_mac(identity.get("bt_mac")) if isinstance(identity, dict) else None
                        if not mac or mac != normalize_bt_mac(self._mac_address):
                            _LOGGER.warning("The discovered IP address did not identify the configured frame")
                            return False
                    except (ValueError, RecursionError, aiohttp.ClientPayloadError):
                        return False
                    except (aiohttp.ClientError, TimeoutError):
                        await asyncio.sleep(_HTTP_ONLINE_POLL_INTERVAL_SECONDS)
                        continue
                    self.use_host(candidate)
                elif await self.async_is_reachable():
                    _LOGGER.debug(
                        "%s HTTP online (host=%s, mac=%s, http_wait_dt=%.2fs, max_wait=%ss)",
                        log_prefix,
                        self._host,
                        self._mac_address,
                        time.monotonic() - start,
                        self._http_online_timeout_seconds,
                    )
                else:
                    await asyncio.sleep(_HTTP_ONLINE_POLL_INTERVAL_SECONDS)
                    continue
                if result.ok and self.on_woke is not None:
                    self.on_woke()
                return True

            _LOGGER.warning(
                "%s attempt finished, but device did not come online over HTTP within %ss (%s)",
                log_prefix,
                self._http_online_timeout_seconds,
                self._host,
            )
            return False

    @property
    def host(self) -> str:
        """Return the device host."""
        return self._host

    async def get_status(self, *, wake: bool | None = None) -> dict[str, Any] | None:
        """Get device status.

        Important behavior:
        - By default (wake=False), this will NOT trigger BLE wake. It will only query
          the endpoint if the device is already reachable over HTTP.
        - When wake=True, we may wake the device via BLE (if configured) before
          attempting the HTTP call.
        """
        key = self._request_key("GET", ENDPOINT_STATUS)
        try:
            attempt_http_anyway, do_ble_wake = self._resolve_wake_policy(wake)
            if do_ble_wake:
                await self.async_ensure_awake(force_ble=False)
            elif not attempt_http_anyway:
                # Polling/battery-friendly path: never wake. Only query if already online.
                if not await self.async_is_reachable():
                    _LOGGER.debug(
                        "Skipping %s because device is offline/asleep and wake=False (host=%s)",
                        key,
                        self._host,
                    )
                    return None
            url = f"http://{self._host}{ENDPOINT_STATUS}"
            async with asyncio.timeout(10):
                async with self._session.get(url, allow_redirects=False, auto_decompress=False) as response:
                    if response.status == 200:
                        self._log_request_state_change(
                            key,
                            ok=True,
                            fail_level=logging.ERROR,
                            fail_message="",
                            recover_message=f"Device HTTP endpoint recovered: {key} ({self._host})",
                        )
                        data = json.loads(await read_bounded(response))
                        return data if isinstance(data, dict) else None

                    self._log_request_state_change(
                        key,
                        ok=False,
                        fail_level=logging.ERROR,
                        fail_message=(
                            f"HTTP request failed: {key} ({url}) status={response.status} "
                            f"content_type={response.content_type}"
                        ),
                        recover_message=f"Device HTTP endpoint recovered: {key} ({self._host})",
                    )
                    return None
        except Exception as err:
            self._log_request_state_change(
                key,
                ok=False,
                fail_level=logging.ERROR,
                fail_message=(
                    f"HTTP request error: {key} ({url}) err={type(err).__name__}"
                ),
                recover_message=f"Device HTTP endpoint recovered: {key} ({self._host})",
            )
            return None

    async def async_log_files(self) -> list[str]:
        async with self._session.get(
            f"http://{self._host}/log/list", auto_decompress=False, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=10),
        ) as response:
            if response.status != 200:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="list_logs")
            files = json.loads(await read_bounded(response))
        if not isinstance(files, list):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_logs")
        return sorted({name for name in files if isinstance(name, str) and _LOG_FILENAME.fullmatch(name)}, reverse=True)

    @asynccontextmanager
    async def async_open_log(self, filename: str) -> AsyncIterator[aiohttp.ClientResponse]:
        if not _LOG_FILENAME.fullmatch(filename):
            raise ValueError("Invalid frame log filename")
        async with self._session.get(
            f"http://{self._host}/log/{filename}", auto_decompress=False, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=60),
        ) as response:
            yield response

    async def async_wake_reason(self) -> str | None:
        """Return why the frame is awake, from its own log."""
        now = dt_util.utcnow()
        try:
            async with self.async_open_log(f"{now:%Y-%m-%d}.log") as response:
                if response.status != 200:
                    return None
                wakes = _LOG_WAKE.findall((await read_bounded(response)).decode(errors="replace"))
        except (aiohttp.ClientError, TimeoutError, ValueError):
            return None
        if not wakes:
            return None
        logged, reason = wakes[-1]
        at = dt_util.parse_datetime(logged)
        # The frame can answer before it logs the current wake.
        if at is None or abs(now - at) > timedelta(minutes=2):
            return None
        if reason == "USER" and time.monotonic() - self._last_ble_wake_attempt < 120:
            return "home_assistant"
        return WAKE_REASONS.get(reason)

    async def async_disable_upstream_pull(self) -> bool:
        try:
            async with self._session.put(
                f"http://{self._host}/upstream/pull_settings", auto_decompress=False,
                json={"upstream_on": False}, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                return response.status == 200
        except (aiohttp.ClientError, TimeoutError):
            return False

    async def get_next_pull_wake(self) -> int | None:
        """Return the next scheduled pull epoch, zero if disabled, or None on failure."""
        try:
            async with asyncio.timeout(3):
                async with self._session.get(f"http://{self._host}/upstream/pull_settings", allow_redirects=False, auto_decompress=False) as resp:
                    if resp.status != 200:
                        return None
                    settings = json.loads(await read_bounded(resp))
        except (aiohttp.ClientError, TimeoutError, ValueError):
            return None

        if not isinstance(settings, dict):
            return None
        if settings.get("upstream_on") is False:
            return 0
        when = settings.get("next_cron_time")
        if settings.get("upstream_on") is True and type(when) is int and 0 <= when < 2**32:
            return when
        return None

    async def get_device_info(
        self,
        *,
        wake: bool | None = None,
        timeout: int | None = None,
        log_errors: bool = True,
    ) -> dict[str, Any] | None:
        """Get device information from /deviceInfo endpoint.

        Returns device status including name, version, battery, screen resolution,
        current image, network info, etc. See openapi.yaml for full response schema.
        
        Args:
            wake: Controls wake behavior. See _resolve_wake_policy() for semantics.
            timeout: Optional custom timeout in seconds (default: 10s).
        """
        key = self._request_key("GET", ENDPOINT_DEVICE_INFO)
        request_timeout = timeout if timeout is not None else 10
        try:
            attempt_http_anyway, do_ble_wake = self._resolve_wake_policy(wake)
            if do_ble_wake:
                await self.async_ensure_awake(force_ble=False)
            elif not attempt_http_anyway:
                # Polling/battery-friendly path: never wake. Only query if already online.
                # Use a slightly longer ping when the caller provided a custom
                # timeout: the device may need a couple seconds to bring Wi‑Fi back up.
                ping_timeout = min(int(request_timeout), 5)
                if not await self.async_is_reachable(timeout_seconds=ping_timeout):
                    _LOGGER.debug(
                        "Skipping %s because device is offline/asleep and wake=False (host=%s)",
                        key,
                        self._host,
                    )
                    return None
            url = f"http://{self._host}{ENDPOINT_DEVICE_INFO}"
            async with asyncio.timeout(request_timeout):
                async with self._session.get(url, allow_redirects=False, auto_decompress=False) as response:

                    if response.status != 200:

                        if log_errors:
                            self._log_request_state_change(
                                key,
                                ok=False,
                                fail_level=logging.ERROR,
                                fail_message=(
                                    f"HTTP request failed: {key} ({url}) status={response.status} "
                                    f"content_type={response.content_type}"
                                ),
                                recover_message=f"Device HTTP endpoint recovered: {key} ({self._host})",
                            )
                        else:
                            _LOGGER.debug(
                                "HTTP request failed (suppressed): %s (%s) status=%s content_type=%s",
                                key,
                                url,
                                response.status,
                                response.content_type,
                            )
                        return None

                    text_response = (await read_bounded(response)).decode(errors="replace")
                    try:
                        data = json.loads(text_response)
                    except json.JSONDecodeError:
                        # Try to extract JSON from malformed response
                        start = text_response.find("{")
                        end = text_response.rfind("}") + 1
                        if start >= 0 and end > start:
                            try:
                                data = json.loads(text_response[start:end])
                            except json.JSONDecodeError:

                                self._log_request_state_change(
                                    key,
                                    ok=False,
                                    fail_level=logging.WARNING,
                                    fail_message=(
                                        f"Invalid JSON in response: {key} ({url}) "
                                        f"content_type={response.content_type}"
                                    ),
                                    recover_message=f"Device HTTP endpoint recovered: {key} ({self._host})",
                                )
                                return None
                        else:

                            self._log_request_state_change(
                                key,
                                ok=False,
                                fail_level=logging.WARNING,
                                fail_message=(
                                    f"Invalid JSON in response: {key} ({url}) "
                                    f"content_type={response.content_type}"
                                ),
                                recover_message=f"Device HTTP endpoint recovered: {key} ({self._host})",
                            )
                            return None

                    # Success path
                    self._log_request_state_change(
                        key,
                        ok=True,
                        fail_level=logging.ERROR,
                        fail_message="",
                        recover_message=f"Device HTTP endpoint recovered: {key} ({self._host})",
                    )
                    return data if isinstance(data, dict) else None
        except Exception as err:
            if log_errors:
                self._log_request_state_change(
                    key,
                    ok=False,
                    fail_level=logging.ERROR,
                    fail_message=(
                        f"HTTP request error: {key} ({url}) err={type(err).__name__}"
                    ),
                    recover_message=f"Device HTTP endpoint recovered: {key} ({self._host})",
                )
            else:
                _LOGGER.debug("Frame information unavailable: %s", type(err).__name__)
            return None

    async def show_next(self) -> bool:
        """Show next image."""
        try:
            await self.async_ensure_awake()
            async with asyncio.timeout(10):
                async with self._session.post(
                    f"http://{self._host}{ENDPOINT_SHOW_NEXT}", allow_redirects=False, auto_decompress=False
                ) as response:
                    if response.status == 200:
                        _LOGGER.debug("Successfully sent showNext command")
                        return True
                    _LOGGER.error("ShowNext failed with status %s", response.status)
                    return False
        except Exception as err:
            _LOGGER.debug("Error in showNext: %s", type(err).__name__)
            return False

    async def sleep(self) -> bool:
        """Put device to sleep."""
        try:
            async with asyncio.timeout(10):
                async with self._session.post(
                    f"http://{self._host}{ENDPOINT_SLEEP}", allow_redirects=False, auto_decompress=False
                ) as response:
                    if response.status == 200:
                        _LOGGER.debug("Device sleep command sent successfully")
                        return True
                    _LOGGER.error("Sleep failed with status %s", response.status)
                    return False
        except Exception as err:
            _LOGGER.debug("Error in sleep: %s", type(err).__name__)
            return False

    async def reboot(self) -> bool:
        """Reboot device."""
        try:
            await self.async_ensure_awake()
            async with asyncio.timeout(10):
                async with self._session.post(
                    f"http://{self._host}{ENDPOINT_REBOOT}", allow_redirects=False, auto_decompress=False
                ) as response:
                    if response.status == 200:
                        _LOGGER.debug("Device reboot command sent successfully")
                        return True
                    _LOGGER.error("Reboot failed with status %s", response.status)
                    return False
        except Exception as err:
            _LOGGER.debug("Error in reboot: %s", type(err).__name__)
            return False

    async def clear_screen(self) -> bool:
        """Clear the screen.
        
        Note: The device takes ~15-20 seconds to physically clear the E-Ink display
        and only responds after the operation completes.
        """
        try:
            await self.async_ensure_awake()
            # E-Ink refresh takes ~15-20 seconds; use a generous timeout.
            async with asyncio.timeout(30):
                async with self._session.post(
                    f"http://{self._host}{ENDPOINT_CLEAR_SCREEN}", allow_redirects=False, auto_decompress=False
                ) as response:
                    if response.status == 200:
                        _LOGGER.debug("Screen cleared successfully")
                        return True
                    _LOGGER.error("Clear screen failed with status %s", response.status)
                    return False
        except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError) as err:
            _LOGGER.warning("The frame did not confirm the clear screen command: %s", type(err).__name__)
            return False
        except Exception as err:
            _LOGGER.error("Unexpected error clearing the screen: %s", type(err).__name__)
            return False

    def _sync_keepalive_delay(self, now: float) -> float:
        idle = self.max_idle_seconds
        if idle <= 0:
            return float("inf")
        if self._last_idle_reset is None:
            return 0
        return max(0, self._last_idle_reset + idle - min(5, idle / 2) - now)

    async def async_keep_alive_for_sync(self) -> None:
        while True:
            async with self._keepalive_lock:
                delay = self._sync_keepalive_delay(time.monotonic())
                if delay == 0:
                    if not await self.whistle():
                        return
                    delay = self._sync_keepalive_delay(time.monotonic())
            # Recheck the cached timeout locally in case the user changes it during sync.
            await asyncio.sleep(min(5, delay))

    async def whistle(self) -> bool:
        """Send keep-alive signal."""
        started = time.monotonic()
        try:
            async with asyncio.timeout(10):
                async with self._session.get(
                    f"http://{self._host}{ENDPOINT_WHISTLE}", allow_redirects=False, auto_decompress=False
                ) as response:
                    if response.status == 200:
                        self._last_idle_reset = started
                        _LOGGER.debug("Whistle command sent successfully")
                        return True
                    _LOGGER.error("Whistle failed with status %s", response.status)
                    return False
        except Exception as err:
            _LOGGER.debug("Error in whistle: %s", type(err).__name__)
            return False

    async def update_settings(self, settings: dict[str, Any]) -> bool:
        """Update device settings."""
        if not settings:
            _LOGGER.warning("No settings parameters provided")
            return False

        try:
            await self.async_ensure_awake()
            async with asyncio.timeout(10):
                async with self._session.post(
                    f"http://{self._host}{ENDPOINT_SETTINGS}", allow_redirects=False, auto_decompress=False,
                    json=settings,
                    headers={"Content-Type": "application/json"}
                ) as response:
                    if response.status == 200:
                        _LOGGER.debug("Settings updated successfully")
                        return True
                    _LOGGER.error("Settings update failed with status %s", response.status)
                    return False
        except Exception as err:
            _LOGGER.debug("Error in update settings: %s", type(err).__name__)
            return False

    async def _firmware_info(self, *, wake: bool) -> dict[str, Any]:
        info = await self.get_device_info(wake=wake)
        if (
            not info or not self._mac_address
            or normalize_bt_mac(info.get("bt_mac")) != self._mac_address
            or info.get("screen_model") != "EL285TW2" or info.get("board_model") != "AB0128.5"
        ):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_identity")
        return info

    async def _upload_firmware(self, filename: str, data: bytes) -> bool:
        form = aiohttp.FormData()
        form.add_field("update", data, filename=filename, content_type="application/octet-stream")
        try:
            async with self._session.post(
                f"http://{self._host}/update", data=form, allow_redirects=False, auto_decompress=False,
                headers={"Connection": "close", "Accept-Encoding": "identity"},
                timeout=aiohttp.ClientTimeout(total=300),
            ) as response:
                if response.status != 200:
                    return False
                result = json.loads(await read_bounded(response, 16384))
        except (aiohttp.ClientError, TimeoutError, ValueError, RecursionError) as err:
            _LOGGER.warning("Firmware upload response unavailable: %s", type(err).__name__)
            return False
        return (
            isinstance(result, dict) and result.get("status") == "ok"
            and all(result.get(part) == "updated" for part in ("c5", "p4", "n32"))
        )

    async def _restore_firmware_idle(self, idle: int, extended: bool) -> dict[str, Any]:
        # Allow Wi-Fi to reconnect before trying a Bluetooth wake.
        for _ in range(3):
            if await self.async_is_reachable():
                break
            await asyncio.sleep(3)
        try:
            info = await self._firmware_info(wake=True)
            if extended and info.get("max_idle") == 600:
                await self.update_settings({"max_idle": idle})
                info = await self._firmware_info(wake=False)
        except HomeAssistantError as err:
            if extended:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_restore") from err
            raise
        if extended and info.get("max_idle") != idle:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_restore")
        return info

    async def async_install_firmware(
        self, filename: str, data: bytes, target: str, publish: Callable[[dict[str, Any]], None],
    ) -> None:
        info = await self._firmware_info(wake=True)
        publish(info)
        if not (0, 3, 1) <= firmware_version(info.get("version")) < firmware_version(target):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_unavailable")
        battery = info.get("battery")
        if type(battery) is not int or not 30 < battery <= 100:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_battery")
        idle = info.get("max_idle")
        if type(idle) is not int or idle < -1:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_idle")
        extend = 0 < idle < 600
        try:
            if extend:
                if not await self.update_settings({"max_idle": 600}):
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_idle")
                info = await self._firmware_info(wake=False)
                if info.get("max_idle") != 600:
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_idle")
            if not await self.whistle():
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_idle")
            try:
                confirmed = await self._upload_firmware(filename, data)
            finally:
                # The C5 restarts even if the client misses the HTTP reply. Never resend the TAR.
                await asyncio.sleep(20)
        finally:
            info = await self._restore_firmware_idle(idle, extend)
            publish(info)
        if not confirmed or info.get("version") != target:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="firmware_unconfirmed")

    async def _read_ripples(self) -> dict[str, Any]:
        async with self._session.get(
            f"http://{self._host}/ripple/list", allow_redirects=False, auto_decompress=False,
            timeout=aiohttp.ClientTimeout(total=10),
        ) as response:
            if response.status == 404:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ripples_unsupported")
            if response.status != 200:
                raise ValueError("Could not list ripple effects")
            state = json.loads(await read_bounded(response))
        if (
            not isinstance(state, dict) or not isinstance(state.get("items"), list)
            or "current" not in state or not isinstance(state["current"], (str, type(None)))
            or any(not isinstance(item, dict) or not isinstance(item.get("name"), str) for item in state["items"])
        ):
            raise ValueError("Invalid ripple list")
        return state

    async def async_manage_ripples(
        self, operation: str, name: str | None = None, *, data: bytes | None = None, replace: bool = False,
    ) -> dict[str, Any]:
        async with self._ripple_lock:
            if not await self.async_ensure_awake():
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="asleep")
            base = f"http://{self._host}/ripple"
            try:
                state = await self._read_ripples()
                if operation == "list":
                    return state
                items = {item["name"]: item for item in state["items"]}
                method, url = "PUT", base
                options: dict[str, Any] = {"params": {"name": name}}
                if operation == "activate":
                    if name is not None and name not in items:
                        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ripple_missing")
                    url, options = f"{base}/current", {"json": {"name": name}}
                elif name is None or not RIPPLE_NAME.fullmatch(name):
                    raise ValueError("Invalid ripple name")
                elif items.get(name, {}).get("builtin"):
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ripple_builtin")
                elif operation == "delete":
                    if name not in items:
                        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ripple_missing")
                    method = "DELETE"
                elif operation == "upload" and data:
                    if name in items and not replace:
                        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ripple_exists")
                    limit = state.get("max")
                    if name not in items and type(limit) is int and len(items) >= limit:
                        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ripples_full")
                    form = aiohttp.FormData()
                    if data.startswith(b"\x1f\x8b"):
                        options["params"]["encoding"] = "gzip"
                        form.add_field("ripple", data, filename=f"{name}.bin.gz", content_type="application/octet-stream")
                    else:
                        form.add_field("file", data, filename=f"{name}.bin", content_type="application/octet-stream")
                    options["data"] = form
                else:
                    raise ValueError("Invalid ripple operation")
                async with self._session.request(
                    method, url, **options, allow_redirects=False, auto_decompress=False,
                    timeout=aiohttp.ClientTimeout(total=120 if data else 10),
                ) as response:
                    if response.status != 200:
                        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ripple_rejected",
                                                 translation_placeholders={"status": str(response.status)})
                return await self._read_ripples()
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ripple_request") from err

    async def async_install_default_ripple(self, screen_model: str) -> None:
        """Select the vendor's default ripple when provisioning Wi-Fi."""
        base = f"http://{self._host}/ripple"
        try:
            async with self._session.get(f"{base}/list", allow_redirects=False, auto_decompress=False, timeout=aiohttp.ClientTimeout(total=3)) as response:
                if response.status != 200:
                    return
                state = json.loads(await read_bounded(response))
            if not isinstance(state, dict) or state.get("current") or not isinstance(items := state.get("items"), list):
                return

            async with self._session.get(
                _DEFAULT_RIPPLE_URL, allow_redirects=False, auto_decompress=False,
                headers={"Accept-Encoding": "identity"}, params={"device_type": screen_model}, timeout=aiohttp.ClientTimeout(total=5)
            ) as response:
                if response.status != 200:
                    return
                catalog = json.loads(await read_bounded(response))
            preset = catalog.get("data") if isinstance(catalog, dict) else None
            if not isinstance(preset, dict) or preset.get("device_type") != screen_model:
                return
            name = preset.get("name")
            if not isinstance(name, str) or not RIPPLE_NAME.fullmatch(name):
                return

            if not any(isinstance(item, dict) and item.get("name") == name for item in items):
                if items:
                    return
                url, size = preset.get("downloadUrl"), preset.get("file_size")
                if not isinstance(url, str) or type(size) is not int or not 0 < size <= MAX_RIPPLE_BYTES:
                    return
                location = urlsplit(url)
                if location.scheme != "https" or location.netloc != "storage.googleapis.com":
                    return
                digest = _RIPPLE_HASHES.get(location.path)
                if not digest or not location.path.startswith(f"/bloomin8-release.appspot.com/ripples/{screen_model}/"):
                    return
                async with self._session.get(
                    url, auto_decompress=False, allow_redirects=False,
                    headers={"Accept-Encoding": "identity"}, timeout=aiohttp.ClientTimeout(total=10),
                ) as response:
                    if response.status != 200:
                        return
                    ripple = await response.content.readexactly(size)
                    if await response.content.read(1):
                        raise ValueError("Ripple size differs from catalog")
                if hashlib.sha256(ripple).hexdigest() != digest:
                    raise ValueError("Unexpected ripple digest")
                if location.path.endswith(".gz"):
                    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    ripple = await self._hass.async_add_executor_job(decoder.decompress, ripple, MAX_RIPPLE_BYTES + 1)
                    if not decoder.eof or not 0 < len(ripple) <= MAX_RIPPLE_BYTES:
                        raise ValueError("Invalid compressed ripple")
                form = aiohttp.FormData()
                form.add_field("file", ripple, filename=f"{name}.bin", content_type="application/octet-stream")
                async with self._session.put(
                    base, allow_redirects=False, auto_decompress=False, params={"name": name}, data=form, timeout=aiohttp.ClientTimeout(total=45)
                ) as response:
                    if response.status != 200:
                        return

            async with self._session.put(
                f"{base}/current", allow_redirects=False, auto_decompress=False, json={"name": name}, timeout=aiohttp.ClientTimeout(total=5)
            ) as response:
                if response.status != 200:
                    raise ValueError("Ripple selection failed")
        except (aiohttp.ClientError, TimeoutError, ValueError, asyncio.IncompleteReadError, zlib.error):
            _LOGGER.debug("Could not install the default ripple for %s", screen_model)

    async def show_image(
        self,
        image_path: str,
        play_type: int = 0,
        dither: int | None = None,
        duration: int = 99999
    ) -> bool:
        """Show image using /show API with full path.

        Args:
            image_path: Path to image (e.g., "/gallerys/default/image.jpg")
            play_type: 0=single image, 1=gallery slideshow, 2=playlist
            dither: Optional dithering algorithm (0=Floyd-Steinberg, 1=JJN)
            duration: Display duration in seconds (default: 99999)
        """
        try:
            # Parse image_path to extract gallery and filename
            # Format: "/gallerys/{gallery}/{filename}"
            parts = image_path.split("/")
            if len(parts) == 4 and parts[:2] == ["", "gallerys"]:
                gallery, filename = parts[2:]
            elif is_path_segment(image_path):
                gallery, filename = "default", image_path
            else:
                return False

            return await self.show_image_by_name(
                filename,
                gallery,
                play_type,
                playlist=None,
                dither=dither,
                duration=duration,
            )
        except Exception as err:
            _LOGGER.error("Error showing image: %s", type(err).__name__)
            return False

    async def show_image_by_name(
        self,
        filename: str,
        gallery: str = "default",
        play_type: int = 0,
        playlist: str | None = None,
        dither: int | None = None,
        duration: int = 99999
    ) -> bool:
        """Show image using /show API with separate filename and gallery.

        Args:
            filename: Image filename (e.g., "image.jpg")
            gallery: Gallery name (default: "default")
            play_type: 0=single image, 1=gallery slideshow, 2=playlist
            dither: Optional dithering algorithm (0=Floyd-Steinberg, 1=JJN)
            duration: Display duration in seconds (default: 99999)
        """
        if not is_path_segment(gallery) or not is_path_segment(filename):
            return False
        try:
            await self.async_ensure_awake()
            show_data: dict[str, Any] = {"play_type": play_type}

            if play_type == 0:
                # Single image mode: requires full path
                show_data["image"] = f"/gallerys/{gallery}/{filename}"
            elif play_type == 1:
                # Gallery slideshow mode: requires gallery, duration, and filename only
                show_data["image"] = filename
                show_data["gallery"] = gallery
                show_data["duration"] = duration
            elif play_type == 2:
                # Playlist mode: requires playlist name. Optionally provide an image
                # path to display immediately.
                if not playlist:
                    _LOGGER.error("Playlist mode (play_type=2) requires 'playlist' parameter")
                    return False
                show_data["playlist"] = playlist
                show_data["image"] = f"/gallerys/{gallery}/{filename}"

            if dither is not None:
                show_data["dither"] = dither

            async with self._session.post(
                f"http://{self._host}{ENDPOINT_SHOW}", allow_redirects=False, auto_decompress=False,
                json=show_data
            ) as response:
                if response.status == 200:
                    _LOGGER.debug("Successfully displayed image: %s/%s", gallery, filename)
                    return True
                _LOGGER.error("Failed to show image: HTTP %s", response.status)
                return False
        except Exception as err:
            _LOGGER.error("Error showing image: %s", type(err).__name__)
            return False

    async def show_playlist(
        self,
        playlist: str,
        *,
        image: str | None = None,
        dither: int | None = None,
        timeout: int = 30,
    ) -> bool:
        """Start playlist playback via /show.

        API docs:
            POST /show
            Body: {"play_type":2, "playlist":"...", "image": optional, "dither": optional}
        """
        if not playlist:
            _LOGGER.error("show_playlist called without playlist name")
            return False

        try:
            await self.async_ensure_awake()
            show_data: dict[str, Any] = {"play_type": 2, "playlist": playlist}
            if image:
                show_data["image"] = image
            if dither is not None:
                show_data["dither"] = dither

            async with asyncio.timeout(timeout):
                async with self._session.post(
                    f"http://{self._host}{ENDPOINT_SHOW}", allow_redirects=False, auto_decompress=False,
                    json=show_data,
                ) as response:
                    if response.status == 200:
                        _LOGGER.debug("Started playlist playback: %s", playlist)
                        return True
                    _LOGGER.error("Failed to start playlist playback: HTTP %s", response.status)
                    return False
        except Exception as err:
            _LOGGER.error("Error starting playlist playback: %s", type(err).__name__)
            return False

    async def upload_image(
        self,
        image_data: bytes,
        filename: str,
        gallery: str = "default",
        show_now: bool = False,
        max_retries: int = 3
    ) -> str | None:
        """Upload image to device via /upload endpoint.

        Args:
            image_data: JPEG image bytes
            filename: Filename to save as
            gallery: Gallery name (default: "default")
            show_now: Display immediately after upload (1) or not (0)
            max_retries: Number of retry attempts

        Returns:
            Full image path (e.g., "/gallerys/default/image.jpg") or None on failure

        Note:
            The device returns {"status":100, "path":"/gallerys/default/"} with
            content-type text/javascript. We must append the filename to get the full path.
        """
        filename = self._sanitize_filename(filename)
        gallery = self._sanitize_gallery(gallery)

        for attempt in range(max_retries):
            try:
                await self.async_ensure_awake()

                # Reposting after a malformed response can trigger a second display refresh.
                if show_now or self._upload_requires_lenient_http:
                    uploaded_path = await self._upload_image_lenient_http(
                        image_data=image_data,
                        filename=filename,
                        gallery=gallery,
                        show_now=show_now,
                        timeout=30,
                    )
                    return uploaded_path

                form = aiohttp.FormData()
                form.add_field(
                    "image",
                    image_data,
                    filename=filename,
                    content_type="image/jpeg"
                )

                async with asyncio.timeout(30):
                    async with self._session.post(
                        f"http://{self._host}{ENDPOINT_UPLOAD}", allow_redirects=False, auto_decompress=False,
                        params={
                            "filename": filename,
                            "gallery": gallery,
                            "show_now": 1 if show_now else 0,
                        },
                        data=form,
                    ) as response:
                        if response.status == 200:
                            response_text = (await read_bounded(response)).decode(errors="replace")

                            try:
                                result = json.loads(response_text)
                                # Device firmwares vary: some return a directory path
                                # ("/gallerys/default/") and some return the full image
                                # path ("/gallerys/default/file.jpg"). Handle both.
                                path = result.get("path")
                                if isinstance(path, str) and path:
                                    if path.endswith("/"):
                                        return f"{path}{filename}"
                                    return path
                                return f"/gallerys/{gallery}/{filename}"
                            except json.JSONDecodeError as e:
                                # Fallback to default path construction
                                _LOGGER.warning("Failed to parse upload response: %s", e)
                                image_path = f"/gallerys/{gallery}/{filename}"
                                _LOGGER.debug("Using default path: %s", image_path)
                                return image_path

                        raise HomeAssistantError(
                            translation_domain=DOMAIN, translation_key="upload_rejected",
                            translation_placeholders={"status": str(response.status)},
                        )

            except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError) as err:
                # Some device firmware versions respond with invalid HTTP headers
                # (duplicate Content-Length). aiohttp rejects that response.
                # Work around by doing the upload via a tiny raw-socket HTTP client.
                if "Duplicate Content-Length" in str(err):
                    # Remember for next time to avoid repeated warnings.
                    self._upload_requires_lenient_http = True
                    _LOGGER.warning(
                        "Upload hit invalid HTTP response (%s). Falling back to lenient upload implementation",
                        type(err).__name__,
                    )
                    try:
                        uploaded_path = await self._upload_image_lenient_http(
                            image_data=image_data,
                            filename=filename,
                            gallery=gallery,
                            show_now=show_now,
                            timeout=30,
                        )
                        if uploaded_path:
                            _LOGGER.debug("Lenient upload succeeded")
                            return uploaded_path
                    except HomeAssistantError:
                        raise
                    except Exception as fallback_err:
                        _LOGGER.error("Lenient upload fallback failed: %s", type(fallback_err).__name__)

                if attempt < max_retries - 1:
                    wait_time = 2 ** attempt
                    _LOGGER.warning(
                        "Upload attempt %d/%d failed: %s. Retrying in %ds",
                        attempt + 1, max_retries, type(err).__name__, wait_time
                    )
                    await asyncio.sleep(wait_time)
                else:
                    reason = type(err).__name__
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="confirm_upload",
                        translation_placeholders={"max_retries": str(max_retries), "reason": str(reason)},
                    ) from err
            except HomeAssistantError:
                raise
            except Exception as err:
                _LOGGER.error("Unexpected upload error: %s", type(err).__name__)
                return None

        return None

    def _split_host_port(self) -> tuple[str, int]:
        """Split configured host into (host, port).

        The integration stores host as a string (typically an IP). Users may also
        provide host:port.
        """
        host = str(self._host).strip()

        # Very small helper; IPv6 not expected for this device.
        if host.count(":") == 1 and not host.startswith("["):
            h, p = host.split(":", 1)
            try:
                return h.strip(), int(p)
            except ValueError:
                return host, 80
        return host, 80

    @staticmethod
    def _build_multipart_image_body(*, image_data: bytes, filename: str, boundary: str) -> bytes:
        safe_filename = (filename or "image.jpg").replace('"', "")
        prefix = (
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"image\"; filename=\"{safe_filename}\"\r\n"
            "Content-Type: image/jpeg\r\n\r\n"
        ).encode("utf-8")
        suffix = f"\r\n--{boundary}--\r\n".encode("utf-8")
        return prefix + (image_data or b"") + suffix

    async def _read_http_response_lenient(
        self,
        reader: asyncio.StreamReader,
        *,
        timeout: int,
        header_limit: int = 64 * 1024,
    ) -> tuple[int, dict[str, str], bytes]:
        """Read HTTP/1.1 response leniently.

        - Allows duplicate headers (keeps the first value).
        - Supports Content-Length and basic chunked decoding.
        """

        async with asyncio.timeout(timeout):
            try:
                header_part = await reader.readuntil(b"\r\n\r\n")
            except asyncio.LimitOverrunError as err:
                raise ConnectionError("HTTP header too large") from err
            except asyncio.IncompleteReadError as err:
                raise ConnectionError("Incomplete HTTP response headers") from err
            if len(header_part) > header_limit:
                raise ConnectionError("HTTP header too large")
            header_lines = header_part.split(b"\r\n")
            if not header_lines:
                raise ConnectionError("Empty HTTP response")

            # Status line
            try:
                status_line = header_lines[0].decode("iso-8859-1")
                # e.g. HTTP/1.1 200 OK
                status = int(status_line.split(" ", 2)[1])
            except Exception as err:
                raise ConnectionError("Invalid HTTP status line") from err

            headers: dict[str, str] = {}
            for line in header_lines[1:]:
                if not line or b":" not in line:
                    continue
                k, v = line.split(b":", 1)
                key = k.decode("iso-8859-1").strip().lower()
                val = v.decode("iso-8859-1").strip()
                headers.setdefault(key, val)

            body = bytearray()

            te = headers.get("transfer-encoding", "").lower()
            if "chunked" in te:
                # Basic chunked decoding
                while True:
                    line = await reader.readline()
                    if not line:
                        raise ConnectionError("Incomplete chunked response")
                    chunk_size_str = line.strip().split(b";", 1)[0]
                    try:
                        chunk_size = int(chunk_size_str, 16)
                    except ValueError as err:
                        raise ConnectionError("Invalid chunk size") from err
                    if not 0 <= chunk_size <= MAX_RESPONSE_BYTES - len(body):
                        raise ConnectionError("Invalid HTTP body length")
                    if chunk_size == 0:
                        # Consume trailing CRLF and any trailers (best-effort)
                        await reader.readline()
                        break
                    chunk = await reader.readexactly(chunk_size)
                    body += chunk
                    # Consume CRLF
                    await reader.readexactly(2)
                return status, headers, bytes(body)

            cl = headers.get("content-length")
            if cl is not None:
                try:
                    total = int(cl)
                except ValueError:
                    total = None
                if total is not None:
                    if not 0 <= total <= MAX_RESPONSE_BYTES:
                        raise ConnectionError("Invalid HTTP content length")
                    return status, headers, await reader.readexactly(total)

            # No length known: read until EOF
            while True:
                chunk = await reader.read(1024)
                if not chunk:
                    break
                body += chunk
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ConnectionError("HTTP response too large")
            return status, headers, bytes(body)

    async def _upload_image_lenient_http(
        self,
        *,
        image_data: bytes,
        filename: str,
        gallery: str,
        show_now: bool,
        timeout: int,
    ) -> str | None:
        host, port = self._split_host_port()

        query = urlencode(
            {
                "filename": filename,
                "gallery": gallery,
                "show_now": 1 if show_now else 0,
            }
        )
        path = f"{ENDPOINT_UPLOAD}?{query}"

        boundary = f"----ha-bloomin8-{int(time.time() * 1000)}"
        body = self._build_multipart_image_body(
            image_data=image_data,
            filename=filename,
            boundary=boundary,
        )

        request_lines = [
            f"POST {path} HTTP/1.1",
            f"Host: {host}",
            "User-Agent: homeassistant-bloomin8",
            "Accept: */*",
            "Connection: close",
            f"Content-Type: multipart/form-data; boundary={boundary}",
            f"Content-Length: {len(body)}",
        ]
        request = ("\r\n".join(request_lines) + "\r\n\r\n").encode("utf-8") + body

        reader: asyncio.StreamReader
        writer: asyncio.StreamWriter
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=5,
        )
        try:
            writer.write(request)
            await asyncio.wait_for(writer.drain(), timeout=timeout)

            status, _headers, resp_body = await self._read_http_response_lenient(
                reader,
                timeout=timeout,
            )
        finally:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=timeout)
            except Exception:
                pass

        if status != 200:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="upload_rejected",
                translation_placeholders={"status": str(status)},
            )

        # Device returns JSON-ish body (sometimes with wrong content-type).
        try:
            text = resp_body.decode("utf-8", errors="replace")
            result = json.loads(text)
            path = result.get("path")
            if isinstance(path, str) and path:
                if path.endswith("/"):
                    return f"{path}{filename}"
                return path
            return f"/gallerys/{gallery}/{filename}"
        except Exception:
            # Fallback to a predictable path if parsing fails.
            return f"/gallerys/{gallery}/{filename}"

    async def get_galleries(self, *, wake: bool = True) -> list[dict[str, Any]] | None:
        try:
            if wake:
                await self.async_ensure_awake()
            async with asyncio.timeout(10):
                async with self._session.get(f"http://{self._host}/gallery/list", allow_redirects=False, auto_decompress=False) as response:
                    if response.status == 200:
                        galleries = json.loads(await read_bounded(response))
                        if isinstance(galleries, list) and all(
                            isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"]
                            for item in galleries
                        ):
                            return galleries
        except Exception as err:
            _LOGGER.error("Error getting galleries: %s", type(err).__name__)
        return None

    async def get_gallery_images(
        self,
        gallery_name: str,
        offset: int = 0,
        limit: int = 100,
        *,
        full: bool = False,
        cursor: str | None = None,
        wake: bool = True,
    ) -> dict[str, Any] | None:
        params: dict[str, int | str] = {"gallery_name": gallery_name, "offset": offset, "limit": limit}
        # Full mode reaches images beyond the firmware's 51-image default window.
        if full:
            params["full"] = "1"
        if cursor:
            params["cursor"] = cursor
        try:
            if wake:
                await self.async_ensure_awake()
            # The frame takes longer for each further page of a large folder.
            async with asyncio.timeout(60):
                async with self._session.get(
                    f"http://{self._host}/gallery", allow_redirects=False, auto_decompress=False, params=params
                ) as response:
                    if response.status == 200:
                        page = json.loads(await read_bounded(response))
                        if isinstance(page, dict) and isinstance(page.get("data"), list):
                            return page
        except Exception as err:
            _LOGGER.error("Error getting gallery images: %s", type(err).__name__)
        return None

    async def upload_images_multi(
        self,
        images: list[tuple[str, bytes]],
        *,
        gallery: str = "default",
        override: bool = False,
        timeout: int = 60,
    ) -> list[dict[str, Any]] | None:
        """Upload multiple images in a single request via /image/uploadMulti.

        API docs:
            POST /image/uploadMulti
            Query: gallery (optional), override: 0/1
            Body (multipart): repeated parts named "images" (array of files)

        Args:
            images: List of (filename, image_bytes) tuples.
            gallery: Destination gallery (default: "default").
            override: Overwrite existing files with same name.
            timeout: Request timeout in seconds.
        """
        if not images:
            _LOGGER.warning("upload_images_multi called with empty images list")
            return None

        try:
            await self.async_ensure_awake()
            form = aiohttp.FormData()
            for filename, image_data in images:
                form.add_field(
                    "images",
                    image_data,
                    filename=filename,
                    content_type="image/jpeg",
                )

            async with asyncio.timeout(timeout):
                async with self._session.post(
                    f"http://{self._host}{ENDPOINT_UPLOAD_MULTI}", allow_redirects=False, auto_decompress=False,
                    params={
                        "gallery": gallery,
                        "override": 1 if override else 0,
                    },
                    data=form,
                ) as response:
                    if response.status == 200:
                        try:
                            result = json.loads(await read_bounded(response))
                        except json.JSONDecodeError:
                            result = None
                        if isinstance(result, dict) and isinstance(files := result.get("files"), list):
                            return files
                        _LOGGER.warning("The frame accepted the batch without reporting individual file paths")
                        return []
                    _LOGGER.error("Multi upload failed: HTTP %s", response.status)
                    return None
        except Exception as err:
            _LOGGER.error("Error in upload_images_multi: %s", type(err).__name__)
            return None

    async def upload_dithered_image_data(
        self,
        dithered_image_data: bytes,
        filename: str,
        *,
        timeout: int = 60,
    ) -> bool:
        """Upload raw dithered data; HTTP acceptance does not confirm screen refresh."""
        try:
            awake = await self.async_ensure_awake()
        except (aiohttp.ClientError, OSError) as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="wake_failed") from err
        if not awake:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="asleep")

        form = aiohttp.FormData()
        form.add_field(
            "dithered_image",
            dithered_image_data,
            filename=filename,
            content_type="application/octet-stream",
        )
        try:
            async with asyncio.timeout(timeout):
                async with self._session.post(
                    f"http://{self._host}{ENDPOINT_DATA_UPLOAD}", allow_redirects=False, auto_decompress=False,
                    params={"filename": filename},
                    data=form,
                ) as response:
                    if response.status == 200:
                        return True
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="raw_upload_rejected",
                        translation_placeholders={"status": str(response.status)},
                    )
        except TimeoutError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="raw_upload_timeout") from err
        except (aiohttp.ClientError, OSError, RuntimeError) as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="raw_upload_connection") from err

    async def delete_image(
        self,
        filename: str,
        *,
        gallery: str = "default",
        timeout: int = 30,
        wake: bool = True,
    ) -> bool:
        """Delete an image from a gallery via /image/delete.

        API docs:
            POST /image/delete
            Query: image (required), gallery (optional, default: default)
        """
        try:
            if wake:
                await self.async_ensure_awake()
            async with asyncio.timeout(timeout):
                async with self._session.post(
                    f"http://{self._host}{ENDPOINT_DELETE_IMAGE}", allow_redirects=False, auto_decompress=False,
                    params={"image": filename, "gallery": gallery},
                ) as response:
                    if response.status == 200:
                        return True
                    _LOGGER.error("Delete image failed: HTTP %s", response.status)
                    return False
        except Exception as err:
            _LOGGER.error("Error in delete_image: %s", type(err).__name__)
            return False

    async def create_gallery(self, name: str, *, timeout: int = 30) -> bool:
        """Create an empty gallery via PUT /gallery.

        API docs:
            PUT /gallery
            Query: name (required)
        """
        if not name.strip():
            _LOGGER.error("create_gallery called without name")
            return False
        name = self._sanitize_gallery(name)

        try:
            await self.async_ensure_awake()
            async with asyncio.timeout(timeout):
                async with self._session.put(
                    f"http://{self._host}{ENDPOINT_GALLERY}", allow_redirects=False, auto_decompress=False,
                    params={"name": name},
                ) as response:
                    if response.status == 200:
                        return True
                    _LOGGER.error("Create gallery failed: HTTP %s", response.status)
                    return False
        except Exception as err:
            _LOGGER.error("Error in create_gallery: %s", type(err).__name__)
            return False

    async def delete_gallery(self, name: str, *, timeout: int = 30) -> bool:
        """Delete a gallery via DELETE /gallery.

        API docs:
            DELETE /gallery
            Query: name (required)
        """
        if not name.strip():
            _LOGGER.error("delete_gallery called without name")
            return False

        try:
            await self.async_ensure_awake()
            async with asyncio.timeout(timeout):
                async with self._session.delete(
                    f"http://{self._host}{ENDPOINT_GALLERY}", allow_redirects=False, auto_decompress=False,
                    params={"name": name},
                ) as response:
                    if response.status == 200:
                        return True
                    _LOGGER.error("Delete gallery failed: HTTP %s", response.status)
                    return False
        except Exception as err:
            _LOGGER.error("Error in delete_gallery: %s", type(err).__name__)
            return False

    async def get_playlists(self, *, wake: bool = True) -> list[dict[str, Any]] | None:
        """Return None on failure so callers can keep the last known playlists."""
        try:
            if wake:
                await self.async_ensure_awake()
            async with asyncio.timeout(5):
                async with self._session.get(f"http://{self._host}{ENDPOINT_PLAYLIST_LIST}", allow_redirects=False, auto_decompress=False) as response:
                    if response.status == 200:
                        playlists = json.loads(await read_bounded(response))
                        if isinstance(playlists, list) and all(
                            isinstance(playlist, dict)
                            and isinstance(playlist.get("name"), str)
                            and playlist["name"]
                            for playlist in playlists
                        ):
                            return playlists
                        _LOGGER.error("Invalid playlist list from frame")
        except Exception as err:
            _LOGGER.error("Error getting playlists: %s", type(err).__name__)
        return None

    async def get_playlist(
        self, name: str, *, timeout: int = 30, wake: bool = True
    ) -> dict[str, Any] | None:
        """Get a playlist via GET /playlist.

        API docs:
            GET /playlist
            Query: name (required)
        """
        if not name:
            _LOGGER.error("get_playlist called without name")
            return None

        try:
            if wake:
                await self.async_ensure_awake()
            async with asyncio.timeout(timeout):
                async with self._session.get(
                    f"http://{self._host}{ENDPOINT_PLAYLIST}", allow_redirects=False, auto_decompress=False,
                    params={"name": name},
                ) as response:
                    if response.status == 200:
                        playlist = json.loads(await read_bounded(response))
                        if isinstance(playlist, dict) and isinstance(playlist.get("list"), list):
                            clamp_durations(playlist)
                            return playlist
                        _LOGGER.error("Invalid playlist definition from frame: %s", name)
                        return None
                    _LOGGER.error("Get playlist failed: HTTP %s", response.status)
                    return None
        except Exception as err:
            _LOGGER.error("Error in get_playlist: %s", type(err).__name__)
            return None

    async def put_playlist(self, playlist_payload: dict[str, Any], *, timeout: int = 30) -> bool:
        """Create/overwrite a playlist via PUT /playlist."""
        if not playlist_payload:
            _LOGGER.error("put_playlist called with empty payload")
            return False

        try:
            await self.async_ensure_awake()
            async with asyncio.timeout(timeout):
                async with self._session.put(
                    f"http://{self._host}{ENDPOINT_PLAYLIST}", allow_redirects=False, auto_decompress=False,
                    json=playlist_payload,
                    headers={"Content-Type": "application/json"},
                ) as response:
                    if response.status == 200:
                        return True
                    _LOGGER.error("Put playlist failed: HTTP %s", response.status)
                    return False
        except Exception as err:
            _LOGGER.error("Error in put_playlist: %s", type(err).__name__)
            return False

    async def delete_playlist(self, name: str, *, timeout: int = 30) -> bool:
        """Delete a playlist via DELETE /playlist."""
        if not name:
            _LOGGER.error("delete_playlist called without name")
            return False

        try:
            await self.async_ensure_awake()
            async with asyncio.timeout(timeout):
                async with self._session.delete(
                    f"http://{self._host}{ENDPOINT_PLAYLIST}", allow_redirects=False, auto_decompress=False,
                    params={"name": name},
                ) as response:
                    if response.status == 200:
                        return True
                    _LOGGER.error("Delete playlist failed: HTTP %s", response.status)
                    return False
        except Exception as err:
            _LOGGER.error("Error in delete_playlist: %s", type(err).__name__)
            return False
