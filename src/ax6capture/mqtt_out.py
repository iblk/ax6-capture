"""MQTT output: retained snapshot summary + QoS1 device events (paho-mqtt v2 API)."""
from __future__ import annotations

import json
import logging
import threading

log = logging.getLogger(__name__)

DEFAULT_TOPIC_DEVICES = "lan/ax6/devices"
DEFAULT_TOPIC_EVENTS = "lan/ax6/device_events"


def _compact_device(d) -> dict:
    """Slim per-device dict for the snapshot summary."""
    return {
        "mac": d.mac,
        "name": d.name or d.hostname,
        "ip": d.ip,
        "active": bool(d.active),
        "iface": d.iface,
        "vendor": d.vendor,
        "is_guest": bool(d.is_guest),
    }


def snapshot_summary_payload(snapshot) -> str:
    """Retained snapshot summary: ts / total / active / compact device array."""
    return json.dumps(
        {
            "ts": snapshot.ts,
            "ts_iso": snapshot.ts_iso,
            "total": snapshot.total,
            "active": snapshot.active_count,
            "devices": [_compact_device(d) for d in snapshot.devices],
        },
        ensure_ascii=False,
    )


class MqttPublisher:
    """Publishes snapshots and events; auto-reconnects on disconnect."""

    def __init__(
        self,
        host: str,
        port: int = 1883,
        username: str | None = None,
        password: str | None = None,
        topic_prefix: str = "lan/ax6",
        client_id: str = "ax6capture",
    ):
        self.topic_devices = f"{topic_prefix}/devices"
        self.topic_events = f"{topic_prefix}/device_events"
        self._connected = threading.Event()
        self._cli = None
        self._host, self._port = host, port
        self._username, self._password = username, password
        self._client_id = client_id
        self._connect()

    def _connect(self):
        # Deferred import so environments without paho-mqtt (tests) don't block.
        import paho.mqtt.client as mqtt

        cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self._client_id)
        if self._username:
            cli.username_pw_set(self._username, self._password)
        cli.on_connect = self._on_connect
        cli.on_disconnect = self._on_disconnect
        # paho auto-reconnects with exponential backoff once connect_async is used.
        cli.reconnect_delay_set(min_delay=1, max_delay=120)
        cli.connect_async(self._host, self._port)
        cli.loop_start()
        self._cli = cli

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        # paho v2 passes a ReasonCode enum: int() raises, is_failure() is a
        # method on some builds but a plain bool attribute on others.
        # Normalize via .value (falls back to the raw code) before comparing.
        rc = getattr(reason_code, "value", reason_code)
        try:
            failed = int(rc) != 0
        except (TypeError, ValueError):
            failed = str(reason_code) not in ("Success", "0", "0x00")
        if not failed:
            self._connected.set()
            log.info("MQTT connected %s:%s", self._host, self._port)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self._connected.clear()
        log.warning("MQTT disconnected (rc=%s); auto-reconnect scheduled", reason_code)

    def wait_connected(self, timeout: float = 10.0) -> bool:
        return self._connected.wait(timeout)

    def publish_snapshot(self, snapshot) -> None:
        """Retained snapshot summary on <prefix>/devices."""
        if self._cli is None:
            return
        self._cli.publish(
            self.topic_devices, snapshot_summary_payload(snapshot),
            qos=0, retain=True,
        )

    def publish_event(self, event) -> None:
        """QoS1, non-retained event on <prefix>/device_events."""
        if self._cli is None:
            return
        self._cli.publish(
            self.topic_events, json.dumps(
                event.to_dict() if hasattr(event, "to_dict") else event,
                ensure_ascii=False,
            ),
            qos=1, retain=False,
        )

    def close(self):
        if self._cli is not None:
            self._cli.loop_stop()
            self._cli.disconnect()
            self._cli = None
