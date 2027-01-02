"""Follow the current photo of a Home Assistant Image Collection."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from hashlib import sha256
from io import BytesIO
import logging
from typing import Any
from uuid import uuid4

from PIL import ImageOps
from homeassistant.components import image, media_source
from homeassistant.components.media_player import MediaClass
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from . import EinkCanvasConfigEntry, _get_screen_resolution, _oriented_filename, _to_jpeg_bytes
from .const import DOMAIN
from .library import COLLECTION_GALLERY, FrameLibrary
from .media_input import open_image, read_resolved_image

_LOGGER = logging.getLogger(__name__)
COLLECTION = "collection_image"
CACHE_LIMIT = 50


def _current(state: State | None) -> str | None:
    if state and state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        value = state.attributes.get("current_media_id")
        if isinstance(value, str) and media_source.is_media_source_id(value):
            return value
    return None


def _key(media_id: str) -> str:
    return sha256(media_id.encode()).hexdigest()


def _live(media_id: str) -> bool:
    return media_id.startswith(("media-source://camera/", "media-source://image/"))


def _preview(raw: bytes) -> str:
    with open_image(raw) as original:
        photo = ImageOps.exif_transpose(original)
        photo.thumbnail((640, 640))
        output = BytesIO()
        photo.convert("RGB").save(output, "JPEG", quality=84)
        return base64.b64encode(output.getvalue()).decode()


class CollectionFollower:
    def __init__(self, hass: HomeAssistant, entry: EinkCanvasConfigEntry, library: FrameLibrary) -> None:
        self.hass = hass
        self.entry = entry
        self.library = library
        self.runtime = entry.runtime_data
        self.entity_id: str | None = library.collection.get("entity")
        self.cache: dict[str, str] = library.collection.setdefault("cache", {})
        self.saved: dict[str, str] = library.collection.setdefault("saved", {})
        self._lock = asyncio.Lock()
        self._unsubscribe: Callable[[], None] | None = None
        self._items: dict[str, dict[str, str]] = {}
        self._preview_slots = asyncio.Semaphore(3)
        self._last: str | None = library.collection.get("last")
        self.error = False
        self._listen()
        entry.async_on_unload(self.close)

    @callback
    def close(self) -> None:
        if self._unsubscribe:
            self._unsubscribe()
            self._unsubscribe = None

    def _listen(self) -> None:
        self.close()
        if self.entity_id:
            self._unsubscribe = async_track_state_change_event(self.hass, self.entity_id, self._changed)

    @callback
    def _changed(self, event: Event[Any]) -> None:
        state = event.data["new_state"]
        old = event.data["old_state"]
        if not state or not (item := _current(state)):
            return
        if _current(old) == item and (not _live(item) or old.state == state.state):
            return
        self.entry.async_create_background_task(
            self.hass, self._update(state.entity_id), "BLOOMIN8 follow image collection"
        )

    async def _update(self, entity_id: str) -> None:
        async with self._lock:
            if entity_id != self.entity_id:
                return
            try:
                await self._display(entity_id)
            except (HomeAssistantError, OSError, ValueError) as err:
                self.error = True
                _LOGGER.warning("Could not display the current photo of %s (%s)", entity_id, type(err).__name__)
            self.runtime.coordinator.async_update_listeners()

    def _entry_id(self, entity_id: str) -> str:
        record = er.async_get(self.hass).async_get(entity_id)
        if not record or record.platform != COLLECTION or record.domain != "image" or not record.config_entry_id:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="collection_unavailable")
        return record.config_entry_id

    def collections(self) -> list[str]:
        registry = er.async_get(self.hass)
        return [
            entity_id for entry in self.hass.config_entries.async_loaded_entries(COLLECTION)
            if (entity_id := registry.async_get_entity_id("image", COLLECTION, entry.entry_id))
            and self.hass.states.get(entity_id)
        ]

    def shortcuts(self) -> list[str]:
        registry = er.async_get(self.hass)
        return [
            entity_id for entry_id in self.library.collection.get("shortcuts", [])
            if (entity_id := registry.async_get_entity_id("image", COLLECTION, entry_id))
        ]

    async def set_shortcut(self, entity_id: str, *, add: bool) -> list[str]:
        # Keep the config entry ID so the shortcut survives an entity rename.
        entry_id = self._entry_id(entity_id)
        async with self._lock:
            previous = self.library.collection.get("shortcuts", [])
            if add != (entry_id in previous):
                updated = list(previous)
                if add:
                    updated.insert(0, entry_id)
                else:
                    updated.remove(entry_id)
                self.library.collection["shortcuts"] = updated
                try:
                    await self.library.async_save_collection()
                except BaseException:
                    self.library.collection["shortcuts"] = previous
                    raise
            return self.shortcuts()

    async def browse(self, entity_id: str) -> list[dict[str, Any]]:
        entry_id = self._entry_id(entity_id)
        # Older Core versions only expose the configured source folders.
        entry = self.hass.config_entries.async_get_entry(entry_id)
        if entry and "media" in entry.data and "media" not in entry.options:
            sources = entry.data["media"]
            folders = [s["media_content_id"] for s in (sources if isinstance(sources, list) else [sources])]
        else:
            folders = [f"media-source://{COLLECTION}/{entry_id}"]
        items = {}
        for folder in folders:
            listing = await media_source.async_browse_media(self.hass, folder)
            for child in listing.children or ():
                if child.media_class == MediaClass.IMAGE and media_source.is_media_source_id(child.media_content_id):
                    items[child.media_content_id] = child.media_content_type
        self._items[entity_id] = items
        return [{"id": item, "path": self.saved_path(item)} for item in items]

    def _member(self, entity_id: str, item: str) -> str:
        if item not in self._items.get(entity_id, {}):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="collection_unavailable")
        return self._items[entity_id][item]

    async def _read(self, entity_id: str, item: str) -> bytes:
        self._member(entity_id, item)
        if item == _current(self.hass.states.get(entity_id)):
            return (await image.async_get_image(self.hass, entity_id)).content
        if snapshot := await media_source.async_get_media_image(self.hass, item):
            return snapshot.content
        resolved = await media_source.async_resolve_media(self.hass, item, entity_id)
        return await read_resolved_image(self.hass, resolved)

    async def preview(self, entity_id: str, item: str) -> str:
        self._member(entity_id, item)
        if path := self._existing(item):
            if raw := await self.library.async_get_preview(path):
                return base64.b64encode(raw).decode()
        async with self._preview_slots:
            return await self.hass.async_add_executor_job(_preview, await self._read(entity_id, item))

    def saved_path(self, item: str) -> str | None:
        path = self.saved.get(_key(item))
        return path if path and self.library.library_photo(path) else None

    def _existing(self, item: str) -> str | None:
        if _live(item):
            return None
        key = _key(item)
        return self.saved_path(item) or next(
            (path for path, value in self.cache.items() if value == key and self.library.library_photo(path)), None
        )

    async def _jpeg(self, raw: bytes) -> bytes:
        width, height = await _get_screen_resolution(self.hass, self.entry)
        return await _to_jpeg_bytes(
            self.hass, self.entry, raw, process=True, screen_width=width, screen_height=height,
            apply_exif_orientation=True,
        )

    async def _trim(self, limit: int) -> None:
        coordinator = self.runtime.coordinator
        protected = {(coordinator.data or {}).get("image"), self.library.collection.get("displayed")}
        for summary in coordinator.cached_playlists():
            if playlist := coordinator.cached_playlist(summary["name"]):
                protected.update(row.get("name") for row in playlist["list"])
        # Entries are ordered by last use. Never infer ownership from the gallery name.
        for path in list(self.cache):
            if not path.startswith(f"/gallerys/{COLLECTION_GALLERY}/") or not self.library.library_photo(path):
                self.cache.pop(path)
        for path in list(self.cache):
            if path not in protected and (len(self.cache) > limit or self.cache[path] in self.saved):
                if (await self.library.async_delete_images([path]))["failed"]:
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="collection_cleanup")
                self.cache.pop(path)
        if len(self.cache) > limit:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="collection_cleanup")

    async def _display(self, entity_id: str, *, force: bool = False) -> None:
        self._entry_id(entity_id)
        state = self.hass.states.get(entity_id)
        if not state or not (item := _current(state)):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="collection_unavailable")
        # Persist only the digest. A media ID can include a signed URL.
        stamp = _key(item + ("\0" + state.state if _live(item) else ""))
        if not force and stamp == self._last:
            return
        path = self._existing(item)
        if path:
            if not await self.runtime.api_client.show_image(path):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="show_photo")
            if path in self.cache:
                self.cache[path] = self.cache.pop(path)
        else:
            raw = (await image.async_get_image(self.hass, entity_id)).content
            jpeg = await self._jpeg(raw)
            if COLLECTION_GALLERY not in self.library.galleries:
                if not await self.library.async_create_gallery(COLLECTION_GALLERY):
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="upload_image")
            await self._trim(CACHE_LIMIT - 1)
            filename = _oriented_filename(self.entry, f"ic_{uuid4().hex}.jpg")
            path = await self.library.async_upload_image(jpeg, filename, COLLECTION_GALLERY, show_now=True)
            if path != f"/gallerys/{COLLECTION_GALLERY}/{filename}":
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="upload_image")
            self.cache[path] = _key(item)
        self.library.collection["last"] = self._last = stamp
        self.library.collection["displayed"] = path
        self.error = False
        await self.library.async_save_collection()
        await self.runtime.coordinator.async_request_refresh()

    async def follow(self, entity_id: str, item: str | None = None) -> None:
        async with self._lock:
            self._entry_id(entity_id)
            if item is not None:
                media_type = self._member(entity_id, item)
                await self.hass.services.async_call(COLLECTION, "select_image", {
                    "entity_id": entity_id, "image": {"media_content_id": item, "media_content_type": media_type},
                }, blocking=True)
            previous = self.entity_id
            self.entity_id = entity_id
            self._listen()
            try:
                await self._display(entity_id, force=True)
            except BaseException:
                self.entity_id = previous
                self._listen()
                self.runtime.coordinator.async_update_listeners()
                raise
            self.library.collection["entity"] = entity_id
            await self.library.async_save_collection()

    async def stop(self) -> None:
        async with self._lock:
            self.close()
            self.entity_id = None
            self._last = None
            self.library.collection.pop("last", None)
            self.library.collection.pop("displayed", None)
            self.error = False
            self.library.collection.pop("entity", None)
            await self.library.async_save_collection()

    async def step(self, previous: bool) -> None:
        if not self.entity_id:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="collection_unavailable")
        entity_id = self.entity_id
        self._entry_id(entity_id)
        await self.hass.services.async_call(
            COLLECTION, "select_previous" if previous else "select_next",
            {"entity_id": entity_id, "wrap": True}, blocking=True,
        )
        await self._update(entity_id)
        if self.error:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="show_photo")

    async def save(self, entity_id: str, item: str, gallery: str) -> str:
        self._member(entity_id, item)
        if gallery == COLLECTION_GALLERY or gallery not in self.library.galleries:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="gallery_missing")
        async with self._lock:
            if saved := self.saved_path(item):
                return saved
            cached = self._existing(item)
            raw = await self.runtime.api_client.get_image_bytes(cached, wake=True) if cached else None
            jpeg = raw or await self._jpeg(await self._read(entity_id, item))
            filename = _oriented_filename(self.entry, f"photo_{uuid4().hex}.jpg")
            if raw and cached and cached.endswith(("_L.jpg", "_P.jpg")):
                # The orientation option can have changed since the frame cached this copy.
                filename = filename[:-6] + cached[-6:]
            path = await self.library.async_upload_image(jpeg, filename, gallery, show_now=False)
            if not path:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="upload_image")
            if not _live(item):
                self.saved[_key(item)] = path
            try:
                await self._trim(CACHE_LIMIT)
            finally:
                await self.library.async_save_collection()
            return path
