from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from custom_components.bloomin8_eink_canvas import binary_sensor, button, media_player, select, sensor


class EntityTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.hass = Mock()
        self.entry = Mock(data={"host": "frame.local"}, options={})
        self.entry.runtime_data.follower = None
        self.coord = self.entry.runtime_data.coordinator
        self.coord.data = {"battery": 79, "width": 480, "height": 800, "sta_ssid": "Home", "free_size": 8192}
        self.coord.last_successful_update = datetime.now(UTC)
        self.coord.wake_reason = "playlist"

    async def entities(self, platform):
        add = Mock()
        await platform.async_setup_entry(self.hass, self.entry, add)
        return add.call_args.args[0]

    async def test_sensor_values_follow_cached_snapshot(self):
        sensors = await self.entities(sensor)
        with patch.object(CoordinatorEntity, "async_added_to_hass", new_callable=AsyncMock):
            for entity in sensors:
                entity.async_write_ha_state = Mock()
                await entity.async_added_to_hass()
                self.assertTrue(entity.available)
                self.assertTrue(entity.device_info["identifiers"])
                self.assertTrue(entity.unique_id)
        self.assertEqual([e.native_value for e in sensors], [self.coord.last_successful_update, 79, 8192, "Home", "480x800", "playlist"])
        self.coord.data = {}
        self.coord.wake_reason = None
        for entity in sensors[1:]:
            entity._handle_coordinator_update()
            self.assertIsNone(entity.native_value)
        last = sensors[0]
        self.coord.last_successful_update = None
        with patch.object(CoordinatorEntity, "async_added_to_hass", new_callable=AsyncMock):
            for state in [None, Mock(state="unknown"), Mock(state="bad"), Mock(state="2026-01-02T12:00:00+00:00")]:
                last.async_get_last_state = AsyncMock(return_value=state)
                await last.async_added_to_hass()
        self.assertEqual(last.native_value, datetime(2026, 1, 2, 12, tzinfo=UTC))
        self.coord.data = None
        self.assertFalse(sensors[1].available)

    async def test_selects_only_show_known_settings_and_report_errors(self):
        settings = await self.entities(select)
        for entity in settings:
            self.assertIsNone(entity.current_option)
            self.assertTrue(entity.available)
            self.assertTrue(entity.device_info["identifiers"])
            with self.assertRaises(HomeAssistantError) as raised:
                await entity.async_select_option("invalid")
            self.assertEqual(raised.exception.translation_key, "invalid_setting")
        self.coord.data.update(max_idle=-1, idx_wake_sens=3, sleep_duration=86400)
        self.assertEqual([e.current_option for e in settings], ["1 day", "never sleep", "medium"])
        self.coord.data["max_idle"] = 28
        self.assertEqual(settings[1].current_option, "30 seconds")
        settings[1]._config_entry.runtime_data.api_client.update_settings = AsyncMock(return_value=False)
        with self.assertRaises(HomeAssistantError):
            await settings[1].async_select_option("1 minute")

    async def test_buttons_surface_failures(self):
        self.entry.runtime_data.api_client = AsyncMock()
        for method in ["sleep", "reboot", "clear_screen", "async_ensure_awake"]:
            getattr(self.entry.runtime_data.api_client, method).return_value = False
        self.coord.async_refresh_frame = AsyncMock(return_value=None)
        for entity in await self.entities(button):
            with self.assertRaises(HomeAssistantError) as raised:
                await entity.async_press()
            self.assertEqual(raised.exception.translation_domain, button.DOMAIN)

    async def test_connectivity_timer_attaches_to_entity(self):
        entity, = await self.entities(binary_sensor)
        entity.hass = self.hass
        entity.async_write_ha_state = Mock()
        entity.async_on_remove = Mock()
        with patch.object(CoordinatorEntity, "async_added_to_hass", new_callable=AsyncMock), patch.object(binary_sensor, "async_track_time_interval") as timer:
            await entity.async_added_to_hass()
        entity.async_on_remove.assert_called_once_with(timer.return_value)
        timer.call_args.args[1](datetime.now(UTC))
        entity.async_write_ha_state.assert_called_once()
        self.coord.last_contact_success = True
        self.coord.last_successful_update = None
        self.assertIsNone(entity.is_on)
        self.coord.last_successful_update = datetime.now(UTC)
        self.coord.data["max_idle"] = "invalid"
        self.assertTrue(entity.is_on)

    async def test_player_initial_snapshot_and_failed_commands(self):
        player, = await self.entities(media_player)
        player.async_write_ha_state = Mock()
        with patch.object(CoordinatorEntity, "async_added_to_hass", new_callable=AsyncMock):
            await player.async_added_to_hass()
        self.assertTrue(player.device_info["identifiers"])
        for mode in ("2", 2, 1, 0):
            self.coord.data.update(play_type=mode, playlist="Road Trip", image="/gallerys/Trips/car.jpg", playback_estimated=True)
            await player.async_update()
            self.assertEqual(player.media_title, "Road Trip" if mode in (2, "2") else None)
            self.assertEqual(player.media_content_id, "/gallerys/Trips/car.jpg")
            self.assertEqual(player.extra_state_attributes["playback_estimated"], True)
            self.assertEqual(bool(player.supported_features & media_player.MediaPlayerEntityFeature.NEXT_TRACK), mode != 0)
        self.coord.async_next_photo = AsyncMock(return_value=False)
        with self.assertRaises(HomeAssistantError):
            await player.async_media_next_track()
        self.coord.data = None
        await player.async_update()
        self.assertIsNone(player.media_title)
        self.entry.runtime_data.api_client.show_image = AsyncMock(return_value=False)
        for kind, item, error in [
            ("image", "/gallerys/Trips/missing", "show_photo"), ("playlist", "", "start_playlist"),
            ("video", "film", "media_type"), ("image", "playlist-item:bad", "playlist_photo"),
            ("image", "playlist-item:All:-1:/gallerys/a.jpg", "playlist_photo"),
        ]:
            with self.assertRaises(HomeAssistantError) as raised:
                await player.async_play_media(kind, item)
            self.assertEqual(raised.exception.translation_key, error)

    async def test_external_media_selection_and_failures(self):
        player, = await self.entities(media_player)
        player.hass = self.hass
        player.entity_id = "media_player.living_room"
        with patch.object(media_player.media_source, "async_browse_media") as browse:
            self.assertIs(await player.async_browse_media("directory", "local_media"), browse.return_value)
            browse.assert_awaited_with(self.hass, None)
            await player.async_browse_media("directory", "media-source://demo")
            accepts = browse.await_args.kwargs["content_filter"]
            for content_id, kind, expected in [
                ("media-source://camera/camera.door", "video", True), ("frame", "image/jpeg", True),
                ("frame", "image", True), ("song", "audio/mpeg", False),
            ]:
                self.assertEqual(accepts(Mock(media_content_id=content_id, media_content_type=kind)), expected)
            for failure in ["Media directory /media does not exist", "provider offline"]:
                browse.side_effect = ValueError(failure)
                self.assertFalse((await player.async_browse_media("directory", "local_media")).can_play)
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from http_fixtures import set_body

        player.hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))
        path = Path(self.enterContext(TemporaryDirectory())) / "photo.jpg"
        path.write_bytes(b"photo")
        self.assertEqual(await player._load_image_data(str(path)), b"photo")
        item = self.enterContext(patch.object(media_player.media_source, "async_resolve_media"))
        snapshot = self.enterContext(patch.object(media_player.media_source, "async_get_media_image"))
        snapshot.return_value = None
        item.return_value = Mock(path=path)
        self.assertEqual(await player._load_image_data("media-source://demo/img"), b"photo")
        session = self.enterContext(patch("custom_components.bloomin8_eink_canvas.media_input.async_get_clientsession")).return_value
        response = AsyncMock(status=200)
        set_body(response, b"photo")
        session.get.return_value.__aenter__.return_value = response
        url = "https://example.org/photo"
        self.assertEqual(await player._load_image_data(url), b"photo")
        self.coord.async_refresh_frame = AsyncMock()
        player._screen_height = None
        with self.assertRaises(HomeAssistantError) as raised:
            await player.async_play_media("image", url)
        self.assertEqual(raised.exception.translation_key, "frame_resolution")
        player._screen_height = player._screen_width = 12
        response.status = 404
        with self.assertRaises(HomeAssistantError) as raised:
            await player.async_play_media("image", url)
        self.assertEqual(raised.exception.translation_key, "read_image")
        response.status = 200
        player._process_image = AsyncMock(side_effect=ValueError("bad file"))
        with self.assertRaises(HomeAssistantError) as raised:
            await player.async_play_media("image", url)
        self.assertEqual(raised.exception.translation_key, "read_image")
        player._process_image.side_effect = None
        self.entry.runtime_data.library.async_upload_image = AsyncMock(return_value=None)
        with self.assertRaises(HomeAssistantError) as raised:
            await player.async_play_media("image", url)
        self.assertEqual(raised.exception.translation_key, "upload_file")
        self.entry.runtime_data.library = None
        with self.assertRaises(HomeAssistantError) as raised:
            await player.async_play_media("image", url)
        self.assertEqual(raised.exception.translation_key, "library_unavailable")
