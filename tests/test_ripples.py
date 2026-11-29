import gzip
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import voluptuous as vol

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components import bloomin8_eink_canvas as integration
from custom_components.bloomin8_eink_canvas import api_client, select
from custom_components.bloomin8_eink_canvas import coordinator as coordinator_module

LISTING = {
    "current": "Rain_Curtain",
    "max": 10,
    "items": [{"name": "Logo_Ripple", "builtin": False, "time": 44}, {"name": "Rain_Curtain"}],
}


def _client():
    session = MagicMock()
    with patch.object(api_client, "async_get_clientsession", return_value=session):
        api = api_client.EinkCanvasApiClient(Mock(), "frame.local")
    api.async_ensure_awake = AsyncMock(return_value=True)
    return api, session


def _reply(method, *, status=200, json=None, text=""):
    method.return_value.__aenter__.return_value = Mock(
        status=status, json=AsyncMock(return_value=json), text=AsyncMock(return_value=text)
    )


def _form_field(form):
    options, _headers, value = form._fields[0]
    return options["name"], options["filename"], value


class RippleApiTests(IsolatedAsyncioTestCase):
    async def test_list_select_and_delete_requests(self):
        api, session = _client()
        _reply(session.get, json=LISTING)
        self.assertEqual(await api.get_ripples(), LISTING)
        self.assertEqual(session.get.call_args.args[0], "http://frame.local/ripple/list")
        _reply(session.get, json={"current": None, "items": "none"})
        self.assertIsNone(await api.get_ripples(wake=False))

        _reply(session.put)
        self.assertTrue(await api.set_current_ripple(None))
        self.assertEqual(session.put.call_args.args[0], "http://frame.local/ripple/current")
        self.assertEqual(session.put.call_args.kwargs["json"], {"name": None})
        _reply(session.put, status=500)
        self.assertFalse(await api.set_current_ripple("Rain_Curtain"))

        _reply(session.delete)
        self.assertTrue(await api.delete_ripple("Logo_Ripple"))
        self.assertEqual(session.delete.call_args.args[0], "http://frame.local/ripple")
        self.assertEqual(session.delete.call_args.kwargs["params"], {"name": "Logo_Ripple"})

    async def test_upload_sends_gzip_like_the_app_and_raw_like_the_default_install(self):
        api, session = _client()
        _reply(session.put)
        packed = gzip.compress(b"map")
        await api.upload_ripple("Wave", packed)
        self.assertEqual(session.put.call_args.args[0], "http://frame.local/ripple")
        self.assertEqual(session.put.call_args.kwargs["params"], {"name": "Wave", "encoding": "gzip"})
        self.assertEqual(_form_field(session.put.call_args.kwargs["data"]), ("ripple", "Wave.bin.gz", packed))

        await api.upload_ripple("Wave", b"map")
        self.assertEqual(session.put.call_args.kwargs["params"], {"name": "Wave"})
        self.assertEqual(_form_field(session.put.call_args.kwargs["data"]), ("file", "Wave.bin", b"map"))

        _reply(session.put, status=400, text="Bad gzip ripple")
        with self.assertRaisesRegex(HomeAssistantError, "Bad gzip ripple"):
            await api.upload_ripple("Wave", packed)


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

        cached = coord._cache_contents()
        restored = self._coordinator(cached)
        await restored.async_load_cached_data()
        self.assertEqual(restored.ripples, ["Logo_Ripple", "Rain_Curtain"])
        self.assertNotIn("_ripple_cache", restored.data)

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
        self.assertTrue(effect.available)
        self.assertEqual(effect.options, ["Off", "Logo_Ripple", "Rain_Curtain"])
        self.assertEqual(effect.current_option, "Rain_Curtain")

        await effect.async_select_option("Off")
        api.set_current_ripple.assert_awaited_once_with(None)
        coordinator.async_set_updated_data.assert_called_with({"ripple": None})

        coordinator.data = {"ripple": None}
        self.assertEqual(effect.current_option, "Off")
        coordinator.data = {"ripple": "Unlisted"}
        coordinator.ripples = None
        self.assertEqual(effect.options, ["Off", "Unlisted"])

        api.set_current_ripple.return_value = False
        with self.assertRaises(HomeAssistantError):
            await effect.async_select_option("Unlisted")

        coordinator.data = {"battery": 80}
        self.assertFalse(effect.available)
        self.assertIsNone(effect.current_option)


