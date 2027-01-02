"""Frame setup, wake behavior, and upgrade tests."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.components.bluetooth.match import BluetoothMatcherIndex
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from custom_components import bloomin8_eink_canvas as integration
from custom_components.bloomin8_eink_canvas import config_flow as flow


MAC = "AA:BB:CC:DD:EE:FF"
HOST = "192.168.1.9"
INFO = {"type": "warptrek", "name": "Kitchen", "bt_mac": "aabbccddeeff", "sn": "123"}


class FrameSetupTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.flow = flow.EinkDisplayConfigFlow()
        self.flow.hass = Mock()
        self.flow.handler = integration.DOMAIN
        self.flow.context = {}
        self.flow.flow_id = "test"
        self.flow.async_set_unique_id = AsyncMock(return_value=None)
        self.flow._abort_if_unique_id_configured = Mock()
        self.flow.hass.config_entries.async_entry_for_domain_unique_id.return_value = None
        self.read = AsyncMock(return_value=INFO)
        self.enterContext(
            patch.object(flow, "EinkCanvasApiClient", return_value=Mock(get_device_info=self.read))
        )
        self.disable_pull = flow.EinkCanvasApiClient.return_value.async_disable_upstream_pull = AsyncMock(return_value=True)
        self.wake = self.enterContext(patch.object(flow, "async_ble_wake"))

        self.wake.return_value.ip_address = HOST
        self.wake.return_value.networks = []

    def test_proxy_service_data_discovery(self):
        manifest = json.loads(Path(integration.__file__).with_name("manifest.json").read_text())
        index = BluetoothMatcherIndex()
        for matcher in manifest["bluetooth"]:
            index.add(matcher)
        index.build()

        advertisement = SimpleNamespace(
            name="Living Room",
            connectable=True,
            service_uuids=[],
            service_data={"0000180a-0000-1000-8000-00805f9b34fb": b""},
            manufacturer_data={319: bytes.fromhex("0049d083addd4241545430323830")},
        )
        self.assertTrue(index.match(advertisement))
        self.assertTrue(flow._is_probably_bloomin8(advertisement))

    async def test_manual_retry_and_save(self):
        self.read.side_effect = [None, INFO]
        result = await self.flow.async_step_manual({"host": HOST})
        self.assertEqual(result["errors"], {"base": "cannot_connect"})
        (field,) = result["data_schema"].schema
        self.assertEqual(field.description["suggested_value"], HOST)
        result = await self.flow.async_step_manual({"host": HOST})
        self.assertEqual(result["data"], {"host": HOST, "name": "Kitchen", "mac_address": MAC})
        self.flow.async_set_unique_id.assert_awaited_once_with(MAC, raise_on_progress=False)
        self.wake.assert_not_awaited()

    async def test_new_setup_asks_before_disabling_buzzer(self):
        self.read.return_value = INFO | {"beep_on": True}
        update = flow.EinkCanvasApiClient.return_value.update_settings = AsyncMock(return_value=True)
        result = await self.flow.async_step_manual({"host": HOST})
        self.assertEqual(result["step_id"], "buzzer")
        update.assert_not_awaited()
        result = await self.flow.async_step_buzzer({"action": "disable"})
        self.assertEqual(result["data"]["mac_address"], MAC)
        update.assert_awaited_once_with({"beep_on": False})

    async def test_buzzer_can_stay_on_after_a_failed_update(self):
        self.read.return_value = INFO | {"beep_on": True}
        update = flow.EinkCanvasApiClient.return_value.update_settings = AsyncMock(return_value=False)
        await self.flow.async_step_manual({"host": HOST})
        result = await self.flow.async_step_buzzer({"action": "disable"})
        self.assertEqual(result["step_id"], "buzzer")
        self.assertEqual(result["errors"], {"base": "buzzer_update_failed"})
        result = await self.flow.async_step_buzzer({"action": "keep_enabled"})
        self.assertEqual(result["data"]["mac_address"], MAC)
        update.assert_awaited_once_with({"beep_on": False})

    async def test_existing_frame_keeps_beeper_setting(self):
        self.read.return_value = INFO | {"beep_on": True}
        self.flow.async_set_unique_id.return_value = Mock()
        result = await self.flow.async_step_manual({"host": HOST})
        self.assertEqual(result["reason"], "already_configured")
        flow.EinkCanvasApiClient.return_value.update_settings.assert_not_called()

    async def test_later_bluetooth_discovery_links_to_ip_entry(self):
        result = await self.flow.async_step_manual({"host": HOST})
        entry = Mock(
            spec=ConfigEntry, data=result["data"], state=ConfigEntryState.LOADED, source="user"
        )
        self.assertNotIn("bluetooth_reached", entry.data)
        entries = self.flow.hass.config_entries
        entries.async_entry_for_domain_unique_id.side_effect = (
            lambda domain, unique_id: entry if (domain, unique_id) == (integration.DOMAIN, MAC) else None
        )
        discovery = flow.EinkDisplayConfigFlow()
        discovery.handler = integration.DOMAIN
        discovery.hass = self.flow.hass
        discovery.context = {"source": "bluetooth"}
        discovery._async_in_progress = Mock(return_value=[])
        advertisement = SimpleNamespace(
            address=MAC, name="BLOOMIN8", manufacturer_data={319: bytes(6) + b"BATT0280"}, service_uuids=[]
        )
        self.read.reset_mock()
        with self.assertRaises(AbortFlow) as abort:
            await discovery.async_step_bluetooth(advertisement)
        self.assertEqual(abort.exception.reason, "already_configured")
        entries.async_update_entry.assert_called_once_with(
            entry, data={**entry.data, "bluetooth_reached": True}
        )
        entries.async_schedule_reload.assert_not_called()
        self.wake.assert_not_awaited()
        self.read.assert_not_awaited()

    async def test_bluetooth_card_reads_ip_before_connecting(self):
        advertisement = SimpleNamespace(
            address=MAC,
            name="Kitchen",
            service_uuids=[],
            manufacturer_data={319: bytes(6) + b"BATT0280"},
        )
        self.flow.hass.config.components = {"bluetooth"}
        scan = self.enterContext(
            patch.object(flow.bluetooth, "async_request_active_scan", create=True)
        )
        result = await self.flow.async_step_bluetooth(advertisement)
        self.assertEqual(result["step_id"], "bluetooth_confirm")
        self.assertFalse(result["data_schema"].schema)
        self.assertEqual(result["description_placeholders"], {"name": "Kitchen"})
        self.wake.assert_not_awaited()
        self.read.assert_not_awaited()

        def connect(hass, address, *, read_ip, on_connected, on_ssid):
            on_connected(address)
            return self.wake.return_value

        self.wake.side_effect = connect
        result = await self.flow.async_step_bluetooth_confirm({})
        self.assertIs(result["data"]["bluetooth_reached"], True)
        scan.assert_not_called()
        self.wake.assert_awaited_once_with(
            self.flow.hass, MAC, read_ip=True, on_connected=self.flow._record_connection,
            on_ssid=self.flow._record_ssid,
        )
        self.assertEqual(result["data"]["host"], HOST)

    async def test_selected_frame_starts_http_after_wake(self):
        self.flow._bluetooth_addresses = {MAC}
        self.read.side_effect = [None, None, INFO]
        with patch.object(flow.asyncio, "sleep", new_callable=AsyncMock) as delay:
            result = await self.flow.async_step_user({"discovered_device": MAC})
        self.assertEqual(result["data"]["host"], HOST)
        self.assertEqual(delay.await_count, 2)
        self.wake.assert_awaited_once_with(
            self.flow.hass, MAC, read_ip=True, on_connected=self.flow._record_connection,
            on_ssid=self.flow._record_ssid,
        )

    async def test_reported_ip_is_editable_after_failed_connection(self):
        self.flow._ble_address = MAC
        self.read.return_value = None
        with patch.object(flow, "HTTP_READY_TIMEOUT", 0.01):
            result = await self.flow.async_step_bluetooth_confirm({})
        self.assertEqual(result["step_id"], "manual")
        self.assertEqual(result["errors"], {"base": "cannot_connect"})
        (field,) = result["data_schema"].schema
        self.assertEqual(field.description["suggested_value"], HOST)
        self.wake.assert_awaited_once()
        self.read.return_value = INFO
        result = await self.flow.async_step_manual({"host": "192.0.2.2"})
        self.assertEqual(result["data"]["host"], "192.0.2.2")

    async def test_reported_network_survives_ip_timeout_or_unreachable_host(self):
        self.flow._ble_address = MAC
        self.read.return_value = None

        async def wake(*args, on_connected, on_ssid, **kwargs):
            on_connected(MAC)
            on_ssid("Kitchen Wi-Fi")
            if not self.wake.return_value.ip_address:
                await asyncio.Future()
            return self.wake.return_value

        self.wake.side_effect = wake
        for host in (None, HOST):
            with self.subTest(host=host), patch.object(flow, "DISCOVERY_TIMEOUT", 0.01), patch.object(flow, "HTTP_READY_TIMEOUT", 0.01):
                self.wake.return_value.ip_address = host
                result = await self.flow.async_step_bluetooth_confirm({})
                self.assertEqual(result["step_id"], "recovery")
                self.assertEqual(result["errors"], {"base": "frame_wifi_unreachable"})
                self.assertEqual(result["description_placeholders"], {"ssid": "Kitchen Wi-Fi"})

        self.wake.return_value.ip_address = HOST
        self.read.return_value = INFO
        result = await self.flow.async_step_recovery({"action": "retry"})
        self.assertEqual(result["data"]["host"], HOST)

    async def test_wifi_setup_retries_upstream_setting_without_rejoining(self):
        self.flow._ble_address = MAC
        self.flow._wifi_networks = ["Home"]
        self.read.return_value = INFO | {"sta_ssid": "Home"}
        self.disable_pull.side_effect = [False, True]
        result = await self.flow.async_step_wifi({"ssid": "Home", "password": "test-only"})
        self.assertEqual(result["step_id"], "wifi")
        self.assertEqual(result["errors"], {"base": "disable_pull_failed"})
        self.wake.reset_mock()
        result = await self.flow.async_step_wifi({"ssid": "Home"})
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(self.disable_pull.await_count, 2)
        self.wake.assert_not_awaited()

    async def test_upstream_setting_only_applies_to_newly_provisioned_frames(self):
        result = await self.flow.async_step_manual({"host": HOST})
        self.assertEqual(result["type"], "create_entry")
        self.disable_pull.assert_not_awaited()
        self.flow._ble_address = MAC
        self.flow._wifi_networks = []
        self.read.return_value = INFO | {"sta_ssid": "Home"}
        self.flow.async_set_unique_id.return_value = Mock()
        result = await self.flow.async_step_wifi({"ssid": "Home"})
        self.assertEqual(result["reason"], "already_configured")
        self.disable_pull.assert_not_awaited()

    async def test_wifi_setup_verifies_network_and_discards_credentials(self):
        self.flow._ble_address = MAC
        self.flow._record_connection(MAC)
        self.wake.return_value.ip_address = None
        result = await self.flow.async_step_bluetooth_confirm({})
        self.assertEqual(result["step_id"], "recovery")
        self.assertEqual(result["errors"], {"base": "frame_unreachable"})
        result = await self.flow.async_step_recovery({"action": "wifi"})
        self.wake.return_value.ip_address = HOST
        self.assertEqual(result["step_id"], "wifi")
        self.assertEqual(result["description_placeholders"], {"address": MAC})
        strings = json.loads(Path(integration.__file__).with_name("strings.json").read_text())
        self.assertIn("unencrypted Bluetooth", strings["config"]["step"]["wifi"]["description"])
        self.assertEqual(list(result["data_schema"].schema), ["name", "ssid", "password"])
        fields = {"name": "Living Room", "ssid": "Test network", "password": "test-only"}
        rename = AsyncMock(side_effect=[False, True])
        flow.EinkCanvasApiClient.return_value.update_settings = rename
        install_ripple = flow.EinkCanvasApiClient.return_value.async_install_default_ripple = AsyncMock()
        ensure_awake = flow.EinkCanvasApiClient.return_value.async_ensure_awake = AsyncMock(return_value=True)
        self.read.return_value = INFO | {"sta_ssid": "Previous network"}
        retry = await self.flow.async_step_wifi(fields)
        self.assertEqual(retry["errors"], {"base": "wifi_join_failed"})
        rename.assert_not_awaited()
        self.read.return_value = INFO | {"sta_ssid": "Test network", "screen_model": "EL285TW2", "beep_on": True}
        retry = await self.flow.async_step_wifi(fields)
        self.assertEqual(retry["errors"], {"base": "name_update_failed"})
        install_ripple.assert_not_awaited()
        self.wake.reset_mock()
        result = await self.flow.async_step_wifi({"name": "Living Room", "ssid": "Test network"})
        self.wake.assert_not_awaited()
        rename.assert_awaited_with({"name": "Living Room"})
        self.assertEqual(result["step_id"], "buzzer")
        install_ripple.assert_not_awaited()
        result = await self.flow.async_step_buzzer({"action": "keep_enabled"})
        self.disable_pull.assert_awaited_once_with()
        self.assertEqual(rename.await_count, 2)
        ensure_awake.assert_awaited_once_with()
        install_ripple.assert_awaited_once_with("EL285TW2")
        self.assertEqual(result["title"], "Living Room")
        self.assertEqual(result["data"]["mac_address"], MAC)
        self.assertNotIn("password", result["data"])
        self.assertNotIn("ssid", result["data"])

    async def test_bluetooth_timeout_opens_manual_form(self):
        self.flow._ble_address = MAC

        async def stalled(*args, **kwargs):
            await asyncio.Future()

        self.wake.side_effect = stalled
        with patch.object(flow, "DISCOVERY_TIMEOUT", 0.01):
            result = await self.flow.async_step_bluetooth_confirm({})
        self.assertEqual(result["step_id"], "manual")
        self.read.assert_not_awaited()

    async def test_manual_fallback_rejects_other_frame(self):
        self.flow._ble_address = "11:22:33:44:55:66"
        self.wake.return_value.ip_address = None
        result = await self.flow.async_step_bluetooth_confirm({})
        self.assertEqual(result["step_id"], "manual")
        result = await self.flow.async_step_manual({"host": HOST})
        self.assertEqual(result["errors"], {"base": "wrong_device"})

    async def test_options_defaults_and_save(self):
        options = self.flow.async_get_options_flow(Mock())
        options.handler = options.flow_id = "entry"
        options.hass = self.flow.hass
        options.hass.config_entries.async_get_known_entry.return_value.options = {}
        result = await options.async_step_init()
        defaults = result["data_schema"]({})
        self.assertEqual(
            defaults, {"bluetooth_presence": "auto", "orientation": "portrait", "fill_mode": "auto", "contain_color": "white"}
        )
        selected = {**defaults, "fill_mode": "cover"}
        self.assertEqual((await options.async_step_init(selected))["data"], selected)

    async def test_malformed_device_address(self):
        self.read.return_value = INFO | {"bt_mac": "xxaabbccddeeff"}
        result = await self.flow.async_step_manual({"host": HOST})
        self.assertEqual(result["errors"], {"base": "cannot_connect"})

    async def test_migrate_preferences_and_remove_name_entity(self):
        entry = Mock(
            spec=ConfigEntry,
            entry_id="frame",
            version=1,
            minor_version=1,
            options={},
            data={
                "host": HOST,
                "orientation": "landscape",
                "fill_mode": "cover",
                "contain_color": "black",
                "ble_auto_wake": False,
                "name": "Old name",
            },
        )
        registry = Mock()
        text = SimpleNamespace(domain="text", platform=integration.DOMAIN, entity_id="text.kitchen")
        wake = SimpleNamespace(
            domain="button", platform=integration.DOMAIN,
            entity_id="button.custom_wake", unique_id=f"eink_display_{HOST}_bt_wake",
        )
        with (
            patch.object(
                integration, "Store", return_value=Mock(async_load=AsyncMock(return_value=INFO))
            ),
            patch.object(integration.er, "async_get", return_value=registry),
            patch.object(integration.er, "async_entries_for_config_entry", return_value=[text, wake]),
        ):
            self.assertTrue(await integration.async_migrate_entry(self.flow.hass, entry))
        self.flow.hass.config_entries.async_update_entry.assert_called_once_with(
            entry,
            data={"host": HOST, "name": "Kitchen", "mac_address": MAC},
            options={"orientation": "landscape", "fill_mode": "cover", "contain_color": "black"},
            title="Kitchen",
            minor_version=9,
            unique_id=MAC,
        )
        registry.async_remove.assert_called_once_with("text.kitchen")

    async def test_proxy_wake_skips_local_adapter(self):
        from custom_components.bloomin8_eink_canvas import ble_wake

        hass = self.flow.hass
        hass.config.components = {"bluetooth"}
        local = Mock(advertisement=Mock(rssi=-20))
        proxy = Mock(
            advertisement=Mock(rssi=-65), scanner=Mock(spec=flow.bluetooth.BaseHaRemoteScanner)
        )
        connector = Mock()
        proxy.scanner.connector = connector
        client = connector.client.return_value
        client.connect = AsyncMock()
        client.write_gatt_char = AsyncMock()
        client.disconnect = AsyncMock()
        with patch.object(
            flow.bluetooth, "async_scanner_devices_by_address", return_value=[local, proxy]
        ):
            reached = Mock()
            client.connect.side_effect = OSError("Out of range")
            result = await ble_wake.async_ble_wake(hass, MAC, on_connected=reached)
            self.assertFalse(result.ok)
            reached.assert_not_called()
            client.connect.side_effect = None
            client.disconnect.reset_mock()
            result = await ble_wake.async_ble_wake(hass, MAC, on_connected=reached)
            reached.assert_called_once_with(MAC)
        self.assertTrue(result.ok)
        local.scanner.connector.client.assert_not_called()
        self.assertEqual(
            [call.args[1] for call in client.write_gatt_char.await_args_list], [b"\x01", b"\x00"]
        )
        client.disconnect.assert_awaited_once()
        with patch.object(flow.bluetooth, "async_scanner_devices_by_address", return_value=[local]):
            self.assertFalse((await ble_wake.async_ble_wake(hass, MAC)).attempted)

    async def test_get_info_reassembles_notifications(self):
        from custom_components.bloomin8_eink_canvas.bluetooth_client import FrameBluetoothClient

        client = Mock()
        client.start_notify = AsyncMock()
        client.stop_notify = AsyncMock()

        async def write(char, command, response):
            self.assertEqual(command, b'{"cmd":"getInfo"}\r\n')
            self.assertFalse(response)
            receive = client.start_notify.await_args.args[1]
            receive(b'{"msg":"greet","data":{}}\r\n{"msg":"greet","data":{"si')
            receive(b'p":"192.168.1.9"}}\r\n')

        client.write_gatt_char = write
        info = await FrameBluetoothClient(client).get_info(wait_for_ip=True)
        self.assertEqual(info["sip"], HOST)
        client.stop_notify.assert_awaited_once()

    async def test_empty_connecting_opens_wifi_setup(self):
        from custom_components.bloomin8_eink_canvas.bluetooth_client import FrameBluetoothClient

        client = Mock(start_notify=AsyncMock(), stop_notify=AsyncMock())

        async def write(char, command, response):
            receive = client.start_notify.await_args.args[1]
            receive(b'{"msg":"greet","data":{"sta":0,"connecting":""}}\r\n')

        client.write_gatt_char = AsyncMock(side_effect=write)

        async def wake(hass, address, *, read_ip=False, on_connected=None, on_ssid=None, scan_wifi=False):
            if scan_wifi:
                return SimpleNamespace(networks=[])
            on_connected(address)
            info = await FrameBluetoothClient(client).get_info(wait_for_ip=True, on_ssid=on_ssid)
            return SimpleNamespace(ip_address=info.get("sip"))

        self.flow._ble_address = MAC
        self.wake.side_effect = wake
        result = await self.flow.async_step_bluetooth_confirm({})
        self.assertEqual(result["step_id"], "wifi")
        client.write_gatt_char.assert_awaited_once()
        self.read.assert_not_awaited()

    async def test_wifi_picker_retains_manual_name_on_retry(self):
        self.flow._ble_address = MAC
        self.wake.return_value.networks = [("Guest", -80), ("Home", -40), ("Guest", -60)]
        self.wake.return_value.ip_address = None
        form = await self.flow.async_step_wifi()
        schema = form["data_schema"].schema
        options = schema["ssid"].config["options"]
        self.assertEqual([item["value"] for item in options], ["Home", "Guest", flow.MANUAL_NETWORK])
        marker = next(key for key in schema if key == "manual_ssid")
        self.assertEqual(marker.visible, {"field": "ssid", "value": flow.MANUAL_NETWORK})
        retry = await self.flow.async_step_wifi({"ssid": flow.MANUAL_NETWORK, "manual_ssid": "Hidden"})
        self.wake.assert_awaited_with(self.flow.hass, MAC, wifi=("Hidden", ""), on_connected=self.flow._record_connection)
        marker = next(key for key in retry["data_schema"].schema if key == "manual_ssid")
        self.assertEqual(marker.description["suggested_value"], "Hidden")
        self.assertEqual(self.wake.await_count, 2)

    async def test_scan_wifi_collects_unique_pages(self):
        from custom_components.bloomin8_eink_canvas.bluetooth_client import FrameBluetoothClient

        client = Mock(start_notify=AsyncMock(), stop_notify=AsyncMock())

        async def write(char, command, response):
            self.assertEqual(command, b'{"cmd":"scanWiFi"}\r\n')
            receive = client.start_notify.await_args.args[1]
            for index, name in [(2, "Guest"), (2, "Guest"), (1, "Home")]:
                page = {
                    "msg": "scanWiFi",
                    "total": 2,
                    "index": index,
                    "list": [{"s": name, "r": -60}],
                }
                receive(json.dumps(page).encode() + b"\r\n")

        client.write_gatt_char = write
        self.assertEqual(
            await FrameBluetoothClient(client).scan_wifi(), [("Home", -60), ("Guest", -60)]
        )
        client.stop_notify.assert_awaited_once()

    async def test_wifi_scan_keeps_partial_results(self):
        from custom_components.bloomin8_eink_canvas.bluetooth_client import FrameBluetoothClient

        client = Mock(start_notify=AsyncMock(), stop_notify=AsyncMock())

        async def write(*args, **kwargs):
            receive = client.start_notify.await_args.args[1]
            receive(b'{"msg":"scanWiFi","index":1,"total":2,"list":[{"s":"Home","r":-60}]}\r\n')

        client.write_gatt_char = write
        timeout = asyncio.timeout
        with patch.object(asyncio, "timeout", side_effect=lambda _: timeout(0.01)):
            self.assertEqual(await FrameBluetoothClient(client).scan_wifi(), [("Home", -60)])
        client.stop_notify.assert_awaited_once()

    async def test_cached_setup_finishes_before_network_refresh(self):
        hass = self.flow.hass
        hass.data = {}
        entry = Mock(entry_id="id", data={"host": HOST}, title="Kitchen")
        coordinator = Mock(data=None)
        release = asyncio.Event()
        coordinator.async_refresh = AsyncMock(side_effect=release.wait)

        async def load_cache():
            coordinator.data = INFO

        async def add_entities(*_):
            self.assertEqual(entry.runtime_data.coordinator.data, INFO)
            coordinator.async_refresh.assert_not_called()

        coordinator.async_load_cached_data = load_cache
        hass.config_entries.async_forward_entry_setups = add_entities
        with (
            patch.object(integration, "EinkCanvasApiClient"),
            patch.object(integration, "EinkCanvasDeviceInfoCoordinator", return_value=coordinator),
            patch.object(integration.dr, "async_get"),
            patch.object(integration, "FrameLibrary", return_value=Mock(collection={}, async_load=AsyncMock())),
            patch("custom_components.bloomin8_eink_canvas.panel.async_show_panel"),
        ):
            self.assertTrue(await integration.async_setup_entry(hass, entry))
        entry.async_create_background_task.assert_called_once()
        task = asyncio.create_task(entry.async_create_background_task.call_args.args[1])
        await asyncio.sleep(0)
        coordinator.async_refresh.assert_awaited_once()
        self.assertFalse(task.done())
        release.set()
        await task

    async def test_existing_entry_learns_mac_on_first_update(self):
        hass = self.flow.hass
        hass.data = {}
        entry = Mock(entry_id="id", data={"host": HOST}, title="Kitchen")
        entry.async_create_background_task.side_effect = (
            lambda hass, coro, name, **kwargs: asyncio.create_task(coro)
        )
        coordinator = Mock(data=None, async_load_cached_data=AsyncMock(), async_refresh=AsyncMock())
        coordinator.async_refresh.side_effect = lambda: setattr(coordinator, "data", {"name": "Kitchen"})
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        with (
            patch.object(integration, "EinkCanvasApiClient"),
            patch.object(integration, "EinkCanvasDeviceInfoCoordinator", return_value=coordinator),
            patch.object(integration.dr, "async_get") as registry,
            patch.object(integration, "FrameLibrary", return_value=Mock(collection={}, async_load=AsyncMock())),
            patch("custom_components.bloomin8_eink_canvas.panel.async_show_panel"),
        ):
            await integration.async_setup_entry(hass, entry)
            await asyncio.sleep(0)
            coordinator.async_refresh.assert_awaited_once()
            hass.config_entries.async_update_entry.assert_not_called()
            coordinator.data = INFO | {"board_model": "AB0128.5", "version": "0.3.1", "wifi_mac": "3844be000001"}
            (listener,) = coordinator.async_add_listener.call_args.args
            listener()
            metadata = registry.return_value.async_get_or_create.call_args.kwargs
            self.assertEqual(metadata["sw_version"], "0.3.1")
            self.assertEqual(metadata["hw_version"], "AB0128.5")
            self.assertEqual(metadata["serial_number"], "123")
            self.assertEqual(metadata["connections"], {("mac", "38:44:BE:00:00:01")})
        hass.config_entries.async_update_entry.assert_called_once_with(
            entry, unique_id=MAC, data={"host": HOST, "mac_address": MAC}
        )
        hass.config_entries.async_schedule_reload.assert_called_once_with("id")

    async def test_existing_entry_remembers_first_proxy_connection(self):
        hass = self.flow.hass
        hass.data = {}
        entry = Mock(entry_id="id", data={"host": HOST, "mac_address": MAC}, title="Kitchen")
        entry.async_create_background_task.side_effect = (
            lambda hass, coro, name, **kwargs: asyncio.create_task(coro)
        )
        coordinator = Mock(data=None, async_load_cached_data=AsyncMock(), async_refresh=AsyncMock())
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        update = hass.config_entries.async_update_entry
        update.side_effect = lambda entry, *, data: setattr(entry, "data", data)
        with (
            patch.object(integration, "EinkCanvasApiClient") as api,
            patch.object(integration, "_migrate_frame_ids"),
            patch.object(integration.dr, "async_get") as registry,
            patch.object(integration, "EinkCanvasDeviceInfoCoordinator", return_value=coordinator),
            patch.object(integration, "FrameLibrary", return_value=Mock(collection={}, async_load=AsyncMock())),
            patch("custom_components.bloomin8_eink_canvas.panel.async_show_panel"),
        ):
            await integration.async_setup_entry(hass, entry)
            await asyncio.sleep(0)
        self.assertEqual(
            registry.return_value.async_get_or_create.call_args.kwargs["connections"], {("bluetooth", MAC)}
        )
        connected = api.call_args.kwargs["on_ble_connected"]
        update.assert_not_called()
        connected(MAC)
        connected(MAC)
        update.assert_called_once_with(
            entry, data={"host": HOST, "mac_address": MAC, "bluetooth_reached": True}
        )

    async def test_user_scans_once_and_only_wakes_selection(self):
        other = "11:22:33:44:55:66"
        self.flow.hass.config.components = {"bluetooth"}
        self.flow._async_current_ids = Mock(return_value=set())

        def advertisement(mac):
            return SimpleNamespace(
                address=mac, name="BLOOMIN8", manufacturer_data={319: bytes(6) + b"BATT0280"}, service_uuids=[]
            )

        scan = self.enterContext(patch.object(flow.bluetooth, "async_request_active_scan"))
        with patch.object(
            flow.bluetooth,
            "async_discovered_service_info",
            return_value=[advertisement(MAC), advertisement(other)],
        ):
            result = await self.flow.async_step_user()
        self.assertEqual(set(result["data_schema"].schema), {"discovered_device"})
        field = result["data_schema"].schema["discovered_device"]
        self.assertEqual({opt["value"] for opt in field.config["options"]}, {MAC, other, "manual"})
        self.assertEqual(len(field.config["options"]), 3)
        self.wake.assert_not_awaited()
        self.assertEqual(
            (await self.flow.async_step_user({"discovered_device": "manual"}))["step_id"], "manual"
        )
        self.assertEqual(
            (await self.flow.async_step_user({"discovered_device": MAC}))["data"]["host"], HOST
        )
        self.wake.assert_awaited_once_with(
            self.flow.hass, MAC, read_ip=True, on_connected=self.flow._record_connection,
            on_ssid=self.flow._record_ssid,
        )
        scan.assert_awaited_once_with(self.flow.hass, 10)

    async def test_user_goes_to_manual_when_no_new_frames(self):
        self.flow.hass.config.components = set()
        self.flow._async_current_ids = Mock(return_value={MAC})
        result = await self.flow.async_step_user()
        self.assertEqual(result["step_id"], "manual")
        self.assertFalse(result["errors"])
        self.wake.assert_not_awaited()

    async def test_discovery_filters_and_legacy_scan_api(self):
        ad = SimpleNamespace(address=MAC, name="Other", manufacturer_data={}, service_uuids=[])
        self.assertEqual((await self.flow.async_step_bluetooth(ad))["reason"], "not_supported")
        ad.name = "BLOOMIN8"
        ad.service_uuids = ["0000fff0-0000-1000-8000-00805f9b34fb"]
        self.assertFalse(flow._is_probably_bloomin8(ad))
        ad.manufacturer_data = {319: bytes(6) + b"BATT0280"}
        ad.address = "invalid"
        self.assertEqual((await self.flow.async_step_bluetooth(ad))["reason"], "not_supported")
        self.flow.hass.config.components = {"bluetooth"}
        self.flow._async_current_ids = Mock(return_value=set())
        with (
            patch.object(flow.bluetooth, "async_request_active_scan", None),
            patch.object(flow.bluetooth, "async_discovered_service_info", return_value=[ad]),
        ):
            result = await self.flow.async_step_user({"discovered_device": "expired"})
            self.assertEqual(result["step_id"], "manual")

    async def test_reconfigure_checks_identity_and_recovers_after_wake(self):
        entry = Mock(data={"host": HOST, "mac_address": MAC}, unique_id="Other")
        self.flow._get_reconfigure_entry = Mock(return_value=entry)
        self.flow.async_update_reload_and_abort = Mock(return_value={"reason": "reconfigure_successful"})
        self.assertEqual((await self.flow.async_step_reconfigure())["step_id"], "reconfigure")
        self.assertEqual((await self.flow.async_step_reconfigure({"host": HOST}))["reason"], "wrong_device")
        entry.unique_id = MAC
        for attempted in (False, True):
            self.read.side_effect = [None, INFO]
            self.wake.return_value.attempted = attempted
            with patch.object(asyncio, "sleep", new_callable=AsyncMock) as wait:
                self.assertEqual((await self.flow.async_step_reconfigure({"host": HOST}))["reason"], "reconfigure_successful")
                self.assertEqual(wait.await_count, int(attempted))
            self.assertEqual(self.flow.async_update_reload_and_abort.call_args.kwargs["data_updates"]["host"], HOST)

    async def test_dhcp_follows_only_the_configured_frame_to_a_new_address(self):
        entry = Mock(data={"host": HOST})
        entry.runtime_data.frame_id = MAC
        use_host = entry.runtime_data.api_client.use_host
        for known, host, info, followed in (
            (None, "192.168.1.10", INFO, False),
            (entry, HOST, INFO, False),
            (entry, "203.0.113.1", INFO, False),
            (entry, "192.168.1.10", INFO | {"bt_mac": "aabbccddee00"}, False),
            (entry, "192.168.1.10", INFO, True),
        ):
            with self.subTest(host=host, followed=followed), patch.object(
                flow, "async_frame_with_wifi_mac", return_value=known
            ) as find:
                self.read.return_value = info
                result = await self.flow.async_step_dhcp(DhcpServiceInfo(host, "espressif", "3844be000001"))
                self.assertEqual(result["reason"], "already_configured")
                self.assertEqual(find.call_args.args[1], "3844be000001")
                self.assertEqual(use_host.called, followed)
        use_host.assert_called_once_with("192.168.1.10")
        self.wake.assert_not_called()

    async def test_manual_duplicate_upgrades_legacy_identity(self):
        for mac in (None, MAC):
            entry = Mock(data={"host": HOST, "mac_address": mac})
            self.flow.hass.config_entries.async_entry_for_domain_unique_id.return_value = entry
            result = await self.flow.async_step_manual({"host": HOST})
            self.assertEqual(result["reason"], "already_configured")
        self.flow.hass.config_entries.async_schedule_reload.assert_called_once()

    async def test_wifi_network_suggestion_and_custom_entry(self):
        self.flow._ble_address = MAC
        self.flow._reported_ssid = "Hidden"
        self.flow._wifi_networks = ["Home"]
        result = await self.flow.async_step_wifi()
        fields = result["data_schema"].schema
        ssid = next(field for field in fields if field == "ssid")
        self.assertEqual(ssid.description["suggested_value"], flow.MANUAL_NETWORK)
        self.read.return_value = INFO | {"sta_ssid": "Home", "screen_model": "EL285TW2"}
        flow.EinkCanvasApiClient.return_value.async_install_default_ripple = AsyncMock()
        with patch.object(flow.data_entry_flow, "Required", None):
            form = await self.flow.async_step_wifi()
            self.assertTrue(form["data_schema"].schema["ssid"].config["custom_value"])
            result = await self.flow.async_step_wifi({"ssid": "Home"})
        self.assertEqual(result["data"]["host"], HOST)
        flow.EinkCanvasApiClient.return_value.async_install_default_ripple.assert_awaited_once_with("EL285TW2")

    async def test_proxy_wifi_commands_and_connection_loss(self):
        from custom_components.bloomin8_eink_canvas import ble_wake

        hass = self.flow.hass
        hass.config.components = set()
        self.assertFalse((await ble_wake.async_ble_wake(hass, "")).attempted)
        with patch.object(ble_wake.ir, "async_create_issue") as issue:
            self.assertFalse((await ble_wake.async_ble_wake(hass, MAC)).attempted)
            issue.assert_called_once()
        hass.config.components = {"bluetooth"}
        proxy = Mock(scanner=Mock(spec=flow.bluetooth.BaseHaRemoteScanner))
        connector = proxy.scanner.connector = Mock()
        client = connector.client.return_value
        client.connect = AsyncMock()
        client.disconnect = AsyncMock(side_effect=OSError("gone"))
        self.enterContext(patch.object(flow.bluetooth, "async_scanner_devices_by_address", return_value=[proxy]))
        connector.can_connect.return_value = False
        self.assertFalse((await ble_wake.async_ble_wake(hass, MAC)).attempted)
        connector.can_connect.return_value = True
        frame = AsyncMock()
        self.enterContext(patch.object(ble_wake, "FrameBluetoothClient", return_value=frame))
        self.enterContext(patch.object(asyncio, "sleep"))
        frame.scan_wifi.return_value = [("Home", -61)]
        self.assertEqual((await ble_wake.async_ble_wake(hass, MAC, scan_wifi=True)).networks, [("Home", -61)])
        frame.get_info.return_value = {"sip": HOST}
        self.assertEqual((await ble_wake.async_ble_wake(hass, MAC, wifi=("Home", "secret"))).ip_address, HOST)
        frame.connect_wifi.assert_awaited_once_with("Home", "secret")
        frame.wake.side_effect = OSError("lost connection")
        result = await ble_wake.async_ble_wake(hass, MAC)
        self.assertTrue(result.attempted)
        self.assertFalse(result.ok)

    async def test_controller_info_and_wifi_notifications(self):
        from custom_components.bloomin8_eink_canvas.bluetooth_client import FrameBluetoothClient

        client = Mock(start_notify=AsyncMock(), stop_notify=AsyncMock(), write_gatt_char=AsyncMock())
        frame = FrameBluetoothClient(client)
        client.read_gatt_char = AsyncMock(side_effect=[b"BLOOMIN8\x00", b"frame", b"1.2"])
        self.assertEqual(await frame.controller_info(), {"manufacturer": "BLOOMIN8", "model": "frame", "firmware": "1.2"})
        await frame.connect_wifi("Home", "pass")
        self.assertEqual(json.loads(client.write_gatt_char.await_args.args[1]), {"cmd": "connWiFi", "ssid": "Home", "pwd": "pass"})

        def write(char, command, response):
            receive = client.start_notify.await_args.args[1]
            receive(b"a" * 8200)
            receive(b"invalid\r\n")
            for data in [None, {"ssid": "Other"}, {"ssid": "Home", "sip": "bad"}, {"ssid": "Home", "sip": HOST}]:
                receive(json.dumps({"msg": "greet", "data": data}).encode() + b"\r\n")

        client.write_gatt_char.side_effect = write
        self.assertEqual((await frame.get_info(wait_for_ip=True, ssid="Home"))["sip"], HOST)
        client.write_gatt_char.side_effect = lambda *args, **kwargs: client.start_notify.await_args.args[1](
            b'{"msg":"scanWiFi","total":0}\r\n'
        )
        self.assertEqual(await frame.scan_wifi(), [])
        client.services = None
        with self.assertRaisesRegex(ValueError, "Frame characteristic unavailable"):
            await frame.wake()

    def test_legacy_schema_backend(self):
        import importlib.util
        import sys

        import voluptuous
        from custom_components.bloomin8_eink_canvas import schema

        spec = importlib.util.spec_from_file_location("legacy_frame_schema", schema.__file__)
        legacy = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"probatio": None}):
            spec.loader.exec_module(legacy)
        self.assertIs(legacy.vol, voluptuous)

    async def test_cold_ip_setup_retries_when_frame_is_offline(self):
        entry = Mock(data={"host": HOST}, title="Kitchen", entry_id="id")
        coordinator = Mock(data=None, async_refresh=AsyncMock(), async_load_cached_data=AsyncMock())
        hass = self.flow.hass
        self.enterContext(patch.object(integration.dr, "async_get"))
        self.enterContext(patch.object(integration, "EinkCanvasApiClient"))
        self.enterContext(patch.object(integration, "EinkCanvasDeviceInfoCoordinator", return_value=coordinator))
        self.enterContext(patch.object(integration, "FrameLibrary", return_value=Mock(collection={}, async_load=AsyncMock())))
        with self.assertRaises(integration.ConfigEntryNotReady) as raised:
            await integration.async_setup_entry(hass, entry)
        self.assertEqual(raised.exception.translation_key, "first_contact")
        coordinator.async_refresh.assert_awaited_once()
        hass.config_entries.async_forward_entry_setups.assert_not_called()
