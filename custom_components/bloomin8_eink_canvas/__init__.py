"""The BLOOMIN8 E-Ink Canvas integration."""
from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass, field
from io import BytesIO
import logging
import re
import unicodedata
from urllib.parse import urlparse
import zlib
import voluptuous as vol
from datetime import datetime
from typing import Any, Callable, TypeAlias

from PIL import Image, ImageOps
import aiohttp
import async_timeout

from homeassistant.components import media_source
from homeassistant.components.media_player.browse_media import async_process_play_media_url
from homeassistant.helpers.selector import MediaSelector
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform, CONF_HOST, CONF_NAME
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.storage import Store
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .coordinator import EinkCanvasDeviceInfoCoordinator, STORAGE_KEY_PREFIX, STORAGE_VERSION

from .api_client import EinkCanvasApiClient
from .library import FrameLibrary
from .const import (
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
    RIPPLE_NAME,
    SERVICE_NAMES,
)

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class RuntimeData:
    """Runtime data for BLOOMIN8 E-Ink Canvas integration."""

    frame_id: str
    api_client: EinkCanvasApiClient
    coordinator: EinkCanvasDeviceInfoCoordinator
    unsub_coordinator_listener: Callable[[], None] | None = None
    library: FrameLibrary | None = None
    _library_sync_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)

    async def async_initialize_library(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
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
                        raise HomeAssistantError("The frame is asleep or unreachable.")
                    await self.coordinator.async_refresh_playlists()
            finally:
                if needs_index:
                    # Let browsing use the saved index while photo downloads finish.
                    entry.async_create_background_task(
                        hass, library.async_cache_missing_previews(), "BLOOMIN8 library previews",
                        eager_start=False,
                    )

    async def async_refresh_library(self, *, wake: bool = True, initial: bool = False) -> int:
        if self.library is None:
            raise HomeAssistantError("Frame library is unavailable.")
        async with self._library_sync_lock:
            if initial and self.library.synced:
                if not self.coordinator.playlists_cached:
                    if wake and not await self.api_client.async_ensure_awake():
                        raise HomeAssistantError("The frame is asleep or unreachable.")
                    await self.coordinator.async_refresh_playlists()
                return await self.library.async_cache_missing_previews()
            missing = await self.library.async_refresh(wake=wake)
            await self.coordinator.async_refresh_playlists()
            return missing


# Extend ConfigEntry to type hint runtime_data
EinkCanvasConfigEntry: TypeAlias = ConfigEntry


# Supported platforms
PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.MEDIA_PLAYER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.UPDATE,
]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the BLOOMIN8 E-Ink Canvas component."""
    from .panel import async_setup_panel

    await async_setup_panel(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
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

    cached = await Store(hass, STORAGE_VERSION, f"{STORAGE_KEY_PREFIX}.{entry.entry_id}").async_load()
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

    # Store runtime data early so platforms can reference it even if the device is asleep.
    library = FrameLibrary(hass, api_client, entry.entry_id, on_change=coordinator.async_update_listeners)
    runtime_data = RuntimeData(
        frame_id=frame_id, api_client=api_client, coordinator=coordinator, library=library
    )
    entry.runtime_data = runtime_data

    # Store runtime data in hass.data for multi-device service lookup
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = runtime_data

    device_registry = dr.async_get(hass)

    @callback
    def _register_frame(info: dict) -> None:
        # Partial snapshots must preserve details learned on a previous wake.
        metadata = {}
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
            if isinstance(idle := coordinator.data.get("max_idle"), int):
                api_client.max_idle_seconds = idle
            if not entry.data.get(CONF_MAC_ADDRESS) and (mac := normalize_bt_mac(coordinator.data.get("bt_mac"))):
                # An upgraded entry can receive its first device info after the frame wakes.
                hass.config_entries.async_update_entry(entry, unique_id=mac, data={**entry.data, CONF_MAC_ADDRESS: mac})
                hass.config_entries.async_schedule_reload(entry.entry_id)
            _register_frame(coordinator.data)

    runtime_data.unsub_coordinator_listener = coordinator.async_add_listener(_on_coordinator_update)

    # Load cached data from disk first (survives HA restarts).
    await coordinator.async_load_cached_data()
    await library.async_load()
    _register_frame(coordinator.data or {})

    # Register services (only once, on first entry)
    if not hass.services.has_service(DOMAIN, "upload_image_url"):
        _register_services(hass)

    # Set up platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    from .panel import async_show_panel

    await async_show_panel(hass)
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), "BLOOMIN8 startup refresh", eager_start=False
    )

    return True


# ---------------------------------------------------------------------------
# Multi-device service infrastructure
# ---------------------------------------------------------------------------


def _get_entries_from_service_call(
    hass: HomeAssistant,
    call: ServiceCall,
) -> list[EinkCanvasConfigEntry]:
    """Resolve service call targets to config entries.

    If no target is specified (entity_id/device_id), returns all loaded entries
    (backwards-compatible behavior) and logs a warning.
    """
    entity_ids: list[str] | None = call.data.get(ATTR_ENTITY_ID)
    device_ids: list[str] | None = call.data.get(ATTR_DEVICE_ID)

    # Normalize to lists
    if entity_ids is not None and not isinstance(entity_ids, list):
        entity_ids = [entity_ids]
    if device_ids is not None and not isinstance(device_ids, list):
        device_ids = [device_ids]

    # No target specified -> all entries (backwards-compatible)
    if not entity_ids and not device_ids:
        all_entries = [
            e
            for e in hass.config_entries.async_entries(DOMAIN)
            if e.entry_id in hass.data.get(DOMAIN, {})
        ]
        if len(all_entries) > 1:
            _LOGGER.warning(
                "No target specified for service %s; applying to all %d devices",
                call.service,
                len(all_entries),
            )
        return all_entries

    entry_ids: set[str] = set()

    if entity_ids:
        entity_registry = er.async_get(hass)
        for entity_id in entity_ids:
            if entity := entity_registry.async_get(entity_id):
                if entity.config_entry_id:
                    entry_ids.add(entity.config_entry_id)

    if device_ids:
        device_registry = dr.async_get(hass)
        for device_id in device_ids:
            if device := device_registry.async_get(device_id):
                for eid in device.config_entries:
                    entry_ids.add(eid)

    entries: list[EinkCanvasConfigEntry] = []
    domain_data = hass.data.get(DOMAIN, {})
    for entry_id in entry_ids:
        if entry_id in domain_data:
            entry = hass.config_entries.async_get_entry(entry_id)
            if entry:
                entries.append(entry)

    return entries


def _get_runtime_data(hass: HomeAssistant, entry: EinkCanvasConfigEntry) -> RuntimeData:
    """Get runtime data for an entry from hass.data."""
    return hass.data[DOMAIN][entry.entry_id]


# ---------------------------------------------------------------------------
# Stateless helper functions (moved out of closure)
# ---------------------------------------------------------------------------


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


def _looks_like_url(text: str) -> bool:
    """Check if text looks like a URL."""
    t = (text or "").strip()
    return t.startswith("http://") or t.startswith("https://")


_MAX_RIPPLE_BYTES = 16 * 1024 * 1024


def _ripple_name_from_source(source: str) -> str:
    """Name an effect after its file, without .gz or .bin."""
    name = urlparse(source).path.rsplit("/", 1)[-1]
    while name.lower().endswith((".gz", ".bin")):
        name = name.rsplit(".", 1)[0]
    return name


def _read_ripple_file(path: str) -> bytes:
    with open(path, "rb") as file:
        return file.read(_MAX_RIPPLE_BYTES + 1)


def _ripple_payload_size(data: bytes) -> int:
    """Return the effect's uncompressed size, checking that gzip data is complete."""
    if data[:2] != b"\x1f\x8b":
        size = len(data)
    else:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        size = len(decoder.decompress(data, _MAX_RIPPLE_BYTES + 1))
        if not decoder.eof and size <= _MAX_RIPPLE_BYTES:
            raise ValueError("the gzip data is incomplete")
    if size > _MAX_RIPPLE_BYTES:
        raise ValueError("it is larger than 16 MiB")
    return size


