"""Temporary one-shot cleanup of stale Xiaomi Home cached devices."""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import device_registry, entity_registry

_LOGGER = logging.getLogger(__name__)

STALE_DIDS = ("93043228", "81142315")


async def async_cleanup_xiaomi_devices(hass: HomeAssistant, call: ServiceCall) -> dict:
    """Remove stale devices from xiaomi_home cache + HA registries (no reload)."""
    result: dict = {"removed_cache_keys": [], "removed_entities": [], "removed_devices": [], "clients_popped": []}
    xd = hass.data.get("xiaomi_home") or {}
    storage = xd.get("miot_storage")
    x_entries = hass.config_entries.async_entries("xiaomi_home")

    if storage is not None:
        for x_entry in x_entries:
            uid = str(x_entry.data.get("uid") or "")
            cloud = str(x_entry.data.get("cloud_server") or "")
            if not uid or not cloud:
                continue
            name = f"{uid}_{cloud}"
            cache = await storage.load_async(domain="miot_devices", name=name, type_=dict)
            if isinstance(cache, dict):
                for key in list(cache.keys()):
                    if any(did in str(key) for did in STALE_DIDS):
                        result["removed_cache_keys"].append(str(key))
                        cache.pop(key, None)
                await storage.save_async(domain="miot_devices", name=name, data=cache)
                result["cache_remaining"] = len(cache)

        for entry_id, client in (xd.get("miot_clients") or {}).items():
            client_cache = getattr(client, "_device_list_cache", None)
            if isinstance(client_cache, dict):
                for key in list(client_cache.keys()):
                    if any(did in str(key) for did in STALE_DIDS):
                        client_cache.pop(key, None)
                        result["clients_popped"].append(f"{entry_id}:{key}")

    er = entity_registry.async_get(hass)
    dr = device_registry.async_get(hass)
    for entry in list(er.entities.values()):
        uid = str(entry.unique_id or "")
        if any(did in uid for did in STALE_DIDS):
            er.async_remove(entry.entity_id)
            result["removed_entities"].append(entry.entity_id)
    for device in list(dr.devices.values()):
        ident = str(device.identifiers)
        if any(did in ident for did in STALE_DIDS):
            dr.async_remove_device(device.id)
            result["removed_devices"].append(device.id)

    hass.services.async_remove("qihoo360_camera", "cleanup_xiaomi_devices")
    return result
