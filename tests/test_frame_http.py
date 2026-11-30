"""Frame HTTP commands against a local server."""


import asyncio
import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from homeassistant.exceptions import HomeAssistantError

from http_fixtures import json_response
from custom_components.bloomin8_eink_canvas.api_client import EinkCanvasApiClient


class FrameHttpTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.status = 200
        self.payload = {}
        self.requests = []

        async def handle(request):
            self.requests.append((request.method, request.path, dict(request.query), await request.read()))
            if self.status == 307 and request.path != "/redirected":
                return web.Response(status=307, headers={"Location": "/redirected"})
            if isinstance(self.payload, str):
                return web.Response(text=self.payload, status=self.status)
            return web.json_response(self.payload, status=self.status)

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", handle)
        self.server = await self.enterAsyncContext(TestServer(app))
        self.session = await self.enterAsyncContext(ClientSession())
        self.api = EinkCanvasApiClient(Mock(), f"{self.server.host}:{self.server.port}", session=self.session)
        self.api.async_is_reachable = AsyncMock(return_value=True)

    async def test_frame_commands(self):
        commands = [
            ("POST", "/showNext", self.api.show_next, ()),
            ("POST", "/sleep", self.api.sleep, ()),
            ("POST", "/reboot", self.api.reboot, ()),
            ("POST", "/clearScreen", self.api.clear_screen, ()),
            ("GET", "/whistle", self.api.whistle, ()),
            ("POST", "/settings", self.api.update_settings, ({"max_idle": 10},)),
            ("POST", "/show", self.api.show_image, ("/gallerys/Holiday/a.jpg",)),
            ("POST", "/show", self.api.show_playlist, ("All",)),
            ("POST", "/image/delete", self.api.delete_image, ("a.jpg",)),
            ("PUT", "/gallery", self.api.create_gallery, ("Holiday",)),
            ("DELETE", "/gallery", self.api.delete_gallery, ("Holiday",)),
            ("PUT", "/playlist", self.api.put_playlist, ({"name": "All", "list": []},)),
            ("DELETE", "/playlist", self.api.delete_playlist, ("All",)),
        ]
        for status in (200, 503):
            self.status = status
            for method, path, action, args in commands:
                with self.subTest(path=path, status=status, method=method):
                    self.assertEqual(await action(*args), status == 200)
                    self.assertEqual(self.requests[-1][:2], (method, path))
        await self.session.close()
        for _, _, action, args in commands:
            with self.subTest(closed=action.__name__):
                self.assertFalse(await action(*args))

    async def test_disabling_upstream_pull_changes_only_the_enable_flag(self):
        for self.status in (200, 307, 400):
            self.assertEqual(await self.api.async_disable_upstream_pull(), self.status == 200)
            method, path, query, body = self.requests[-1]
            self.assertEqual((method, path, query), ("PUT", "/upstream/pull_settings", {}))
            self.assertEqual(json.loads(body), {"upstream_on": False})
        with patch.object(self.session, "put", side_effect=TimeoutError()):
            self.assertFalse(await self.api.async_disable_upstream_pull())

    async def test_raw_upload(self):
        self.assertTrue(await self.api.upload_dithered_image_data(b"raw", "canvas.bin"))
        method, path, query, body = self.requests[-1]
        self.assertEqual((method, path, query), ("POST", "/image/dataUpload", {"filename": "canvas.bin"}))
        self.assertIn(b'name="dithered_image"', body)
        self.assertIn(b'filename="canvas.bin"', body)
        self.assertIn(b"\r\n\r\nraw\r\n", body)

        self.status = 503
        with self.assertRaises(HomeAssistantError) as raised:
            await self.api.upload_dithered_image_data(b"raw", "canvas.bin")
        self.assertEqual(raised.exception.translation_key, "raw_upload_rejected")
        self.assertEqual(raised.exception.translation_placeholders, {"status": "503"})
        self.assertEqual(len(self.requests), 2)

        with patch.object(self.api, "async_ensure_awake", return_value=False):
            with self.assertRaises(HomeAssistantError) as raised:
                await self.api.upload_dithered_image_data(b"raw", "canvas.bin")
        self.assertEqual(raised.exception.translation_key, "asleep")
        self.assertEqual(len(self.requests), 2)

        with patch.object(self.api, "async_ensure_awake", side_effect=OSError()):
            with self.assertRaises(HomeAssistantError) as raised:
                await self.api.upload_dithered_image_data(b"raw", "canvas.bin")
        self.assertEqual(raised.exception.translation_key, "wake_failed")
        self.assertEqual(len(self.requests), 2)

        with patch.object(self.session, "post") as post:
            for error, key in ((TimeoutError(), "raw_upload_timeout"), (OSError(), "raw_upload_connection")):
                post.reset_mock()
                post.side_effect = error
                with self.assertRaises(HomeAssistantError) as raised:
                    await self.api.upload_dithered_image_data(b"raw", "canvas.bin")
                self.assertEqual(raised.exception.translation_key, key)
                post.assert_called_once()
            post.side_effect = asyncio.CancelledError()
            with self.assertRaises(asyncio.CancelledError):
                await self.api.upload_dithered_image_data(b"raw", "canvas.bin")

        await self.session.close()
        with self.assertRaises(HomeAssistantError) as raised:
            await self.api.upload_dithered_image_data(b"raw", "canvas.bin")
        self.assertEqual(raised.exception.translation_key, "raw_upload_connection")

    async def test_reads_validate_responses(self):
        cases = [
            (self.api.get_status, (), {"ready": True}),
            (self.api.get_device_info, (), {"battery": 42}),
            (self.api.get_galleries, (), [{"name": "a"}]),
            (self.api.get_gallery_images, ("a",), {"data": []}),
            (self.api.get_playlists, (), [{"name": "p"}]),
            (self.api.get_playlist, ("p",), {"name": "p", "list": []}),
        ]
        for read, args, payload in cases:
            with self.subTest(read=read.__name__):
                self.payload, self.status = payload, 200
                self.assertEqual(await read(*args), payload)
                self.status = 404
                self.assertIsNone(await read(*args))
                self.status, self.payload = 200, "unexpected"
                self.assertIsNone(await read(*args))
        self.payload = 'prefix {"battery":42} suffix'
        self.assertEqual(await self.api.get_device_info(), {"battery": 42})
        self.payload = "prefix {invalid} suffix"
        self.assertIsNone(await self.api.get_device_info())
        self.status = 503
        self.assertIsNone(await self.api.get_device_info(log_errors=False))
        await self.session.close()
        for read, args, _ in cases:
            self.assertIsNone(await read(*args))

    async def test_photo_upload_responses_and_paths(self):
        for payload, expected in [
            ({"path": "/gallerys/Trips/"}, "/gallerys/Trips/a.jpg"),
            ({"path": "/gallerys/Trips/renamed.jpg"}, "/gallerys/Trips/renamed.jpg"),
            ({}, "/gallerys/Trips/a.jpg"), ("OK", "/gallerys/Trips/a.jpg"),
        ]:
            self.payload = payload
            self.assertEqual(await self.api.upload_image(b"photo", "a.png", "Trips"), expected)
            method, path, query, body = self.requests[-1]
            self.assertEqual((method, path, query["gallery"]), ("POST", "/upload", "Trips"))
            self.assertIn(b'filename="a.jpg"', body)
        self.status = 413
        with self.assertRaises(HomeAssistantError) as raised:
            await self.api.upload_image(b"photo", "too_big.jpg")
        self.assertEqual(raised.exception.translation_key, "upload_rejected")
        self.status = 200
        files = [{"path": "/gallerys/Trips/a.jpg", "status": "uploaded"}]
        for payload, expected in [({"files": files}, files), ({}, []), ("OK", [])]:
            self.payload = payload
            self.assertEqual(await self.api.upload_images_multi([("a.jpg", b"photo")]), expected)
            self.assertEqual(self.requests[-1][1], "/image/uploadMulti")
        self.status = 413
        self.assertIsNone(await self.api.upload_images_multi([("a.jpg", b"photo")]))
        await self.session.close()
        self.assertIsNone(await self.api.upload_images_multi([("a.jpg", b"photo")]))

    async def test_show_modes(self):
        for mode, expected in [
            (0, {"image": "/gallerys/Trips/a.jpg"}),
            (1, {"image": "a.jpg", "gallery": "Trips", "duration": 20}),
            (2, {"image": "/gallerys/Trips/a.jpg", "playlist": "All"}),
        ]:
            self.assertTrue(await self.api.show_image_by_name("a.jpg", "Trips", mode, playlist="All", duration=20, dither=1))
            self.assertEqual(json.loads(self.requests[-1][3]), {"play_type": mode, "dither": 1, **expected})
        self.assertTrue(await self.api.show_playlist("All", image="a.jpg", dither=1))
        self.assertEqual(json.loads(self.requests[-1][3]), {"play_type": 2, "playlist": "All", "image": "a.jpg", "dither": 1})
        self.assertFalse(await self.api.show_image_by_name("a.jpg", "Trips", 2))
        self.assertTrue(await self.api.show_image("a.jpg"))
        self.assertEqual(json.loads(self.requests[-1][3])["image"], "/gallerys/default/a.jpg")

    async def test_empty_arguments_make_no_requests(self):
        for action, args, expected in [
            (self.api.get_image_bytes, ("http://example.com/a",), None),
            (self.api.get_image_bytes, ("",), None),
            (self.api.show_playlist, ("",), False),
            (self.api.get_playlist, ("",), None),
            (self.api.delete_playlist, ("",), False),
            (self.api.create_gallery, ("",), False),
            (self.api.delete_gallery, ("",), False),
            (self.api.update_settings, ({},), False),
            (self.api.upload_images_multi, ([],), None),
        ]:
            self.assertEqual(await action(*args), expected)
        self.assertFalse(self.requests)

    async def test_previews_and_direct_status(self):
        self.payload = "JPEG"
        self.assertEqual(await self.api.get_image_bytes("/gallerys/Trips/a.jpg"), b"JPEG")
        self.status = 404
        self.assertIsNone(await self.api.get_image_bytes("/gone"))
        self.api.async_is_reachable.return_value = False
        count = len(self.requests)
        self.assertIsNone(await self.api.get_image_bytes("/photo"))
        self.assertIsNone(await self.api.get_status(wake=False))
        self.assertIsNone(await self.api.get_device_info(wake=False))
        self.assertEqual(len(self.requests), count)
        self.api._mac_address = "AA:BB:CC:DD:EE:FF"
        self.api.async_ensure_awake = AsyncMock(return_value=True)
        self.status = 200
        self.payload = {"battery": 42}
        await self.api.get_image_bytes("/photo", wake=True)
        await self.api.get_device_info(wake=True)
        await self.api.get_status(wake=True)
        self.assertEqual(self.api.async_ensure_awake.await_count, 3)
        await self.session.close()
        self.assertIsNone(await self.api.get_image_bytes("/photo", wake=True))

    async def test_tcp_probe_does_not_send_http(self):
        api = EinkCanvasApiClient(Mock(), "frame", session=self.session)
        output = Mock(wait_closed=AsyncMock())
        with patch.object(asyncio, "open_connection", new_callable=AsyncMock) as connect:
            connect.return_value = (Mock(), output)
            self.assertTrue(await api.async_is_reachable("invalid"))
            output.close.assert_called_once()
            output.write.assert_not_called()
            output.wait_closed.side_effect = OSError()
            self.assertTrue(await api.async_is_reachable())
            connect.side_effect = OSError()
            self.assertFalse(await api.async_is_reachable())

    async def test_diagnostic_log_names_and_contents(self):
        self.payload = ["2026-11-28.log", "../other", 12, "2026-11-29.log", "2026-11-28.log"]
        self.assertEqual(await self.api.async_log_files(), ["2026-11-29.log", "2026-11-28.log"])
        self.payload = "log message"
        async with self.api.async_open_log("2026-11-28.log") as response:
            self.assertEqual(await response.text(), self.payload)
        with self.assertRaises(ValueError):
            async with self.api.async_open_log("../other"):
                self.fail("Opened an invalid log name")
        self.payload = {}
        for self.status, error in [(200, "invalid_logs"), (503, "list_logs")]:
            with self.assertRaises(HomeAssistantError) as raised:
                await self.api.async_log_files()
            self.assertEqual(raised.exception.translation_key, error)

    async def test_scheduled_wake_requires_valid_epoch_and_enabled_pull(self):
        for self.payload, expected in [
            ([], None), ({"upstream_on": False}, 0), ({"upstream_on": True, "next_cron_time": 25}, 25),
            ({"upstream_on": True, "next_cron_time": True}, None), ("invalid JSON", None),
        ]:
            self.assertEqual(await self.api.get_next_pull_wake(), expected)
        self.status = 404
        self.assertIsNone(await self.api.get_next_pull_wake())

    async def test_lenient_response_framing(self):
        async def read(payload, limit=65536):
            reader = asyncio.StreamReader(limit=limit)
            reader.feed_data(payload)
            reader.feed_eof()
            return await self.api._read_http_response_lenient(reader, timeout=1, header_limit=limit)

        header = b"HTTP/1.1 200 OK\r\n"
        for framing, data in [
            (b"Content-Length: 3\r\nContent-Length: 3", b"abc"),
            (b"Content-Length: invalid", b"abc"),
            (b"X-Frame: test", b"abc"),
            (b"Transfer-Encoding: chunked", b"3;ext=yes\r\nabc\r\n0\r\n\r\n"),
        ]:
            status, _, body = await read(header + framing + b"\r\n\r\n" + data)
            self.assertEqual((status, body), (200, b"abc"))
        for invalid in [b"unfinished", b"bad\r\n\r\n", header + b"Content-Length: -1\r\n\r\n",
                        header + b"Transfer-Encoding: chunked\r\n\r\nbad-size\r\n"]:
            with self.assertRaises(ConnectionError):
                await read(invalid)
        with self.assertRaises(ConnectionError):
            await read(header + b"X-Test: large\r\n\r\n", limit=8)

    async def test_upload_with_legacy_firmware(self):
        self.api._upload_requires_lenient_http = True
        for self.payload, expected in [
            ({"path": "/gallerys/Trips/"}, "/gallerys/Trips/a.jpg"), ({"path": "/renamed.jpg"}, "/renamed.jpg"),
            ({}, "/gallerys/Trips/a.jpg"), ("OK", "/gallerys/Trips/a.jpg"),
        ]:
            self.assertEqual(await self.api.upload_image(b"photo", "a.jpg", "Trips", show_now=True), expected)
        self.status = 413
        with self.assertRaises(HomeAssistantError) as raised:
            await self.api.upload_image(b"photo", "a.jpg")
        self.assertEqual(raised.exception.translation_key, "upload_rejected")

    async def test_upload_recovers_from_legacy_headers_and_reports_timeout(self):
        from aiohttp import ClientConnectionError

        with patch.object(self.session, "post", side_effect=ClientConnectionError("Duplicate Content-Length")) as post:
            self.payload = {"path": "/frame.jpg"}
            self.assertEqual(await self.api.upload_image(b"photo", "a.jpg"), "/frame.jpg")
            self.assertEqual(await self.api.upload_image(b"photo", "b.jpg"), "/frame.jpg")
            post.assert_called_once()
        self.api._upload_requires_lenient_http = False
        with patch.object(self.session, "post", side_effect=TimeoutError()), patch.object(asyncio, "sleep") as delay:
            with self.assertRaises(HomeAssistantError) as raised:
                await self.api.upload_image(b"photo", "b.jpg", max_retries=2)
            self.assertEqual(raised.exception.translation_key, "confirm_upload")
            delay.assert_awaited_once_with(1)

    async def test_ble_wake_failures_and_cooldown(self):
        from custom_components.bloomin8_eink_canvas.ble_wake import BleWakeResult

        self.api.async_is_reachable.return_value = False
        self.assertFalse(await self.api.async_ensure_awake())
        self.api._mac_address = "AA:BB:CC:DD:EE:FF"
        self.api._http_online_timeout_seconds = 0
        self.api._ble_wake_wait_seconds = 0
        with patch("custom_components.bloomin8_eink_canvas.api_client.async_ble_wake") as wake:
            wake.return_value = BleWakeResult(False, False, "out of range")
            self.assertFalse(await self.api.async_ensure_awake())
            self.assertFalse(await self.api.async_ensure_awake())
            wake.assert_awaited_once()
            wake.return_value = BleWakeResult(True, False, "lost connection")
            self.assertFalse(await self.api.async_ensure_awake(force_ble=True))
            self.api.async_is_reachable.side_effect = [False, True]
            self.assertTrue(await self.api.async_ensure_awake(force_ble=True))
            self.assertEqual(wake.await_count, 2)

    async def test_clear_screen_when_firmware_drops_response(self):
        from aiohttp import ClientConnectionError

        self.api.async_ensure_awake = AsyncMock(return_value=True)
        with patch.object(self.session, "post", side_effect=ClientConnectionError()):
            self.assertFalse(await self.api.clear_screen())
            self.api.async_is_reachable.assert_not_awaited()
        self.api.whistle = AsyncMock(return_value=False)
        await self.api.async_keep_alive_for_sync()
        self.api.whistle.assert_awaited_once()

    async def test_invalid_ripple_catalog_leaves_frame_unchanged(self):
        from custom_components.bloomin8_eink_canvas import api_client

        session = Mock()
        self.api._session = session
        def response(status, data):
            cm = AsyncMock()
            cm.__aenter__.return_value = json_response(data, status)
            return cm

        preset = {"device_type": "M", "name": "wave", "file_size": 48, "downloadUrl": "https://storage.googleapis.com/file"}
        for status, state, catalog_status, catalog in [
            (404, {}, 200, preset), (200, {"items": []}, 404, preset),
            (200, {"items": []}, 200, {**preset, "device_type": "Other"}),
            (200, {"items": []}, 200, {**preset, "name": ""}),
            (200, {"items": [{"name": "custom"}]}, 200, preset),
            (200, {"items": []}, 200, {**preset, "file_size": -1}),
            (200, {"items": []}, 200, {**preset, "downloadUrl": "http://other/file"}),
        ]:
            session.get.side_effect = [response(status, state), response(catalog_status, {"data": catalog})]
            await self.api.async_install_default_ripple("M")
            session.put.assert_not_called()
        session.get.side_effect = TimeoutError()
        with self.assertLogs(api_client.__name__, level="DEBUG"):
            await self.api.async_install_default_ripple("M")

    def test_frame_filenames_and_addresses(self):
        self.assertEqual(self.api._sanitize_gallery(""), "default")
        self.assertRegex(self.api._sanitize_filename(""), r"^ha_\d+\.jpg$")
        self.assertEqual(self.api._sanitize_filename("A photo.jpeg"), "A_photo.jpg")
        self.assertLessEqual(len(self.api._sanitize_filename("x" * 100)), 80)
        self.api._host = "frame:port"
        self.assertEqual(self.api._split_host_port(), ("frame:port", 80))
        self.api._host = "frame"
        self.assertEqual(self.api._split_host_port(), ("frame", 80))

    async def test_follows_no_frame_redirects_and_logs_no_body(self):
        self.status = 307
        self.payload = "private frame response marker"
        with self.assertLogs("custom_components.bloomin8_eink_canvas.api_client", "DEBUG") as records:
            self.assertIsNone(await self.api.get_device_info(wake=True))
            self.assertFalse(await self.api.show_next())
            self.assertIsNone(await self.api.get_status(wake=True))
        self.assertNotIn("/redirected", [req[1] for req in self.requests])
        self.status = 400
        with self.assertLogs("custom_components.bloomin8_eink_canvas.api_client", "DEBUG") as errors:
            self.assertFalse(await self.api.show_image("a.jpg"))
        self.assertNotIn(self.payload, "\n".join(records.output + errors.output))
        import ast
        import inspect
        tree = ast.parse(inspect.getsource(inspect.getmodule(EinkCanvasApiClient)))
        for call in ast.walk(tree):
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and ast.unparse(call.func.value) == "self._session":
                self.assertIn(("allow_redirects", "False"), [(kw.arg, ast.unparse(kw.value)) for kw in call.keywords])

    async def test_rejects_invalid_frame_paths_before_sending(self):
        for path in ["/gallerys/Trips/..", "/gallerys/../name", "/gallerys/Trips/name/extra"]:
            self.assertFalse(await self.api.show_image(path))
        self.assertEqual(self.requests, [])

    async def test_lenient_reader_bounds_chunked_declared_and_unframed_responses(self):
        for headers, body in [
            (b"Content-Length: 5", b""), (b"Transfer-Encoding: chunked", b"3\r\nabc\r\n2\r\n"),
            (b"X-Test: yes", b"abcde"), (b"Transfer-Encoding: chunked", b""),
        ]:
            reader = asyncio.StreamReader()
            reader.feed_data(b"HTTP/1.1 200 OK\r\n" + headers + b"\r\n\r\n" + body)
            reader.feed_eof()
            with patch("custom_components.bloomin8_eink_canvas.api_client.MAX_RESPONSE_BYTES", 4), self.assertRaises(ConnectionError):
                await self.api._read_http_response_lenient(reader, timeout=1)

        reader = asyncio.StreamReader()
        reader.feed_data(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")

        async def trickle():
            while True:
                reader.feed_data(b"1\r\na\r\n")
                await asyncio.sleep(0.005)

        task = asyncio.create_task(trickle())
        try:
            with self.assertRaises(TimeoutError):
                await self.api._read_http_response_lenient(reader, timeout=0.03)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
