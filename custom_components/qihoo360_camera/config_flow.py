"""Config flow: 360 account/password login -> pick a camera -> create entry."""

from __future__ import annotations

import base64
import json
import logging
import uuid
from typing import Any
from urllib.parse import parse_qs, unquote

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .const import (
    CONF_AUTH_B64,
    CONF_CAMERA_NAME,
    CONF_M2,
    CONF_ONLINE_STATUS,
    CONF_PASSWORD,
    CONF_PRODUCT_KEY,
    CONF_PRODUCT_NAME,
    CONF_Q,
    CONF_QID,
    CONF_SID,
    CONF_SN,
    CONF_T,
    CONF_UID,
    CONF_USERNAME,
    DOMAIN,
    NAME,
)
from .godsees.cloud import BotslabCloud
from .quc_login import QucLoginError, async_login

_LOGGER = logging.getLogger(__name__)

_ERROR_KEYS = {
    "invalid_auth",
    "captcha_required",
    "cannot_connect",
    "extra_verification",
    "login_failed",
    "no_cameras",
    "unknown",
}


async def _fetch_devices(auth_b64: str, m2: str, sid: str) -> list[dict[str, Any]]:
    """Blocking call: fetch the 360 device list with a freshly minted token."""
    cloud = BotslabCloud(auth_b64, m2, sid=sid)
    result = cloud.device_list()
    if not isinstance(result, dict) or result.get("code") != 0:
        raise RuntimeError(f"device/list failed: {str(result)[:300]}")
    data = result.get("data") or {}
    devices = data.get("devices") if isinstance(data, dict) else None
    if not isinstance(devices, list):
        raise RuntimeError(f"device/list unexpected data: {str(result)[:300]}")
    return devices


def _is_camera(device: dict[str, Any]) -> bool:
    if str(device.get("category_key") or "").lower() == "camera":
        return True
    if str(device.get("category_name") or "") == "摄像机":
        return True
    if device.get("product_type") == 2:
        return True
    text = f"{device.get('device_title', '')} {device.get('product_name', '')}"
    return "摄像" in text or "camera" in text.lower()


def _parse_auth_token(auth_b64: str, m2: str) -> dict[str, str]:
    """Parse a pre-obtained token (advanced/fallback path) into the same auth dict."""
    raw = json.loads(base64.b64decode(auth_b64))
    if not isinstance(raw, dict) or not raw.get("Q") or not raw.get("T") or not raw.get("sid"):
        raise ValueError("auth_b64 must decode to JSON with Q/T/sid")
    q, t, sid = str(raw["Q"]), str(raw["T"]), str(raw["sid"])
    qs = parse_qs(unquote(q))
    qid = (qs.get("qid") or [""])[0]
    uid = qid
    if not uid:
        parts = sid.split("_")
        if len(parts) > 1:
            uid = parts[1]
    if not uid:
        raise ValueError("cannot derive uid from token")
    return {"q": q, "t": t, "sid": sid, "qid": qid or uid, "uid": uid, "auth_b64": auth_b64}


