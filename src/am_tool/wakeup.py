"""Wake-up process watcher daemon and Windows Startup autostart installer."""

from __future__ import annotations

import csv
import io
import os
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from am_tool.accounts import read_accounts_report
from am_tool.alerts import Alert, evaluate_alerts, filter_alerts_by_cooldown
from am_tool.config import ToolConfig
from am_tool.cost import calculate_cost_report
from am_tool.notify import send_alert_toast
from am_tool.storage import locked_save_json
from am_tool.switcher import execute_switch
from am_tool.usage import read_usage_report

STARTUP_SCRIPT_NAME = "AntigravityUsageWatcher.vbs"


@dataclass
class WakeupCycleResult:
    timestamp: str
    active_processes: list[str]
    was_active: bool
    is_active: bool
    woke_up: bool
    popup_launched: bool
    popup_pid: int | None
    alerts_total: int
    toasts_sent: int
    auto_switch: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def detect_running_processes(target_names: list[str]) -> list[str]:
    if sys.platform != "win32":
        return []
    wanted = {name.lower(): name for name in target_names}
    try:
        proc = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return []

    found: list[str] = []
    seen: set[str] = set()
    for row in csv.reader(io.StringIO(proc.stdout)):
        if not row:
            continue
        img = row[0].strip()
        key = img.lower()
        if key in wanted and key not in seen:
            seen.add(key)
            found.append(img)
    return found


def _is_pid_running(pid: int | None) -> bool:
    if not pid or pid <= 0 or sys.platform != "win32":
        return False
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=6,
        )
        return str(pid) in proc.stdout
    except (OSError, subprocess.SubprocessError):
        return False


def launch_live_console(cfg: ToolConfig) -> int | None:
    if sys.platform != "win32":
        return None
    py = sys.executable
    if py.lower().endswith("pythonw.exe"):
        candidate = Path(py).with_name("python.exe")
        if candidate.exists():
            py = str(candidate)

    cli_args = [py, "-m", "am_tool.cli", "--data-dir", str(cfg.data_path), "live", "--exit-when-closed"]
    wt = shutil.which("wt.exe")
    creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    try:
        if wt:
            proc = subprocess.Popen([wt, "--title", "AM-TOOL // Antigravity Live Monitor", *cli_args], close_fds=True)
            return proc.pid
        proc = subprocess.Popen(cli_args, creationflags=creationflags, close_fds=True)
        return proc.pid
    except OSError:
        return None


def _wake_toast_summary(accounts_count: int, lowest_pct: float | None, usage_tokens: int, cost_usd: float, alerts: list[Alert]) -> tuple[str, str, str]:
    q_txt = f"{lowest_pct:.0f}%" if lowest_pct is not None else "n/a"
    if alerts:
        top = alerts[0]
        return (top.title, f"{top.message} ({usage_tokens:,} tok / ${cost_usd:.2f})", top.severity)
    return (
        "Antigravity Active - Monitor Ready",
        f"{accounts_count} account(s) | Min quota: {q_txt} | Window tokens: {usage_tokens:,} (${cost_usd:.2f})",
        "warning",
    )