class RippleActionTests(IsolatedAsyncioTestCase):
    def _setup(self):
        hass = Mock()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))
        hass.config.is_allowed_path.return_value = True
        api = AsyncMock()
        api.get_ripples.return_value = LISTING
        coordinator = Mock(data={"width": 4, "height": 2}, async_refresh_ripples=AsyncMock())
        hass.config_entries.async_entries.return_value = [Mock(entry_id="frame")]
        hass.data = {integration.DOMAIN: {"frame": Mock(api_client=api, coordinator=coordinator)}}
        integration._register_services(hass)
        actions = {
            call.args[1]: (call.args[2], call.kwargs["schema"])
            for call in hass.services.async_register.call_args_list
        }
        return hass, api, coordinator, actions

    async def test_upload_from_a_file_and_activate(self):
        hass, api, coordinator, actions = self._setup()
        upload, schema = actions["upload_ripple"]
        packed = gzip.compress(bytes(8))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "Wave_Ripple.bin.gz"
            path.write_bytes(packed)
            with self.assertRaises(vol.Invalid):
                schema({"file_path": str(path), "url": "/local/x.gz"})
            await upload(Mock(data=schema({"file_path": str(path), "activate": True})))
            api.upload_ripple.assert_awaited_once_with("Wave_Ripple", packed)
            api.set_current_ripple.assert_awaited_once_with("Wave_Ripple")
            coordinator.async_refresh_ripples.assert_awaited_once_with(wake=False)

            await upload(Mock(data=schema({"file_path": str(path), "name": "Second"})))
            api.upload_ripple.assert_awaited_with("Second", packed)
            self.assertEqual(api.set_current_ripple.await_count, 1)

            hass.config.is_allowed_path.return_value = False
            with self.assertRaisesRegex(ServiceValidationError, "allowlist_external_dirs"):
                await upload(Mock(data=schema({"file_path": str(path)})))

    async def test_upload_from_a_home_assistant_url(self):
        _hass, api, _coordinator, actions = self._setup()
        upload, schema = actions["upload_ripple"]
        session = MagicMock()
        session.get.return_value.__aenter__.return_value = Mock(status=200, read=AsyncMock(return_value=bytes(8)))
        with (
            patch.object(integration, "async_get_clientsession", return_value=session),
            patch.object(integration, "async_process_play_media_url", side_effect=lambda hass, url: f"http://ha{url}"),
        ):
            await upload(Mock(data=schema({"url": "/local/ripples/Heart_Ripple28.gz"})))
        self.assertEqual(session.get.call_args.args[0], "http://ha/local/ripples/Heart_Ripple28.gz")
        api.upload_ripple.assert_awaited_once_with("Heart_Ripple28", bytes(8))

    async def test_upload_refuses_files_the_frame_cannot_use(self):
        _hass, api, _coordinator, actions = self._setup()
        upload, schema = actions["upload_ripple"]
        with TemporaryDirectory() as directory:
            def call(content, **fields):
                path = Path(directory) / "Effect.gz"
                path.write_bytes(content)
                return upload(Mock(data=schema({"file_path": str(path), **fields})))

            for content, fields, message in (
                (gzip.compress(bytes(7)), {}, "smaller frame"),
                (gzip.compress(bytes(8))[:-6], {}, "incomplete"),
                (bytes(8), {"name": "has space"}, "effect name"),
            ):
                with self.subTest(message), self.assertRaisesRegex(ServiceValidationError, message):
                    await call(content, **fields)

            api.get_ripples.return_value = {"current": None, "max": 2, "items": LISTING["items"]}
            with self.assertRaisesRegex(ServiceValidationError, "Delete one first"):
                await call(bytes(8))
            api.upload_ripple.assert_not_awaited()
            await call(bytes(8), name="Logo_Ripple")
            api.upload_ripple.assert_awaited_once_with("Logo_Ripple", bytes(8))

            api.get_ripples.return_value = None
            with self.assertRaisesRegex(HomeAssistantError, "asleep"):
                await call(bytes(8))

    async def test_delete_effect(self):
        _hass, api, coordinator, actions = self._setup()
        delete, schema = actions["delete_ripple"]
        await delete(Mock(data=schema({"name": "Logo_Ripple"})))
        api.delete_ripple.assert_awaited_once_with("Logo_Ripple")
        coordinator.async_refresh_ripples.assert_awaited_once_with(wake=False)
        api.delete_ripple.return_value = False
        with self.assertRaisesRegex(HomeAssistantError, "could not delete"):
            await delete(Mock(data=schema({"name": "Logo_Ripple"})))
