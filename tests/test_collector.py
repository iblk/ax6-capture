"""Tests for collector/storage/registry/config using stub clients (no network)."""
import gzip
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ax6capture.collector import Collector  # noqa: E402
from ax6capture.config import Config, load_config  # noqa: E402
from ax6capture.events import parse_router_ts  # noqa: E402
from ax6capture.models import Device, Snapshot, is_randomized_mac  # noqa: E402
from ax6capture.registry import Registry  # noqa: E402
from ax6capture.storage import Storage  # noqa: E402


def mk_dev(mac, active, offline_record="", iface="2.4GHz", ip="192.168.3.50", name="dev"):
    return Device(mac=mac, name=name, ip=ip, active=active, iface=iface,
                  offline_record=offline_record, vendor="Acme")


def mk_snapshot(ts, devs):
    return Snapshot(ts=ts, ts_iso=datetime.fromtimestamp(ts).isoformat(timespec="seconds"),
                    devices=devs, total=len(devs),
                    active_count=sum(1 for d in devs if d.active))


class StubClient:
    """Implements the Ax6Client interface: login/get_snapshot/close."""
    def __init__(self, snapshots):
        self.snapshots = list(snapshots)
        self.i = 0
        self.closed = False
        self.logged_in = False

    def login(self):
        self.logged_in = True

    def get_snapshot(self):
        if not self.snapshots:
            return mk_snapshot(time.time(), [])
        snap = self.snapshots[min(self.i, len(self.snapshots) - 1)]
        self.i += 1
        return snap

    def close(self):
        self.closed = True


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ax6test_")
        self.state = os.path.join(self.tmp, "state")
        self.data = os.path.join(self.tmp, "data")
        os.makedirs(self.state)
        self.cfg = Config(state_dir=self.state, data_dir=self.data,
                          cooldown_s=600, offline_strikes=3, warmup_s=300,
                          flappy_window=3600, flappy_max=2, raw_days=90)
        self.t0 = 1700000000.0
        self.now = self.t0
        self.storage = Storage(self.state, self.data, 90)
        self.registry = Registry(os.path.join(self.state, "registry.yaml"))

    def tearDown(self):
        self.storage.close()
        shutil.rmtree(self.tmp)

    def make_collector(self, snaps):
        return Collector(StubClient(snaps), self.storage, self.cfg,
                         registry=self.registry, clock=lambda: self.now)

    def poll(self, collector, snap=None):
        """Run one poll against an explicit snapshot (bypass stub index)."""
        if snap is not None:
            collector.client.snapshots = [snap]
            collector.client.i = 0
        evs = collector.poll_once()
        self.now += 30  # advance fake clock one poll
        return evs


class TestStorage(Base):
    def test_event_idempotent(self):
        ev = {"ts_iso": "2026-12-26T10:00:00+08:00", "mac": "AA:BB", "event": "online",
              "iface": "5GHz", "ip": "1.2.3.4", "name": "x", "vendor": "v", "detail": {"a": 1}}
        self.assertTrue(self.storage.save_event(ev))
        self.assertFalse(self.storage.save_event(ev))
        self.assertEqual(len(self.storage.recent_events()), 1)

    def test_raw_jsonl_gz_daily_rotation(self):
        p1 = self.storage.append_snapshot({"ts": 1700000000}, ts=1700000000)  # 2023-11-14 UTC
        p2 = self.storage.append_snapshot({"ts": 1700086400}, ts=1700086400)  # next day
        self.assertNotEqual(p1, p2)
        for p in (p1, p2):
            self.assertTrue(p.endswith(".jsonl.gz") and os.path.exists(p))
        with gzip.open(p1, "rt") as f:
            self.assertEqual(json.loads(f.readline())["ts"], 1700000000)

    def test_cleanup_raw(self):
        old = datetime(2020, 1, 1).timestamp()
        p = self.storage.append_snapshot({"ts": old}, ts=old)
        self.storage.append_snapshot({"ts": time.time()}, ts=time.time())
        removed = self.storage.cleanup_raw(90)
        self.assertIn(p, removed)
        self.assertFalse(os.path.exists(p))

    def test_known_devices(self):
        self.storage.upsert_device("aa:bb", vendor="V", iface="LAN", ts_iso="t1")
        self.assertFalse(self.storage.is_known("AA:BB"))
        self.storage.upsert_device("AA:BB", is_known=True, ts_iso="t2")
        self.assertTrue(self.storage.is_known("aa:bb"))
        row = self.storage._conn.execute(
            "SELECT first_seen,last_seen FROM known_devices WHERE mac='aa:bb'").fetchone()
        self.assertEqual(row[0], "t1")  # first_seen preserved


