"""Configuration management (~/.am-tool/config.json)."""

from __future__ import annotations

import copy
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from am_tool.storage import locked_save_json

DEFAULT_DATA_DIR = Path.home() / ".antigravity-agent"
DEFAULT_STATE_DIR = Path.home() / ".am-tool"
DEFAULT_INSTALL_DIR = Path(
    os.environ.get(
        "ANTIGRAVITY_MANAGER_HOME",
        str(Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Programs" / "antigravity-manager"),
    )
)

DEFAULT_WATCH_PROCESSES = [
    "Antigravity.exe",
    "Antigravity IDE.exe",
    "antigravity-manager.exe",
    "agy.exe",
]

DEFAULT_PRICING: dict[str, dict[str, float]] = {
    "gemini-2.5-flash": {"input": 0.15, "cached_input": 0.0375, "output": 0.60, "reasoning": 3.50},
    "gemini-2.5-pro": {"input": 1.25, "cached_input": 0.3125, "output": 10.00, "reasoning": 10.00},
    "gemini-3-flash": {"input": 0.20, "cached_input": 0.05, "output": 0.80, "reasoning": 2.50},
    "gemini-3.5-flash": {"input": 0.25, "cached_input": 0.06, "output": 1.00, "reasoning": 3.00},
    "gemini-3.8-flash": {"input": 0.30, "cached_input": 0.075, "output": 1.20, "reasoning": 3.50},
    "gemini-4-argon": {"input": 1.50, "cached_input": 0.375, "output": 10.00, "reasoning": 10.00},
    "gemini-4-neon": {"input": 2.00, "cached_input": 0.50, "output": 12.00, "reasoning": 12.00},
    "claude-sonnet": {"input": 3.00, "cached_input": 0.30, "output": 15.00, "reasoning": 15.00},
    "claude-opus": {"input": 15.00, "cached_input": 1.50, "output": 75.00, "reasoning": 75.00},
    "claude-haiku": {"input": 0.80, "cached_input": 0.08, "output": 4.00, "reasoning": 4.00},
    "gpt-": {"input": 2.50, "cached_input": 1.25, "output": 10.00, "reasoning": 10.00},
    "default": {"input": 1.00, "cached_input": 0.25, "output": 5.00, "reasoning": 5.00},
}


@dataclass
class AlertThresholds:
    min_quota_warn_pct: float = 20.0
    min_quota_crit_pct: float = 5.0
    max_context_warn_pct: float = 80.0
    max_context_crit_pct: float = 92.0
    max_daily_cost_usd: float = 10.0
    max_session_cost_usd: float = 2.5
    toast_cooldown_seconds: int = 900


@dataclass
class AutoSwitchConfig:
    enabled: bool = False
    target: str = "agy"
    family: str = "all"
    model: str | None = None
    trigger_quota_pct: float = 15.0
    min_candidate_quota_pct: float = 25.0
    min_gain_pct: float = 10.0
    cooldown_seconds: int = 600
    auto_start_core: bool = True


@dataclass
class ToolConfig:
    data_dir: str = str(DEFAULT_DATA_DIR)
    state_dir: str = str(DEFAULT_STATE_DIR)
    install_dir: str = str(DEFAULT_INSTALL_DIR)
    default_window: str = "24h"
    watch_processes: list[str] = field(default_factory=lambda: list(DEFAULT_WATCH_PROCESSES))
    thresholds: AlertThresholds = field(default_factory=AlertThresholds)
    auto_switch: AutoSwitchConfig = field(default_factory=AutoSwitchConfig)
    pricing: dict[str, dict[str, float]] = field(default_factory=lambda: copy.deepcopy(DEFAULT_PRICING))
    mask_email: bool = False

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir).expanduser()

    @property
    def state_path(self) -> Path:
        return Path(self.state_dir).expanduser()

    @property
    def install_path(self) -> Path:
        return Path(self.install_dir).expanduser()

    @property
    def accounts_db_path(self) -> Path:
        return self.data_path / "cloud_accounts.db"

    @property
    def audit_db_path(self) -> Path:
        return self.data_path / "proxy-state" / "request-audit.db"

    @property
    def alert_state_path(self) -> Path:
        return self.state_path / "alert_state.json"

    @property
    def live_agy_path(self) -> Path:
        return self.state_path / "live_agy_telemetry.json"

    @property
    def snapshots_dir(self) -> Path:
        return self.state_path / "snapshots"

    @property
    def watcher_state_path(self) -> Path:
        return self.state_path / "watcher.state.json"

    @property
    def switch_history_path(self) -> Path:
        return self.state_path / "switch_history.json"

    @property
    def switch_state_path(self) -> Path:
        return self.state_path / "switch_state.json"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def get_config_path(state_dir: str | Path | None = None) -> Path:
    root = Path(state_dir).expanduser() if state_dir else Path(os.environ.get("AM_TOOL_STATE_DIR", DEFAULT_STATE_DIR))
    return root / "config.json"


