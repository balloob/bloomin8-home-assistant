"""Firmware release checks for BLOOMIN8 frames."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import logging
import re

import aiohttp
from homeassistant.components.update import UpdateDeviceClass, UpdateEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import EinkCanvasConfigEntry
from .const import DOMAIN
from .media_input import read_bounded

SCAN_INTERVAL = timedelta(days=1)
_BUCKET = "https://firebasestorage.googleapis.com/v0/b/bloomin8-release.appspot.com/o"
# The two 13.3-inch generations have the same resolution and separate releases.
_SCREEN_TRACK = {
    "EL073TF1": "073",
    "EL100UF1": "100",
    "EL133UF1": "133",
    "HT133A01": "133C5",
    "EL133UF3": "133C5",
    "EL285TW2": "285",
}
_VERSION = r"(\d{1,9}\.\d{1,9}\.\d{1,9})"
_RELEASE = {
    "073": re.compile(_VERSION + r"_b\d+\.bin"),
    "100": re.compile(r"bloomin8_10_ota_" + _VERSION + r"\.zip"),
    "133": re.compile(r"(?:bloomin8_133_v)?" + _VERSION + r"_b\d+\.bin"),
    "133C5": re.compile(r"bloomin8_133_ota_" + _VERSION + r"\.zip"),
    "285": re.compile(r"(?:bloomin8_(?:285|28\.5)_ota_|ota)" + _VERSION + r"\.tar"),
}
_LOGGER = logging.getLogger(__name__)


PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: EinkCanvasConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    runtime = entry.runtime_data

    added = False

    @callback
    def add_when_identified() -> None:
        nonlocal added
        info = runtime.coordinator.data or {}
        if not added and (track := _SCREEN_TRACK.get(info.get("screen_model", ""))):
            added = True
            async_add_entities([FrameFirmware(entry, track)], update_before_add=True)

    entry.async_on_unload(runtime.coordinator.async_add_listener(add_when_identified))
    add_when_identified()


class FrameFirmware(UpdateEntity):
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_entity_category = EntityCategory.CONFIG
    _attr_has_entity_name = True
    _attr_translation_key = "firmware"

    def __init__(self, entry: EinkCanvasConfigEntry, track: str) -> None:
        self._track = track
        self._runtime = entry.runtime_data
        frame_id = self._runtime.frame_id
        self._attr_unique_id = f"eink_display_{frame_id}_firmware_update"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, frame_id)})

    @property
    def installed_version(self) -> str | None:
        return (self._runtime.coordinator.data or {}).get("version")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._runtime.coordinator.async_add_listener(self.async_write_ha_state))

    async def async_update(self) -> None:
        session = async_get_clientsession(self.hass)
        prefix = f"eink_frame_ota/{self._track}/"
        params = {"prefix": prefix}
        releases = []
        tokens: set[str] = set()
        try:
            async with asyncio.timeout(20):
                while True:
                    async with session.get(
                        _BUCKET, params=params, allow_redirects=False, auto_decompress=False,
                        headers={"Accept-Encoding": "identity"},
                    ) as response:
                        response.raise_for_status()
                        if response.status != 200:
                            raise ValueError("Unexpected catalog status")
                        page = json.loads(await read_bounded(response))
                    if not isinstance(page, dict) or not isinstance(page.get("items", []), list):
                        raise ValueError("Invalid firmware catalog")
                    for obj in page.get("items", []):
                        if not isinstance(obj, dict) or not isinstance(name := obj.get("name"), str):
                            continue
                        if name.startswith(prefix) and (match := _RELEASE[self._track].fullmatch(name[len(prefix):])):
                            releases.append(match[1])
                    if "nextPageToken" not in page:
                        break
                    token = page["nextPageToken"]
                    if not isinstance(token, str) or not token or token in tokens:
                        raise ValueError("Invalid catalog page token")
                    tokens.add(token)
                    params["pageToken"] = token
        except (aiohttp.ClientError, TimeoutError, ValueError, RecursionError) as err:
            if self._attr_available:
                _LOGGER.warning("Firmware catalog unavailable: %s", err)
            self._attr_available = False
            return
        if not self._attr_available:
            _LOGGER.info("Firmware catalog connection restored")
        self._attr_available = True
        self._attr_latest_version = max(releases, key=lambda v: tuple(map(int, v.split("."))), default=None)
