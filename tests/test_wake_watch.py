from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from aiodhcpwatcher import DHCPRequest
from homeassistant.const import EVENT_HOMEASSISTANT_STOP

from custom_components.bloomin8_eink_canvas import wake_watch


class WakeWatchTests(IsolatedAsyncioTestCase):
    async def test_every_request_reaches_only_the_matching_frame(self):
        frames = [Mock() for _ in range(3)]
        known = {
            (("mac", "38:44:be:00:00:01"), frames[0].entry_id): Mock(),
            (("mac", "38:44:be:00:00:02"), frames[1].entry_id): Mock(),
        }
        hass = Mock()
        hass.config_entries.async_loaded_entries.return_value = frames
        stop = Mock()
        registry = self.enterContext(patch.object(wake_watch.dr, "async_get")).return_value
        registry.async_get_device_by_connection.side_effect = lambda *key: known.get(key)
        with patch.object(wake_watch, "async_at_started") as at_started, patch.object(
            wake_watch.aiodhcpwatcher, "async_init", AsyncMock()
        ), patch.object(wake_watch.aiodhcpwatcher, "async_start", AsyncMock(return_value=stop)) as start:
            wake_watch.async_watch_for_wakes(hass)
            await at_started.call_args.args[1](hass)
        joined = start.call_args.args[0]
        for _ in range(2):
            joined(DHCPRequest("192.168.1.5", "espressif", "38:44:be:00:00:01"))
        joined(DHCPRequest("192.168.1.9", "other", "38:44:be:00:00:09"))
        counts = [frame.runtime_data.coordinator.async_frame_joined_wifi.call_count for frame in frames]
        self.assertEqual(counts, [2, 0, 0])
        event, on_stop = hass.bus.async_listen_once.call_args.args
        self.assertEqual(event, EVENT_HOMEASSISTANT_STOP)
        on_stop(Mock())
        stop.assert_called_once()
