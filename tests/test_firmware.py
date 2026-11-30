from unittest import IsolatedAsyncioTestCase
from unittest.mock import MagicMock, Mock, patch

from http_fixtures import json_response
from custom_components.bloomin8_eink_canvas import update


class FirmwareTests(IsolatedAsyncioTestCase):
    async def test_catalog_filters_hardware_and_sorts_versions_without_waking_frame(self):
        runtime = Mock(frame_id="frame")
        runtime.coordinator.data = {"version": "0.3.1"}
        entity = update.FrameFirmware(Mock(runtime_data=runtime), "285")
        entity.hass = Mock()
        with patch.object(update, "async_get_clientsession") as get_session:
            responses = [MagicMock(), MagicMock()]
            pages = [
                {"items": [{"name": "eink_frame_ota/285/bloomin8_28.5_ota_0.2.4.tar"}], "nextPageToken": "more"},
                {"items": [{"name": name} for name in [
                    "eink_frame_ota/285/bloomin8_285_ota_0.10.0.tar",
                    "eink_frame_ota/285/bloomin8_285_ota_0.3.1.tar",
                    "eink_frame_ota/133/bloomin8_285_ota_9.9.9.tar",
                    "eink_frame_ota/285/bloomin8_285_ota_9.9.9-beta.tar",
                ]]},
            ]
            for response, page in zip(responses, pages, strict=True):
                response.__aenter__.return_value = json_response(page)
                response.__aenter__.return_value.raise_for_status = Mock()
            get_session.return_value.get.side_effect = responses
            await entity.async_update()
        self.assertEqual(entity.installed_version, "0.3.1")
        self.assertEqual(entity.latest_version, "0.10.0")
        self.assertEqual(runtime.api_client.mock_calls, [])

    async def test_setup_uses_the_reported_panel_and_ignores_unidentified_frames(self):
        cases = [
            ("EL073TF1", "073", "1.8.34_b1209.bin", "1.8.34"),
            ("EL100UF1", "100", "bloomin8_10_ota_1.2.40.zip", "1.2.40"),
            ("EL133UF1", "133", "1.7.38_b795.bin", "1.7.38"),
            ("EL133UF1", "133", "bloomin8_133_v1.8.46_b1227.bin", "1.8.46"),
            ("EL133UF3", "133C5", "bloomin8_133_ota_1.0.18.zip", "1.0.18"),
            ("HT133A01", "133C5", "bloomin8_133_ota_1.1.13.zip", "1.1.13"),
            ("EL285TW2", "285", "ota0.2.0.tar", "0.2.0"),
        ]
        for screen, track, filename, version in cases:
            with self.subTest(screen=screen, filename=filename):
                entry, add = Mock(), Mock()
                coordinator = entry.runtime_data.coordinator
                coordinator.data = {"screen_model": "unknown", "width": 1200, "height": 1600}
                await update.async_setup_entry(Mock(), entry, add)
                add.assert_not_called()
                coordinator.data = {"screen_model": screen}
                identify = coordinator.async_add_listener.call_args.args[0]
                identify()
                identify()
                add.assert_called_once()
                entity = add.call_args.args[0][0]
                entity.hass = Mock()
                prefix = f"eink_frame_ota/{track}/"
                with patch.object(update, "async_get_clientsession") as session:
                    get = session.return_value.get
                    response = get.return_value.__aenter__.return_value
                    response.raise_for_status = Mock()
                    get.return_value.__aenter__.return_value = json_response({"items": [
                        {"name": prefix + filename}, {"name": prefix + "unrelated_9.9.9.bin"},
                    ]})
                    await entity.async_update()
                    get.assert_called_once_with(update._BUCKET, params={"prefix": prefix}, allow_redirects=False, auto_decompress=False, headers={"Accept-Encoding": "identity"})
                self.assertEqual(entity.latest_version, version)
                self.assertEqual(entry.runtime_data.api_client.mock_calls, [])

    async def test_catalog_outage_and_recovery(self):
        entry = Mock()
        entity = update.FrameFirmware(entry, "285")
        entity.hass = Mock()
        with patch.object(update, "async_get_clientsession") as session:
            response = session.return_value.get.return_value.__aenter__.return_value
            response.raise_for_status = Mock(side_effect=TimeoutError)
            with self.assertLogs(update._LOGGER, "WARNING") as records:
                await entity.async_update()
                await entity.async_update()
            self.assertEqual(len(records.records), 1)
            self.assertFalse(entity.available)
            response.raise_for_status.side_effect = None
            session.return_value.get.return_value.__aenter__.return_value = json_response({"items": []})
            with self.assertLogs(update._LOGGER, "INFO"):
                await entity.async_update()
            self.assertTrue(entity.available)

    async def test_catalog_handles_bad_pages_and_ignores_invalid_objects(self):
        entity = update.FrameFirmware(Mock(), "285")
        entity.hass = Mock()
        with patch.object(update, "async_get_clientsession") as session:
            get = session.return_value.get
            for page in [None, [], {"items": None}, {"nextPageToken": []}, {"nextPageToken": "repeated"}]:
                get.return_value.__aenter__.return_value = json_response(page)
                await entity.async_update()
                self.assertFalse(entity.available)
            get.return_value.__aenter__.return_value = json_response({"items": [
                {}, None, "bad", {"name": 42}, {"name": "eink_frame_ota/285/ota1.2.3.tar"},
            ]})
            await entity.async_update()
            self.assertEqual(entity.latest_version, "1.2.3")
            self.assertTrue(entity.available)

    def test_validation_actions_use_commit_pins(self):
        from pathlib import Path

        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/validate.yaml").read_text()
        for action in ["hacs/action", "home-assistant/actions/hassfest"]:
            self.assertRegex(workflow, rf"(?m)^\s*uses: {action}@[0-9a-f]{{40}}$")
