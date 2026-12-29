"""Home Assistant MQTT discovery for ax6-capture."""
from __future__ import annotations

import json
import logging

log = logging.getLogger(__name__)

DEFAULT_HA_PREFIX = "homeassistant"


class HaDiscovery:
    """Publishes HA discovery configs.

    - sensor.network_devices_online: state = online count; attributes include
      2.4G/5G/LAN group counts and compact device list JSON.
    - sensor.network_devices_list: state = device count; attributes = active
      device details.
    - optional per-device binary_sensor (only is_known devices), disabled by
      default (ha_discovery.per_device).
    """

    def __init__(self, client, ha_prefix: str = DEFAULT_HA_PREFIX,
                 per_device: bool = False):
        self._cli = client
        self._prefix = ha_prefix.rstrip("/")
        self.per_device = per_device
        self._published: set[str] = set()

    # -- topic helpers ----------------------------------------------------
    def _config_topic(self, component: str, node_id: str, object_id: str) -> str:
        return f"{self._prefix}/{component}/{node_id}/{object_id}/config"

    # -- payload builders -------------------------------------------------
    @staticmethod
    def _group_by_iface(devices) -> dict:
        groups = {"2.4GHz": [], "5GHz": [], "LAN": [], "other": []}
        for d in devices:
            if not d.active:
                continue
            key = d.iface if d.iface in groups else "other"
            groups[key].append({
                "mac": d.mac, "name": d.name or d.hostname, "ip": d.ip,
                "vendor": d.vendor, "iface": d.iface,
            })
        return groups

    def online_sensor_payload(self, snapshot) -> dict:
        groups = self._group_by_iface(snapshot.devices)
        active = [d for d in snapshot.devices if d.active]
        return {
            "state": snapshot.active_count,
            "attributes": {
                "friendly_name": "Network Devices Online",
                "icon": "mdi:router-network",
                "total": snapshot.total,
                "ts_iso": snapshot.ts_iso,
                "count_2g": len(groups["2.4GHz"]),
                "count_5g": len(groups["5GHz"]),
                "count_lan": len(groups["LAN"]),
                "count_other": len(groups["other"]),
                "devices_2g": json.dumps(groups["2.4GHz"], ensure_ascii=False),
                "devices_5g": json.dumps(groups["5GHz"], ensure_ascii=False),
                "devices_lan": json.dumps(groups["LAN"], ensure_ascii=False),
            },
        }

    def list_sensor_payload(self, snapshot) -> dict:
        active = [d for d in snapshot.devices if d.active]
        details = [{
            "mac": d.mac, "name": d.name or d.hostname, "ip": d.ip,
            "ip6": d.ip6, "iface": d.iface, "ssid": d.ssid,
            "vendor": d.vendor, "rssi": d.rssi, "is_guest": d.is_guest,
            "up_rate": d.up_rate, "down_rate": d.down_rate,
        } for d in active]
        return {
            "state": len(active),
            "attributes": {
                "friendly_name": "Network Devices List",
                "icon": "mdi:devices",
                "ts_iso": snapshot.ts_iso,
                "total": snapshot.total,
                "active_devices": json.dumps(details, ensure_ascii=False),
            },
        }

    def binary_sensor_payload(self, device) -> dict:
        return {
            "state": "ON" if device.active else "OFF",
            "attributes": {
                "friendly_name": device.name or device.hostname or device.mac,
                "icon": "mdi:lan-connect",
                "ip": device.ip,
                "iface": device.iface,
                "vendor": device.vendor,
            },
        }

    # -- discovery config topics -----------------------------------------
    def publish_discovery(self) -> None:
        """Publish discovery config topics (retained) once."""
        base = {
            "device": {
                "identifiers": ["ax6-capture"],
                "name": "AX6 Router Devices",
                "manufacturer": "ax6-capture",
                "model": "Huawei AX6/AX3 Pro/H6",
            },
        }
        sensors = [
            ("sensor", "ax6capture", "network_devices_online",
             {"name": "Network Devices Online",
              "state_topic": "lan/ax6/ha/online",
              "value_template": "{{ value_json.state }}",
              "json_attributes_topic": "lan/ax6/ha/online",
              "json_attributes_template": "{{ value_json.attributes | tojson }}"}),
            ("sensor", "ax6capture", "network_devices_list",
             {"name": "Network Devices List",
              "state_topic": "lan/ax6/ha/list",
              "value_template": "{{ value_json.state }}",
              "json_attributes_topic": "lan/ax6/ha/list",
              "json_attributes_template": "{{ value_json.attributes | tojson }}"}),
        ]
        msgs = []
        for component, node_id, object_id, cfg in sensors:
            payload = dict(base)
            payload.update(cfg)
            payload["unique_id"] = f"ax6capture_{object_id}"
            topic = self._config_topic(component, node_id, object_id)
            msgs.append((topic, json.dumps(payload, ensure_ascii=False)))
        self._published.update(t for t, _ in msgs)
        for topic, payload in msgs:
            self._publish(topic, payload, retain=True)
        log.info("HA discovery published: %d config topics", len(msgs))

    def publish_binary_sensor_discovery(self, device) -> None:
        """Optional per-device binary_sensor (is_known only)."""
        node = "ax6capture"
        object_id = f"device_{device.mac.lower().replace(':', '')}"
        payload = {
            "name": device.name or device.hostname or device.mac,
            "state_topic": f"lan/ax6/ha/device/{object_id}",
            "value_template": "{{ value_json.state }}",
            "json_attributes_topic": f"lan/ax6/ha/device/{object_id}",
            "json_attributes_template": "{{ value_json.attributes | tojson }}",
            "unique_id": f"ax6capture_{object_id}",
            "device_class": "connectivity",
            "device": {
                "identifiers": [f"ax6capture_device_{object_id}"],
                "via_device": "ax6-capture",
                "name": device.name or device.mac,
            },
        }
        self._publish(self._config_topic("binary_sensor", node, object_id),
                      json.dumps(payload, ensure_ascii=False), retain=True)
        self._published.add(object_id)

    # -- presence trackers (device under the AX6 router device) -----------
    def _mac_hex(self, mac: str) -> str:
        return mac.lower().replace(":", "")

    def presence_topic(self, mac: str) -> str:
        return f"lan/ax6/presence/{mac.lower()}"

    def publish_tracker_discovery(self, mac: str, name: str = "") -> None:
        """Per-device device_tracker config (retained, once per MAC).

        Entities merge into the shared 'AX6 Router Devices' device via the
        same identifiers list used by the aggregate sensors.
        """
        mac = mac.lower()
        obj = f"ax6_{self._mac_hex(mac)}"
        payload = {
            "name": name or mac,
            "state_topic": self.presence_topic(mac),
            "payload_home": "HOME",
            "payload_not_home": "NOT_HOME",
            "source_type": "router",
            "unique_id": f"ax6capture_tracker_{self._mac_hex(mac)}",
            "device": {"identifiers": ["ax6-capture"]},
        }
        self._publish(self._config_topic("device_tracker", "ax6capture", obj),
                      json.dumps(payload, ensure_ascii=False), retain=True)
        self._published.add(obj)

    def publish_presence_state(self, mac: str, home: bool) -> None:
        """Retained HOME/NOT_HOME state for one MAC."""
        self._publish(self.presence_topic(mac),
                      "HOME" if home else "NOT_HOME", retain=True)

    def sync_presence(self, snapshot, registry=None) -> int:
        """Align retained presence topics + tracker discovery with a snapshot.

        Iterates registry-known MACs (falls back to snapshot devices when no
        registry): state = HOME if the MAC appears active in the snapshot,
        else NOT_HOME (covers devices the router dropped from HostInfo).
        Returns the number of MACs synced.
        """
        if snapshot is None:
            return 0
        by_mac = {}
        for d in snapshot.devices:
            by_mac.setdefault(d.mac.lower(), d)
        known = set()
        if registry is not None:
            known = {m for m, e in registry.entries.items() if e.get("is_known")}
        macs = known if known else set(by_mac.keys())
        for mac in macs:
            dev = by_mac.get(mac)
            name = ""
            if registry is not None:
                entry = registry.get(mac) or {}
                name = entry.get("custom_name") or ""
            if dev is not None and not name:
                name = dev.name or dev.hostname or ""
            obj = f"ax6_{self._mac_hex(mac)}"
            if obj not in self._published:
                self.publish_tracker_discovery(mac, name)
            self.publish_presence_state(mac, bool(dev is not None and dev.active))
        return len(macs)

    # -- state publishing -------------------------------------------------
    def publish_snapshot_states(self, snapshot) -> None:
        online = self.online_sensor_payload(snapshot)
        listing = self.list_sensor_payload(snapshot)
        self._publish("lan/ax6/ha/online", json.dumps(online, ensure_ascii=False))
        self._publish("lan/ax6/ha/list", json.dumps(listing, ensure_ascii=False))
        if self.per_device:
            for d in snapshot.devices:
                if not d.active:
                    continue
                obj = f"device_{d.mac.lower().replace(':', '')}"
                if obj not in self._published:
                    self.publish_binary_sensor_discovery(d)
                    self._published.add(obj)
                self._publish(
                    f"lan/ax6/ha/device/{obj}",
                    json.dumps(self.binary_sensor_payload(d), ensure_ascii=False),
                )

    def _publish(self, topic: str, payload: str, retain: bool = False):
        if self._cli is None:
            return
        self._cli.publish(topic, payload, qos=0, retain=retain)
