"""360 Smart Life (CN) camera integration for Home Assistant."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, SupportsResponse

from .alerts import AlertCoordinator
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

PLATFORMS = ["camera", "sensor", "event"]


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

    if not hass.services.has_service(DOMAIN, "cleanup_xiaomi_devices"):
        from .xiaomi_cleanup import async_cleanup_xiaomi_devices

        async def _handle_cleanup(call):
            return await async_cleanup_xiaomi_devices(hass, call)

        hass.services.async_register(
            DOMAIN, "cleanup_xiaomi_devices", _handle_cleanup, supports_response=SupportsResponse.OPTIONAL
        )

    coordinator = AlertCoordinator(hass, entry)
    # Do not fail entry setup if the cloud alert endpoint is temporarily down.
    await coordinator.async_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "port": port,
        "sn": entry.data[CONF_SN],
        "coordinator": coordinator,
    }
    _LOGGER.info("360 camera %s registered on local live server port %s", entry.data[CONF_SN], port)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a 360 camera config entry and stop its stream/polling."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        domain_data = hass.data.get(DOMAIN)
        if isinstance(domain_data, dict):
            entry_data = domain_data.pop(entry.entry_id, None)
            coordinator = entry_data.get("coordinator") if isinstance(entry_data, dict) else None
            if coordinator is not None:
                await coordinator.async_shutdown()
        await hass.async_add_executor_job(LIVE_SERVER.unregister, str(entry.data[CONF_SN]))
    return unloaded
