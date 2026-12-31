"""360 Smart Life (CN) camera integration for Home Assistant."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_AUTH_B64,
    CONF_M2,
    CONF_PRODUCT_KEY,
    CONF_SID,
    CONF_SN,
    CONF_UID,
    DOMAIN,
)
from .live_server import LIVE_SERVER, ensure_server

_LOGGER = logging.getLogger(__name__)


def _register_session(entry: ConfigEntry) -> None:
    data = entry.data
    LIVE_SERVER.register(
        str(data[CONF_SN]),
        {
            "auth_b64": str(data[CONF_AUTH_B64]),
            "m2": str(data[CONF_M2]),
            "product_key": str(data[CONF_PRODUCT_KEY]),
            "sn": str(data[CONF_SN]),
            "uid": str(data.get(CONF_UID) or ""),
            "sid": str(data.get(CONF_SID) or ""),
        },
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a 360 camera config entry."""
    port = await hass.async_add_executor_job(ensure_server)
    await hass.async_add_executor_job(_register_session, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {"port": port, "sn": entry.data[CONF_SN]}
    _LOGGER.info("360 camera %s registered on local live server port %s", entry.data[CONF_SN], port)
    await hass.config_entries.async_forward_entry_setups(entry, ["camera"])
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a 360 camera config entry and stop its stream."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, ["camera"])
    if unloaded:
        await hass.async_add_executor_job(LIVE_SERVER.unregister, str(entry.data[CONF_SN]))
        domain_data = hass.data.get(DOMAIN)
        if isinstance(domain_data, dict):
            domain_data.pop(entry.entry_id, None)
    return unloaded
