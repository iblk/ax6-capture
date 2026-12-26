"""Tests for ax6capture.client — no real router; inject fake HTTP responses."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ax6capture.client import Ax6Client, LoginError, is_randomized_mac  # noqa: E402
from ax6capture.models import Device  # noqa: E402


def _resp(status, body):
    return status, body if isinstance(body, str) else json.dumps(body)


class FakeResponses:
    """Queue of (status, body) per (method, path)."""

    def __init__(self):
        self.calls = []          # list[(method, path, data, headers)]
        self.script = []         # list[(method, path, (status, body))]
        self.client = None

    def install(self, client):
        self.client = client

        def fake_request(method, path, data=None, extra_headers=None):
            self.calls.append((method, path, data, extra_headers))
            for m, p, resp in self.script:
                if m == method and p == path:
                    self.script.remove((m, p, resp))
                    return _resp(*resp)
            raise AssertionError(f"no scripted response for {method} {path}")

        client._request = mock.Mock(side_effect=fake_request)
        return self


class Base(unittest.TestCase):
    def setUp(self):
        self._old = os.getcwd()
        self.tmp = tempfile.mkdtemp()
        os.chdir(self.tmp)          # isolate state/session.json
        self.client = Ax6Client("http://10.0.0.1", password="pw")
        self.client._save_session = lambda: None   # avoid fs writes unless tested
        self.client._load_session = lambda: None
        self.fake = FakeResponses().install(self.client)

    def tearDown(self):
        os.chdir(self._old)


INDEX = (200, '<html><meta name="csrf_param" content="param1">'
         '<meta name="csrf_token" content="token1"></html>')


class TestLoginFlow(Base):
    def test_login_success_rotates_csrf(self):
        self.fake.script = [
            ("GET", "/html/index.html", INDEX),
            ("POST", "/api/system/user_login_nonce", (
                200, {"err": 0, "csrf_param": "p2", "csrf_token": "t2",
                      "salt": "73616c7473616c7473616c74", "iterations": 2,
                      "servernonce": "SN"})),
            ("POST", "/api/system/user_login_proof", (
                200, {"err": 0, "csrf_param": "p3", "csrf_token": "t3"})),
        ]
        self.client.login()
        self.assertTrue(self.client._logged_in)
        self.assertEqual(self.client.csrf_token, "t3")
        # 3 HTTP calls made
        self.assertEqual(len(self.fake.calls), 3)
        # nonce payload matches verified AX6 protocol
        m, p, data, hdr = self.fake.calls[1]
        self.assertEqual(data["data"]["username"], "admin")
        self.assertEqual(len(data["data"]["firstnonce"]), 64)  # 32-byte hex
        self.assertEqual(data["csrf"]["csrf_token"], "token1")
        # proof payload: hex clientproof + finalnonce, verified shape
        m, p, data, hdr = self.fake.calls[2]
        self.assertEqual(p, "/api/system/user_login_proof")
        self.assertEqual(data["data"]["finalnonce"], "SN")
        import hashlib, hmac
        salted = hashlib.pbkdf2_hmac(
            "sha256", b"pw", bytes.fromhex("73616c7473616c7473616c74"), 2, dklen=32)
        ck = hmac.new(b"Client Key", salted, hashlib.sha256).digest()
        sk = hashlib.sha256(ck).digest()
        cn = self.fake.calls[1][2]["data"]["firstnonce"]
        am = f"{cn},SN,SN".encode()
        sig = hmac.new(am, sk, hashlib.sha256).digest()
        expect = bytes(a ^ b for a, b in zip(ck, sig)).hex()
        self.assertEqual(data["data"]["clientproof"], expect)

    def test_login_retries_with_backoff_then_raises(self):
        with mock.patch("ax6capture.client.time.sleep") as sleep:
            self.fake.script = [
                ("GET", "/html/index.html", (500, "err")),
                ("GET", "/html/index.html", (500, "err")),
                ("GET", "/html/index.html", (500, "err")),
                ("GET", "/html/index.html", (500, "err")),
                ("GET", "/html/index.html", (500, "err")),
            ]
            with self.assertRaises(LoginError):
                self.client.login()
            # 5 attempts, 4 sleeps with backoff 5/10/20/40
            self.assertEqual(sleep.call_count, 4)
            self.assertEqual([c.args[0] for c in sleep.call_args_list],
                             [5, 10, 20, 40])


class TestCsrfRotation(Base):
    def test_csrf_updates_on_every_json_response(self):
        self.fake.script = [
            ("GET", "/html/index.html", INDEX),
            ("POST", "/api/system/user_login_nonce", (
                200, {"err": 0, "csrf_param": "pA", "csrf_token": "tA",
                      "salt": "00", "iterations": 1, "servernonce": "SN"})),
            ("POST", "/api/system/user_login_proof", (
                200, {"err": 0, "csrf_param": "pB", "csrf_token": "tB"})),
        ]
        self.client.login()
        self.assertEqual(self.client.csrf_param, "pB")
        # header uses latest token
        m, p, d, h = self.fake.calls[2]
        self.assertEqual(h["__RequestVerificationToken"], "tA")  # token from nonce resp

    def test_hostinfo_response_rotates_csrf(self):
        self.client.csrf_param, self.client.csrf_token = "pp", "tt"
        self.client._logged_in = True
        self.fake.script = [
            ("GET", "/api/system/HostInfo",
             (200, {"HostInfo": [], "csrf_param": "q", "csrf_token": "tq"})),
        ]
        self.client.get_snapshot()
        self.assertEqual(self.client.csrf_token, "tq")


class TestSnapshotMapping(Base):
    HOSTINFO = [
        {"MACAddress": "AA-BB-CC-DD-EE-FF", "IPAddress": "192.168.3.10",
         "HostName": "laptop", "ActualName": "MacBook", "DevBrands": "Apple",
         "Active": True, "V6Active": False, "InterfaceType": "5GHz",
         "Frequency": "5G", "Layer2Interface": "HomeWiFi",
         "rssi": -55, "rate": 866, "TxKBytes": 100, "RxKBytes": 200,
         "UpRate": 10, "DownRate": 20, "IsGuest": False,
         "IPv6Address": "fe80::1",
         "AccessRecord": "2026-12-26 10:00:00#3#5",
         "OfflineRecord": "", "ID": 1, "LeaseTime": 86400},
        {"MACAddress": "8A:1B:4C:5D:6E:7F", "IPAddress": "192.168.3.11",
         "HostName": "phone", "Active": False, "InterfaceType": "2.4GHz",
         "AccessRecord": "2026-12-26 09:00:00#1#1",
         "OfflineRecord": "2026-12-26 09:30:00#1#1", "ID": 2},
    ]

    def test_mapping(self):
        self.client._logged_in = True
        self.fake.script = [
            ("GET", "/api/system/HostInfo", (200, {"HostInfo": self.HOSTINFO})),
        ]
        snap = self.client.get_snapshot()
        self.assertEqual(snap.total, 2)
        self.assertEqual(snap.active_count, 1)
        d = snap.devices[0]
        self.assertEqual(d.mac, "aa:bb:cc:dd:ee:ff")   # normalized lowercase colons
        self.assertEqual(d.name, "MacBook")
        self.assertEqual(d.iface, "5GHz")
        self.assertEqual(d.ssid, "HomeWiFi")
        self.assertEqual(d.rssi, -55)
        self.assertEqual(d.ip6, "fe80::1")
        self.assertEqual(d.access_record, "2026-12-26 10:00:00#3#5")
        self.assertEqual(d.offline_record, "")
        self.assertEqual(d.raw["LeaseTime"], 86400)    # raw dict preserved
        self.assertIsInstance(d, Device)
        d2 = snap.devices[1]
        self.assertFalse(d2.active)
        self.assertEqual(d2.mac, "8a:1b:4c:5d:6e:7f")


class TestLazyReloginOn403(Base):
    def test_403_triggers_relogin_once(self):
        self.client._logged_in = True
        self.client.csrf_token = "old"
        self.fake.script = [
            ("GET", "/api/system/HostInfo", (403, "denied")),
            ("GET", "/html/index.html", INDEX),
            ("POST", "/api/system/user_login_nonce", (
                200, {"err": 0, "csrf_param": "pn", "csrf_token": "tn",
                      "salt": "00", "iterations": 1, "servernonce": "SN"})),
            ("POST", "/api/system/user_login_proof",
             (200, {"err": 0, "csrf_param": "pp", "csrf_token": "tp"})),
            ("GET", "/api/system/HostInfo", (200, {"HostInfo": []})),
        ]
        snap = self.client.get_snapshot()
        self.assertEqual(snap.total, 0)
        paths = [c[1] for c in self.fake.calls]
        # relogin happened between the two HostInfo calls
        self.assertEqual(paths[0], "/api/system/HostInfo")
        self.assertIn("/html/index.html", paths[1:4])
        self.assertEqual(paths[-1], "/api/system/HostInfo")
        self.assertEqual(self.client.csrf_token, "tp")


class TestRandomizedMac(unittest.TestCase):
    def test_randomized(self):
        self.assertTrue(is_randomized_mac("8a:1b:4c:5d:6e:7f"))   # 0x8a local unicast
        self.assertTrue(is_randomized_mac("b2:1b:4c:5d:6e:7f"))   # 0xb2 local unicast
        self.assertTrue(is_randomized_mac("aa:bb:cc:dd:ee:ff"))   # 0xaa local unicast
        self.assertFalse(is_randomized_mac("d4:6a:6a:00:00:01"))   # global unicast
        self.assertFalse(is_randomized_mac("18:C0:4D:00:00:01"))   # OUI, global

    def test_boundary(self):
        # 0x02 = local unicast -> randomized; 0x03 = local multicast -> not
        self.assertTrue(is_randomized_mac("02:00:00:00:00:00"))
        self.assertFalse(is_randomized_mac("03:00:00:00:00:00"))
        self.assertFalse(is_randomized_mac("not-a-mac"))


class TestSessionPersistence(unittest.TestCase):
    def test_save_load_roundtrip(self):
        tmp = tempfile.mkdtemp()
        old = os.getcwd()
        os.chdir(tmp)
        try:
            c = Ax6Client("http://10.0.0.1", password="pw")
            c.csrf_param, c.csrf_token = "p", "t"
            c._save_session()
            path = os.path.join(tmp, "state", "session.json")
            self.assertTrue(os.path.exists(path))
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
            # content not world-readable
            with open(path) as f:
                js = json.load(f)
            self.assertEqual(js["csrf_token"], "t")
            # new client picks it up
            c2 = Ax6Client("http://10.0.0.1", password="pw")
            self.assertEqual(c2.csrf_token, "t")
            self.assertTrue(c2._logged_in)
        finally:
            os.chdir(old)


if __name__ == "__main__":
    unittest.main()
