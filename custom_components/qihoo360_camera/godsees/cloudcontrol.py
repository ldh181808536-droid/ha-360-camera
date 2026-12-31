"""360 CN cloud_control 配置（默认用已从 HAR 解密出的路由）。"""

from __future__ import annotations

from ._http import DEFAULT_HTTP, Http

# HAR1 中 cloudcontrol.live.360.cn/sdk 解密得到的 CN net 配置
CN_NET = {
    "tunnel_servers": ["106.39.219.205", "106.39.219.204", "42.236.20.205",
                       "42.236.20.217", "221.130.199.132", "221.130.199.193"],
    "tunnel_port": 80,
    "tcp_tracker": ("tcptracker.live.360.cn", 80),
    "use_p2p": False,
}


def get_servers(region: str = "cn", *, http: Http = DEFAULT_HTTP) -> dict:
    return CN_NET
