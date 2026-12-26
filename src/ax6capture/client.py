"""ax6capture — network layer for Huawei AX6 (SCRAM-SHA-256 Huawei variant)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.cookiejar
import json
import os
import re
import secrets
import time
import urllib.parse
import urllib.request

from .models import Device, Snapshot, is_randomized_mac  # noqa: F401 (re-export)

__all__ = ["Ax6Client", "LoginError", "is_randomized_mac"]

_BACKOFF_BASE = 5          # 5/10/20/40/... seconds
_BACKOFF_MAX = 300         # 5 min cap
_MAX_RELOGIN = 5           # consecutive failures -> raise
_SESSION_FILE = os.path.join("state", "session.json")


class LoginError(Exception):
    """Raised after 5 consecutive failed re-login attempts."""


def _hmac_digest(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


class Ax6Client:
    """HTTP client for Huawei AX6 router. stdlib only."""

    def __init__(self, host: str, username: str = "admin", password: str = "",
                 timeout: float = 10):
        self.host = host.rstrip("/")
        if not self.host.startswith(("http://", "https://")):
            self.host = "http://" + self.host
        self.username = username
        self.password = password
        self.timeout = timeout
        self.csrf_param = ""
        self.csrf_token = ""
        self._logged_in = False
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._jar))
        self._load_session()

    # ---------- low-level HTTP ----------

    def _request(self, method: str, path: str, data: dict | None = None,
                 extra_headers: dict | None = None) -> tuple[int, str]:
        """Perform an HTTP request; returns (status, body). Injectable in tests."""
        url = self.host + path
        headers = {"User-Agent": "ax6capture/0.1"}
        if extra_headers:
            headers.update(extra_headers)
        body = None
        if data is not None:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def _rotating_headers(self) -> dict:
        h = {}
        if self.csrf_token:
            h["__RequestVerificationToken"] = self.csrf_token
        return h

    def _update_csrf(self, body: str) -> None:
        """CSRF rotates with every JSON response body (csrf_param/csrf_token)."""
        try:
            js = json.loads(body)
        except (json.JSONDecodeError, ValueError):
            return
        if not isinstance(js, dict):
            return
        if "csrf_param" in js and "csrf_token" in js:
            self.csrf_param = js["csrf_param"]
            self.csrf_token = js["csrf_token"]

    # ---------- login (SCRAM-SHA-256, Huawei variant per SPEC) ----------

    def _scram_proof(self, salt_hex: str, iterations: int, cn: str, sn: str) -> str:
        # SaltedPassword = PBKDF2(raw password, salt(hex), iterations, 32, SHA-256)
        salt = bytes.fromhex(salt_hex)
        salted = hashlib.pbkdf2_hmac(
            "sha256", self.password.encode(), salt, iterations, dklen=32)
        # ClientKey = HMAC(key=b"Client Key", data=SaltedPassword)
        client_key = _hmac_digest(b"Client Key", salted)
        stored_key = hashlib.sha256(client_key).digest()
        # AuthMessage = f"{cn},{sn},{sn}"  (Huawei variant)
        auth_message = f"{cn},{sn},{sn}".encode()
        # ClientSignature = HMAC(key=AuthMessage, data=StoredKey)
        client_sig = _hmac_digest(auth_message, stored_key)
        # proof = ClientKey ^ ClientSignature, hex-encoded (verified on AX6)
        proof = bytes(a ^ b for a, b in zip(client_key, client_sig))
        return proof.hex()

    def _parse_index_csrf(self, html: str) -> None:
        m = re.search(r'name="csrf_param"\s+content="([^"]+)"', html)
        if m:
            self.csrf_param = m.group(1)
        m = re.search(r'name="csrf_token"\s+content="([^"]+)"', html)
        if m:
            self.csrf_token = m.group(1)

    def login(self) -> None:
        for attempt in range(_MAX_RELOGIN):
            try:
                self._login_once()
                self._logged_in = True
                self._save_session()
                return
            except Exception:
                if attempt == _MAX_RELOGIN - 1:
                    raise
                delay = min(_BACKOFF_BASE * (2 ** attempt), _BACKOFF_MAX)
                time.sleep(delay)

    def _login_once(self) -> None:
        # 1) GET /html/index.html -> parse meta csrf
        status, body = self._request("GET", "/html/index.html")
        if status != 200:
            raise LoginError(f"index.html HTTP {status}")
        self._parse_index_csrf(body)

        # 2) POST user_login_nonce — verified AX6 payload shape
        client_nonce = secrets.token_hex(32)
        status, body = self._request(
            "POST", "/api/system/user_login_nonce",
            data={"csrf": {"csrf_param": self.csrf_param,
                           "csrf_token": self.csrf_token},
                  "data": {"username": self.username,
                           "firstnonce": client_nonce}},
            extra_headers=self._rotating_headers())
        if status != 200:
            raise LoginError(f"nonce HTTP {status}")
        self._update_csrf(body)
        nd = json.loads(body)
        if nd.get("err") != 0:
            raise LoginError(f"nonce rejected: err={nd.get('err')}")
        server_nonce = nd["servernonce"]

        # 3) POST user_login_proof — AuthMessage uses our client_nonce + server nonce
        proof = self._scram_proof(nd["salt"], int(nd["iterations"]),
                                  client_nonce, server_nonce)
        nonce_csrf = {"csrf_param": nd["csrf_param"],
                      "csrf_token": nd["csrf_token"]}
        status, body = self._request(
            "POST", "/api/system/user_login_proof",
            data={"csrf": nonce_csrf,
                  "data": {"clientproof": proof,
                           "finalnonce": server_nonce}},
            extra_headers={"__RequestVerificationToken":
                           nonce_csrf["csrf_token"]})
        if status != 200:
            raise LoginError(f"proof HTTP {status}")
        self._update_csrf(body)
        ld = json.loads(body)
        if ld.get("err") != 0:
            raise LoginError(f"login rejected: err={ld.get('err')}")

    # ---------- session persistence ----------

    def _load_session(self) -> None:
        """Try loading previous session (cookies + csrf); 403 later triggers re-login."""
        try:
            with open(_SESSION_FILE, "r", encoding="utf-8") as f:
                js = json.load(f)
        except (OSError, json.JSONDecodeError):
            return
        self.csrf_param = js.get("csrf_param", "")
        self.csrf_token = js.get("csrf_token", "")
        for c in js.get("cookies", []):
            try:
                ck = http.cookiejar.Cookie(
                    version=0, name=c["name"], value=c["value"],
                    port=None, port_specified=False, domain=c.get("domain", self.host),
                    domain_specified=False, domain_initial_dot=False,
                    path=c.get("path", "/"), path_specified=True,
                    secure=False, expires=None, discard=True,
                    comment=None, comment_url=None, rest={}, rfc2109=False)
                self._jar.set_cookie(ck)
            except (KeyError, TypeError):
                continue
        self._logged_in = bool(self.csrf_token)

    def _save_session(self) -> None:
        os.makedirs(os.path.dirname(_SESSION_FILE), exist_ok=True)
        cookies = [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path}
                   for c in self._jar]
        tmp = _SESSION_FILE + ".tmp"
        data = json.dumps({"csrf_param": self.csrf_param,
                           "csrf_token": self.csrf_token,
                           "cookies": cookies})
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, _SESSION_FILE)

    # ---------- public API ----------

    def _authed_json_get(self, path: str) -> str:
        """GET with lazy re-login on 403/404/non-JSON (stale session)."""
        def _once() -> tuple[int, str]:
            return self._request("GET", path, extra_headers=self._rotating_headers())

        status, body = _once()
        js_ok = False
        if status == 200:
            try:
                json.loads(body)
                js_ok = True
            except ValueError:
                pass
        if not js_ok:  # 403/404/HTML garbage => session invalid, re-login lazily
            self._logged_in = False
            self.login()
            status, body = _once()
            if status != 200:
                raise LoginError(f"{path} HTTP {status} after re-login")
        self._update_csrf(body)
        return body

    def get_snapshot(self) -> Snapshot:
        body = self._authed_json_get("/api/system/HostInfo")
        js = json.loads(body)
        # HostInfo returns a JSON array (or {"HostInfo":[...]}) of device dicts
        items = js if isinstance(js, list) else js.get("HostInfo", [])
        devices = [self._map_device(d) for d in items]
        now = time.time()
        snap = Snapshot(
            ts=now,
            ts_iso=time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.localtime(now)),
            devices=devices,
            total=len(devices),
            active_count=sum(1 for d in devices if d.active),
        )
        return snap

    def _map_device(self, d: dict) -> Device:
        mac = self._norm_mac(d.get("MACAddress", ""))
        return Device(
            mac=mac,
            name=d.get("ActualName") or d.get("HostName") or mac,
            hostname=d.get("HostName", ""),
            ip=d.get("IPAddress", ""),
            ip6=d.get("IPv6Address", "") if isinstance(d.get("IPv6Address"), str) else "",
            active=bool(d.get("Active")),
            v6active=bool(d.get("V6Active")),
            iface=d.get("InterfaceType", ""),
            frequency=str(d.get("Frequency", "") or ""),
            ssid=d.get("Layer2Interface", ""),
            rssi=int(d.get("rssi") or 0),
            link_rate=int(d.get("rate") or 0),
            tx_kb=int(d.get("TxKBytes") or 0),
            rx_kb=int(d.get("RxKBytes") or 0),
            up_rate=int(d.get("UpRate") or 0),
            down_rate=int(d.get("DownRate") or 0),
            vendor=d.get("DevBrands", ""),
            is_guest=bool(d.get("IsGuest")),
            access_record=d.get("AccessRecord", ""),
            offline_record=d.get("OfflineRecord", ""),
            raw=d,
        )

    @staticmethod
    def _norm_mac(mac: str) -> str:
        h = mac.replace(":", "").replace("-", "").lower()
        if len(h) != 12:
            return mac
        return ":".join(h[i:i + 2] for i in range(0, 12, 2))

    def close(self) -> None:
        self._logged_in = False
        self._jar.clear()
