"""Relay-session scheduler for 360 CN (license.live.360.cn + g-iot.live.360.cn/substream)."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import time

from ._http import DEFAULT_HTTP, Http

_LOGGER = logging.getLogger(__name__)

URLSIGN_SECRET = "116c46e0b026742bf177b200d31670c3"
LICENSE_HOST = "https://license.live.360.cn"
SCHEDULE_HOST = "https://g-iot.live.360.cn"
SCHEDULE_PATH = "/substream"


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def get_relay_sign(region: str, license_: dict, sn: str, *, http: Http = DEFAULT_HTTP) -> dict:
    """POST /Device/getRelaySign (CN 版 body 与 urlsign 算法按真机抓包)。"""
    now = int(time.time())
    params = {
        "ostype": "iOS",
        "product_id": license_["product_id"],
        "reg_time": str(now),
        "sid": f"preSession_{sn}_{int(now * 1000)}",
        "sn": sn,
        "ts": str(now),
        "ver": "0.0.0.0",
    }
    urlsign = _md5("".join(f"{k}={params[k]}" for k in sorted(params)) + URLSIGN_SECRET)
    headers = {
        "auth-time": str(license_["auth_time"]),
        "rand-num": str(license_["rand_num"]),
        "authorization": license_["authorization"],
        "User-Agent": "netsdk",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    r = http.post_json(f"{LICENSE_HOST}/Device/getRelaySign", params={"urlsign": urlsign},
                       data=params, headers=headers)
    if r.get("errno") not in (0, None):
        raise RuntimeError(f"getRelaySign failed: {json.dumps(r)[:200]}")
    return r.get("data", {})


def relay_sign(params: dict[str, str]) -> str:
    return _md5("".join(f"{k}__{v}" for k, v in sorted(params.items())))


def _decode_substream(body: str) -> dict:
    clean = body[:3] + body[6:]
    return json.loads(base64.b64decode(clean + "=" * (-len(clean) % 4)))


def build_substream_url(region: str, sn: str, product_id: str, sname: str, usign: str,
                        *, seq: int = 1, stream_suffix: str = "01", userid: str = "10010") -> str:
    tms = int(time.time() * 1000)
    sid = f"shedule_{seq}_{product_id}_{sn}_{tms}_1"
    core = {"channel": sname, "dtype": "non", "sid": sid, "sn": f"{sn}_01_{stream_suffix}",
            "stype": "auto", "ts": str(tms), "userid": userid or "10010"}
    q = {**core, "_deviceid": sn, "_ostype": "2", "_ver": "2", "_streamtype": "all",
         "_sdk_ver": "2", "_delay": "0", "_usign": usign, "_sign": relay_sign(core)}
    return f"{SCHEDULE_HOST}{SCHEDULE_PATH}?" + "&".join(f"{k}={v}" for k, v in q.items())


def schedule_relay(region: str, license_: dict, sn: str, product_key: str, *,
                   userid: str = "", http: Http = DEFAULT_HTTP) -> dict:
    rs = get_relay_sign(region, license_, sn, http=http)
    usign, sname = rs["sign"], rs.get("sname", product_key)
    body = http.get_text(
        build_substream_url(region, sn, license_["product_id"], sname, usign, userid=userid),
        headers={"User-Agent": "netsdk"})
    j = _decode_substream(body)
    if j.get("errcode") != 0 or not j.get("auth_key"):
        raise RuntimeError(f"substream failed: {j.get('errcode')}")
    _srvs = [s for s in j.get("servers", []) if s]
    _idx = int(os.environ.get("RELAY_SRV", "0")) % max(1, len(_srvs))
    srv = _srvs[_idx] if _srvs else ""
    host, _, port = srv.partition(":")
    return {"relay": (host, int(port or 80)), "ukey": j["auth_key"], "cluster": j.get("cluster_id"),
            "stream_id": j.get("sn"), "channel": sname, "usign": usign,
            "product_id": license_["product_id"]}


def build_start_relay_url(region: str, sn: str, sname: str, usign: str, stream_id: str,
                          *, userid: str = "") -> str:
    tms = int(time.time() * 1000)
    core = {"channel": sname, "dtype": "non", "sid": f"{stream_id}_bf", "sn": f"{sn}_01_01",
            "stype": "auto", "ts": str(tms), "userid": userid or "10010"}
    q = {**core, "_deviceid": sn, "_ostype": "2", "_ver": "2", "_streamtype": "all",
         "_sdk_ver": "2", "_delay": "0", "_usign": usign, "_sign": relay_sign(core)}
    return f"{SCHEDULE_HOST}{SCHEDULE_PATH}?" + "&".join(f"{k}={v}" for k, v in q.items())


def start_relay(region: str, sn: str, sname: str, usign: str, stream_id: str,
                *, userid: str = "", http: Http = DEFAULT_HTTP) -> dict:
    url = build_start_relay_url(region, sn, sname, usign, stream_id, userid=userid)
    try:
        return _decode_substream(http.get_text(url, headers={"User-Agent": "netsdk"}))
    except (ValueError, OSError) as err:
        _LOGGER.debug("start_relay (_bf) failed for %s: %s", sn, err)
        return {}


def register_viewer(region: str, sn: str, product_id: str, sname: str, usign: str,
                    machine_id: str, *, userid: str = "", http: Http = DEFAULT_HTTP) -> bool:
    url = build_substream_url(region, sn, product_id, sname, usign, seq=2,
                              stream_suffix=machine_id, userid=userid)
    try:
        j = _decode_substream(http.get_text(url, headers={"User-Agent": "netsdk"}))
    except (ValueError, OSError) as err:
        _LOGGER.debug("schedule_2 register failed for %s: %s", sn, err)
        return False
    return j.get("errcode") == 0