def _merge_raw(raw: dict[str, Any], cfg: ToolConfig) -> ToolConfig:
    if isinstance(raw.get("data_dir"), str):
        cfg.data_dir = raw["data_dir"]
    if isinstance(raw.get("install_dir"), str):
        cfg.install_dir = raw["install_dir"]
    if isinstance(raw.get("default_window"), str):
        cfg.default_window = raw["default_window"]
    if isinstance(raw.get("mask_email"), bool):
        cfg.mask_email = raw["mask_email"]
    if isinstance(raw.get("watch_processes"), list):
        cfg.watch_processes = [str(p) for p in raw["watch_processes"] if str(p).strip()]
    if isinstance(raw.get("thresholds"), dict):
        t = raw["thresholds"]
        for name in (
            "min_quota_warn_pct",
            "min_quota_crit_pct",
            "max_context_warn_pct",
            "max_context_crit_pct",
            "max_daily_cost_usd",
            "max_session_cost_usd",
        ):
            if name in t:
                setattr(cfg.thresholds, name, float(t[name]))
        if "toast_cooldown_seconds" in t:
            cfg.thresholds.toast_cooldown_seconds = int(t["toast_cooldown_seconds"])
    if isinstance(raw.get("auto_switch"), dict):
        s = raw["auto_switch"]
        if "enabled" in s:
            cfg.auto_switch.enabled = bool(s["enabled"])
        if "auto_start_core" in s:
            cfg.auto_switch.auto_start_core = bool(s["auto_start_core"])
        for str_name in ("target", "family"):
            if str_name in s and isinstance(s[str_name], str):
                setattr(cfg.auto_switch, str_name, s[str_name].lower())
        if "model" in s:
            cfg.auto_switch.model = str(s["model"]) if s["model"] else None
        for float_name in ("trigger_quota_pct", "min_candidate_quota_pct", "min_gain_pct"):
            if float_name in s:
                setattr(cfg.auto_switch, float_name, float(s[float_name]))
        if "cooldown_seconds" in s:
            cfg.auto_switch.cooldown_seconds = int(s["cooldown_seconds"])
    if isinstance(raw.get("pricing"), dict):
        for model_key, rates in raw["pricing"].items():
            if isinstance(rates, dict):
                cfg.pricing[str(model_key)] = {
                    k: float(v) for k, v in rates.items() if k in {"input", "cached_input", "output", "reasoning"}
                }
    return cfg


def load_config(
    data_dir: str | Path | None = None,
    state_dir: str | Path | None = None,
    mask_email: bool | None = None,
) -> ToolConfig:
    resolved_state = str(Path(state_dir).expanduser()) if state_dir else os.environ.get("AM_TOOL_STATE_DIR", str(DEFAULT_STATE_DIR))
    cfg = ToolConfig(state_dir=resolved_state)

    if env_data := os.environ.get("ANTIGRAVITY_MANAGER_DATA_DIR"):
        cfg.data_dir = env_data

    cfg_path = get_config_path(resolved_state)
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg = _merge_raw(raw, cfg)
                cfg.state_dir = resolved_state
        except (OSError, json.JSONDecodeError):
            pass

    if data_dir is not None:
        cfg.data_dir = str(Path(data_dir).expanduser())
    if mask_email is not None:
        cfg.mask_email = mask_email
    return cfg


def save_config(cfg: ToolConfig) -> Path:
    cfg_path = get_config_path(cfg.state_dir)
    locked_save_json(cfg_path, cfg.to_dict(), indent=2)
    return cfg_path


def reset_config(state_dir: str | Path | None = None) -> ToolConfig:
    resolved_state = str(Path(state_dir).expanduser()) if state_dir else os.environ.get("AM_TOOL_STATE_DIR", str(DEFAULT_STATE_DIR))
    cfg = ToolConfig(state_dir=resolved_state)
    save_config(cfg)
    return cfg


def set_config_value(cfg: ToolConfig, key: str, value: str) -> ToolConfig:
    parts = key.split(".")
    if len(parts) == 1:
        if key in {"data_dir", "install_dir", "default_window"}:
            setattr(cfg, key, value)
        elif key == "mask_email":
            cfg.mask_email = value.strip().lower() in {"1", "true", "yes", "on"}
        elif key == "watch_processes":
            cfg.watch_processes = [v.strip() for v in value.split(",") if v.strip()]
        else:
            raise ValueError(f"Unsupported config key: {key}")
    elif len(parts) == 2 and parts[0] == "thresholds":
        field_name = parts[1]
        if not hasattr(cfg.thresholds, field_name):
            raise ValueError(f"Unknown threshold key: {field_name}")
        if field_name == "toast_cooldown_seconds":
            setattr(cfg.thresholds, field_name, int(value))
        else:
            setattr(cfg.thresholds, field_name, float(value))
    elif len(parts) == 2 and parts[0] == "auto_switch":
        field_name = parts[1]
        if not hasattr(cfg.auto_switch, field_name):
            raise ValueError(f"Unknown auto_switch key: {field_name}")
        if field_name in {"enabled", "auto_start_core"}:
            setattr(cfg.auto_switch, field_name, value.strip().lower() in {"1", "true", "yes", "on"})
        elif field_name == "cooldown_seconds":
            setattr(cfg.auto_switch, field_name, int(value))
        elif field_name in {"trigger_quota_pct", "min_candidate_quota_pct", "min_gain_pct"}:
            setattr(cfg.auto_switch, field_name, float(value))
        elif field_name == "model":
            cfg.auto_switch.model = value.strip() or None
        elif field_name == "target":
            v = value.strip().lower()
            if v not in {"agy", "classic", "ide"}:
                raise ValueError("auto_switch.target must be agy, classic, or ide")
            cfg.auto_switch.target = v
        elif field_name == "family":
            v = value.strip().lower()
            if v not in {"all", "gemini", "claude"}:
                raise ValueError("auto_switch.family must be all, gemini, or claude")
            cfg.auto_switch.family = v
    elif len(parts) == 3 and parts[0] == "pricing":
        _, model_key, rate_key = parts
        if rate_key not in {"input", "cached_input", "output", "reasoning"}:
            raise ValueError(f"Unknown pricing field: {rate_key}")
        entry = cfg.pricing.setdefault(model_key, dict(cfg.pricing["default"]))
        entry[rate_key] = float(value)
    else:
        raise ValueError(f"Invalid config key path: {key}")

    save_config(cfg)
    return cfg
