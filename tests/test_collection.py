import asyncio
import base64
from inspect import unwrap
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.components.media_player import MediaPlayerEntityFeature

from custom_components.bloomin8_eink_canvas import RuntimeData, collection, library, panel
from custom_components.bloomin8_eink_canvas.media_player import EinkDisplayMediaPlayer


ENTITY = "image.family"
FIRST = "media-source://media_source/local/family.jpg"
SECOND = "media-source://media_source/local/second.jpg"
CAMERA = "media-source://camera/camera.garden"
CACHE = library.COLLECTION_GALLERY


class CollectionTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.hass = Mock(data={}, async_add_executor_job=AsyncMock(side_effect=lambda fn, *args: fn(*args)))
        self.hass.services.async_call = AsyncMock()
        self.hass.config.path.side_effect = lambda *p: str(self.directory.joinpath(*p))
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.store = self.enterContext(patch.object(library, "Store")).return_value
        self.store.async_save = AsyncMock()
        self.api = AsyncMock()
        self.api._sanitize_gallery = lambda name: name
        self.api.upload_image.side_effect = lambda raw, name, gallery, **kw: f"/gallerys/{gallery}/{name}"
        self.lib = library.FrameLibrary(self.hass, self.api, "frame")
        self.lib.galleries = {"default": {}, "family": {}}
        self.coord = Mock(data={"width": 24, "height": 36}, async_request_refresh=AsyncMock())
        self.coord.cached_playlists.return_value = []
        self.runtime = RuntimeData("frame", self.api, self.coord, self.lib)
        self.entry = Mock(entry_id="frame", options={}, runtime_data=self.runtime)
        self.registry = self.enterContext(patch.object(collection.er, "async_get")).return_value
        self.registry.async_get.return_value = Mock(domain="image", platform="collection_image", config_entry_id="family")
        self.registry.async_get_entity_id.return_value = ENTITY
        self.hass.config_entries.async_loaded_entries.return_value = [Mock(entry_id="family")]
        self.hass.config_entries.async_get_entry.return_value = Mock(options={"media": []}, data={})
        self.listen = self.enterContext(patch.object(collection, "async_track_state_change_event"))
        self.follower = self.runtime.follower = collection.CollectionFollower(self.hass, self.entry, self.lib)
        self.connection = Mock(user=Mock(is_admin=True))
        self.enterContext(patch.object(panel, "_frame", return_value=self.runtime))
        self.browse = self.enterContext(patch.object(collection.media_source, "async_browse_media"))
        self.browse.return_value = Mock(children=[
            Mock(media_class="image", media_content_type="image/jpeg", media_content_id=source)
            for source in (FIRST, SECOND, CAMERA)
        ])
        self.get_image = self.enterContext(patch.object(collection.image, "async_get_image"))
        buf = BytesIO()
        Image.new("RGB", (16, 20), "red").save(buf, "JPEG")
        self.jpeg = buf.getvalue()
        self.get_image.return_value = Mock(content=self.jpeg)
        self.set_photo(FIRST)

    def set_photo(self, source, stamp="1"):
        state = State(ENTITY, stamp, {"current_media_id": source, "friendly_name": "Family"})
        self.hass.states.get.return_value = state
        return state

    async def command(self, operation, **fields):
        msg = panel._ws_collections._ws_schema({
            "id": 1, "type": f"{panel.DOMAIN}/collections", "entry_id": "frame",
            "action": {"operation": operation, **fields},
        })
        await unwrap(panel._ws_collections)(self.hass, self.connection, msg)
        return self.connection.send_result.call_args.args[1]

    async def test_frame_shortcuts_survive_restart_and_entity_rename(self):
        self.assertEqual(await self.command("pin", entity_id=ENTITY), [ENTITY])
        self.assertEqual(await self.command("pin", entity_id=ENTITY), [ENTITY])
        self.store.async_save.assert_awaited_once()
        self.assertIsNone(self.follower.entity_id)
        self.assertFalse(self.api.mock_calls)
        self.browse.assert_not_awaited()
        self.get_image.assert_not_awaited()
        self.listen.assert_not_called()

        saved = self.store.async_save.call_args.args[0]
        self.assertEqual(saved["collection"]["shortcuts"], ["family"])
        restored = library.FrameLibrary(self.hass, self.api, "frame")
        self.store.async_load = AsyncMock(return_value=saved)
        await restored.async_load()
        follower = collection.CollectionFollower(self.hass, self.entry, restored)
        self.registry.async_get_entity_id.return_value = "image.renamed"
        self.assertEqual(follower.shortcuts(), ["image.renamed"])
        self.registry.async_get_entity_id.assert_called_with("image", "collection_image", "family")
        self.registry.async_get_entity_id.return_value = None
        self.assertEqual(follower.shortcuts(), [])

    async def test_remove_shortcut_does_not_stop_playback(self):
        await self.command("pin", entity_id=ENTITY)
        await self.command("follow", entity_id=ENTITY)
        self.api.reset_mock()
        self.assertEqual(await self.command("unpin", entity_id=ENTITY), [])
        self.assertEqual(self.follower.entity_id, ENTITY)
        self.assertEqual(self.lib.collection["entity"], ENTITY)
        self.assertFalse(self.api.mock_calls)

    async def test_shortcut_requires_collection_and_successful_save(self):
        self.store.async_save.side_effect = OSError
        with self.assertRaises(HomeAssistantError):
            await self.command("pin", entity_id=ENTITY)
        self.assertEqual(self.follower.shortcuts(), [])
        self.registry.async_get.return_value = None
        with self.assertRaises(HomeAssistantError):
            await self.command("pin", entity_id="image.other")

    async def test_picker_only_browses_home_assistant_media(self):
        self.assertEqual(await self.command("list"), [ENTITY])
        items = await self.command("browse", entity_id=ENTITY)
        self.assertEqual(items[0], {"id": FIRST, "path": None})
        self.browse.assert_awaited_once_with(self.hass, "media-source://collection_image/family")
        preview = await self.command("preview", entity_id=ENTITY, item=FIRST)
        self.assertTrue(base64.b64decode(preview).startswith(b"\xff\xd8"))
        with patch.object(collection.media_source, "async_get_media_image", return_value=Mock(content=self.jpeg)):
            await self.command("preview", entity_id=ENTITY, item=CAMERA)
        with (
            patch.object(collection.media_source, "async_get_media_image", return_value=None),
            patch.object(collection.media_source, "async_resolve_media"),
            patch.object(collection, "read_resolved_image", return_value=self.jpeg),
        ):
            await self.command("preview", entity_id=ENTITY, item=SECOND)
        self.assertFalse(self.api.mock_calls)
        self.hass.config_entries.async_get_entry.return_value = Mock(
            options={}, data={"media": {"media_content_id": "media-source://photos/"}}
        )
        await self.follower.browse(ENTITY)
        self.browse.assert_awaited_with(self.hass, "media-source://photos/")

    async def test_only_admin_and_browsed_photos(self):
        self.connection.user.is_admin = False
        with self.assertRaises(Unauthorized):
            panel._ws_collections(self.hass, self.connection, {"id": 1})
        with self.assertRaises(HomeAssistantError):
            await self.command("preview", entity_id=ENTITY, item=FIRST)
        self.registry.async_get.return_value = None
        with self.assertRaises(HomeAssistantError):
            await self.command("browse", entity_id=ENTITY)
        self.runtime.follower = None
        with self.assertRaises(HomeAssistantError):
            await self.command("list")

    async def test_follow_once_reuse_and_restore(self):
        await self.command("browse", entity_id=ENTITY)
        await self.command("follow", entity_id=ENTITY, item=FIRST)
        self.hass.services.async_call.assert_awaited_once_with("collection_image", "select_image", {
            "entity_id": ENTITY, "image": {"media_content_id": FIRST, "media_content_type": "image/jpeg"},
        }, blocking=True)
        self.assertEqual(self.api.upload_image.await_count, 1)
        path = next(iter(self.follower.cache))
        self.assertIn("/ha_collection_cache/", path)
        self.assertTrue(self.lib.image(path)["preview"])
        self.assertTrue(self.api.upload_image.await_args.kwargs["show_now"])
        await self.command("preview", entity_id=ENTITY, item=FIRST)
        self.get_image.assert_awaited_once()
        self.set_photo(FIRST, "2")
        await self.follower._update(ENTITY)
        self.api.show_image.assert_not_called()
        self.set_photo(SECOND)
        await asyncio.gather(self.follower._update(ENTITY), self.follower._update(ENTITY))
        self.assertEqual(self.api.upload_image.await_count, 2)
        self.set_photo(FIRST)
        await self.follower._update(ENTITY)
        self.api.show_image.assert_awaited_once_with(path)
        self.assertEqual(list(self.follower.cache)[-1], path)
        self.store.async_load = AsyncMock(return_value=self.store.async_save.await_args.args[0])
        restored = library.FrameLibrary(self.hass, self.api, "frame")
        await restored.async_load()
        other = collection.CollectionFollower(self.hass, self.entry, restored)
        self.assertEqual(other.entity_id, ENTITY)
        self.assertEqual(other.cache, self.follower.cache)
        other.close()
        await self.command("stop")
        self.assertNotIn("entity", self.lib.collection)
        await self.follower._update(ENTITY)
        self.api.show_image.assert_awaited_once()
        with self.assertRaises(HomeAssistantError):
            await self.command("next")

    async def test_camera_changes_and_attribute_only_updates(self):
        old = self.set_photo(CAMERA)
        await self.follower.follow(ENTITY)
        changed = self.listen.call_args.args[-1]
        changed(Mock(data={"old_state": old, "new_state": old}))
        changed(Mock(data={"old_state": old, "new_state": State(ENTITY, "unavailable")}))
        self.entry.async_create_background_task.assert_not_called()
        changed(Mock(data={"old_state": old, "new_state": self.set_photo(CAMERA, "2")}))
        await self.entry.async_create_background_task.call_args.args[1]
        self.assertEqual(self.api.upload_image.await_count, 2)
        self.api.show_image.assert_not_called()
        self.get_image.side_effect = ValueError()
        self.set_photo(CAMERA, "3")
        with self.assertLogs(collection.__name__, level="WARNING"):
            await self.follower._update(ENTITY)
        self.assertTrue(self.follower.error)
        with self.assertRaises(HomeAssistantError):
            await self.command("browse", entity_id=ENTITY)
            await self.command("preview", entity_id=ENTITY, item=CAMERA)

    async def test_controls_change_collection_and_manual_playback_detaches(self):
        await self.follower.follow(ENTITY)
        player = EinkDisplayMediaPlayer(self.coord, self.hass, self.entry, "Frame")
        self.assertTrue(player.supported_features & MediaPlayerEntityFeature.PREVIOUS_TRACK)
        self.assertEqual(player.media_title, "Family")
        self.assertEqual(player.extra_state_attributes["image_collection"], ENTITY)
        await player.async_media_previous_track()
        await player.async_media_next_track()
        await self.command("previous")
        await self.command("next")
        calls = self.hass.services.async_call.await_args_list
        self.assertEqual([c.args[1] for c in calls], ["select_previous", "select_next"] * 2)
        for c in calls:
            self.assertEqual(c.args[2], {"entity_id": ENTITY, "wrap": True})
        await player.async_play_media("image", "/gallerys/family/my.jpg")
        self.assertIsNone(self.follower.entity_id)
        self.assertFalse(player.supported_features & MediaPlayerEntityFeature.PREVIOUS_TRACK)

    async def test_cache_limit_and_protected_files(self):
        self.lib.galleries[CACHE] = {"unrelated.jpg": {}}
        for i in range(50):
            self.lib.galleries[CACHE][str(i)] = {}
            self.follower.cache[f"/gallerys/{CACHE}/{i}"] = str(i)
        self.coord.data["image"] = f"/gallerys/{CACHE}/0"
        self.coord.cached_playlists.return_value = [{"name": "Trip"}]
        self.coord.cached_playlist.return_value = {"list": [{"name": f"/gallerys/{CACHE}/1"}]}
        await self.follower.follow(ENTITY)
        self.api.delete_image.assert_awaited_once_with("2", gallery=CACHE, wake=False)
        self.assertEqual(len(self.follower.cache), 50)
        self.assertIn("unrelated.jpg", self.lib.galleries[CACHE])
        self.lib.galleries[CACHE].pop("3")
        await self.follower._trim(49)
        self.assertEqual(len(self.follower.cache), 49)
        with self.assertRaises(HomeAssistantError):
            await self.follower._trim(0)

    async def test_save_persists_reusable_copy(self):
        await self.follower.browse(ENTITY)
        await self.follower.follow(ENTITY)
        self.api.get_image_bytes.return_value = self.jpeg
        path = await self.command("save", entity_id=ENTITY, item=FIRST, gallery="family")
        self.assertTrue(path.startswith("/gallerys/family/"))
        self.assertFalse(self.api.upload_image.await_args.kwargs["show_now"])
        self.assertEqual(await self.follower.save(ENTITY, FIRST, "family"), path)
        # The frame still displays the cached copy. Retire it on the next upload.
        self.api.delete_image.assert_not_awaited()
        await self.follower.follow(ENTITY)
        self.api.show_image.assert_awaited_once_with(path)
        self.assertEqual(self.api.upload_image.await_count, 2)
        self.set_photo(SECOND)
        await self.follower._update(ENTITY)
        self.api.delete_image.assert_awaited_once()
        with self.assertRaises(HomeAssistantError):
            await self.follower.save(ENTITY, FIRST, CACHE)

    async def test_failures_do_not_start_following(self):
        self.hass.states.get.return_value = None
        with self.assertRaises(HomeAssistantError):
            await self.follower.follow(ENTITY)
        self.set_photo(FIRST)
        self.api.create_gallery.return_value = False
        self.api.get_galleries.return_value = []
        with self.assertRaises(HomeAssistantError):
            await self.follower.follow(ENTITY)
        self.api.create_gallery.return_value = True
        self.api.upload_image.side_effect = None
        self.api.upload_image.return_value = None
        with self.assertRaises(HomeAssistantError):
            await self.follower.follow(ENTITY)
        self.assertIsNone(self.follower.entity_id)

    async def test_temporary_images_stay_out_of_pickers(self):
        await self.follower.follow(ENTITY)
        with patch.object(panel, "_media_player", return_value=None):
            for data in ({}, {"name": CACHE}, {"all_images": True}):
                await unwrap(panel._ws_galleries)(
                    self.hass, self.connection, {"id": 1, "entry_id": "frame", **data}
                )
                result = self.connection.send_result.call_args.args[1]
                if data:
                    self.assertEqual(result, {"images": []})
                else:
                    self.assertEqual([gallery["name"] for gallery in result], ["default", "family"])
        player = EinkDisplayMediaPlayer(self.coord, self.hass, self.entry, "Frame")
        self.browse.return_value = Mock(children=[])
        listing = await player._async_browse_root()
        self.assertNotIn(f"gallery:{CACHE}", [child.media_content_id for child in listing.children])
        self.assertEqual(player._browse_gallery_images(CACHE).children, [])

    async def test_cache_failure_keeps_owned_file(self):
        await self.follower.follow(ENTITY)
        self.api.show_image.return_value = False
        with self.assertRaises(HomeAssistantError):
            await self.follower.follow(ENTITY)
        await self.follower.stop()
        with (
            patch.object(self.lib, "async_delete_images", return_value={"failed": list(self.follower.cache)}),
            self.assertRaises(HomeAssistantError),
        ):
            await self.follower._trim(0)
        self.assertEqual(len(self.follower.cache), 1)

    async def test_saved_copy_keeps_the_orientation_of_the_cached_file(self):
        self.entry.options = {"orientation": "landscape"}
        await self.follower.browse(ENTITY)
        await self.follower.follow(ENTITY)
        self.assertTrue(self.api.upload_image.await_args.args[1].endswith("_L.jpg"))
        self.api.get_image_bytes.return_value = self.jpeg
        self.entry.options = {"orientation": "portrait"}
        self.assertTrue((await self.follower.save(ENTITY, FIRST, "default")).endswith("_L.jpg"))
        with patch.object(self.follower, "_read", return_value=self.jpeg):
            self.assertTrue((await self.follower.save(ENTITY, SECOND, "default")).endswith("_P.jpg"))

    async def test_save_without_displaying(self):
        await self.follower.browse(ENTITY)
        self.api.upload_image.side_effect = None
        self.api.upload_image.return_value = None
        with self.assertRaises(HomeAssistantError):
            await self.follower.save(ENTITY, FIRST, "default")
        self.assertFalse(self.api.upload_image.await_args.kwargs["show_now"])
        self.assertEqual(self.follower.saved, {})
        self.assertFalse(self.follower.cache)
