import asyncio
import time
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, call, patch

from PIL import Image

from homeassistant.exceptions import HomeAssistantError

from custom_components.bloomin8_eink_canvas import library
from custom_components.bloomin8_eink_canvas.api_client import EinkCanvasApiClient


class FrameLibraryTests(IsolatedAsyncioTestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.hass = Mock(
            async_add_executor_job=AsyncMock(side_effect=lambda function, *args: function(*args))
        )
        self.hass.config.path.side_effect = lambda *parts: str(directory.joinpath(*parts))
        self.api = AsyncMock()
        self.store = self.enterContext(patch.object(library, "Store")).return_value
        self.store.async_save = AsyncMock()
        self.store.async_load = AsyncMock()
        self.on_change = Mock()
        self.cache = library.FrameLibrary(self.hass, self.api, "frame", on_change=self.on_change)

    async def test_batch_requires_one_confirmed_path_per_photo(self):
        first = {"path": "/gallerys/travel/a.jpg", "status": "uploaded"}
        second = {"path": "/gallerys/travel/b.jpg", "status": "uploaded"}
        files = [("a.jpg", b"a"), ("b.jpg", b"b")]
        for results in ([first, first], [first, second, {"status": "failed"}]):
            self.api.upload_images_multi.return_value = results
            with patch.object(self.cache, "_async_cache_preview", new_callable=AsyncMock):
                self.assertFalse(await self.cache.async_upload_images_multi(files, gallery="travel", override=False))

    async def test_batch_upload_caches_confirmed_files_from_outgoing_bytes(self):
        photo = BytesIO()
        Image.new("RGB", (35, 20), "green").save(photo, "JPEG")
        jpeg = photo.getvalue()
        path = "/gallerys/travel/renamed.jpg"
        files = [("one.jpg", jpeg), ("two.jpg", b"rejected")]
        self.api.upload_images_multi.return_value = [
            {"path": path, "size": len(jpeg), "status": "uploaded"},
            {"path": "/gallerys/travel/two.jpg", "status": "failed"},
        ]
        self.assertFalse(await self.cache.async_upload_images_multi(files, gallery="travel", override=False))
        self.api.upload_images_multi.assert_awaited_once_with(files, gallery="travel", override=False)
        self.assertEqual(list(self.cache.galleries["travel"]), ["renamed.jpg"])
        preview = await self.cache.async_get_preview(path)
        with Image.open(BytesIO(preview)) as image:
            self.assertEqual(image.size, (35, 20))
        self.api.get_image_bytes.assert_not_awaited()
        self.store.async_save.assert_awaited_once()
        self.store.async_load.return_value = self.store.async_save.call_args.args[0]
        restored = library.FrameLibrary(self.hass, self.api, "frame")
        await restored.async_load()
        self.assertEqual(await restored.async_get_preview(path), preview)

    async def test_batch_upload_keeps_ambiguous_previews_for_sync(self):
        path = "/gallerys/family/renamed.jpg"
        other = "/gallerys/family/b.jpg"
        self.api.upload_images_multi.return_value = [
            {"path": path, "size": 3, "status": "uploaded"},
            {"path": other, "size": 3, "status": "uploaded"},
        ]
        self.cache.galleries["family"] = {"renamed.jpg": {"preview": "stale"}}
        with patch.object(self.cache, "_async_cache_preview", new_callable=AsyncMock) as preview:
            self.assertTrue(await self.cache.async_upload_images_multi(
                [("a.jpg", b"aaa"), ("b.jpg", b"bbb")], gallery="family", override=True,
            ))
        preview.assert_awaited_once_with(other, {"size": 3}, raw=b"bbb")
        self.assertEqual(self.cache.image(path), {"size": 3})
        self.api.get_image_bytes.assert_not_awaited()

    async def test_batch_without_a_file_confirmation_leaves_cache_intact(self):
        for response in (None, [], [{"status": "uploaded", "path": "/gallerys/../a.jpg"}]):
            self.api.upload_images_multi.return_value = response
            self.assertFalse(await self.cache.async_upload_images_multi(
                [("a.jpg", b"abc")], gallery="family", override=False,
            ))
        self.store.async_save.assert_not_awaited()
        self.assertEqual(self.cache.galleries, {})

    def setup_keepalive(self, idle, last_reset):
        with patch("custom_components.bloomin8_eink_canvas.api_client.async_get_clientsession"):
            client = EinkCanvasApiClient(self.hass, "frame")
        client.max_idle_seconds = idle
        client._last_idle_reset = last_reset
        self.api.async_keep_alive_for_sync.side_effect = client.async_keep_alive_for_sync
        return client

    async def test_long_sync_keeps_alive_until_cancelled(self):
        client = self.setup_keepalive(0.02, None)
        pinged = asyncio.Event()

        async def whistle():
            client._last_idle_reset = time.monotonic()
            if client.whistle.await_count == 3:
                pinged.set()
            return True

        client.whistle = AsyncMock(side_effect=whistle)
        blocked = asyncio.Event()
        async def read_galleries(*, wake):
            await blocked.wait()

        self.api.get_galleries.side_effect = read_galleries
        sync = asyncio.create_task(self.cache.async_refresh(wake=False))
        try:
            await asyncio.wait_for(pinged.wait(), 1)
        finally:
            sync.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await sync
        count = client.whistle.await_count
        await asyncio.sleep(0.03)
        self.assertEqual(client.whistle.await_count, count)
        self.api.async_ensure_awake.assert_not_awaited()

    async def test_short_sync_finishes_without_resetting_the_idle_timer(self):
        now = time.monotonic()
        client = self.setup_keepalive(120, now)
        client.whistle = AsyncMock()
        self.api.get_galleries.return_value = []
        self.assertAlmostEqual(client._sync_keepalive_delay(now), 115, delta=1e-6)
        self.assertAlmostEqual(client._sync_keepalive_delay(now + 115), 0, delta=1e-6)
        await self.cache.async_refresh()
        client.whistle.assert_not_awaited()
        client.max_idle_seconds = -1
        self.assertEqual(client._sync_keepalive_delay(now + 120), float("inf"))

    async def test_refresh_follows_all_pages_and_reuses_previews_after_restart(self):
        image = BytesIO()
        Image.new("RGB", (620, 800)).save(image, format="PNG")
        self.api.get_image_bytes.return_value = image.getvalue()
        self.api.get_galleries.return_value = [{"name": "default"}]
        pages = [
            {"data": [{"name": "new.jpg", "size": 500, "time": 2}],
             "more": True, "cursor_next": "new.jpg"},
            {"data": [{"name": "old.jpg", "size": 400, "time": 1}], "more": False},
        ]
        self.api.get_gallery_images.side_effect = pages
        self.assertEqual(await self.cache.async_refresh(), 0)
        self.api.async_ensure_awake.assert_awaited_once()
        self.api.get_gallery_images.assert_has_awaits([
            call("default", 0, 100, full=True, cursor=None, wake=False),
            call("default", 1, 100, full=True, cursor="new.jpg", wake=False),
        ])
        self.api.get_image_bytes.assert_has_awaits([
            call("/gallerys/default/new.jpg", wake=False, check_reachable=False),
            call("/gallerys/default/old.jpg", wake=False, check_reachable=False),
        ])
        self.assertEqual(list(self.cache.galleries["default"]), ["new.jpg", "old.jpg"])

        self.store.async_load.return_value = deepcopy(self.store.async_save.await_args.args[0])
        restored = library.FrameLibrary(self.hass, self.api, "frame")
        await restored.async_load()
        preview = await restored.async_get_preview("/gallerys/default/new.jpg")
        with Image.open(BytesIO(preview)) as jpeg:
            self.assertEqual(jpeg.format, "JPEG")
            self.assertEqual(max(jpeg.size), 480)

        self.api.get_image_bytes.reset_mock()
        self.api.get_gallery_images.side_effect = pages
        self.assertEqual(await restored.async_refresh(), 0)
        self.api.get_image_bytes.assert_not_awaited()

        self.api.get_gallery_images.side_effect = [
            page | {"data": [{"name": row["name"]} for row in page["data"]]} for page in pages
        ]
        self.assertEqual(await restored.async_refresh(), 0)
        self.api.get_image_bytes.assert_not_awaited()

    async def test_gallery_display_name_keeps_paths_and_survives_restart(self):
        path = "/gallerys/default/photo.jpg"
        self.cache.galleries = {"default": {"photo.jpg": {"preview": "cached"}}, "Travel": {}}
        self.assertEqual(self.cache.gallery_title("default"), "Default folder")
        self.assertTrue(await self.cache.async_rename_gallery("default", "Favorites"))
        self.assertEqual(self.cache.image(path), {"preview": "cached"})
        with self.assertRaises(HomeAssistantError) as raised:
            await self.cache.async_rename_gallery("Travel", "favorites")
        self.assertEqual(raised.exception.translation_key, "gallery_exists")

        self.store.async_load.return_value = deepcopy(self.store.async_save.await_args.args[0])
        restored = library.FrameLibrary(self.hass, self.api, "frame")
        await restored.async_load()
        self.assertEqual(restored.gallery_title("default"), "Favorites")
        self.assertEqual(restored.gallery_title("Travel"), "Travel")
        self.assertEqual(restored.image(path), {"preview": "cached"})
        self.assertEqual(self.api.mock_calls, [])

    async def test_incomplete_refresh_preserves_cached_gallery(self):
        self.cache.galleries = {"default": {"saved.jpg": {}}}
        self.api.get_galleries.return_value = [{"name": "default"}]
        self.api.get_gallery_images.return_value = {
            "data": [{"name": "another.jpg"}], "more": True, "cursor_next": "another.jpg"
        }
        with self.assertRaises(HomeAssistantError) as raised:
            await self.cache.async_refresh()
        self.assertEqual(raised.exception.translation_key, "incomplete_gallery")
        self.assertEqual(self.cache.galleries, {"default": {"saved.jpg": {}}})
        self.store.async_save.assert_not_awaited()

    async def test_index_is_available_before_previews_download(self):
        image = BytesIO()
        Image.new("RGB", (620, 800)).save(image, format="PNG")
        self.api.get_image_bytes.return_value = image.getvalue()
        self.api.get_galleries.return_value = [{"name": "default"}]
        self.api.get_gallery_images.return_value = {
            "data": [{"name": "photo.jpg", "size": 500, "time": 1}], "more": False,
        }
        path = "/gallerys/default/photo.jpg"

        await self.cache.async_refresh(cache_previews=False, wake=False)
        self.assertTrue(self.cache.synced)
        self.assertIsNone(await self.cache.async_get_preview(path))
        self.api.get_image_bytes.assert_not_awaited()
        self.store.async_save.assert_awaited_once()

        await self.cache.async_cache_missing_previews()
        self.assertIsNotNone(await self.cache.async_get_preview(path))
        self.assertEqual(self.on_change.call_count, 2)
        self.api.async_ensure_awake.assert_not_awaited()
        self.api.get_galleries.assert_awaited_once()

    async def test_refresh_preview_repairs_one_cached_photo(self):
        path = "/gallerys/default/photo.jpg"
        self.cache.galleries = {"default": {"photo.jpg": {}, "other.jpg": {}}}
        self.assertFalse(await self.cache.async_refresh_preview("/gallerys/default/deleted.jpg"))
        self.api.async_ensure_awake.assert_not_awaited()

        image = BytesIO()
        Image.new("RGB", (620, 800)).save(image, format="PNG")
        self.api.get_image_bytes.return_value = image.getvalue()
        self.assertTrue(await self.cache.async_refresh_preview(path))
        self.api.get_image_bytes.assert_awaited_once_with(path, wake=False, check_reachable=False)
        self.api.get_galleries.assert_not_awaited()
        self.assertEqual(self.cache.galleries["default"]["other.jpg"], {})
        self.store.async_save.assert_awaited_once()
        with Image.open(BytesIO(await self.cache.async_get_preview(path))) as preview:
            self.assertEqual(max(preview.size), 480)
        self.assertTrue(await self.cache.async_refresh_preview(path))
        self.api.get_image_bytes.assert_awaited_once_with(path, wake=False, check_reachable=False)

    async def test_landscape_option_turns_saved_previews_upright(self):
        landscape = False
        cache = library.FrameLibrary(self.hass, self.api, "frame", is_landscape=lambda: landscape)
        photo = Image.new("RGB", (80, 40), "red")
        photo.paste("blue", (40, 0, 80, 40))
        path, wide_path = "/gallerys/default/photo.jpg", "/gallerys/default/wide.jpg"
        # Uploads turn landscape photos clockwise. Files sent unprocessed can stay wide.
        for target, stored in ((path, photo.rotate(-90, expand=True)), (wide_path, photo)):
            output = BytesIO()
            stored.save(output, "JPEG")
            self.api.upload_image.return_value = target
            await cache.async_upload_image(output.getvalue(), target.rsplit("/", 1)[1], "default")
        key = cache.image(path)["preview"]
        with Image.open(BytesIO(await cache.async_get_preview(path))) as preview:
            self.assertEqual(preview.size, (40, 80))

        # Changing the option applies to saved previews.
        landscape = True
        self.assertEqual(cache.image(path)["preview"], key)
        for target in (path, wide_path):
            with self.subTest(path=target), Image.open(BytesIO(await cache.async_get_preview(target))) as preview:
                self.assertEqual(preview.size, (80, 40))
                left, right = preview.getpixel((10, 20)), preview.getpixel((70, 20))
                self.assertGreater(left[0], left[2])
                self.assertGreater(right[2], right[0])
        self.api.get_image_bytes.assert_not_awaited()

    async def test_filename_suffix_overrides_the_landscape_option(self):
        output = BytesIO()
        Image.new("RGB", (40, 80)).save(output, "JPEG")
        for landscape in (False, True):
            cache = library.FrameLibrary(self.hass, self.api, "frame", is_landscape=lambda: landscape)
            for name, rotated in (
                ("photo_L.jpg", True), ("photo_P.jpg", False), ("photo.jpg", landscape), ("XL.jpg", landscape),
            ):
                with self.subTest(name=name, landscape=landscape):
                    path = self.api.upload_image.return_value = f"/gallerys/default/{name}"
                    await cache.async_upload_image(output.getvalue(), name, "default")
                    with Image.open(BytesIO(await cache.async_get_preview(path))) as preview:
                        self.assertEqual(preview.size, (80, 40) if rotated else (40, 80))

    async def test_completed_previews_skip_frame_contact_and_keepalive(self):
        self.cache.galleries = {"travel": {"a.jpg": {"preview": "saved"}}}
        self.assertEqual(await self.cache.async_cache_missing_previews(), 0)
        self.assertEqual(self.api.mock_calls, [])
        self.store.async_save.assert_not_awaited()

    async def test_automatic_library_reads_leave_sleeping_frame_asleep(self):
        path = "/gallerys/default/photo.jpg"
        self.cache.galleries = {"default": {"photo.jpg": {}}}
        self.api.async_is_reachable.return_value = False
        with self.assertRaises(HomeAssistantError) as raised:
            await self.cache.async_refresh(cache_previews=False, wake=False)
        self.assertEqual(raised.exception.translation_key, "asleep")
        await self.cache.async_cache_missing_previews()
        self.assertFalse(await self.cache.async_refresh_preview(path, wake=False))
        self.api.async_ensure_awake.assert_not_awaited()
        self.api.get_galleries.assert_not_awaited()
        self.api.get_image_bytes.assert_not_awaited()

    async def test_batch_delete_removes_only_files_the_frame_deleted(self):
        self.cache.galleries = {"default": {"a.jpg": {}, "b.jpg": {}}}
        self.api.delete_image.side_effect = [True, False]
        self.api.get_gallery_images.return_value = {"data": [{"name": "b.jpg"}], "more": False}
        paths = ["/gallerys/default/a.jpg", "/gallerys/default/b.jpg"]
        result = await self.cache.async_delete_images(paths)
        self.assertEqual(result, {"deleted": paths[:1], "failed": paths[1:]})
        self.api.async_ensure_awake.assert_awaited_once()
        self.assertEqual(self.cache.galleries, {"default": {"b.jpg": {}}})
        self.store.async_save.assert_awaited_once()

    async def test_failed_deletes_only_remove_confirmed_absent_entries(self):
        self.cache.galleries = {"Trip": {"a": {}, "b": {}}}
        self.api.delete_image.return_value = False
        paths = ["/gallerys/Trip/a", "/gallerys/Trip/b"]
        self.api.get_gallery_images.side_effect = [
            {"data": [], "total": 2}, None, {"data": [None]}, {"data": []}, {"data": [{"name": "A"}], "more": False},
        ]
        for _ in range(4):
            self.assertEqual(await self.cache.async_delete_images(paths), {"deleted": [], "failed": paths})
        self.assertEqual(await self.cache.async_delete_images(paths), {"deleted": paths[1:], "failed": paths[:1]})
        self.assertEqual(self.cache.galleries["Trip"], {"a": {}})
        self.assertEqual(self.api.get_gallery_images.await_count, 5)
        self.api.delete_gallery.return_value = False
        self.api.get_galleries.side_effect = [None, []]
        self.assertFalse(await self.cache.async_delete_gallery("Trip"))
        self.assertTrue(await self.cache.async_delete_gallery("Trip"))
        self.assertFalse(self.cache.galleries)

    async def test_gallery_create_recovers_contents_after_lost_reply(self):
        self.api._sanitize_gallery = EinkCanvasApiClient(self.hass, "frame", session=Mock())._sanitize_gallery
        self.api.create_gallery.return_value = False
        self.api.get_galleries.return_value = [{"name": "New_trip"}]
        self.api.get_gallery_images.return_value = {"data": [{"name": "a.jpg"}], "total": 1}
        self.assertTrue(await self.cache.async_create_gallery("New trip"))
        self.assertIn("a.jpg", self.cache.galleries["New_trip"])

    async def test_gallery_creation_deletion_and_preview_cleanup(self):
        self.api._sanitize_gallery = EinkCanvasApiClient(self.hass, "frame", session=Mock())._sanitize_gallery
        self.api.get_galleries.return_value = []
        self.api.create_gallery.side_effect = [False, True]
        self.assertFalse(await self.cache.async_create_gallery("Spring trip"))
        self.assertTrue(await self.cache.async_create_gallery("Spring trip"))
        self.assertEqual(self.cache.galleries, {"Spring_trip": {}})
        self.assertFalse(await self.cache.async_rename_gallery("Missing", "Holiday"))
        self.assertTrue(await self.cache.async_rename_gallery("Spring_trip", "Holiday"))
        self.api.get_galleries.return_value = [{"name": "Spring_trip"}]
        self.api.delete_gallery.side_effect = [False, True]
        self.assertFalse(await self.cache.async_delete_gallery("Spring_trip"))
        self.assertTrue(await self.cache.async_delete_gallery("Spring_trip"))
        self.assertEqual(self.cache.galleries, {})
        self.store.async_remove = AsyncMock()
        directory = self.cache._directory
        directory.mkdir(parents=True)
        (directory / "unused.jpg").write_bytes(b"old")
        await self.cache._async_save()
        self.assertFalse((directory / "unused.jpg").exists())
        await self.cache.async_remove()
        self.assertFalse(directory.exists())

    async def test_invalid_preview_and_gallery_failures_keep_index(self):
        self.cache.galleries = {"Trips": {"a.jpg": {"preview": "missing"}}}
        self.assertIsNone(await self.cache.async_get_preview("/gallerys/Trips/a.jpg"))
        self.assertEqual(self.cache.image("invalid"), {})
        self.assertFalse(await self.cache.async_refresh_preview("/gallerys/Trips/missing.jpg"))
        self.api.get_image_bytes.side_effect = [None, b"invalid"]
        for _ in range(2):
            self.assertFalse(await self.cache.async_refresh_preview("/gallerys/Trips/a.jpg"))
        self.api.get_galleries.side_effect = [None, [{"name": "Trips"}]]
        self.api.get_gallery_images.return_value = None
        for key in ["list_galleries", "read_gallery"]:
            with self.assertRaises(HomeAssistantError) as raised:
                await self.cache.async_refresh()
            self.assertEqual(raised.exception.translation_key, key)
        self.assertIn("a.jpg", self.cache.galleries["Trips"])
