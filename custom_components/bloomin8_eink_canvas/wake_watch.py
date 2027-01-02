"""Notice a frame waking from the DHCP request it sends when it joins Wi-Fi."""

import logging

import aiodhcpwatcher
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.start import async_at_started

from . import EinkCanvasConfigEntry
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


@callback
def async_frame_with_wifi_mac(hass: HomeAssistant, mac: str) -> EinkCanvasConfigEntry | None:
    """Return the loaded entry of the frame that uses this Wi-Fi address."""
    connection = (dr.CONNECTION_NETWORK_MAC, dr.format_mac(mac))
    registry = dr.async_get(hass)
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if registry.async_get_device_by_connection(connection, entry.entry_id):
            return entry
    return None


@callback
def async_watch_for_wakes(hass: HomeAssistant) -> None:
    """Tell each frame's coordinator when that frame joins Wi-Fi.

    Home Assistant's DHCP discovery skips requests that repeat a known address,
    so it reports a frame only once.
    """

    @callback
    def joined(request: aiodhcpwatcher.DHCPRequest) -> None:
        if entry := async_frame_with_wifi_mac(hass, request.mac_address):
            _LOGGER.debug("%s joined Wi-Fi", entry.title)
            entry.runtime_data.coordinator.async_frame_joined_wifi()

    async def start(hass: HomeAssistant) -> None:
        await aiodhcpwatcher.async_init()
        stop = await aiodhcpwatcher.async_start(joined)

        @callback
        def stop_watching(event: Event) -> None:
            stop()

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop_watching)

    async_at_started(hass, start)
