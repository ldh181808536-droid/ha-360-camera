"""360 CN QUC account login (auto login + token minting).

The login request format matches the official 360 Smart Life Android app
(v3.1.6) after reverse engineering ``ClientAuthKey.initialize`` as called by
``SHAccountInit.initQihooAccount``: ``from=mpc_intellhome_and`` and
``msigkey=f1083656``.  The RSA public key is the same QUC default key baked
into ``libquc_crypto.so``.
"""

from __future__ import annotations

import base64
import json
import logging
import secrets
import time
import urllib.parse
from http.cookies import SimpleCookie
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    QUC_APP_NAME,
    QUC_APP_VERSION,
    QUC_FROM,
    QUC_METHOD,
    QUC_MSIGKEY,
    QUC_RSA_PUBKEY_B64,
    QUC_UI_VERSION,
    QUC_URL,
    QUC_USER_AGENT,
)
from .crypto import (
    compute_sig,
    decrypt_response,
    encrypt_key_material,
    encrypt_params,
    gen_key_material,
    md5_hex,
    rand_str,
)

_LOGGER = logging.getLogger(__name__)
_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=25)

# QUC error codes returned inside the encrypted `ret` payload.
_ERR_CAPTCHA = {5010, 5011}
_ERR_BAD_CREDENTIALS = {220, 222, 5000, 5009}


class QucLoginError(Exception):
    """Login failed; ``translation_key`` is used by the config flow UI."""

    def __init__(self, message: str, *, code: int | None = None, translation_key: str = "login_failed") -> None:
        super().__init__(message)
        self.code = code
        self.translation_key = translation_key


def build_login_params(
    username: str,
    password: str,
    m2: str,
    *,
    now_ms: str | None = None,
) -> dict[str, str]:
    """Build the encrypted QUC login param map (including ``sig``)."""
    ts = now_ms or str(int(time.time() * 1000))
    mid = md5_hex(f"mid:{m2}")
    android_id = md5_hex(f"androidid:{m2}")[:16]
    params: dict[str, str] = {
        "loginType": "801",
        "os_sdk_version": "android_30",
        "mid": mid,
        "quc_sdk_version": "v3.2.7",
        "mname": "Galaxy Tab Active Pro",
        "ua": "Dalvik/2.1.0 (Linux; U; Android 11; SM-T545 Build/RP1A.200720.012)",
        "os_manufacturer": "samsung",
        "mSystemVersion": "android 11",
        "head_type": "q",
        "os_board": "sdm710",
        "os_model": "SM-T545",
        "password": md5_hex(password),
        "quc_lang": "zh_CN",
        "sh": "1920.0",
        "vt_guid": ts,
        "is_keep_alive": "1",
        "from": QUC_FROM,
        "needDeviceCheck": "1",
        "oaid": "",
        "app": QUC_APP_NAME,
        "trace_id": f"src_and_1217_{ts}",
        "ui_ver": QUC_UI_VERSION,
        "method": QUC_METHOD,
        "res_mode": "1",
        "sw": "1200.0",
        "format": "json",
        "qh_id": "",
        "device_os": "android",
        "device_lang": "zh-CN",
        "sec_type": "bool",
        "v": QUC_APP_VERSION,
        "fields": "qid,username,nickname,loginemail,head_pic,mobile",
        "androidid": android_id,
        "username": username,
        "sdpi": "1.5",
    }
    params["sig"] = compute_sig(params, QUC_MSIGKEY)
    return params


def _response_cookies(resp: aiohttp.ClientResponse) -> dict[str, str]:
    """Collect cookies from aiohttp + raw Set-Cookie headers (lower-cased keys)."""
    result: dict[str, str] = {}
    try:
        for key, value in resp.cookies.items():
            result[key.lower()] = value.value if hasattr(value, "value") else str(value)
    except Exception:  # noqa: BLE001 - cookie parsing is best effort
        pass
    for header in resp.headers.getall("Set-Cookie", []):
        jar = SimpleCookie()
        try:
            jar.load(header)
        except Exception:  # noqa: BLE001
            continue
        for name, morsel in jar.items():
            result.setdefault(name.lower(), morsel.value)
    return result


def _extract_user(payload: dict[str, Any]) -> dict[str, Any]:
    for key in ("user", "data", "info", "userinfo"):
        value = payload.get(key)
        if isinstance(value, dict):
            # Some QUC responses nest one more level under data.user.
            if key == "data":
                for inner in ("user", "info", "userinfo"):
                    if isinstance(value.get(inner), dict):
                        return value[inner]
            return value
    return {}


