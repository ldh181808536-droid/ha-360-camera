"""Constants for the 360 Smart Life (CN) camera integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "qihoo360_camera"
NAME: Final = "360 智慧生活"
VERSION: Final = "1.1.1"
MANUFACTURER: Final = "360"
MODEL_DEFAULT: Final = "360 Camera"

# Config-entry data keys
CONF_USERNAME: Final = "username"
CONF_PASSWORD: Final = "password"
CONF_M2: Final = "m2"
CONF_AUTH_B64: Final = "auth_b64"
CONF_Q: Final = "q"
CONF_T: Final = "t"
CONF_SID: Final = "sid"
CONF_QID: Final = "qid"
CONF_UID: Final = "uid"
CONF_PRODUCT_KEY: Final = "product_key"
CONF_SN: Final = "sn"
CONF_CAMERA_NAME: Final = "camera_name"
CONF_PRODUCT_NAME: Final = "product_name"
CONF_ONLINE_STATUS: Final = "online_status"

# 360 CN cloud API (homeadr / 360 Smart Life Android app v3.1.6)
APP_KEY: Final = "homeadr"
APP_SECRET: Final = "qihu_adr_342ewxfsdf2030axzcweaxcznv3284242z_360"
APP_VER: Final = "3.1.6"
CLOUD_API: Final = "https://app.home.360.cn"

# 360 QUC account login (reverse-engineered from 360 Smart Life Android 3.1.6)
# Values verified against https://passport.360.cn/request.php: with this
# from + sigKey, a dummy credential is accepted by the signature check and the
# server returns 5009 "账号或密码错误" instead of 5012 "无效的请求".
QUC_URL: Final = "https://passport.360.cn/request.php"
QUC_FROM: Final = "mpc_intellhome_and"
QUC_MSIGKEY: Final = "f1083656"
QUC_METHOD: Final = "UserIntf.login"
QUC_APP_NAME: Final = "360智慧生活"
QUC_APP_VERSION: Final = "3.1.6"
QUC_UI_VERSION: Final = "4.4.6-alert-ui"
QUC_RSA_PUBKEY_B64: Final = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQC9oNZHDXyGxNNfBhfk/+WAtjVE"
    "T1sLWQraDBLHd0821Ow4yp6p+zvHB6yXSUEt2/lLVW7Q0/RVHuxnwtg6cKYdDInqM"
    "znSLIKjXPkd6Dfft8nz8vkOdSUlzQtE3T4dvaagbH76lBGB2wuLNOV0D2UcUyv"
    "Ru2puKtYjgDNm/O0apQIDAQAB"
)
QUC_USER_AGENT: Final = "SmartHome/3.1.6"

# Live stream defaults (mirror the standalone cnlive/server.py)
DEFAULT_IDLE_TIMEOUT: Final = 15.0
FFMPEG_BIN_ENV: Final = "FFMPEG_BIN"

# Cloud alert polling (the mobile app uses push channels; HA polls the cloud API)
ALERT_POLL_INTERVAL: Final = 30
ALERT_SEEN_LIMIT: Final = 200
ALERT_STORE_VERSION: Final = 1
ALERT_PUSH_SERVICE: Final = "push_hub.send"
