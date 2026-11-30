import gzip
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from http_fixtures import set_body
from custom_components import bloomin8_eink_canvas as integration
from custom_components.bloomin8_eink_canvas import api_client, media_input, select
from custom_components.bloomin8_eink_canvas import coordinator as coordinator_module

LISTING = {
    "current": "Rain_Curtain",
    "max": 10,
    "items": [{"name": "Logo_Ripple", "builtin": False, "time": 44}, {"name": "Rain_Curtain"}],
}


class RippleHttpTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.status = 200
        self.payload = LISTING
        self.requests = []

        async def handle(request):
            self.requests.append((request.method, request.path, dict(request.query), await request.read()))
            return web.json_response(self.payload, status=self.status)

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handle)
        self.server = await self.enterAsyncContext(TestServer(app))
        self.session = await self.enterAsyncContext(ClientSession())
        self.api = api_client.EinkCanvasApiClient(Mock(), f"{self.server.host}:{self.server.port}", session=self.session)
        self.api.async_ensure_awake = AsyncMock(return_value=True)

    async def test_list_select_and_delete_requests(self):
        self.assertEqual(await self.api.get_ripples(), LISTING)
        self.assertEqual(self.requests[-1][:2], ("GET", "/ripple/list"))
        self.api.async_ensure_awake.assert_awaited_once()
        for payload in ({"current": None, "items": "none"}, {"current": 3, "items": []}, ["Rain_Curtain"]):
            self.payload = payload
            self.assertIsNone(await self.api.get_ripples(wake=False))
        self.api.async_ensure_awake.assert_awaited_once()

        self.assertTrue(await self.api.set_current_ripple(None))
        method, path, _query, body = self.requests[-1]
        self.assertEqual((method, path, json.loads(body)), ("PUT", "/ripple/current", {"name": None}))
        self.assertTrue(await self.api.delete_ripple("Logo_Ripple"))
        self.assertEqual(self.requests[-1][:3], ("DELETE", "/ripple", {"name": "Logo_Ripple"}))

        self.status = 500
        self.assertIsNone(await self.api.get_ripples())
        self.assertFalse(await self.api.set_current_ripple("Rain_Curtain"))
        self.assertFalse(await self.api.delete_ripple("Logo_Ripple"))

        for method in ("get", "put", "delete"):
            with self.subTest(method), patch.object(self.session, method, side_effect=OSError()):
                self.assertIsNone(await self.api.get_ripples())
                self.assertFalse(await self.api.set_current_ripple(None))
                self.assertFalse(await self.api.delete_ripple("Logo_Ripple"))

    async def test_upload_sends_gzip_like_the_app_and_raw_like_the_default_install(self):
        packed = gzip.compress(b"map")
        await self.api.upload_ripple("Wave", packed)
        method, path, query, body = self.requests[-1]
        self.assertEqual((method, path, query), ("PUT", "/ripple", {"name": "Wave", "encoding": "gzip"}))
        self.assertIn(b'name="ripple"', body)
        self.assertIn(b'filename="Wave.bin.gz"', body)
        self.assertIn(packed, body)

        await self.api.upload_ripple("Wave", b"map")
        method, path, query, body = self.requests[-1]
        self.assertEqual((method, path, query), ("PUT", "/ripple", {"name": "Wave"}))
        self.assertIn(b'name="file"', body)
        self.assertIn(b'filename="Wave.bin"', body)
        self.assertIn(b"\r\n\r\nmap\r\n", body)

        self.status = 400
        with self.assertRaises(HomeAssistantError) as raised:
            await self.api.upload_ripple("Wave", packed)
        self.assertEqual(raised.exception.translation_key, "ripple_rejected")
        self.assertEqual(raised.exception.translation_placeholders, {"status": "400"})

        sent = len(self.requests)
        for awake, key in ((False, "asleep"), (OSError(), "wake_failed")):
            self.api.async_ensure_awake = AsyncMock(side_effect=[awake])
            with self.assertRaises(HomeAssistantError) as raised:
                await self.api.upload_ripple("Wave", packed)
            self.assertEqual(raised.exception.translation_key, key)
        self.assertEqual(len(self.requests), sent)

        self.api.async_ensure_awake = AsyncMock(return_value=True)
        for error, key in ((TimeoutError(), "ripple_timeout"), (OSError(), "ripple_connection")):
            with patch.object(self.session, "put", side_effect=error), self.assertRaises(HomeAssistantError) as raised:
                await self.api.upload_ripple("Wave", packed)
            self.assertEqual(raised.exception.translation_key, key)


