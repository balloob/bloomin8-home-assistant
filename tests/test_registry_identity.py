from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from custom_components import bloomin8_eink_canvas as integration
from custom_components.bloomin8_eink_canvas.button import EinkSleepButton

DOMAIN = integration.DOMAIN
MAC = "AA:BB:CC:DD:EE:FF"


class RegistryIdentityTests(TestCase):
    def test_migrate_registered_host_after_ip_change(self):
        entry = Mock(entry_id="entry", data={"host": "192.0.2.2"})
        device = SimpleNamespace(id="original-device", identifiers={(DOMAIN, "frame.local")})
        sensor = SimpleNamespace(
            platform=DOMAIN, domain="sensor", entity_id="sensor.custom_battery",
            unique_id="eink_display_frame.local_battery",
        )
        with (
            patch.object(integration.dr, "async_get") as dr_get,
            patch.object(integration.er, "async_get") as er_get,
            patch.object(integration.dr, "async_entries_for_config_entry", return_value=[device]),
            patch.object(integration.er, "async_entries_for_config_entry", return_value=[sensor]),
        ):
            devices = dr_get.return_value
            entities = er_get.return_value
            entities.async_get_entity_id.return_value = None
            devices.async_update_device.side_effect = (
                lambda _, *, new_identifiers: setattr(device, "identifiers", new_identifiers)
            )
            entities.async_update_entity.side_effect = (
                lambda _, *, new_unique_id: setattr(sensor, "unique_id", new_unique_id)
            )
            for _ in range(2):
                integration._migrate_frame_ids(Mock(), entry, MAC)
            entities.async_update_entity.assert_called_once_with(
                "sensor.custom_battery", new_unique_id=f"eink_display_{MAC}_battery"
            )
            devices.async_update_device.assert_called_once_with(
                "original-device", new_identifiers={(DOMAIN, MAC)}
            )

    def test_same_frame_on_two_hosts(self):
        for host in ("192.0.2.1", "frame.local"):
            entry = Mock()
            entry.runtime_data.frame_id = MAC
            button = EinkSleepButton(Mock(), entry, host, "Kitchen")
            self.assertEqual(button.device_info["identifiers"], {(DOMAIN, MAC)})
            self.assertEqual(button.unique_id, f"eink_display_{MAC}_sleep")
