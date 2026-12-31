# ha-360-camera

把 **360 智慧生活（CN 版）** 的家用摄像头接入 **Home Assistant** 的自定义集成：在 HA 里输入 360 账号密码即可自动登录、拉取设备列表、创建 `camera` 实体，并按需出流（打开页面/调用直播时才连接，关闭后自动停流，不常驻）。

> 仅用于自己账号下的设备。请遵守 360 用户协议及当地法律法规，不要用于任何未授权访问。

## 这个项目干什么

- 解决“360 智慧生活 App 里的摄像头画面无法直接进 HA”的问题。
- HA 配置流程里输入 360 账号（手机号/邮箱/用户名）和密码，集成自动完成登录，不需要手工抓包、不依赖模拟器/Frida。
- 登录后从 360 云端拉取该账号下的设备，过滤出摄像头，让你选择要接入的设备。
- 在 HA 中生成标准的 `camera` 实体（支持 `stream`），可配合 Picture Entity / WebRTC / Frigate 等使用。
- **按需出流**：集成内嵌一个只监听 `127.0.0.1` 的临时 HTTP 服务；HA 的 `stream` 组件访问时才启动 360 租约和 `ffmpeg`，没有客户端 15 秒后自动停止，不占带宽、不 24 小时在线。
- **动态告警**：每 30 秒轮询 360 云端消息列表，发现新增的“有人出现 / 较大声响 / 婴儿哭声 / 门铃呼叫”等告警后生成 `event` 实体、更新最近告警 `sensor`，并通过 `push_hub.send` 推送标题、设备、时间和事件类型。

## 它是如何工作的

整体链路：

```
360 智慧生活 App / HA 配置流程
        │  ① QUC 登录（RSA + 3DES + MD5 签名）
        ▼
passport.360.cn/request.php ──► 拿到 Q / T / sid / qid（组装成 auth_b64）
        │  ② 设备列表
        ▼
app.home.360.cn（homeadr API）──► 摄像头 product_key / sn / uid
        │  ③ 用户选中摄像头，保存 config entry
        ▼
Home Assistant 自定义集成 qihoo360_camera
        │  camera 实体 stream_source()
        ▼
内嵌按需 HTTP 服务 127.0.0.1:<随机端口>/live/<sn>.ts
        │  ④ 首次请求才启动 godsees.LiveEngine
        ├── 云端申请直播租约（get_keys / 调度 / 隧道信令）
        ├── TCP 隧道接收摄像机 H.265 + AAC 裸流
        └── ffmpeg：源 HEVC + AAC → 原分辨率 H.264 + AAC，封装 MPEG-TS
        ▼
HA stream / HLS → 浏览器/卡片播放
```

### 1. 自动登录（QUC 协议，纯 Python 实现）

- 360 智慧生活 CN 版的账号登录走 QUC：`passport.360.cn/request.php`，方法 `UserIntf.login`，来源标识 `from=mpc_intellhome_and`，签名密钥从 App 运行时堆内存中确认（见 `custom_components/qihoo360_camera/const.py`）。
- 密码按协议做 MD5 后，把登录参数和签名用随机生成的 3DES 密钥加密；3DES 密钥再用 360 的 RSA 公钥加密，随请求一起提交。核心代码在 `crypto.py` 和 `quc_login.py`，只依赖 Python 标准库和 HA 自带的 `cryptography`，不依赖 `pycryptodome`。
- 登录成功后从响应和 Cookie 中取 `Q`、`T`、`sid`，从 `Q` 中解析 `qid` 作为 `uid`，并组装 `auth_b64 = base64({"Q","T","sid"})`。
- 常见错误码已映射为中文提示：账号/密码错误、需要图形验证码、需要邮箱激活/改密/动态密码等。
- **兜底方式**：如果账号被要求验证码，可以在配置界面“高级”里粘贴已有的 `auth_b64` 和对应的 `m2`（两项同时填写），跳过登录直接拉设备。

### 2. 设备列表与直播

- 设备列表：`app.home.360.cn` 的 `device/list`，请求签名由 `godsees/cloud.py` 中的 `BotslabCloud` 完成（`APP_KEY=homeadr`）。
- 直播取流：`godsees/` 是从 `360-live` 项目移植的协议实现，负责向 360 云端申请直播租约、建立 TCP 信令/媒体隧道、接收摄像机下发的 H.265 视频帧与 AAC 音频帧，再交给 `ffmpeg` 转码为兼容性更好的 H.264 + AAC 并输出 MPEG-TS。
- 一个摄像头对应一个 `LiveSession`：第一次有 HTTP 客户端访问 `/live/<sn>.ts` 才启动取流；没有客户端后 15 秒自动释放。`/healthz` 可查看会话状态、帧数、最后错误等。
- 因为 HA 的 `stream` 组件只接受编码器进程可以持续读到的源，这里由集成进程自己转码，不要求摄像头支持 RTSP/ONVIF。

### 3. 动态告警（有人出现 / 较大声响等）

