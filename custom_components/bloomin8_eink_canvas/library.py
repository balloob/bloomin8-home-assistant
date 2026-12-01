"""Persistent gallery index and previews for a frame."""

import asyncio
import logging
import shutil
from collections.abc import Callable
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from PIL import Image

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from .api_client import EinkCanvasApiClient, keep_awake_during_sync
from .const import DOMAIN, is_path_segment
from .media_input import open_image

_LOGGER = logging.getLogger(__name__)
PREVIEW_MEDIA_TYPE = "bloomin8-preview"
_PAGE_SIZE = 100
_PREVIEW_BATCH_SIZE = 3


class FrameLibrary:
    def __init__(
        self, hass: HomeAssistant, api: EinkCanvasApiClient, entry_id: str,
        *, on_change: Callable[[], None] | None = None,
    ) -> None:
        self._hass = hass
        self._api = api
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.library.{entry_id}")
        self._directory = Path(hass.config.path(".storage", f"{DOMAIN}.previews", entry_id))
        self._lock = asyncio.Lock()
        self._on_change = on_change
        self.galleries: dict[str, dict[str, dict[str, Any]]] = {}
        self._gallery_titles: dict[str, str] = {}
        self.synced = False

    async def async_load(self) -> None:
        if cached := await self._store.async_load():
            self.galleries = cached["galleries"]
            self.synced = cached["synced"]
            self._gallery_titles = cached.get("gallery_titles", {})

    def gallery_title(self, name: str) -> str:
        return self._gallery_titles.get(name, "Default gallery" if name == "default" else name)

    def image(self, path: str) -> dict[str, Any]:
        return self._image_entry(path) or {}

    def _image_entry(self, path: str) -> dict[str, Any] | None:
        parts = path.split("/")
        if len(parts) == 4 and parts[:2] == ["", "gallerys"]:
            return self.galleries.get(parts[2], {}).get(parts[3])
        return None

    async def async_get_preview(self, path: str) -> bytes | None:
        if not (key := self.image(path).get("preview")):
            return None
        try:
            return await self._hass.async_add_executor_job(
                (self._directory / f"{key}.jpg").read_bytes
            )
        except OSError:
            return None

    async def async_refresh_preview(self, path: str, *, wake: bool = True) -> bool:
        async with self._lock:
            image = self._image_entry(path)
            if image is None:
                return False
            if await self.async_get_preview(path):
                return True
            reachable = await self._api.async_ensure_awake() if wake else await self._api.async_is_reachable()
            if not reachable:
                return False
            if not await self._async_cache_preview(path, image):
                return False
            await self._async_save()
            return True

    async def _async_save(self) -> None:
        await self._store.async_save({
            "galleries": self.galleries, "synced": self.synced, "gallery_titles": self._gallery_titles,
        })
        keys = {
            image["preview"]
            for images in self.galleries.values()
            for image in images.values()
            if image.get("preview")
        }
        await self._hass.async_add_executor_job(self._remove_unused_previews, keys)
        if self._on_change is not None:
            self._on_change()

    def _remove_unused_previews(self, keys: set[str]) -> None:
        for preview in self._directory.glob("*.jpg"):
            if preview.stem not in keys:
                preview.unlink(missing_ok=True)

    def _write_preview(self, raw: bytes) -> str:
        with open_image(raw) as image:
            image.thumbnail((480, 480), Image.Resampling.LANCZOS)
            output = BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=82)
        jpeg = output.getvalue()
        key = sha256(jpeg).hexdigest()
        self._directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self._directory, delete=False) as output_file:
            temporary = Path(output_file.name)
            try:
                output_file.write(jpeg)
                output_file.close()
                temporary.replace(self._directory / f"{key}.jpg")
            finally:
                temporary.unlink(missing_ok=True)
        return key

    async def _async_cache_preview(self, path: str, image: dict[str, Any], *, raw: bytes | None = None) -> bool:
        if raw is None:
            raw = await self._api.get_image_bytes(path, wake=False, check_reachable=False)
        if not raw:
            return False
        try:
            image["preview"] = await self._hass.async_add_executor_job(self._write_preview, raw)
        except (Image.DecompressionBombError, OSError, ValueError):
            _LOGGER.warning("Could not cache a preview for %s", path)
            return False
        return True

    async def _async_read_gallery(self, gallery: str, *, verify_end: bool = False) -> dict[str, dict[str, Any]]:
        images = {}
        offset = 0
        cursor = None
        seen_cursors = set()
        while True:
            page = await self._api.get_gallery_images(
                gallery, offset, _PAGE_SIZE, full=True, cursor=cursor, wake=False
            )
            if page is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="read_gallery",
                    translation_placeholders={"gallery": gallery},
                )
            rows = page["data"]
            if any(not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"] for row in rows):
                break
            for row in rows:
                if is_path_segment(name := row["name"]):
                    images[name] = {"size": row.get("size"), "time": row.get("time")}
            offset += len(rows)
            if "more" in page:
                if page["more"] in (False, 0):
                    if verify_end and type(total := page.get("total")) is int and total > offset:
                        break
                    return images
                cursor = page.get("cursor_next")
                if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                    break
                seen_cursors.add(cursor)
            elif type(total := page.get("total")) is int and total >= 0:
                if offset >= total:
                    return images
                if not rows:
                    break
            elif verify_end:
                break
            else:
                return images
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="incomplete_gallery",
            translation_placeholders={"gallery": gallery},
        )

    async def _async_read_index(self) -> dict[str, dict[str, dict[str, Any]]]:
        galleries = await self._api.get_galleries(wake=False)
        if galleries is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="list_galleries")
        return {
            gallery["name"]: await self._async_read_gallery(gallery["name"])
            for gallery in galleries
            if isinstance(gallery, dict) and is_path_segment(gallery.get("name"))
        }

    async def async_gallery_counts(self) -> dict[str, int]:
        async with self._lock, keep_awake_during_sync(self._api):
            index = await self._async_read_index()
            return {name: len(images) for name, images in index.items()}

    async def async_refresh(self, *, cache_previews: bool = True, wake: bool = True) -> int:
        """Fetch all gallery pages and save new or changed previews."""
        async with self._lock:
            reachable = await self._api.async_ensure_awake() if wake else await self._api.async_is_reachable()
            if not reachable:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="asleep")
            async with keep_awake_during_sync(self._api):
                updated = await self._async_read_index()
                preview_keys = await self._hass.async_add_executor_job(
                    lambda: {path.stem for path in self._directory.glob("*.jpg")}
                )
                for gallery, images in updated.items():
                    previous = self.galleries.get(gallery, {})
                    for name, image in images.items():
                        old = previous.get(name, {})
                        if (
                            old.get("preview") in preview_keys
                            and all(
                                image[field] is None or old.get(field) in (None, image[field])
                                for field in ("size", "time")
                            )
                        ):
                            image["preview"] = old["preview"]
                            for field in ("size", "time"):
                                if image[field] is None:
                                    image[field] = old.get(field)
                missing = await self._async_fill_previews(self._missing_previews(updated)) if cache_previews else 0
                self.galleries = updated
                self._gallery_titles = {name: title for name, title in self._gallery_titles.items() if name in updated}
                self.synced = True
                await self._async_save()
                return missing

    async def async_cache_missing_previews(self) -> int:
        async with self._lock:
            pending = self._missing_previews(self.galleries)
            if not pending:
                return 0
            if not await self._api.async_is_reachable():
                return len(pending)
            async with keep_awake_during_sync(self._api):
                missing = await self._async_fill_previews(pending)
            await self._async_save()
            return missing

    @staticmethod
    def _missing_previews(galleries: dict[str, dict[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
        return [
            (f"/gallerys/{gallery}/{name}", image)
            for gallery, images in galleries.items()
            for name, image in images.items()
            if not image.get("preview")
        ]

    async def _async_fill_previews(self, pending: list[tuple[str, dict[str, Any]]]) -> int:
        missing = 0
        for start in range(0, len(pending), _PREVIEW_BATCH_SIZE):
            results = await asyncio.gather(*(
                self._async_cache_preview(path, image)
                for path, image in pending[start:start + _PREVIEW_BATCH_SIZE]
            ))
            missing += results.count(False)
            if not any(results) and start + len(results) < len(pending) and not await self._api.async_is_reachable():
                return missing + len(pending) - start - len(results)
        return missing

    async def async_create_gallery(self, name: str) -> bool:
        async with self._lock:
            gallery = self._api._sanitize_gallery(name)
            if not await self._api.create_gallery(name):
                galleries = await self._api.get_galleries(wake=False)
                if galleries is None or not any(item["name"] == gallery for item in galleries):
                    return False
                if gallery not in self.galleries:
                    self.galleries[gallery] = await self._async_read_gallery(gallery)
            self.galleries.setdefault(gallery, {})
            await self._async_save()
            return True

    async def async_delete_gallery(self, name: str) -> bool:
        async with self._lock:
            if not await self._api.delete_gallery(name):
                galleries = await self._api.get_galleries(wake=False)
                if galleries is None or any(gallery["name"].casefold() == name.casefold() for gallery in galleries):
                    return False
            self.galleries.pop(name, None)
            self._gallery_titles.pop(name, None)
            await self._async_save()
            return True

    async def async_rename_gallery(self, name: str, title: str) -> bool:
        async with self._lock:
            if name not in self.galleries:
                return False
            if any(
                other != name and self.gallery_title(other).casefold() == title.casefold()
                for other in self.galleries
            ):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="gallery_exists")
            self._gallery_titles[name] = title
            await self._async_save()
            return True

    async def async_delete_images(self, paths: list[str]) -> dict[str, Any]:
        async with self._lock:
            await self._api.async_ensure_awake()
            deleted, failed = [], []
            unconfirmed: dict[str, list[str]] = {}
            for path in dict.fromkeys(paths):
                _, _, gallery, filename = path.split("/")
                if await self._api.delete_image(filename, gallery=gallery, wake=False):
                    deleted.append(path)
                else:
                    unconfirmed.setdefault(gallery, []).append(path)
            for gallery, candidates in unconfirmed.items():
                try:
                    remaining = {name.casefold() for name in await self._async_read_gallery(gallery, verify_end=True)}
                except HomeAssistantError:
                    failed.extend(candidates)
                    continue
                for path in candidates:
                    if path.rsplit("/", 1)[1].casefold() in remaining:
                        failed.append(path)
                    else:
                        deleted.append(path)
            for path in deleted:
                _, _, gallery, filename = path.split("/")
                self.galleries.get(gallery, {}).pop(filename, None)
            if deleted:
                await self._async_save()
            return {"deleted": deleted, "failed": failed}

    async def async_upload_image(
        self, jpeg: bytes, filename: str, gallery: str, *, show_now: bool = False,
    ) -> str | None:
        async with self._lock:
            path = await self._api.upload_image(jpeg, filename, gallery=gallery, show_now=show_now)
            if path and path.startswith("/gallerys/") and len(parts := path.split("/")) == 4:
                image = self.galleries.setdefault(parts[2], {})[parts[3]] = {}
                await self._async_cache_preview(path, image, raw=jpeg)
                try:
                    await self._async_save()
                except OSError:
                    _LOGGER.warning("Could not save the library after uploading %s", path)
            return path

    async def async_upload_images_multi(
        self, images: list[tuple[str, bytes]], *, gallery: str, override: bool,
    ) -> bool:
        async with self._lock:
            results = await self._api.upload_images_multi(images, gallery=gallery, override=override)
            if results is None:
                return False
            confirmed: set[str] = set()
            for result in results:
                if not isinstance(result, dict) or result.get("status") != "uploaded":
                    continue
                path = result.get("path")
                if not isinstance(path, str) or path in confirmed:
                    continue
                parts = path.split("/")
                if len(parts) != 4 or parts[:2] != ["", "gallerys"] or not all(map(is_path_segment, parts[2:])):
                    continue
                folder, filename = parts[2:]
                size = result.get("size")
                size = size if isinstance(size, int) and size > 0 else None
                entry = self.galleries.setdefault(folder, {})[filename] = {"size": size}
                # Some frames rename files. Only associate bytes when the response identifies one input.
                candidates = [(name, raw) for name, raw in images if size is None or len(raw) == size]
                matches = [raw for name, raw in candidates if name == filename]
                if len(matches) == 1:
                    await self._async_cache_preview(path, entry, raw=matches[0])
                elif size is not None and len(candidates) == 1:
                    await self._async_cache_preview(path, entry, raw=candidates[0][1])
                confirmed.add(path)
            if confirmed:
                try:
                    await self._async_save()
                except OSError:
                    _LOGGER.warning("Could not save the library after batch upload to %s", gallery)
            return len(confirmed) == len(images) == len(results)

    async def async_remove(self) -> None:
        async with self._lock:
            await self._store.async_remove()
            if await self._hass.async_add_executor_job(self._directory.exists):
                await self._hass.async_add_executor_job(shutil.rmtree, self._directory)