class RippleCoordinatorTests(IsolatedAsyncioTestCase):
    def _coordinator(self, cached=None):
        with patch.object(coordinator_module, "Store", return_value=Mock(async_load=AsyncMock(return_value=cached))):
            coord = coordinator_module.EinkCanvasDeviceInfoCoordinator(
                Mock(), api_client=AsyncMock(), entry=Mock(entry_id="frame")
            )
        coord._api.get_next_pull_wake.return_value = None
        coord._playlists_last_attempt = time.time()
        return coord

    async def test_effect_list_is_read_only_when_needed_and_survives_restarts(self):
        coord = self._coordinator()
        coord._api.get_ripples.return_value = LISTING
        coord._api.get_device_info.return_value = {"battery": 80}
        await coord._read_frame(wake=False)
        coord._api.get_ripples.assert_not_awaited()

        coord._api.get_device_info.return_value = {"ripple": "Rain_Curtain"}
        await coord._read_frame(wake=False)
        await coord._read_frame(wake=False)
        coord._api.get_ripples.assert_awaited_once_with(wake=False)
        self.assertEqual(coord.ripples, ["Logo_Ripple", "Rain_Curtain"])

        coord._api.get_device_info.return_value = {"ripple": "New_Effect"}
        await coord._read_frame(wake=False)
        self.assertEqual(coord._api.get_ripples.await_count, 2)

        coord._ripples_updated_at -= 2 * 24 * 60 * 60
        coord._api.get_device_info.return_value = {"ripple": None}
        await coord._read_frame(wake=False)
        self.assertEqual(coord._api.get_ripples.await_count, 3)

        coord.data = {"ripple": "Rain_Curtain", "sta_ssid": "Home"}
        restored = self._coordinator(coord._cache_contents())
        await restored.async_load_cached_data()
        self.assertEqual(restored.ripples, ["Logo_Ripple", "Rain_Curtain"])
        self.assertEqual(restored.data, {"ripple": "Rain_Curtain"})

    async def test_refresh_publishes_the_active_effect(self):
        coord = self._coordinator()
        coord._api.get_ripples.return_value = None
        self.assertIsNone(await coord.async_refresh_ripples(wake=False))
        coord._api.get_ripples.return_value = LISTING
        with patch.object(coord, "async_set_updated_data") as publish:
            coord.data = {"battery": 80, "ripple": None}
            self.assertEqual(await coord.async_refresh_ripples(wake=False), ["Logo_Ripple", "Rain_Curtain"])
            publish.assert_called_once_with({"battery": 80, "ripple": "Rain_Curtain"})


class RippleSelectTests(IsolatedAsyncioTestCase):
    async def test_select_lists_effects_and_switches_them(self):
        entry = Mock(data={"host": "first"})
        api = entry.runtime_data.api_client = AsyncMock()
        coordinator = entry.runtime_data.coordinator
        coordinator.data = {"ripple": "Rain_Curtain"}
        coordinator.ripples = ["Logo_Ripple", "Rain_Curtain"]
        add = Mock()
        await select.async_setup_entry(Mock(), entry, add)
        effect = add.call_args.args[0][-1]
        self.assertEqual(effect.translation_key, "ripple_effect")
        self.assertTrue(effect.available)
        self.assertEqual(effect.options, ["Off", "Logo_Ripple", "Rain_Curtain"])
        self.assertEqual(effect.current_option, "Rain_Curtain")

        await effect.async_select_option("Off")
        api.set_current_ripple.assert_awaited_once_with(None)
        coordinator.async_set_updated_data.assert_called_with({"ripple": None})
        with self.assertRaises(ServiceValidationError) as raised:
            await effect.async_select_option("Not_Installed")
        self.assertEqual(raised.exception.translation_key, "invalid_setting")
        api.set_current_ripple.assert_awaited_once()

        coordinator.data = {"ripple": None}
        self.assertEqual(effect.current_option, "Off")
        coordinator.data = {"ripple": "Unlisted"}
        coordinator.ripples = None
        self.assertEqual(effect.options, ["Off", "Unlisted"])

        api.set_current_ripple.return_value = False
        with self.assertRaises(HomeAssistantError) as raised:
            await effect.async_select_option("Unlisted")
        self.assertEqual(raised.exception.translation_key, "select_ripple")

        coordinator.data = {"battery": 80}
        self.assertFalse(effect.available)
        self.assertIsNone(effect.current_option)


class RippleActionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass = Mock(async_add_executor_job=AsyncMock(side_effect=lambda fn, *args: fn(*args)))
        self.hass.async_run_hass_job.side_effect = lambda job, call: job.target(call)
        self.hass.config.components = set()
        self.hass.config.is_allowed_path.return_value = True
        self.hass.config.is_allowed_external_url.return_value = False
        self.enterContext(patch.object(integration, "async_extract_config_entry_ids", return_value={"one"}))
        with patch("custom_components.bloomin8_eink_canvas.panel.async_setup_panel"):
            self.assertTrue(await integration.async_setup(self.hass, {}))
        self.actions = {
            call.args[1]: (call.args[2], call.args[3])
            for call in self.hass.services.async_register.call_args_list
        }
        entry = Mock(entry_id="one", title="Living Room", options={})
        self.hass.config_entries.async_loaded_entries.return_value = [entry]
        self.api = entry.runtime_data.api_client = AsyncMock()
        self.api.get_ripples.return_value = LISTING
        self.coordinator = entry.runtime_data.coordinator = AsyncMock(data={"width": 4, "height": 2})
        self.directory = Path(self.enterContext(TemporaryDirectory()))

    async def invoke(self, action, **data):
        handler, schema = self.actions[action]
        await handler(Mock(data=schema({"device_id": ["one"], **data}), hass=self.hass, context=Mock(user_id=None)))

    def effect_file(self, content, name="Effect.gz"):
        path = self.directory / name
        path.write_bytes(content)
        return str(path)

    async def assert_refused(self, key, action="upload_ripple", **data):
        with self.assertRaises(HomeAssistantError) as raised:
            await self.invoke(action, **data)
        self.assertEqual(raised.exception.translation_key, key)
        return raised.exception

    async def test_upload_from_a_file_and_activate(self):
        packed = gzip.compress(bytes(8))
        path = self.effect_file(packed, "Wave_Ripple.bin.gz")
        await self.invoke("upload_ripple", file_path=path, activate=True)
        self.api.upload_ripple.assert_awaited_once_with("Wave_Ripple", packed)
        self.api.set_current_ripple.assert_awaited_once_with("Wave_Ripple")
        self.coordinator.async_refresh_ripples.assert_awaited_once_with(wake=False)

        await self.invoke("upload_ripple", file_path=path, name="Second")
        self.api.upload_ripple.assert_awaited_with("Second", packed)
        self.assertEqual(self.api.set_current_ripple.await_count, 1)

        self.api.set_current_ripple.return_value = False
        error = await self.assert_refused("activate_ripple", file_path=path, activate=True)
        self.assertEqual(error.translation_placeholders, {"name": "Wave_Ripple"})

        self.hass.config.is_allowed_path.return_value = False
        await self.assert_refused("read_ripple", file_path=path)
        await self.assert_refused("read_ripple", file_path=str(self.directory / "missing.gz"))

    async def test_upload_from_a_home_assistant_or_allowlisted_url(self):
        session = MagicMock()
        response = set_body(Mock(status=200), bytes(8))
        session.get.return_value.__aenter__.return_value = response
        with (
            patch.object(media_input, "async_get_clientsession", return_value=session),
            patch.object(integration, "async_process_play_media_url", side_effect=lambda hass, url: f"http://ha{url}"),
        ):
            await self.invoke("upload_ripple", url="/local/ripples/Heart_Ripple28.gz")
            self.assertEqual(str(session.get.call_args.args[0]), "http://ha/local/ripples/Heart_Ripple28.gz")
            self.api.upload_ripple.assert_awaited_once_with("Heart_Ripple28", bytes(8))

            await self.assert_refused("read_ripple", url="https://example.com/Web.gz")
            self.hass.config.is_allowed_external_url.return_value = True
            await self.invoke("upload_ripple", url="https://example.com/Web.gz")
            self.assertEqual(str(session.get.call_args.args[0]), "https://example.com/Web.gz")
            self.api.upload_ripple.assert_awaited_with("Web", bytes(8))

    async def test_upload_refuses_files_the_frame_cannot_use(self):
        await self.assert_refused("ripple_source")
        await self.assert_refused("ripple_name", file_path=self.effect_file(bytes(8)), name="has space")
        error = await self.assert_refused("ripple_screen", file_path=self.effect_file(gzip.compress(bytes(7))))
        self.assertEqual(error.translation_placeholders, {"size": "7", "width": "4", "height": "2"})
        await self.assert_refused("ripple_file", file_path=self.effect_file(gzip.compress(bytes(8))[:-6]))
        with patch.object(integration, "_MAX_RIPPLE_BYTES", 7):
            await self.assert_refused("ripple_file", file_path=self.effect_file(bytes(8)))

        self.api.get_ripples.return_value = {"current": None, "max": 2, "items": LISTING["items"]}
        error = await self.assert_refused("ripples_full", file_path=self.effect_file(bytes(8)))
        self.assertEqual(error.translation_placeholders, {"count": "2"})
        self.api.upload_ripple.assert_not_awaited()
        await self.invoke("upload_ripple", file_path=self.effect_file(bytes(8)), name="Logo_Ripple")
        self.api.upload_ripple.assert_awaited_once_with("Logo_Ripple", bytes(8))

        self.api.get_ripples.return_value = None
        await self.assert_refused("list_ripples", file_path=self.effect_file(bytes(8)))

    async def test_delete_effect(self):
        await self.invoke("delete_ripple", name="Logo_Ripple")
        self.api.delete_ripple.assert_awaited_once_with("Logo_Ripple")
        self.coordinator.async_refresh_ripples.assert_awaited_once_with(wake=False)
        self.api.delete_ripple.return_value = False
        error = await self.assert_refused("delete_ripple", action="delete_ripple", name="Logo_Ripple")
        self.assertEqual(error.translation_placeholders, {"name": "Logo_Ripple"})
