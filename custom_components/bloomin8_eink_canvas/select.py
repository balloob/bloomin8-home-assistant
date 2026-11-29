"""Support for BLOOMIN8 E-Ink Canvas select inputs."""
from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_NAME, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.entity import DeviceInfo

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, DEFAULT_NAME

_LOGGER = logging.getLogger(__name__)

# Sleep duration options mapping
SLEEP_DURATION_OPTIONS = {
    "30 minutes": 1800,
    "1 hour": 3600,
    "3 hours": 10800,
    "6 hours": 21600,
    "12 hours": 43200,
    "1 day": 86400,
    "2 days": 172800,
    "3 days": 259200,
    "5 days": 432000,
    "7 days": 604800,
}

# Max idle time options mapping
MAX_IDLE_OPTIONS = {
    "10 seconds": 10,
    "30 seconds": 30,
    "1 minute": 60,
    "2 minutes": 120,
    "3 minutes": 180,
    "5 minutes": 300,
    "10 minutes": 600,
    "never sleep": -1,
}

# Wake sensitivity options mapping
WAKE_SENSITIVITY_OPTIONS = {
    "very low": 1,
    "low": 2,
    "medium": 3,
    "high": 4,
    "very high": 5,
}

async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the BLOOMIN8 E-Ink Canvas select inputs."""
    host = config_entry.data[CONF_HOST]
    name = config_entry.data.get(CONF_NAME, DEFAULT_NAME)

    selects = [
        EinkSleepDurationSelect(hass, config_entry, host, name),
        EinkMaxIdleSelect(hass, config_entry, host, name),
        EinkWakeSensitivitySelect(hass, config_entry, host, name),
        EinkRippleSelect(hass, config_entry, host, name),
    ]

    async_add_entities(selects)


class EinkBaseSelect(CoordinatorEntity, SelectEntity):
    """Base class for BLOOMIN8 E-Ink Canvas select inputs."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry, host: str, device_name: str) -> None:
        """Initialize the select input."""
        super().__init__(config_entry.runtime_data.coordinator)
        self.hass = hass
        self._config_entry = config_entry
        self._frame_id = config_entry.runtime_data.frame_id
        self._device_name = device_name
        self._attr_has_entity_name = True
        self._attr_entity_category = EntityCategory.CONFIG
        # Never poll directly; we update from shared coordinator/runtime cache.
        self._attr_should_poll = False

    async def _async_set_setting(self, key: str, value: int) -> None:
        if not await self._config_entry.runtime_data.api_client.update_settings({key: value}):
            raise HomeAssistantError(f"Could not update {self.name}")
        self.coordinator.async_set_updated_data({**(self.coordinator.data or {}), key: value})

    @property
    def available(self) -> bool:
        """Return entity availability.

        Available if we have any cached device info. This allows select entities
        to show the last known value when the device is offline/asleep.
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


class EinkSleepDurationSelect(EinkBaseSelect):
    """Select input for sleep duration setting."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry, host: str, device_name: str) -> None:
        """Initialize the select input."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_name = "Sleep Duration"
        self._attr_unique_id = f"eink_display_{self._frame_id}_sleep_duration"
        self._attr_icon = "mdi:sleep"
        self._attr_options = list(SLEEP_DURATION_OPTIONS.keys())

    @property
    def current_option(self) -> str:
        device_info = self.coordinator.data
        if device_info:
            current_value = device_info.get("sleep_duration", 86400)
            # Find the matching option
            for option, value in SLEEP_DURATION_OPTIONS.items():
                if value == current_value:
                    return option
            # Default to 1 day if no match found
        return "1 day"

    async def async_select_option(self, option: str) -> None:
        """Set the sleep duration."""
        if option not in SLEEP_DURATION_OPTIONS:
            _LOGGER.error("Invalid sleep duration option: %s", option)
            return

        await self._async_set_setting("sleep_duration", SLEEP_DURATION_OPTIONS[option])


class EinkMaxIdleSelect(EinkBaseSelect):
    """Select input for max idle time setting."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry, host: str, device_name: str) -> None:
        """Initialize the select input."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_name = "Max Idle Time"
        self._attr_unique_id = f"eink_display_{self._frame_id}_max_idle"
        self._attr_icon = "mdi:timer"
        self._attr_options = list(MAX_IDLE_OPTIONS.keys())

    @property
    def current_option(self) -> str:
        device_info = self.coordinator.data
        if device_info:
            current_value = device_info.get("max_idle", 300)
            # Find the matching option
            for option, value in MAX_IDLE_OPTIONS.items():
                if value == current_value:
                    return option
            # No exact match found - find the closest option
            # This handles firmware values not in our predefined list
            if current_value == -1:
                return "never sleep"
            elif current_value <= 10:
                return "10 seconds"
            elif current_value <= 30:
                return "30 seconds"
            elif current_value <= 60:
                return "1 minute"
            elif current_value <= 120:
                return "2 minutes"
            elif current_value <= 180:
                return "3 minutes"
            elif current_value <= 300:
                return "5 minutes"
            elif current_value <= 600:
                return "10 minutes"
            else:
                return "10 minutes"
        else:
            return "5 minutes"

    async def async_select_option(self, option: str) -> None:
        """Set the max idle time."""
        if option not in MAX_IDLE_OPTIONS:
            _LOGGER.error("Invalid max idle option: %s", option)
            return

        new_max_idle = MAX_IDLE_OPTIONS[option]
        # Very low idle times can make the device fall asleep between HA actions.
        # This is a common source of "device offline" confusion.
        if 0 < new_max_idle <= 30:
            _LOGGER.warning(
                "Max Idle Time set to %ss. Very low values can cause frequent deep sleep; "
                "consider enabling BLE auto-wake for reliable automations/UI",
                new_max_idle,
            )

        await self._async_set_setting("max_idle", new_max_idle)


class EinkWakeSensitivitySelect(EinkBaseSelect):
    """Select input for wake sensitivity setting."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry, host: str, device_name: str) -> None:
        """Initialize the select input."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_name = "Wake Sensitivity"
        self._attr_unique_id = f"eink_display_{self._frame_id}_wake_sensitivity"
        self._attr_icon = "mdi:gesture-tap"
        self._attr_options = list(WAKE_SENSITIVITY_OPTIONS.keys())

    @property
    def current_option(self) -> str:
        device_info = self.coordinator.data
        if device_info:
            current_value = device_info.get("idx_wake_sens", 3)
            # Find the matching option
            for option, value in WAKE_SENSITIVITY_OPTIONS.items():
                if value == current_value:
                    return option
            # Default to medium if no match found
        return "medium"

    async def async_select_option(self, option: str) -> None:
        """Set the wake sensitivity."""
        if option not in WAKE_SENSITIVITY_OPTIONS:
            _LOGGER.error("Invalid wake sensitivity option: %s", option)
            return

        await self._async_set_setting("idx_wake_sens", WAKE_SENSITIVITY_OPTIONS[option])


RIPPLE_OFF = "Off"


class EinkRippleSelect(EinkBaseSelect):
    """Select the refresh effect (ripple) the frame plays when the picture changes."""

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry, host: str, device_name: str) -> None:
        """Initialize the select input."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_name = "Ripple Effect"
        self._attr_unique_id = f"eink_display_{self._frame_id}_ripple"
        self._attr_icon = "mdi:animation-play"

    @property
    def available(self) -> bool:
        """Available once the frame has reported its effect, even while it sleeps."""
        return self.coordinator.data is not None and "ripple" in self.coordinator.data

    @property
    def options(self) -> list[str]:
        names = list(self.coordinator.ripples or [])
        active = (self.coordinator.data or {}).get("ripple")
        if active and active not in names:
            names.append(active)
        return [RIPPLE_OFF, *names]

    @property
    def current_option(self) -> str | None:
        if not self.available:
            return None
        return self.coordinator.data["ripple"] or RIPPLE_OFF

    async def async_select_option(self, option: str) -> None:
        """Make an installed effect active, or turn effects off."""
        name = None if option == RIPPLE_OFF else option
        if not await self._config_entry.runtime_data.api_client.set_current_ripple(name):
            raise HomeAssistantError(f"Could not select the {option} effect")
        self.coordinator.async_set_updated_data({**(self.coordinator.data or {}), "ripple": name})
