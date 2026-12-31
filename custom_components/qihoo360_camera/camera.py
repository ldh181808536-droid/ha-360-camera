"""Camera entity backed by the embedded on-demand 360 live server."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_CAMERA_NAME,
    CONF_M2,
    CONF_PRODUCT_KEY,
    CONF_PRODUCT_NAME,
    CONF_SN,
    DOMAIN,
    MANUFACTURER,
    MODEL_DEFAULT,
)
from .live_server import LIVE_SERVER

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the 360 camera entity from a config entry."""
    async_add_entities([Qihoo360Camera(entry)], update_before_add=False)


class Qihoo360Camera(Camera):
    """A 360 Smart Life camera that streams via the local on-demand server."""

    _attr_has_entity_name = True
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__()
        self._entry = entry
        data = entry.data
        self._sn: str = str(data[CONF_SN])
        self._product_name: str = str(data.get(CONF_PRODUCT_NAME) or MODEL_DEFAULT)
        self._attr_unique_id = self._sn
        self._attr_model = self._product_name
        device_name = str(data.get(CONF_CAMERA_NAME) or self._product_name)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._sn)},
            name=device_name,
            manufacturer=MANUFACTURER,
            model=self._product_name,
            serial_number=self._sn,
        )

    async def async_stream_source(self) -> str | None:
        """Return the local MPEG-TS URL consumed by HA's stream component."""
        # Make sure the per-camera session exists with the latest entry data.
        if LIVE_SERVER.get_session(self._sn) is None:
            from . import _register_session

            await self.hass.async_add_executor_job(_register_session, self._entry)
        return LIVE_SERVER.url_for(self._sn)

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Still images are not generated; the camera is live-stream-only."""
        return None

    @property
    def available(self) -> bool:
        return True
