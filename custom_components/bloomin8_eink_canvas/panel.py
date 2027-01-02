"""Home Assistant panel for the frame's local media library."""

from __future__ import annotations

from typing import Any

import json
import re
import zlib
from pathlib import Path
from zipfile import ZipFile

from aiohttp import web
from aiohttp.web_request import FileField
from .schema import vol

from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import KEY_HASS, HomeAssistantView, StaticPathConfig, require_admin
from homeassistant.components.media_player import MediaPlayerEntity
from homeassistant.components.media_player.const import DATA_COMPONENT
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.hass_dict import HassKey

from . import EinkCanvasConfigEntry, RuntimeData, async_stop_following, _sanitize_filename, _portrait_resolution, _to_jpeg_bytes
from .playlist_timing import MAX_FRAME_TIME
from .media_input import MAX_IMAGE_BYTES
from .const import (
    CONF_CONTAIN_COLOR,
    CONF_FILL_MODE,
    CONF_ORIENTATION,
    DEFAULT_CONTAIN_COLOR,
    DEFAULT_FILL_MODE,
    DEFAULT_ORIENTATION,
    ORIENTATION_LANDSCAPE,
    DOMAIN,
    MAX_RIPPLE_BYTES,
    RIPPLE_NAME,
    FILL_MODE_COVER,
    is_path_segment,
    supports_playlist_fixes,
)
from .library import COLLECTION_GALLERY, PREVIEW_MEDIA_TYPE, FrameLibrary

_PANEL_PATH = "bloomin8"
_ASSET_URL = f"/{DOMAIN}_panel"
_MODULE_URL: HassKey[str] = HassKey(f"{DOMAIN}.panel_module_url")
_ENTRY: dict[str | vol.Marker, Any] = {vol.Required("entry_id"): str}
_NAME = vol.All(str, vol.Strip, vol.Length(min=1))


def _segment(value: str) -> str:
    if not is_path_segment(value):
        raise vol.Invalid("Expected a gallery name or image filename")
    return value


def _image_path(value: str) -> str:
    parts = value.split("/")
    if len(parts) != 4 or parts[:2] != ["", "gallerys"]:
        raise vol.Invalid("Expected an image in a gallery on the frame")
    _segment(parts[2])
    _segment(parts[3])
    return value


_RIPPLE_NAME = vol.All(str, vol.Match(rf"^{RIPPLE_NAME.pattern}\Z"))
_PRESET_EXTENSIONS = {"EL100UF1": ".bin", "EL285TW2": ".gz"}
_RIPPLE_PRESETS = {
    f"{name}_by_keckrich": name for name in (
        "Center_Rings", "Diamond_Steps", "Flower_Outline", "Four_Ripples", "Heart",
        "Rain_Curtain", "Sand_Dissolve", "Spinning_Spiral", "Spiral_Vortex", "Twin_Spiral",
    )
}
_10_INCH_RIPPLE_PRESETS = {f"{name}_by_Aircoookie": name for name in ("Akemi", "Home_Assistant")}
_MODEL_RIPPLE_PRESETS = {
    "EL100UF1": _RIPPLE_PRESETS | _10_INCH_RIPPLE_PRESETS,
    "EL285TW2": _RIPPLE_PRESETS,
}
# The 13.3-inch frames have no ripple endpoint.
_MODELS_WITHOUT_RIPPLES = {"EL133UF1", "EL133UF3", "HT133A01"}
_IMAGE_PATH = vol.All(str, _image_path)
_GALLERY = vol.All(_NAME, _segment)
# Keep the exact destination name so validation can also reject spaces at its ends.
_PLAYLIST_NAME = vol.All(str, vol.Length(min=1))
_PLAYLIST = vol.Any(
    {
        vol.Required("name"): _PLAYLIST_NAME,
        vol.Required("type"): "duration",
        vol.Required("list"): [
            {
                vol.Required("name"): _IMAGE_PATH,
                vol.Required("duration"): vol.All(int, vol.Range(min=0, max=MAX_FRAME_TIME)),
            }
        ],
    },
    {
        vol.Required("name"): _PLAYLIST_NAME,
        vol.Required("type"): "time",
        vol.Optional("time_offset"): int,
        vol.Required("list"): [{vol.Required("name"): _IMAGE_PATH, vol.Required("time"): _NAME}],
    },
)


