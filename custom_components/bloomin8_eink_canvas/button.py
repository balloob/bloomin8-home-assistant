"""Support for BLOOMIN8 E-Ink Canvas buttons."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.const import CONF_HOST, CONF_NAME, EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.device_registry import DeviceInfo

from . import EinkCanvasConfigEntry
from .const import CONF_MAC_ADDRESS, DEFAULT_NAME, DOMAIN, normalize_bt_mac


PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: EinkCanvasConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the BLOOMIN8 E-Ink Canvas buttons."""
    host = config_entry.data[CONF_HOST]
    name = config_entry.data.get(CONF_NAME, DEFAULT_NAME)

    buttons = [
        EinkSleepButton(hass, config_entry, host, name),
        EinkRebootButton(hass, config_entry, host, name),
        EinkClearScreenButton(hass, config_entry, host, name),
        EinkRefreshButton(hass, config_entry, host, name),
    ]

    wake = EinkBluetoothWakeButton(hass, config_entry, host, name)
    if normalize_bt_mac(config_entry.data.get(CONF_MAC_ADDRESS)):
        registry = er.async_get(hass)
        wake_id = wake.unique_id
        assert wake_id is not None
        key = (Platform.BUTTON, DOMAIN, wake_id)
        if registry.async_get_entity_id(*key) is None and key not in registry.deleted_entities:
            # Restore entity IDs still referenced by automations before switching to the Bluetooth ID.
            previous = max(
                (
                    entity
                    for entity in registry.deleted_entities.values()
                    if entity.domain == Platform.BUTTON
                    and entity.platform == DOMAIN
                    and entity.config_entry_id == config_entry.entry_id
                    and entity.unique_id.endswith("_bt_wake")
                ),
                key=lambda entity: entity.modified_at,
                default=None,
            )
            if previous is not None:
                restored = registry.async_get_or_create(
                    Platform.BUTTON, DOMAIN, previous.unique_id, config_entry=config_entry
                )
                registry.async_update_entity(restored.entity_id, new_unique_id=wake_id)
    buttons.append(wake)

    async_add_entities(buttons)


class EinkBaseButton(ButtonEntity):
    """Base class for BLOOMIN8 E-Ink Canvas buttons."""

    def __init__(self, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the button."""
        self.hass = hass
        self._config_entry = config_entry
        self._frame_id = config_entry.runtime_data.frame_id
        self._device_name = device_name
        self._attr_has_entity_name = True

    @property
    def device_info(self) -> DeviceInfo:
        """Return device information."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._frame_id)},
            name=self._device_name,
            manufacturer="BLOOMIN8",
            model="E-Ink Canvas",
        )


class EinkSleepButton(EinkBaseButton):
    """Button to put device to sleep."""

    def __init__(self, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the button."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_translation_key = "sleep"
        self._attr_unique_id = f"eink_display_{self._frame_id}_sleep"
        self._attr_entity_category = EntityCategory.CONFIG

    async def async_press(self) -> None:
        """Handle the button press."""
        if not await self._config_entry.runtime_data.api_client.sleep():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="sleep_failed")


class EinkRebootButton(EinkBaseButton):
    """Button to reboot device."""

    def __init__(self, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the button."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_translation_key = "reboot"
        self._attr_unique_id = f"eink_display_{self._frame_id}_reboot"
        self._attr_entity_category = EntityCategory.CONFIG

    async def async_press(self) -> None:
        """Handle the button press."""
        if not await self._config_entry.runtime_data.api_client.reboot():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="reboot_failed")


class EinkClearScreenButton(EinkBaseButton):
    """Button to clear screen."""

    def __init__(self, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the button."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_translation_key = "clear_screen"
        self._attr_unique_id = f"eink_display_{self._frame_id}_clear_screen"
        self._attr_entity_category = EntityCategory.CONFIG

    async def async_press(self) -> None:
        """Handle the button press."""
        if not await self._config_entry.runtime_data.api_client.clear_screen():
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="clear_failed")
        await self._config_entry.runtime_data.coordinator.async_request_refresh()


class EinkRefreshButton(EinkBaseButton):
    """Button to refresh device info."""

    def __init__(self, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        """Initialize the button."""
        super().__init__(hass, config_entry, host, device_name)
        self._attr_translation_key = "refresh_info"
        self._attr_unique_id = f"eink_display_{self._frame_id}_refresh"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

    async def async_press(self) -> None:
        """Handle the button press."""
        runtime = self._config_entry.runtime_data
        info = await runtime.coordinator.async_refresh_frame()
        if info is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="refresh_failed")


class EinkBluetoothWakeButton(EinkBaseButton):
    """Wake a frame for local network access."""

    def __init__(self, hass: HomeAssistant, config_entry: EinkCanvasConfigEntry, host: str, device_name: str) -> None:
        super().__init__(hass, config_entry, host, device_name)
        self._attr_translation_key = "wake"
        self._attr_unique_id = f"eink_display_{self._frame_id}_bt_wake"
        self._attr_entity_category = EntityCategory.CONFIG

    async def async_press(self) -> None:
        if not await self._config_entry.runtime_data.api_client.async_ensure_awake(force_ble=True, keep_alive=True):
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="wake_failed")