def _decode_base64_image_bytes(value: Any) -> bytes:
    """Decode base64 that may include whitespace, missing padding, urlsafe alphabet or a data: URI."""
    text = ("" if value is None else str(value)).strip()
    if not text:
        raise ValueError("empty image_data")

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
    image_aspect = image.width / image.height
    target_aspect = target_width / target_height

    if image_aspect > target_aspect:
        scaled_height = target_height
        scaled_width = int(target_height * image_aspect)
    else:
        scaled_width = target_width
        scaled_height = int(target_width / image_aspect)

    scaled = image.resize((scaled_width, scaled_height), Image.Resampling.LANCZOS)
    x_offset = (scaled_width - target_width) // 2
    y_offset = (scaled_height - target_height) // 2
    return scaled.crop((x_offset, y_offset, x_offset + target_width, y_offset + target_height))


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
        scaled_height = int(target_width / image_aspect)
    else:
        scaled_height = target_height
        scaled_width = int(target_height * image_aspect)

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


def _portrait_resolution(device_info: dict | None) -> tuple[int, int]:
    """Use physical dimensions in portrait order before applying the configured rotation."""
    info = device_info or {}
    try:
        width, height = int(info["width"]), int(info["height"])
        if width > 0 and height > 0 and (Image.MAX_IMAGE_PIXELS is None or width * height <= Image.MAX_IMAGE_PIXELS):
            return min(width, height), max(width, height)
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return 1200, 1600


