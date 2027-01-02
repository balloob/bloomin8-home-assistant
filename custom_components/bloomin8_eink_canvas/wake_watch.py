"""Notice a frame waking from the DHCP request it sends when it joins Wi-Fi."""

import logging

import aiodhcpwatcher
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.start import async_at_started

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


@callback
def async_watch_for_wakes(hass: HomeAssistant) -> None:
    """Tell each frame's coordinator when that frame joins Wi-Fi.

    Home Assistant's DHCP discovery skips requests that repeat a known address,
    so it reports a frame only once.
    """

    @callback
    def joined(request: aiodhcpwatcher.DHCPRequest) -> None:
        mac = format_mac(request.mac_address)
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            coordinator = entry.runtime_data.coordinator
            wifi_mac = (coordinator.data or {}).get("wifi_mac")
            if isinstance(wifi_mac, str) and format_mac(wifi_mac) == mac:
                _LOGGER.debug("%s joined Wi-Fi", entry.title)
                coordinator.async_frame_joined_wifi()

    async def start(hass: HomeAssistant) -> None:
        await aiodhcpwatcher.async_init()
        stop = await aiodhcpwatcher.async_start(joined)

        @callback
        def stop_watching(event: Event) -> None:
            stop()

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop_watching)

    async_at_started(hass, start)