def _qid_from_q(q: str) -> str:
    """Q is a (double) URL-encoded query string such as u=...&qid=123&..."""
    if not q:
        return ""
    try:
        decoded = urllib.parse.unquote(q)
        if "%3D" in decoded.upper() or "%26" in decoded.upper():
            decoded = urllib.parse.unquote(decoded)
        values = urllib.parse.parse_qs(decoded)
        return str((values.get("qid") or values.get("uid") or [""])[0])
    except Exception:  # noqa: BLE001
        return ""


async def async_login(
    hass: HomeAssistant, username: str, password: str, m2: str
) -> dict[str, str]:
    """Log in with 360 account + password and return tokens.

    Returns ``{"q", "t", "sid", "qid", "uid", "auth_b64", "username"}``.
    Raises :class:`QucLoginError` with a suitable translation key.
    """
    params = build_login_params(username, password, m2)
    a117 = gen_key_material()
    body = {
        "method": QUC_METHOD,
        "from": QUC_FROM,
        "device_lang": params["device_lang"],
        "quc_lang": params["quc_lang"],
        "trace_id": params["trace_id"],
        "parad": encrypt_params(params, a117),
        "key": encrypt_key_material(a117, QUC_RSA_PUBKEY_B64),
    }
    session = async_get_clientsession(hass)
    try:
        async with session.post(
            QUC_URL,
            data=body,
            headers={"User-Agent": QUC_USER_AGENT},
            timeout=_REQUEST_TIMEOUT,
        ) as resp:
            raw_text = await resp.text()
            cookies = _response_cookies(resp)
            content_type = resp.headers.get("Content-Type", "")
    except (aiohttp.ClientError, TimeoutError) as err:
        raise QucLoginError(f"无法连接 360 登录服务器: {err}", translation_key="cannot_connect") from err

    try:
        outer = json.loads(raw_text)
    except json.JSONDecodeError as err:
        raise QucLoginError(
            f"登录服务器返回非 JSON 响应 (HTTP {resp.status}, {content_type})",
            translation_key="cannot_connect",
        ) from err

    outer_errno = int(outer.get("errno", -1) or -1)
    ret_b64 = outer.get("ret")
    if outer_errno != 0 or not ret_b64:
        msg = str(outer.get("errmsg") or "360 登录失败")
        raise QucLoginError(msg, code=outer_errno, translation_key="login_failed")

    try:
        payload = json.loads(decrypt_response(ret_b64, a117).decode("utf-8"))
    except Exception as err:  # noqa: BLE001
        raise QucLoginError(f"无法解密登录响应: {err}", translation_key="login_failed") from err

    errno = int(payload.get("errno", -1) or -1)
    errmsg = str(payload.get("errmsg") or "")
    if errno != 0:
        _LOGGER.debug("360 QUC login rejected: errno=%s errmsg=%s", errno, errmsg)
        if errno in _ERR_BAD_CREDENTIALS:
            raise QucLoginError(errmsg or "账号或密码错误", code=errno, translation_key="invalid_auth")
        if errno in _ERR_CAPTCHA:
            raise QucLoginError(
                errmsg or "账号需要图形/滑块验证码，无法自动完成登录",
                code=errno,
                translation_key="captcha_required",
            )
        if errno in (108, 20000, 20005, 155000):
            raise QucLoginError(errmsg or "账号需要额外验证（邮箱激活/改密/动态密码）", code=errno, translation_key="extra_verification")
        raise QucLoginError(errmsg or f"登录失败 (errno={errno})", code=errno, translation_key="login_failed")

    user = _extract_user(payload)
    q = str(user.get("q") or cookies.get("q") or "")
    t = str(user.get("t") or cookies.get("t") or "")
    if not q or not t:
        _LOGGER.debug("360 QUC login ok but missing Q/T; payload keys=%s cookies=%s", list(payload), list(cookies))
        raise QucLoginError("登录成功但响应中没有 Q/T 凭证", translation_key="login_failed")

    qid = str(user.get("qid") or payload.get("qid") or "") or _qid_from_q(q)
    uid = qid or str(user.get("uid") or user.get("id") or "")
    sid = str(user.get("sid") or cookies.get("sid") or "")
    if not sid:
        # The app/cloud mostly relies on Q/T; keep a stable-format sid for parity.
        sid = f"qihu_{uid}_{int(time.time())}_{m2}_{secrets.token_hex(16)}"

    auth_obj = {"Q": q, "T": t, "sid": sid}
    auth_b64 = base64.b64encode(json.dumps(auth_obj, ensure_ascii=False).encode("utf-8")).decode("ascii")
    display_name = str(user.get("nickname") or user.get("username") or username)
    return {
        "q": q,
        "t": t,
        "sid": sid,
        "qid": qid,
        "uid": uid,
        "auth_b64": auth_b64,
        "username": display_name,
    }