class TestRegistry(Base):
    def test_new_mac_unknown_and_atomic(self):
        self.assertFalse(self.registry.is_known("aa:bb"))
        self.assertTrue(self.registry.ensure("AA:BB", vendor="V"))
        self.assertFalse(self.registry.is_known("aa:bb"))  # auto is_known:false
        # file exists and re-loadable
        r2 = Registry(os.path.join(self.state, "registry.yaml"))
        self.assertIsNotNone(r2.get("aa:bb"))
        # user confirms
        r2.set_known("aa:bb", True)
        r3 = Registry(os.path.join(self.state, "registry.yaml"))
        self.assertTrue(r3.is_known("aa:bb"))
        self.assertFalse(os.path.exists(os.path.join(
            self.state, [f for f in os.listdir(self.state) if f.startswith(".registry_")][0]
        )) if [f for f in os.listdir(self.state) if f.startswith(".registry_")] else False)


class TestCollector(Base):
    def test_warmup_startup_silent(self):
        c = self.make_collector([])
        d = mk_dev("AA:BB", True)
        evs = self.poll(c, mk_snapshot(self.t0, [d]))
        self.assertEqual([e["event"] for e in evs], ["warmup"])  # no online/new_device during warmup
        # registry still got the MAC
        self.assertIsNotNone(self.registry.get("AA:BB"))

    def test_online_after_warmup(self):
        c = self.make_collector([])
        a = mk_dev("AA:00", True)
        self.poll(c, mk_snapshot(self.t0, [a]))          # warmup
        self.now = self.t0 + 400
        self.poll(c, mk_snapshot(self.t0 + 400, [a]))    # baseline
        # new device appears online -> new_device (first time in registry)
        evs = self.poll(c, mk_snapshot(self.t0 + 430, [a, mk_dev("AA:BB", True)]))
        self.assertIn("new_device", [e["event"] for e in evs])
        self.registry.set_known("AA:BB", True)
        # goes offline baseline, comes back -> online
        self.poll(c, mk_snapshot(self.t0 + 460, [a, mk_dev("AA:BB", False)]))
        self.poll(c, mk_snapshot(self.t0 + 490, [a, mk_dev("AA:BB", False)]))
        self.poll(c, mk_snapshot(self.t0 + 520, [a, mk_dev("AA:BB", False)]))
        evs = self.poll(c, mk_snapshot(self.t0 + 1300, [a, mk_dev("AA:BB", True)]))
        self.assertIn("online", [e["event"] for e in evs])

    def test_online_no_registry(self):
        c = Collector(StubClient([]), self.storage, self.cfg, registry=None,
                      clock=lambda: self.now)
        a = mk_dev("AA:00", True)
        self.poll(c, mk_snapshot(self.t0, [a]))          # warmup
        self.poll(c, mk_snapshot(self.t0 + 400, [a, mk_dev("AA:BB", False)]))
        evs = self.poll(c, mk_snapshot(self.t0 + 1300, [a, mk_dev("AA:BB", True)]))
        self.assertIn("online", [e["event"] for e in evs])

    def test_offline_hysteresis(self):
        c = self.make_collector([])
        a, b = mk_dev("AA:00", True), mk_dev("AA:BB", True)
        self.poll(c, mk_snapshot(self.t0, [a, b]))
        self.now = self.t0 + 400
        self.poll(c, mk_snapshot(self.t0 + 400, [a, b]))     # baseline
        self.poll(c, mk_snapshot(self.t0 + 700, [a, mk_dev("AA:BB", False)]))   # strike 1
        evs = self.poll(c, mk_snapshot(self.t0 + 1000, [a, mk_dev("AA:BB", False)]))  # strike 2
        self.assertNotIn("offline", [e["event"] for e in evs])
        off_rec = "2026-12-26 09:00:00#x#x"
        evs = self.poll(c, mk_snapshot(self.t0 + 1300, [a, mk_dev("AA:BB", False, off_rec)]))  # strike 3
        offs = [e for e in evs if e["event"] == "offline"]
        self.assertEqual(len(offs), 1)
        # real time backfilled from OfflineRecord
        self.assertEqual(offs[0]["ts_iso"],
                         datetime(2026, 12, 26, 9, 0, 0).astimezone().isoformat(timespec="seconds"))
        # no duplicate offline
        evs = self.poll(c, mk_snapshot(self.t0 + 1600, [a, mk_dev("AA:BB", False, off_rec)]))
        self.assertNotIn("offline", [e["event"] for e in evs])

    def test_cooldown_600s(self):
        c = self.make_collector([])
        a, b = mk_dev("AA:00", True), mk_dev("AA:BB", True)
        self.poll(c, mk_snapshot(self.t0, [a, b]))           # warmup
        self.poll(c, mk_snapshot(self.t0 + 400, [a, b]))     # baseline; online+new_device for B
        self.poll(c, mk_snapshot(self.t0 + 700, [a, mk_dev("AA:BB", False)]))
        self.poll(c, mk_snapshot(self.t0 + 1000, [a, mk_dev("AA:BB", False)]))
        evs = self.poll(c, mk_snapshot(self.t0 + 1300, [a, mk_dev("AA:BB", False)]))  # offline @1300
        self.assertIn("offline", [e["event"] for e in evs])
        # back online: 1200s after last online (400) -> allowed
        evs = self.poll(c, mk_snapshot(self.t0 + 1600, [a, mk_dev("AA:BB", True)]))
        self.assertIn("online", [e["event"] for e in evs])
        # blip: inactive once, active again 300s after last online (1600) -> online suppressed
        self.poll(c, mk_snapshot(self.t0 + 1750, [a, mk_dev("AA:BB", False)]))
        evs = self.poll(c, mk_snapshot(self.t0 + 1900, [a, mk_dev("AA:BB", True)]))
        self.assertNotIn("online", [e["event"] for e in evs])

    def test_flappy(self):
        c = self.make_collector([])
        a, b = mk_dev("AA:00", True), mk_dev("AA:BB", False)
        self.poll(c, mk_snapshot(self.t0, [a, mk_dev("AA:BB", True)]))  # warmup
        self.poll(c, mk_snapshot(self.t0 + 400, [a, mk_dev("AA:BB", True)]))  # baseline, B online
        self.registry.set_known("AA:BB", True)
        self.poll(c, mk_snapshot(self.t0 + 700, [a, b]))                     # strike1
        self.poll(c, mk_snapshot(self.t0 + 1000, [a, b]))                    # strike2
        evs = self.poll(c, mk_snapshot(self.t0 + 1300, [a, b]))              # offline (flip 1)
        self.assertIn("offline", [e["event"] for e in evs])
        evs = self.poll(c, mk_snapshot(self.t0 + 2000, [a, mk_dev("AA:BB", True)]))  # online (flip 2)
        self.assertIn("online", [e["event"] for e in evs])
        self.poll(c, mk_snapshot(self.t0 + 2700, [a, b]))
        self.poll(c, mk_snapshot(self.t0 + 3000, [a, b]))
        evs = self.poll(c, mk_snapshot(self.t0 + 3300, [a, b]))              # offline (flip 3 -> flappy)
        self.assertIn("flappy", [e["event"] for e in evs])
        self.assertNotIn("offline", [e["event"] for e in evs])

    def test_warmup_snapshot_drop(self):
        c = self.make_collector([])
        devs = [mk_dev(f"AA:{i:02d}", True) for i in range(10)]
        self.poll(c, mk_snapshot(self.t0, devs))
        evs = self.poll(c, mk_snapshot(self.t0 + 400, devs[:3]))
        self.assertEqual([e["event"] for e in evs], ["warmup"])

    def test_random_mac_no_new_device_push(self):
        c = self.make_collector([])
        rnd = "aa:bb:cc:dd:ee:ff"  # randomize via locally administered bit
        rnd = "9e:" + "11:22:33:44:55"  # 0x9e -> local bit set, not multicast
        self.assertTrue(is_randomized_mac(rnd))
        self.poll(c, mk_snapshot(self.t0, [mk_dev(rnd, False)]))
        self.now = self.t0 + 400
        evs = self.poll(c, mk_snapshot(self.t0 + 400, [mk_dev(rnd, True)]))
        nd = [e for e in evs if e["event"] == "new_device"]
        self.assertEqual(len(nd), 1)
        self.assertTrue(nd[0]["detail"].get("random_mac"))
        self.assertTrue(nd[0]["detail"].get("suppress_push"))
        # event recorded in db
        self.assertTrue(any(e["event"] == "new_device" for e in self.storage.recent_events()))

    def test_idempotent_replay(self):
        """Replaying the same snapshot sequence must not duplicate DB events."""
        c1 = self.make_collector([])
        seq = [mk_snapshot(self.t0, [mk_dev("AA:BB", False)]),
               mk_snapshot(self.t0 + 400, [mk_dev("AA:BB", True)]),
               mk_snapshot(self.t0 + 430, [mk_dev("AA:BB", True)])]
        for s in seq:
            self.poll(c1, s)
        n1 = len(self.storage.recent_events(1000))
        # fresh collector, same sequence re-fed into same storage (simulated restart replay)
        c2 = self.make_collector(seq)
        for s in seq:
            self.poll(c2, s)
        n2 = len(self.storage.recent_events(1000))
        self.assertEqual(n1, n2)

    def test_stub_client_interface(self):
        stub = StubClient([])
        stub.login()
        stub.get_snapshot()
        stub.close()
        self.assertTrue(stub.closed and stub.logged_in)


