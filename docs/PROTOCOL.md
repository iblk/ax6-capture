# AX6 SCRAM 魔改登录协议（实测文档）

> 以下公式与流程均来自 2026-12 在华为 AX6（同族 AX3 Pro / H6 固件亦适用）上的
> 实机抓包与代码验证（见 SPEC.md「已实测确认的事实」），非猜测。

## 1. 登录流程总览

```
GET /html/index.html
  └─ 解析 <meta name="csrf_param"> 与 <meta name="csrf_token">

POST /api/system/user_login_nonce   (Cookie + __RequestVerificationToken 头)
  └─ 响应: salt, iterations, csrf_param', csrf_token'

POST /api/system/user_login_proof   (token 换新)
  └─ 成功: Set-Cookie (SessionID) + 新 csrf_param/csrf_token
```

CSRF 令牌随**每个** JSON 响应轮换：响应体里带 `csrf_token`/`csrf_param`
就必须替换本地值，供下一次请求使用。

## 2. SCRAM-SHA-256 华为魔改公式

标准 RFC 5802 与华为实现的差异在于 AuthMessage 构造（sn 重复两次）与
proof 计算顺序。实测确认：

```
SaltedPassword   = PBKDF2-SHA256(password, salt, iterations, dkLen=32)
                   # 密码用原始字符串直接 PBKDF2（无需先标准化/去空格）
ClientKey        = HMAC-SHA256(key=b"Client Key", data=SaltedPassword)
StoredKey        = SHA256(ClientKey)
AuthMessage      = f"{cn},{sn},{sn}"        # 注意 sn 出现两次
ClientSignature  = HMAC-SHA256(key=AuthMessage, data=StoredKey)
ClientProof      = ClientKey XOR ClientSignature
```

- `cn` = client nonce（客户端随机 base64）
- `sn` = server nonce（user_login_nonce 响应中下发）
- proof 以 base64 编码放进 `user_login_proof` 请求体

## 3. 设备列表

```
GET /api/system/HostInfo
Headers: Cookie: SessionID=...; __RequestVerificationToken: <最新token>
返回: JSON 数组（本机实测 121 台 / 33 活跃，每台 48 字段）
```

关键字段映射（→ ax6capture.Device）：

| 路由器字段 | Device 字段 |
|---|---|
| MACAddress | mac |
| HostName / ActualName | hostname / name |
| IPAddress / IPv6Address | ip / ip6 |
| Active / V6Active | active / v6active |
| InterfaceType | iface (2.4GHz / 5GHz / LAN) |
| Frequency / Layer2Interface | frequency / ssid |
| rssi / rate | rssi / link_rate |
| TxKBytes / RxKBytes | tx_kb / rx_kb |
| UpRate / DownRate | up_rate / down_rate |
| DevBrands | vendor |
| IsGuest / HiLinkDevice | is_guest |
| AccessRecord / OfflineRecord | access_record / offline_record |

## 4. 离线与时间戳语义

- 设备离线后**仍留在 HostInfo 列表**，`Active=false`，`OfflineRecord` 刷新。
- 感知延迟约 4s（5s 轮询间隔下）。
- `AccessRecord` / `OfflineRecord` 格式：`"YYYY-MM-DD HH:MM:SS#x#x"`，
  `#` 前部分是路由器侧的真实事件时间戳 —— offline 事件应回填该时间，
  而不是采集器轮询时间。

## 5. 会话维护要点

- token 轮换是惰性的：只在响应体携带新 token 时替换，不主动刷新。
- 403 / 认证失效 → 重新登录，指数退避 5s/10s/20s/40s/…（上限 5min），
  连续 5 次失败视为致命。
- session 落盘 `state/session.json`（权限 0600），重启先试旧 session。
- 夜间固件升级断连：静默捕获（`error`/`relogin` 事件只落库不推送），
  防止 Bark 轰炸。
