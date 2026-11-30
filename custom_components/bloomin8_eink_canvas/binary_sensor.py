"""Frame connectivity from Bluetooth presence and local API activity."""

from datetime import datetime, timedelta

from homeassistant.components import bluetooth
from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .coordinator import EinkCanvasDeviceInfoCoordinator
from . import EinkCanvasConfigEntry
from .const import CONF_BLUETOOTH_PRESENCE, CONF_BLUETOOTH_REACHED, CONF_MAC_ADDRESS, DOMAIN


PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: EinkCanvasConfigEntry, async_add_entities: AddEntitiesCallback,
) -> None:
    async_add_entities([FrameConnectivity(entry)])


class FrameConnectivity(CoordinatorEntity[EinkCanvasDeviceInfoCoordinator], BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_translation_key = "connectivity"
    _attr_should_poll = False

    def __init__(self, entry: EinkCanvasConfigEntry) -> None:
        super().__init__(entry.runtime_data.coordinator)
        self._entry = entry
        frame_id = entry.runtime_data.frame_id
        self._attr_unique_id = f"eink_display_{frame_id}_connectivity"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, frame_id)})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()

        # Both the HTTP idle deadline and cached Bluetooth presence can expire quietly.
        @callback
        def update_status(now: datetime) -> None:
            self.async_write_ha_state()

        self.async_on_remove(
            async_track_time_interval(self.hass, update_status, timedelta(seconds=10))
        )

    @property
    def available(self) -> bool:
        address = self._entry.data.get(CONF_MAC_ADDRESS)
        mode = self._entry.options.get(CONF_BLUETOOTH_PRESENCE, "auto")
        track = mode == "always" or (mode == "auto" and self._entry.data.get(CONF_BLUETOOTH_REACHED))
        if track and address and "bluetooth" in self.hass.config.components:
            if bluetooth.async_address_present(self.hass, address, connectable=False):
                return True
            # Without a BLE sighting, even a frame configured to stay awake
            # needs recent Wi-Fi evidence.
            return self._http_reachable(default_window=timedelta(minutes=5)) is True
        return self.coordinator.data is not None

    @property
    def is_on(self) -> bool | None:
        return self._http_reachable(default_window=None)

    def _http_reachable(self, *, default_window: timedelta | None) -> bool | None:
        if self.coordinator.data is None or not self.coordinator.last_contact_success:
            return False
        last_ok = self.coordinator.last_successful_update
        if last_ok is None:
            return None
        try:
            idle = int(self.coordinator.data.get("max_idle") or 0)
        except (TypeError, ValueError):
            idle = 0
        window = timedelta(seconds=idle + 5) if idle > 0 else default_window
        return window is None or dt_util.utcnow() - last_ok <= window