async def async_setup_panel(hass: HomeAssistant) -> None:
    directory = Path(__file__).parent / "panel"
    revision = await hass.async_add_executor_job(
        lambda: max((directory / asset).stat().st_mtime_ns for asset in ("panel.js", "panel.css"))
    )
    await hass.http.async_register_static_paths(
        [StaticPathConfig(_ASSET_URL, str(directory), cache_headers=False)]
    )
    hass.data[_MODULE_URL] = f"{_ASSET_URL}/panel.js?v={revision}"
    hass.http.register_view(PanelImageUploadView)
    hass.http.register_view(PanelRippleUploadView)
    for command in (_ws_collections, _ws_ripples, _ws_frames, _ws_galleries, _ws_playlists, _ws_refresh, _ws_preview, _ws_update):
        websocket_api.async_register_command(hass, command)


async def async_show_panel(hass: HomeAssistant) -> None:
    if not frontend.async_panel_exists(hass, _PANEL_PATH):
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=_PANEL_PATH,
            webcomponent_name="bloomin8-library-panel",
            sidebar_title="BLOOMIN8",
            sidebar_icon="mdi:image-multiple-outline",
            module_url=hass.data[_MODULE_URL],
            embed_iframe=True,
            require_admin=True,
        )


@callback
def async_hide_panel(hass: HomeAssistant) -> None:
    frontend.async_remove_panel(hass, _PANEL_PATH, warn_if_unknown=False)


def _frame(hass: HomeAssistant, entry_id: str) -> RuntimeData:
    entry: EinkCanvasConfigEntry | None = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="frame_unavailable")
    return entry.runtime_data


def _library(runtime: RuntimeData) -> FrameLibrary:
    if runtime.library is None:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="library_unavailable")
    return runtime.library


def _frame_resolution(runtime: RuntimeData) -> tuple[int, int]:
    return _portrait_resolution(runtime.coordinator.data)


def _image(path: str, player: MediaPlayerEntity | None, library: FrameLibrary) -> dict[str, Any]:
    preview = library.image(path).get("preview")
    return {
        "name": path.rsplit("/", 1)[1],
        "path": path,
        "thumbnail": (
            player.get_browse_image_url(PREVIEW_MEDIA_TYPE, preview, media_image_id=path)
            if player is not None and preview
            else None
        ),
    }


