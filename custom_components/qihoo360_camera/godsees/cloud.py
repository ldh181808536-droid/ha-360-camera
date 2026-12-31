"""360 智慧生活 CN 云端接口（homeadr + 抓包会话）——直播链路用。"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import string
import time

from ._http import DEFAULT_HTTP, Http

APP_KEY = "homeadr"
APP_SECRET = "qihu_adr_342ewxfsdf2030axzcweaxcznv3284242z_360"
APP_VER = "3.1.6"
API = "https://app.home.360.cn"
_AN = string.ascii_letters + string.digits


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def _rnd(n: int) -> str:
    return "".join(secrets.choice(_AN) for _ in range(n))


class BotslabCloud:
    """同步的 CN 云端客户端：get_keys / wake。"""

    def __init__(self, auth_b64: str, m2: str, *, sid: str = "", http: Http | None = None) -> None:
        self._auth = auth_b64  # 原样保存 HAR 里的 jws base64 载荷（含 Q/T/sid）
        self._m2 = m2
        self._sid = sid
        self._http = http or DEFAULT_HTTP

    def _common(self) -> dict[str, str]:
        ts, no = str(int(time.time())), _rnd(20)
        return {
            "ci_net": "WIFI", "ci_lang": "zh-Hans", "ci_tz": "UTC+8", "ci_osver": "27.2.1",
            "appver": APP_VER, "appch": "app_store", "ci_cy": "CN", "app_type_id": "2",
            "m2": self._m2, "sign_ts": ts, "sign_no": no, "appkey": APP_KEY,
            "ci_model": "iPhone 14 Pro", "appflag": "online", "ci_brand": "apple",
            "sign": _md5(APP_KEY + self._m2 + ts + no + APP_SECRET),
        }

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": "jws " + self._auth, "User-Agent": "SmartHome/3.1.6"}

    def _get(self, path: str, extra: dict[str, str]) -> dict:
        return self._http.get_json(API + path, params={**self._common(), **extra},
                                   headers=self._auth_headers())

    def get_keys(self, product_key: str, sn: str) -> dict:
        r = self._get("/v1/iot/camera/get_keys",
                      {"product_key": product_key, "device_name": sn, "sn": sn})
        if r.get("code") != 0:
            raise RuntimeError(f"get_keys failed: {json.dumps(r)[:200]}")
        d = r["data"]
        keys = {int(next(iter(k))): next(iter(k.values())) for k in d["secret_keys"]}
        return {"license": d["license"], "secret_interval": d.get("secret_interval"), "keys": keys}

    def device_list(self) -> dict:
        return self._get("/v1/iot/device/list", {})

    def wake(self, product_key: str, sn: str, identifier: str = "WakeUp",
             inp: dict | None = None) -> dict:
        form = {"product_key": product_key, "device_name": sn,
                "identifier": identifier, "input": json.dumps(inp or {})}
        return self._http.post_json(API + "/v1/iot/device/invoke_service",
                                    params=self._common(), data=form,
                                    headers=self._auth_headers())


    def set_property(self, product_key: str, sn: str, properties: dict) -> dict:
        """Set TSL properties (e.g. {"ClarityMode": 8} for 4K)."""
        form = {"product_key": product_key, "device_name": sn,
                "items": json.dumps(properties)}
        return self._http.post_json(API + "/v1/iot/device/set_property",
                                    params=self._common(), data=form,
                                    headers=self._auth_headers())
