from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, Mock, call, patch

from homeassistant.exceptions import HomeAssistantError

from http_fixtures import json_response, set_body
from custom_components.bloomin8_eink_canvas import coordinator as module
from custom_components.bloomin8_eink_canvas.api_client import EinkCanvasApiClient


class WakeScheduleTests(IsolatedAsyncioTestCase):
    def _coordinator(self):
        with patch.object(module, "Store", return_value=Mock(async_load=AsyncMock())):
            coord = module.EinkCanvasDeviceInfoCoordinator(
                Mock(), api_client=AsyncMock(), entry=Mock(entry_id="frame")
            )
        coord._api.get_playlist.return_value = None
        coord._api.get_next_pull_wake.return_value = None
        coord._api.async_wake_reason.return_value = None
        return coord

    async def test_unexpected_wake_moves_the_schedule_without_a_read(self):
        coord = self._coordinator()
        coord._playlist_details["All"] = {"list": [{"name": x, "duration": 10800} for x in "aba"]}
        coord.data = info = {
            "screen_model": "EL285TW2", "version": "0.3.4", "play_type": 2,
            "playlist": "All", "image": "a", "next_time": 110800,
        }
        coord.wake_reason = "playlist"
        coord._api.get_device_info.return_value = None
        with patch.object(module.time, "time", return_value=100000) as clock, patch.object(
            module, "async_track_point_in_utc_time"
        ) as track, patch.object(module.dt_util, "utcnow", side_effect=lambda: datetime.fromtimestamp(clock.return_value, UTC)):
            coord._track_playlist(info, index=2)
            clock.return_value = 101200
            coord.async_frame_joined_wifi()
            self.assertEqual((coord._playlist_deadline, coord._playlist_index), (112000, 2))
            self.assertIs(coord.data, info)
            self.assertIsNone(coord.wake_reason)
            self.assertEqual(track.call_args.args[2].timestamp(), 101215)
            clock.return_value = 101215
            await track.call_args.args[1](track.call_args.args[2])
            self.assertEqual(coord.playlist_checks[-1]["result"], "read_failed")
            self.assertEqual((coord._playlist_deadline, coord.data["image"]), (112000, "a"))
            coord._api.async_is_reachable.assert_not_called()
            restored = self._coordinator()
            restored._store.async_load.return_value = coord._cache_contents()
            await restored.async_load_cached_data()
            self.assertEqual(restored._playlist_deadline, 112000)

    async def test_scheduled_wake_leaves_the_running_check_alone(self):
        for source in ("frame", "estimate"):
            with self.subTest(source=source), patch.object(module.time, "time", return_value=1000) as clock, patch.object(
                module, "async_track_point_in_utc_time"
            ) as track:
                coord = self._coordinator()
                coord._playlist_details["All"] = {"list": [{"name": x, "duration": 600} for x in "ab"]}
                coord.data = info = {
                    "screen_model": "EL285TW2", "version": "0.3.4", "play_type": 2, "playlist": "All", "image": "a",
                    "next_time": 1600 if source == "frame" else 0,
                }
                coord._track_playlist(info)
                clock.return_value = 1600
                if source == "estimate":
                    coord._advance_playlist_clock(datetime.fromtimestamp(1600, UTC))
                clock.return_value = 1613
                calls, deadline = track.call_count, coord._playlist_deadline
                coord.async_frame_joined_wifi()
                self.assertEqual((track.call_count, coord._playlist_deadline), (calls, deadline))

    async def test_wake_with_a_single_photo_reads_the_frame_and_reason(self):
        coord = self._coordinator()
        coord.async_frame_joined_wifi()
        coord.data = {"play_type": 0, "image": "a"}
        coord._api.get_device_info.return_value = {"play_type": 0, "image": "b"}
        coord._api.async_wake_reason.return_value = "external"
        with patch.object(module, "async_track_point_in_utc_time") as track:
            coord.async_frame_joined_wifi()
            track.return_value.assert_not_called()
            coord.async_frame_joined_wifi()
            track.return_value.assert_called_once()
            await track.call_args.args[1](track.call_args.args[2])
        self.assertEqual((coord.data["image"], coord.wake_reason), ("b", "external"))
        check = coord.playlist_checks[-1]
        self.assertEqual((check["source"], check["photo_changed"], check["wake_reason"]), ("dhcp", True, "external"))

    async def test_home_assistant_wake_keeps_its_reason_when_it_starts_a_playlist(self):
        coord = self._coordinator()
        coord.data = {"play_type": 0, "image": "a"}
        coord._playlist_details["All"] = {"list": [{"name": "b", "duration": 600}]}
        started = {
            "screen_model": "EL285TW2", "version": "0.3.4", "play_type": 2, "playlist": "All", "image": "b",
        }
        coord._api.get_device_info.return_value = started

        async def wake_and_show(name):
            coord.async_frame_joined_wifi()
            coord.async_frame_woke()
            return True

        coord._api.show_playlist.side_effect = wake_and_show
        with patch.object(module, "async_track_point_in_utc_time"):
            self.assertTrue(await coord.async_start_playlist("All"))
        self.assertIsNone(coord._cancel_playlist_check)
        self.assertEqual((coord.data["image"], coord.wake_reason), ("b", "home_assistant"))

    async def test_wake_reason_comes_from_the_latest_recent_log_entry(self):
        api = object.__new__(EinkCanvasApiClient)
        api._host = "frame.local"
        api._session = MagicMock()
        api._last_ble_wake_attempt = -1000.0
        now = datetime(2027, 1, 2, 1, 58, 15, tzinfo=UTC)
        line = "[2027-01-02T01:%s][INFO][SYS] event=wake reason=%s battery_pct=7\n"
        with patch("custom_components.bloomin8_eink_canvas.api_client.dt_util.utcnow", return_value=now):
            for text, status, expected in [
                (line % ("10:00Z", "USER") + line % ("58:04Z", "PLAYTICK"), 200, "playlist"),
                (line % ("58:04Z", "USER"), 200, "external"),
                (line % ("10:00Z", "USER"), 200, None),
                (line % ("58:04Z", "NEW"), 200, None),
                ("", 200, None),
                ("", 404, None),
            ]:
                with self.subTest(text=text, status=status):
                    response = api._session.get.return_value.__aenter__.return_value
                    response.status = status
                    set_body(response, text.encode())
                    self.assertEqual(await api.async_wake_reason(), expected)
            self.assertIn("/log/2027-01-02.log", api._session.get.call_args.args[0])
            set_body(response, (line % ("58:04Z", "USER")).encode())
            response.status = 200
            api._last_ble_wake_attempt = module.time.monotonic()
            self.assertEqual(await api.async_wake_reason(), "home_assistant")
            api._session.get.side_effect = TimeoutError
            self.assertIsNone(await api.async_wake_reason())

    async def test_play_from_photo_checks_position_and_publishes_frame_status(self):
        coord = self._coordinator()
        a, b = "/gallerys/default/a.jpg", "/gallerys/default/b.jpg"
        coord._api.get_playlist.return_value = {"list": [{"name": path} for path in (a, b, a)]}
        info = {"image": a, "playlist": "All", "play_type": 2}
        coord._api.get_device_info.return_value = info
        with patch.object(coord, "async_set_updated_data") as publish:
            await coord.async_play_from_photo("All", 2, a)
            publish.assert_called_once_with(info)
        self.assertEqual(coord._api.method_calls, [
            call.get_playlist("All", wake=True), call.show_playlist("All"), call.show_next(),
            call.show_next(), call.get_device_info(wake=False),
        ])
        with self.assertRaises(module.HomeAssistantError) as raised:
            await coord.async_play_from_photo("All", 1, a)
        self.assertEqual(raised.exception.translation_key, "playlist_changed")
        coord._api.show_playlist.assert_awaited_once()

    async def test_native_playlist_uses_image_and_keeps_saved_order_after_upgrade(self):
        coord = self._coordinator()
        name = "Family trip"
        info = {
            "screen_model": "EL285TW2", "version": "0.3.4", "play_type": 2,
            "playlist": name, "image": "b", "next_time": 1045,
        }
        coord._api.get_playlists.return_value = []
        coord._api.get_device_info.return_value = info
        coord._playlist_to_reload = name
        coord.async_set_updated_data(info)
        self.assertIsNone(coord._playlist_to_reload)
        playlist = {"name": name, "list": [{"name": path, "duration": 60} for path in "abc"]}
        with patch.object(module.time, "time", return_value=1000), patch.object(module, "async_track_point_in_utc_time"):
            self.assertTrue(await coord.async_save_playlist(playlist, original_name=None))
            await coord.async_play_from_photo(name, 1, "b")
            self.assertEqual(coord._playlist_deadline, 1045)
            coord._api.show_playlist.assert_awaited_once_with(name, image="b")
            coord._api.show_next.assert_not_awaited()
            edited = dict(playlist, list=list(reversed(playlist["list"])))
            self.assertTrue(await coord.async_save_playlist(edited, original_name=name))
            self.assertIsNone(coord._playlist_to_reload)
            coord._api.get_device_info.return_value = {**info, "image": "a", "next_time": 1080}
            await coord.async_next_photo()
            self.assertEqual(coord._playlist_deadline, 1080)
            coord._api.get_device_info.assert_awaited_with(wake=False)
            coord._api.show_playlist.assert_awaited_once()
            coord._api.show_next.assert_awaited_once()
            self.assertEqual(coord.data["image"], "a")

    async def test_reported_change_survives_restart_and_reads_actual_photo(self):
        coord = self._coordinator()
        info = {
            "screen_model": "EL285TW2", "version": "0.3.4", "play_type": 2,
            "playlist": "All", "image": "a", "next_time": 100600,
        }
        coord.data = info
        coord._playlist_details["All"] = {"list": [{"name": x, "duration": 3600} for x in "abc"]}
        coord._api.get_device_info.return_value = info
        with patch.object(module.time, "time", return_value=100000) as clock, patch.object(
            module, "async_track_point_in_utc_time"
        ) as track:
            await coord.async_start_playlist("All")
            coord._api.get_device_info.assert_awaited_once_with(wake=False)
            self.assertEqual(track.call_count, 1)
            self.assertEqual(track.call_args.args[2].timestamp(), 100605)
            restored = self._coordinator()
            restored._store.async_load.return_value = coord._cache_contents()
            restored.sync_library_if_online = AsyncMock()
            clock.return_value = 100601
            await restored.async_load_cached_data()
            self.assertEqual(restored.data["image"], "a")
            self.assertEqual(track.call_args.args[2].timestamp(), 100605)
            clock.return_value = 100605

            def advance(seconds):
                clock.return_value += seconds

            restored._api.async_is_reachable.side_effect = lambda **kwargs: clock.return_value >= 100652
            restored._api.get_device_info.return_value = {**info, "image": "c", "next_time": 101200}
            with patch.object(module.asyncio, "sleep", side_effect=advance) as sleep:
                await track.call_args.args[1](track.call_args.args[2])
                self.assertEqual(sleep.await_args_list, [call(3)] * 16 + [call(15)])
            self.assertEqual(restored.playlist_checks[-1]["checked"], 100668)
            self.assertEqual(restored.data["image"], "c")
            self.assertNotIn("playback_estimated", restored.data)
            self.assertEqual(track.call_args.args[2].timestamp(), 101205)
            self.assertEqual(restored.playlist_checks[-1]["result"], "confirmed")
            clock.return_value = 101205
            restored._api.get_device_info.return_value = {**info, "next_time": 101800}
            with patch.object(module.asyncio, "sleep", side_effect=advance):
                await track.call_args.args[1](track.call_args.args[2])
            restored.sync_library_if_online.assert_awaited_once()
            self.assertEqual(restored._api.get_device_info.await_args_list, [call(wake=False)] * 2)
            restored._api.async_ensure_awake.assert_not_called()
            restored._api.show_next.assert_not_called()

    async def test_missed_change_only_estimates_and_logs_until_wifi_returns(self):
        for online, result in ((False, "offline"), (True, "read_failed")):
            with self.subTest(online=online), patch.object(module.time, "time", return_value=1000) as clock, patch.object(
                module, "async_track_point_in_utc_time"
            ) as track:
                coord = self._coordinator()
                coord._playlist_details["All"] = {"list": [{"name": x, "duration": 600} for x in "abc"]}
                info = {
                    "screen_model": "EL285TW2", "version": "0.3.4", "play_type": 2,
                    "playlist": "All", "image": "a", "next_time": 1300,
                }
                coord.data = info
                coord._track_playlist(info)
                coord._api.async_is_reachable.return_value = online
                coord._api.get_device_info.return_value = None
                clock.return_value = 1305

                def advance(seconds):
                    clock.return_value += seconds

                with self.assertLogs(module._LOGGER, level="DEBUG") as logs, patch.object(
                    module.asyncio, "sleep", side_effect=advance
                ):
                    await track.call_args.args[1](track.call_args.args[2])
                self.assertEqual(coord.playlist_checks[-1]["checked"], 1320 if online else 1390)
                self.assertIn(result, str(logs.output))
                self.assertEqual(coord.playlist_checks[-1]["result"], result)
                self.assertEqual(coord.data["image"], "b")
                self.assertTrue(coord.data["playback_estimated"])
                self.assertFalse(coord.last_contact_success)
                self.assertEqual(track.call_args.args[2].timestamp(), 1900)
                coord._api.async_ensure_awake.assert_not_called()
                if online:
                    coord._api.get_device_info.assert_awaited_once_with(wake=False)
                else:
                    coord._api.get_device_info.assert_not_called()
                    self.assertEqual(coord._api.async_is_reachable.await_count, 29)
                    coord._api.async_is_reachable.assert_awaited_with(timeout_seconds=1)
                restored = self._coordinator()
                restored._store.async_load.return_value = coord._cache_contents()
                await restored.async_load_cached_data()
                self.assertEqual(restored.playlist_checks, coord.playlist_checks)
                clock.return_value = 1900
                awaitable = track.call_args.args[1](track.call_args.args[2])
                self.assertIsNone(awaitable)
                clock.return_value = 1905
                restored._api.get_device_info.return_value = {**info, "next_time": 2500}
                with patch.object(module.asyncio, "sleep", side_effect=advance):
                    await track.call_args.args[1](track.call_args.args[2])
                self.assertEqual(restored.playlist_checks[-1]["source"], "estimate")
                self.assertEqual(restored.data["image"], "a")
                self.assertEqual(track.call_args.args[2].timestamp(), 2505)

    async def test_restart_during_probe_window_uses_remaining_time(self):
        coord = self._coordinator()
        coord._store.async_load.return_value = {
            "screen_model": "EL285TW2", "version": "0.3.4", "play_type": 2,
            "playlist": "All", "image": "a", "next_time": 1000,
        }
        coord._api.async_is_reachable.return_value = False
        with patch.object(module.time, "time", return_value=1089) as clock, patch.object(
            module, "async_track_point_in_utc_time"
        ) as track:
            await coord.async_load_cached_data()
            with patch.object(module.asyncio, "sleep", side_effect=lambda _: setattr(clock, "return_value", 1090)):
                await track.call_args.args[1](datetime.fromtimestamp(1089, UTC))
        coord._api.async_is_reachable.assert_awaited_once_with(timeout_seconds=1)
        self.assertEqual(coord.playlist_checks[-1]["checked"], 1090)

    async def test_playlist_probes_stop_when_user_changes_photo(self):
        for online, delay in ((False, 3), (True, 15)):
            with self.subTest(online=online):
                coord = self._coordinator()
                coord.data = {"play_type": 2, "playlist": "All", "image": "a"}
                coord._api.async_is_reachable.return_value = online

                async def change_photo(seconds):
                    self.assertEqual(seconds, delay)
                    self.assertFalse(coord._playlist_lock.locked())
                    coord.async_set_updated_data({"play_type": 0, "image": "other"})

                with patch.object(module.time, "time", return_value=1005), patch.object(
                    module, "async_track_point_in_utc_time"
                ) as track, patch.object(module.asyncio, "sleep", side_effect=change_photo):
                    coord._schedule_playlist_check(datetime.fromtimestamp(1000, UTC), source="estimate")
                    await track.call_args.args[1](track.call_args.args[2])
                coord._api.async_is_reachable.assert_awaited_once()
                coord._api.get_device_info.assert_not_called()
                self.assertEqual(coord.data["image"], "other")
                self.assertEqual(coord.playlist_checks, [])

    async def test_direct_playlist_start_is_model_specific_and_handles_repeated_photos(self):
        for screen, version, path, direct in [
            ("EL285TW2", "0.3.10", "b", True),
            ("EL285TW2", "0.3.4", "a", False),
            ("EL285TW2", "0.3.1", "b", False),
            ("EL285TW2", "unknown", "b", False),
            ("EL100UF1", "1.2.40", "b", False),
        ]:
            with self.subTest(screen=screen, version=version, path=path):
                coord = self._coordinator()
                info = {"screen_model": screen, "version": version, "playlist": "All", "play_type": 2, "image": path}
                coord.async_set_updated_data(info)
                coord._playlist_details["All"] = {"list": [{"name": "a"}, {"name": path}]}
                coord._api.get_device_info.return_value = info
                await coord.async_play_from_photo("All", 1, path)
                self.assertEqual(coord._api.show_next.await_count, 0 if direct else 1)

    async def test_play_from_photo_reports_where_playback_stopped(self):
        paths = ["/gallerys/default/a.jpg", "/gallerys/default/b.jpg", "/gallerys/default/c.jpg"]
        info = {"image": paths[0], "playlist": "All", "play_type": 2}
        for accepted, count, error in [
            (False, 1, "play_position"),
            (True, 2, "confirm_position"),
        ]:
            with self.subTest(accepted=accepted):
                coord = self._coordinator()
                coord._api.get_playlist.return_value = {"list": [{"name": path} for path in paths]}
                coord._api.show_next.return_value = accepted
                coord._api.get_device_info.return_value = info
                with (
                    patch.object(coord, "async_set_updated_data") as publish,
                    self.assertRaises(module.HomeAssistantError) as raised,
                ):
                    await coord.async_play_from_photo("All", 2, paths[2])
                self.assertEqual(raised.exception.translation_key, error)
                self.assertEqual(raised.exception.translation_placeholders, {"position": str(count + 1)})
                self.assertEqual(coord._api.show_next.await_count, count)
                coord._api.get_device_info.assert_awaited_once_with(wake=False)
                publish.assert_called_once_with(info)

    async def test_known_playlist_commands_and_elapsed_time_use_only_cached_items(self):
        coord = self._coordinator()
        coord._playlist_details["All"] = {"list": [
            {"name": "a", "duration": 10}, {"name": "b", "duration": 20}, {"name": "a", "duration": 30},
        ]}
        with patch.object(module.time, "time", return_value=1000) as clock, patch.object(module, "async_track_point_in_utc_time"):
            await coord.async_start_playlist("All")
            self.assertEqual(coord.data["image"], "a")
            await coord.async_next_photo()
            self.assertEqual(coord.data["image"], "b")
            contact = coord.last_successful_update
            clock.return_value = 1020
            coord._advance_playlist_clock(datetime.fromtimestamp(1020, UTC))
            self.assertEqual(coord.data["image"], "a")
            self.assertTrue(coord.data["playback_estimated"])
            self.assertEqual(coord.last_successful_update, contact)
            self.assertEqual(coord._playlist_deadline, 1050)
            restored = self._coordinator()
            restored._store.async_load.return_value = coord._cache_contents()
            clock.return_value = 1000 + 24 * 60 * 60 + 55
            await restored.async_load_cached_data()
            self.assertEqual((restored.data["image"], restored._playlist_index), ("a", 0))
            self.assertEqual(restored._playlist_deadline, 1000 + 24 * 60 * 60 + 60)
            restored._api.get_device_info.assert_not_called()
        self.assertEqual(coord._api.method_calls, [call.show_playlist("All"), call.show_next()])

    async def test_next_reloads_saved_order_once_after_restart(self):
        coord = self._coordinator()
        info = {"play_type": 2, "playlist": "All", "image": "a"}
        coord.data = info

        def playlist(order):
            return {"name": "All", "list": [{"name": path, "duration": 10800} for path in order]}

        coord._playlist_details["All"] = playlist("acb")
        await coord.async_save_playlist(playlist("abc"), original_name="All")
        coord._api.show_playlist.assert_not_awaited()

        restored = self._coordinator()
        restored._store.async_load.return_value = coord._cache_contents()
        await restored.async_load_cached_data()
        self.assertIsNone(restored._cancel_advance)
        restored._api.get_device_info.side_effect = [None, info, {**info, "image": "b"}]
        self.assertFalse(await restored.async_next_photo())
        with patch.object(module, "async_track_point_in_utc_time"):
            self.assertTrue(await restored.async_next_photo())
            self.assertEqual(restored.data["image"], "b")
            self.assertTrue(await restored.async_next_photo())
            self.assertEqual(restored.data["image"], "c")
        self.assertEqual(restored._api.method_calls, [
            call.get_device_info(wake=True), call.get_device_info(wake=True),
            call.show_playlist("All"), call.show_next(), call.get_device_info(wake=False), call.show_next(),
        ])

    async def test_edited_playlist_next_uses_frame_photo_and_wraps_or_restarts(self):
        for displayed, target, advances in (("b", "c", 2), ("c", "a", 0), ("removed", "a", 0)):
            with self.subTest(displayed=displayed):
                coord = self._coordinator()
                info = {"play_type": 2, "playlist": "All", "image": "a"}
                coord.data = info
                coord._playlist_to_reload = "All"
                coord._api.get_playlist.return_value = {"list": [{"name": path} for path in "abc"]}
                coord._api.get_device_info.side_effect = [{**info, "image": displayed}, {**info, "image": target}]
                self.assertTrue(await coord.async_next_photo())
                self.assertEqual(coord.data["image"], target)
                self.assertEqual(coord._api.show_next.await_count, advances)
                coord._api.get_playlist.assert_awaited_once_with("All", wake=False)

    async def test_edited_playlist_retries_after_frame_rejects_restart(self):
        coord = self._coordinator()
        coord.data = {"play_type": 2, "playlist": "All", "image": "b"}
        coord._api.get_device_info.return_value = coord.data
        coord._playlist_to_reload = "All"
        coord._api.get_playlist.return_value = {"list": [{"name": "a"}, {"name": "b"}]}
        coord._api.show_playlist.return_value = False
        with self.assertRaises(HomeAssistantError) as raised:
            await coord.async_next_photo()
        self.assertEqual(raised.exception.translation_key, "play_position")
        self.assertEqual(coord._cache_contents()["_playlist_to_reload"], "All")
        coord._api.show_next.assert_not_awaited()

    async def test_edited_playlist_next_respects_explicit_play_and_frame_mode(self):
        coord = self._coordinator()
        coord.data = {"play_type": 2, "playlist": "All", "image": "a"}
        coord._playlist_details["All"] = {"name": "All", "list": [{"name": "a"}]}
        await coord.async_put_playlist(coord._playlist_details["All"])
        self.assertIsNone(coord._playlist_to_reload)
        await coord.async_put_playlist({"name": "All", "list": [{"name": "b"}, {"name": "a"}]})
        self.assertEqual(coord._playlist_to_reload, "All")
        self.assertTrue(await coord.async_start_playlist("All"))
        self.assertIsNone(coord._playlist_to_reload)
        await coord.async_put_playlist({"name": "All", "list": [{"name": "a"}]})
        current = {"play_type": 1, "image": "gallery-photo"}
        coord._api.get_device_info.return_value = current
        self.assertTrue(await coord.async_next_photo())
        self.assertIsNone(coord._playlist_to_reload)
        coord._api.show_playlist.assert_awaited_once_with("All")
        coord._api.show_next.assert_awaited_once()

    async def test_playlist_wake_restarts_interval_and_checks_actual_photo(self):
        coord = self._coordinator()
        coord.async_frame_woke()
        coord._playlist_details["All"] = {"list": [{"name": x, "duration": 10800} for x in "abc"]}
        with patch.object(module.time, "time", return_value=1000) as clock, patch.object(module, "async_track_point_in_utc_time") as track:
            await coord.async_start_playlist("All")
            clock.return_value = 10000
            coord.async_frame_woke()
            self.assertEqual(coord._cache_contents()["_playlist_deadline"], 20800)
            self.assertFalse(coord._deadline_known)
            coord._api.get_device_info.return_value = {"play_type": 2, "playlist": "All", "image": "a"}
            with patch.object(module.asyncio, "sleep") as sleep:
                await track.call_args.args[1](datetime.now(UTC))
                sleep.assert_not_awaited()
            self.assertEqual(coord._playlist_deadline, 20800)

            clock.return_value = 20800
            coord._advance_playlist_clock(datetime.fromtimestamp(20800, UTC))
            self.assertEqual(coord.data["image"], "b")
            self.assertTrue(coord.data["playback_estimated"])
            check = track.call_args.args[1]
            self.assertEqual(track.call_args.args[2].timestamp(), 20805)
            clock.return_value = 20805
            coord._api.get_device_info.return_value = {"play_type": 2, "playlist": "All", "image": "c"}
            with patch.object(module.asyncio, "sleep") as sleep:
                await check(datetime.fromtimestamp(20805, UTC))
                sleep.assert_awaited_once_with(15)
            self.assertEqual(coord.data["image"], "c")
            self.assertNotIn("playback_estimated", coord.data)
            self.assertEqual(coord._playlist_deadline, 31605)
            self.assertEqual(coord._api.get_device_info.await_args_list, [call(wake=False)] * 2)

    async def test_playlist_check_keeps_estimate_offline_and_discards_stale_reply(self):
        coord = self._coordinator()
        coord._playlist_details["All"] = {"list": [{"name": x, "duration": 600} for x in "ab"]}
        with patch.object(module.time, "time", return_value=1000) as clock, patch.object(module, "async_track_point_in_utc_time") as track:
            await coord.async_start_playlist("All")
            contact = coord.last_successful_update
            clock.return_value = 1600
            coord._advance_playlist_clock(datetime.fromtimestamp(1600, UTC))
            coord._api.get_device_info.return_value = None
            check = track.call_args.args[1]
            async with coord._playlist_lock:
                await check(datetime.now(UTC))
            coord._api.get_device_info.assert_not_awaited()
            with patch.object(module.asyncio, "sleep"):
                await check(datetime.now(UTC))
            self.assertEqual(coord.data["image"], "b")
            self.assertTrue(coord.data["playback_estimated"])
            self.assertEqual(coord.last_successful_update, contact)

            async def stop_playback(**kwargs):
                coord.async_set_updated_data({"play_type": 0, "image": "other"})
                return {"play_type": 2, "playlist": "All", "image": "a"}

            coord._api.get_device_info.side_effect = stop_playback
            coord.async_frame_woke()
            await track.call_args.args[1](datetime.now(UTC))
            self.assertEqual(coord.data["image"], "other")

    async def test_legacy_cache_starts_full_interval_then_reconciles_frame_report(self):
        coord = self._coordinator()
        items = [{"name": "a", "duration": 20}, {"name": "b", "duration": 30}]
        coord._store.async_load.return_value = {
            "play_type": 2, "playlist": "All", "image": "b", "next_time": 0,
            "_playlist_cache": {"details": {"All": {"list": items}}, "updated_at": 900},
        }
        with patch.object(module.time, "time", return_value=1000) as clock, patch.object(module, "async_track_point_in_utc_time"):
            await coord.async_load_cached_data()
            self.assertEqual(coord._playlist_deadline, 1030)
            clock.return_value = 1005
            coord._api.get_device_info.return_value = {"play_type": 2, "playlist": "All", "image": "b"}
            await coord.async_refresh_frame()
            self.assertEqual(coord._playlist_deadline, 1030)
            clock.return_value = 1030
            coord._advance_playlist_clock(datetime.fromtimestamp(1030, UTC))
            self.assertEqual(coord.data["image"], "a")
            coord._api.get_device_info.return_value = {"play_type": 2, "playlist": "All", "image": "b", "next_time": 1040}
            await coord.async_refresh_frame()
            self.assertEqual(coord.data["image"], "b")
            self.assertNotIn("playback_estimated", coord.data)
            self.assertEqual(coord._playlist_deadline, 1040)
            coord._api.get_device_info.return_value = {"play_type": 0, "image": "c"}
            await coord.async_refresh_frame()
            self.assertEqual(coord._playlist_deadline, 0)
            self.assertIsNone(coord._cancel_advance)

    async def test_daily_playlist_uses_frame_offset_and_wraps_at_midnight(self):
        coord = self._coordinator()
        items = [{"name": "morning", "time": "09:00:00"}, {"name": "night", "time": "23:00:00"}]
        coord._playlist_details["Day"] = {"type": "time", "time_offset": 3600, "list": items}
        coord._api.get_device_info.return_value = {"play_type": 2, "playlist": "Day", "image": "night"}
        with patch.object(module.time, "time", return_value=6 * 3600) as clock, patch.object(module, "async_track_point_in_utc_time"):
            await coord.async_refresh_frame()
            self.assertEqual(coord._playlist_deadline, 8 * 3600)
            clock.return_value = 8 * 3600
            coord._advance_playlist_clock(datetime.fromtimestamp(8 * 3600, UTC))
            self.assertEqual(coord.data["image"], "morning")
            self.assertEqual(coord._playlist_deadline, 22 * 3600)
            clock.return_value = 22 * 3600
            coord._advance_playlist_clock(datetime.fromtimestamp(22 * 3600, UTC))
            self.assertEqual(coord.data["image"], "night")
            self.assertEqual(coord._playlist_deadline, 32 * 3600)
            await coord.async_shutdown()
            self.assertIsNone(coord._cancel_advance)
            self.assertEqual(coord._cache_contents()["_playlist_deadline"], 32 * 3600)

    async def test_next_with_unknown_position_only_reads_device_info(self):
        coord = self._coordinator()
        coord.data = {"play_type": 2, "playlist": "All", "image": "a"}
        info = {**coord.data, "image": "b"}
        coord._api.get_device_info.return_value = info
        await coord.async_next_photo()
        self.assertEqual(coord.data, info)
        self.assertEqual(coord._api.method_calls, [call.show_next(), call.get_device_info(wake=False)])

    async def test_schedule_only_uses_enabled_pull_time(self):
        api = object.__new__(EinkCanvasApiClient)
        api._host = "frame.local"
        api._session = MagicMock()
        for settings, expected in [
            ({"upstream_on": True, "next_cron_time": 1800000000}, 1800000000),
            ({"upstream_on": False, "next_cron_time": 1800000000}, 0),
            ({"upstream_on": True, "next_cron_time": 0}, 0),
            ({"next_time": 1800000000}, None),
        ]:
            api._session.get.return_value.__aenter__.return_value = json_response(settings)
            self.assertEqual(await api.get_next_pull_wake(), expected)
        api._session.get.assert_called_with("http://frame.local/upstream/pull_settings", allow_redirects=False, auto_decompress=False)

    async def test_schedule_replacement_and_sleeping_frame(self):
        coord = self._coordinator()
        coord._api.get_playlists.return_value = []
        coord.async_refresh = AsyncMock(side_effect=coord._async_update_data)
        coord.data = {"battery": 28}
        future = int(datetime.now(UTC).timestamp()) + 3600
        coord._api.get_device_info.return_value = coord.data
        coord._api.get_next_pull_wake.return_value = future
        with patch.object(module, "async_track_point_in_utc_time") as timer:
            await coord._async_update_data()
            await coord._async_update_data()
            timer.assert_called_once()
            self.assertEqual(timer.call_args.args[2].timestamp(), future + 5)
            coord._schedule_wake(future + 60)
            timer.return_value.assert_called_once_with()
            coord._api.get_device_info.return_value = None
            await timer.call_args.args[1](datetime.now(UTC))
            coord._api.get_device_info.assert_awaited_with(wake=False)
            self.assertEqual(coord.data, {"battery": 28})
            self.assertFalse(coord.last_contact_success)
            self.assertEqual(timer.call_count, 2)

    async def test_playlist_cache_refreshes_without_waking_and_survives_restart(self):
        coord = self._coordinator()
        api = coord._api
        summaries = [{"name": "Travel", "time": 123}]
        playlist = {"name": "Travel", "type": "duration", "list": []}
        api.get_playlists.return_value = summaries
        api.get_playlist.return_value = playlist
        api.get_device_info.return_value = {"battery": 28}

        coord.data = await coord._async_update_data()
        self.assertEqual(await coord.async_list_playlists(use_cache=True), summaries)
        api.get_playlists.assert_awaited_once_with(wake=False)
        self.assertEqual(await coord.async_get_playlist("Travel", use_cache=True), playlist)
        await coord._async_update_data()
        api.get_playlists.assert_awaited_once()

        coord._playlists_updated_at -= 24 * 60 * 60
        coord._playlists_last_attempt -= 24 * 60 * 60
        api.get_playlists.return_value = None
        await coord._async_update_data()
        self.assertEqual(await coord.async_list_playlists(use_cache=True), summaries)
        self.assertEqual(await coord.async_get_playlist("Travel", use_cache=True), playlist)
        api.get_playlist.assert_awaited_once()

        restored = self._coordinator()
        restored._store.async_load.return_value = coord._cache_contents()
        await restored.async_load_cached_data()
        self.assertEqual(restored.data, {"battery": 28})
        self.assertEqual(await restored.async_list_playlists(use_cache=True), summaries)
        self.assertEqual(await restored.async_get_playlist("Travel", use_cache=True), playlist)
        restored._api.get_playlists.assert_not_awaited()
        restored._api.get_playlist.assert_not_awaited()

        await coord._async_update_data()
        self.assertEqual(api.get_playlists.await_count, 2)
        self.assertEqual(restored._playlists_last_attempt, coord._playlists_last_attempt)
        coord._playlists_last_attempt -= 24 * 60 * 60
        api.get_playlists.return_value = [{"name": "Travel", "time": 124}]
        updated = {**playlist, "list": [{"name": "/gallerys/travel/photo.jpg", "duration": 10800}]}
        api.get_playlist.return_value = updated
        await coord._async_update_data()
        self.assertTrue(coord.playlists_cached)
        self.assertEqual(coord.cached_playlist("Travel"), updated)
        api.get_playlist.assert_awaited_with("Travel", wake=False)

        coord._playlists_updated_at -= 24 * 60 * 60
        coord._playlists_last_attempt -= 24 * 60 * 60
        api.get_playlists.return_value = []
        await coord._async_update_data()
        self.assertEqual(await coord.async_list_playlists(use_cache=True), [])

    async def test_playlist_writes_update_cached_items_on_success(self):
        coord = self._coordinator()
        api = coord._api
        api.get_playlists.return_value = []
        api.put_playlist.return_value = True
        api.delete_playlist.side_effect = [False, True]
        playlist = {"name": "Travel", "type": "duration", "list": []}

        self.assertEqual(await coord.async_list_playlists(use_cache=True), [])
        self.assertTrue(await coord.async_put_playlist(playlist))
        self.assertEqual(await coord.async_get_playlist("Travel", use_cache=True), playlist)
        api.get_playlists.return_value = [{"name": "Travel"}]
        with self.assertRaises(HomeAssistantError) as error:
            await coord.async_delete_playlist("Travel")
        self.assertEqual(error.exception.translation_key, "playlist_still_listed")
        self.assertEqual(await coord.async_list_playlists(use_cache=True), [{"name": "Travel"}])
        self.assertTrue(await coord.async_delete_playlist("Travel"))
        self.assertEqual(await coord.async_list_playlists(use_cache=True), [])
        self.assertEqual(api.get_playlists.await_args_list, [call(wake=True), call(wake=False)])
        api.get_playlist.assert_not_awaited()

    async def test_failed_playlist_delete_checks_frame_before_forgetting(self):
        coord = self._coordinator()
        playlist = {"name": "Test", "type": "duration", "list": []}
        coord._playlist_details["Test"] = playlist
        coord._api.delete_playlist.return_value = False
        coord._api.get_playlists.side_effect = [None, [{"name": "Test"}], []]
        for key in ("unconfirmed_playlist_delete", "playlist_still_listed"):
            with self.assertRaises(HomeAssistantError) as error:
                await coord.async_delete_playlist("Test")
            self.assertEqual(error.exception.translation_key, key)
            self.assertEqual(coord.cached_playlist("Test"), playlist)
        self.assertTrue(await coord.async_delete_playlist("Test"))
        self.assertIsNone(coord.cached_playlist("Test"))

    async def test_refresh_preserves_unreadable_playlist_and_updates_other_entries(self):
        coord = self._coordinator()
        old = {"name": "Has spaces", "list": [{"name": "a"}]}
        other = {"name": "Other", "list": []}
        coord._playlist_details = {"Has spaces": old, "Removed": {}}
        coord._api.get_playlists.return_value = [{"name": name} for name in ("Has spaces", "Unreadable", "Other")]
        coord._api.get_playlist.side_effect = [None, None, other, old, other, other]
        await coord.async_refresh_playlists()
        self.assertEqual(coord._playlist_details, {"Has spaces": old, "Other": other})
        self.assertTrue(coord.playlists_cached)
        restored = self._coordinator()
        restored._store.async_load.return_value = coord._cache_contents()
        await restored.async_load_cached_data()
        self.assertTrue(restored.playlists_cached)
        self.assertTrue(restored.cached_playlists()[1]["unreadable"])
        await coord.async_refresh_playlists()
        self.assertTrue(all("unreadable" not in item for item in coord.cached_playlists()))

    async def test_playlist_write_checks_content_after_lost_reply(self):
        coord = self._coordinator()
        edited = {"name": "Test", "type": "duration", "list": [{"name": "a"}]}
        coord._api.put_playlist.return_value = False
        coord._api.get_playlist.side_effect = [None, {**edited, "list": []}, edited]
        self.assertFalse(await coord.async_put_playlist(edited))
        self.assertFalse(await coord.async_put_playlist(edited))
        self.assertIsNone(coord.cached_playlist("Test"))
        self.assertTrue(await coord.async_put_playlist(edited))
        self.assertEqual(coord.cached_playlist("Test"), edited)

    async def test_save_renames_and_duplicate_keeps_source(self):
        coord = self._coordinator()
        original = {"name": "Travel", "type": "time", "time_offset": 3600,
                    "list": [{"name": "/gallerys/a/one.jpg", "time": "08:00:00"}]}
        renamed = dict(original, name="Morning")
        coord._playlist_details["Travel"] = original
        coord._api.put_playlist.return_value = True
        coord._api.get_playlists.side_effect = [[original], [original, renamed], [renamed]]
        self.assertTrue(await coord.async_save_playlist(original, original_name="Travel"))
        coord._api.get_playlists.assert_not_awaited()
        self.assertTrue(await coord.async_save_playlist(renamed, original_name="Travel"))
        coord._api.delete_playlist.assert_awaited_once_with("Travel")
        self.assertIsNone(coord.cached_playlist("Travel"))
        duplicate = dict(renamed, name="Morning-copy")
        self.assertTrue(await coord.async_save_playlist(duplicate, original_name=None))
        self.assertEqual(coord.cached_playlist("Morning"), renamed)
        self.assertEqual(coord.cached_playlist("Morning-copy"), duplicate)
        coord._api.delete_playlist.assert_awaited_once()

    async def test_creating_and_renaming_reject_spaces_before_contacting_frame(self):
        coord = self._coordinator()
        for source in (None, "Travel"):
            for name in ("New trip", " Trip", "Trip ", "Road\ttrip"):
                with self.subTest(source=source, name=name), self.assertRaises(HomeAssistantError) as raised:
                    await coord.async_save_playlist({"name": name, "list": []}, original_name=source)
                self.assertEqual(raised.exception.translation_key, "playlist_name_spaces")
        self.assertEqual(coord._api.mock_calls, [])
        old = {"name": "Old trip", "list": []}
        coord._playlist_details["Old trip"] = old
        self.assertTrue(await coord.async_save_playlist(old, original_name="Old trip"))

    async def test_legacy_upsert_only_allows_spaces_for_existing_name(self):
        coord = self._coordinator()
        old = {"name": "Old trip", "list": []}
        coord._api.get_playlists.side_effect = [[], None, [{"name": "Old trip"}]]
        for key in ("playlist_name_spaces", "list_playlists"):
            with self.assertRaises(HomeAssistantError) as raised:
                await coord.async_put_playlist(old)
            self.assertEqual(raised.exception.translation_key, key)
        coord._api.put_playlist.assert_not_awaited()
        self.assertTrue(await coord.async_put_playlist(old))

    async def test_duplicate_cannot_overwrite_an_existing_name(self):
        coord = self._coordinator()
        coord._api.get_playlists.return_value = [{"name": "Taken"}]
        with self.assertRaises(HomeAssistantError) as raised:
            await coord.async_save_playlist({"name": "taken", "list": []}, original_name=None)
        self.assertEqual(raised.exception.translation_key, "playlist_name_taken")
        coord._api.put_playlist.assert_not_awaited()
        coord._api.delete_playlist.assert_not_awaited()

    async def test_rename_checks_destination_before_removing_source(self):
        original = {"name": "A", "list": []}
        renamed = {"name": "B", "list": []}
        for listings, error in [
            ([None], "list_playlists"),
            ([[]], "load_playlist"),
            ([[original, {"name": "b"}]], "playlist_name_taken"),
            ([[original], [original]], "verify_playlist_rename"),
        ]:
            with self.subTest(error=error):
                coord = self._coordinator()
                coord._api.get_playlists.side_effect = listings
                coord._playlist_details["A"] = original
                coord._api.put_playlist.return_value = True
                with self.assertRaises(HomeAssistantError) as raised:
                    await coord.async_save_playlist(renamed, original_name="A")
                self.assertEqual(raised.exception.translation_key, error)
                coord._api.delete_playlist.assert_not_awaited()
                self.assertEqual(coord.cached_playlist("A"), original)
                if error != "verify_playlist_rename":
                    coord._api.put_playlist.assert_not_awaited()

    async def test_failed_rename_does_not_lose_original(self):
        coord = self._coordinator()
        original = {"name": "A", "list": []}
        renamed = dict(original, name="B")
        coord._playlist_details["A"] = original
        coord._api.get_playlists.return_value = [original]
        coord._api.put_playlist.return_value = False
        self.assertFalse(await coord.async_save_playlist(renamed, original_name="A"))
        coord._api.delete_playlist.assert_not_awaited()
        coord._api.put_playlist.return_value = True
        coord._api.delete_playlist.return_value = False
        coord._api.get_playlists.side_effect = [[original], [original, renamed], [original, renamed]]
        with self.assertRaises(HomeAssistantError) as raised:
            await coord.async_save_playlist(renamed, original_name="A")
        self.assertEqual(raised.exception.translation_key, "finish_playlist_rename")
        self.assertEqual(coord.cached_playlist("A"), original)
        self.assertEqual(coord.cached_playlist("B"), renamed)

    async def test_append_photo_preserves_playlist_and_skips_duplicates(self):
        coord = self._coordinator()
        existing = {"name": "/gallerys/a/one.jpg", "duration": 7200}
        original = {"name": "Travel", "type": "duration", "list": [existing]}
        coord._playlist_details["Travel"] = original
        path = "/gallerys/b/two.jpg"
        coord._api.put_playlist.return_value = True
        self.assertTrue(await coord.async_add_photo_to_playlist("Travel", path, None))
        updated = {**original, "list": [existing, {"name": path, "duration": 7200}]}
        self.assertEqual(coord.cached_playlist("Travel"), updated)
        self.assertFalse(await coord.async_add_photo_to_playlist("Travel", path, None))
        coord._api.put_playlist.assert_awaited_once_with(updated)
        coord._api.get_playlist.assert_not_called()
        self.assertEqual(original["list"], [existing])

    async def test_remove_one_scheduled_occurrence(self):
        coord = self._coordinator()
        path = "/gallerys/a/one.jpg"
        morning = {"name": path, "time": "08:00:00"}
        evening = {"name": path, "time": "18:00:00"}
        original = {"name": "Daily", "type": "time", "time_offset": -3600, "list": [morning, evening]}
        coord._playlist_details["Daily"] = original
        with self.assertRaises(HomeAssistantError):
            await coord.async_remove_photo_from_playlist("Daily", 1, "/gallerys/a/other.jpg")
        coord._api.put_playlist.assert_not_awaited()
        coord._api.put_playlist.side_effect = [False, True]
        with self.assertRaises(HomeAssistantError):
            await coord.async_remove_photo_from_playlist("Daily", 1, path)
        self.assertEqual(coord.cached_playlist("Daily"), original)
        await coord.async_remove_photo_from_playlist("Daily", 1, path)
        self.assertEqual(coord.cached_playlist("Daily"), {**original, "list": [morning]})

    async def test_append_to_timed_playlist_only_updates_cache_on_success(self):
        coord = self._coordinator()
        original = {"name": "Daily", "type": "time", "time_offset": 3600, "list": []}
        coord._playlist_details["Daily"] = original
        path = "/gallerys/b/two.jpg"
        coord._api.put_playlist.return_value = False
        with self.assertRaises(HomeAssistantError) as raised:
            await coord.async_add_photo_to_playlist("Daily", path, None)
        self.assertEqual(raised.exception.translation_key, "choose_time")
        coord._api.put_playlist.assert_not_called()
        with self.assertRaises(HomeAssistantError) as raised:
            await coord.async_add_photo_to_playlist("Daily", path, "12:30:00")
        self.assertEqual(raised.exception.translation_key, "save_playlist")
        coord._api.put_playlist.assert_awaited_once_with({**original, "list": [{"name": path, "time": "12:30:00"}]})
        self.assertEqual(coord.cached_playlist("Daily"), original)

    async def test_failed_playlist_list_is_distinct_from_an_empty_frame(self):
        api = object.__new__(EinkCanvasApiClient)
        api._host = "frame.local"
        api._session = MagicMock()
        api.async_ensure_awake = AsyncMock()
        reply = json_response([])
        api._session.get.return_value.__aenter__.return_value = reply

        self.assertEqual(await api.get_playlists(wake=False), [])
        reply.status = 503
        self.assertIsNone(await api.get_playlists(wake=False))
        api.async_ensure_awake.assert_not_awaited()

    async def test_playlist_commands_with_missing_and_invalid_definitions(self):
        coord = self._coordinator()
        coord._api.show_playlist.return_value = coord._api.show_next.return_value = False
        self.assertFalse(await coord.async_start_playlist("Gone"))
        self.assertFalse(await coord.async_next_photo())
        coord._api.get_playlist.return_value = None
        with self.assertRaises(HomeAssistantError):
            await coord.async_play_from_photo("Gone", 0, "a")
        with self.assertRaises(HomeAssistantError):
            await coord.async_add_photo_to_playlist("Gone", "a", None)
        coord._playlist_details["Bad"] = {"list": [None]}
        with self.assertRaises(HomeAssistantError):
            await coord.async_add_photo_to_playlist("Bad", "a", None)
        coord._api.get_playlists.return_value = None
        with self.assertRaises(HomeAssistantError):
            await coord.async_refresh_playlists()
        coord._api.get_playlists.return_value = [{"name": "Gone"}]
        await coord.async_refresh_playlists()
        self.assertEqual(coord.cached_playlists(), [{"name": "Gone", "unreadable": True}])
        coord._api.get_device_info.return_value = None
        coord._api.show_next.return_value = True
        self.assertTrue(await coord.async_next_photo())
        self.assertEqual(coord._playlist_deadline, 0)

    def test_invalid_or_incomplete_clocks(self):
        from custom_components.bloomin8_eink_canvas.playlist_timing import position_at
        for playlist in ({"list": []}, {"type": "time", "list": [{"name": "a", "time": "invalid"}]}):
            self.assertIsNone(position_at(playlist, 0, 0, 1000))

    async def test_restore_scrubs_network_identity_and_bounds_deadlines(self):
        coord = self._coordinator()
        private = {"sta_ssid": "home", "sta_ip": "address", "bt_mac": "bluetooth", "mac": "wifi", "wifi_mac": "wifi", "sn": "serial"}
        coord._store.async_load.return_value = {
            **private, "battery": 63, "play_type": 2, "image": "a", "playlist": "All",
            "_playlist_index": 0, "_playlist_deadline": 10**50, "_next_pull_wake": 10**50,
            "_playlist_cache": {"details": {"All": {"list": [{"name": "a", "duration": 10**40}]}}},
        }
        with patch.object(module, "async_track_point_in_utc_time") as track:
            await coord.async_load_cached_data()
            self.assertEqual(coord.data["battery"], 63)
            self.assertEqual(coord._playlist_deadline, 0xFFFFFFFF)
            self.assertEqual(coord.cached_playlist("All")["list"][0]["duration"], 0xFFFFFFFF)
            self.assertEqual(int(track.call_args.args[-1].timestamp()), 0xFFFFFFFF)
            coord._store.async_delay_save.assert_called()
            self.assertFalse(private.keys() & coord.data.keys())
            coord.data.update(private)
            self.assertFalse(private.keys() & coord._cache_contents().keys())
            with patch.object(module, "datetime") as clock:
                clock.fromtimestamp.side_effect = OverflowError()
                coord._track_playlist(coord.data)
                self.assertEqual(coord._playlist_deadline, 0)
