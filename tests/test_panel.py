import binascii
import gzip
import json
from inspect import unwrap
from io import BytesIO
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.web_request import FileField
from PIL import Image

from homeassistant.exceptions import HomeAssistantError, Unauthorized

from custom_components.bloomin8_eink_canvas import panel


class LibraryPanelTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.api = AsyncMock()
        self.coordinator = Mock(data={"width": 480, "height": 800})
        self.library = Mock()
        self.runtime = panel.RuntimeData("frame", self.api, self.coordinator, library=self.library)
        self.hass = Mock(data={})
        self.entry = Mock(domain=panel.DOMAIN, state=panel.ConfigEntryState.LOADED, runtime_data=self.runtime, options={})
        self.hass.config_entries.async_get_entry.return_value = self.entry
        self.connection = Mock(user=Mock(is_admin=True))

    async def test_register_admin_iframe_once(self):
        self.hass.http.async_register_static_paths = AsyncMock()
        self.hass.async_add_executor_job = AsyncMock(side_effect=lambda work, *args: work(*args))
        with patch.object(panel.websocket_api, "async_register_command") as register:
            await panel.async_setup_panel(self.hass)
        self.assertEqual(register.call_count, 8)
        self.assertEqual([call.args[0] for call in self.hass.http.register_view.call_args_list],
                         [panel.PanelImageUploadView, panel.PanelRippleUploadView])
        with (
            patch.object(panel.frontend, "async_panel_exists", side_effect=[False, True]),
            patch.object(panel.panel_custom, "async_register_panel") as show,
        ):
            await panel.async_show_panel(self.hass)
            await panel.async_show_panel(self.hass)
        show.assert_awaited_once()
        self.assertTrue(show.call_args.kwargs["embed_iframe"])
        self.assertTrue(show.call_args.kwargs["require_admin"])
        self.assertNotIn("config_panel_domain", show.call_args.kwargs)

    async def test_ripple_dialog_uses_admin_commands_for_selected_frame(self):
        for action in ({"operation": "list"}, {"operation": "activate", "name": None}, {"operation": "delete", "name": "Rain"}):
            msg = panel._ws_ripples._ws_schema({
                "id": 1, "type": f"{panel.DOMAIN}/ripples", "entry_id": "one", "action": action,
            })
            await unwrap(panel._ws_ripples)(self.hass, self.connection, msg)
            self.api.async_manage_ripples.assert_awaited_with(action["operation"], action.get("name"))
            self.connection.send_result.assert_called_with(1, self.api.async_manage_ripples.return_value)
        self.connection.user.is_admin = False
        with self.assertRaises(Unauthorized):
            panel._ws_ripples(self.hass, self.connection, msg)
        with self.assertRaises(panel.vol.Invalid):
            panel._ws_ripples._ws_schema(msg | {"action": {"operation": "delete", "name": "../x"}})

    def test_community_ripple_previews_loop(self):
        previews = Path(panel.__file__).parent / "panel" / "ripple-previews"
        for name in panel._RIPPLE_PRESETS.values():
            with self.subTest(name=name), Image.open(previews / f"{name}.webp") as image:
                self.assertTrue(image.is_animated)
                self.assertEqual(image.info["loop"], 0)

    async def test_install_bundled_presets_for_the_selected_screen(self):
        self.hass.async_add_executor_job = AsyncMock(side_effect=lambda func, *args: func(*args))
        self.api.async_manage_ripples.return_value = {"items": [], "current": None}
        for model, size in (("EL285TW2", 6635756), ("EL100UF1", 1920000)):
            self.coordinator.data["screen_model"] = model
            for name in panel._RIPPLE_PRESETS:
                msg = panel._ws_ripples._ws_schema({
                    "id": 1, "type": f"{panel.DOMAIN}/ripples", "entry_id": "one",
                    "action": {"operation": "install", "name": name},
                })
                await unwrap(panel._ws_ripples)(self.hass, self.connection, msg)
                call = self.api.async_manage_ripples.await_args
                self.assertEqual(call.args, ("upload", name))
                data = call.kwargs["data"]
                if model == "EL285TW2":
                    data = gzip.decompress(data)
                    self.assertTrue(all(
                        binascii.crc_hqx(data[start:start + 512], 0) == int.from_bytes(data[start + 512:start + 514])
                        for start in range(16, size, 514)
                    ))
                self.assertEqual(len(data), size)
                catalog = self.connection.send_result.call_args.args[1]["catalog"]
                author = "Aircoookie" if name.endswith("_by_Aircoookie") else "Kyle Eckrich"
                self.assertEqual(catalog["authors"][name], author)
                self.assertEqual(len(catalog["names"]), 12)
        with self.assertRaises(panel.vol.Invalid):
            panel._ws_ripples._ws_schema(msg | {"action": {"operation": "install", "name": "../Heart"}})
        self.api.reset_mock()
        self.coordinator.data["screen_model"] = "EL073TF1"
        with self.assertRaises(HomeAssistantError) as raised:
            await unwrap(panel._ws_ripples)(self.hass, self.connection, msg)
        self.assertEqual(raised.exception.translation_key, "ripple_preset_model")
        self.api.async_manage_ripples.assert_not_awaited()

    async def test_13_inch_frames_report_no_ripple_support_without_a_request(self):
        for model in ("EL133UF1", "EL133UF3", "HT133A01"):
            self.coordinator.data["screen_model"] = model
            with self.subTest(model=model), self.assertRaises(HomeAssistantError) as raised:
                await unwrap(panel._ws_ripples)(
                    self.hass, self.connection, {"id": 1, "entry_id": "one", "action": {"operation": "list"}}
                )
            self.assertEqual(raised.exception.translation_key, "ripples_unsupported")
        self.api.async_manage_ripples.assert_not_awaited()

    async def test_install_picks_the_ripple_for_the_orientation(self):
        self.hass.async_add_executor_job = AsyncMock(side_effect=lambda func, *args: func(*args))
        self.api.async_manage_ripples.return_value = {"items": [], "current": None}
        for model, oriented in (
            ("EL100UF1", {"Akemi", "Heart", "Home_Assistant", "Rain_Curtain"}),
            ("EL285TW2", {"Akemi", "Home_Assistant"}),
        ):
            self.coordinator.data["screen_model"] = model
            for name, preset in panel._RIPPLE_PRESETS.items():
                installed = []
                for orientation in ("portrait", "landscape"):
                    self.entry.options = {"orientation": orientation}
                    await unwrap(panel._ws_ripples)(self.hass, self.connection, {
                        "id": 1, "entry_id": "one", "action": {"operation": "install", "name": name},
                    })
                    data = self.api.async_manage_ripples.await_args.kwargs["data"]
                    installed.append(gzip.decompress(data) if model == "EL285TW2" else data)
                with self.subTest(model=model, preset=preset):
                    self.assertEqual(len(installed[0]), len(installed[1]))
                    self.assertEqual(installed[0] != installed[1], preset in oriented)

    async def test_ripple_file_upload(self):
        self.hass.async_add_executor_job = AsyncMock(side_effect=lambda job, *args: job(*args))
        self.coordinator.data = {"width": 4, "height": 3}
        view = panel.PanelRippleUploadView()
        data = gzip.compress(bytes(12))
        self.api.async_manage_ripples.return_value = {"items": [{"name": "Rain"}], "current": None}

        async def upload(filename, payload):
            form = {"file": FileField("file", filename, BytesIO(payload), "application/octet-stream", {}), "replace": "true"}
            request = Mock(app={panel.KEY_HASS: self.hass}, post=AsyncMock(return_value=form))
            return await unwrap(view.post)(view, request, "one")

        for filename, payload in [("Rain.BIN.GZ", data), ("Rain.gz", data), ("Rain.bin", bytes(12))]:
            response = await upload(filename, payload)
            self.assertEqual(json.loads(response.body), self.api.async_manage_ripples.return_value)
            self.api.async_manage_ripples.assert_awaited_with("upload", "Rain", data=payload, replace=True)
        self.api.reset_mock()
        for filename, payload in [("../file.bin", data), ("file.png", data), ("x.gz", b"raw"), ("x.gz", data[:-1]),
                                  ("x.gz", data + b"!"), ("x.bin", b"x"), ("x.bin", b"")]:
            with self.subTest(filename=filename), self.assertRaises(panel.web.HTTPBadRequest):
                await upload(filename, payload)
        with patch.object(panel, "MAX_RIPPLE_BYTES", 32):
            with self.assertRaises(panel.web.HTTPRequestEntityTooLarge):
                await upload("Rain.bin", bytes(33))
            with self.assertRaises(panel.web.HTTPBadRequest):
                await upload("Rain.gz", gzip.compress(bytes(1000)))
        self.api.async_manage_ripples.assert_not_awaited()
        self.api.async_manage_ripples.side_effect = HomeAssistantError("Frame is full")
        with self.assertRaises(panel.web.HTTPBadGateway):
            await upload("Rain.gz", data)
        self.hass.config_entries.async_get_entry.return_value = None
        with (
            patch("homeassistant.helpers.translation.async_get_hass", return_value=self.hass),
            patch("homeassistant.helpers.translation.async_get_cached_translations", return_value={}),
            self.assertRaises(panel.web.HTTPNotFound),
        ):
            await upload("Rain.gz", data)

    def test_frames_reports_library_sync_state(self):
        registry = self.enterContext(patch.object(panel.er, "async_get")).return_value
        registry.async_get_entity_id.side_effect = lambda domain, *_: (
            "select.living_room_idle" if domain == "select" else "sensor.living_room_battery"
        )
        self.coordinator.data["battery"] = 64
        self.hass.config_entries.async_entries.return_value = [
            Mock(entry_id="one", title="Living Room", state=panel.ConfigEntryState.LOADED, options={}),
        ]
        self.library.galleries = {}
        for galleries_synced, playlists_cached in ((False, True), (True, False), (True, True)):
            with self.subTest(galleries_synced=galleries_synced, playlists_cached=playlists_cached):
                self.library.synced = galleries_synced
                self.coordinator.playlists_cached = playlists_cached
                unwrap(panel._ws_frames)(self.hass, self.connection, {"id": 1})
                self.assertEqual(
                    self.connection.send_result.call_args.args,
                    (1, [{
                        "id": "one", "name": "Living Room", "entity_id": None,
                        "idle_entity_id": "select.living_room_idle",
                        "battery_entity_id": "sensor.living_room_battery", "battery": 64,
                        "playlist_name_spaces": False,
                        "ripples": True,
                        "image_collection": None,
                        "collection_shortcuts": [],
                        "library_synced": galleries_synced and playlists_cached,
                        "screen": {
                            "width": 480, "height": 800,
                            "orientation": panel.DEFAULT_ORIENTATION,
                            "fill_mode": panel.DEFAULT_FILL_MODE,
                            "contain_color": panel.DEFAULT_CONTAIN_COLOR,
                        },
                    }]),
                )
        self.api.get_galleries.assert_not_called()
        registry.async_get_entity_id.assert_called_with("sensor", panel.DOMAIN, "eink_display_frame_battery")

    async def test_gallery_browses_complete_cache_without_a_frame_request(self):
        self.library.galleries = {"travel": {"photo.jpg": {}, "older.jpg": {}}}
        self.library.image.side_effect = [{"preview": "cached"}, {}]
        player = Mock()
        player.get_browse_image_url.return_value = "/api/preview"
        with patch.object(panel, "_media_player", return_value=player):
            await unwrap(panel._ws_galleries)(
                self.hass, self.connection,
                {"id": 1, "entry_id": "one", "name": "travel"},
            )
        self.api.get_gallery_images.assert_not_awaited()
        player.get_browse_image_url.assert_called_once_with(
            panel.PREVIEW_MEDIA_TYPE, "cached", media_image_id="/gallerys/travel/photo.jpg"
        )
        self.connection.send_result.assert_called_once_with(
            1,
            {
                "images": [
                    {"name": "photo.jpg", "path": "/gallerys/travel/photo.jpg", "thumbnail": "/api/preview"},
                    {"name": "older.jpg", "path": "/gallerys/travel/older.jpg", "thumbnail": None},
                ],
            },
        )

    async def test_playlist_rows_show_up_to_seven_cached_previews_in_order(self):
        self.coordinator.cached_playlists.return_value = [{"name": "Family"}, {"name": "Morning"}, {"name": "Empty"}]
        paths = [f"/gallerys/travel/{i}.jpg" for i in range(9)]
        self.coordinator.cached_playlist.side_effect = [
            {"list": [{"name": path, "duration": 60 if path == paths[-1] else 10800} for path in paths]},
            {"type": "time", "list": []},
            None,
        ]
        self.library.image.side_effect = lambda path: {} if path == paths[0] else {"preview": path}
        player = Mock()
        player.get_browse_image_url.side_effect = lambda _type, key, **kwargs: f"/api/preview{key}"
        with patch.object(panel, "_media_player", return_value=player):
            await unwrap(panel._ws_playlists)(
                self.hass, self.connection, {"id": 1, "entry_id": "one"},
            )
        expected = [f"/api/preview{path}" for path in paths[1:8]]
        self.connection.send_result.assert_called_once_with(1, [
            {"name": "Family", "type": "duration", "shortest_duration": 60, "thumbnail": expected[0], "thumbnails": expected},
            {"name": "Morning", "type": "time", "shortest_duration": None, "thumbnail": None, "thumbnails": []},
            {"name": "Empty", "type": None, "shortest_duration": None, "thumbnail": None, "thumbnails": []},
        ])
        self.assertEqual(self.library.image.call_count, 8)
        self.assertEqual(self.api.mock_calls, [])

    async def test_playlist_picker_uses_cached_membership_and_appends_at_selected_time(self):
        path = "/gallerys/travel/sunrise.jpg"
        self.coordinator.cached_playlists.return_value = [{"name": "Travel"}, {"name": "Morning"}]
        self.coordinator.cached_playlist.side_effect = [{"list": [{"name": path}]}, {"type": "time", "list": []}]
        with patch.object(panel, "_media_player", return_value=None):
            await unwrap(panel._ws_playlists)(
                self.hass, self.connection, {"id": 1, "entry_id": "one", "photo": path},
            )
        self.connection.send_result.assert_called_once_with(1, [
            {"name": "Travel", "type": "duration", "included": True},
            {"name": "Morning", "type": "time", "included": False},
        ])
        self.assertFalse(self.api.mock_calls)
        self.coordinator.async_add_photo_to_playlist = AsyncMock(return_value=True)
        await unwrap(panel._ws_update)(self.hass, self.connection, {
            "id": 2, "entry_id": "one", "update": {
                "operation": "add_photo_to_playlist", "name": "Morning", "path": path, "time": "08:00:00",
            },
        })
        self.coordinator.async_add_photo_to_playlist.assert_awaited_once_with("Morning", path, "08:00:00")
        self.connection.send_result.assert_called_with(2, {"added": True})

    async def test_preview_retry_returns_the_refreshed_thumbnail(self):
        path = "/gallerys/travel/photo.jpg"
        self.library.async_refresh_preview = AsyncMock(return_value=True)
        self.library.image.return_value = {"preview": "repaired"}
        player = Mock()
        player.get_browse_image_url.return_value = "/api/repaired-preview"
        with patch.object(panel, "_media_player", return_value=player):
            await unwrap(panel._ws_preview)(
                self.hass, self.connection, {"id": 1, "entry_id": "one", "path": path},
            )
        self.library.async_refresh_preview.assert_awaited_once_with(path, wake=True)
        self.connection.send_result.assert_called_once_with(
            1, {"name": "photo.jpg", "path": path, "thumbnail": "/api/repaired-preview"},
        )

    async def test_playlist_save_targets_one_frame_and_reports_failure(self):
        other_api = AsyncMock()
        entries = {
            "one": self.entry,
            "two": Mock(domain=panel.DOMAIN, state=panel.ConfigEntryState.LOADED,
                        runtime_data=panel.RuntimeData("other", other_api, Mock())),
        }
        self.hass.config_entries.async_get_entry.side_effect = entries.get
        self.coordinator.async_put_playlist = AsyncMock(side_effect=[True, False])
        playlist = {
            "name": "Family",
            "type": "time",
            "time_offset": 3600,
            "list": [{"name": "/gallerys/travel/photo.jpg", "time": "08:30:00"}],
        }
        message = panel._ws_update._ws_schema(
            {
                "id": 1, "type": f"{panel.DOMAIN}/library/update", "entry_id": "one",
                "update": {"operation": "save_playlist", "playlist": playlist},
            }
        )
        self.connection.user.is_admin = False
        with self.assertRaises(Unauthorized):
            panel._ws_update(self.hass, self.connection, message)
        self.coordinator.async_put_playlist.assert_not_awaited()

        handler = unwrap(panel._ws_update)
        await handler(self.hass, self.connection, message)
        self.coordinator.async_put_playlist.assert_awaited_once_with(playlist)
        self.connection.send_result.assert_called_once_with(1)
        with self.assertRaises(HomeAssistantError) as raised:
            await handler(self.hass, self.connection, message)
        self.assertEqual(raised.exception.translation_key, "frame_operation")
        self.coordinator.async_save_playlist = AsyncMock(return_value=True)
        for source in ("Old name", None):
            message["update"]["original_name"] = source
            await handler(self.hass, self.connection, panel._ws_update._ws_schema(message))
            self.coordinator.async_save_playlist.assert_awaited_with(playlist, original_name=source)
        other_api.put_playlist.assert_not_called()

    async def test_upload_uses_existing_frame_image_processing(self):
        entry = Mock(entry_id="one", options={panel.CONF_CONTAIN_COLOR: "#000000"})
        self.entry.options = entry.options
        self.hass.async_add_executor_job = AsyncMock(side_effect=lambda work, *args: work(*args))
        self.library.async_upload_image = AsyncMock(return_value="/gallerys/travel/test.jpg")
        for framing, size, edge in (
            (None, (480, 800), 0),
            ("cover", (480, 800), 255),
            ("original", (48, 32), 255),
        ):
            with self.subTest(framing=framing):
                image = BytesIO()
                Image.new("RGB", (48, 32), "white").save(image, "PNG")
                image.seek(0)
                form = {"gallery": "travel", "image": FileField("image", "test.png", image, "image/png", {})}
                if framing is not None:
                    form["framing"] = framing
                request = Mock(app={panel.KEY_HASS: self.hass}, post=AsyncMock(return_value=form))
                path = await unwrap(panel.PanelImageUploadView.post)(panel.PanelImageUploadView(), request, "one")
                self.assertEqual(path.status, 200)
                upload = self.library.async_upload_image.await_args
                self.assertEqual(upload.args[1:], ("test.jpg", "travel"))
                self.assertEqual(upload.kwargs, {"show_now": False})
                with Image.open(BytesIO(upload.args[0])) as jpeg:
                    self.assertEqual(jpeg.size, size)
                    self.assertEqual(jpeg.getpixel((0, 0)), (edge, edge, edge))

    async def test_frame_data_upload_preserves_bytes_and_reports_rejection(self):
        self.hass.async_add_executor_job = AsyncMock(side_effect=lambda work, *args: work(*args))
        self.coordinator.async_request_refresh = AsyncMock()
        message = "The frame did not respond before the upload timed out."
        self.api.upload_dithered_image_data.side_effect = [True, False, HomeAssistantError(message)]
        data = b"\xff\x00\x01"
        view = panel.PanelImageUploadView()
        for error in (None, "The frame could not accept the pre-dithered data.", message):
            file = FileField("image", "landscape.bin", BytesIO(data), "application/octet-stream", {})
            request = Mock(app={panel.KEY_HASS: self.hass}, post=AsyncMock(return_value={
                "framing": "dithered", "image": file,
            }))
            if error is None:
                response = await unwrap(view.post)(view, request, "one")
                self.assertEqual(response.status, 204)
            else:
                with self.assertRaises(panel.web.HTTPBadGateway) as raised:
                    await unwrap(view.post)(view, request, "one")
                self.assertEqual(raised.exception.text, error)
        self.assertEqual(self.api.upload_dithered_image_data.await_count, 3)
        self.api.upload_dithered_image_data.assert_awaited_with(data, "landscape.bin")
        self.coordinator.async_request_refresh.assert_awaited_once_with()
        self.library.async_upload_image.assert_not_called()

    async def test_upload_reports_empty_and_invalid_files_before_contacting_frame(self):
        self.entry.options = {}
        self.hass.async_add_executor_job = AsyncMock(side_effect=lambda work, *args: work(*args))
        for raw, message in ((b"", "file was empty"), (b"invalid", "7 bytes")):
            with self.subTest(raw=raw):
                file = FileField("image", "picked.jpg", BytesIO(raw), "image/jpeg", {})
                request = Mock(app={panel.KEY_HASS: self.hass}, post=AsyncMock(return_value={
                    "gallery": "default", "image": file,
                }))
                with self.assertRaises(panel.web.HTTPBadRequest) as raised:
                    await unwrap(panel.PanelImageUploadView.post)(panel.PanelImageUploadView(), request, "one")
                self.assertIn(message, raised.exception.text)
        self.library.async_upload_image.assert_not_called()

    async def test_upload_uses_selected_crop_and_returns_preview(self):
        self.entry.options = {}
        self.hass.async_add_executor_job = AsyncMock(side_effect=lambda work, *args: work(*args))
        path = "/gallerys/travel/test.jpg"
        self.library.async_upload_image = AsyncMock(return_value=path)
        self.library.image.return_value = {"preview": "cached"}
        player = Mock()
        player.get_browse_image_url.return_value = "/api/preview"

        original = Image.new("RGB", (80, 40), "red")
        original.paste("blue", (40, 0, 80, 40))
        image = BytesIO()
        original.save(image, "PNG")
        image.seek(0)
        form = {
            "gallery": "travel", "image": FileField("image", "test.png", image, "image/png", {}),
            "framing": "cover", "crop": "[0.8, 0.5, 2]",
        }
        request = Mock(app={panel.KEY_HASS: self.hass}, post=AsyncMock(return_value=form))
        with patch.object(panel, "_media_player", return_value=player):
            response = await unwrap(panel.PanelImageUploadView.post)(panel.PanelImageUploadView(), request, "one")
        self.assertEqual(json.loads(response.body), {"name": "test.jpg", "path": path, "thumbnail": "/api/preview"})
        with Image.open(BytesIO(self.library.async_upload_image.await_args.args[0])) as jpeg:
            self.assertEqual(jpeg.size, (480, 800))
            self.assertEqual(jpeg.getextrema(), ((0, 0), (0, 0), (254, 254)))

    async def test_commands_apply_to_selected_frame(self):
        for method in ("async_create_gallery", "async_delete_gallery", "async_rename_gallery", "async_delete_images"):
            setattr(self.library, method, AsyncMock(return_value=True))
        for method in ("async_add_photo_to_playlist", "async_remove_photo_from_playlist", "async_delete_playlist", "async_start_playlist",
                       "async_play_from_photo", "async_next_photo", "async_request_refresh"):
            setattr(self.coordinator, method, AsyncMock(return_value=True))
        path = "/gallerys/default/a.jpg"
        self.library.async_delete_images.return_value = {"failed": []}
        for operation, fields, method, args in [
            ("create_gallery", {"name": "a"}, self.library.async_create_gallery, ("a",)),
            ("delete_gallery", {"name": "a"}, self.library.async_delete_gallery, ("a",)),
            ("rename_gallery", {"name": "a", "label": "Trips"}, self.library.async_rename_gallery, ("a", "Trips")),
            ("delete_image", {"path": path}, self.library.async_delete_images, ([path],)),
            ("delete_images", {"paths": [path]}, self.library.async_delete_images, ([path],)),
            ("show_image", {"path": path}, self.api.show_image, (path,)),
            ("add_photo_to_playlist", {"name": "A", "path": path}, self.coordinator.async_add_photo_to_playlist, ("A", path, None)),
            ("delete_playlist", {"name": "A"}, self.coordinator.async_delete_playlist, ("A",)),
            ("show_playlist", {"name": "A"}, self.coordinator.async_start_playlist, ("A",)),
            ("remove_photo_from_playlist", {"name": "A", "index": 1, "path": path}, self.coordinator.async_remove_photo_from_playlist, ("A", 1, path)),
            ("play_from_photo", {"name": "A", "index": 1, "path": path}, self.coordinator.async_play_from_photo, ("A", 1, path)),
            ("next", {}, self.coordinator.async_next_photo, ()),
        ]:
            msg = {"entry_id": "one", "id": 1, "update": {"operation": operation, **fields}}
            await unwrap(panel._ws_update)(self.hass, self.connection, msg)
            method.assert_awaited_with(*args)
        self.coordinator.async_request_refresh.assert_awaited_once()
        for operation, fields, method, key in [
            ("rename_gallery", {"name": "a", "label": "Trips"}, self.library.async_rename_gallery, "gallery_missing"),
            ("next", {}, self.coordinator.async_next_photo, "next_photo"),
        ]:
            method.return_value = False
            with self.assertRaises(HomeAssistantError) as raised:
                await unwrap(panel._ws_update)(self.hass, self.connection, {"entry_id": "one", "id": 1, "update": {"operation": operation, **fields}})
            self.assertEqual(raised.exception.translation_key, key)

    async def test_playlist_detail_and_errors(self):
        path = "/gallerys/default/a.jpg"
        self.coordinator.cached_playlist.return_value = {"name": "All", "list": [None, {}, {"name": path}]}
        msg = {"id": 3, "name": "All", "entry_id": "one"}
        with patch.object(panel, "_media_player", return_value=None):
            await unwrap(panel._ws_playlists)(self.hass, self.connection, msg)
            items = self.connection.send_result.call_args.args[1]["list"]
            self.assertEqual(items[-1]["path"], path)
            self.coordinator.cached_playlist.return_value = None
            self.coordinator.cached_playlists.return_value = [{"name": "All", "unreadable": True}]
            await unwrap(panel._ws_playlists)(self.hass, self.connection, msg)
            self.connection.send_result.assert_called_with(3, {"name": "All", "unreadable": True})
            self.coordinator.cached_playlists.return_value = []
            with self.assertRaises(HomeAssistantError):
                await unwrap(panel._ws_playlists)(self.hass, self.connection, msg)
        self.assertRaises(panel.vol.Invalid, panel._segment, "../x")
        self.assertRaises(panel.vol.Invalid, panel._image_path, "/x/y/z")
        self.hass.config_entries.async_get_entry.return_value = None
        with self.assertRaises(HomeAssistantError):
            panel._frame(self.hass, "gone")
        self.runtime.library = None
        with self.assertRaises(HomeAssistantError):
            panel._library(self.runtime)

    async def test_upload_rejects_invalid_fields(self):
        self.hass.async_add_executor_job = AsyncMock(side_effect=lambda work, *args: work(*args))
        file = FileField("image", "a.jpg", BytesIO(b"jpg"), "image/jpeg", {})
        for fields in [
            {}, {"image": file, "gallery": "../outside"}, {"image": file, "gallery": "a", "framing": "bad"},
            {"image": file, "gallery": "a", "framing": "cover", "crop": "[3, 0, 1]"},
            {"image": file, "gallery": "a", "framing": "cover", "crop": file},
        ]:
            file.file.seek(0)
            with self.assertRaises(panel.web.HTTPBadRequest):
                await unwrap(panel.PanelImageUploadView.post)(
                    panel.PanelImageUploadView(), Mock(app={panel.KEY_HASS: self.hass}, post=AsyncMock(return_value=fields)), "one"
                )
        self.library.async_upload_image.assert_not_called()

    async def test_refresh_index_and_gallery_list(self):
        msg = {"entry_id": "one", "id": 5}
        self.runtime.async_refresh_library = AsyncMock(return_value=3)
        await unwrap(panel._ws_refresh)(self.hass, self.connection, {**msg, "initial": True, "wake": False})
        self.runtime.async_refresh_library.assert_awaited_once_with(wake=False, initial=True)
        self.connection.send_result.assert_called_with(5, {"missing_previews": 3})
        self.library.galleries = {"one": {}}
        self.library.gallery_title.return_value = "My gallery"
        await unwrap(panel._ws_galleries)(self.hass, self.connection, msg)
        self.connection.send_result.assert_called_with(5, [{"name": "one", "label": "My gallery"}])

    async def test_preview_requires_loaded_player_and_saved_photo(self):
        msg = {"entry_id": "one", "id": 4, "path": "/gallerys/one/a.jpg"}
        self.hass.data[panel.DATA_COMPONENT] = component = Mock()
        self.enterContext(patch.object(panel.er, "async_get"))
        entries = self.enterContext(patch.object(panel.er, "async_entries_for_config_entry"))
        entries.return_value = [Mock(domain="media_player", entity_id="media_player.frame")]
        self.library.async_refresh_preview = AsyncMock(return_value=False)
        with self.assertRaises(HomeAssistantError) as error:
            await unwrap(panel._ws_preview)(self.hass, self.connection, msg)
        self.assertEqual(error.exception.translation_key, "fetch_preview")
        component.get_entity.assert_called_once_with("media_player.frame")
        self.library.async_refresh_preview.assert_awaited_once_with(msg["path"], wake=True)
        with patch.object(panel.frontend, "async_remove_panel") as remove:
            panel.async_hide_panel(self.hass)
            remove.assert_called_once_with(self.hass, panel._PANEL_PATH, warn_if_unknown=False)
