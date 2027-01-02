import hashlib
import asyncio
import gzip
from io import BytesIO
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from time import monotonic
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from PIL import Image
from http_fixtures import json_response
from custom_components.bloomin8_eink_canvas.schema import vol

from homeassistant.components.camera import helper as camera_helper
from homeassistant.exceptions import HomeAssistantError

from custom_components import bloomin8_eink_canvas as integration
from custom_components.bloomin8_eink_canvas import api_client, button, library, select
from custom_components.bloomin8_eink_canvas.ble_wake import BleWakeResult
from custom_components.bloomin8_eink_canvas.const import SERVICE_NAMES
from custom_components.bloomin8_eink_canvas.media_player import EinkDisplayMediaPlayer


class FrameControlTests(IsolatedAsyncioTestCase):
    def test_detailed_jpeg_fits_frame_upload_without_resizing(self):
        size = (2160, 3060)
        photo = Image.frombytes("L", size, Random(42).randbytes(size[0] * size[1])).convert("RGB")
        original = BytesIO()
        photo.save(original, format="JPEG", quality=95)
        self.assertGreater(original.tell(), 4 * 1024 * 1024)

        jpeg = integration._encode_upload_jpeg(photo)
        body = api_client.EinkCanvasApiClient._build_multipart_image_body(
            image_data=jpeg, filename="photo.jpg", boundary="frame-upload",
        )
        self.assertLessEqual(len(body), 4 * 1024 * 1024)
        with Image.open(BytesIO(jpeg)) as result:
            self.assertEqual(result.size, size)

    async def test_ripple_manager_protocol(self):
        session = MagicMock()
        api = api_client.EinkCanvasApiClient(Mock(), "frame.local", session=session)
        api.async_ensure_awake = AsyncMock(return_value=True)
        state = {"current": "Rain", "max": 2, "items": [{"name": "Rain", "builtin": False}]}
        session.get.return_value.__aenter__.return_value = json_response(state)
        session.request.return_value.__aenter__.return_value = Mock(status=200)
        self.assertEqual(await api.async_manage_ripples("list"), state)
        session.request.assert_not_called()
        for name in (None, "Rain"):
            after = state | {"current": name}
            session.get.side_effect = [MagicMock(**{"__aenter__.return_value": json_response(value)}) for value in (state, after)]
            self.assertEqual(await api.async_manage_ripples("activate", name), after)
            self.assertEqual(session.request.call_args.args, ("PUT", "http://frame.local/ripple/current"))
            self.assertEqual(session.request.call_args.kwargs["json"], {"name": name})
        session.get.side_effect = None
        for data, key, params in [(b"raw", "file", {"name": "Rain"}), (gzip.compress(b"raw"), "ripple", {"name": "Rain", "encoding": "gzip"})]:
            await api.async_manage_ripples("upload", "Rain", data=data, replace=True)
            options = session.request.call_args.kwargs
            self.assertEqual(session.request.call_args.args, ("PUT", "http://frame.local/ripple"))
            self.assertEqual(options["params"], params)
            self.assertIn(f'name="{key}"', options["data"]()._parts[0][0].headers["Content-Disposition"])
            self.assertFalse(options["allow_redirects"])
        await api.async_manage_ripples("delete", "Rain")
        self.assertEqual(session.request.call_args.args, ("DELETE", "http://frame.local/ripple"))
        self.assertEqual(session.request.call_args.kwargs["params"], {"name": "Rain"})

    async def test_ripple_manager_reports_errors(self):
        session = MagicMock()
        api = api_client.EinkCanvasApiClient(Mock(), "frame.local", session=session)
        awake = api.async_ensure_awake = AsyncMock(return_value=True)
        state = {"current": None, "max": 1, "items": [{"name": "Rain"}]}
        for operation, name, data, listing, key in [
            ("upload", "Rain", b"x", state, "ripple_exists"),
            ("upload", "New", b"x", state, "ripples_full"),
            ("delete", "Rain", None, state | {"items": [{"name": "Rain", "builtin": True}]}, "ripple_builtin"),
            ("delete", "New", None, state, "ripple_missing"),
            ("activate", "New", None, state, "ripple_missing"),
            ("delete", "../x", None, state, "ripple_request"),
            ("upload", "New", b"", state, "ripple_request"),
            ("list", None, None, {"items": [42]}, "ripple_request"),
        ]:
            session.get.return_value.__aenter__.return_value = json_response(listing)
            with self.subTest(key=key), self.assertRaises(HomeAssistantError) as raised:
                await api.async_manage_ripples(operation, name, data=data)
            self.assertEqual(raised.exception.translation_key, key)
        session.request.assert_not_called()
        for status, key in [(404, "ripples_unsupported"), (503, "ripple_request")]:
            session.get.return_value.__aenter__.return_value = json_response({}, status)
            with self.assertRaises(HomeAssistantError) as raised:
                await api.async_manage_ripples("list")
            self.assertEqual(raised.exception.translation_key, key)
        session.get.return_value.__aenter__.return_value = json_response(state)
        session.request.return_value.__aenter__.return_value = Mock(status=400)
        with self.assertRaises(HomeAssistantError) as raised:
            await api.async_manage_ripples("activate", None)
        self.assertEqual(raised.exception.translation_key, "ripple_rejected")
        awake.return_value = False
        with self.assertRaises(HomeAssistantError) as raised:
            await api.async_manage_ripples("list")
        self.assertEqual(raised.exception.translation_key, "asleep")

    async def test_default_ripple_install_and_selection(self):
        hass = Mock(async_add_executor_job=AsyncMock(side_effect=lambda job, *args: job(*args)))
        session = MagicMock()
        with patch.object(api_client, "async_get_clientsession", return_value=session):
            api = api_client.EinkCanvasApiClient(hass, "frame.local")
        model = "EL285TW2"
        name = "Logo_Ripple"
        path = next(path for path in api_client._RIPPLE_HASHES if model in path)
        url = "https://storage.googleapis.com" + path
        package = gzip.compress(b"test ripple")
        self.enterContext(patch.dict(api_client._RIPPLE_HASHES, {path: hashlib.sha256(package).hexdigest()}))
        state = json_response({"current": None, "items": []})
        catalog = json_response({"data": {
            "device_type": model, "name": name, "downloadUrl": url,
            "file_size": len(package), "compressed": True,
        }})
        content = Mock(readexactly=AsyncMock(return_value=package), read=AsyncMock(return_value=b""))
        download = Mock(content=content, status=200)
        session.put.return_value.__aenter__.return_value = Mock(status=200)
        session.get.side_effect = [
            MagicMock(**{"__aenter__.return_value": response}) for response in (state, catalog, download)
        ]

        await api.async_install_default_ripple(model)

        listing, default, asset = session.get.call_args_list
        self.assertEqual(listing.args[0], "http://frame.local/ripple/list")
        self.assertEqual(default.kwargs["params"], {"device_type": model})
        self.assertEqual(asset.args[0], url)
        upload, select = session.put.call_args_list
        self.assertEqual(upload.args[0], "http://frame.local/ripple")
        self.assertEqual(upload.kwargs["params"], {"name": name})
        self.assertTrue(upload.kwargs["data"].is_multipart)
        self.assertEqual(select.args[0], "http://frame.local/ripple/current")
        self.assertEqual(select.kwargs["json"], {"name": name})

        session.put.reset_mock()
        for wrong_url, wrong_bytes in [(url.replace("bloomin8-release.appspot.com", "unknown"), package), (url, b"x" * len(package))]:
            bad_catalog = json_response({"data": {
                "device_type": model, "name": name, "downloadUrl": wrong_url, "file_size": len(package),
            }})
            content.readexactly.return_value = wrong_bytes
            session.get.side_effect = [
                MagicMock(**{"__aenter__.return_value": reply}) for reply in (state, bad_catalog, download)
            ]
            await api.async_install_default_ripple(model)
            session.put.assert_not_called()

        session.get.reset_mock()
        session.put.reset_mock()
        state = json_response({"current": None, "items": [{"name": name}]})
        session.get.side_effect = [
            MagicMock(**{"__aenter__.return_value": response}) for response in (state, catalog)
        ]
        await api.async_install_default_ripple(model)
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(session.put.call_count, 1)
        self.assertEqual(session.put.call_args.args[0], "http://frame.local/ripple/current")

        session.get.reset_mock(side_effect=True)
        session.put.reset_mock()
        state = json_response({"current": "Custom", "items": [{"name": "Custom"}]})
        session.get.return_value.__aenter__.return_value = state
        await api.async_install_default_ripple(model)
        self.assertEqual(session.get.call_count, 1)
        session.put.assert_not_called()

        state = json_response({"current": None, "items": []})
        catalog.status = 503
        session.get.side_effect = [
            MagicMock(**{"__aenter__.return_value": response}) for response in (state, catalog)
        ]
        await api.async_install_default_ripple(model)
        session.put.assert_not_called()

    def test_cached_photo_and_active_playlist(self):
        coordinator = Mock(data={})
        entry = Mock()
        entry.runtime_data.follower = None
        entry.runtime_data.library = None
        player = EinkDisplayMediaPlayer(coordinator, Mock(), entry, "Frame")
        self.assertIsNone(player.media_content_id)
        self.assertIsNone(player.media_playlist)
        self.assertEqual(player.extra_state_attributes, {})
        path = "/gallerys/Trips/photo.jpg"
        for mode, expected in ((2, "Travel"), ("2", "Travel"), (1, None), (0, None), ("0", None)):
            coordinator.data = {"image": path, "playlist": "Travel", "play_type": mode}
            self.assertEqual(player.media_content_id, path)
            self.assertEqual(player.media_playlist, expected)
            self.assertEqual(player.extra_state_attributes, {"play_type": int(mode)})

    async def test_buttons_and_next_use_entity_client(self):
        for host in ("first", "second"):
            hass = Mock()
            api = AsyncMock()
            coordinator = Mock(
                async_next_photo=AsyncMock(return_value=True),
                async_request_refresh=AsyncMock(),
                async_refresh_frame=AsyncMock(return_value={"name": host}),
            )
            entry = SimpleNamespace(
                entry_id=host,
                data={"host": host},
                runtime_data=SimpleNamespace(frame_id=host, api_client=api, coordinator=coordinator, follower=None),
            )
            add = Mock()
            await button.async_setup_entry(hass, entry, add)
            buttons = {entity.translation_key: entity for entity in add.call_args.args[0]}
            self.assertIn("wake", buttons)
            self.assertNotIn("whistle", buttons)
            for name, method in (
                ("sleep", "sleep"),
                ("reboot", "reboot"),
                ("clear_screen", "clear_screen"),
            ):
                await buttons[name].async_press()
                getattr(api, method).assert_awaited_once_with()
            await buttons["refresh_info"].async_press()
            coordinator.async_refresh_frame.assert_awaited_once_with()
            player = EinkDisplayMediaPlayer(coordinator, hass, entry, host)
            self.assertTrue(player.has_entity_name)
            self.assertIsNone(player.name)
            await player.async_media_next_track()
            coordinator.async_next_photo.assert_awaited_once_with()
            hass.services.async_call.assert_not_called()

    async def test_bluetooth_wake_button_restores_previous_entity_and_waits(self):
        mac = "AA:BB:CC:DD:EE:FF"
        old_id = "eink_display_frame.local_bt_wake"
        old_entity_id = "button.custom_wake"
        entry = SimpleNamespace(
            entry_id="frame",
            data={"host": "192.0.2.1", "mac_address": mac},
            runtime_data=SimpleNamespace(frame_id=mac, api_client=AsyncMock()),
        )
        old = SimpleNamespace(
            domain="button", platform=integration.DOMAIN, config_entry_id="frame",
            unique_id=old_id, modified_at=1,
        )
        registry = Mock(deleted_entities={("button", integration.DOMAIN, old_id): old})
        registry.async_get_entity_id.return_value = None
        registry.async_get_or_create.return_value = SimpleNamespace(entity_id=old_entity_id)
        add = Mock()
        with patch.object(button.er, "async_get", return_value=registry):
            await button.async_setup_entry(Mock(), entry, add)

        wake = next(entity for entity in add.call_args.args[0] if entity.translation_key == "wake")
        self.assertEqual(wake.entity_category, button.EntityCategory.CONFIG)
        self.assertEqual(wake.unique_id, f"eink_display_{mac}_bt_wake")
        registry.async_get_or_create.assert_called_once_with(
            "button", integration.DOMAIN, old_id, config_entry=entry,
        )
        registry.async_update_entity.assert_called_once_with(old_entity_id, new_unique_id=wake.unique_id)
        ensure_awake = entry.runtime_data.api_client.async_ensure_awake
        ensure_awake.side_effect = [True, False]
        await wake.async_press()
        ensure_awake.assert_awaited_once_with(force_ble=True, keep_alive=True)
        with self.assertRaises(HomeAssistantError) as raised:
            await wake.async_press()
        self.assertEqual(raised.exception.translation_key, "wake_failed")

    async def test_wake_keeps_an_online_frame_awake_without_bluetooth(self):
        with patch.object(api_client, "async_get_clientsession"):
            client = api_client.EinkCanvasApiClient(Mock(), "frame.local")
        client.on_woke = Mock()
        with (
            patch.object(client, "async_is_reachable", return_value=True),
            patch.object(client, "whistle", return_value=True) as whistle,
            patch.object(api_client, "async_ble_wake") as wake,
        ):
            self.assertTrue(await client.async_ensure_awake(force_ble=True, keep_alive=True))
        client.on_woke.assert_not_called()
        whistle.assert_awaited_once_with()
        wake.assert_not_awaited()

    async def test_forced_bluetooth_wake_waits_for_reachability(self):
        hass = Mock()
        mac = "AA:BB:CC:DD:EE:FF"
        with patch.object(api_client, "async_get_clientsession"):
            record_host = Mock()
            client = api_client.EinkCanvasApiClient(
                hass, "192.0.2.1", mac_address=mac, on_host_changed=record_host, ble_wake_wait_seconds=0
            )
        client._session.get.return_value.__aenter__.return_value = json_response({"bt_mac": mac})
        client.on_woke = Mock()
        client._last_ble_wake_attempt = monotonic()
        ping = AsyncMock(side_effect=[False, False, True])
        with (
            patch.object(client, "async_is_reachable", ping),
            patch.object(api_client, "async_ble_wake", new_callable=AsyncMock, return_value=BleWakeResult(True, True, ip_address="192.168.1.2")) as wake,
        ):
            self.assertTrue(await client.async_ensure_awake(force_ble=True))
        wake.assert_awaited_once_with(hass, mac, read_ip=True, on_connected=None)
        self.assertEqual(client.host, "192.168.1.2")
        record_host.assert_called_once_with("192.168.1.2")
        client.on_woke.assert_called_once_with()
        self.assertEqual(ping.await_count, 2)

    async def test_play_resolved_local_file_and_downloaded_photo(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "photo.png"
        Image.new("RGB", (80, 100), "green").save(path)
        photos = []
        downloads = []

        user_id = "ed69e941-c2d7-4888-aeb9-48d8890b278b"
        asset_id = "2e94c203-50aa-4ad2-8e29-56dd74e0eff4"
        source_id = f"media-source://immich/{user_id}|favorites||{asset_id}|photo.png|image/png"
        proxy_path = f"/immich/{user_id}/{asset_id}/fullsize/image/png"

        async def download(request):
            self.assertIn("authSig", request.query)
            downloads.append(request.path)
            response = web.StreamResponse(headers={"Content-Type": "image/png"})
            await response.prepare(request)
            await response.write(path.read_bytes())
            return response

        async def upload(request):
            self.assertEqual(request.query["show_now"], "1")
            form = await request.post()
            with Image.open(form["image"].file) as image:
                photos.append((image.format, image.size))
            response = web.StreamResponse()
            response.enable_chunked_encoding()
            await response.prepare(request)
            await response.write(b'{"status":100,"path":"/gallerys/default/"}')
            return response

        app = web.Application()
        app.router.add_get(proxy_path, download)
        app.router.add_post("/upload", upload)
        server = await self.enterAsyncContext(TestServer(app))
        session = await self.enterAsyncContext(ClientSession())
        hass = Mock(async_add_executor_job=AsyncMock(side_effect=asyncio.to_thread))
        with patch.object(api_client, "async_get_clientsession", return_value=session):
            client = api_client.EinkCanvasApiClient(hass, f"{server.host}:{server.port}")
        entry = Mock(options={})
        entry.runtime_data.follower = None
        entry.runtime_data.api_client = client
        entry.runtime_data.coordinator = AsyncMock()
        entry.runtime_data.library.async_upload_image = client.upload_image
        player = EinkDisplayMediaPlayer(Mock(), hass, entry, "Frame")
        player._screen_width, player._screen_height = 480, 800
        hass.data = {"http.auth": "content-user"}
        hass.config.is_allowed_external_url.return_value = False
        hass.config.is_allowed_path.return_value = False
        for local in (path, None):
            with (
                patch.object(integration.media_source, "async_get_media_image", return_value=None),
                patch.object(integration.media_source, "async_resolve_media",
                             return_value=SimpleNamespace(path=local, url=proxy_path)),
                patch("homeassistant.components.media_player.browse_media.get_url",
                      return_value=str(server.make_url("/")).rstrip("/")) as base_url,
                patch("custom_components.bloomin8_eink_canvas.media_input.async_get_clientsession",
                      return_value=session),
                patch.object(client, "async_ensure_awake", return_value=True),
            ):
                await player.async_play_media("image/png", source_id)
                self.assertEqual(base_url.called, local is None)
        self.assertEqual(downloads, [proxy_path])
        self.assertEqual(photos, [("JPEG", (480, 800))] * 2)

    async def test_play_image_entity_uses_a_snapshot(self):
        entry = Mock(options={"orientation": "landscape"})
        entry.runtime_data.follower = None
        api = entry.runtime_data.api_client = AsyncMock()
        entry.runtime_data.library = Mock(
            async_upload_image=AsyncMock(return_value="/gallerys/default/resolved.jpg"),
        )
        entry.runtime_data.coordinator = AsyncMock()
        player = EinkDisplayMediaPlayer(Mock(), Mock(), entry, "Frame")
        player._screen_width, player._screen_height = 1200, 1600
        media_id = "media-source://image/image.front_door"
        with (
            patch.object(integration.media_source, "async_get_media_image",
                         return_value=SimpleNamespace(content=b"snapshot")) as snapshot,
            patch.object(integration.media_source, "async_resolve_media") as resolve,
            patch.object(player, "_process_image", new_callable=AsyncMock, return_value=b"jpeg") as process,
        ):
            await player.async_play_media("image", media_id)
        snapshot.assert_awaited_once_with(player.hass, media_id)
        resolve.assert_not_awaited()
        process.assert_awaited_once_with(b"snapshot")
        self.assertRegex(entry.runtime_data.library.async_upload_image.await_args.args[1], r"^ha_\d+_L\.jpg$")
        self.assertEqual(entry.runtime_data.library.async_upload_image.await_args.kwargs, {"show_now": True})
        api.show_image.assert_not_awaited()

    async def test_play_camera_uses_stream_when_snapshot_is_unavailable(self):
        entry = Mock()
        entry.runtime_data.follower = None
        api = entry.runtime_data.api_client = AsyncMock()
        entry.runtime_data.library = Mock(
            async_upload_image=AsyncMock(return_value="/gallerys/default/camera.jpg"),
        )
        entry.runtime_data.coordinator = AsyncMock()
        player = EinkDisplayMediaPlayer(Mock(), Mock(), entry, "Frame")
        player._screen_width, player._screen_height = 1200, 1600
        media_id = "media-source://camera/camera.front_door"
        camera = Mock(use_stream_for_stills=False)
        error = HomeAssistantError(translation_domain="camera", translation_key="image_unavailable")
        with (
            patch.object(integration.media_source, "async_get_media_image", side_effect=error),
            patch.object(camera_helper, "get_camera_from_entity_id", return_value=camera) as get_camera,
            patch.object(camera_helper, "async_get_stream_image", return_value=b"keyframe") as stream,
            patch.object(player, "_process_image", return_value=b"jpeg") as process,
        ):
            await player.async_play_media("application/vnd.apple.mpegurl", media_id)
        get_camera.assert_called_once_with(player.hass, "camera.front_door")
        stream.assert_awaited_once_with(camera)
        process.assert_awaited_once_with(b"keyframe")
        self.assertEqual(entry.runtime_data.library.async_upload_image.await_args.kwargs, {"show_now": True})
        api.show_image.assert_not_awaited()

    async def test_browse_and_play_frame_playlist(self):
        entry = Mock()
        entry.runtime_data.follower = None
        entry.runtime_data.library = Mock(synced=True, galleries={"default": {}})
        entry.runtime_data.library.image.return_value = {"preview": "cached"}
        api = entry.runtime_data.api_client = AsyncMock()
        coordinator = entry.runtime_data.coordinator = AsyncMock()
        player = EinkDisplayMediaPlayer(coordinator, Mock(), entry, "Frame")
        name = "Family: 100% / été"
        paths = ["/gallerys/travel/cover.jpg", "/gallerys/default/photo:1.jpg", "/gallerys/travel/cover.jpg"]
        coordinator.playlists_cached = True
        coordinator.cached_playlists = Mock(return_value=[{"name": name}])
        coordinator.cached_playlist = Mock(return_value={"list": [None, *({"name": path} for path in paths)]})

        source = Mock(media_content_id="media-source://camera")
        with patch.object(integration.media_source, "async_browse_media", return_value=Mock(children=[source])) as browse:
            root = await player.async_browse_media()
            browse.assert_awaited_once_with(player.hass, None)
            self.assertEqual([item.media_content_id for item in root.children], ["gallery:default", "playlists", source.media_content_id])
            await player.async_browse_media("directory", root.children[-1].media_content_id)
            self.assertEqual(browse.await_args.args, (player.hass, source.media_content_id))
        logo = f"/api/brands/integration/{integration.DOMAIN}/logo.png"
        self.assertEqual([child.thumbnail for child in root.children[:2]], [logo, logo])
        folder = next(item for item in root.children if item.title == "Playlists")
        coordinator.cached_playlists.assert_not_called()
        playlists = await player.async_browse_media(folder.media_content_type, folder.media_content_id)
        self.assertEqual(playlists.thumbnail, logo)
        (item,) = playlists.children
        self.assertTrue(item.can_play)
        self.assertTrue(item.can_expand)
        self.assertEqual(item.media_content_type, "playlist")
        self.assertEqual(item.media_content_id, f"playlist:{name}")
        coordinator.cached_playlists.assert_called_once_with()

        with patch.object(player, "get_browse_image_url", return_value="/thumbnail"):
            playlist = await player.async_browse_media(item.media_content_type, item.media_content_id)
        self.assertEqual(len({child.media_content_id for child in playlist.children}), 3)
        self.assertTrue(all(child.can_play and child.thumbnail for child in playlist.children))
        coordinator.cached_playlist.assert_called_once_with(name)
        api.get_galleries.assert_not_awaited()
        coordinator.async_list_playlists.assert_not_awaited()
        coordinator.async_get_playlist.assert_not_awaited()

        await player.async_play_media(item.media_content_type, item.media_content_id)
        coordinator.async_start_playlist.assert_awaited_once_with(name)
        coordinator.async_request_refresh.assert_not_called()

        for index, child in enumerate(playlist.children, start=1):
            await player.async_play_media(child.media_content_type, child.media_content_id)
            coordinator.async_play_from_photo.assert_awaited_with(name, index, paths[index - 1])
        api.show_image.assert_not_awaited()
        coordinator.async_request_refresh.assert_not_called()
        api.get_image_bytes.assert_not_awaited()

    async def test_first_media_browse_builds_one_shared_cache(self):
        photo = "/gallerys/default/photo.jpg"
        api = AsyncMock()
        coordinator = Mock(playlists_cached=False)
        coordinator.cached_playlists.return_value = [{"name": "Family"}]
        coordinator.cached_playlist.return_value = {"list": [{"name": photo}]}
        library = Mock(synced=False, galleries={})
        library.gallery_title.return_value = "Default folder"
        library.image.return_value = {}

        async def load_index(**_kwargs):
            await asyncio.sleep(0)
            library.galleries = {"default": {"photo.jpg": {}}}
            library.synced = True

        async def load_playlists():
            coordinator.playlists_cached = True

        library.async_refresh = AsyncMock(side_effect=load_index)
        library.async_cache_missing_previews = AsyncMock()
        coordinator.async_refresh_playlists = AsyncMock(side_effect=load_playlists)
        entry = Mock()
        entry.runtime_data = integration.RuntimeData("frame", api, coordinator, library=library)
        tasks = []
        entry.async_create_background_task.side_effect = (
            lambda _hass, coro, _name, **_kwargs: tasks.append(asyncio.create_task(coro))
        )
        player = EinkDisplayMediaPlayer(coordinator, Mock(), entry, "Frame")

        with patch.object(integration.media_source, "async_browse_media", side_effect=HomeAssistantError("unavailable")):
            root, gallery = await asyncio.gather(
                player.async_browse_media(),
                player.async_browse_media(media_content_id="gallery:default"),
            )
        self.assertEqual(root.children[0].title, "Default folder")
        self.assertEqual([item.media_content_id for item in gallery.children], [photo])
        self.assertIsNone(gallery.children[0].thumbnail)
        await asyncio.gather(*tasks)
        library.async_refresh.assert_awaited_once_with(cache_previews=False, wake=True)
        library.async_cache_missing_previews.assert_awaited_once_with()
        coordinator.async_refresh_playlists.assert_awaited_once_with()

        playlist = await player.async_browse_media(media_content_id="playlist:Family")
        self.assertEqual([item.title for item in playlist.children], ["photo.jpg"])
        api.get_galleries.assert_not_awaited()
        api.get_gallery_images.assert_not_awaited()
        api.async_ensure_awake.assert_not_awaited()
        coordinator.async_refresh_playlists.assert_awaited_once_with()

    async def test_sleep_and_gallery_status_never_issue_a_second_wake(self):
        api = object.__new__(api_client.EinkCanvasApiClient)
        api._host = "frame"
        api._session = MagicMock()
        api._session.post.return_value.__aenter__.return_value.status = 200
        api.async_ensure_awake = AsyncMock()
        self.assertTrue(await api.sleep())
        api.async_ensure_awake.assert_not_awaited()

        coordinator = Mock(data={}, async_request_refresh=AsyncMock(), async_refresh_frame=AsyncMock())
        api.show_image = AsyncMock(return_value=True)
        entry = Mock()
        entry.runtime_data.follower = None
        entry.runtime_data.api_client = api
        entry.runtime_data.coordinator = coordinator
        player = EinkDisplayMediaPlayer(coordinator, Mock(), entry, "Frame")
        await player.async_play_media("image", "/gallerys/default/test.jpg")
        api.show_image.assert_awaited_once_with("/gallerys/default/test.jpg")
        coordinator.async_refresh_frame.assert_not_awaited()
        coordinator.async_request_refresh.assert_awaited_once()

    async def test_queued_initial_panel_refresh_reuses_the_media_browser_index(self):
        api = AsyncMock()
        cache = Mock(synced=False, async_refresh=AsyncMock(), async_cache_missing_previews=AsyncMock(return_value=0))
        coordinator = Mock(playlists_cached=False, async_refresh_playlists=AsyncMock(), async_refresh=AsyncMock())
        runtime = integration.RuntimeData("frame", api, coordinator, library=cache)
        async with runtime._library_sync_lock:
            task = asyncio.create_task(runtime.async_refresh_library(initial=True))
            await asyncio.sleep(0)
            cache.synced = coordinator.playlists_cached = True
        self.assertEqual(await task, 0)
        cache.async_refresh.assert_not_awaited()
        coordinator.async_refresh_playlists.assert_not_awaited()
        api.async_ensure_awake.assert_not_awaited()
        await runtime.async_refresh_library()
        cache.async_refresh.assert_awaited_once_with(wake=True)
        coordinator.async_refresh.assert_awaited_once_with()

    def test_upload_resolution_uses_the_frame_dimensions(self):
        for width, height in ((480, 800), (1200, 1600), (2160, 3060), (600, 1024)):
            for w, h in ((width, height), (height, width)):
                with self.subTest(width=w, height=h):
                    self.assertEqual(integration._portrait_resolution({"width": w, "height": h}), (width, height))
        for info in (None, {}, {"width": 480}, {"width": 0, "height": 800}):
            self.assertEqual(integration._portrait_resolution(info), (1200, 1600))

    async def test_dashboard_and_browse_artwork_read_saved_previews(self):
        api = AsyncMock()
        entry = Mock()
        entry.runtime_data.follower = None
        path = "/gallerys/default/photo.jpg"
        coordinator = Mock(data={"image": path}, last_contact_success=False)
        directory = Path(self.enterContext(TemporaryDirectory()))
        hass = Mock(async_add_executor_job=AsyncMock(side_effect=lambda job, *args: job(*args)))
        hass.config.path.side_effect = lambda *parts: str(directory.joinpath(*parts))
        store = self.enterContext(patch.object(library, "Store")).return_value
        store.async_save = AsyncMock()
        store.async_load = AsyncMock()
        entry.runtime_data.library = cache = library.FrameLibrary(hass, api, "frame")
        player = EinkDisplayMediaPlayer(coordinator, hass, entry, "Frame")
        self.assertEqual(await player.async_get_media_image(), (None, None))
        self.assertIsNone(player.media_image_hash)

        jpeg = BytesIO()
        Image.new("RGB", (32, 24)).save(jpeg, "JPEG")
        api.upload_image.return_value = path
        await cache.async_upload_image(jpeg.getvalue(), "photo.jpg", "default")
        store.async_load.return_value = store.async_save.await_args.args[0]
        entry.runtime_data.library = library.FrameLibrary(hass, api, "frame")
        await entry.runtime_data.library.async_load()
        restarted_player = EinkDisplayMediaPlayer(coordinator, hass, entry, "Frame")
        key = cache.image(path)["preview"]
        restarted_player.entity_id = "media_player.canvas"
        self.assertEqual(restarted_player.media_image_hash, key)
        self.assertIn(f"&cache={key}", restarted_player.entity_picture)
        self.assertTrue(restarted_player.entity_picture.startswith("/api/media_player_proxy/media_player.canvas?"))
        expected = (await cache.async_get_preview(path), "image/jpeg")
        self.assertIsNotNone(expected[0])
        self.assertEqual(await restarted_player.async_get_media_image(), expected)
        self.assertEqual(await restarted_player.async_get_browse_image(library.PREVIEW_MEDIA_TYPE, key, path), expected)
        self.assertEqual(await restarted_player.async_get_browse_image("image/jpeg", path), expected)
        self.assertEqual(
            await restarted_player.async_get_browse_image("image/jpeg", "/gallerys/default/missing.jpg"), (None, None)
        )
        other_path = "/gallerys/default/other.jpg"
        api.upload_image.return_value = other_path
        await entry.runtime_data.library.async_upload_image(jpeg.getvalue(), "other.jpg", "default")
        self.assertEqual(await restarted_player.async_get_browse_image("image/jpeg", other_path), expected)
        other_entry = Mock()
        other_entry.runtime_data.library = library.FrameLibrary(hass, api, "second-frame")
        other = EinkDisplayMediaPlayer(coordinator, hass, other_entry, "Second frame")
        self.assertEqual(await other.async_get_browse_image("image/jpeg", other_path), (None, None))
        api.get_image_bytes.assert_not_awaited()
        api.async_ensure_awake.assert_not_awaited()

    async def test_selects_write_to_the_frame_and_update_cached_settings(self):
        entry = Mock(data={"host": "first"})
        api = entry.runtime_data.api_client = AsyncMock()
        coordinator = entry.runtime_data.coordinator
        coordinator.data = {"battery": 80}
        hass, add = Mock(), Mock()
        await select.async_setup_entry(hass, entry, add)
        settings = {"sleep_duration": 604800, "max_idle": -1, "idx_wake_sens": 5}
        for entity, (key, value) in zip(add.call_args.args[0], settings.items(), strict=True):
            await entity.async_select_option(entity.options[-1])
            api.update_settings.assert_awaited_with({key: value})
            coordinator.async_set_updated_data.assert_called_with({"battery": 80, key: value})
        hass.services.async_call.assert_not_called()

    async def test_upload_image_from_media_picker(self):
        hass = Mock()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))
        api = AsyncMock()
        entry = Mock(entry_id="frame", options={})
        coordinator = Mock(data={"width": 1200}, async_request_refresh=AsyncMock(), async_refresh_frame=AsyncMock())
        hass.config_entries.async_loaded_entries.return_value = [entry]
        entry.runtime_data = Mock(
            api_client=api, coordinator=coordinator, library=Mock(async_upload_image=api.upload_image),
        )
        integration._register_services(hass)
        action = next(
            call for call in hass.services.async_register.call_args_list
            if call.args[1] == "upload_image_url"
        )
        schema = action.args[3]
        self.enterContext(patch.object(integration, "async_extract_config_entry_ids", return_value={"frame"}))
        hass.async_run_hass_job.side_effect = lambda job, call: job.target(call)
        media = {
            "media_content_id": "media-source://image_upload/test",
            "media_content_type": "image/png",
            "metadata": {"title": "holiday.png"},
        }
        data = schema({"entity_id": "media_player.frame", "media": media, "gallery": "Travel", "show_now": False, "process": False})
        with self.assertRaises(vol.Invalid):
            schema({"media": media, "url": "https://example.com/image.jpg"})
        self.assertIn("url", schema({"url": "https://example.com/image.jpg"}))

        png = BytesIO()
        Image.new("RGB", (4, 3)).save(png, "PNG")
        handler = action.args[2]
        with (
            TemporaryDirectory() as directory,
            patch.object(integration.media_source, "async_get_media_image") as image,
            patch.object(integration.media_source, "async_resolve_media") as resolve,
        ):
            path = Path(directory) / "original"
            path.write_bytes(png.getvalue())
            resolve.return_value = SimpleNamespace(path=path)
            image.return_value = None
            await handler(Mock(data=data, context=Mock(user_id=None)))
            resolve.assert_awaited_once_with(hass, media["media_content_id"], None)
            resolve.reset_mock()
            image.return_value = SimpleNamespace(content=png.getvalue())
            await handler(Mock(data=data, context=Mock(user_id=None)))
            resolve.assert_not_awaited()

        self.assertEqual(coordinator.async_request_refresh.await_count, 2)
        coordinator.async_refresh_frame.assert_not_awaited()
        self.assertEqual(api.upload_image.await_count, 2)
        for upload in api.upload_image.await_args_list:
            with Image.open(BytesIO(upload.args[0])) as jpeg:
                self.assertEqual((jpeg.format, jpeg.size), ("JPEG", (4, 3)))
            self.assertEqual(upload.args[1], "holiday.jpg")
            self.assertEqual(upload.kwargs, {"gallery": "Travel", "show_now": False})

    def test_registered_actions_match_cleanup(self):
        hass = Mock()
        integration._register_services(hass)
        registered = {call.args[1] for call in hass.services.async_register.call_args_list}
        self.assertEqual(registered, set(SERVICE_NAMES))
        self.assertTrue(
            registered.isdisjoint(
                {
                    "create_gallery", "delete_gallery", "list_galleries",
                    "show_playlist", "list_playlists", "get_playlist", "put_playlist", "delete_playlist",
                    "update_settings",
                    "show_next",
                    "sleep",
                    "reboot",
                    "clear_screen",
                    "whistle",
                    "refresh_device_info",
                }
            )
        )

    async def test_only_matching_private_frame_can_replace_host(self):
        from aiohttp import ClientConnectionError

        mac = "AA:BB:CC:DD:EE:FF"
        host = "192.168.1.50"
        for candidate, response, successful in [
            ("127.0.0.1", None, False), ("frame.example", None, False), ("203.0.113.1", None, False),
            (host, json_response({"bt_mac": mac}, 302), False), (host, json_response([]), False),
            (host, json_response({"bt_mac": "12:34:56:78:9A:BC"}), False),
            (host, json_response({"bt_mac": mac.lower().replace(":", "")}), True),
        ]:
            with self.subTest(candidate=candidate, success=successful):
                session = MagicMock()
                persist = Mock()
                api = api_client.EinkCanvasApiClient(
                    Mock(), "old-frame", mac_address=mac, session=session,
                    ble_wake_wait_seconds=0, on_host_changed=persist,
                )
                if response:
                    cm = MagicMock()
                    cm.__aenter__.return_value = response
                    session.get.side_effect = [ClientConnectionError(), cm] if successful else [cm]
                with (
                    patch.object(api, "async_is_reachable", return_value=False),
                    patch.object(api_client, "_HTTP_ONLINE_POLL_INTERVAL_SECONDS", 0),
                    patch.object(api_client, "async_ble_wake", return_value=BleWakeResult(True, True, ip_address=candidate)),
                ):
                    self.assertEqual(await api.async_ensure_awake(force_ble=True), successful)
                if response:
                    self.assertIs(session.get.call_args.kwargs["allow_redirects"], False)
                else:
                    session.get.assert_not_called()
                self.assertEqual(api.host, candidate if successful else "old-frame")
                if successful:
                    persist.assert_called_once_with(candidate)
                else:
                    persist.assert_not_called()