def _media_player(hass: HomeAssistant, entry_id: str) -> MediaPlayerEntity | None:
    component = hass.data.get(DATA_COMPONENT)
    if component is not None:
        registry = er.async_get(hass)
        for entity in er.async_entries_for_config_entry(registry, entry_id):
            if entity.domain == "media_player" and (player := component.get_entity(entity.entity_id)):
                return player
    return None


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/frames"})
@callback
def _ws_frames(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    frames = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            player = _media_player(hass, entry.entry_id)
            runtime = _frame(hass, entry.entry_id)
            width, height = _frame_resolution(runtime)
            frames.append({
                "id": entry.entry_id,
                "name": entry.title,
                "entity_id": player.entity_id if player is not None else None,
                "idle_entity_id": er.async_get(hass).async_get_entity_id(
                    "select", DOMAIN, f"eink_display_{runtime.frame_id}_max_idle"
                ),
                "battery_entity_id": er.async_get(hass).async_get_entity_id(
                    "sensor", DOMAIN, f"eink_display_{runtime.frame_id}_battery"
                ),
                "battery": (runtime.coordinator.data or {}).get("battery"),
                "playlist_name_spaces": supports_playlist_fixes(runtime.coordinator.data),
                "ripples": (runtime.coordinator.data or {}).get("screen_model") not in _MODELS_WITHOUT_RIPPLES,
                "image_collection": runtime.follower.entity_id if runtime.follower else None,
                "collection_shortcuts": runtime.follower.shortcuts() if runtime.follower else [],
                "library_synced": _library(runtime).synced and runtime.coordinator.playlists_cached,
                "screen": {
                    "width": width,
                    "height": height,
                    "orientation": entry.options.get(CONF_ORIENTATION, DEFAULT_ORIENTATION),
                    "fill_mode": entry.options.get(CONF_FILL_MODE, DEFAULT_FILL_MODE),
                    "contain_color": entry.options.get(CONF_CONTAIN_COLOR, DEFAULT_CONTAIN_COLOR),
                },
            })
    connection.send_result(msg["id"], frames)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/galleries",
        **_ENTRY,
        vol.Optional("name"): _GALLERY,
        vol.Optional("all_images"): bool,
    }
)
@websocket_api.async_response
async def _ws_galleries(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    entry_id = msg["entry_id"]
    library = _library(_frame(hass, entry_id))
    if "name" not in msg and not msg.get("all_images"):
        connection.send_result(msg["id"], [
            {"name": name, "label": library.gallery_title(name)} for name in library.galleries if name != COLLECTION_GALLERY
        ])
        return

    galleries = library.galleries if msg.get("all_images") else [msg["name"]]
    player = _media_player(hass, entry_id)
    connection.send_result(msg["id"], {
        "images": [
            _image(f"/gallerys/{gallery}/{name}", player, library)
            for gallery in galleries if gallery != COLLECTION_GALLERY
            for name in library.galleries.get(gallery, {})
        ],
    })


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/playlists",
        **_ENTRY,
        vol.Optional("name"): _NAME,
        vol.Optional("photo"): _IMAGE_PATH,
    }
)
@websocket_api.async_response
async def _ws_playlists(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    entry_id = msg["entry_id"]
    runtime = _frame(hass, entry_id)
    coordinator = runtime.coordinator
    library = _library(runtime)
    player = _media_player(hass, entry_id)
    if "name" not in msg:
        playlists = []
        for summary in coordinator.cached_playlists():
            thumbnails = []
            details = coordinator.cached_playlist(summary["name"]) or {}
            if "photo" in msg:
                if details:
                    playlists.append({
                        "name": summary["name"], "type": details.get("type", "duration"),
                        "included": any(isinstance(item, dict) and item.get("name") == msg["photo"] for item in details["list"]),
                    })
                continue
            durations = [
                item["duration"] for item in details.get("list", [])
                if isinstance(item, dict) and isinstance(item.get("duration"), int) and item["duration"] >= 0
            ] if details.get("type", "duration") == "duration" else []
            shortest = min(durations, default=None)
            # A partial list can establish a short interval, but cannot confirm a long one.
            if shortest is not None and shortest >= 3600 and len(durations) != len(details["list"]):
                shortest = None
            if player is not None:
                for item in details.get("list", []):
                    if not isinstance(item, dict) or not isinstance(path := item.get("name"), str):
                        continue
                    if preview := library.image(path).get("preview"):
                        thumbnails.append(player.get_browse_image_url(PREVIEW_MEDIA_TYPE, preview, media_image_id=path))
                        if len(thumbnails) == 7:
                            break
            playlists.append(summary | {
                "type": details.get("type", "duration") if details else None,
                "shortest_duration": shortest,
                "thumbnail": thumbnails[0] if thumbnails else None,
                "thumbnails": thumbnails,
            })
        connection.send_result(msg["id"], playlists)
        return

    playlist = coordinator.cached_playlist(msg["name"])
    if playlist is None:
        if any(item["name"] == msg["name"] and item.get("unreadable") for item in coordinator.cached_playlists()):
            connection.send_result(msg["id"], {"name": msg["name"], "unreadable": True})
            return
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="load_playlist")
    items = []
    for item in playlist["list"]:
        if not isinstance(item, dict):
            continue
        try:
            path = _IMAGE_PATH(item["name"])
        except (KeyError, TypeError, vol.Invalid):
            # Keep entries visible if the frame returns an unsupported path.
            items.append(item)
        else:
            items.append(item | _image(path, player, library) | {"name": path})
    connection.send_result(msg["id"], playlist | {"list": items})


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/library/refresh", **_ENTRY, vol.Optional("wake", default=True): bool,
    vol.Optional("initial", default=False): bool,
})
@websocket_api.async_response
async def _ws_refresh(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    runtime = _frame(hass, msg["entry_id"])
    missing_previews = await runtime.async_refresh_library(wake=msg.get("wake", True), initial=msg.get("initial", False))
    connection.send_result(msg["id"], {"missing_previews": missing_previews})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/library/preview",
        **_ENTRY,
        vol.Required("path"): _IMAGE_PATH,
        vol.Optional("wake", default=True): bool,
    }
)
@websocket_api.async_response
async def _ws_preview(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    entry_id = msg["entry_id"]
    path = msg["path"]
    library = _library(_frame(hass, entry_id))
    player = _media_player(hass, entry_id)
    if player is None or not await library.async_refresh_preview(path, wake=msg.get("wake", True)):
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="fetch_preview")
    connection.send_result(msg["id"], _image(path, player, library))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/library/update",
        **_ENTRY,
        vol.Required("update"): vol.Any(
            {
                vol.Required("operation"): vol.In(("create_gallery", "delete_gallery")),
                vol.Required("name"): _GALLERY,
            },
            {
                vol.Required("operation"): "rename_gallery",
                vol.Required("name"): _GALLERY,
                vol.Required("label"): _NAME,
            },
            {
                vol.Required("operation"): vol.In(("show_image", "delete_image")),
                vol.Required("path"): _IMAGE_PATH,
            },
            {
                vol.Required("operation"): "delete_images",
                vol.Required("paths"): vol.All([_IMAGE_PATH], vol.Length(min=1)),
            },
            {
                vol.Required("operation"): vol.In(("show_playlist", "delete_playlist")),
                vol.Required("name"): _NAME,
            },
            {
                vol.Required("operation"): "add_photo_to_playlist",
                vol.Required("name"): _NAME,
                vol.Required("path"): _IMAGE_PATH,
                vol.Optional("time"): vol.All(str, vol.Match(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$")),
            },
            {
                vol.Required("operation"): "save_playlist",
                vol.Required("playlist"): _PLAYLIST,
                vol.Optional("original_name"): vol.Any(None, _PLAYLIST_NAME),
            },
            {
                vol.Required("operation"): vol.In(("play_from_photo", "remove_photo_from_playlist")),
                vol.Required("name"): _NAME,
                vol.Required("index"): vol.All(int, vol.Range(min=0)),
                vol.Required("path"): _IMAGE_PATH,
            },
            {vol.Required("operation"): "next"},
        ),
    }
)
@websocket_api.async_response
async def _ws_update(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    runtime = _frame(hass, msg["entry_id"])
    api = runtime.api_client
    update = msg["update"]
    operation = update["operation"]
    if operation in ("show_image", "show_playlist", "play_from_photo"):
        await async_stop_following(runtime)
    match operation:
        case "create_gallery":
            success = await _library(runtime).async_create_gallery(update["name"])
        case "delete_gallery":
            success = await _library(runtime).async_delete_gallery(update["name"])
        case "rename_gallery":
            success = await _library(runtime).async_rename_gallery(update["name"], update["label"])
        case "delete_image":
            result = await _library(runtime).async_delete_images([update["path"]])
            success = not result["failed"]
        case "delete_images":
            result = await _library(runtime).async_delete_images(update["paths"])
            connection.send_result(msg["id"], result)
            return
        case "show_image":
            success = await api.show_image(update["path"])
        case "add_photo_to_playlist":
            added = await runtime.coordinator.async_add_photo_to_playlist(update["name"], update["path"], update.get("time"))
            connection.send_result(msg["id"], {"added": added})
            return
        case "remove_photo_from_playlist":
            await runtime.coordinator.async_remove_photo_from_playlist(update["name"], update["index"], update["path"])
            connection.send_result(msg["id"])
            return
        case "save_playlist":
            if "original_name" in update:
                success = await runtime.coordinator.async_save_playlist(update["playlist"], original_name=update["original_name"])
            else:
                success = await runtime.coordinator.async_put_playlist(update["playlist"])
        case "delete_playlist":
            success = await runtime.coordinator.async_delete_playlist(update["name"])
        case "show_playlist":
            success = await runtime.coordinator.async_start_playlist(update["name"])
        case "play_from_photo":
            await runtime.coordinator.async_play_from_photo(update["name"], update["index"], update["path"])
            connection.send_result(msg["id"])
            return
        case "next":
            success = await runtime.coordinator.async_next_photo()
        case _:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="unknown_operation")
    if not success:
        if operation == "next":
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="next_photo")
        if operation == "rename_gallery":
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="gallery_missing")
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="frame_operation",
            translation_placeholders={"operation": str(operation.replace('_', ' '))},
        )
    if operation == "show_image":
        await runtime.coordinator.async_request_refresh()
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/collections",
    **_ENTRY,
    vol.Required("action"): vol.Any(
        {vol.Required("operation"): vol.In(("list", "previous", "next", "stop"))},
        {vol.Required("operation"): vol.In(("browse", "pin", "unpin")), vol.Required("entity_id"): str},
        {vol.Required("operation"): "follow", vol.Required("entity_id"): str, vol.Optional("item"): str},
        {vol.Required("operation"): "preview", vol.Required("entity_id"): str, vol.Required("item"): str},
        {vol.Required("operation"): "save", vol.Required("entity_id"): str, vol.Required("item"): str,
         vol.Required("gallery"): _GALLERY},
    ),
})
@websocket_api.async_response
async def _ws_collections(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    follower = _frame(hass, msg["entry_id"]).follower
    if not follower:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="frame_unavailable")
    action = msg["action"]
    entity_id = action.get("entity_id", "")
    result: Any = None
    try:
        match action["operation"]:
            case "list":
                result = follower.collections()
            case "pin" | "unpin":
                result = await follower.set_shortcut(entity_id, add=action["operation"] == "pin")
            case "browse":
                result = await follower.browse(entity_id)
            case "preview":
                result = await follower.preview(entity_id, action["item"])
            case "follow":
                await follower.follow(entity_id, action.get("item"))
            case "save":
                result = await follower.save(entity_id, action["item"], action["gallery"])
            case "stop":
                await follower.stop()
            case "previous" | "next":
                await follower.step(action["operation"] == "previous")
    except (OSError, ValueError) as err:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="read_image") from err
    connection.send_result(msg["id"], result)


