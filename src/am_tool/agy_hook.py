"""Official Antigravity CLI (`agy`) statusLine live telemetry collector & hook setup."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from am_tool.accounts import read_accounts_report
from am_tool.alerts import evaluate_alerts, filter_alerts_by_cooldown
from am_tool.config import ToolConfig
from am_tool.cost import calculate_cost_report
from am_tool.notify import send_alert_toast
from am_tool.storage import locked_save_json
from am_tool.usage import read_usage_report

DEFAULT_AGY_SETTINGS_PATH = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"


def _fmt_short(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def build_hook_command() -> str:
    return f'"{sys.executable}" -m am_tool.cli hook collect'


def collect_hook(stdin_text: str, cfg: ToolConfig, notify: bool = True) -> tuple[str, dict[str, Any]]:
    try:
        payload = json.loads(stdin_text) if stdin_text.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    payload["recorded_at_epoch"] = time.time()
    locked_save_json(cfg.live_agy_path, payload, indent=2)

    model_info = payload.get("model") if isinstance(payload.get("model"), dict) else {}
    model_name = str(model_info.get("display_name") or model_info.get("id") or "agy")

    cw = payload.get("context_window") if isinstance(payload.get("context_window"), dict) else {}
    used_pct = cw.get("used_percentage")
    total_in = int(cw.get("total_input_tokens") or 0)
    total_out = int(cw.get("total_output_tokens") or 0)

    quota_map = payload.get("quota") if isinstance(payload.get("quota"), dict) else {}
    min_q_pct: float | None = None
    for _, qv in quota_map.items():
        if isinstance(qv, dict) and isinstance(qv.get("remaining_fraction"), (int, float)):
            pct = float(qv["remaining_fraction"]) * 100.0
            min_q_pct = pct if min_q_pct is None else min(min_q_pct, pct)

    cost_obj = payload.get("cost") if isinstance(payload.get("cost"), dict) else {}
    cost_usd = cost_obj.get("total_usd")

    if notify:
        acct_rep = read_accounts_report(cfg.accounts_db_path, mask_email=cfg.mask_email)
        usage_rep = read_usage_report(
            cfg.audit_db_path,
            window=cfg.default_window,
            model_context_limits=acct_rep.model_context_limits,
            live_agy_path=cfg.live_agy_path,
        )
        cost_rep = calculate_cost_report(usage_rep, cfg.pricing)
        alerts = evaluate_alerts(acct_rep, usage_rep, cost_rep, cfg.thresholds)
        fresh = filter_alerts_by_cooldown(alerts, cfg.alert_state_path, cfg.thresholds.toast_cooldown_seconds)
        if fresh:
            send_alert_toast(fresh[0].title, fresh[0].message, severity=fresh[0].severity)

    parts = [model_name]
    if isinstance(used_pct, (int, float)):
        parts.append(f"ctx {float(used_pct):.1f}%")
    if total_in or total_out:
        parts.append(f"tok {_fmt_short(total_in + total_out)}")
    if min_q_pct is not None:
        parts.append(f"quota {min_q_pct:.0f}%")
    if isinstance(cost_usd, (int, float)):
        parts.append(f"${float(cost_usd):.3f}")
    return " | ".join(parts), payload


def install_hook(settings_path: Path | None = None) -> dict[str, Any]:
    target = (settings_path or DEFAULT_AGY_SETTINGS_PATH).expanduser()
    existing: dict[str, Any] = {}
    if target.exists():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError) as exc:
            return {"ok": False, "error": f"Failed reading {target}: {exc}", "path": str(target)}

    cmd = build_hook_command()
    existing["statusLine"] = {
        "type": "command",
        "command": cmd,
        "enabled": True,
        "stack_with_default": True,
    }
    locked_save_json(target, existing, indent=2)
    return {"ok": True, "path": str(target), "command": cmd, "enabled": True}


def uninstall_hook(settings_path: Path | None = None) -> dict[str, Any]:
    target = (settings_path or DEFAULT_AGY_SETTINGS_PATH).expanduser()
    if not target.exists():
        return {"ok": True, "path": str(target), "removed": False, "message": "Settings file does not exist"}
    try:
        existing = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(existing, dict):
            existing = {}
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "path": str(target), "error": str(exc)}

    had = "statusLine" in existing
    existing.pop("statusLine", None)
    locked_save_json(target, existing, indent=2)
    return {"ok": True, "path": str(target), "removed": had}


def get_hook_status(cfg: ToolConfig, settings_path: Path | None = None) -> dict[str, Any]:
    target = (settings_path or DEFAULT_AGY_SETTINGS_PATH).expanduser()
    configured = False
    enabled = False
    command = ""
    if target.exists():
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
            sl = data.get("statusLine") if isinstance(data, dict) else None
            if isinstance(sl, dict):
                configured = "am_tool.cli" in str(sl.get("command", ""))
                enabled = bool(sl.get("enabled", True))
                command = str(sl.get("command", ""))
        except (OSError, json.JSONDecodeError):
            pass

    live_exists = cfg.live_agy_path.exists()
    live_age_s: float | None = None
    if live_exists:
        try:
            live_age_s = round(time.time() - cfg.live_agy_path.stat().st_mtime, 1)
        except OSError:
            live_age_s = None

    return {
        "settings_path": str(target),
        "configured": configured,
        "enabled": enabled,
        "command": command,
        "live_telemetry_path": str(cfg.live_agy_path),
        "live_telemetry_exists": live_exists,
        "live_telemetry_age_seconds": live_age_s,
    }
