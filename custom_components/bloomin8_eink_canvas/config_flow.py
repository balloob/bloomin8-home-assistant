"""Config flow for BLOOMIN8 E-Ink Canvas integration."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from homeassistant.components import bluetooth
from homeassistant import config_entries, data_entry_flow
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from . import EinkCanvasConfigEntry
from .schema import vol
from .api_client import EinkCanvasApiClient
from .ble_wake import async_ble_wake
from .const import (
    DOMAIN,
    CONF_NAME,
    CONF_MAC_ADDRESS,
    CONF_BLUETOOTH_PRESENCE,
    CONF_BLUETOOTH_REACHED,
    DEFAULT_NAME,
    normalize_bt_mac,
    CONF_ORIENTATION,
    CONF_FILL_MODE,
    CONF_CONTAIN_COLOR,
    ORIENTATION_PORTRAIT,
    ORIENTATION_LANDSCAPE,
    FILL_MODE_CONTAIN,
    FILL_MODE_COVER,
    FILL_MODE_AUTO,
    DEFAULT_ORIENTATION,
    DEFAULT_FILL_MODE,
    DEFAULT_CONTAIN_COLOR,
    CONTAIN_COLORS,
    ERROR_CANNOT_CONNECT,
    BLE_MANUFACTURER_ID,
    is_private_frame_ip,
)
from .wake_watch import async_frame_with_wifi_mac

MANUAL_NETWORK = "__bloomin8_enter_wifi_network_manually__"  # Longer than a 32-byte SSID.
CONF_DISCOVERED_DEVICE = "discovered_device"
DISCOVERY_TIMEOUT = 10
HTTP_READY_TIMEOUT = 10

_EXPECTED_MS_CODE = "ARPO"
_EXPECTED_TYPE = "warptrek"


@dataclass(slots=True)
class _DiscoveredCandidate:
    host: str
    name: str | None
    sn: str
    bt_mac_norm: str
    ssid: str | None = None
    beep_on: bool = False
    screen_model: str | None = None


def _is_probably_bloomin8(service_info: bluetooth.BluetoothServiceInfoBleak) -> bool:
    payload = service_info.manufacturer_data.get(BLE_MANUFACTURER_ID, b"")
    return payload[6:10] == b"BATT"


async def _read_frame(hass: HomeAssistant, host: str) -> _DiscoveredCandidate | None:
    info = await EinkCanvasApiClient(hass, host).get_device_info(
        wake=True, timeout=3, log_errors=False
    )
    if not isinstance(info, dict) or (
        info.get("ms_code") != _EXPECTED_MS_CODE and info.get("type") != _EXPECTED_TYPE
    ):
        return None
    mac = normalize_bt_mac(info.get("bt_mac"))
    sn = info.get("sn")
    if not mac or not isinstance(sn, str) or not sn.strip():
        return None
    screen_model = info.get("screen_model")
    return _DiscoveredCandidate(
        host, info.get("name"), sn.strip(), mac, info.get("sta_ssid"),
        beep_on=info.get("beep_on") is True,
        screen_model=screen_model if isinstance(screen_model, str) else None,
    )


async def _read_frame_after_wake(hass: HomeAssistant, host: str) -> _DiscoveredCandidate | None:
    # Bluetooth can report an IP before the HTTP server accepts connections.
    try:
        async with asyncio.timeout(HTTP_READY_TIMEOUT):
            while (frame := await _read_frame(hass, host)) is None:
                await asyncio.sleep(1)
            return frame
    except TimeoutError:
        return None


class EinkDisplayConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Connect a frame using its local device information."""

    VERSION = 1
    MINOR_VERSION = 9

    def __init__(self) -> None:
        self._pending_buzzer: tuple[_DiscoveredCandidate, bool] | None = None
        self._wifi_networks: list[str] | None = None
        self._joined_host: str | None = None
        self._reported_ssid: str | None = None
        self._connected_address: str | None = None
        self._ble_address: str | None = None
        self._bluetooth_addresses: set[str] = set()

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: EinkCanvasConfigEntry,
    ) -> config_entries.OptionsFlow:
        return FrameOptionsFlow()

    async def async_step_bluetooth(
        self, discovery_info: bluetooth.BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        if not _is_probably_bloomin8(discovery_info):
            return self.async_abort(reason="not_supported")
        self._ble_address = normalize_bt_mac(discovery_info.address)
        if not self._ble_address:
            return self.async_abort(reason="not_supported")
        await self.async_set_unique_id(self._ble_address)
        self._abort_if_unique_id_configured(
            updates={CONF_BLUETOOTH_REACHED: True}, reload_on_update=False
        )
        self.context["title_placeholders"] = {
            "name": discovery_info.name or DEFAULT_NAME,
            "address": self._ble_address,
        }
        return await self.async_step_bluetooth_confirm()

    async def async_step_dhcp(self, discovery_info: DhcpServiceInfo) -> ConfigFlowResult:
        """Follow a configured frame to its new IP address."""
        host = discovery_info.ip
        entry = async_frame_with_wifi_mac(self.hass, discovery_info.macaddress)
        if entry and host != entry.data[CONF_HOST] and is_private_frame_ip(host):
            # Anything on the network can claim a MAC address, so ask the frame itself.
            frame = await _read_frame_after_wake(self.hass, host)
            if frame and frame.bt_mac_norm == entry.runtime_data.frame_id:
                # A reload could interrupt an action that is using this wake.
                entry.runtime_data.api_client.use_host(host)
        return self.async_abort(reason="already_configured")

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="bluetooth_confirm",
                data_schema=vol.Schema({}),
                description_placeholders={"name": self.context["title_placeholders"]["name"]},
            )
        return await self._wake_and_discover()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            selected = user_input[CONF_DISCOVERED_DEVICE]
            if selected == "manual":
                return await self.async_step_manual()
            if selected in self._bluetooth_addresses:
                self._ble_address = selected
                return await self._wake_and_discover()

        labels: dict[str, str] = {}
        if "bluetooth" in self.hass.config.components:
            # Older Home Assistant versions expose only the advertisement cache.
            if request_scan := getattr(bluetooth, "async_request_active_scan", None):
                await request_scan(self.hass, DISCOVERY_TIMEOUT)
            for info in bluetooth.async_discovered_service_info(self.hass, connectable=True):
                mac = normalize_bt_mac(info.address)
                if mac and _is_probably_bloomin8(info):
                    labels[mac] = f"{info.name or DEFAULT_NAME} ({mac})"

        self._bluetooth_addresses = set(labels)
        configured = self._async_current_ids()
        options = [
            selector.SelectOptionDict(value=mac, label=label)
            for mac, label in sorted(labels.items(), key=lambda item: item[1])
            if mac not in configured
        ]
        if not options:
            return await self.async_step_manual()
        options.append(selector.SelectOptionDict(value="manual", label="manual"))
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DISCOVERED_DEVICE): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=options,
                            translation_key=CONF_DISCOVERED_DEVICE,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    ),
                }
            ),
        )

    @callback
    def _record_connection(self, address: str) -> None:
        self._connected_address = address

    @callback
    def _record_ssid(self, ssid: str) -> None:
        # A greeting can name the network before the frame has an IP address.
        self._reported_ssid = ssid

    async def async_step_recovery(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            if user_input["action"] == "wifi":
                return await self.async_step_wifi()
            return await self._wake_and_discover()
        return self.async_show_form(
            step_id="recovery",
            data_schema=vol.Schema({
                vol.Required("action", default="retry"): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["retry", "wifi"], translation_key="recovery_action",
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }),
            errors={"base": "frame_wifi_unreachable" if self._reported_ssid else "frame_unreachable"},
            description_placeholders={"ssid": self._reported_ssid} if self._reported_ssid else {},
        )

    async def async_step_wifi(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._ble_address is not None
        errors = {}
        if self._wifi_networks is None:
            result = await async_ble_wake(self.hass, self._ble_address, scan_wifi=True)
            strongest_first = sorted(result.networks or [], key=lambda item: item[1], reverse=True)
            self._wifi_networks = list(dict.fromkeys(name for name, _ in strongest_first if name))
        suggested = {}
        if user_input is not None:
            suggested = {key: value for key, value in user_input.items() if key != "password"}
            ssid = user_input["manual_ssid"] if user_input["ssid"] == MANUAL_NETWORK else user_input["ssid"]
            name = user_input.get(CONF_NAME, "").strip()
            frame = await _read_frame(self.hass, self._joined_host) if self._joined_host else None
            if not frame or frame.bt_mac_norm != self._ble_address or frame.ssid != ssid:
                result = await async_ble_wake(
                    self.hass, self._ble_address, wifi=(ssid, user_input.get("password", "")),
                    on_connected=self._record_connection,
                )
                frame = await _read_frame_after_wake(self.hass, result.ip_address) if result.ip_address else None
            if not frame or frame.bt_mac_norm != self._ble_address or frame.ssid != ssid:
                errors["base"] = "wifi_join_failed"
            elif not name or name == frame.name:
                return await self._finish(frame, wifi_provisioned=True)
            else:
                self._joined_host = frame.host
                if await EinkCanvasApiClient(self.hass, frame.host).update_settings({CONF_NAME: name}):
                    frame.name = name
                    return await self._finish(frame, wifi_provisioned=True)
                errors["base"] = "name_update_failed"
        return self._show_wifi_form(errors, suggested)

    def _show_wifi_form(self, errors: dict[str, str], suggested: dict[str, Any]) -> ConfigFlowResult:
        conditional = getattr(data_entry_flow, "Required", None)
        if "ssid" not in suggested and self._reported_ssid:
            suggested["ssid"] = self._reported_ssid
            if conditional and self._wifi_networks and self._reported_ssid not in self._wifi_networks:
                suggested.update(ssid=MANUAL_NETWORK, manual_ssid=self._reported_ssid)
        fields: dict[Any, Any] = {vol.Optional(CONF_NAME): str}
        if self._wifi_networks:
            options = [selector.SelectOptionDict(value=name, label=name) for name in self._wifi_networks]
            if conditional:
                options.append(selector.SelectOptionDict(value=MANUAL_NETWORK, label="Enter manually"))
            fields[vol.Required("ssid")] = selector.SelectSelector(selector.SelectSelectorConfig(
                options=options, mode=selector.SelectSelectorMode.DROPDOWN, custom_value=not conditional,
            ))
            if conditional:
                fields[conditional("manual_ssid", visible={"field": "ssid", "value": MANUAL_NETWORK})] = str
        else:
            fields[vol.Required("ssid")] = str
        fields[vol.Optional("password")] = selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
        )
        schema = vol.Schema(fields)
        return self.async_show_form(
            step_id="wifi", errors=errors, description_placeholders={"address": self._ble_address or ""},
            data_schema=self.add_suggested_values_to_schema(
                schema, suggested
            ),
        )

    async def _wake_and_discover(self) -> ConfigFlowResult:
        assert self._ble_address is not None
        self._reported_ssid = None
        try:
            async with asyncio.timeout(DISCOVERY_TIMEOUT):
                result = await async_ble_wake(
                    self.hass, self._ble_address, read_ip=True, on_connected=self._record_connection,
                    on_ssid=self._record_ssid,
                )
                host = result.ip_address
        except TimeoutError:
            host = None
        if self._reported_ssid == "":
            return await self.async_step_wifi()
        if host:
            return await self._host_form("manual", {CONF_HOST: host}, already_woken=True)
        return await self._host_form("manual", None, already_woken=True)

    async def _finish(
        self, frame: _DiscoveredCandidate, entry: EinkCanvasConfigEntry | None = None,
        *, wifi_provisioned: bool = False, buzzer_action: str | None = None,
    ) -> ConfigFlowResult:
        title = frame.name or DEFAULT_NAME
        data: dict[str, Any] = {CONF_HOST: frame.host, CONF_NAME: title, CONF_MAC_ADDRESS: frame.bt_mac_norm}
        if (
            frame.bt_mac_norm in self._bluetooth_addresses
            or frame.bt_mac_norm == self._ble_address
            or frame.bt_mac_norm == self._connected_address
        ):
            data[CONF_BLUETOOTH_REACHED] = True
        existing = await self.async_set_unique_id(frame.bt_mac_norm, raise_on_progress=False)
        if existing and existing is not entry:
            return self.async_abort(reason="already_configured")
        legacy = self.hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, frame.sn)
        if legacy is not None and legacy is not entry:
            if not legacy.data.get(CONF_MAC_ADDRESS):
                self.hass.config_entries.async_update_entry(
                    legacy,
                    unique_id=frame.bt_mac_norm,
                    data={**legacy.data, CONF_MAC_ADDRESS: frame.bt_mac_norm},
                )
                self.hass.config_entries.async_schedule_reload(legacy.entry_id)
            return self.async_abort(reason="already_configured")
        if entry is not None:
            if entry.unique_id and entry.unique_id not in (frame.bt_mac_norm, frame.sn):
                return self.async_abort(reason="wrong_device")
            return self.async_update_reload_and_abort(
                entry, unique_id=frame.bt_mac_norm, title=title, data_updates=data
            )
        if wifi_provisioned and buzzer_action is None:
            api = EinkCanvasApiClient(self.hass, frame.host)
            if not await api.async_disable_upstream_pull():
                self._joined_host = frame.host
                self._reported_ssid = frame.ssid
                return self._show_wifi_form({"base": "disable_pull_failed"}, {CONF_NAME: frame.name})
        if frame.beep_on and buzzer_action is None:
            self._pending_buzzer = (frame, wifi_provisioned)
            return await self.async_step_buzzer()
        if buzzer_action == "disable":
            api = EinkCanvasApiClient(self.hass, frame.host, mac_address=frame.bt_mac_norm)
            if not await api.update_settings({"beep_on": False}):
                return self._show_buzzer_form({"base": "buzzer_update_failed"})
        if wifi_provisioned and frame.screen_model:
            api = EinkCanvasApiClient(self.hass, frame.host, mac_address=frame.bt_mac_norm)
            if buzzer_action == "keep_enabled":
                await api.async_ensure_awake()
            await api.async_install_default_ripple(frame.screen_model)
        return self.async_create_entry(title=title, data=data)

    async def async_step_buzzer(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is None:
            return self._show_buzzer_form()
        assert self._pending_buzzer is not None
        frame, wifi_provisioned = self._pending_buzzer
        return await self._finish(frame, wifi_provisioned=wifi_provisioned, buzzer_action=user_input["action"])

    def _show_buzzer_form(self, errors: dict[str, str] | None = None) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="buzzer",
            data_schema=vol.Schema({
                vol.Required("action"): selector.SelectSelector(selector.SelectSelectorConfig(
                    options=["disable", "keep_enabled"], translation_key="buzzer_action",
                    mode=selector.SelectSelectorMode.LIST,
                )),
            }),
            errors=errors,
        )

    async def async_step_manual(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._host_form("manual", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._host_form("reconfigure", user_input, self._get_reconfigure_entry())

    async def _host_form(
        self,
        step: str,
        user_input: dict[str, Any] | None,
        entry: EinkCanvasConfigEntry | None = None,
        *,
        already_woken: bool = False,
    ) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            if already_woken:
                frame = await _read_frame_after_wake(self.hass, host)
            else:
                frame = await _read_frame(self.hass, host)
            wake_address = self._ble_address or (
                entry.data.get(CONF_MAC_ADDRESS) if entry else None
            )
            if frame is None and wake_address and not already_woken:
                result = await async_ble_wake(
                    self.hass, wake_address, on_connected=self._record_connection
                )
                if result.attempted:
                    await asyncio.sleep(10)
                frame = await _read_frame(self.hass, host)
            if frame is None:
                errors["base"] = ERROR_CANNOT_CONNECT
            elif self._ble_address and self._ble_address != frame.bt_mac_norm:
                errors["base"] = "wrong_device"
            else:
                return await self._finish(frame, entry)
        if already_woken and (user_input is None or errors.get("base") == ERROR_CANNOT_CONNECT):
            if self._connected_address == self._ble_address:
                return await self.async_step_recovery()
            if user_input is None:
                errors["base"] = "discovery_failed"
        schema = vol.Schema({vol.Required(CONF_HOST): str})
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input if user_input is not None else entry.data if entry else None
            ),
            errors=errors,
        )


class FrameOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        options = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_BLUETOOTH_PRESENCE, default=options.get(CONF_BLUETOOTH_PRESENCE, "auto")
                    ): selector.SelectSelector(selector.SelectSelectorConfig(
                        options=["auto", "always", "never"], translation_key=CONF_BLUETOOTH_PRESENCE,
                    )),
                    vol.Required(
                        CONF_ORIENTATION, default=options.get(CONF_ORIENTATION, DEFAULT_ORIENTATION)
                    ): vol.In([ORIENTATION_PORTRAIT, ORIENTATION_LANDSCAPE]),
                    vol.Required(
                        CONF_FILL_MODE, default=options.get(CONF_FILL_MODE, DEFAULT_FILL_MODE)
                    ): vol.In([FILL_MODE_AUTO, FILL_MODE_CONTAIN, FILL_MODE_COVER]),
                    vol.Required(
                        CONF_CONTAIN_COLOR,
                        default=options.get(CONF_CONTAIN_COLOR, DEFAULT_CONTAIN_COLOR),
                    ): vol.In(list(CONTAIN_COLORS)),
                }
            ),
        )
