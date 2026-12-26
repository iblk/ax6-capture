"""Collector: poll snapshots from client, judge online/offline/new_device events."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from datetime import datetime, timezone

from .events import make_event, offline_event_from_record
from .models import is_randomized_mac


def _now_iso(ts: float | None = None) -> str:
    t = ts if ts is not None else time.time()
    return datetime.fromtimestamp(t, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


class Collector:
    """client: object with .get_snapshot() -> Snapshot (duck-typed; Ax6Client or test stub).
    storage: Storage; cfg: Config."""

    def __init__(self, client, storage, cfg, registry=None, clock=time.time):
        self.client = client
        self.storage = storage
        self.cfg = cfg
        self.registry = registry
        self.clock = clock
        self.last_snapshot = None  # latest Snapshot, for MQTT summary publishing
        self._last_active: dict[str, bool] = {}      # mac -> last active state
        self._ever_active: set[str] = set()          # macs seen active at least once
        self._inactive_strikes: dict[str, int] = defaultdict(int)
        self._offline_emitted: set[str] = set()      # macs with pending offline already sent
        self._last_event_ts: dict[tuple, float] = {}  # (mac,event) -> ts of last emitted
        self._flips: dict[str, deque] = defaultdict(lambda: deque(maxlen=50))  # mac -> ts list of online/offline
        self._warmup_until: float = 0.0
        self._baseline_active: int | None = None
        self._last_active_count: int | None = None

    # ---------------- helpers ----------------
    def _in_warmup(self) -> bool:
        return self.clock() < self._warmup_until

    def _enter_warmup(self, reason: str, now: float) -> dict:
        self._warmup_until = now + self.cfg.warmup_s
        ev = make_event("warmup", None, _now_iso(now), {"reason": reason,
                                                        "until": _now_iso(self._warmup_until)})
        ev["mac"] = ""
        self.storage.save_event(ev)
        return ev

    def _cooldown_ok(self, mac: str, event: str, now: float) -> bool:
        key = (mac.lower(), event)
        last = self._last_event_ts.get(key)
        if last is not None and now - last < self.cfg.cooldown_s:
            return False
        return True

    def _flappy(self, mac: str, now: float) -> bool:
        """True if this MAC flipped (online+offline) more than flappy_max within window."""
        win = self.cfg.flappy_window
        recent = [t for t in self._flips[mac.lower()] if now - t < win]
        self._flips[mac.lower()] = deque(recent, maxlen=50)
        return len(recent) > self.cfg.flappy_max

    # ---------------- main ----------------
    def poll_once(self) -> list[dict]:
        snap = self.client.get_snapshot()
        self.last_snapshot = snap
        now = snap.ts if snap.ts else self.clock()
        self.storage.append_snapshot(snap.to_dict() if hasattr(snap, "to_dict") else vars(snap), ts=now)

        events: list[dict] = []
        by_mac = snap.by_mac()
        seen_macs = set(by_mac.keys())

        # --- warmup trigger: startup (no baseline) or active_count drop >50% ---
        drop = (self._last_active_count is not None and self._last_active_count >= 3
                and snap.active_count < self._last_active_count * 0.5)
        startup = (self._baseline_active is None) and now >= self._warmup_until
        if startup or (drop and now >= self._warmup_until):
            reason = "startup" if startup else "active_count_drop"
            events.append(self._enter_warmup(reason, now))
        self._baseline_active = snap.active_count
        self._last_active_count = snap.active_count

        warmup = now < self._warmup_until

        # --- per-device judgement ---
        for mac, dev in by_mac.items():
            ml = mac.lower()
            seen_macs.add(ml)
            is_rand = is_randomized_mac(mac)

            if dev.active:
                # online detection
                # online detection
                if (not warmup and self._last_active.get(ml) is False
                        and self._cooldown_ok(ml, "online", now)):
                    self._flips[ml].append(now)
                    if self._flappy(ml, now):
                        fe = make_event("flappy", dev, _now_iso(now),
                                        {"flips_in_window": len(self._flips[ml])})
                        self.storage.save_event(fe)
                        events.append(fe)
                    else:
                        ev = make_event("online", dev, _now_iso(now))
                        self.storage.save_event(ev)
                        self._last_event_ts[(ml, "online")] = now
                        events.append(ev)
                self._ever_active.add(ml)
                self._inactive_strikes[ml] = 0
                self._offline_emitted.discard(ml)

                # new device detection
                if self.registry is not None:
                    created = self.registry.ensure(mac, vendor=dev.vendor, name=dev.name,
                                                   iface=dev.iface, ts_iso=_now_iso(now))
                    if created and not warmup:
                        detail = {}
                        if is_rand:
                            detail["random_mac"] = True
                            detail["suppress_push"] = True
                        ev = make_event("new_device", dev, _now_iso(now), detail)
                        self.storage.save_event(ev)
                        events.append(ev)
            else:
                # offline hysteresis: consecutive inactive strikes
                self._inactive_strikes[ml] += 1
                if (ml in self._ever_active
                        and self._inactive_strikes[ml] >= self.cfg.offline_strikes
                        and ml not in self._offline_emitted
                        and not warmup):
                    self._flips[ml].append(now)
                    if self._flappy(ml, now):
                        fe = make_event("flappy", dev, _now_iso(now),
                                        {"flips_in_window": len(self._flips[ml])})
                        self.storage.save_event(fe)
                        events.append(fe)
                    elif self._cooldown_ok(ml, "offline", now):
                        ev = offline_event_from_record(dev, self._inactive_strikes[ml])
                        self.storage.save_event(ev)
                        self._last_event_ts[(ml, "offline")] = now
                        events.append(ev)
                    self._offline_emitted.add(ml)

            self._last_active[ml] = bool(dev.active)

        return events