def _ripple_panel_state(runtime: RuntimeData, state: dict[str, Any]) -> dict[str, Any]:
    model = str((runtime.coordinator.data or {}).get("screen_model"))
    if (names := _MODEL_RIPPLE_PRESETS.get(model)) is None:
        return state
    return state | {"catalog": {
        "names": names,
        "authors": {name: "Kyle Eckrich" if name in _RIPPLE_PRESETS else "Aircoookie" for name in names},
        "untested": model == "EL100UF1",
    }}


def _read_ripple_preset(model: str, name: str, landscape: bool) -> bytes:
    preset, extension = _MODEL_RIPPLE_PRESETS[model][name], _PRESET_EXTENSIONS[model]
    with ZipFile(Path(__file__).parent / "ripples" / f"{model}.zip") as archive:
        # Only effects with a clear top and bottom have a landscape version.
        if landscape and f"{preset}_L{extension}" in archive.namelist():
            preset += "_L"
        return archive.read(preset + extension)


@websocket_api.require_admin
@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/ripples", **_ENTRY,
    vol.Required("action"): vol.Any(
        {vol.Required("operation"): "list"},
        {vol.Required("operation"): "install", vol.Required("name"): vol.In((*_RIPPLE_PRESETS, *_10_INCH_RIPPLE_PRESETS))},
        {vol.Required("operation"): "activate", vol.Required("name"): vol.Any(None, _RIPPLE_NAME)},
        {vol.Required("operation"): "delete", vol.Required("name"): _RIPPLE_NAME},
    ),
})
@websocket_api.async_response
async def _ws_ripples(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    action = msg["action"]
    runtime = _frame(hass, msg["entry_id"])
    model = str((runtime.coordinator.data or {}).get("screen_model"))
    if model in _MODELS_WITHOUT_RIPPLES:
        raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ripples_unsupported")
    if action["operation"] == "install":
        name = action["name"]
        if name not in _MODEL_RIPPLE_PRESETS.get(model, {}):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="ripple_preset_model")
        entry = hass.config_entries.async_get_entry(msg["entry_id"])
        landscape = entry is not None and (
            entry.options.get(CONF_ORIENTATION, DEFAULT_ORIENTATION) == ORIENTATION_LANDSCAPE
        )
        data = await hass.async_add_executor_job(_read_ripple_preset, model, name, landscape)
        result = await runtime.api_client.async_manage_ripples("upload", name, data=data)
    else:
        result = await runtime.api_client.async_manage_ripples(action["operation"], action.get("name"))
    connection.send_result(msg["id"], _ripple_panel_state(runtime, result))