async def _get_screen_resolution(
    hass: HomeAssistant,
    entry: EinkCanvasConfigEntry,
) -> tuple[int, int]:
    """Get screen resolution from device info, with safe fallback."""
    runtime_data = _get_runtime_data(hass, entry)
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
    raise HomeAssistantError("This image is too large for the frame. Reduce its dimensions and try again.")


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
        try:
            image = Image.open(BytesIO(raw))
        except Exception as err:
            head = raw[:32]
            head_hex = head.hex()
            raise ValueError(
                f"Input is not a supported image (len={len(raw)}, head_hex={head_hex}). "
                "Provide base64 of an actual PNG/JPEG/WebP/etc., or use upload_dithered_image_data for raw data."
            ) from err
        if apply_exif_orientation:
            image = ImageOps.exif_transpose(image)
        image = _convert_to_rgb(image)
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

    async def _download_bytes(hass: HomeAssistant, url: str) -> bytes:
        """Download bytes from a URL."""
        session = async_get_clientsession(hass)
        async with async_timeout.timeout(30):
            async with session.get(url, allow_redirects=True) as resp:
                if resp.status != 200:
                    raise ValueError(f"download failed ({resp.status})")
                return await resp.read()

    async def _resolve_raw_image_bytes_from_service_field(hass: HomeAssistant, value: Any) -> bytes:
        """Resolve raw image bytes from service field."""
        if isinstance(value, str) and _looks_like_url(value):
            return await _download_bytes(hass, value)

        raw = _decode_base64_image_bytes(value)

        try:
            as_text = raw.decode("utf-8", errors="strict").strip()
        except UnicodeDecodeError:
            return raw

        if _looks_like_url(as_text):
            return await _download_bytes(hass, as_text)

        return raw

    # ---------------------------------------------------------------------------
    # Service handlers (iterate over targeted entries)
    # ---------------------------------------------------------------------------

    async def handle_upload_image_url(call: ServiceCall) -> None:
        entries = _get_entries_from_service_call(hass, call)
        if not entries:
            return
        if media := call.data.get("media"):
            source_id = media["media_content_id"]
            title = media.get("metadata", {}).get("title")
            if media_source.is_media_source_id(source_id):
                image = await media_source.async_get_media_image(hass, source_id)
                if image is not None:
                    raw = image.content
                else:
                    resolved = await media_source.async_resolve_media(hass, source_id, None)
                    if resolved.path is not None:
                        raw = await hass.async_add_executor_job(resolved.path.read_bytes)
                    else:
                        url = async_process_play_media_url(hass, resolved.url)
                        raw = await _download_bytes(hass, url)
            elif _looks_like_url(source_id):
                raw = await _download_bytes(hass, source_id)
            else:
                raise ServiceValidationError("Select an image from a media source or web URL.")
        elif "url" in call.data:
            source_id = call.data["url"]
            title = None
            raw = await _download_bytes(hass, source_id)
        else:
            raise ServiceValidationError("Select an image or enter its URL.")

        gallery = call.data.get("gallery", "default")
        filename = call.data.get("filename") or title or _derive_filename_from_url(source_id)
        safe_filename = _sanitize_filename(filename)
        show_now = bool(call.data.get("show_now", True))
        process = bool(call.data.get("process", True))

        for entry in entries:
            runtime_data = _get_runtime_data(hass, entry)
            if safe_filename != filename:
                _LOGGER.warning(f"Filename sanitized: '{filename}' -> '{safe_filename}'")
            try:
                screen_w, screen_h = await _get_screen_resolution(hass, entry)
                jpeg = await _to_jpeg_bytes(hass, entry, raw, process=process, screen_width=screen_w, screen_height=screen_h)
                uploaded_path = await runtime_data.library.async_upload_image(
                    jpeg,
                    safe_filename,
                    gallery=gallery,
                    show_now=show_now,
                )
                if uploaded_path:
                    _LOGGER.debug(f"Uploaded image from URL to {uploaded_path}")
                    await runtime_data.coordinator.async_request_refresh()
                else:
                    _LOGGER.error("Frame rejected the image upload")
            except Exception as err:
                _LOGGER.exception("Error in upload_image_url service: %s", err)
                _LOGGER.error(f"Upload image URL failed: {err}")

    async def handle_upload_images_multi(call: ServiceCall) -> None:
        """Upload multiple images in one request via /image/uploadMulti."""
        entries = _get_entries_from_service_call(hass, call)
        gallery = call.data.get("gallery", "default")
        override = bool(call.data.get("override", False))
        process = bool(call.data.get("process", True))
        images_in = call.data.get("images")

        if not images_in:
            _LOGGER.error("Missing images for upload_images_multi")
            return

        if isinstance(images_in, dict):
            images_list: list[Any] = [images_in]
        elif isinstance(images_in, list):
            images_list = images_in
        else:
            _LOGGER.error("Field 'images' must be a list or an object")
            return

        for entry in entries:
            runtime_data = _get_runtime_data(hass, entry)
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

                    if not item_filename:
                        if item_url:
                            item_filename = _derive_filename_from_url(str(item_url))
                        else:
                            item_filename = f"ha_{int(datetime.now().timestamp() * 1000)}_{idx}.jpg"

                    safe_item_filename = _sanitize_filename(str(item_filename))
                    if safe_item_filename != item_filename:
                        _LOGGER.warning(f"upload_images_multi: filename sanitized: '{item_filename}' -> '{safe_item_filename}'")

                    if item_url:
                        raw = await _download_bytes(hass, str(item_url))
                    elif image_data_b64:
                        normalized = "".join(str(image_data_b64).split())
                        raw = base64.b64decode(normalized, validate=True)
                    else:
                        skipped += 1
                        _LOGGER.warning(f"upload_images_multi: item #{idx} missing 'url' or 'image_data'")
                        continue

                    jpeg = await _to_jpeg_bytes(hass, entry, raw, process=process, screen_width=screen_w, screen_height=screen_h)
                    prepared.append((safe_item_filename, jpeg))
                except Exception as err:
                    skipped += 1
                    _LOGGER.exception("upload_images_multi: failed to prepare item #%s: %s", idx, err)
                    _LOGGER.warning(f"upload_images_multi: failed to prepare item #{idx}: {err}")

            if not prepared:
                _LOGGER.error("upload_images_multi: no valid images to upload")
                continue

            success = await runtime_data.library.async_upload_images_multi(prepared, gallery=gallery, override=override)
            if success:
                _LOGGER.debug(f"Submitted {len(prepared)} images via uploadMulti to gallery '{gallery}' (skipped={skipped})")
                try:
                    await runtime_data.coordinator.async_request_refresh()
                except Exception:
                    _LOGGER.debug("Post-action refresh failed (device may be asleep)")
            else:
                _LOGGER.error(f"The frame did not confirm every file in the batch for gallery '{gallery}' (prepared={len(prepared)}, skipped={skipped})")

    async def handle_upload_image_data(call: ServiceCall) -> None:
        """Upload an image provided as base64-encoded bytes."""
        entries = _get_entries_from_service_call(hass, call)
        image_data_b64 = call.data["image_data"]
        gallery = call.data.get("gallery", "default")
        filename = call.data.get("filename") or f"ha_{int(datetime.now().timestamp() * 1000)}.jpg"
        safe_filename = _sanitize_filename(filename)
        show_now = bool(call.data.get("show_now", True))
        process = bool(call.data.get("process", True))

        for entry in entries:
            runtime_data = _get_runtime_data(hass, entry)
            if safe_filename != filename:
                _LOGGER.warning(f"Filename sanitized: '{filename}' -> '{safe_filename}'")

            try:
                raw = await _resolve_raw_image_bytes_from_service_field(hass, image_data_b64)
            except Exception as err:
                _LOGGER.error(f"Invalid image_data (expected base64 or URL): {err}")
                continue

            try:
                screen_w, screen_h = await _get_screen_resolution(hass, entry)
                jpeg = await _to_jpeg_bytes(hass, entry, raw, process=process, screen_width=screen_w, screen_height=screen_h)
                uploaded_path = await runtime_data.library.async_upload_image(
                    jpeg,
                    safe_filename,
                    gallery=gallery,
                    show_now=show_now,
                )
                if uploaded_path:
                    _LOGGER.debug(f"Uploaded image data to {uploaded_path}")
                    await runtime_data.coordinator.async_request_refresh()
                else:
                    _LOGGER.error(f"Upload failed for image data: {safe_filename}")
            except Exception as err:
                _LOGGER.exception("Error in upload_image_data service: %s", err)
                _LOGGER.error(f"Upload image data failed: {err}")

    async def handle_upload_dithered_image_data(call: ServiceCall) -> None:
        """Upload dithered raw image data (advanced)."""
        entries = _get_entries_from_service_call(hass, call)
        dithered_b64 = call.data["dithered_image_data"]
        filename = call.data["filename"]

        try:
            normalized = "".join(str(dithered_b64).split())
            raw = base64.b64decode(normalized, validate=True)
        except Exception:
            _LOGGER.error("Invalid base64 in dithered_image_data")
            return

        for entry in entries:
            runtime_data = _get_runtime_data(hass, entry)
            success = await runtime_data.api_client.upload_dithered_image_data(raw, filename)
            if success:
                _LOGGER.debug(f"Uploaded dithered image data: {filename}")
                try:
                    await runtime_data.coordinator.async_request_refresh()
                except Exception:
                    _LOGGER.debug("Post-action refresh failed (device may be asleep)")
            else:
                _LOGGER.error(f"Dithered image data upload failed: {filename}")

    async def handle_delete_image(call: ServiceCall) -> None:
        """Delete an image from a gallery."""
        entries = _get_entries_from_service_call(hass, call)
        filename = call.data.get("filename") or call.data.get("image")
        gallery = call.data.get("gallery", "default")

        if not filename:
            _LOGGER.error("Missing filename for delete_image")
            return

        for entry in entries:
            runtime_data = _get_runtime_data(hass, entry)
            success = await runtime_data.api_client.delete_image(filename, gallery=gallery)
            if success:
                _LOGGER.debug(f"Deleted image: {gallery}/{filename}")
            else:
                _LOGGER.error(f"Delete image failed: {gallery}/{filename}")

    async def handle_upload_ripple(call: ServiceCall) -> None:
        """Install a refresh effect (ripple) file on the targeted frames."""
        entries = _get_entries_from_service_call(hass, call)
        if not entries:
            return
        if path := call.data.get("file_path"):
            if not hass.config.is_allowed_path(path):
                raise ServiceValidationError(
                    f"Home Assistant may not read {path}. Add its folder to allowlist_external_dirs."
                )
            source = path
            try:
                data = await hass.async_add_executor_job(_read_ripple_file, path)
            except OSError as err:
                raise ServiceValidationError(f"Could not read {path}: {err}") from err
        elif url := call.data.get("url"):
            source = url
            try:
                data = await _download_bytes(hass, async_process_play_media_url(hass, url))
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                raise HomeAssistantError(f"Could not download {url}: {err}") from err
        else:
            raise ServiceValidationError("Enter the effect file's URL or path.")

        name = call.data.get("name") or _ripple_name_from_source(source)
        if not RIPPLE_NAME.fullmatch(name):
            raise ServiceValidationError(
                f"'{name}' can't be an effect name. Use 1 to 32 letters, digits, '_' or '-'."
            )
        try:
            size = await hass.async_add_executor_job(_ripple_payload_size, data)
        except (ValueError, zlib.error) as err:
            raise ServiceValidationError(f"The effect file can't be used: {err}") from err

        for entry in entries:
            runtime_data = _get_runtime_data(hass, entry)
            info = runtime_data.coordinator.data or {}
            width, height = info.get("width"), info.get("height")
            if type(width) is int and type(height) is int and size < width * height:
                raise ServiceValidationError(
                    f"The effect has {size} bytes, fewer than the {width}x{height} screen's pixels. "
                    "It was probably made for a smaller frame."
                )
            state = await runtime_data.api_client.get_ripples()
            if state is None:
                raise HomeAssistantError("Could not read the frame's effects. The frame may be asleep.")
            names = [item["name"] for item in state["items"]]
            limit = state.get("max")
            if name not in names and type(limit) is int and len(names) >= limit:
                raise ServiceValidationError(
                    f"The frame already holds {len(names)} effects, its maximum. Delete one first."
                )
            await runtime_data.api_client.upload_ripple(name, data)
            if call.data.get("activate") and not await runtime_data.api_client.set_current_ripple(name):
                raise HomeAssistantError(f"{name} was installed but could not be made the active effect.")
            await runtime_data.coordinator.async_refresh_ripples(wake=False)

    async def handle_delete_ripple(call: ServiceCall) -> None:
        """Remove a refresh effect (ripple) from the targeted frames."""
        name = call.data["name"]
        for entry in _get_entries_from_service_call(hass, call):
            runtime_data = _get_runtime_data(hass, entry)
            if not await runtime_data.api_client.delete_ripple(name):
                raise HomeAssistantError(f"The frame could not delete the {name} effect.")
            await runtime_data.coordinator.async_refresh_ripples(wake=False)

    # ---------------------------------------------------------------------------
    # Service registration
    # ---------------------------------------------------------------------------

    services: list[tuple[str, Any, dict]] = [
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
        (
            "upload_ripple",
            handle_upload_ripple,
            {
                vol.Exclusive("url", "source"): cv.string,
                vol.Exclusive("file_path", "source"): cv.string,
                vol.Optional("name"): cv.string,
                vol.Optional("activate", default=False): cv.boolean,
            },
        ),
        (
            "delete_ripple",
            handle_delete_ripple,
            {vol.Required("name"): cv.string},
        ),
    ]

    for service_name, handler, schema in services:
        # Use ALLOW_EXTRA so that Home Assistant's automatic entity_id/device_id
        # fields (injected when using `target` in services.yaml) are accepted.
        hass.services.async_register(
            DOMAIN,
            service_name,
            handler,
            schema=vol.Schema(schema, extra=vol.ALLOW_EXTRA),
        )


