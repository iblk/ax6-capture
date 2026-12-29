"""CLI entry: ax6capture watch/devices/events/test-login."""
from __future__ import annotations

import argparse
import logging
import os
import sys
import time

from .config import load_config
from .models import Snapshot, Device
from .registry import Registry
from .storage import Storage

log = logging.getLogger("ax6capture")


def _build(cfg):
    from .collector import Collector
    from .client import Ax6Client  # sibling module; may not exist yet
    client = Ax6Client(host=cfg.router.host, username=cfg.router.user,
                       password=cfg.router_password(), timeout=cfg.router.timeout)
    storage = Storage(cfg.state_dir, cfg.data_dir, cfg.raw_days)
    registry = Registry(os.path.join(cfg.state_dir, "registry.yaml"))
    return Collector(client, storage, cfg, registry=registry)


def cmd_watch(args) -> int:
    cfg = load_config(args.config)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    if args.dry_run:
        log.info("dry-run: MQTT/Bark output disabled, events only logged")
    interval = args.interval if args.interval is not None else cfg.interval
    try:
        c = _build(cfg)
    except Exception as e:  # client module missing or login failure
        log.error("cannot start: %s", e)
        return 1
    # MQTT / HA discovery (skipped in dry-run or when disabled)
    pub = ha = None
    if not args.dry_run and getattr(cfg, "mqtt", None) and cfg.mqtt.enabled:
        try:
            from .mqtt_out import MqttPublisher
            from .ha_discovery import HaDiscovery
            pub = MqttPublisher(host=cfg.mqtt.host, port=cfg.mqtt.port,
                                username=cfg.mqtt.username or None,
                                password=os.environ.get(cfg.mqtt.password_env) or None,
                                topic_prefix=cfg.mqtt.topic_prefix)
            if not pub.wait_connected(timeout=10):
                log.warning("MQTT not connected yet; will keep retrying in background")
            if getattr(cfg, "ha_discovery", None) and cfg.ha_discovery.enabled:
                ha = HaDiscovery(pub._cli if hasattr(pub, "_cli") else pub,
                                 ha_prefix=cfg.ha_discovery.prefix,
                                 per_device=getattr(cfg.ha_discovery, "per_device", False))
                ha.publish_discovery()
                log.info("HA discovery published")
        except Exception as e:
            log.warning("MQTT/HA init failed (%s); continuing without MQTT", e)
            pub = ha = None
    while True:
        try:
            events = c.poll_once()
            for ev in events:
                log.info("%s %s %s %s", ev["event"], ev["mac"], ev.get("name", ""),
                         ev.get("detail", {}))
                if ev["event"] == "warmup":
                    log.info("warmup until %s", ev["detail"].get("until"))
                elif pub is not None:
                    try:
                        pub.publish_event(ev)
                    except Exception as e:
                        log.warning("mqtt publish_event failed: %s", e)
            if pub is not None and events:
                try:
                    pub.publish_snapshot(c.last_snapshot)
                except Exception as e:
                    log.warning("mqtt publish_snapshot failed: %s", e)
            if ha is not None and getattr(cfg.ha_discovery, "presence_trackers", True):
                try:
                    ha.sync_presence(c.last_snapshot, c.registry)
                except Exception as e:
                    log.warning("ha sync_presence failed: %s", e)
        except KeyboardInterrupt:
            break
        except Exception as e:
            log.error("poll failed: %s", e)
            time.sleep(min(interval, 30))
        time.sleep(interval)
    if pub is not None:
        try:
            pub.close()
        except Exception:
            pass
    return 0


def cmd_devices(args) -> int:
    cfg = load_config(args.config)
    try:
        from .client import Ax6Client
        client = Ax6Client(host=cfg.router.host, username=cfg.router.user,
                           password=cfg.router_password())
        snap = client.get_snapshot()
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if getattr(args, "healthcheck", False):
        # cheap probe: snapshot retrieved == router reachable
        print(f"ok: {snap.active_count}/{snap.total} active")
        return 0
    print(f"{'MAC':<18}{'Active':<8}{'IP':<16}{'Iface':<8}Name")
    for d in sorted(snap.devices, key=lambda x: x.mac):
        print(f"{d.mac:<18}{str(d.active):<8}{d.ip:<16}{d.iface:<8}{d.name or d.hostname}")
    return 0


def cmd_events(args) -> int:
    cfg = load_config(args.config)
    storage = Storage(cfg.state_dir, cfg.data_dir, cfg.raw_days)
    for ev in storage.recent_events(limit=args.tail):
        print(f"{ev['ts_iso']}  {ev['event']:<12}{ev['mac']:<18}{ev['name']}"
              f" {ev['detail'] if ev['detail'] else ''}")
    return 0


def cmd_test_login(args) -> int:
    cfg = load_config(args.config)
    try:
        from .client import Ax6Client
        client = Ax6Client(host=cfg.router.host, username=cfg.router.user,
                           password=cfg.router_password())
        client.login()
        print("login OK")
        client.close()
        return 0
    except Exception as e:
        print(f"login FAILED: {e}", file=sys.stderr)
        return 1


def main(argv: list | None = None) -> int:
    p = argparse.ArgumentParser(prog="ax6capture",
                                description="Huawei AX6 device online/offline capture")
    p.add_argument("--config", "-c", default="config.yaml")
    sub = p.add_subparsers(dest="cmd", required=True)

    w = sub.add_parser("watch", help="daemon poll loop")
    w.add_argument("--interval", type=int, default=None, help="poll interval seconds (default from config)")
    w.add_argument("--dry-run", action="store_true", help="no MQTT/Bark push, log only")
    w.add_argument("--verbose", "-v", action="store_true")
    w.set_defaults(fn=cmd_watch)

    d = sub.add_parser("devices", help="list current devices")
    d.add_argument("--healthcheck", action="store_true",
                   help="exit 0 if router snapshot retrieved (for container healthcheck)")
    d.set_defaults(fn=cmd_devices)

    e = sub.add_parser("events", help="show recent events")
    e.add_argument("--tail", type=int, default=50)
    e.set_defaults(fn=cmd_events)

    sub.add_parser("test-login", help="verify router login").set_defaults(fn=cmd_test_login)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
