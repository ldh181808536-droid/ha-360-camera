"""Cloud alert polling for 360 Smart Life cameras.

360's mobile app receives notifications through 360 Push / Getui and the
Android vendor push channels (HMS, Xiaomi, OPPO, vivo, Honor).  Those channels
are not available to a Home Assistant integration, so this module polls the
same cloud message list that the app reads after a push arrives:

    GET https://app.home.360.cn/v2/message/list

New message IDs are deduplicated with a persistent Store and dispatched as:
  * a ``qihoo360_camera_alert`` bus event
  * an event entity signal (so automations can use event.received)
  * a notification through the existing ``push_hub.send`` service
"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    ALERT_POLL_INTERVAL,
    ALERT_PUSH_SERVICE,
    ALERT_SEEN_LIMIT,
    ALERT_STORE_VERSION,
    CONF_AUTH_B64,
    CONF_CAMERA_NAME,
    CONF_M2,
    CONF_PRODUCT_KEY,
    CONF_SID,
    CONF_SN,
    DOMAIN,
)
from .godsees.cloud import BotslabCloud

_LOGGER = logging.getLogger(__name__)

# Event names used when the cloud item has no human-readable title.
EVENT_TYPE_NAMES: dict[str, str] = {
    "HumanMotion": "有人出现",
    "HumanApproach": "有人靠近",
    "HumanStay": "有人逗留",
    "HumanPass": "有人经过",
    "Person": "检测到人",
    "DecibelDetected": "较大声响",
    "CryDetected": "婴儿哭声",
    "Animal": "检测到动物",
    "Pet": "检测到宠物",
    "DoorbellCall": "门铃呼叫",
    "DoorbellRing": "门铃响",
    "DoorbellNotify": "门铃通知",
    "Package": "检测到包裹",
    "Parcel": "检测到包裹",
    "Vehicle": "检测到车辆",
    "VehicleDetect": "检测到车辆",
    "VehicleMovement": "车辆移动",
    "AreaBreakIn": "区域入侵",
    "AreaLeaving": "离开区域",
    "FrameChange": "画面变化",
    "PictureChange": "画面变化",
    "LowPowerAlarm": "低电量告警",
    "SosSnapshot": "紧急呼叫",
    "CollisionSnapshot": "碰撞抓拍",
    "Pass": "有人经过",
    "Waring": "告警",
    "Other": "其他告警",
}

# All keys an event entity advertises.  Unknown cloud event types are mapped
# to "Other" so the entity always accepts the trigger.
EVENT_KEYS: list[str] = list(EVENT_TYPE_NAMES)


def signal_for(sn: str) -> str:
    """Return the dispatcher signal used for a camera's new alerts."""
    return f"{DOMAIN}_alert_{sn}"


def _local_time(ctime: int) -> str:
    if not ctime:
        return ""
    dt = datetime.fromtimestamp(ctime, tz=timezone.utc)
    return dt_util.as_local(dt).strftime("%Y-%m-%d %H:%M:%S")


def _parse_item(
    item: dict[str, Any], sn: str, camera_name: str
) -> dict[str, Any] | None:
    """Convert one cloud message into a flat alert dict, or None if filtered."""
    if not isinstance(item, dict):
        return None
    td = item.get("tdata")
    if not isinstance(td, dict):
        return None
    device_name = str(td.get("device_name") or "")
    if device_name != sn:
        return None
    alert_id = str(item.get("id") or "")
    if not alert_id:
        return None
    raw_type = str(td.get("event_type") or item.get("tname") or "")
    suffix = raw_type.rsplit(".", 1)[-1] if raw_type else "Other"
    if suffix not in EVENT_TYPE_NAMES:
        suffix = "Other"
    title = str(td.get("title") or EVENT_TYPE_NAMES[suffix])
    ctime = int(td.get("ctime") or 0)
    return {
        "id": alert_id,
        "title": title,
        "event_type": raw_type,
        "event_key": suffix,
        "event_name": EVENT_TYPE_NAMES[suffix],
        "ctime": ctime,
        "time": _local_time(ctime),
        "device_name": device_name,
        "device_title": str(td.get("author") or camera_name),
        "level": str(td.get("level") or ""),
    }


class AlertCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll the 360 cloud message list and dispatch newly arrived alerts."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._entry = entry
        self._sn = str(entry.data[CONF_SN])
        self._camera_name = str(entry.data.get(CONF_CAMERA_NAME) or self._sn)
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} alerts {self._sn}",
            update_interval=self._random_interval(),
        )
        self._store: Store[dict[str, Any]] = Store(
            hass, ALERT_STORE_VERSION, f"{DOMAIN}.alerts_{entry.entry_id}"
        )
        self._seen_ids: list[str] = []
        self._initialized = False
        self._store_loaded = False
        self._startup_baseline_pending = True
        self._last_alert: dict[str, Any] | None = None
        self.data = {"last_alert": None}

    @staticmethod
    def _random_interval() -> timedelta:
        """在基准间隔的 70%~150% 之间随机取值，避免固定频率轮询云端。"""
        return timedelta(seconds=random.randint(int(ALERT_POLL_INTERVAL * 0.7), int(ALERT_POLL_INTERVAL * 1.5)))

    async def _async_update_data(self) -> dict[str, Any]:
        self.update_interval = self._random_interval()
        if not self._store_loaded:
            stored = await self._store.async_load()
            if isinstance(stored, dict):
                self._seen_ids = [str(x) for x in stored.get("seen_ids") or []]
                self._last_alert = stored.get("last_alert") or None
                self._initialized = bool(stored.get("initialized"))
            self._store_loaded = True

        try:
            result = await self.hass.async_add_executor_job(self._fetch_messages)
        except Exception as err:  # noqa: BLE001
            raise UpdateFailed(f"360 message/list failed: {err}") from err

        if not isinstance(result, dict) or result.get("code") != 0:
            raise UpdateFailed(f"360 message/list unexpected response: {str(result)[:300]}")

        data = result.get("data") or {}
        items = data.get("items") if isinstance(data, dict) else None
        alerts: list[dict[str, Any]] = []
        if isinstance(items, list):
            for item in items:
                alert = _parse_item(item, self._sn, self._camera_name)
                if alert is not None:
                    alerts.append(alert)

        if not alerts:
            self._startup_baseline_pending = False
            return {"last_alert": self._last_alert}

        if self._startup_baseline_pending or not self._initialized:
            # First successful poll after startup: merge existing alerts into
            # the seen set without replaying any old push, even if the store
            # is missing or was not flushed before a restart.
            seen = set(self._seen_ids)
            for alert in alerts:
                if alert["id"] not in seen:
                    seen.add(alert["id"])
                    self._seen_ids.append(alert["id"])
            self._seen_ids = self._seen_ids[-ALERT_SEEN_LIMIT:]
            self._last_alert = max(alerts, key=lambda a: (a["ctime"], a["id"]))
            self._initialized = True
            self._startup_baseline_pending = False
            await self._async_save()
            _LOGGER.info(
                "360 camera %s alert poll startup baseline: %d existing message(s), no replay",
                self._sn,
                len(alerts),
            )
            return {"last_alert": self._last_alert}

        seen = set(self._seen_ids)
        new_alerts = [a for a in alerts if a["id"] not in seen]
        new_alerts.sort(key=lambda a: (a["ctime"], a["id"]))
        if new_alerts:
            # Avoid a notification storm if the integration was offline for a long time.
            for alert in new_alerts[-10:]:
                await self._async_dispatch_alert(alert)
            for alert in new_alerts:
                if alert["id"] not in seen:
                    seen.add(alert["id"])
                    self._seen_ids.append(alert["id"])
            self._seen_ids = self._seen_ids[-ALERT_SEEN_LIMIT:]
            latest = max(alerts, key=lambda a: (a["ctime"], a["id"]))
            self._last_alert = latest
            await self._async_save()
            self.data = {"last_alert": self._last_alert}
        return {"last_alert": self._last_alert}

    def _fetch_messages(self) -> dict[str, Any]:
        data = self._entry.data
        cloud = BotslabCloud(
            str(data[CONF_AUTH_B64]),
            str(data[CONF_M2]),
            sid=str(data.get(CONF_SID) or ""),
        )
        return cloud._get("/v2/message/list", {})  # noqa: SLF001

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "initialized": self._initialized,
                "seen_ids": self._seen_ids[-ALERT_SEEN_LIMIT:],
                "last_alert": self._last_alert,
            }
        )

    async def _async_dispatch_alert(self, alert: dict[str, Any]) -> None:
        _LOGGER.info(
            "360 camera %s new alert: %s (%s) at %s",
            self._sn,
            alert["title"],
            alert["event_type"],
            alert["time"],
        )
        payload = {
            **alert,
            "sn": self._sn,
            "camera_name": self._camera_name,
            "entry_id": self._entry.entry_id,
        }
        self.hass.bus.async_fire(f"{DOMAIN}_alert", payload)
        async_dispatcher_send(self.hass, signal_for(self._sn), alert)

        if not self.hass.services.has_service(*ALERT_PUSH_SERVICE.split(".", 1)):
            _LOGGER.warning(
                "push_hub.send is not available; alert for %s was not pushed",
                self._sn,
            )
            return

        title = f"360 摄像头：{alert['title']}"
        message = (
            f"{alert['device_title']}：{alert['title']}\n"
            f"时间：{alert['time']}\n"
            f"类型：{alert['event_type'] or alert['event_key']}"
        )
        domain, service = ALERT_PUSH_SERVICE.split(".", 1)
        try:
            await self.hass.services.async_call(
                domain,
                service,
                {
                    "title": title,
                    "message": message,
                    "data": {
                        "tag": f"{DOMAIN}_{self._sn}",
                        "group": "360 摄像头告警",
                    },
                },
                blocking=True,
            )
        except HomeAssistantError as err:
            _LOGGER.warning("Failed to push 360 alert via %s: %s", ALERT_PUSH_SERVICE, err)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected error pushing 360 alert via %s", ALERT_PUSH_SERVICE)