class TestEventsUtil(unittest.TestCase):
    def test_parse_router_ts(self):
        self.assertEqual(parse_router_ts("2026-12-26 09:00:00#x#x"),
                         datetime(2026, 12, 26, 9, 0, 0).timestamp())
        self.assertIsNone(parse_router_ts(""))
        self.assertIsNone(parse_router_ts("garbage"))

    def test_is_randomized_mac(self):
        self.assertTrue(is_randomized_mac("9e:11:22:33:44:55"))
        self.assertFalse(is_randomized_mac("aa:bb:cc:dd:ee:00"[0:0] or "00:11:22:33:44:55"))
        # 0xaa: multicast bit clear? 0xaa=10101010 -> local bit set -> randomized
        self.assertTrue(is_randomized_mac("aa:bb:cc:dd:ee:ff"))


class TestConfig(unittest.TestCase):
    def test_defaults_and_yaml(self):
        import yaml as _yaml
        tmp = tempfile.mkdtemp()
        p = os.path.join(tmp, "c.yaml")
        with open(p, "w") as f:
            _yaml.safe_dump({"router": {"host": "1.2.3.4"}, "interval": 7,
                             "push": {"offline": True}}, f)
        cfg = load_config(p)
        self.assertEqual(cfg.router.host, "1.2.3.4")
        self.assertEqual(cfg.interval, 7)
        self.assertEqual(cfg.cooldown_s, 600)  # default kept
        self.assertTrue(cfg.push.offline)
        self.assertEqual(cfg.router.password_env, "AX6_PASSWORD")
        self.assertEqual(cfg.router_password({"AX6_PASSWORD": "s3cret"}), "s3cret")
        shutil.rmtree(tmp)

    def test_password_not_in_example(self):
        root = os.path.join(os.path.dirname(__file__), "..")
        with open(os.path.join(root, "config.example.yaml")) as f:
            text = f.read()
        self.assertNotIn("password: ", text.replace("password_env", ""))


if __name__ == "__main__":
    unittest.main()
