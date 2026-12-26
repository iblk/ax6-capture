"""ax6-capture shared data models. Interface contract — do not rename fields."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
import time


@dataclass
class Device:
    mac: str
    name: str
    hostname: str = ""
    ip: str = ""
    ip6: str = ""
    active: bool = False
    v6active: bool = False
    iface: str = ""          # InterfaceType: 2.4GHz / 5GHz / LAN
    frequency: str = ""
    ssid: str = ""           # Layer2Interface
    rssi: int = 0
    link_rate: int = 0
    tx_kb: int = 0
    rx_kb: int = 0
    up_rate: int = 0
    down_rate: int = 0
    vendor: str = ""
    is_guest: bool = False
    access_record: str = ""
    offline_record: str = ""
    raw: dict = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Snapshot:
    ts: float
    ts_iso: str
    devices: list  # list[Device]
    total: int = 0
    active_count: int = 0

    def by_mac(self) -> dict:
        return {d.mac.lower(): d for d in self.devices if d.mac}


@dataclass
class Event:
    ts_iso: str
    mac: str
    event: str  # online|offline|new_device|flappy|warmup|relogin|error
    iface: str = ""
    ip: str = ""
    name: str = ""
    vendor: str = ""
    detail: dict = field(default_factory=dict)

    @property
    def dedupe_key(self) -> str:
        return f"{self.ts_iso}|{self.mac}|{self.event}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["dedupe_key"] = self.dedupe_key
        return d


def is_randomized_mac(mac: str) -> bool:
    """Locally-administered MAC (randomized/privacy): first byte low 2 bits = binary 10 (0x02 set, 0x01 clear)."""
    try:
        first = int(mac.replace(":", "").replace("-", "")[:2], 16)
    except (ValueError, IndexError):
        return False
    return bool(first & 0x02) and not (first & 0x01)
