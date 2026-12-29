"""Presence tracker tests: sync_presence + config field."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from test_mqtt_ha import _FakeMqttClient, make_snapshot
from ax6capture.models import Device, Snapshot
from ax6capture.config import HaDiscoveryCfg
from ax6capture.ha_discovery import HaDiscovery


def make_registry(entries):
    """Minimal registry stand-in: entries keyed by MAC with is_known flags."""
    class R:
        def __init__(self, e):
            self.entries = {m.lower(): dict(v) for m, v in e.items()}

        def get(self, mac):
            return self.entries.get(mac.lower())

    return R(entries)


class TestPresenceTrackers(unittest.TestCase):
    def _ha(self):
        fake = _FakeMqttClient()
        ha = HaDiscovery(client=fake, ha_prefix="homeassistant")
        return ha, fake

    def _pubs(self, fake):
        return {t: (p, retain) for t, p, _, retain in fake.published}

    def test_known_active_goes_home(self):
        ha, fake = self._ha()
        reg = make_registry({"AA:BB:CC:DD:EE:01": {"is_known": True,
                                                   "custom_name": "Laptop"}})
        n = ha.sync_presence(make_snapshot(), reg)
        self.assertEqual(n, 1)
        pubs = self._pubs(fake)
        cfg_t = "homeassistant/device_tracker/ax6capture/ax6_aabbccddee01/config"
        self.assertIn(cfg_t, pubs)
        cfg = json.loads(pubs[cfg_t][0])
        self.assertEqual(cfg["unique_id"], "ax6capture_tracker_aabbccddee01")
        self.assertEqual(cfg["source_type"], "router")
        self.assertEqual(cfg["payload_home"], "HOME")
        self.assertEqual(cfg["payload_not_home"], "NOT_HOME")
        self.assertEqual(cfg["device"]["identifiers"], ["ax6-capture"])
        self.assertEqual(cfg["state_topic"], "lan/ax6/presence/aa:bb:cc:dd:ee:01")
        self.assertEqual(cfg["name"], "Laptop")
        # both retained
        self.assertTrue(pubs[cfg_t][1])
        st_t = "lan/ax6/presence/aa:bb:cc:dd:ee:01"
        self.assertIn(st_t, pubs)
        self.assertEqual(pubs[st_t][0], "HOME")
        self.assertTrue(pubs[st_t][1])

    def test_known_inactive_goes_not_home(self):
        ha, fake = self._ha()
        reg = make_registry({"AA:BB:CC:DD:EE:03": {"is_known": True,
                                                   "custom_name": ""}})
        ha.sync_presence(make_snapshot(), reg)
        pubs = self._pubs(fake)
        self.assertEqual(pubs["lan/ax6/presence/aa:bb:cc:dd:ee:03"][0], "NOT_HOME")

    def test_known_mac_missing_from_snapshot_is_not_home(self):
        ha, fake = self._ha()
        reg = make_registry({"11:22:33:44:55:66": {"is_known": True,
                                                   "custom_name": "Ghost"}})
        ha.sync_presence(make_snapshot(), reg)
        pubs = self._pubs(fake)
        self.assertEqual(pubs["lan/ax6/presence/11:22:33:44:55:66"][0], "NOT_HOME")
        self.assertTrue(pubs["lan/ax6/presence/11:22:33:44:55:66"][1])

    def test_no_known_devices_falls_back_to_snapshot(self):
        # registry present but nothing is_known -> same fallback as registry=None
        ha, fake = self._ha()
        reg = make_registry({"AA:BB:CC:DD:EE:01": {"is_known": False}})
        n = ha.sync_presence(make_snapshot(), reg)
        self.assertEqual(n, 3)

    def test_registry_none_falls_back_to_snapshot(self):
        ha, fake = self._ha()
        n = ha.sync_presence(make_snapshot(), None)
        self.assertEqual(n, 3)
        pubs = self._pubs(fake)
        for mac in ("aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02", "aa:bb:cc:dd:ee:03"):
            self.assertIn(f"lan/ax6/presence/{mac}", pubs)
        self.assertEqual(pubs["lan/ax6/presence/aa:bb:cc:dd:ee:01"][0], "HOME")
        self.assertEqual(pubs["lan/ax6/presence/aa:bb:cc:dd:ee:03"][0], "NOT_HOME")

    def test_discovery_published_once_per_mac(self):
        ha, fake = self._ha()
        reg = make_registry({"AA:BB:CC:DD:EE:01": {"is_known": True}})
        snap = make_snapshot()
        ha.sync_presence(snap, reg)
        ha.sync_presence(snap, reg)
        cfgs = [t for t, _, _, _ in fake.published if "/device_tracker/" in t]
        self.assertEqual(len(cfgs), 1)

    def test_config_default_true(self):
        self.assertTrue(HaDiscoveryCfg().presence_trackers)


if __name__ == "__main__":
    unittest.main()
