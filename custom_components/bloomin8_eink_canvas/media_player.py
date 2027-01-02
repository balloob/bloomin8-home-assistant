"""Support for BLOOMIN8 E-Ink Canvas."""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    BrowseMedia,
    MediaClass,
    MediaType,
)
from homeassistant.components import media_source
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.device_registry import DeviceInfo

from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.exceptions import HomeAssistantError

from .coordinator import EinkCanvasDeviceInfoCoordinator
from . import EinkCanvasConfigEntry, async_stop_following
from . import _convert_to_rgb, _encode_upload_jpeg, _oriented_filename, _portrait_resolution, _process_with_orientation
from .library import COLLECTION_GALLERY, PREVIEW_MEDIA_TYPE
from .media_input import download_image, open_image, read_local_image, read_resolved_image

from .const import (
    DOMAIN,
    DEFAULT_NAME,
    CONF_ORIENTATION,
    CONF_FILL_MODE,
    CONF_CONTAIN_COLOR,
    DEFAULT_ORIENTATION,
    DEFAULT_FILL_MODE,
    DEFAULT_CONTAIN_COLOR,
    CONTAIN_COLORS,
)

_LOGGER = logging.getLogger(__name__)

_FRAME_FOLDER_LOGO = f"/api/brands/integration/{DOMAIN}/logo.png"
_PLAYLIST_ITEM_PREFIX = "playlist-item:"
_CAMERA_MEDIA_PREFIX = "media-source://camera/"


def _playlist_media(name: str, children: list[BrowseMedia] | None = None) -> BrowseMedia:
    return BrowseMedia(
        title=name,
        media_class=MediaClass.PLAYLIST,
        media_content_type=MediaType.PLAYLIST,
        media_content_id=f"playlist:{name}",
        can_play=True,
        can_expand=True,
        children=children,
    )


def _media_source_image_filter(item: BrowseMedia) -> bool:
    """Keep images and cameras that can be played as stills.

    Home Assistant's media_source.async_browse_media expects content_filter to be a
    callable. It will always keep expandable items (directories/apps) regardless of
    the filter.
    """
    if (item.media_content_id or "").startswith(_CAMERA_MEDIA_PREFIX):
        return True
    media_type = getattr(item, "media_content_type", None)
    if media_type == MediaType.IMAGE:
        return True
    if isinstance(media_type, str) and media_type.startswith("image/"):
        return True
    return False


PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EinkCanvasConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the BLOOMIN8 E-Ink Canvas media player."""
    name = config_entry.data.get(CONF_NAME, DEFAULT_NAME)

    coordinator = config_entry.runtime_data.coordinator

    # CoordinatorEntity.async_update triggers a coordinator refresh.
    # We already do an initial coordinator refresh during integration setup, so
    # update_before_add=True would cause an immediate extra HTTP fetch.
    async_add_entities([EinkDisplayMediaPlayer(coordinator, hass, config_entry, name)], False)


class EinkDisplayMediaPlayer(CoordinatorEntity[EinkCanvasDeviceInfoCoordinator], MediaPlayerEntity):
    """BLOOMIN8 E-Ink Canvas media player for displaying images."""

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        features = MediaPlayerEntityFeature.PLAY_MEDIA | MediaPlayerEntityFeature.BROWSE_MEDIA
        if self._following:
            return features | MediaPlayerEntityFeature.NEXT_TRACK | MediaPlayerEntityFeature.PREVIOUS_TRACK
        if self.coordinator.data and self.coordinator.data.get("play_type") in (1, 2, "1", "2"):
            features |= MediaPlayerEntityFeature.NEXT_TRACK
        return features

    def __init__(
        self,
        coordinator: EinkCanvasDeviceInfoCoordinator,
        hass: HomeAssistant,
        config_entry: EinkCanvasConfigEntry,
        name: str,
    ) -> None:
        """Initialize the media player."""
        super().__init__(coordinator)
        self.hass = hass
        self._config_entry = config_entry
        self._frame_id = config_entry.runtime_data.frame_id
        self._device_name = name
        self._attr_name = None
        self._attr_unique_id = f"eink_display_{self._frame_id}_media_player"
        self._attr_state = MediaPlayerState.ON
        self._attr_media_content_type = MediaType.IMAGE
        self._attr_media_image_remotely_accessible = False
        self._attr_has_entity_name = True
        self._screen_width: int | None = None
        self._screen_height: int | None = None
        # Updates are driven by the shared coordinator (if polling enabled) or by
        # action-driven refreshes that push new snapshots into the coordinator.
        self._attr_should_poll = False

    async def async_added_to_hass(self) -> None:
        """Register callbacks when entity is added."""
        await super().async_added_to_hass()

        # Apply cached device info once on startup so the entity is usable
        # immediately after HA restart even if the device is asleep.
        self._handle_coordinator_update()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle coordinator updates (no network I/O)."""
        self._apply_device_info(self.coordinator.data)
        super()._handle_coordinator_update()

    def _apply_device_info(self, device_info: dict[str, Any] | None) -> None:
        """Apply frame state and screen dimensions."""
        if device_info:
            self._attr_state = MediaPlayerState.ON

            if self._screen_width is None or (device_info.get("width") and device_info.get("height")):
                self._screen_width, self._screen_height = _portrait_resolution(device_info)

        else:
            self._attr_state = MediaPlayerState.OFF

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._frame_id)},
            name=self._device_name,
            manufacturer="BLOOMIN8",
            model="E-Ink Canvas",
        )

    @property
    def media_content_id(self) -> str | None:
        path = (self.coordinator.data or {}).get("image")
        return path if isinstance(path, str) and path else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        mode = (self.coordinator.data or {}).get("play_type")
        attrs: dict[str, Any] = {"play_type": int(str(mode))} if str(mode) in ("0", "1", "2") else {}
        if (follower := self._config_entry.runtime_data.follower) and follower.entity_id:
            attrs["image_collection"] = follower.entity_id
            attrs["collection_error"] = follower.error
        if (self.coordinator.data or {}).get("playback_estimated"):
            attrs["playback_estimated"] = True
        library = self._config_entry.runtime_data.library
        if library is not None and (photo := library.library_photo(self.media_content_id)):
            # The library copy of the photo on screen; the frame can report another file name.
            attrs["library_photo"] = photo
        return attrs

    @property
    def _following(self) -> str | None:
        follower = self._config_entry.runtime_data.follower
        return follower.entity_id if follower else None

    @property
    def media_playlist(self) -> str | None:
        if self._following:
            state = self.hass.states.get(self._following)
            return state.name if state else self._following
        data = self.coordinator.data or {}
        if data.get("play_type") in (2, "2"):
            return data.get("playlist") or None
        return None

    @property
    def media_image_hash(self) -> str | None:
        """Use the saved preview's content hash for the artwork URL."""
        library = self._config_entry.runtime_data.library
        if library is not None and (path := self.media_content_id):
            return library.image(path).get("preview")
        return None

    async def async_get_media_image(self) -> tuple[bytes | None, str | None]:
        """Read the current artwork from the saved library."""
        return await self._async_get_saved_preview(self.media_content_id)

    async def async_get_browse_image(
        self,
        media_content_type: str,
        media_content_id: str,
        media_image_id: str | None = None,
    ) -> tuple[bytes | None, str | None]:
        """Read a browse thumbnail from the saved library."""
        return await self._async_get_saved_preview(media_image_id or media_content_id)

    async def _async_get_saved_preview(self, path: str | None) -> tuple[bytes | None, str | None]:
        library = self._config_entry.runtime_data.library
        if isinstance(path, str) and library is not None:
            if preview := await library.async_get_preview(path):
                return preview, "image/jpeg"
        return None, None

    @property
    def media_title(self) -> str | None:
        return self.media_playlist

    async def async_update(self) -> None:
        """Update entity state from cached coordinator/runtime data (no I/O)."""
        self._apply_device_info(self.coordinator.data)

    async def async_media_previous_track(self) -> None:
        if (follower := self._config_entry.runtime_data.follower) and follower.entity_id:
            await follower.step(True)

    async def async_media_next_track(self) -> None:
        """Play next track (show next image)."""
        runtime = self._config_entry.runtime_data
        if runtime.follower and runtime.follower.entity_id:
            await runtime.follower.step(False)
            return
        if not await runtime.coordinator.async_next_photo():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="next_photo")

    async def async_play_media(self, media_type: str, media_id: str, **kwargs: Any) -> None:
        """Display an image or start a playlist."""
        runtime_data = self._config_entry.runtime_data
        api_client = runtime_data.api_client

        if media_type == MediaType.PLAYLIST:
            name = media_id.removeprefix("playlist:")
            await async_stop_following(runtime_data)
            if not name or not await runtime_data.coordinator.async_start_playlist(name):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="start_playlist")
            return

        if not (
            media_type == MediaType.IMAGE
            or media_type.startswith("image/")
            or media_id.startswith(_CAMERA_MEDIA_PREFIX)
        ):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="media_type",
                translation_placeholders={"media_type": str(media_type)},
            )

        if media_id.startswith(_PLAYLIST_ITEM_PREFIX):
            try:
                name, position, path = media_id.removeprefix(_PLAYLIST_ITEM_PREFIX).split(":", 2)
                index = int(position)
            except ValueError as err:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="playlist_photo") from err
            if not name or index < 0 or not path.startswith("/gallerys/"):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="playlist_photo")
            await async_stop_following(runtime_data)
            await runtime_data.coordinator.async_play_from_photo(unquote(name), index, path)
            return

        try:
            # Add log
            _LOGGER.debug("Playing media")

            # Guard clause: Handle gallery images directly
            if media_id.startswith("/gallerys/"):
                await async_stop_following(runtime_data)
                success = await api_client.show_image(media_id)
                if success:
                    _LOGGER.debug(f"Successfully displayed image via /show API: {media_id}")
                else:
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="show_photo")
                await runtime_data.coordinator.async_request_refresh()
                return

            # Ensure we have screen resolution
            if self._screen_width is None or self._screen_height is None:
                await runtime_data.coordinator.async_refresh_frame()

            if self._screen_width is None or self._screen_height is None:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="frame_resolution")

            # Handle external images - upload and show
            try:
                image_data = await self._load_image_data(media_id)
                processed_image_data = await self._process_image(image_data)
            except Exception:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="read_image") from None

            # Generate filename and upload
            filename = _oriented_filename(self._config_entry, f"ha_{int(time.time() * 1000)}.jpg")
            gallery = "default"
            if runtime_data.library is None:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="library_unavailable")
            await async_stop_following(runtime_data)
            uploaded_path = await runtime_data.library.async_upload_image(
                processed_image_data, filename, gallery, show_now=True,
            )
            if not uploaded_path:
                _LOGGER.error(f"Upload failed: {filename}")
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="upload_file",
                    translation_placeholders={"filename": str(filename)},
                )

            _LOGGER.debug("Frame accepted image for display")
            await runtime_data.coordinator.async_request_refresh()

        except HomeAssistantError:
            raise
        except Exception:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="read_image") from None

    async def _load_image_data(self, media_id: str) -> bytes:
        """Resolve a local file or read an image from a snapshot or URL."""
        if media_source.is_media_source_id(media_id):
            try:
                snapshot = await media_source.async_get_media_image(self.hass, media_id)
            except HomeAssistantError as err:
                if (
                    not media_id.startswith(_CAMERA_MEDIA_PREFIX)
                    or err.translation_domain != "camera"
                    or err.translation_key != "image_unavailable"
                ):
                    raise
                from homeassistant.components.camera.helper import (  # noqa: PLC0415
                    async_get_stream_image,
                    get_camera_from_entity_id,
                )

                camera = get_camera_from_entity_id(self.hass, media_id.removeprefix(_CAMERA_MEDIA_PREFIX))
                # Some cameras already use the stream for the snapshot request.
                if not camera.use_stream_for_stills:
                    with suppress(TimeoutError):
                        async with asyncio.timeout(10):
                            if frame := await async_get_stream_image(camera):
                                return frame
                raise
            if snapshot is not None:
                return snapshot.content
            item = await media_source.async_resolve_media(self.hass, media_id, self.entity_id)
            return await read_resolved_image(self.hass, item)

        if media_id.startswith("/"):
            return await self.hass.async_add_executor_job(read_local_image, self.hass, Path(media_id))
        return await download_image(self.hass, media_id)

    async def _process_image(self, source: bytes) -> bytes:
        def prepare() -> bytes:
            from PIL import ImageOps

            with open_image(source) as original:
                image = _convert_to_rgb(ImageOps.exif_transpose(original))
                options = self._config_entry.options
                framed = _process_with_orientation(
                    image, self._screen_width or 1200, self._screen_height or 1600,
                    options.get(CONF_ORIENTATION, DEFAULT_ORIENTATION),
                    options.get(CONF_FILL_MODE, DEFAULT_FILL_MODE),
                    CONTAIN_COLORS.get(options.get(CONF_CONTAIN_COLOR, DEFAULT_CONTAIN_COLOR), "#FFFFFF"),
                )
                return _encode_upload_jpeg(framed)

        return await self.hass.async_add_executor_job(prepare)

    async def async_browse_media(self, media_content_type: str | None = None, media_content_id: str | None = None) -> BrowseMedia:
        """Browse frame galleries, playlists, and Home Assistant media."""
        media_id = media_content_id or ""
        is_playlist = media_id == "playlists" or media_id.startswith("playlist:")
        try:
            if media_id in ("", "device_galleries") or media_id.startswith("gallery:") or is_playlist:
                runtime = self._config_entry.runtime_data
                if runtime.library is not None and (
                    not runtime.library.synced or (is_playlist and not self.coordinator.playlists_cached)
                ):
                    try:
                        await runtime.async_initialize_library(self.hass, self._config_entry)
                    except HomeAssistantError as err:
                        _LOGGER.warning("Could not initialize frame library: %s", err)
            if media_id in ("", "device_galleries"):
                return await self._async_browse_root()
            elif media_id.startswith("gallery:"):
                return self._browse_gallery_images(media_id.removeprefix("gallery:"))
            elif media_id == "playlists":
                return self._browse_playlists()
            elif is_playlist:
                return self._browse_playlist(media_id.removeprefix("playlist:"))
            elif media_id == "local_media":
                return await media_source.async_browse_media(self.hass, None)
            else:
                return await media_source.async_browse_media(
                    self.hass,
                    media_content_id,
                    content_filter=_media_source_image_filter,
                )
        except Exception as err:
            # This often happens when Home Assistant has no media directory configured.
            # Avoid spamming ERROR logs for an expected setup condition.
            msg = str(err)
            if "Media directory" in msg and "does not exist" in msg:
                _LOGGER.warning(
                    "Media browsing unavailable: %s. Configure a media directory in Home Assistant to use Local Media",
                    msg,
                )
            else:
                _LOGGER.error("Error browsing media: %s", type(err).__name__)
            return BrowseMedia(
                title="Error",
                media_class=MediaClass.DIRECTORY,
                media_content_type="directory",
                media_content_id="",
                can_play=False,
                can_expand=False,
                children=[],
            )

    async def _async_browse_root(self) -> BrowseMedia:
        runtime = self._config_entry.runtime_data
        library = runtime.library
        names = library.galleries if library is not None else ()
        children = [
            BrowseMedia(
                title=library.gallery_title(name) if library is not None else name,
                media_class=MediaClass.DIRECTORY,
                media_content_type="directory",
                media_content_id=f"gallery:{name}",
                thumbnail=_FRAME_FOLDER_LOGO,
                can_play=False,
                can_expand=True,
            )
            for name in names if name != COLLECTION_GALLERY
        ]
        children.append(BrowseMedia(
            title="Playlists",
            media_class=MediaClass.DIRECTORY,
            media_content_type="directory",
            media_content_id="playlists",
            thumbnail=_FRAME_FOLDER_LOGO,
            can_play=False,
            can_expand=True,
        ))
        try:
            sources = await media_source.async_browse_media(self.hass, None)
        except HomeAssistantError as err:
            _LOGGER.warning("Could not list Home Assistant media sources: %s", err)
        else:
            children.extend(sources.children or ())
        return BrowseMedia(
            title="Media Browser",
            media_class=MediaClass.DIRECTORY,
            media_content_type="directory",
            media_content_id="",
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _browse_gallery_images(self, gallery_name: str) -> BrowseMedia:
        """Browse images in a specific gallery."""
        runtime_data = self._config_entry.runtime_data
        library = runtime_data.library
        names = library.galleries.get(gallery_name, {}) if library is not None and gallery_name != COLLECTION_GALLERY else ()
        children = [
            self._browse_frame_image(f"/gallerys/{gallery_name}/{name}", name) for name in names
        ]
        return BrowseMedia(
            title=library.gallery_title(gallery_name) if library is not None else gallery_name,
            media_class=MediaClass.DIRECTORY,
            media_content_type="directory",
            media_content_id=f"gallery:{gallery_name}",
            thumbnail=_FRAME_FOLDER_LOGO,
            can_play=False,
            can_expand=True,
            children=children,
        )

    def _browse_playlists(self) -> BrowseMedia:
        playlists = self.coordinator.cached_playlists()
        return BrowseMedia(
            title="Playlists",
            media_class=MediaClass.DIRECTORY,
            media_content_type="directory",
            media_content_id="playlists",
            thumbnail=_FRAME_FOLDER_LOGO,
            can_play=False,
            can_expand=True,
            children=[_playlist_media(playlist["name"]) for playlist in playlists],
        )

    def _browse_playlist(self, name: str) -> BrowseMedia:
        playlist = self.coordinator.cached_playlist(name)
        if playlist is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="playlist_unavailable")
        children = []
        for index, image in enumerate(playlist["list"]):
            path = image.get("name") if isinstance(image, dict) else None
            if isinstance(path, str) and path.startswith("/gallerys/"):
                media_id = f"{_PLAYLIST_ITEM_PREFIX}{quote(name, safe='')}:{index}:{path}"
                children.append(self._browse_frame_image(path, path.rsplit("/", 1)[-1], media_id=media_id))
        return _playlist_media(name, children)

    def _browse_frame_image(self, path: str, title: str, *, media_id: str | None = None) -> BrowseMedia:
        # Proxy thumbnails so remote clients can browse through Home Assistant.
        library = self._config_entry.runtime_data.library
        preview = library.image(path).get("preview") if library is not None else None
        thumbnail = (
            self.get_browse_image_url(PREVIEW_MEDIA_TYPE, preview, media_image_id=path)
            if preview else None
        )
        return BrowseMedia(
            title=title,
            media_class=MediaClass.IMAGE,
            media_content_type="image/jpeg",
            media_content_id=media_id or path,
            can_play=True,
            can_expand=False,
            thumbnail=thumbnail,
        )
