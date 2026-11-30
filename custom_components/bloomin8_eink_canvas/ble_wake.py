"""Wake a frame through a connectable Home Assistant Bluetooth proxy."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .bluetooth_client import FrameBluetoothClient
from .const import DOMAIN, is_private_frame_ip

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class BleWakeResult:
    attempted: bool
    ok: bool
    error: str | None = None
    ip_address: str | None = None
    networks: list[tuple[str, int]] | None = None


async def async_ble_wake(
    hass: HomeAssistant, mac_address: str, *, read_ip: bool = False,
    on_ssid: Callable[[str], None] | None = None,
    scan_wifi: bool = False,
    wifi: tuple[str, str] | None = None,
    on_connected: Callable[[str], None] | None = None,
) -> BleWakeResult:
    if not mac_address:
        return BleWakeResult(False, False, "Bluetooth address unavailable")
    if "bluetooth" not in hass.config.components:
        ir.async_create_issue(
            hass, DOMAIN, "bluetooth_missing", is_fixable=False, severity=ir.IssueSeverity.WARNING,
            translation_key="bluetooth_missing", learn_more_url="https://www.home-assistant.io/integrations/bluetooth/",
        )
        return BleWakeResult(False, False, "Bluetooth integration unavailable")

    paths = bluetooth.async_scanner_devices_by_address(hass, mac_address, connectable=True)
    last_error = None
    for path in sorted(paths, key=lambda path: path.advertisement.rssi, reverse=True):
        if not isinstance(path.scanner, bluetooth.BaseHaRemoteScanner):
            continue
        connector = path.scanner.connector
        if connector is None or not connector.can_connect():
            continue
        client = None
        connected = False
        try:
            client = connector.client(path.ble_device, disconnected_callback=None, timeout=6)
            await asyncio.wait_for(client.connect(pair=False), timeout=6)
            connected = True
            if on_connected is not None:
                on_connected(mac_address)
            frame = FrameBluetoothClient(client)
            await frame.wake()
            if scan_wifi:
                return BleWakeResult(True, True, networks=await frame.scan_wifi())
            if wifi is not None:
                # Allow the Wi-Fi processor to start before sending the join command.
                await asyncio.sleep(5)
                await frame.connect_wifi(*wifi)
                ip = (await frame.get_info(wait_for_ip=True, ssid=wifi[0]))["sip"]
            else:
                ip = (await frame.get_info(wait_for_ip=True, on_ssid=on_ssid)).get("sip") if read_ip else None
            if ip and not is_private_frame_ip(ip):
                return BleWakeResult(True, False, "Invalid frame IP address")
            return BleWakeResult(True, True, ip_address=ip)
        except Exception as err:
            last_error = f"{path.scanner.name}: {type(err).__name__}: {err}"
            if connected:
                # A write may already have reached the frame.
                return BleWakeResult(True, False, last_error)
        finally:
            try:
                if client is not None and client.is_connected:
                    await asyncio.wait_for(client.disconnect(), timeout=5)
            except Exception as err:
                _LOGGER.debug(
                    "Disconnect from %s via %s failed: %s", mac_address, path.scanner.name, err
                )

    if last_error is not None:
        return BleWakeResult(True, False, last_error)
    return BleWakeResult(False, False, "No available Bluetooth proxy has discovered the frame")
