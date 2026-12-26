# ax6-capture — 项目规格 v1（接口契约，组员必须遵守）

## 目标
华为 AX6（及 AX3 Pro/H6 同族固件）设备上下线捕获器：
- 任何新设备接入 → Bark 推送（含名称/厂商/连接方式）
- 上下线事件落 SQLite + raw JSONL
- MQTT 输出 + Home Assistant 自动发现（功能对齐/超越 wh000wh000/huawei-router-ha）
- Docker Compose 一键部署，配置文件驱动，README 完整可开源

## 已实测确认的事实（2026-12-26 D1，勿再猜）
- 登录端点：GET /html/index.html 拿 csrf（meta 标签）→ POST /api/system/user_login_nonce
  → POST /api/system/user_login_proof。SCRAM-SHA-256 华为魔改：
  HMAC(key=b"Client Key", data=SaltedPassword)；AuthMessage=f"{cn},{sn},{sn}"；
  HMAC(key=AuthMessage, data=StoredKey)；proof=ClientKey^ClientSignature
  密码原始字符串直接 PBKDF2(salt, iterations, 32)。登录成功响应带新 csrf_param/csrf_token。
- 设备列表：GET /api/system/HostInfo（带 Cookie + __RequestVerificationToken 头），返回 JSON 数组，
  本机 121 台 / 33 活跃，48 字段。关键字段：MACAddress/IPAddress/Active/V6Active/InterfaceType/
  Frequency/Layer2Interface/rssi/rate/AccessRecord/OfflineRecord/ActualName/HostName/DevBrands/
  IsGuest/HiLinkDevice/IPv6Address/TxKBytes/RxKBytes/UpRate/DownRate/ID/LeaseTime
- 离线行为：设备留在列表，Active=false + OfflineRecord 刷新，感知延迟 ~4s（5s 轮询间隔下）
- AccessRecord/OfflineRecord 格式 "YYYY-MM-DD HH:MM:SS#x#x"，是路由器侧真实事件时间戳
- 参考：rawflux/hilink（借鉴 token 轮换+session 落盘）、外脑评审：token 惰性轮换必须做；
  服务端签名校验不做；重登加指数退避；夜间固件升级断连要静默捕获防 Bark 轰炸

## 目录结构（本文件所在目录 = 项目根）
- src/ax6capture/ 包；tests/；docker/；docs/；config.example.yaml；pyproject.toml；README.md；LICENSE(MIT)

## 共享数据模型（src/ax6capture/models.py，已实现，禁改字段名）
- Device: mac,name,hostname,ip,ip6,active,v6active,iface,frequency,ssid,rssi,link_rate,
  tx_kb,rx_kb,up_rate,down_rate,vendor,is_guest,access_record,offline_record,raw(dict)
- Snapshot: ts(float), ts_iso, devices(list[Device]), total, active_count
- Event: ts_iso, mac, event(online|offline|new_device|flappy|warmup|relogin|error),
  iface, ip, name, vendor, detail(dict)
- Event 幂等键 = ts_iso + mac + event

## 模块分工与接口
### client.py（网络层）
- class Ax6Client(host, username="admin", password, timeout=10)
- .login() -> None；.get_snapshot() -> Snapshot；.close()
- 要求：CSRF 随每个 JSON 响应轮换（响应体里带 csrf_token/csrf_param 就替换）；
  403/认证失效 → 惰性重登（指数退避 5s/10s/20s/40s/…上限 5min，连续 5 次失败 raise）；
  session 落盘 state/session.json（0600），启动先试旧 session，403 才重登；
  随机化 MAC 判定工具 is_randomized_mac(mac)（首字节本地管理位）放这里。

### collector.py（事件判定）
- class Collector(client, storage, cfg)：.poll_once() -> list[Event]
- 判定：上线=Active true 且上一快照非 true；离线=Active false（留迟滞：连续 3 次缺失/非活跃
  才发 offline 事件，用 OfflineRecord 时间戳回填真实时间）；
  新设备=registry 无此 MAC → new_device；同 MAC 事件冷却 600s；1h 内翻转>2 次记 flappy 不推；
  warmup：启动/快照骤降>50% 时静默 5min 重建基线；随机 MAC 不推 new_device 只记 events。

### storage.py
- SQLite 单文件 state/events.db：表 events(ts_iso,mac,event,iface,ip,name,vendor,detail JSON)
  幂等键唯一约束；表 known_devices(mac PK,custom_name,vendor,is_known,first_seen,last_seen,iface_hint)
- raw JSONL：data/raw/YYYYMMDD.jsonl.gz，快照原样 gzip 追加，按日轮转，清理 >90 天

### registry.py
- registry.yaml（state/registry.yaml）master 身份源：mac/custom_name/vendor/is_known/first_seen/
  last_seen/iface_hint；新 MAC 自动 is_known:false；用户手改 is_known:true 即确认；原子写(tmp+rename)

### mqtt_out.py + ha_discovery.py（集成层）
- MQTT 发布：lan/ax6/devices（retained 快照摘要）、lan/ax6/device_events（QoS1 非 retained）
- HA MQTT discovery：sensor.network_devices_online（在线数，含 2.4G/5G/有线分组 attribute）、
  sensor.network_devices_list（活跃设备 JSON attribute）、
  binary_sensor 每设备可选（仅 is_known 设备，默认关，配置开关）
- Bark 走 mqttwarn 既有实例：交付 mqttwarn/ax6-mqttwarn-snippet.ini 段文件（置于 [#] 兜底之前），
  只推 new_device 与 user 关心的 offline 可配

### cli.py
- `ax6capture watch`（守护轮询，--interval 默认 30s，--dry-run 不发 MQTT 只打日志）
- `ax6capture devices`（表格列出当前设备）；`ax6capture events [--tail N]`；`ax6capture test-login`

### 配置 config.py
- YAML 配置：router(host/user/password_env=AX6_PASSWORD)、interval、cooldown_s、offline_strikes、
  warmup_s、flappy_window/flappy_max、mqtt(host/port/topic_prefix/username/password_env)、
  ha_discovery(enabled/prefix/homeassistant)、raw_days、push(new_device/on/offline off/notify_random_mac off)
- 密码一律 env 引用（AX6_PASSWORD），不落配置文件 —— 用户命名偏好：变量名编码凭据性质

## 质量门
- python3 -m unittest 可跑（不依赖网络：client 用注入的假响应测试判定逻辑）
- docker/Dockerfile：python:3.12-slim，volume /data（state/ + data/ 挂这里），非 root 运行
- docker/compose.yaml：环境变量 AX6_PASSWORD 从 .env 读
- README.md：中英双语简介、架构图（ASCII）、快速开始（compose 一条命令）、配置说明、
  HA 截图占位、致谢 huawei-router-ha 与 hilink、已知限制
