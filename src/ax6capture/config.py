"""YAML configuration loading with defaults. Passwords come from env (AX6_PASSWORD)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


@dataclass
class RouterCfg:
    host: str = "192.168.1.1"
    user: str = "admin"
    password_env: str = "AX6_PASSWORD"
    timeout: int = 10


@dataclass
class MqttCfg:
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 1883
    topic_prefix: str = "lan/ax6"
    username: str = ""
    password_env: str = ""


@dataclass
class HaDiscoveryCfg:
    enabled: bool = True
    prefix: str = "homeassistant"
    per_device: bool = False  # per-device binary_sensor for known devices (default off)
    presence_trackers: bool = True  # per-device device_tracker for known devices


@dataclass
class PushCfg:
    new_device: bool = True
    offline: bool = False
    notify_random_mac: bool = False


@dataclass
class Config:
    state_dir: str = "state"
    data_dir: str = "data"
    interval: int = 30
    cooldown_s: int = 600
    offline_strikes: int = 3
    warmup_s: int = 300
    flappy_window: int = 3600
    flappy_max: int = 2
    raw_days: int = 90
    router: RouterCfg = field(default_factory=RouterCfg)
    mqtt: MqttCfg = field(default_factory=MqttCfg)
    ha_discovery: HaDiscoveryCfg = field(default_factory=HaDiscoveryCfg)
    push: PushCfg = field(default_factory=PushCfg)

    def router_password(self, env: dict | None = None) -> str:
        src = os.environ if env is None else env
        return src.get(self.router.password_env, "")


def _apply(obj: Any, data: dict) -> None:
    for k, v in (data or {}).items():
        if hasattr(obj, k):
            cur = getattr(obj, k)
            if hasattr(cur, "__dataclass_fields__") and isinstance(v, dict):
                _apply(cur, v)
            elif isinstance(cur, bool) or isinstance(v, (int, float, str, bool)):
                setattr(obj, k, v)


def load_config(path: str | None = None) -> Config:
    cfg = Config()
    if path and yaml is not None:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        _apply(cfg, data)
    return cfg
