"""Integration-layer tests: mqtt_out snapshot payload + ha_discovery payloads.

paho-mqtt is not required: if absent, MqttPublisher is stubbed out and only
pure payload builders are exercised.
"""
import json
import os
import sys
import unittest

# Make src/ importable without installing the package
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from ax6capture.models import Device, Snapshot, Event

try:
    import paho.mqtt.client as mqtt  # noqa: F401
    HAVE_PAHO = True
except ImportError:
    HAVE_PAHO = False
    # Stub paho so publisher/discovery logic is still exercised without the dep.
    import types

    def _noop(self, *a, **k):
        return self

    client_mod = types.ModuleType("paho.mqtt.client")

    class _StubMqttClient:
        CallbackAPIVersion = type("V", (), {"VERSION2": 2})
        __init__ = _noop
        connect_async = _noop
        loop_start = _noop
        loop_stop = _noop
        disconnect = _noop
        username_pw_set = _noop
        reconnect_delay_set = _noop
        publish = _noop

    client_mod.Client = _StubMqttClient
    paho_mod = types.ModuleType("paho")
    mqtt_pkg = types.ModuleType("paho.mqtt")
    mqtt_pkg.client = client_mod
    paho_mod.mqtt = mqtt_pkg
    sys.modules.setdefault("paho", paho_mod)
    sys.modules.setdefault("paho.mqtt", mqtt_pkg)
    sys.modules.setdefault("paho.mqtt.client", client_mod)
    HAVE_PAHO = True


class _FakeMqttClient:
    def __init__(self):
        self.published = []

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, qos, retain))
        return self

    def connect_async(self, *a, **k):
        pass

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def username_pw_set(self, *a):
        pass

    def reconnect_delay_set(self, *a, **k):
        pass


def make_snapshot():
    d1 = Device(mac="AA:BB:CC:DD:EE:01", name="My Laptop", hostname="laptop",
                ip="192.168.3.20", active=True, iface="2.4GHz",
                vendor="Apple", ssid="HomeWiFi", rssi=-52)
    d2 = Device(mac="AA:BB:CC:DD:EE:02", name="TV", ip="192.168.3.30",
                active=True, iface="LAN", vendor="Sony")
    d3 = Device(mac="AA:BB:CC:DD:EE:03", name="Old Phone", ip="192.168.3.40",
                active=False, iface="5GHz", vendor="Xiaomi")
    return Snapshot(ts=1766700000.0, ts_iso="2026-12-26T12:00:00",
                    devices=[d1, d2, d3], total=3, active_count=2)


class TestMqttOut(unittest.TestCase):
    def test_snapshot_summary_payload(self):
        from ax6capture.mqtt_out import snapshot_summary_payload
        payload = json.loads(snapshot_summary_payload(make_snapshot()))
        self.assertEqual(payload["total"], 3)
        self.assertEqual(payload["active"], 2)
        self.assertEqual(payload["ts"], 1766700000.0)
        self.assertEqual(len(payload["devices"]), 3)
        # compact device fields
        dev = payload["devices"][0]
        for key in ("mac", "name", "ip", "active", "iface", "vendor", "is_guest"):
            self.assertIn(key, dev)
        self.assertNotIn("raw", dev)
        self.assertNotIn("tx_kb", dev)

    @unittest.skipIf(not HAVE_PAHO, "paho-mqtt not installed")
    def test_publisher_topics_qos_retain(self):
        import ax6capture.mqtt_out as mo
        pub = mo.MqttPublisher.__new__(mo.MqttPublisher)
        fake = _FakeMqttClient()
        pub._cli = fake
        pub.topic_devices = "lan/ax6/devices"
        pub.topic_events = "lan/ax6/device_events"

        pub.publish_snapshot(make_snapshot())
        t, p, qos, retain = fake.published[0]
        self.assertEqual(t, "lan/ax6/devices")
        self.assertTrue(retain)

        ev = Event(ts_iso="2026-12-26T12:00:01", mac="AA:BB:CC:DD:EE:01",
                   event="new_device", iface="2.4GHz", ip="192.168.3.20",
                   name="My Laptop", vendor="Apple")
        pub.publish_event(ev)
        t, p, qos, retain = fake.published[1]
        self.assertEqual(t, "lan/ax6/device_events")
        self.assertEqual(qos, 1)
        self.assertFalse(retain)
        body = json.loads(p)
        self.assertEqual(body["event"], "new_device")
        self.assertIn("dedupe_key", body)


class TestHaDiscovery(unittest.TestCase):
    def setUp(self):
        from ax6capture.ha_discovery import HaDiscovery
        self.ha = HaDiscovery(client=None, ha_prefix="homeassistant")
        self.snap = make_snapshot()

    def test_online_sensor_payload(self):
        p = self.ha.online_sensor_payload(self.snap)
        self.assertEqual(p["state"], 2)
        attrs = p["attributes"]
        self.assertEqual(attrs["count_2g"], 1)
        self.assertEqual(attrs["count_5g"], 0)  # 5G device is offline
        self.assertEqual(attrs["count_lan"], 1)
        devices_2g = json.loads(attrs["devices_2g"])
        self.assertEqual(devices_2g[0]["mac"], "AA:BB:CC:DD:EE:01")

    def test_list_sensor_payload(self):
        p = self.ha.list_sensor_payload(self.snap)
        self.assertEqual(p["state"], 2)
        details = json.loads(p["attributes"]["active_devices"])
        self.assertEqual(len(details), 2)
        self.assertEqual({d["name"] for d in details}, {"My Laptop", "TV"})
        self.assertNotIn("Old Phone", [d["name"] for d in details])

    def test_binary_sensor_payload(self):
        d = self.snap.devices[0]
        p = self.ha.binary_sensor_payload(d)
        self.assertEqual(p["state"], "ON")
        self.assertEqual(p["attributes"]["ip"], "192.168.3.20")

    @unittest.skipIf(not HAVE_PAHO, "paho-mqtt not installed")
    def test_discovery_topics(self):
        fake = _FakeMqttClient()
        self.ha._cli = fake
        self.ha.publish_discovery()
        topics = [t for t, _, _, _ in fake.published]
        self.assertIn("homeassistant/sensor/ax6capture/network_devices_online/config", topics)
        self.assertIn("homeassistant/sensor/ax6capture/network_devices_list/config", topics)
        # all discovery configs retained
        for _, _, _, retain in fake.published:
            self.assertTrue(retain)
        # payloads validate
        payload = json.loads(fake.published[0][1])
        self.assertEqual(payload["unique_id"], "ax6capture_network_devices_online")
        self.assertEqual(payload["state_topic"], "lan/ax6/ha/online")

    @unittest.skipIf(not HAVE_PAHO, "paho-mqtt not installed")
    def test_per_device_discovery_off_by_default(self):
        fake = _FakeMqttClient()
        self.ha._cli = fake
        self.ha.publish_snapshot_states(self.snap)
        # per_device default False -> no binary_sensor config topics
        topics = [t for t, _, _, _ in fake.published]
        self.assertFalse([t for t in topics if "binary_sensor" in t])

    @unittest.skipIf(not HAVE_PAHO, "paho-mqtt not installed")
    def test_per_device_enabled(self):
        from ax6capture.ha_discovery import HaDiscovery
        fake = _FakeMqttClient()
        ha = HaDiscovery(client=fake, per_device=True)
        ha.publish_snapshot_states(self.snap)
        topics = [t for t, _, _, _ in fake.published]
        self.assertTrue(any("binary_sensor" in t for t in topics))


if __name__ == "__main__":
    unittest.main()
