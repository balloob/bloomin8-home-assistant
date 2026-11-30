"""Support for BLOOMIN8 E-Ink Canvas select inputs."""
from __future__ import annotations


from homeassistant.components.select import SelectEntity
from homeassistant.const import CONF_HOST, CONF_NAME, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.device_registry import DeviceInfo

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import EinkCanvasDeviceInfoCoordinator
from . import EinkCanvasConfigEntry
from .const import DOMAIN, DEFAULT_NAME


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

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EinkCanvasConfigEntry,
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


class EinkBaseSelect(CoordinatorEntity[EinkCanvasDeviceInfoCoordinator], SelectEntity):
    """Base class for BLOOMIN8 E-Ink Canvas select inputs."""

    def __init__(self, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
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
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="update_setting",
            )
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

    def __init__(self, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the select input."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_translation_key = "sleep_duration"
        self._attr_unique_id = f"eink_display_{self._frame_id}_sleep_duration"
        self._attr_options = list(SLEEP_DURATION_OPTIONS.keys())

    @property
    def current_option(self) -> str | None:
        value = (self.coordinator.data or {}).get("sleep_duration")
        return next((option for option, seconds in SLEEP_DURATION_OPTIONS.items() if seconds == value), None)

    async def async_select_option(self, option: str) -> None:
        """Set the sleep duration."""
        if option not in SLEEP_DURATION_OPTIONS:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_setting")

        await self._async_set_setting("sleep_duration", SLEEP_DURATION_OPTIONS[option])


class EinkMaxIdleSelect(EinkBaseSelect):
    """Select input for max idle time setting."""

    def __init__(self, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the select input."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_translation_key = "max_idle_time"
        self._attr_unique_id = f"eink_display_{self._frame_id}_max_idle"
        self._attr_options = list(MAX_IDLE_OPTIONS.keys())

    @property
    def current_option(self) -> str | None:
        value = (self.coordinator.data or {}).get("max_idle")
        if not isinstance(value, int):
            return None
        if value == -1:
            return "never sleep"
        return next((option for option, seconds in MAX_IDLE_OPTIONS.items() if value <= seconds), "10 minutes")

    async def async_select_option(self, option: str) -> None:
        """Set the max idle time."""
        if option not in MAX_IDLE_OPTIONS:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_setting")

        new_max_idle = MAX_IDLE_OPTIONS[option]
        await self._async_set_setting("max_idle", new_max_idle)


class EinkWakeSensitivitySelect(EinkBaseSelect):
    """Select input for wake sensitivity setting."""

    def __init__(self, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the select input."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_translation_key = "wake_sensitivity"
        self._attr_unique_id = f"eink_display_{self._frame_id}_wake_sensitivity"
        self._attr_options = list(WAKE_SENSITIVITY_OPTIONS.keys())

    @property
    def current_option(self) -> str | None:
        value = (self.coordinator.data or {}).get("idx_wake_sens")
        return next((option for option, seconds in WAKE_SENSITIVITY_OPTIONS.items() if seconds == value), None)

    async def async_select_option(self, option: str) -> None:
        """Set the wake sensitivity."""
        if option not in WAKE_SENSITIVITY_OPTIONS:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_setting")

        await self._async_set_setting("idx_wake_sens", WAKE_SENSITIVITY_OPTIONS[option])


RIPPLE_OFF = "Off"


class EinkRippleSelect(EinkBaseSelect):
    """Select the refresh effect (ripple) the frame plays when the picture changes."""

    def __init__(self, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the select input."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_translation_key = "ripple_effect"
        self._attr_unique_id = f"eink_display_{self._frame_id}_ripple"

    @property
    def available(self) -> bool:
        """Available once the frame has reported its effect, even while it sleeps."""
        return self.coordinator.data is not None and "ripple" in self.coordinator.data

    @property
    def options(self) -> list[str]:
        names = list(self.coordinator.ripples or [])
        active = (self.coordinator.data or {}).get("ripple")
        if isinstance(active, str) and active not in names:
            names.append(active)
        return [RIPPLE_OFF, *names]

    @property
    def current_option(self) -> str | None:
        if not self.available:
            return None
        active = (self.coordinator.data or {}).get("ripple")
        return active if isinstance(active, str) and active else RIPPLE_OFF

    async def async_select_option(self, option: str) -> None:
        """Make an installed effect active, or turn effects off."""
        if option not in self.options:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_setting")
        name = None if option == RIPPLE_OFF else option
        if not await self._config_entry.runtime_data.api_client.set_current_ripple(name):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="select_ripple",
                translation_placeholders={"name": option},
            )
        self.coordinator.async_set_updated_data({**(self.coordinator.data or {}), "ripple": name})
