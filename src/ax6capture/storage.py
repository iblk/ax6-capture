"""SQLite event/known-device store + raw snapshot JSONL.gz append with daily rotation."""
from __future__ import annotations

import gzip
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone


class Storage:
    def __init__(self, state_dir: str = "state", data_dir: str = "data", raw_days: int = 90):
        self.state_dir = state_dir
        self.data_dir = data_dir
        self.raw_days = raw_days
        os.makedirs(state_dir, exist_ok=True)
        os.makedirs(os.path.join(data_dir, "raw"), exist_ok=True)
        self.db_path = os.path.join(state_dir, "events.db")
        self._conn = sqlite3.connect(self.db_path)
        self._init_db()

    def _init_db(self) -> None:
        c = self._conn
        c.execute(
            """CREATE TABLE IF NOT EXISTS events (
                ts_iso TEXT NOT NULL,
                mac TEXT NOT NULL,
                event TEXT NOT NULL,
                iface TEXT DEFAULT '',
                ip TEXT DEFAULT '',
                name TEXT DEFAULT '',
                vendor TEXT DEFAULT '',
                detail TEXT DEFAULT '{}',
                PRIMARY KEY (ts_iso, mac, event)
            )"""
        )
        c.execute(
            """CREATE TABLE IF NOT EXISTS known_devices (
                mac TEXT PRIMARY KEY,
                custom_name TEXT DEFAULT '',
                vendor TEXT DEFAULT '',
                is_known INTEGER DEFAULT 0,
                first_seen TEXT DEFAULT '',
                last_seen TEXT DEFAULT '',
                iface_hint TEXT DEFAULT ''
            )"""
        )
        c.commit()

    # ---- events ----
    def save_event(self, ev: dict) -> bool:
        """Insert event; returns True if new, False if duplicate (idempotent)."""
        try:
            self._conn.execute(
                "INSERT INTO events (ts_iso,mac,event,iface,ip,name,vendor,detail) VALUES (?,?,?,?,?,?,?,?)",
                (
                    ev["ts_iso"], ev["mac"], ev["event"],
                    ev.get("iface", ""), ev.get("ip", ""), ev.get("name", ""),
                    ev.get("vendor", ""), json.dumps(ev.get("detail", {}), ensure_ascii=False),
                ),
            )
            self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            return False

    def recent_events(self, limit: int = 50) -> list[dict]:
        rows = self._conn.execute(
            "SELECT ts_iso,mac,event,iface,ip,name,vendor,detail FROM events ORDER BY ts_iso DESC LIMIT ?",
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(zip(("ts_iso", "mac", "event", "iface", "ip", "name", "vendor"), r[:-1]))
            d["detail"] = json.loads(r[-1] or "{}")
            out.append(d)
        return out

    # ---- known_devices ----
    def upsert_device(self, mac: str, vendor: str = "", name: str = "",
                      iface: str = "", is_known: bool = False, ts_iso: str = "") -> None:
        mac = mac.lower()
        ts_iso = ts_iso or _now_iso()
        self._conn.execute(
            """INSERT INTO known_devices (mac,custom_name,vendor,is_known,first_seen,last_seen,iface_hint)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(mac) DO UPDATE SET
                 vendor=CASE WHEN excluded.vendor!='' THEN excluded.vendor ELSE known_devices.vendor END,
                 is_known=excluded.is_known,
                 last_seen=excluded.last_seen,
                 iface_hint=CASE WHEN excluded.iface_hint!='' THEN excluded.iface_hint ELSE known_devices.iface_hint END""",
            (mac, name, vendor, int(is_known), ts_iso, ts_iso, iface),
        )
        self._conn.commit()

    def is_known(self, mac: str) -> bool:
        row = self._conn.execute(
            "SELECT is_known FROM known_devices WHERE mac=?", (mac.lower(),)
        ).fetchone()
        return bool(row and row[0])

    # ---- raw JSONL ----
    def append_snapshot(self, snapshot_dict, ts: float | None = None) -> str:
        ts = ts if ts is not None else snapshot_dict.get("ts", time.time())
        # ensure JSON-serializable: Device objects -> dicts
        devices = []
        for d in snapshot_dict.get("devices", []):
            devices.append(d.to_dict() if hasattr(d, "to_dict") else d)
        payload = {k: v for k, v in snapshot_dict.items() if k != "devices"}
        payload["devices"] = devices
        path = os.path.join(self.data_dir, "raw", datetime.fromtimestamp(ts).strftime("%Y%m%d") + ".jsonl.gz")
        with gzip.open(path, "at", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
        return path

    def cleanup_raw(self, days: int | None = None) -> list[str]:
        days = self.raw_days if days is None else days
        cutoff = datetime.now() - timedelta(days=days)
        removed = []
        raw_dir = os.path.join(self.data_dir, "raw")
        if not os.path.isdir(raw_dir):
            return removed
        for fn in os.listdir(raw_dir):
            if not fn.endswith(".jsonl.gz"):
                continue
            try:
                d = datetime.strptime(fn[:8], "%Y%m%d")
            except ValueError:
                continue
            if d < cutoff:
                p = os.path.join(raw_dir, fn)
                os.remove(p)
                removed.append(p)
        return removed

    def close(self) -> None:
        self._conn.close()


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
