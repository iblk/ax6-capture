"""Regression: MqttPublisher.publish_event receives plain dicts from cli watch loop.

Bug report (2026-12-26): production watch loop emits events via
``make_event()`` (plain dict), but ``publish_event()`` called
``event.to_dict()`` -> AttributeError swallowed as WARNING, so no real
device event ever reached MQTT/Bark. See docs: issue #1.
"""
from __future__ import annotations

import json

import pytest

from ax6capture.events import make_event


class _FakeClient:
    """Captures publish() calls; mimics paho-mqtt v2 client."""

    def __init__(self):
        self.published = []

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, qos, retain))
        return self

    def connect(self, *a, **k):
        return self

    def loop_start(self):
        return self


@pytest.fixture
def publisher():
    from ax6capture.mqtt_out import MqttPublisher

    pub = MqttPublisher(host="127.0.0.1", username=None, password=None)
    pub._cli = _FakeClient()
    pub._connected.set()
    return pub


def test_publish_event_accepts_plain_dict(publisher):
    """make_event() returns a dict; publish_event must not call .to_dict()."""
    ev = make_event(
        "new_device",
        None,
        "2026-12-26T21:09:22+08:00",
        None,
    )
    ev.update(mac="d4:f9:21:ab:13:28", ip="192.168.3.22",
              name="海信VIDAA电视", vendor="Hisense", iface="2.4GHz")
    publisher.publish_event(ev)
    topic, payload, qos, retain = publisher._cli.published[0]
    assert topic == "lan/ax6/device_events"
    assert qos == 1 and retain is False
    body = json.loads(payload)
    assert body["event"] == "new_device"
    assert body["name"] == "海信VIDAA电视"


def test_publish_event_accepts_object_with_to_dict(publisher):
    """Back-compat: objects exposing to_dict() still work."""
    class _Ev(dict):
        def to_dict(self):
            return dict(self)

    ev = _Ev(make_event("online", None, "2026-12-26T21:09:22+08:00"))
    ev["mac"] = "aa:bb:cc:dd:ee:99"
    publisher.publish_event(ev)
    body = json.loads(publisher._cli.published[0][1])
    assert body["event"] == "online"


def test_on_connect_tolerates_reason_code_variants():
    """Regression: is_failure() may be method, bool attr or missing depending
    on paho build; _on_connect must never raise 'bool' object is not callable."""
    from ax6capture.mqtt_out import MqttPublisher

    pub = MqttPublisher(host="127.0.0.1", username=None, password=None)

    class _RC:
        def __init__(self, value, has_bool_attr=False):
            self.value = value
            if has_bool_attr:
                self.is_failure = value != 0  # bool attr, not callable

    variants = [
        _RC(0),                          # enum-like with .value (success)
        _RC(0, has_bool_attr=True),      # bool attr (crashed before fix)
        0,                               # plain int (paho v1 style)
        "Success",                       # string code
    ]
    for rc in variants:
        pub._connected.clear()
        pub._on_connect(None, None, {}, rc, None)
        assert pub._connected.is_set(), f"failed for {rc!r}"

    pub._connected.clear()
    pub._on_connect(None, None, {}, _RC(2), None)  # failure code
    assert not pub._connected.is_set()
    pub._connected.clear()
    pub._on_connect(None, None, {}, 2, None)       # failure code, plain int
    assert not pub._connected.is_set()