async def async_unload_entry(hass: HomeAssistant, entry: EinkCanvasConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        # Detach coordinator listener (if any).
        runtime_data = getattr(entry, "runtime_data", None)
        if runtime_data is not None and getattr(runtime_data, "unsub_coordinator_listener", None):
            try:
                runtime_data.unsub_coordinator_listener()  # type: ignore[misc]
            except Exception:
                _LOGGER.debug("Failed to unsubscribe coordinator listener", exc_info=True)

        # Remove this entry from hass.data
        if DOMAIN in hass.data and entry.entry_id in hass.data[DOMAIN]:
            hass.data[DOMAIN].pop(entry.entry_id)

        # Only remove services when the last entry is unloaded
        if not hass.data.get(DOMAIN):
            from .panel import async_hide_panel

            async_hide_panel(hass)
            for service in SERVICE_NAMES:
                if hass.services.has_service(DOMAIN, service):
                    hass.services.async_remove(DOMAIN, service)
            hass.data.pop(DOMAIN, None)

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: EinkCanvasConfigEntry) -> None:
    """Remove cached gallery data for the removed frame."""
    runtime = getattr(entry, "runtime_data", None)
    if runtime is not None and runtime.library is not None:
        await runtime.library.async_remove()
    else:
        await FrameLibrary(hass, EinkCanvasApiClient(hass, entry.data[CONF_HOST]), entry.entry_id).async_remove()
