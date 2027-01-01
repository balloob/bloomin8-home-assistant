import asyncio
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, call, patch

from PIL import Image

from homeassistant.util import dt as dt_util

from custom_components import bloomin8_eink_canvas as integration
from custom_components.bloomin8_eink_canvas import RuntimeData, library
from custom_components.bloomin8_eink_canvas.media_player import EinkDisplayMediaPlayer

SHOWN = "/gallerys/default/MANUAL_COVER_app_P.jpg"
LISTED = "/gallerys/default/86a9a140.jpg"


def _jpeg(color="green", size=(40, 30)):
    output = BytesIO()
    Image.new("RGB", size, color).save(output, "JPEG")
    return output.getvalue()


class ShownPhotoLibraryTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.hass = Mock(
            async_add_executor_job=AsyncMock(side_effect=lambda function, *args: function(*args))
        )
        self.hass.config.path.side_effect = lambda *parts: str(self.directory.joinpath(*parts))
        self.api = AsyncMock()
        self.store = self.enterContext(patch.object(library, "Store")).return_value
        self.store.async_save = AsyncMock()
        self.store.async_load = AsyncMock()
        self.cache = library.FrameLibrary(self.hass, self.api, "frame", on_change=Mock())

    async def _list(self, raw, path=LISTED):
        _, _, gallery, name = path.split("/")
        entry = self.cache.galleries.setdefault(gallery, {})[name] = {"size": len(raw)}
        self.assertTrue(await self.cache._async_cache_preview(path, entry, raw=raw))
        return entry

    def _preview_files(self):
        return {path.stem for path in self.directory.rglob("*.jpg")}

    async def test_unlisted_photo_matches_the_identical_library_photo(self):
        raw = _jpeg()
        listed = await self._list(raw)
        await self._list(raw, "/gallerys/travel/copy.jpg")
        await self._list(_jpeg("blue"), "/gallerys/default/other.jpg")
        self.api.get_image_bytes.return_value = raw
        self.assertTrue(self.cache.shown_photo_pending(SHOWN))

        self.assertTrue(await self.cache.async_match_shown_photo(SHOWN))
        self.api.get_image_bytes.assert_awaited_once_with(SHOWN, wake=False)
        self.api.async_ensure_awake.assert_not_awaited()
        self.assertEqual(self.cache.image(SHOWN)["preview"], listed["preview"])
        self.assertEqual(await self.cache.async_get_preview(SHOWN), await self.cache.async_get_preview(LISTED))
        # Duplicates prefer the gallery the frame reports.
        self.assertEqual(self.cache.library_photo(SHOWN), LISTED)
        self.assertEqual(self.cache.library_photo(LISTED), LISTED)
        self.assertFalse(self.cache.shown_photo_pending(SHOWN))

        saved = self.store.async_save.call_args.args[0]
        self.store.async_save.reset_mock()
        self.assertFalse(await self.cache.async_match_shown_photo(SHOWN))
        self.api.get_image_bytes.assert_awaited_once()
        self.store.async_save.assert_not_awaited()

        self.store.async_load.return_value = saved
        restored = library.FrameLibrary(self.hass, self.api, "frame")
        await restored.async_load()
        self.assertEqual(restored.library_photo(SHOWN), LISTED)

    async def test_unlisted_photo_without_a_twin_keeps_its_own_preview(self):
        await self._list(_jpeg("blue"))
        self.api.get_image_bytes.return_value = _jpeg("red")
        self.assertTrue(await self.cache.async_match_shown_photo(SHOWN))
        key = self.cache.image(SHOWN)["preview"]
        self.assertIsNone(self.cache.library_photo(SHOWN))
        self.assertIn(key, self._preview_files())

        # Saving the library keeps the preview of the photo on screen.
        await self.cache._async_save()
        self.assertIsNotNone(await self.cache.async_get_preview(SHOWN))

        # Once the frame shows a listed photo, the extra preview goes away.
        self.assertTrue(self.cache.shown_photo_pending(LISTED))
        self.assertTrue(await self.cache.async_match_shown_photo(LISTED))
        self.assertIsNone(self.cache.shown)
        self.assertNotIn(key, self._preview_files())
        self.api.get_image_bytes.assert_awaited_once()

    async def test_match_follows_library_changes_without_downloading(self):
        raw = _jpeg()
        self.api.get_image_bytes.return_value = raw
        self.assertTrue(await self.cache.async_match_shown_photo(SHOWN))
        self.assertIsNone(self.cache.library_photo(SHOWN))

        await self._list(raw)
        self.assertTrue(self.cache.shown_photo_pending(SHOWN))
        self.assertTrue(await self.cache.async_match_shown_photo(SHOWN))
        self.assertEqual(self.cache.library_photo(SHOWN), LISTED)
        self.api.get_image_bytes.assert_awaited_once()

        del self.cache.galleries["default"]["86a9a140.jpg"]
        self.assertIsNone(self.cache.library_photo(SHOWN))

    async def test_listed_photo_without_a_preview_downloads_without_waking(self):
        self.cache.galleries["default"] = {"86a9a140.jpg": {"size": 3}}
        self.api.get_image_bytes.return_value = _jpeg()
        self.assertTrue(self.cache.shown_photo_pending(LISTED))
        self.assertTrue(await self.cache.async_match_shown_photo(LISTED))
        self.api.get_image_bytes.assert_awaited_once_with(LISTED, wake=False)
        self.assertTrue(self.cache.image(LISTED).get("preview"))
        self.assertFalse(self.cache.shown_photo_pending(LISTED))

    async def test_asleep_frame_or_invalid_path_leaves_the_library_unchanged(self):
        self.api.get_image_bytes.return_value = None
        self.assertFalse(await self.cache.async_match_shown_photo(SHOWN))
        self.api.get_image_bytes.assert_awaited_once_with(SHOWN, wake=False)
        self.assertEqual(self.cache.image(SHOWN), {})
        for path in (None, "", "/gallerys/../x.jpg", "/other/a/b.jpg", "/gallerys/default"):
            with self.subTest(path=path):
                self.assertFalse(self.cache.shown_photo_pending(path))
                self.assertFalse(await self.cache.async_match_shown_photo(path))
                self.assertIsNone(self.cache.library_photo(path))
        self.api.get_image_bytes.assert_awaited_once()
        self.store.async_save.assert_not_awaited()
        self.api.async_ensure_awake.assert_not_awaited()

    async def test_refresh_repairs_missing_unlisted_preview(self):
        self.api.get_image_bytes.return_value = _jpeg()
        await self.cache.async_match_shown_photo(SHOWN)
        next(self.directory.rglob("*.jpg")).unlink()
        self.api.get_galleries.return_value = []
        coordinator = Mock(data={"image": SHOWN}, last_contact_success=True,
                           async_refresh=AsyncMock(), async_refresh_playlists=AsyncMock())
        runtime = RuntimeData("frame", self.api, coordinator, self.cache)
        await runtime.async_refresh_library()
        self.assertIsNotNone(await self.cache.async_get_preview(SHOWN))
        self.assertEqual(self.api.get_image_bytes.await_count, 2)
        self.api.async_ensure_awake.assert_awaited_once_with()  # The manual refresh itself.

    async def test_failed_wake_survives_restart_until_another_photo_is_confirmed(self):
        self.api.get_image_bytes.return_value = None
        self.api.async_is_reachable.return_value = False
        coordinator = Mock(data={"image": SHOWN}, last_contact_success=True)
        runtime = RuntimeData("frame", self.api, coordinator, self.cache)

        async def failed_wake():
            self.assertEqual(self.store.async_save.call_args.args[0]["preview_wake_path"], SHOWN)
            return False

        self.api.async_ensure_awake.side_effect = failed_wake
        await runtime.async_sync_shown_photo()
        self.store.async_load.return_value = self.store.async_save.call_args.args[0]
        restored = library.FrameLibrary(self.hass, self.api, "frame")
        await restored.async_load()
        runtime = RuntimeData("frame", self.api, coordinator, restored)
        await runtime.async_sync_shown_photo()
        coordinator.data = {"image": LISTED, "playback_estimated": True}
        await runtime.async_sync_shown_photo()
        coordinator.data = {"image": SHOWN}
        await runtime.async_sync_shown_photo()
        self.api.async_ensure_awake.assert_awaited_once_with()
        coordinator.data = {"image": LISTED}
        self.api.get_image_bytes.return_value = _jpeg()
        await runtime.async_sync_shown_photo()
        coordinator.data = {"image": SHOWN}
        self.api.get_image_bytes.return_value = None
        await runtime.async_sync_shown_photo()
        self.assertEqual(self.api.async_ensure_awake.await_count, 2)

    async def test_successful_wake_reads_current_photo_before_downloading(self):
        self.api.async_is_reachable.return_value = False
        self.api.get_image_bytes.side_effect = [None, _jpeg()]
        self.api.async_ensure_awake.return_value = True
        coordinator = Mock(data={"image": SHOWN}, last_contact_success=True)
        coordinator.async_refresh = AsyncMock(side_effect=lambda: setattr(coordinator, "data", {"image": LISTED}))
        runtime = RuntimeData("frame", self.api, coordinator, self.cache)
        await runtime.async_sync_shown_photo()
        self.assertEqual(self.api.get_image_bytes.await_args_list, [call(SHOWN, wake=False), call(LISTED, wake=False)])
        self.api.async_ensure_awake.assert_awaited_once_with()
        self.assertIsNotNone(await self.cache.async_get_preview(LISTED))

    async def test_reachable_frame_with_unreadable_image_does_not_use_wake(self):
        coordinator = Mock(data={"image": SHOWN}, last_contact_success=True)
        self.api.get_image_bytes.return_value = None
        self.api.async_is_reachable.return_value = True
        runtime = RuntimeData("frame", self.api, coordinator, self.cache)
        await runtime.async_sync_shown_photo()
        self.api.async_ensure_awake.assert_not_awaited()
        self.store.async_save.assert_not_awaited()

    async def test_media_player_shows_the_preview_and_names_the_library_copy(self):
        raw = _jpeg()
        await self._list(raw)
        self.api.get_image_bytes.return_value = raw
        await self.cache.async_match_shown_photo(SHOWN)
        entry = Mock()
        entry.runtime_data.library = self.cache
        entry.runtime_data.follower = None
        player = EinkDisplayMediaPlayer(Mock(data={"image": SHOWN, "play_type": 0}), Mock(), entry, "Frame")
        self.assertEqual(player.extra_state_attributes, {"play_type": 0, "library_photo": LISTED})
        self.assertEqual(player.media_image_hash, self.cache.image(LISTED)["preview"])
        self.assertEqual(await player.async_get_media_image(), (await self.cache.async_get_preview(LISTED), "image/jpeg"))

        unknown = EinkDisplayMediaPlayer(Mock(data={"image": "/gallerys/default/new.jpg"}), Mock(), entry, "Frame")
        self.assertNotIn("library_photo", unknown.extra_state_attributes)
        self.assertIsNone(unknown.media_image_hash)


class ShownPhotoRuntimeTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.library = Mock(
            collection={},
            async_match_shown_photo=AsyncMock(return_value=True), async_refresh=AsyncMock(return_value=0),
            async_claim_preview_wake=AsyncMock(return_value=False),
        )
        self.library.shown_photo_pending.return_value = True
        self.coordinator = Mock(
            data={"image": SHOWN}, last_contact_success=True, last_successful_update=dt_util.utcnow(),
            async_refresh=AsyncMock(), async_refresh_playlists=AsyncMock(),
        )
        self.api = AsyncMock(max_idle_seconds=60)
        self.api.async_is_reachable.return_value = True
        self.runtime = RuntimeData("frame", self.api, self.coordinator, library=self.library)

    async def test_library_refresh_reads_the_frame_and_matches_the_photo(self):
        self.assertEqual(await self.runtime.async_refresh_library(), 0)
        self.library.async_refresh.assert_awaited_once_with(wake=True)
        self.coordinator.async_refresh.assert_awaited_once_with()
        self.library.async_match_shown_photo.assert_awaited_once_with(SHOWN)

    async def test_asleep_frame_skips_the_match(self):
        self.coordinator.last_contact_success = False
        await self.runtime.async_sync_shown_photo(read_frame=True)
        self.coordinator.async_refresh.assert_awaited_once_with()
        self.library.async_match_shown_photo.assert_not_awaited()

        self.coordinator.last_contact_success = True
        self.coordinator.data = {"image": SHOWN, "playback_estimated": True}
        await self.runtime.async_sync_shown_photo()
        self.library.async_match_shown_photo.assert_not_awaited()

    def test_pending_needs_a_fresh_read(self):
        self.assertTrue(self.runtime.shown_photo_pending())
        self.library.shown_photo_pending.assert_called_once_with(SHOWN)
        for name, value in (
            ("last_contact_success", False),
            ("last_successful_update", dt_util.utcnow() - timedelta(seconds=90)),
            ("last_successful_update", None),
            ("data", {"image": SHOWN, "playback_estimated": True}),
        ):
            with self.subTest(name=name, value=value):
                original = getattr(self.coordinator, name)
                setattr(self.coordinator, name, value)
                self.assertFalse(self.runtime.shown_photo_pending())
                setattr(self.coordinator, name, original)
        self.library.shown_photo_pending.return_value = False
        self.assertFalse(self.runtime.shown_photo_pending())

    async def test_change_during_download_processes_latest_photo(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def match(_path):
            started.set()
            await release.wait()
            return True

        self.library.async_match_shown_photo.side_effect = match
        task = asyncio.create_task(self.runtime.async_sync_shown_photo())
        await started.wait()
        self.coordinator.data = {"image": LISTED}
        self.assertFalse(self.runtime.shown_photo_pending())
        release.set()
        await task
        self.assertEqual(self.library.async_match_shown_photo.await_args_list, [call(SHOWN), call(LISTED)])

    async def test_frame_read_starts_a_background_match(self):
        hass = Mock(data={})
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        entry = Mock(entry_id="id", data={"host": "frame"}, title="Kitchen")
        tasks = []
        entry.async_create_background_task.side_effect = (
            lambda _hass, coro, name, **_kwargs: tasks.append((name, asyncio.create_task(coro)))
        )
        self.coordinator.async_load_cached_data = AsyncMock()
        with (
            patch.object(integration, "EinkCanvasApiClient", return_value=self.api),
            patch.object(integration, "EinkCanvasDeviceInfoCoordinator", return_value=self.coordinator),
            patch.object(integration.dr, "async_get"),
            patch.object(integration, "FrameLibrary", return_value=self.library) as frame_library,
            patch("custom_components.bloomin8_eink_canvas.panel.async_show_panel"),
        ):
            self.library.async_load = AsyncMock()
            self.assertTrue(await integration.async_setup_entry(hass, entry))
            is_landscape = frame_library.call_args.kwargs["is_landscape"]
            for options, expected in (({}, False), ({"orientation": "portrait"}, False), ({"orientation": "landscape"}, True)):
                entry.options = options
                self.assertIs(is_landscape(), expected)
            listener = self.coordinator.async_add_listener.call_args.args[0]
            tasks.clear()
            listener()
            self.assertEqual([name for name, _task in tasks], ["BLOOMIN8 shown photo"])
            await tasks[0][1]
        self.library.async_match_shown_photo.assert_awaited_once_with(SHOWN)

        self.coordinator.last_contact_success = False
        tasks.clear()
        listener()
        self.assertEqual(tasks, [])
