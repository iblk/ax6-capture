"""Device identity registry backed by state/registry.yaml (master source of truth)."""
from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class Registry:
    FIELDS = ("mac", "custom_name", "vendor", "is_known", "first_seen", "last_seen", "iface_hint")

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.entries: dict[str, dict] = {}
        self.load()

    def load(self) -> None:
        self.entries = {}
        if os.path.exists(self.path) and yaml is not None:
            with open(self.path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            for e in data.get("devices", []):
                if e.get("mac"):
                    self.entries[e["mac"].lower()] = {k: e.get(k, self._default(k)) for k in self.FIELDS}

    @staticmethod
    def _default(key: str):
        return {"custom_name": "", "vendor": "", "iface_hint": ""}.get(key, "" if key != "is_known" else False)

    def save(self) -> None:
        """Atomic write: dump to tmp file in same dir, then os.replace."""
        if yaml is None:
            return
        data = {"devices": [self.entries[m] for m in sorted(self.entries)]}
        d = os.path.dirname(self.path) or "."
        fd, tmp = tempfile.mkstemp(prefix=".registry_", suffix=".yaml", dir=d)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

    def get(self, mac: str) -> dict | None:
        return self.entries.get(mac.lower())

    def is_known(self, mac: str) -> bool:
        e = self.get(mac)
        return bool(e and e.get("is_known"))

    def ensure(self, mac: str, vendor: str = "", name: str = "", iface: str = "", ts_iso: str = "") -> bool:
        """Add entry for MAC if missing. Returns True if newly created (=> new device)."""
        mac = mac.lower()
        ts_iso = ts_iso or _now_iso()
        if mac in self.entries:
            e = self.entries[mac]
            e["last_seen"] = ts_iso
            if vendor and not e.get("vendor"):
                e["vendor"] = vendor
            if iface and not e.get("iface_hint"):
                e["iface_hint"] = iface
            self.save()
            return False
        self.entries[mac] = {
            "mac": mac,
            "custom_name": name or "",
            "vendor": vendor or "",
            "is_known": False,  # new MAC: user must confirm via manual edit
            "first_seen": ts_iso,
            "last_seen": ts_iso,
            "iface_hint": iface or "",
        }
        self.save()
        return True

    def set_known(self, mac: str, known: bool = True) -> None:
        e = self.get(mac)
        if e:
            e["is_known"] = known
            self.save()
