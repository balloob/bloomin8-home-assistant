"""Read bounded image inputs for frame uploads and previews."""

import asyncio
import re
from io import BytesIO
from pathlib import Path

import aiohttp
from homeassistant.components.media_player.browse_media import async_process_play_media_url
from homeassistant.components.media_source import PlayMedia
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from PIL import Image
from yarl import URL

from .const import SUPPORTED_FORMATS

MAX_IMAGE_BYTES = 32 * 1024 * 1024
MAX_IMAGE_PIXELS = 50_000_000
MAX_FRAME_PIXELS = 16_000_000
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

_IMMICH_IMAGE_PATH = re.compile(r"/immich/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/fullsize/image/[A-Za-z0-9][A-Za-z0-9.+-]*")


async def read_bounded(response: aiohttp.ClientResponse, limit: int = MAX_RESPONSE_BYTES) -> bytes:
    if response.content_length is not None and response.content_length > limit:
        raise ValueError("Response too large")
    try:
        await response.content.readexactly(limit + 1)
    except asyncio.IncompleteReadError as err:
        return err.partial
    raise ValueError("Response too large")


def open_image(data: bytes) -> Image.Image:
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Image too large")
    try:
        image = Image.open(BytesIO(data), formats=SUPPORTED_FORMATS)
    except Image.DecompressionBombError as err:
        raise ValueError("Image too large") from err
    if image.width * image.height > MAX_IMAGE_PIXELS:
        image.close()
        raise ValueError("Image too large")
    return image


def read_local_image(hass: HomeAssistant, path: Path) -> bytes:
    path = path.resolve(strict=True)
    if not hass.config.is_allowed_path(str(path)):
        raise ValueError("Image unavailable")
    if not path.is_file() or path.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError("Image unavailable")
    with path.open("rb") as file:
        data = file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Image too large")
    return data


async def download_image(hass: HomeAssistant, url: str) -> bytes:
    parsed = URL(url)
    if parsed.scheme not in ("http", "https") or not parsed.host or parsed.user is not None:
        raise ValueError("Image unavailable")
    if not hass.config.is_allowed_external_url(str(parsed)):
        raise ValueError("Image unavailable")
    return await _fetch_image(hass, parsed)


async def _fetch_image(hass: HomeAssistant, url: URL) -> bytes:
    async with async_get_clientsession(hass).get(
        url, allow_redirects=False, auto_decompress=False,
        headers={"Accept-Encoding": "identity"}, timeout=aiohttp.ClientTimeout(total=30),
    ) as response:
        if response.status != 200:
            raise ValueError("Image unavailable")
        return await read_bounded(response, MAX_IMAGE_BYTES)


async def read_resolved_image(hass: HomeAssistant, item: PlayMedia, source_id: str) -> bytes:
    if item.path is not None:
        return await hass.async_add_executor_job(read_local_image, hass, item.path)
    # Immich serves selected photos through an authenticated view on Home Assistant itself.
    if source_id.startswith("media-source://immich/") and _IMMICH_IMAGE_PATH.fullmatch(item.url):
        return await _fetch_image(hass, URL(async_process_play_media_url(hass, item.url)))
    relative = item.url.startswith("/") and not item.url.startswith("//") and "\\" not in item.url
    url = async_process_play_media_url(hass, item.url) if relative else item.url
    return await download_image(hass, url)