class Qihoo360ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for 360 Smart Life cameras."""

    VERSION = 1

    def __init__(self) -> None:
        self._username: str = ""
        self._password: str = ""
        self._m2: str = ""
        self._auth: dict[str, str] = {}
        self._cameras: list[dict[str, Any]] = []

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Ask for 360 account credentials and perform automatic login."""
        errors: dict[str, str] = {}
        if user_input is not None:
            username = str(user_input.get(CONF_USERNAME) or "").strip()
            password = str(user_input.get(CONF_PASSWORD) or "")
            token_b64 = str(user_input.get("auth_b64") or "").strip()
            token_m2 = str(user_input.get("token_m2") or "").strip().upper()
            auth: dict[str, str] | None = None
            m2 = str(uuid.uuid4()).upper()
            if token_b64:
                if not token_m2:
                    errors["base"] = "login_failed"
                else:
                    try:
                        auth = _parse_auth_token(token_b64, token_m2)
                    except Exception:  # noqa: BLE001
                        _LOGGER.warning("Invalid auth_b64 token supplied", exc_info=True)
                        errors["base"] = "login_failed"
                    else:
                        m2 = token_m2
                        username = username or "token"
            elif not username or not password:
                errors["base"] = "invalid_auth"
            else:
                try:
                    auth = await async_login(self.hass, username, password, m2)
                except QucLoginError as err:
                    key = err.translation_key if err.translation_key in _ERROR_KEYS else "login_failed"
                    _LOGGER.warning("360 login failed: %s (code=%s)", err, err.code)
                    errors["base"] = key
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Unexpected error during 360 login")
                    errors["base"] = "unknown"

            if auth is not None:
                try:
                    devices = await self.hass.async_add_executor_job(
                        _fetch_devices, auth["auth_b64"], m2, auth["sid"]
                    )
                except Exception as err:  # noqa: BLE001
                    _LOGGER.exception("Failed to fetch 360 device list: %s", err)
                    errors["base"] = "cannot_connect"
                else:
                    cameras = [d for d in devices if isinstance(d, dict) and _is_camera(d) and d.get("device_name")]
                    if not cameras:
                        errors["base"] = "no_cameras"
                    else:
                        self._username = username
                        self._password = password
                        self._m2 = m2
                        self._auth = auth
                        # Prefer online cameras first, preserving the cloud order otherwise.
                        self._cameras = sorted(
                            cameras, key=lambda d: 0 if str(d.get("online_status")).lower() == "online" else 1
                        )
                        return await self.async_step_select()

        schema = vol.Schema(
            {
                vol.Optional(CONF_USERNAME): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
                ),
                vol.Optional(CONF_PASSWORD): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
                vol.Optional("auth_b64"): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT, multiline=True)
                ),
                vol.Optional("token_m2"): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_select(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Let the user pick which camera to add."""
        options: dict[str, str] = {}
        for device in self._cameras:
            sn = str(device["device_name"])
            title = str(device.get("device_title") or device.get("product_name") or sn)
            model = str(device.get("product_name") or "")
            status = "在线" if str(device.get("online_status")).lower() == "online" else "离线"
            label = f"{title} · {model} ({status})" if model and model != title else f"{title} ({status})"
            options[sn] = label

        if user_input is not None:
            sn = str(user_input[CONF_SN])
            chosen = next((d for d in self._cameras if str(d.get("device_name")) == sn), None)
            if chosen is None:
                return await self.async_step_select()
            await self.async_set_unique_id(sn)
            self._abort_if_unique_id_configured()
            title = str(chosen.get("device_title") or chosen.get("product_name") or sn)
            data = {
                CONF_USERNAME: self._username,
                CONF_PASSWORD: self._password,
                CONF_M2: self._m2,
                CONF_AUTH_B64: self._auth["auth_b64"],
                CONF_Q: self._auth.get("q", ""),
                CONF_T: self._auth.get("t", ""),
                CONF_SID: self._auth.get("sid", ""),
                CONF_QID: self._auth.get("qid", ""),
                CONF_UID: self._auth.get("uid", ""),
                CONF_PRODUCT_KEY: str(chosen.get("product_key") or ""),
                CONF_SN: sn,
                CONF_CAMERA_NAME: title,
                CONF_PRODUCT_NAME: str(chosen.get("product_name") or title),
                CONF_ONLINE_STATUS: str(chosen.get("online_status") or ""),
            }
            return self.async_create_entry(title=f"{NAME} {title}", data=data)

        schema = vol.Schema({vol.Required(CONF_SN): vol.In(options)})
        return self.async_show_form(step_id="select", data_schema=schema)

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> FlowResult:
        """Re-authenticate an existing entry (when token expires / password changes)."""
        self._reauth_entry_id = self.context.get("entry_id")
        self._username = str(entry_data.get(CONF_USERNAME) or "")
        self._m2 = str(entry_data.get(CONF_M2) or str(uuid.uuid4()).upper())
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            password = str(user_input[CONF_PASSWORD])
            try:
                auth = await async_login(self.hass, self._username, password, self._m2)
            except QucLoginError as err:
                errors["base"] = err.translation_key if err.translation_key in _ERROR_KEYS else "login_failed"
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Unexpected error during 360 reauth")
                errors["base"] = "unknown"
            else:
                entry = self.hass.config_entries.async_get_entry(self._reauth_entry_id)
                if entry is not None:
                    new_data = {
                        **entry.data,
                        CONF_PASSWORD: password,
                        CONF_AUTH_B64: auth["auth_b64"],
                        CONF_Q: auth.get("q", ""),
                        CONF_T: auth.get("t", ""),
                        CONF_SID: auth.get("sid", ""),
                        CONF_QID: auth.get("qid", ""),
                        CONF_UID: auth.get("uid", ""),
                    }
                    self.hass.config_entries.async_update_entry(entry, data=new_data)
                    await self.hass.config_entries.async_reload(entry.entry_id)
                    return self.async_abort(reason="reauth_successful")
                return self.async_abort(reason="reauth_failed")

        schema = vol.Schema(
            {
                vol.Required(CONF_PASSWORD): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                )
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            description_placeholders={"username": self._username},
            errors=errors,
        )
