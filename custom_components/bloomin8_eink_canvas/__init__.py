"""The BLOOMIN8 E-Ink Canvas integration."""
from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from io import BytesIO
import logging
import re
import unicodedata
from urllib.parse import urlparse
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageOps
import aiohttp

from homeassistant.components import media_source
from homeassistant.helpers.selector import MediaSelector
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_COMPONENT_LOADED, Platform, CONF_HOST, CONF_NAME
from homeassistant.core import Event, HomeAssistant, ServiceCall, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir
from homeassistant.helpers.service import async_extract_config_entry_ids, async_register_admin_service
from homeassistant.helpers.storage import Store
import homeassistant.helpers.config_validation as cv
from homeassistant.util import dt as dt_util

from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError, ServiceValidationError

from .coordinator import EinkCanvasDeviceInfoCoordinator, STORAGE_KEY_PREFIX, STORAGE_VERSION

from .api_client import EinkCanvasApiClient
from .schema import vol
from .library import FrameLibrary
from .media_input import MAX_FRAME_PIXELS, MAX_IMAGE_BYTES, download_image, open_image, read_resolved_image
from .const import (
    is_path_segment,
    supports_playlist_fixes,
    DOMAIN,
    DEFAULT_NAME,
    CONF_MAC_ADDRESS,
    CONF_BLUETOOTH_REACHED,
    normalize_bt_mac,
    CONF_ORIENTATION,
    CONF_FILL_MODE,
    CONF_CONTAIN_COLOR,
    DEFAULT_ORIENTATION,
    DEFAULT_FILL_MODE,
    DEFAULT_CONTAIN_COLOR,
    ORIENTATION_LANDSCAPE,
    FILL_MODE_AUTO,
    FILL_MODE_COVER,
    FILL_MODE_CONTAIN,
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
)

_LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .collection import CollectionFollower

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class RuntimeData:
    """Runtime data for BLOOMIN8 E-Ink Canvas integration."""

    frame_id: str
    api_client: EinkCanvasApiClient
    coordinator: EinkCanvasDeviceInfoCoordinator
    library: FrameLibrary | None = None
    follower: CollectionFollower | None = None
    _library_sync_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _shown_photo_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)

    def shown_photo_pending(self) -> bool:
        """Return whether a fresh frame read reports a photo that still needs a preview or match."""
        if self.library is None or self._shown_photo_lock.locked() or (path := self._confirmed_photo()) is None:
            return False
        # Local library notifications can also reach this listener.
        last = self.coordinator.last_successful_update
        if not isinstance(last, datetime):
            return False
        if dt_util.utcnow() - last > timedelta(seconds=max(self.api_client.max_idle_seconds, 10)):
            return False
        return self.library.shown_photo_pending(path)

    def _confirmed_photo(self) -> str | None:
        data = self.coordinator.data or {}
        if not self.coordinator.last_contact_success or data.get("playback_estimated"):
            return None
        path = data.get("image")
        return path if isinstance(path, str) else None

    async def async_sync_shown_photo(self, *, read_frame: bool = False) -> None:
        """Cache the latest confirmed photo, even if it changes during the download."""
        library = self.library
        if library is None:
            return
        async with self._shown_photo_lock:
            if read_frame:
                await self.coordinator.async_refresh()
            while (path := self._confirmed_photo()) is not None:
                await library.async_match_shown_photo(path)
                if (
                    path == self._confirmed_photo()
                    and await library.async_claim_preview_wake(path)
                    and path == self._confirmed_photo()
                    and await self.api_client.async_ensure_awake()
                ):
                    await self.coordinator.async_refresh()
                    continue
                if path == self._confirmed_photo():
                    return

    async def async_initialize_library(self, hass: HomeAssistant, entry: EinkCanvasConfigEntry) -> None:
        library = self.library
        if library is None or (library.synced and self.coordinator.playlists_cached):
            return
        async with self._library_sync_lock:
            needs_index = not library.synced
            if needs_index:
                await library.async_refresh(cache_previews=False, wake=True)
            try:
                if not self.coordinator.playlists_cached:
                    if not needs_index and not await self.api_client.async_ensure_awake():
                        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="asleep")
                    await self.coordinator.async_refresh_playlists()
            finally:
                if needs_index:
                    # Let browsing use the saved index while photo downloads finish.
                    entry.async_create_background_task(
                        hass, library.async_cache_missing_previews(), "BLOOMIN8 library previews",
                        eager_start=False,
                    )

    async def async_sync_library_if_online(self) -> None:
        if self.library is None or not self.library.synced or self._library_sync_lock.locked():
            return
        async with self._library_sync_lock:
            try:
                await self.library.async_refresh(wake=False)
                await self.coordinator.async_refresh_playlists()
            except HomeAssistantError as err:
                _LOGGER.debug("Could not sync the library during a playlist change: %s", err)

    async def async_refresh_library(self, *, wake: bool = True, initial: bool = False) -> int:
        if self.library is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="library_unavailable")
        async with self._library_sync_lock:
            if initial and self.library.synced:
                if not self.coordinator.playlists_cached:
                    if wake and not await self.api_client.async_ensure_awake():
                        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="asleep")
                    await self.coordinator.async_refresh_playlists()
                return await self.library.async_cache_missing_previews()
            missing = await self.library.async_refresh(wake=wake)
            await self.coordinator.async_refresh_playlists()
            # The refresh left the frame awake, so reading the photo on screen needs no wake.
            await self.async_sync_shown_photo(read_frame=True)
            return missing