def run_wakeup_cycle(
    cfg: ToolConfig,
    mode: str = "popup",
    was_active: bool = False,
    popup_pid: int | None = None,
    notify: bool = True,
) -> tuple[WakeupCycleResult, bool, int | None]:
    active_procs = detect_running_processes(cfg.watch_processes)
    is_active = len(active_procs) > 0
    woke_up = (not was_active) and is_active
    popup_launched = False
    toasts_sent = 0

    acct_rep = read_accounts_report(cfg.accounts_db_path, mask_email=cfg.mask_email)
    usage_rep = read_usage_report(
        cfg.audit_db_path,
        window=cfg.default_window,
        model_context_limits=acct_rep.model_context_limits,
        live_agy_path=cfg.live_agy_path,
    )
    cost_rep = calculate_cost_report(usage_rep, cfg.pricing)
    alerts = evaluate_alerts(acct_rep, usage_rep, cost_rep, cfg.thresholds)

    if is_active:
        if woke_up:
            if notify:
                fresh = filter_alerts_by_cooldown(alerts, cfg.alert_state_path, cfg.thresholds.toast_cooldown_seconds)
                if fresh:
                    res = send_alert_toast(fresh[0].title, fresh[0].message, severity=fresh[0].severity)
                else:
                    t_title, t_msg, t_sev = _wake_toast_summary(
                        acct_rep.account_count,
                        acct_rep.lowest_quota_pct,
                        usage_rep.total_tokens,
                        cost_rep.total_usd,
                        alerts,
                    )
                    res = send_alert_toast(t_title, t_msg, severity=t_sev)
                if res.get("sent"):
                    toasts_sent += 1

            if mode == "popup" and not _is_pid_running(popup_pid):
                new_pid = launch_live_console(cfg)
                if new_pid:
                    popup_pid = new_pid
                    popup_launched = True
        elif notify and alerts:
            fresh = filter_alerts_by_cooldown(alerts, cfg.alert_state_path, cfg.thresholds.toast_cooldown_seconds)
            for al in fresh[:2]:
                res = send_alert_toast(al.title, al.message, severity=al.severity)
                if res.get("sent"):
                    toasts_sent += 1
        auto_switch_res = None
        if cfg.auto_switch.enabled:
            auto_switch_res = execute_switch(cfg, auto_only=True, notify=notify)
    else:
        popup_pid = None
        auto_switch_res = None

    result = WakeupCycleResult(
        timestamp=datetime.now(timezone.utc).isoformat(),
        active_processes=active_procs,
        was_active=was_active,
        is_active=is_active,
        woke_up=woke_up,
        popup_launched=popup_launched,
        popup_pid=popup_pid,
        alerts_total=len(alerts),
        toasts_sent=toasts_sent,
        auto_switch=auto_switch_res,
    )
    locked_save_json(cfg.watcher_state_path, result.to_dict(), indent=2)
    return result, is_active, popup_pid


def run_wakeup_loop(cfg: ToolConfig, interval_seconds: int = 5, mode: str = "popup", notify: bool = True) -> None:
    was_active = False
    popup_pid: int | None = None
    while True:
        _, was_active, popup_pid = run_wakeup_cycle(
            cfg,
            mode=mode,
            was_active=was_active,
            popup_pid=popup_pid,
            notify=notify,
        )
        time.sleep(max(1, interval_seconds))


def get_startup_dir() -> Path:
    appdata = os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def get_autostart_script_path(startup_dir: Path | None = None) -> Path:
    return (startup_dir or get_startup_dir()) / STARTUP_SCRIPT_NAME


def _resolve_pythonw() -> str:
    exe = Path(sys.executable)
    pw = exe.with_name("pythonw.exe")
    return str(pw) if pw.exists() else str(exe)


def install_wakeup(
    cfg: ToolConfig,
    mode: str = "popup",
    interval_seconds: int = 5,
    startup_dir: Path | None = None,
) -> dict[str, Any]:
    target = get_autostart_script_path(startup_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    pyw = _resolve_pythonw()
    cmd = f'"{pyw}" -m am_tool.cli --data-dir "{cfg.data_path}" wakeup run --mode {mode} --interval {int(interval_seconds)}'
    vbs_cmd = cmd.replace('"', '""')
    vbs = f'Set WshShell = CreateObject("WScript.Shell")\nWshShell.Run "{vbs_cmd}", 0, False\n'
    target.write_text(vbs, encoding="utf-8")
    return {"ok": True, "installed": True, "path": str(target), "mode": mode, "interval_seconds": interval_seconds, "command": cmd}


def uninstall_wakeup(startup_dir: Path | None = None) -> dict[str, Any]:
    target = get_autostart_script_path(startup_dir)
    existed = target.exists()
    if existed:
        target.unlink()
    return {"ok": True, "removed": existed, "path": str(target)}


def get_wakeup_status(startup_dir: Path | None = None) -> dict[str, Any]:
    target = get_autostart_script_path(startup_dir)
    content = target.read_text(encoding="utf-8") if target.exists() else ""
    mode = "popup" if "--mode popup" in content else ("toast-only" if "--mode toast-only" in content else None)
    return {
        "installed": target.exists(),
        "path": str(target),
        "mode": mode if target.exists() else None,
        "uses_am_tool": "am_tool.cli" in content if target.exists() else False,
    }
