from pathlib import Path
from tempfile import TemporaryDirectory
from base64 import b64encode
from io import BytesIO
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from PIL import ExifTags, Image
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from http_fixtures import set_body
from custom_components import bloomin8_eink_canvas as integration


class ActionTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass = Mock(async_add_executor_job=AsyncMock(side_effect=lambda fn, *args: fn(*args)))
        self.hass.async_run_hass_job.side_effect = lambda job, call: job.target(call)
        self.hass.config.components = set()
        self.resolve_targets = self.enterContext(patch.object(integration, "async_extract_config_entry_ids", return_value={"one", "two"}))
        self.hass.config_entries.async_loaded_entries.return_value = []
        with patch("custom_components.bloomin8_eink_canvas.panel.async_setup_panel"):
            self.assertTrue(await integration.async_setup(self.hass, {}))
        self.actions = {
            call.args[1]: (call.args[2], call.args[3])
            for call in self.hass.services.async_register.call_args_list
        }
        self.entry = Mock(entry_id="one", title="Living Room", options={})
        self.runtime = self.entry.runtime_data
        self.runtime.follower = None
        self.runtime.library = AsyncMock()
        self.runtime.coordinator = AsyncMock(data={"width": 12, "height": 16})
        self.runtime.api_client = AsyncMock()
        buf = BytesIO()
        Image.new("RGBA", (4, 2)).save(buf, "PNG")
        self.png = buf.getvalue()
        self.encoded = b64encode(self.png).decode()

    async def invoke(self, name, **data):
        handler, schema = self.actions[name]
        if not data.keys() & {"area_id", "device_id", "entity_id"}:
            data["device_id"] = ["one", "two"]
        await handler(Mock(data=schema(data), hass=self.hass, context=Mock(user_id=None)))

    async def test_unloaded_actions_report_error_and_survive_unload(self):
        with self.assertRaises(ServiceValidationError) as raised:
            await self.invoke("delete_image", filename="a.jpg")
        self.assertEqual(raised.exception.translation_key, "target_frame")
        self.hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        with patch("custom_components.bloomin8_eink_canvas.panel.async_hide_panel") as hide:
            self.assertTrue(await integration.async_unload_entry(self.hass, self.entry))
            hide.assert_called_once()
            self.hass.services.async_remove.assert_not_called()
        self.entry.runtime_data.library.async_remove = AsyncMock()
        self.hass.config_entries.async_entries.return_value = []
        with patch.object(integration, "Store") as store, patch.object(integration.ir, "async_delete_issue") as clear:
            store.return_value.async_remove = AsyncMock()
            await integration.async_remove_entry(self.hass, self.entry)
            self.runtime.library.async_remove.assert_awaited_once()
            store.return_value.async_remove.assert_awaited_once()
            clear.assert_called_once_with(self.hass, integration.DOMAIN, "bluetooth_missing")

    async def test_targets_resolve_only_loaded_frames(self):
        self.hass.config_entries.async_loaded_entries.return_value = [self.entry]
        self.runtime.library.async_delete_images.return_value = {"failed": []}
        self.resolve_targets.return_value = {"one", "other-integration"}
        for target in [{"entity_id": "media_player.frame"}, {"area_id": "living_room"}]:
            await self.invoke("delete_image", filename="a.jpg", gallery="Travel", **target)
            self.runtime.library.async_delete_images.assert_awaited_with(["/gallerys/Travel/a.jpg"])
        self.resolve_targets.return_value = {"two"}
        with self.assertRaises(ServiceValidationError):
            await self.invoke("delete_image", filename="a.jpg", device_id="offline")

    async def test_all_frames_get_the_command_on_partial_failure(self):
        second = Mock(entry_id="two", title="Kitchen", options={})
        second.runtime_data.library = AsyncMock()
        self.hass.config_entries.async_loaded_entries.return_value = [self.entry, second]
        self.runtime.library.async_delete_images.return_value = {"failed": ["a"]}
        second.runtime_data.library.async_delete_images.return_value = {"failed": []}
        with patch("homeassistant.helpers.translation.async_get_hass", return_value=self.hass), patch(
            "homeassistant.helpers.translation.async_get_cached_translations", return_value={}
        ):
            with self.assertRaises(HomeAssistantError) as raised:
                await self.invoke("delete_image", filename="a.jpg")
        self.assertEqual(raised.exception.translation_key, "frame_action")
        self.assertIn("Living Room", raised.exception.translation_placeholders["detail"])
        second.runtime_data.library.async_delete_images.assert_awaited_once()

    async def test_image_and_binary_data(self):
        self.hass.config_entries.async_loaded_entries.return_value = [self.entry]
        await self.invoke("upload_image_data", image_data=self.encoded)
        self.assertTrue(self.runtime.library.async_upload_image.await_args.args[0].startswith(b"\xff\xd8"))
        self.runtime.library.async_upload_image.return_value = None
        with self.assertRaises(HomeAssistantError) as raised:
            await self.invoke("upload_image_data", image_data="data:image/png;base64," + self.encoded)
        self.assertEqual(raised.exception.translation_key, "upload_image")
        await self.invoke("upload_dithered_image_data", filename="a.bin", dithered_image_data=self.encoded)
        self.runtime.api_client.upload_dithered_image_data.assert_awaited_once_with(self.png, "a.bin")
        self.runtime.api_client.upload_dithered_image_data.return_value = False
        for raw, error in ((self.encoded, "invalid_frame_data"), ("!", "frame_data")):
            with self.assertRaises(HomeAssistantError) as raised:
                await self.invoke("upload_dithered_image_data", filename="a.bin", dithered_image_data=raw)
            self.assertEqual(raised.exception.translation_key, error)

    async def test_raw_upload_empty_data_and_partial_failure(self):
        second = Mock(entry_id="two", title="Kitchen")
        second.runtime_data.follower = None
        second.runtime_data.api_client = AsyncMock()
        second.runtime_data.coordinator = AsyncMock()
        self.hass.config_entries.async_loaded_entries.return_value = [self.entry, second]
        for raw in ("", "   ", "!"):
            with self.assertRaises(ServiceValidationError) as raised:
                await self.invoke("upload_dithered_image_data", filename="a.bin", dithered_image_data=raw)
            self.assertEqual(raised.exception.translation_key, "frame_data")
        self.runtime.api_client.upload_dithered_image_data.assert_not_awaited()
        second.runtime_data.api_client.upload_dithered_image_data.assert_not_awaited()

        self.runtime.api_client.upload_dithered_image_data.side_effect = HomeAssistantError("Upload failed")
        with self.assertRaises(HomeAssistantError) as raised:
            await self.invoke("upload_dithered_image_data", filename="a.bin", dithered_image_data=self.encoded)
        self.assertEqual(raised.exception.translation_key, "frame_action")
        self.assertIn("Living Room: Upload failed", raised.exception.translation_placeholders["detail"])
        second.runtime_data.api_client.upload_dithered_image_data.assert_awaited_once_with(self.png, "a.bin")
        second.runtime_data.coordinator.async_request_refresh.assert_awaited_once()
        self.runtime.coordinator.async_request_refresh.assert_not_awaited()

    async def test_batch_reports_partial_success_and_refusal(self):
        self.hass.config_entries.async_loaded_entries.return_value = [self.entry]
        photo = {"filename": "a.jpg", "image_data": self.encoded}
        await self.invoke("upload_images_multi", images=[photo])
        self.runtime.library.async_upload_images_multi.assert_awaited_once()
        for items, error in [
            ([], "select_images"), ([{}, "bad"], "empty_batch"), ([photo, {}], "skipped_images"),
        ]:
            with self.assertRaises(ServiceValidationError) as raised:
                await self.invoke("upload_images_multi", images=items)
            self.assertEqual(raised.exception.translation_key, error)
        self.runtime.library.async_upload_images_multi.return_value = False
        with self.assertRaises(HomeAssistantError) as raised:
            await self.invoke("upload_images_multi", images=photo)
        self.assertEqual(raised.exception.translation_key, "incomplete_batch")

    async def test_upload_actions_apply_the_exif_orientation(self):
        self.hass.config_entries.async_loaded_entries.return_value = [self.entry]
        photo = Image.new("RGB", (160, 120), "red")
        photo.paste("blue", (80, 0, 160, 120))
        exif = Image.Exif()
        exif[ExifTags.Base.Orientation] = 6  # Turn clockwise to view: red above blue.
        data = BytesIO()
        photo.save(data, "JPEG", exif=exif)
        raw, encoded = data.getvalue(), b64encode(data.getvalue()).decode()
        self.runtime.coordinator.data = {"width": 120, "height": 160}
        self.enterContext(patch.object(integration, "download_image", return_value=raw))
        uploads = self.runtime.library
        for action, fields in (
            ("upload_image_url", {"url": "https://example.org/photo.jpg"}),
            ("upload_image_data", {"image_data": encoded}),
            ("upload_images_multi", {"images": [{"filename": "a.jpg", "image_data": encoded}]}),
        ):
            for orientation, process in (("portrait", True), ("portrait", False), ("landscape", True)):
                with self.subTest(action=action, orientation=orientation, process=process):
                    self.entry.options = {"orientation": orientation}
                    await self.invoke(action, process=process, **fields)
                    if action == "upload_images_multi":
                        jpeg = uploads.async_upload_images_multi.await_args.args[0][0][1]
                    else:
                        jpeg = uploads.async_upload_image.await_args.args[0]
                    with Image.open(BytesIO(jpeg)) as sent:
                        self.assertEqual(sent.size, (120, 160))
                        # A landscape canvas shows the file turned counterclockwise.
                        shown = sent.rotate(90, expand=True) if orientation == "landscape" else sent
                        x = shown.width // 2
                        top, bottom = shown.getpixel((x, 20)), shown.getpixel((x, shown.height - 20))
                    self.assertGreater(top[0], top[2])
                    self.assertGreater(bottom[2], bottom[0])

    async def test_media_sources_urls_and_download_errors(self):
        self.hass.config_entries.async_loaded_entries.return_value = [self.entry]
        session = self.enterContext(patch("custom_components.bloomin8_eink_canvas.media_input.async_get_clientsession")).return_value
        resp = AsyncMock(status=200)
        set_body(resp, self.png)
        session.get.return_value.__aenter__.return_value = resp
        url = "https://example.org/photo"
        await self.invoke("upload_image_url", url=url)
        self.assertEqual(self.runtime.library.async_upload_image.await_args.args[1], "photo.jpg")
        for data in (url, b64encode(url.encode()).decode()):
            await self.invoke("upload_image_data", image_data=data)
        media = {"media_content_id": url, "media_content_type": "image/jpeg", "metadata": {"title": "Café.jpeg"}}
        await self.invoke("upload_image_url", media=media)
        self.assertEqual(self.runtime.library.async_upload_image.await_args.args[1], "Cafe.jpg")
        media["media_content_id"] = "media-source://demo/img"
        snapshot = self.enterContext(patch.object(integration.media_source, "async_get_media_image"))
        resolve = self.enterContext(patch.object(integration.media_source, "async_resolve_media"))
        snapshot.return_value = Mock(content=self.png)
        await self.invoke("upload_image_url", media=media)
        resolve.assert_not_awaited()
        snapshot.return_value = None
        path = Path(self.enterContext(TemporaryDirectory())) / "photo.png"
        path.write_bytes(self.png)
        resolve.return_value = Mock(path=path)
        await self.invoke("upload_image_url", media=media)
        resolve.return_value = Mock(path=None, url=url)
        await self.invoke("upload_image_url", media=media)
        await self.invoke("upload_images_multi", images=[{"url": url + ".png"}])
        resp.status = 404
        for action, data, error in [
            ("upload_image_url", {"url": url}, "read_image"),
            ("upload_image_url", {}, "select_image"),
            ("upload_image_url", {"media": {**media, "media_content_id": "invalid"}}, "image_source"),
            ("upload_image_data", {"image_data": "0"}, "read_image"),
            ("upload_images_multi", {"images": [{"url": url}]}, "empty_batch"),
        ]:
            with self.subTest(action=action, error=error), self.assertRaises(HomeAssistantError) as raised:
                await self.invoke(action, **data)
            self.assertEqual(raised.exception.translation_key, error)

    def test_frame_image_conversion_and_limits(self):
        for shape in [(16, 8), (8, 16)]:
            image = Image.new("RGB", shape, "red")
            for orientation in ["landscape", "portrait"]:
                for fill in ["auto", "contain", "cover"]:
                    result = integration._process_with_orientation(image, 6, 10, orientation, fill, "#ffffff")
                    self.assertEqual(result.size, (6, 10))
        palette = Image.new("P", (2, 2))
        palette.info["transparency"] = 0
        self.assertEqual(integration._convert_to_rgb(palette).getpixel((0, 0)), (255, 255, 255))
        self.assertEqual(integration._convert_to_rgb(Image.new("L", (1, 1))).mode, "RGB")
        for invalid in ["xxx", "#gggggg"]:
            self.assertEqual(integration._hex_to_rgb(invalid), (255, 255, 255))
        self.assertLessEqual(len(integration._sanitize_filename("a" * 100)), 80)
        self.assertRegex(integration._sanitize_filename("猫"), r"^ha_\d+\.jpg$")
        self.assertRegex(integration._derive_filename_from_url("https://frame/"), r"^ha_\d+\.jpg$")
        self.assertEqual(integration._decode_base64_image_bytes("_w"), b"\xff")
        with self.assertRaises(ValueError):
            integration._decode_base64_image_bytes("")
        with patch.object(integration, "_MAX_UPLOAD_JPEG_BYTES", 10), self.assertRaises(HomeAssistantError):
            integration._encode_upload_jpeg(image)

    async def test_playlist_sync_requires_initialized_library_and_never_wakes(self):
        runtime = integration.RuntimeData("frame", self.runtime.api_client, self.runtime.coordinator, self.runtime.library)
        runtime.library.synced = False
        await runtime.async_sync_library_if_online()
        runtime.library.async_refresh.assert_not_called()
        runtime.library.synced = True
        await runtime.async_sync_library_if_online()
        runtime.library.async_refresh.assert_awaited_once_with(wake=False)
        runtime.coordinator.async_refresh_playlists.assert_awaited_once()
        runtime.library.async_refresh.side_effect = HomeAssistantError()
        await runtime.async_sync_library_if_online()
        runtime.coordinator.async_refresh_playlists.assert_awaited_once()
        runtime.api_client.async_ensure_awake.assert_not_called()

    async def test_initial_sync_uses_cached_index(self):
        runtime = integration.RuntimeData("frame", self.runtime.api_client, self.runtime.coordinator)
        await runtime.async_initialize_library(self.hass, self.entry)
        with self.assertRaises(HomeAssistantError):
            await runtime.async_refresh_library()
        runtime.library = self.runtime.library
        runtime.library.synced = True
        runtime.coordinator.playlists_cached = False
        runtime.api_client.async_ensure_awake.return_value = False
        with self.assertRaises(HomeAssistantError):
            await runtime.async_initialize_library(self.hass, self.entry)
        with self.assertRaises(HomeAssistantError):
            await runtime.async_refresh_library(initial=True)
        runtime.api_client.async_ensure_awake.return_value = True
        runtime.library.async_cache_missing_previews.return_value = 2
        self.assertEqual(await runtime.async_refresh_library(initial=True), 2)
        runtime.coordinator.async_refresh_playlists.assert_awaited_once()
        runtime.library.async_refresh.assert_not_awaited()

    async def test_bluetooth_repair_clears_when_loaded(self):
        listener = self.hass.bus.async_listen.call_args.args[1]
        with patch.object(integration.ir, "async_delete_issue") as clear:
            listener(Mock(data={"component": "other"}))
            clear.assert_not_called()
            listener(Mock(data={"component": "bluetooth"}))
            clear.assert_called_once_with(self.hass, integration.DOMAIN, "bluetooth_missing")

    async def test_upload_and_delete_require_admin_target_and_valid_names(self):
        from homeassistant.exceptions import Unauthorized

        self.hass.config_entries.async_loaded_entries.return_value = [self.entry]
        self.hass.auth.async_get_user = AsyncMock(return_value=Mock(is_admin=False))
        for handler, _ in self.actions.values():
            with self.assertRaises(Unauthorized):
                await handler(Mock(context=Mock(user_id="user")))
        self.resolve_targets.assert_not_awaited()
        for name, field in [
            ("upload_image_url", {"url": "https://example.org/photo", "gallery": "../Trips"}),
            ("upload_image_data", {"image_data": self.encoded, "filename": "dir/name"}),
            ("upload_dithered_image_data", {"dithered_image_data": self.encoded, "filename": ".."}),
            ("upload_images_multi", {"images": [{"filename": "one%2ftwo", "image_data": self.encoded}]}),
            ("delete_image", {"filename": "bad\nname"}),
        ]:
            handler, schema = self.actions[name]
            for data, error in [(field, "target_frame"), ({"device_id": "one", **field}, "invalid_name")]:
                with self.subTest(action=name, error=error), self.assertRaises(ServiceValidationError) as raised:
                    await handler(Mock(context=Mock(user_id=None), data=schema(data)))
                self.assertEqual(raised.exception.translation_key, error)
        self.resolve_targets.assert_not_awaited()