def _ripple_size(data: bytes) -> int:
    if not data.startswith(b"\x1f\x8b"):
        return len(data)
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    size = len(decoder.decompress(data, MAX_RIPPLE_BYTES + 1))
    if not decoder.eof or decoder.unused_data or size > MAX_RIPPLE_BYTES:
        raise ValueError("Invalid compressed effect")
    return size


class PanelRippleUploadView(HomeAssistantView):
    url = f"/api/{DOMAIN}/{{entry_id}}/ripple"
    name = f"api:{DOMAIN}:panel_ripple"

    @require_admin
    async def post(self, request: web.Request, entry_id: str) -> web.Response:
        hass = request.app[KEY_HASS]
        try:
            runtime = _frame(hass, entry_id)
        except HomeAssistantError as err:
            raise web.HTTPNotFound(text=str(err)) from err
        form = await request.post()
        file = form.get("file")
        if not isinstance(file, FileField) or not (match := re.fullmatch(
            rf"({RIPPLE_NAME.pattern})(?:\.bin(?:\.gz)?|\.gz)", file.filename, re.IGNORECASE | re.ASCII
        )):
            raise web.HTTPBadRequest(text="Choose a .bin or .gz file with a name of 1–32 letters, numbers, hyphens, or underscores.")
        data = await hass.async_add_executor_job(file.file.read, MAX_RIPPLE_BYTES + 1)
        if len(data) > MAX_RIPPLE_BYTES:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_RIPPLE_BYTES, actual_size=len(data))
        if file.filename.lower().endswith(".gz") and not data.startswith(b"\x1f\x8b"):
            raise web.HTTPBadRequest(text="This file does not contain a gzip effect.")
        try:
            size = await hass.async_add_executor_job(_ripple_size, data)
        except (ValueError, zlib.error) as err:
            raise web.HTTPBadRequest(text="The compressed effect is invalid or exceeds 16 MiB.") from err
        info = runtime.coordinator.data or {}
        width, height = info.get("width"), info.get("height")
        if not size or (type(width) is int and type(height) is int and size < width * height):
            raise web.HTTPBadRequest(text="This effect is too small for the selected frame.")
        try:
            state = await runtime.api_client.async_manage_ripples(
                "upload", match[1], data=data, replace=form.get("replace") == "true",
            )
        except HomeAssistantError as err:
            raise web.HTTPBadGateway(text=str(err)) from err
        return web.json_response(_ripple_panel_state(runtime, state))