# Extend ConfigEntry to type hint runtime_data
type EinkCanvasConfigEntry = ConfigEntry[RuntimeData]


async def async_stop_following(runtime: RuntimeData) -> None:
    if runtime.follower and runtime.follower.entity_id:
        await runtime.follower.stop()


# Supported platforms
PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.MEDIA_PLAYER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.UPDATE,
]


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Set up the BLOOMIN8 E-Ink Canvas component."""
    from .panel import async_setup_panel

    if "bluetooth" not in hass.config.components:
        @callback
        def clear_bluetooth_issue(event: Event) -> None:
            if event.data["component"] == "bluetooth":
                ir.async_delete_issue(hass, DOMAIN, "bluetooth_missing")
                cancel()

        cancel = hass.bus.async_listen(EVENT_COMPONENT_LOADED, clear_bluetooth_issue)
    _register_services(hass)
    await async_setup_panel(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: EinkCanvasConfigEntry) -> bool:
    if entry.version != 1:
        return False
    if entry.minor_version >= 9:
        return True

    registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(registry, entry.entry_id)
    for entity in entities:
        if (
            entity.platform == DOMAIN
            and (
                (entity.domain == Platform.BUTTON and entity.unique_id.endswith(("_next_image", "_whistle")))
                or (entity.domain == Platform.SENSOR and entity.unique_id.endswith(("_firmware_version", "_device_info", "_current_image", "_logs")))
            )
        ):
            registry.async_remove(entity.entity_id)
    if entry.minor_version >= 3:
        hass.config_entries.async_update_entry(entry, minor_version=9)
        return True

    data = dict(entry.data)
    options = dict(entry.options)
    for key in (CONF_ORIENTATION, CONF_FILL_MODE, CONF_CONTAIN_COLOR):
        if key in data:
            options.setdefault(key, data.pop(key))
    data.pop("ble_auto_wake", None)

    store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}.{entry.entry_id}")
    cached = await store.async_load()
    cached = cached or {}
    mac = normalize_bt_mac(cached.get("bt_mac")) or normalize_bt_mac(data.get(CONF_MAC_ADDRESS))
    if mac:
        data[CONF_MAC_ADDRESS] = mac
    else:
        data.pop(CONF_MAC_ADDRESS, None)
    name = cached.get("name") or data.get(CONF_NAME) or entry.title
    data[CONF_NAME] = name

    for entity in entities:
        if entity.domain == Platform.TEXT and entity.platform == DOMAIN:
            registry.async_remove(entity.entity_id)
    hass.config_entries.async_update_entry(entry, data=data, options=options, title=name, unique_id=mac or entry.unique_id, minor_version=9)
    return True


@callback
def _migrate_frame_ids(hass: HomeAssistant, entry: EinkCanvasConfigEntry, mac: str) -> None:
    devices = dr.async_get(hass)
    linked = dr.async_entries_for_config_entry(devices, entry.entry_id)
    identifier = (DOMAIN, mac)
    if any(identifier in device.identifiers for device in linked):
        return

    host = entry.data[CONF_HOST]
    old_identifier = (DOMAIN, host)
    device = next((item for item in linked if old_identifier in item.identifiers), None)
    if device is None and len(linked) == 1:
        # Reconfiguration may already have replaced the host in the config entry.
        device = linked[0]
        previous = [key for key in device.identifiers if key[0] == DOMAIN]
        if len(previous) != 1:
            return
        old_identifier = previous[0]

    entities = er.async_get(hass)
    old_prefix = f"eink_display_{old_identifier[1]}_"
    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        if entity.platform != DOMAIN or not entity.unique_id.startswith(old_prefix):
            continue
        suffix = entity.unique_id.removeprefix(old_prefix)
        new_id = f"eink_display_{mac}_{suffix}"
        if entities.async_get_entity_id(entity.domain, DOMAIN, new_id) is None:
            entities.async_update_entity(entity.entity_id, new_unique_id=new_id)

    if device is not None and devices.async_get_device(identifiers={identifier}) is None:
        devices.async_update_device(
            device.id, new_identifiers=(device.identifiers - {old_identifier}) | {identifier}
        )


async def async_setup_entry(hass: HomeAssistant, entry: EinkCanvasConfigEntry) -> bool:
    """Set up BLOOMIN8 E-Ink Canvas from a config entry."""
    host = entry.data[CONF_HOST]
    name = entry.data.get(CONF_NAME, DEFAULT_NAME)

    mac_address = normalize_bt_mac(entry.data.get(CONF_MAC_ADDRESS)) or ""
    frame_id = mac_address or host
    if mac_address:
        _migrate_frame_ids(hass, entry, mac_address)

    @callback
    def record_ble_connection(address: str) -> None:
        if entry.data.get(CONF_MAC_ADDRESS) == address and not entry.data.get(CONF_BLUETOOTH_REACHED):
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_BLUETOOTH_REACHED: True})

    @callback
    def record_host(host: str) -> None:
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_HOST: host})

    api_client = EinkCanvasApiClient(
        hass,
        host,
        mac_address=mac_address,
        on_ble_connected=record_ble_connection,
        on_host_changed=record_host,
    )

    # Centralize device-info fetching (no polling — push-only for battery savings).
    coordinator = EinkCanvasDeviceInfoCoordinator(
        hass,
        api_client=api_client,
        entry=entry,
    )

    api_client.on_woke = coordinator.async_frame_woke

    # Store runtime data early so platforms can reference it even if the device is asleep.
    library = FrameLibrary(hass, api_client, entry.entry_id, on_change=coordinator.async_update_listeners)
    runtime_data = RuntimeData(
        frame_id=frame_id, api_client=api_client, coordinator=coordinator, library=library
    )
    entry.runtime_data = runtime_data
    coordinator.sync_library_if_online = runtime_data.async_sync_library_if_online

    device_registry = dr.async_get(hass)

    @callback
    def _register_frame(info: dict[str, Any]) -> None:
        # Partial snapshots must preserve details learned on a previous wake.
        metadata: dict[str, Any] = {}
        for source, registry_key in (("version", "sw_version"), ("board_model", "hw_version"), ("sn", "serial_number")):
            value = info.get(source)
            if isinstance(value, str) and value.strip():
                metadata[registry_key] = value.strip()
        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, frame_id)},
            name=name,
            manufacturer="BLOOMIN8",
            model="E-Ink Canvas",
            **metadata,
        )

    @callback
    def _on_coordinator_update() -> None:
        if coordinator.data is not None:
            api_client.supports_gallery_spaces = supports_playlist_fixes(coordinator.data)
            if isinstance(idle := coordinator.data.get("max_idle"), int):
                api_client.max_idle_seconds = idle
            if not entry.data.get(CONF_MAC_ADDRESS) and (mac := normalize_bt_mac(coordinator.data.get("bt_mac"))):
                # An upgraded entry can receive its first device info after the frame wakes.
                hass.config_entries.async_update_entry(entry, unique_id=mac, data={**entry.data, CONF_MAC_ADDRESS: mac})
                hass.config_entries.async_schedule_reload(entry.entry_id)
            _register_frame(coordinator.data)
            if runtime_data.shown_photo_pending():
                # Fetch the artwork outside the coordinator listener.
                entry.async_create_background_task(
                    hass, runtime_data.async_sync_shown_photo(), "BLOOMIN8 shown photo", eager_start=False
                )

    entry.async_on_unload(coordinator.async_add_listener(_on_coordinator_update))

    # Load cached data from disk first (survives HA restarts).
    await coordinator.async_load_cached_data()
    await library.async_load()
    from .collection import CollectionFollower

    runtime_data.follower = CollectionFollower(hass, entry, library)
    # A saved snapshot or Bluetooth wake route lets the Library work while the frame sleeps.
    needs_first_contact = coordinator.data is None and not mac_address
    if needs_first_contact:
        await coordinator.async_refresh()
        if coordinator.data is None:
            raise ConfigEntryNotReady(translation_domain=DOMAIN, translation_key="first_contact")
    _register_frame(coordinator.data or {})

    # Set up platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    from .panel import async_show_panel

    await async_show_panel(hass)
    if not needs_first_contact:
        entry.async_create_background_task(
            hass, coordinator.async_refresh(), "BLOOMIN8 startup refresh", eager_start=False
        )

    return True


# ---------------------------------------------------------------------------
# Multi-device service infrastructure
# ---------------------------------------------------------------------------


async def _get_entries_from_service_call(
    hass: HomeAssistant,
    call: ServiceCall,
) -> list[EinkCanvasConfigEntry]:
    all_entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not call.data.keys() & {ATTR_ENTITY_ID, ATTR_DEVICE_ID, "area_id", "floor_id", "label_id"}:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="target_frame")
    names = [call.data[k] for k in ("gallery", "filename") if k in call.data]
    images = call.data.get("images", [])
    for image in images if isinstance(images, list) else [images]:
        if isinstance(image, dict) and "filename" in image:
            names.append(image["filename"])
    if not all(is_path_segment(name) for name in names):
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_name")

    entry_ids = await async_extract_config_entry_ids(call)
    entries = [entry for entry in all_entries if entry.entry_id in entry_ids]
    if not entries:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="target_frame")
    return entries


def _derive_filename_from_url(url: str) -> str:
    """Derive a safe-ish filename from a URL."""
    parsed = urlparse(url)
    name = (parsed.path or "").split("/")[-1]
    if not name:
        name = f"ha_{int(datetime.now().timestamp() * 1000)}.jpg"
    if "." not in name:
        name = f"{name}.jpg"
    return name


def _sanitize_filename(name: str) -> str:
    """Make a device-safe filename (ASCII-ish, no spaces, enforce .jpg)."""
    original = (name or "").strip()
    normalized = unicodedata.normalize("NFKD", original).encode("ascii", "ignore").decode("ascii")
    normalized = normalized.replace("/", "_").replace("\\", "_")
    normalized = re.sub(r"\s+", "_", normalized)
    normalized = re.sub(r"[^A-Za-z0-9._-]", "_", normalized)
    normalized = re.sub(r"_+", "_", normalized).strip("._-")

    if not normalized:
        normalized = f"ha_{int(datetime.now().timestamp() * 1000)}"

    lower = normalized.lower()
    if lower.endswith(".jpeg"):
        normalized = normalized[:-5] + ".jpg"
    elif not lower.endswith(".jpg"):
        if "." in normalized:
            normalized = normalized.rsplit(".", 1)[0]
        normalized = f"{normalized}.jpg"

    if len(normalized) > 80:
        stem, ext = normalized.rsplit(".", 1)
        normalized = f"{stem[:75]}.{ext}"

    return normalized


def _oriented_filename(entry: EinkCanvasConfigEntry, name: str) -> str:
    """Name a photo fitted to the canvas like the BLOOMIN8 app, which reads its orientation from _L or _P."""
    landscape = entry.options.get(CONF_ORIENTATION, DEFAULT_ORIENTATION) == ORIENTATION_LANDSCAPE
    stem = _sanitize_filename(name).rsplit(".", 1)[0]
    if stem.endswith(("_L", "_P")):
        stem = stem[:-2]
    return f"{stem[:73]}{'_L' if landscape else '_P'}.jpg"


def _looks_like_url(text: str) -> bool:
    """Check if text looks like a URL."""
    t = (text or "").strip()
    return t.startswith("http://") or t.startswith("https://")


def _decode_base64_image_bytes(value: Any) -> bytes:
    """Decode base64 that may include whitespace, missing padding, urlsafe alphabet or a data: URI."""
    text = ("" if value is None else str(value)).strip()
    if not text or len(text) > 2 * MAX_IMAGE_BYTES:
        raise ValueError("Invalid image data")

    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]

    text = "".join(text.split())

    pad = (-len(text)) % 4
    if pad:
        text = text + ("=" * pad)

    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        try:
            return base64.urlsafe_b64decode(text)
        except (binascii.Error, ValueError) as err:
            raise ValueError(f"invalid base64: {err}") from err


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    """Convert hex color string to RGB tuple."""
    hex_color = (hex_color or "").lstrip("#")
    if len(hex_color) != 6:
        return (255, 255, 255)
    try:
        return (
            int(hex_color[0:2], 16),
            int(hex_color[2:4], 16),
            int(hex_color[4:6], 16),
        )
    except ValueError:
        return (255, 255, 255)


def _convert_to_rgb(image: Image.Image) -> Image.Image:
    """Convert image to RGB, flattening alpha onto white background."""
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        background = Image.new("RGB", image.size, (255, 255, 255))
        if image.mode == "P":
            image = image.convert("RGBA")
        background.paste(image, mask=image.split()[-1])
        return background
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def _cover_image(
    image: Image.Image,
    target_width: int,
    target_height: int,
    crop: tuple[float, float, float] | None = None,
) -> Image.Image:
    """Scale and crop the image to fill the canvas."""
    if crop is not None:
        center_x, center_y, zoom = crop
        scale = max(target_width / image.width, target_height / image.height) * zoom
        width = min(image.width, target_width / scale)
        height = min(image.height, target_height / scale)
        left = min(max(0, center_x * image.width - width / 2), image.width - width)
        top = min(max(0, center_y * image.height - height / 2), image.height - height)
        return image.resize(
            (target_width, target_height), Image.Resampling.LANCZOS,
            box=(left, top, left + width, top + height),
        )
    return ImageOps.fit(image, (target_width, target_height), method=Image.Resampling.LANCZOS)


def _contain_image(
    image: Image.Image,
    target_width: int,
    target_height: int,
    bg_color: tuple[int, int, int],
) -> Image.Image:
    """Scale image to fit within target area, fill remaining with background color."""
    image_aspect = image.width / image.height
    target_aspect = target_width / target_height

    if image_aspect > target_aspect:
        scaled_width = target_width
        scaled_height = max(1, int(target_width / image_aspect))
    else:
        scaled_height = target_height
        scaled_width = max(1, int(target_height * image_aspect))

    scaled = image.resize((scaled_width, scaled_height), Image.Resampling.LANCZOS)
    background = Image.new("RGB", (target_width, target_height), bg_color)
    x_offset = (target_width - scaled_width) // 2
    y_offset = (target_height - scaled_height) // 2
    background.paste(scaled, (x_offset, y_offset))
    return background


def _process_with_orientation(
    image: Image.Image,
    screen_width: int,
    screen_height: int,
    orientation: str,
    fill_mode: str,
    contain_color: str,
    crop: tuple[float, float, float] | None = None,
) -> Image.Image:
    """Resize image to device resolution using same orientation/fill rules as media_player."""
    canvas_is_landscape = orientation == ORIENTATION_LANDSCAPE
    if canvas_is_landscape:
        target_width = screen_height
        target_height = screen_width
    else:
        target_width = screen_width
        target_height = screen_height

    image_is_landscape = image.width > image.height
    if fill_mode == FILL_MODE_AUTO:
        actual_fill_mode = FILL_MODE_COVER if (image_is_landscape == canvas_is_landscape) else FILL_MODE_CONTAIN
    else:
        actual_fill_mode = fill_mode

    if actual_fill_mode == FILL_MODE_COVER:
        processed = _cover_image(image, target_width, target_height, crop)
    else:
        processed = _contain_image(image, target_width, target_height, _hex_to_rgb(contain_color))

    if canvas_is_landscape:
        processed = processed.rotate(-90, expand=True)

    return processed


def _portrait_resolution(device_info: dict[str, Any] | None) -> tuple[int, int]:
    """Use physical dimensions in portrait order before applying the configured rotation."""
    info = device_info or {}
    try:
        width, height = int(info["width"]), int(info["height"])
        if width > 0 and height > 0 and width * height <= MAX_FRAME_PIXELS:
            return min(width, height), max(width, height)
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return 1200, 1600


async def _get_screen_resolution(
    hass: HomeAssistant,
    entry: EinkCanvasConfigEntry,
) -> tuple[int, int]:
    """Get screen resolution from device info, with safe fallback."""
    runtime_data = entry.runtime_data
    device_info = runtime_data.coordinator.data

    if not device_info:
        device_info = await runtime_data.coordinator.async_refresh_frame()

    return _portrait_resolution(device_info)

# The frame limits the complete multipart upload to 4 MiB. Leave room for its headers.
_MAX_UPLOAD_JPEG_BYTES = 4 * 1024 * 1024 - 1024


def _encode_upload_jpeg(image: Image.Image) -> bytes:
    for quality in range(95, 0, -5):
        out = BytesIO()
        image.save(out, format="JPEG", quality=quality)
        if out.tell() <= _MAX_UPLOAD_JPEG_BYTES:
            return out.getvalue()
    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="image_size")


async def _to_jpeg_bytes(
    hass: HomeAssistant,
    entry: EinkCanvasConfigEntry,
    raw: bytes,
    *,
    process: bool,
    screen_width: int,
    screen_height: int,
    fill_mode: str | None = None,
    apply_exif_orientation: bool = False,
    crop: tuple[float, float, float] | None = None,
) -> bytes:
    """Convert incoming bytes to JPEG (optionally resize/crop)."""
    orientation = entry.options.get(CONF_ORIENTATION, DEFAULT_ORIENTATION)
    if fill_mode is None:
        fill_mode = entry.options.get(CONF_FILL_MODE, DEFAULT_FILL_MODE)
    contain_color = entry.options.get(CONF_CONTAIN_COLOR, DEFAULT_CONTAIN_COLOR)

    def _work() -> bytes:
        with open_image(raw) as original:
            image = _convert_to_rgb(ImageOps.exif_transpose(original) if apply_exif_orientation else original)
            if process:
                image = _process_with_orientation(
                    image,
                    screen_width,
                    screen_height,
                    orientation,
                    fill_mode,
                    contain_color,
                    crop,
                )
            return _encode_upload_jpeg(image)

    return await hass.async_add_executor_job(_work)

# ---------------------------------------------------------------------------
# Service registration
# ---------------------------------------------------------------------------


def _register_services(hass: HomeAssistant) -> None:
    """Register device control services (called once, not per-entry)."""

    # ---------------------------------------------------------------------------
    # Per-entry helper functions
    # ---------------------------------------------------------------------------

    async def _resolve_raw_image_bytes_from_service_field(hass: HomeAssistant, value: Any) -> bytes:
        """Resolve raw image bytes from service field."""
        if isinstance(value, str) and _looks_like_url(value):
            return await download_image(hass, value)

        raw = _decode_base64_image_bytes(value)

        try:
            as_text = raw.decode("utf-8", errors="strict").strip()
        except UnicodeDecodeError:
            return raw

        if _looks_like_url(as_text):
            return await download_image(hass, as_text)

        return raw

    async def apply_to_frames(entries: list[EinkCanvasConfigEntry], action: Callable[[EinkCanvasConfigEntry], Awaitable[None]]) -> None:
        failures = []
        for entry in entries:
            try:
                await action(entry)
            except (HomeAssistantError, aiohttp.ClientError, OSError, ValueError) as err:
                if len(entries) == 1 and isinstance(err, HomeAssistantError):
                    raise
                failures.append(f"{entry.title}: {err}")
        if failures:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="frame_action",
                translation_placeholders={"detail": str(', '.join(failures))},
            )

    async def upload_photo(entries: list[EinkCanvasConfigEntry], call: ServiceCall, raw: bytes, filename: str) -> None:
        async def upload(entry: EinkCanvasConfigEntry) -> None:
            screen_w, screen_h = await _get_screen_resolution(hass, entry)
            try:
                jpeg = await _to_jpeg_bytes(
                    hass, entry, raw, process=call.data["process"], screen_width=screen_w, screen_height=screen_h,
                )
            except (ValueError, OSError, Image.DecompressionBombError):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="read_image") from None
            if call.data["show_now"]:
                await async_stop_following(entry.runtime_data)
            library = entry.runtime_data.library
            # Keep a requested filename so later actions can refer to it.
            generated = call.data["process"] and not call.data.get("filename")
            safe_filename = _oriented_filename(entry, filename) if generated else _sanitize_filename(filename)
            if library is None or not await library.async_upload_image(
                jpeg, safe_filename, gallery=call.data["gallery"], show_now=call.data["show_now"],
            ):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="upload_image")
            await entry.runtime_data.coordinator.async_request_refresh()

        await apply_to_frames(entries, upload)

    async def handle_upload_image_url(call: ServiceCall) -> None:
        entries = await _get_entries_from_service_call(hass, call)
        try:
            if media := call.data.get("media"):
                source_id = media["media_content_id"]
                title = media.get("metadata", {}).get("title")
                if media_source.is_media_source_id(source_id):
                    image = await media_source.async_get_media_image(hass, source_id)
                    if image is not None:
                        raw = image.content
                    else:
                        resolved = await media_source.async_resolve_media(hass, source_id, None)
                        raw = await read_resolved_image(hass, resolved)
                elif _looks_like_url(source_id):
                    raw = await download_image(hass, source_id)
                else:
                    raise ServiceValidationError(translation_domain=DOMAIN, translation_key="image_source")
            elif "url" in call.data:
                source_id = call.data["url"]
                title = None
                raw = await download_image(hass, source_id)
            else:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key="select_image")
        except ServiceValidationError:
            raise
        except Exception:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="read_image") from None
        filename = call.data.get("filename") or title or _derive_filename_from_url(source_id)
        await upload_photo(entries, call, raw, filename)

    async def handle_upload_images_multi(call: ServiceCall) -> None:
        """Upload multiple images in one request via /image/uploadMulti."""
        entries = await _get_entries_from_service_call(hass, call)
        gallery = call.data.get("gallery", "default")
        override = bool(call.data.get("override", False))
        process = bool(call.data.get("process", True))
        images_in = call.data.get("images")

        if not images_in:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="select_images")

        if isinstance(images_in, dict):
            images_list: list[Any] = [images_in]
        elif isinstance(images_in, list):
            images_list = images_in
        else:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="image_list")

        async def upload(entry: EinkCanvasConfigEntry) -> None:
            runtime_data = entry.runtime_data
            screen_w, screen_h = await _get_screen_resolution(hass, entry)
            prepared: list[tuple[str, bytes]] = []
            skipped = 0

            for idx, item in enumerate(images_list):
                try:
                    if not isinstance(item, dict):
                        skipped += 1
                        _LOGGER.warning(f"upload_images_multi: item #{idx} is not an object")
                        continue

                    item_filename = item.get("filename")
                    item_url = item.get("url")
                    image_data_b64 = item.get("image_data")

                    generated = process and not item_filename
                    if not item_filename:
                        if item_url:
                            item_filename = _derive_filename_from_url(str(item_url))
                        else:
                            item_filename = f"ha_{int(datetime.now().timestamp() * 1000)}_{idx}.jpg"

                    safe_item_filename = _sanitize_filename(str(item_filename))
                    if safe_item_filename != item_filename:
                        _LOGGER.debug("Normalized batch upload filename")
                    if generated:
                        safe_item_filename = _oriented_filename(entry, safe_item_filename)

                    if item_url:
                        raw = await download_image(hass, str(item_url))
                    elif image_data_b64:
                        normalized = "".join(str(image_data_b64).split())
                        if len(normalized) > 2 * MAX_IMAGE_BYTES:
                            raise ValueError("Image too large")
                        raw = base64.b64decode(normalized, validate=True)
                    else:
                        skipped += 1
                        _LOGGER.warning(f"upload_images_multi: item #{idx} missing 'url' or 'image_data'")
                        continue

                    jpeg = await _to_jpeg_bytes(hass, entry, raw, process=process, screen_width=screen_w, screen_height=screen_h)
                    prepared.append((safe_item_filename, jpeg))
                except Exception:
                    skipped += 1
                    _LOGGER.warning("Could not prepare batch image #%s", idx)

            if not prepared:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key="empty_batch")
            if runtime_data.library is None or not await runtime_data.library.async_upload_images_multi(
                prepared, gallery=gallery, override=override,
            ):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="incomplete_batch")
            await runtime_data.coordinator.async_request_refresh()
            if skipped:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="skipped_images",
                    translation_placeholders={"skipped": str(skipped)},
                )

        await apply_to_frames(entries, upload)

    async def handle_upload_image_data(call: ServiceCall) -> None:
        entries = await _get_entries_from_service_call(hass, call)
        try:
            raw = await _resolve_raw_image_bytes_from_service_field(hass, call.data["image_data"])
        except (aiohttp.ClientError, OSError, ValueError):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="read_image") from None
        filename = call.data.get("filename") or f"ha_{int(datetime.now().timestamp() * 1000)}.jpg"
        await upload_photo(entries, call, raw, filename)

    async def handle_upload_dithered_image_data(call: ServiceCall) -> None:
        entries = await _get_entries_from_service_call(hass, call)
        try:
            if len(call.data["dithered_image_data"]) > 2 * MAX_IMAGE_BYTES:
                raise ValueError("Frame data too large")
            raw = base64.b64decode("".join(call.data["dithered_image_data"].split()), validate=True)
        except ValueError as err:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="frame_data") from err

        if not raw or len(raw) > MAX_IMAGE_BYTES:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="frame_data")

        async def upload(entry: EinkCanvasConfigEntry) -> None:
            await async_stop_following(entry.runtime_data)
            if not await entry.runtime_data.api_client.upload_dithered_image_data(raw, call.data["filename"]):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_frame_data")
            await entry.runtime_data.coordinator.async_request_refresh()

        await apply_to_frames(entries, upload)

    async def handle_delete_image(call: ServiceCall) -> None:
        entries = await _get_entries_from_service_call(hass, call)

        async def delete(entry: EinkCanvasConfigEntry) -> None:
            path = f"/gallerys/{call.data['gallery']}/{call.data['filename']}"
            library = entry.runtime_data.library
            if library is None or (await library.async_delete_images([path]))["failed"]:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="delete_photo")

        await apply_to_frames(entries, delete)

    # ---------------------------------------------------------------------------
    # Service registration
    # ---------------------------------------------------------------------------

    services: list[tuple[str, Callable[[ServiceCall], Coroutine[Any, Any, None]], dict[Any, Any]]] = [
        (
            "upload_image_url",
            handle_upload_image_url,
            {
                vol.Exclusive("url", "source"): cv.url,
                vol.Exclusive("media", "source"): MediaSelector({"accept": ["image/*"]}),
                vol.Optional("filename"): cv.string,
                vol.Optional("gallery", default="default"): cv.string,
                vol.Optional("show_now", default=True): cv.boolean,
                vol.Optional("process", default=True): cv.boolean,
            },
        ),
        (
            "upload_image_data",
            handle_upload_image_data,
            {
                vol.Required("image_data"): cv.string,
                vol.Optional("filename"): cv.string,
                vol.Optional("gallery", default="default"): cv.string,
                vol.Optional("show_now", default=True): cv.boolean,
                vol.Optional("process", default=True): cv.boolean,
            },
        ),
        (
            "upload_images_multi",
            handle_upload_images_multi,
            {
                vol.Required("images"): vol.Any(cv.ensure_list, dict),
                vol.Optional("gallery", default="default"): cv.string,
                vol.Optional("override", default=False): cv.boolean,
                vol.Optional("process", default=True): cv.boolean,
            },
        ),
        (
            "upload_dithered_image_data",
            handle_upload_dithered_image_data,
            {
                vol.Required("dithered_image_data"): cv.string,
                vol.Required("filename"): cv.string,
            },
        ),
        (
            "delete_image",
            handle_delete_image,
            {
                vol.Required("filename"): cv.string,
                vol.Optional("gallery", default="default"): cv.string,
            },
        ),
    ]

    for service_name, handler, schema in services:
        # Use ALLOW_EXTRA so that Home Assistant's automatic entity_id/device_id
        # fields (injected when using `target` in services.yaml) are accepted.
        async_register_admin_service(
            hass, DOMAIN,
            service_name,
            handler,
            schema=vol.Schema(schema, extra=vol.ALLOW_EXTRA),
        )


async def async_unload_entry(hass: HomeAssistant, entry: EinkCanvasConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok and not any(
        other.entry_id != entry.entry_id for other in hass.config_entries.async_loaded_entries(DOMAIN)
    ):
        from .panel import async_hide_panel

        async_hide_panel(hass)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: EinkCanvasConfigEntry) -> None:
    """Remove cached gallery data for the removed frame."""
    runtime = getattr(entry, "runtime_data", None)
    if runtime is not None and runtime.library is not None:
        await runtime.library.async_remove()
    else:
        await FrameLibrary(hass, EinkCanvasApiClient(hass, entry.data[CONF_HOST]), entry.entry_id).async_remove()
    await Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}.{entry.entry_id}").async_remove()
    if not any(other.entry_id != entry.entry_id for other in hass.config_entries.async_entries(DOMAIN)):
        ir.async_delete_issue(hass, DOMAIN, "bluetooth_missing")
