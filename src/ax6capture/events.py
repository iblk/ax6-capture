"""Event judgement helpers (pure logic, testable without network)."""
from __future__ import annotations

from datetime import datetime, timezone

from .models import Device, Snapshot, is_randomized_mac


def parse_router_ts(s: str) -> float | None:
    """Parse router record like 'YYYY-MM-DD HH:MM:SS#x#x' to epoch seconds (local time)."""
    if not s:
        return None
    first = s.split("#")[0].strip()
    try:
        dt = datetime.strptime(first, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return dt.timestamp()


def make_event(event: str, dev: Device | None, ts_iso: str, detail: dict | None = None) -> dict:
    d = dev or Device(mac="", name="")
    return {
        "ts_iso": ts_iso,
        "mac": d.mac,
        "event": event,
        "iface": d.iface or "",
        "ip": d.ip or "",
        "name": d.name or d.hostname or "",
        "vendor": d.vendor or "",
        "detail": detail or {},
    }


def offline_event_from_record(dev: Device, strikes: int) -> dict | None:
    """Build offline event using router-side OfflineRecord timestamp if available."""
    ts = parse_router_ts(dev.offline_record)
    detail = {"strikes": strikes}
    if ts is not None:
        detail["offline_record"] = dev.offline_record.split("#")[0]
        ts_iso = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().isoformat(timespec="seconds")
    else:
        ts_iso = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        detail["offline_record_missing"] = True
    return make_event("offline", dev, ts_iso, detail)