class PanelImageUploadView(HomeAssistantView):
    url = f"/api/{DOMAIN}/{{entry_id}}/image"
    name = f"api:{DOMAIN}:panel_image"

    @require_admin
    async def post(self, request: web.Request, entry_id: str) -> web.Response:
        hass = request.app[KEY_HASS]
        entry = hass.config_entries.async_get_entry(entry_id)
        try:
            runtime = _frame(hass, entry_id)
        except HomeAssistantError as err:
            raise web.HTTPNotFound(text=str(err)) from err
        if entry is None:
            raise web.HTTPNotFound(text="This frame is unavailable.")

        form = await request.post()
        image = form.get("image")
        if not isinstance(image, FileField):
            raise web.HTTPBadRequest(text="Choose an image file to upload.")
        raw = await hass.async_add_executor_job(image.file.read, MAX_IMAGE_BYTES + 1)
        if len(raw) > MAX_IMAGE_BYTES:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_IMAGE_BYTES, actual_size=len(raw))
        if not raw:
            raise web.HTTPBadRequest(text="The selected file was empty. Save a copy to your device and select it again.")
        framing = form.get("framing", "default")
        if framing == "dithered":
            if not is_path_segment(image.filename):
                raise web.HTTPBadRequest(text="Choose a data file with a valid filename.")
            try:
                await async_stop_following(runtime)
                accepted = await runtime.api_client.upload_dithered_image_data(raw, image.filename)
            except HomeAssistantError as err:
                raise web.HTTPBadGateway(text=str(err)) from err
            if not accepted:
                raise web.HTTPBadGateway(text="The frame could not accept the pre-dithered data.")
            await runtime.coordinator.async_request_refresh()
            return web.Response(status=204)

        try:
            gallery = _GALLERY(form.get("gallery"))
        except vol.Invalid as err:
            raise web.HTTPBadRequest(text="Choose a folder.") from err

        if framing not in ("default", "original", FILL_MODE_COVER):
            raise web.HTTPBadRequest(text="Choose a framing option.")
        crop = None
        if framing == FILL_MODE_COVER and "crop" in form:
            try:
                crop_field = form["crop"]
                if isinstance(crop_field, FileField):
                    raise ValueError
                x, y, zoom = json.loads(crop_field)
                if not (0 <= x <= 1 and 0 <= y <= 1 and 1 <= zoom <= 4):
                    raise ValueError
                crop = (x, y, zoom)
            except (TypeError, ValueError) as err:
                raise web.HTTPBadRequest(text="Choose a valid crop.") from err
        width, height = _frame_resolution(runtime)
        try:
            jpeg = await _to_jpeg_bytes(
                hass,
                entry,
                raw,
                process=framing != "original",
                screen_width=width,
                screen_height=height,
                fill_mode=FILL_MODE_COVER if framing == FILL_MODE_COVER else None,
                apply_exif_orientation=True,
                crop=crop,
            )
        except HomeAssistantError as err:
            raise web.HTTPBadRequest(text=str(err)) from err
        except (OSError, ValueError) as err:
            raise web.HTTPBadRequest(
                text=f"Home Assistant could not process this image ({len(raw):,} bytes). Try a copy saved as JPEG or PNG."
            ) from err
        library = _library(runtime)
        try:
            path = await library.async_upload_image(jpeg, _sanitize_filename(image.filename), gallery, show_now=False)
        except HomeAssistantError as err:
            raise web.HTTPBadGateway(text=str(err)) from err
        if not path:
            raise web.HTTPBadGateway(text="The frame could not upload the image.")
        return self.json(_image(path, _media_player(hass, entry_id), library))
