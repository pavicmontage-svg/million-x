"""Load settings (YAML or JSON) and secrets (.env / environment)."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

from .schema import Settings

DEFAULT_CONFIG_ENV = "MXBOT_CONFIG"


def _read_mapping(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml  # optional: not available inside the Android app
        except ImportError as e:  # pragma: no cover - depends on environment
            raise RuntimeError("PyYAML is not installed; use a .json settings file") from e
        data = yaml.safe_load(text) or {}
    else:
        data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: top level must be a mapping")
    return data


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = dict(base)
    for k, v in override.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), Mapping):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


PACKAGED_SETTINGS = Path(__file__).with_name("settings.json")   # = config/settings.yaml (kept equal by a test)


def load_settings(path: Optional[str | Path] = None, overrides: Optional[Mapping[str, Any]] = None) -> Settings:
    """Settings = spec defaults <- settings file <- overrides (e.g. from the Android app).
    Pass path="packaged" for the settings shipped inside the package (Android has no YAML)."""
    data: dict[str, Any] = {}
    path = path or os.environ.get(DEFAULT_CONFIG_ENV)
    if path == "packaged":
        path = PACKAGED_SETTINGS
    if path:
        data = _read_mapping(Path(path))
    if overrides:
        data = deep_merge(data, overrides)
    return Settings.parse_obj(data)


# ---- secrets -----------------------------------------------------------------

def parse_env_file(path: str | Path) -> dict[str, str]:
    """Minimal .env parser: KEY=VALUE, optional quotes, '#' comments."""
    out: dict[str, str] = {}
    p = Path(path)
    if not p.exists():
        return out
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        elif " #" in v:
            v = v.split(" #", 1)[0].rstrip()
        out[k] = v
    return out


def _mask(value: str) -> str:
    if not value:
        return ""
    return value[:4] + "…" + f"({len(value)} chars)" if len(value) > 8 else "***"


@dataclass(frozen=True)
class Secrets:
    """API keys and tokens. Never logged: repr() shows masked values only."""

    demo_api_key: str = field(default="", repr=False)
    demo_api_secret: str = field(default="", repr=False)
    # Optional separate spot demo keys; fall back to the futures demo keys.
    demo_spot_api_key: str = field(default="", repr=False)
    demo_spot_api_secret: str = field(default="", repr=False)
    telegram_bot_token: str = field(default="", repr=False)
    telegram_chat_id: str = ""

    ENV_NAMES = {
        "demo_api_key": "BINANCE_DEMO_API_KEY",
        "demo_api_secret": "BINANCE_DEMO_API_SECRET",
        "demo_spot_api_key": "BINANCE_DEMO_SPOT_API_KEY",
        "demo_spot_api_secret": "BINANCE_DEMO_SPOT_API_SECRET",
        "telegram_bot_token": "TELEGRAM_BOT_TOKEN",
        "telegram_chat_id": "TELEGRAM_CHAT_ID",
    }

    @classmethod
    def from_mapping(cls, m: Mapping[str, str]) -> "Secrets":
        return cls(**{f: (m.get(env) or "").strip() for f, env in cls.ENV_NAMES.items()})

    @classmethod
    def load(cls, env_file: Optional[str | Path] = ".env") -> "Secrets":
        merged: dict[str, str] = {}
        if env_file:
            merged.update(parse_env_file(env_file))
        # real environment wins (docker compose env_file / Android bridge)
        merged.update({k: v for k, v in os.environ.items() if k in cls.ENV_NAMES.values()})
        return cls.from_mapping(merged)

    @property
    def spot_key(self) -> str:
        return self.demo_spot_api_key or self.demo_api_key

    @property
    def spot_secret(self) -> str:
        return self.demo_spot_api_secret or self.demo_api_secret

    def has_demo_keys(self) -> bool:
        return bool(self.demo_api_key and self.demo_api_secret)

    def has_telegram(self) -> bool:
        return bool(self.telegram_bot_token and self.telegram_chat_id)

    def secret_values(self) -> list[str]:
        """Values the log redactor must never print."""
        return [v for v in (self.demo_api_key, self.demo_api_secret, self.demo_spot_api_key,
                            self.demo_spot_api_secret, self.telegram_bot_token) if v]

    def describe(self) -> dict[str, str]:
        return {
            "demo_api_key": _mask(self.demo_api_key),
            "demo_api_secret": "set" if self.demo_api_secret else "",
            "demo_spot_api_key": _mask(self.demo_spot_api_key) or "(same as futures)",
            "telegram_bot_token": "set" if self.telegram_bot_token else "",
            "telegram_chat_id": self.telegram_chat_id,
        }
