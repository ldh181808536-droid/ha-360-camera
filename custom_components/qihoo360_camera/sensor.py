"""Sensor showing the most recent cloud alert for a 360 camera."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .alerts import AlertCoordinator
from .const import CONF_CAMERA_NAME, CONF_PRODUCT_NAME, CONF_SN, DOMAIN, MANUFACTURER, MODEL_DEFAULT


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the last-alert sensor."""
    coordinator: AlertCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities([Qihoo360LastAlertSensor(entry, coordinator)])


class Qihoo360LastAlertSensor(CoordinatorEntity[AlertCoordinator], SensorEntity):
    """Latest alert title, with timestamp/type details as attributes."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_alert"
    _attr_icon = "mdi:bell-alert"

    def __init__(self, entry: ConfigEntry, coordinator: AlertCoordinator) -> None:
        super().__init__(coordinator)
        data = entry.data
        sn = str(data[CONF_SN])
        model = str(data.get(CONF_PRODUCT_NAME) or MODEL_DEFAULT)
        device_name = str(data.get(CONF_CAMERA_NAME) or model)
        self._attr_unique_id = f"{sn}_last_alert"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, sn)},
            name=device_name,
            manufacturer=MANUFACTURER,
            model=model,
            serial_number=sn,
        )

    @property
    def native_value(self) -> str | None:
        alert = (self.coordinator.data or {}).get("last_alert")
        return alert.get("title") if isinstance(alert, dict) else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        alert = (self.coordinator.data or {}).get("last_alert")
        if not isinstance(alert, dict):
            return {}
        return {
            "alert_id": alert.get("id"),
            "event_type": alert.get("event_type"),
            "event_key": alert.get("event_key"),
            "event_name": alert.get("event_name"),
            "alert_time": alert.get("time"),
            "ctime": alert.get("ctime"),
            "level": alert.get("level"),
            "device_name": alert.get("device_name"),
        }
