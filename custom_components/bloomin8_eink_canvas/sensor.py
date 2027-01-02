"""Support for BLOOMIN8 E-Ink Canvas sensors."""
from __future__ import annotations

import logging
from datetime import datetime

from homeassistant.components.sensor import (
    SensorEntity,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.const import CONF_HOST, CONF_NAME, PERCENTAGE, EntityCategory, UnitOfInformation
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.device_registry import DeviceInfo
 
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .coordinator import EinkCanvasDeviceInfoCoordinator
from . import EinkCanvasConfigEntry
from .const import (
    DOMAIN,
    DEFAULT_NAME,
    WAKE_REASONS,
)

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EinkCanvasConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the BLOOMIN8 E-Ink Canvas sensors."""
    host = config_entry.data[CONF_HOST]
    name = config_entry.data.get(CONF_NAME, DEFAULT_NAME)

    coordinator = config_entry.runtime_data.coordinator

    # CoordinatorEntity.async_update triggers a coordinator refresh. We already
    # perform an initial refresh during integration setup, so adding multiple
    # CoordinatorEntity sensors with update_before_add=True would cause extra
    # immediate HTTP fetches (often debounced, but still noisy).
    coordinator_sensors = [
        EinkLastUpdateSensor(coordinator, hass, config_entry, host, name),
        EinkBatterySensor(coordinator, hass, config_entry, host, name),
        EinkStorageSensor(coordinator, hass, config_entry, host, name),
        EinkWifiSSIDSensor(coordinator, hass, config_entry, host, name),
        EinkScreenResolutionSensor(coordinator, hass, config_entry, host, name),
        EinkWakeReasonSensor(coordinator, hass, config_entry, host, name),
    ]
    async_add_entities(coordinator_sensors, False)


class EinkBaseCoordinatorSensor(CoordinatorEntity[EinkCanvasDeviceInfoCoordinator], SensorEntity):
    """Base class for device-info sensors backed by the coordinator."""

    def __init__(
        self,
        coordinator: EinkCanvasDeviceInfoCoordinator,
        hass: HomeAssistant,
        config_entry: EinkCanvasConfigEntry,
        host: str,
        device_name: str,
    ) -> None:
        super().__init__(coordinator)
        self.hass = hass
        self._config_entry = config_entry
        self._frame_id = config_entry.runtime_data.frame_id
        self._device_name = device_name
        self._attr_has_entity_name = True
        # Coordinator drives updates.
        self._attr_should_poll = False

    async def async_added_to_hass(self) -> None:
        """Initialize state from cached coordinator data.

        After a Home Assistant restart, the coordinator may already hold cached
        data *before* entities are created. In that case no coordinator update
        is emitted after the entity is added, so we proactively apply the
        snapshot once to avoid entities staying unavailable/unknown.
        """
        await super().async_added_to_hass()
        self._handle_coordinator_update()

    @property
    def available(self) -> bool:
        """Return entity availability.

        Unlike typical coordinator entities, we consider the entity available
        if we have any cached data. This allows sensors to show the last known
        value when the device is offline/asleep, which is expected behavior
        for battery-powered devices that sleep for hours/days.
        """
        return self.coordinator.data is not None

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._frame_id)},
            name=self._device_name,
            manufacturer="BLOOMIN8",
            model="E-Ink Canvas",
        )


class EinkLastUpdateSensor(EinkBaseCoordinatorSensor, RestoreEntity):
    """Sensor showing the datetime of the last successful device info update."""

    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: EinkCanvasDeviceInfoCoordinator, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, hass, config_entry, host, device_name)
        self._attr_translation_key = "last_update"
        self._attr_unique_id = f"eink_display_{self._frame_id}_last_update"
        self._attr_device_class = SensorDeviceClass.TIMESTAMP
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

        # Fallback restored value (used if coordinator has no timestamp yet).
        self._restored_last_update: datetime | None = None

    async def async_added_to_hass(self) -> None:
        """Restore last known timestamp across Home Assistant restarts."""
        await super().async_added_to_hass()

        # Coordinator should restore from disk, but be defensive: if it's missing
        # (e.g., first run, storage wiped, or race), restore from HA state.
        if self.coordinator.last_successful_update is not None:
            return

        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state in (None, "", "unknown", "unavailable"):
            return

        restored = dt_util.parse_datetime(last_state.state)
        if restored is None:
            return

        # Ensure timezone-awareness (HA expects aware datetimes for TIMESTAMP).
        self._restored_last_update = dt_util.as_utc(restored)
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        """Return True if we have a timestamp (even from cache)."""
        return (self.coordinator.last_successful_update is not None) or (
            self._restored_last_update is not None
        )

    @property
    def native_value(self) -> datetime | None:
        """Return the datetime of the last successful update."""
        return self.coordinator.last_successful_update or self._restored_last_update


class EinkBatterySensor(EinkBaseCoordinatorSensor):
    """Battery level sensor."""

    def __init__(self, coordinator: EinkCanvasDeviceInfoCoordinator, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, hass, config_entry, host, device_name)
        self._attr_translation_key = "battery"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_unique_id = f"eink_display_{self._frame_id}_battery"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_device_class = SensorDeviceClass.BATTERY
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_native_unit_of_measurement = PERCENTAGE

    @callback
    def _handle_coordinator_update(self) -> None:
        device_info = self.coordinator.data
        self._attr_native_value = device_info.get("battery") if device_info else None
        super()._handle_coordinator_update()


class EinkStorageSensor(EinkBaseCoordinatorSensor):
    """Free storage on the frame."""

    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfInformation.BYTES
    _attr_suggested_unit_of_measurement = UnitOfInformation.MEGABYTES
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: EinkCanvasDeviceInfoCoordinator, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, hass, config_entry, host, device_name)
        self._attr_translation_key = "free_storage"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_unique_id = f"eink_display_{self._frame_id}_storage"

    @callback
    def _handle_coordinator_update(self) -> None:
        device_info = self.coordinator.data or {}
        free_size = device_info.get("free_size")
        self._attr_native_value = None
        if device_info.get("fs_ready") is not False and type(free_size) is int and free_size >= 0:
            self._attr_native_value = free_size
        super()._handle_coordinator_update()


class EinkWifiSSIDSensor(EinkBaseCoordinatorSensor):
    """WiFi SSID sensor."""

    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: EinkCanvasDeviceInfoCoordinator, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, hass, config_entry, host, device_name)
        self._attr_translation_key = "wifi_ssid"
        self._attr_unique_id = f"eink_display_{self._frame_id}_wifi_ssid"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @callback
    def _handle_coordinator_update(self) -> None:
        device_info = self.coordinator.data
        self._attr_native_value = (device_info or {}).get("sta_ssid")
        super()._handle_coordinator_update()


class EinkScreenResolutionSensor(EinkBaseCoordinatorSensor):
    """Screen resolution sensor."""

    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: EinkCanvasDeviceInfoCoordinator, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, hass, config_entry, host, device_name)
        self._attr_translation_key = "screen_resolution"
        self._attr_unique_id = f"eink_display_{self._frame_id}_screen_resolution"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @callback
    def _handle_coordinator_update(self) -> None:
        device_info = self.coordinator.data
        width = (device_info or {}).get("width")
        height = (device_info or {}).get("height")
        self._attr_native_value = f"{width}x{height}" if width and height else None
        super()._handle_coordinator_update()


class EinkWakeReasonSensor(EinkBaseCoordinatorSensor):
    """Why the frame last woke up."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = [*WAKE_REASONS.values(), "home_assistant"]
    _attr_translation_key = "wake_reason"

    def __init__(self, coordinator: EinkCanvasDeviceInfoCoordinator, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, hass, config_entry, host, device_name)
        self._attr_unique_id = f"eink_display_{self._frame_id}_wake_reason"

    @property
    def native_value(self) -> str | None:
        """Return the last known reason."""
        return self.coordinator.wake_reason