- 360 App 的推送不是轮询，而是 360 Push SDK / 个推加手机厂商通道（华为 HMS、荣耀、小米、OPPO、vivo 等）由系统长连接或厂商通道下发通知。HA 没有这些手机推送通道，因此集成改为每 30 秒轮询同一个云端消息接口 `GET /v2/message/list`。
- 首次启动只记录已有告警的 ID 作为基线，不回放旧告警；每次重启 HA 后的第一次成功轮询也只做基线合并、不补发旧告警。之后用持久化 Store 去重，只推送新增 ID 的告警，重启 HA 不会重复推送。
- 每条新告警会：
  - 触发 `event.<摄像头>_告警事件`（`event_type` 为 `HumanMotion`、`DecibelDetected`、`CryDetected` 等，可用 `event.received` 做自动化触发）。
  - 更新 `sensor.<摄像头>_最近告警` 的状态和 `alert_time` / `event_type` / `alert_id` 等属性。
  - 触发 HA 事件总线事件 `qihoo360_camera_alert`。
  - 如果已安装并配置 `push_hub` 集成，调用 `push_hub.send` 推送 `360 摄像头：有人出现` 这样的标题和详情（同时透传 `tag` / `group` 给 HA App）。
- 轮询间隔由 `const.py` 中的 `ALERT_POLL_INTERVAL` 控制（默认 30 秒）。

### 4. 为什么之前“模拟器抓包/Frida”走不通

360 智慧生活 App 有加固和反调试保护，开启 root 后容易被检测并冻结界面（表现为“360智慧生活没有响应”），这不是 Android 版本不兼容。最终没有走 Frida：从 root 内存 dump 的 Java 堆里定位到 `from=mpc_intellhome_and`，结合 `libquc_crypto.so` 反汇编确认 RSA 公钥，再在堆里枚举候选签名密钥并用错误账号向服务端验证（服务端返回“账号或密码错误”而不是“无效请求”），从而确认签名参数。真实密码登录需要在 HA 配置界面由你自己输入。

## 安装

### 方式 A：HACS 自定义仓库（推荐）

1. HACS → 集成 → 右上角三个点 → 自定义存储库。
2. 添加本仓库地址 `https://github.com/ldh181808536-droid/ha-360-camera`，类别选“集成”。
3. 搜索 “360 智慧生活摄像头” 安装并重启 Home Assistant。

### 方式 B：手工安装

把 `custom_components/qihoo360_camera` 整个目录复制到 Home Assistant 配置目录下的 `custom_components/`，然后重启 HA。

### 前置条件

- Home Assistant 2024 及以上（需要 `stream` 依赖，HA 默认自带）。
- Home Assistant 运行环境可执行 `ffmpeg`（官方 HAOS 自带；Docker 版请确认容器内 `ffmpeg` 存在，或通过环境变量 `FFMPEG_BIN` 指定路径）。
- Home Assistant 所在设备能访问 `passport.360.cn` 和 `app.home.360.cn`。

## 配置

1. 设置 → 设备与服务 → 添加集成 → 搜索 “360 智慧生活摄像头”。
2. 输入 360 账号和密码（密码只保存在本地 HA 的 `.storage` 配置条目中，不会上传到除 360 登录接口以外的任何地方）。如果账号有验证码，用“高级”的 `auth_b64` + `m2` 兜底。
3. 登录成功后选择摄像头，集成会创建 `camera.<名称>` 实体（实体名可在创建后自行修改）。
4. 打开实体或添加到仪表盘即可预览。建议用 Picture Entity / 图片卡片或 WebRTC 类卡片；首次打开可能需要几秒建立隧道。
5. 动态告警需要 HA 里已有 `push_hub` 集成并配置至少一个推送渠道（企业微信 / 飞书 / Telegram / HA App）。没有配 `push_hub` 时告警仍会触发实体，只是不会推送。

## 仓库结构

```
custom_components/qihoo360_camera/
├── __init__.py         # 集成入口：启动内嵌直播服务、注册会话、转发 camera 平台
├── config_flow.py      # 账号密码登录 / 令牌兜底 / 选择摄像头 / 重新认证
├── const.py            # 常量与配置键
├── crypto.py           # QUC 加解密与签名
├── quc_login.py        # QUC 登录请求与错误码映射
├── live_server.py      # 内嵌按需 MPEG-TS HTTP 服务、会话管理、ffmpeg 转码
├── camera.py           # camera 实体，stream_source 指向内嵌服务
├── alerts.py           # 云端告警轮询、去重、事件触发与 push_hub 推送
├── sensor.py           # 最近告警 sensor
├── event.py            # 告警事件 event 实体
├── manifest.json
├── strings.json / translations/zh-Hans.json
└── godsees/            # 360 云端直播协议实现（设备列表、租约、隧道、信令）
```

## 已知限制与安全说明

- 这是一个非官方的逆向实现，360 可能随时调整接口/签名/加固策略，导致登录或取流失效；届时需要更新 `const.py` 或 `godsees/`。
- 配置文件中的账号密码以 HA config entry 形式保存在本地 `.storage`，请保护好你的 HA 配置目录和备份；不要把自己的 `auth_b64`、`m2`、密码提交到仓库或发到公开场合。
- 登录触发验证码时无法自动完成；先稍后重试，或改用令牌兜底。不建议用错误密码反复尝试，可能触发风控。
- 直播依赖 ffmpeg；转码不再固定缩放，按 360 云端实际下发的最高源分辨率（如 4K/2K/1080p）输出 H.264 + AAC，CPU 较弱的设备可能占用较高，空闲 15 秒自动停流。
- 当前只支持摄像头类设备；门铃、云台控制等能力尚未实现。
- 动态告警依赖轮询 `/v2/message/list`，实际推送会有最多约 30 秒延迟；告警抓拍图是加密且带时效的 URL，当前推送版本只发文字信息。
