"""Event entity fired for each new 360 cloud alert."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .alerts import EVENT_KEYS, signal_for
from .const import CONF_CAMERA_NAME, CONF_PRODUCT_NAME, CONF_SN, DOMAIN, MANUFACTURER, MODEL_DEFAULT


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the alert event entity."""
    async_add_entities([Qihoo360AlertEvent(entry)])


class Qihoo360AlertEvent(EventEntity):
    """Fires whenever the cloud reports a new alert for this camera."""

    _attr_has_entity_name = True
    _attr_translation_key = "alarm"
    _attr_event_types = list(EVENT_KEYS)
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry) -> None:
        data = entry.data
        sn = str(data[CONF_SN])
        model = str(data.get(CONF_PRODUCT_NAME) or MODEL_DEFAULT)
        device_name = str(data.get(CONF_CAMERA_NAME) or model)
        self._sn = sn
        self._attr_unique_id = f"{sn}_alarm"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, sn)},
            name=device_name,
            manufacturer=MANUFACTURER,
            model=model,
            serial_number=sn,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal_for(self._sn), self._handle_alert
            )
        )

    @callback
    def _handle_alert(self, alert: dict) -> None:
        event_key = str(alert.get("event_key") or "Other")
        if event_key not in self.event_types:
            event_key = "Other"
        self._trigger_event(
            event_key,
            {
                "alert_id": alert.get("id"),
                "title": alert.get("title"),
                "event_name": alert.get("event_name"),
                "event_type": alert.get("event_type"),
                "alert_time": alert.get("time"),
                "device_name": alert.get("device_name"),
                "level": alert.get("level"),
            },
        )
        self.async_write_ha_state()
