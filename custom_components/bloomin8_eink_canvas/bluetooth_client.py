"""BLE commands for a connected BLOOMIN8 frame."""

from typing import Any

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from ipaddress import IPv4Address

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.client import BaseBleakClient
from bleak.uuids import normalize_uuid_16

from .const import (
    BLE_CHAR_UUID,
    BLE_WAKE_PAYLOAD_OFF,
    BLE_WAKE_PAYLOAD_ON,
    BLE_WAKE_PULSE_GAP_SECONDS,
)


class FrameBluetoothClient:
    """Run one operation at a time on an open proxy connection."""

    def __init__(self, client: BaseBleakClient) -> None:
        self._client = client

    def _characteristic(self, uuid: str) -> BleakGATTCharacteristic:
        services = self._client.services
        char = services.get_characteristic(uuid) if services is not None else None
        if char is None:
            raise ValueError(f"Frame characteristic unavailable: {uuid}")
        return char

    async def wake(self) -> None:
        char = self._characteristic(BLE_CHAR_UUID)
        await self._client.write_gatt_char(char, BLE_WAKE_PAYLOAD_ON, response=False)
        try:
            await asyncio.sleep(BLE_WAKE_PULSE_GAP_SECONDS)
        finally:
            await self._client.write_gatt_char(char, BLE_WAKE_PAYLOAD_OFF, response=False)

    async def controller_info(self) -> dict[str, str]:
        """Read the controller's standard Bluetooth Device Information characteristics."""
        values = {}
        for field, uuid in (("manufacturer", 0x2A29), ("model", 0x2A24), ("firmware", 0x2A26)):
            char = self._characteristic(normalize_uuid_16(uuid))
            data = await self._client.read_gatt_char(char)
            values[field] = data.rstrip(b"\x00").decode()
        return values

    @asynccontextmanager
    async def _replies(self, kind: str) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        notify = self._characteristic(normalize_uuid_16(0xFFF1))
        replies: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        buffer = bytearray()

        def receive(chunk: bytearray) -> None:
            buffer.extend(chunk)
            while b"\r\n" in buffer:
                line, _, rest = buffer.partition(b"\r\n")
                buffer[:] = rest
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if isinstance(message, dict) and message.get("msg") == kind:
                    replies.put_nowait(message)
            if len(buffer) > 8192:
                buffer.clear()

        await self._client.start_notify(notify, receive)
        try:
            yield replies
        finally:
            await self._client.stop_notify(notify)

    async def _send(self, command: str, **fields: str) -> None:
        char = self._characteristic(normalize_uuid_16(0xFFF2))
        payload = json.dumps({"cmd": command, **fields}, separators=(",", ":")).encode()
        await self._client.write_gatt_char(char, payload + b"\r\n", response=False)

    async def connect_wifi(self, ssid: str, password: str) -> None:
        await self._send("connWiFi", ssid=ssid, pwd=password)

    async def get_info(
        self, *, wait_for_ip: bool = False, ssid: str | None = None,
        on_ssid: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Read the greeting. During setup, wait for Wi-Fi to acquire an address."""
        async with asyncio.timeout(10), self._replies("greet") as replies:
            while True:
                await self._send("getInfo")
                try:
                    async with asyncio.timeout(1):
                        while True:
                            data = (await replies.get()).get("data")
                            if not isinstance(data, dict):
                                continue
                            if on_ssid and ssid is None and data.get("connecting") == "":
                                on_ssid("")
                                return data
                            network = data.get("connecting") or data.get("ssid")
                            if on_ssid and isinstance(network, str) and network:
                                on_ssid(network)
                            if ssid is not None and data.get("ssid") != ssid:
                                continue
                            if not wait_for_ip:
                                return data
                            if not isinstance(data.get("sip"), str):
                                continue
                            try:
                                ip = IPv4Address(data["sip"])
                            except ValueError:
                                continue
                            if not ip.is_unspecified:
                                return data
                except TimeoutError:
                    continue

    async def scan_wifi(self) -> list[tuple[str, int]]:
        """Request the firmware Wi-Fi list. Some connected frames return no scan reply."""
        networks = {}
        async with self._replies("scanWiFi") as replies:
            await self._send("scanWiFi")
            try:
                async with asyncio.timeout(10):
                    while True:
                        page = await replies.get()
                        if page["total"] == 0:
                            break
                        networks[page["index"]] = [(item["s"], item["r"]) for item in page["list"]]
                        if len(networks) == page["total"]:
                            break
            except TimeoutError:
                # The frame can skip pages even when it reports a total.
                pass
        return [network for index in sorted(networks) for network in networks[index]]
