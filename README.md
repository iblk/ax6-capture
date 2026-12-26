# ax6-capture — 华为 AX6 设备上下线捕获器

捕获华为 AX6（及 AX3 Pro / H6 同族固件）路由器上的设备上下线事件：
任何新设备接入即刻 Bark 推送；事件落 SQLite + 原始 JSONL；MQTT 输出 +
Home Assistant 自动发现；Docker Compose 一键部署。

**English**: ax6-capture watches a Huawei AX6-family router for device
join/leave events, pushes new-device alerts via Bark (through mqttwarn),
persists events to SQLite + daily JSONL, exposes snapshots over MQTT with
Home Assistant auto-discovery, and deploys with a single docker compose command.

## 架构

```
                ┌──────────────────────────────────────────────┐
                │              Huawei AX6 router               │
                │   /html/index.html  (csrf)                   │
                │   /api/system/user_login_nonce|_proof (SCRAM)│
                │   /api/system/HostInfo  (设备列表)            │
                └───────┬──────────────────────────────────────┘
                        │ HTTPS polling (interval, 默认 30s)
                        ▼
   ┌────────────────────────────────────────────────────┐
   │                  ax6capture (container)            │
   │                                                    │
   │  client.py ──► collector.py ──► storage.py         │
   │  (SCRAM登录,   (上线/离线/新设备     (SQLite events.db │
   │   token轮换)    判定,迟滞,冷却)      + raw JSONL.gz)  │
   │        │              │                            │
   │        │         registry.yaml (state/)             │
   │        ▼              ▼                            │
   │   mqtt_out.py ──► ha_discovery.py                  │
   └───────┬──────────────────┬─────────────────────────┘
           │ MQTT (QoS1)      │ MQTT discovery (retained)
           ▼                  ▼
   ┌───────────────┐   ┌───────────────┐
   │ MQTT broker   │   │ Home Assistant│
   │  lan/ax6/*    │   │ (sensor/binary│
   └───────┬───────┘   │  _sensor)     │
           ▼           └───────────────┘
   ┌───────────────┐
   │ mqttwarn      │──► Bark 📱「🆕 新设备上线…」
   └───────────────┘
```

## 快速开始（3 行）

```bash
git clone <repo> && cd ax6-capture/docker
echo "AX6_PASSWORD=your-router-password" > .env
docker compose up -d
```

（首次建议先在仓库根目录运行 `python3 -m unittest discover -s tests` 自检。）

## 配置说明

`config.yaml`（示例见 `config.example.yaml`）。**密码一律走环境变量，
不落配置文件**：

| 键 | 默认 | 说明 |
|---|---|---|
| `router.host` | — | 路由器地址，如 `192.168.3.1` |
| `router.user` | `admin` | 登录用户名 |
| `router.password_env` | `AX6_PASSWORD` | 密码所在环境变量名 |
| `interval` | `30` | 轮询间隔（秒） |
| `cooldown_s` | `600` | 同 MAC 事件冷却 |
| `offline_strikes` | `3` | 连续缺失/非活跃次数才判离线 |
| `warmup_s` | `300` | 启动/骤降静默期（秒） |
| `flappy_window` / `flappy_max` | `3600` / `2` | 1h 内翻转超限记 flappy 不推 |
| `mqtt.host` / `mqtt.port` | — / `1883` | broker 地址 |
| `mqtt.username` / `mqtt.password_env` | — / — | broker 凭据（密码走 env） |
| `mqtt.topic_prefix` | `lan/ax6` | topic 前缀 |
| `ha_discovery.enabled` | `true` | HA 自动发现开关 |
| `ha_discovery.prefix` | `homeassistant` | discovery 前缀 |
| `ha_discovery.per_device` | `false` | 每设备 binary_sensor（仅 is_known） |
| `raw_days` | `90` | 原始 JSONL 保留天数 |
| `push.new_device` | `on` | 新设备推送开关 |
| `push.offline` | `off` | 离线推送开关 |
| `push.notify_random_mac` | `off` | 随机 MAC 是否推送 |

MQTT topic：

- `lan/ax6/devices` — retained 快照摘要（`ts`/`total`/`active`/精简设备数组）
- `lan/ax6/device_events` — QoS1 非 retained 事件（`Event.to_dict()`）

## Home Assistant

开启 `ha_discovery.enabled` 后自动注册：

- **sensor.network_devices_online** — state = 在线数；attributes 含
  2.4G / 5G / 有线 分组计数与各组设备列表 JSON
- **sensor.network_devices_list** — state = 活跃设备数；attributes =
  活跃设备明细 JSON（mac/name/ip/iface/vendor/rssi/速率等）
- 每设备 **binary_sensor**（可选）— 仅 `is_known` 设备，默认关闭，
  打开 `ha_discovery.per_device: true` 启用

（截图占位：`docs/img/ha-devices.png` — 待补）

## mqttwarn → Bark

复制 `mqttwarn/ax6-mqttwarn-snippet.ini` 中的
`[lan/ax6/device_events]` 段进你的 `mqttwarn.ini`。
**必须置于 `[#]` 兜底段之前**，否则被兜底截胡。默认只推 `new_device`，
`offline` 推送可配。

## 已知限制

- 仅实测华为 AX6；AX3 Pro / H6 同族固件理论可用但未逐一验证。
- 随机 MAC（隐私地址）设备只记 events，不推 new_device。
- 离线判定依赖轮询间隔，最坏延迟 ≈ `interval × offline_strikes`。
- 登录协议为逆向魔改 SCRAM，固件升级可能破坏兼容（`error` 事件可见）。
- 夜间固件升级断连静默处理，不推送，防止 Bark 轰炸。

## 致谢

- [wh000wh000/huawei-router-ha](https://github.com/wh000wh000/huawei-router-ha) — 华为路由器 HA 集成思路
- [rawflux/hilink](https://github.com/rawflux/hilink) — token 轮换与 session 落盘参考
- mqttwarn — Bark 通知通道

## License

MIT — 见 [LICENSE](LICENSE)。
