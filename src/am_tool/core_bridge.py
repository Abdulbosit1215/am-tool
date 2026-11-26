"""Subprocess wrapper for the Antigravity Manager standalone core service."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any


def resolve_core_paths(install_dir: str | Path) -> tuple[Path, Path]:
    root = Path(install_dir).expanduser()
    return (
        root / "resources" / "standalone" / "node" / "node.exe",
        root / "resources" / "standalone" / "cli" / "main.cjs",
    )


def parse_desktop_owner_pid(text: str) -> int | None:
    """Extract desktop process PID when profile lock blocks standalone CLI."""
    match = re.search(r"Profile is already owned by desktop process\s+(\d+)", text or "", flags=re.IGNORECASE)
    if match:
        return int(match.group(1))
    return None


def run_core_cli(install_dir: str | Path, args: list[str], timeout_seconds: int = 20) -> dict[str, Any]:
    node_exe, cli_entry = resolve_core_paths(install_dir)
    if not node_exe.is_file():
        return {"ok": False, "error": f"Standalone Node runtime not found: {node_exe}", "command": args, "stdout": "", "stderr": "", "returncode": 127}
    if not cli_entry.is_file():
        return {"ok": False, "error": f"Standalone CLI entry not found: {cli_entry}", "command": args, "stdout": "", "stderr": "", "returncode": 127}

    proc = subprocess.run(
        [str(node_exe), str(cli_entry), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_seconds,
    )
    stdout = proc.stdout.strip()
    stderr = proc.stderr.strip()
    parsed: Any = None
    if stdout.startswith("{") or stdout.startswith("["):
        try:
            parsed = json.loads(stdout)
        except json.JSONDecodeError:
            parsed = None
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "command": args,
        "stdout": stdout,
        "stderr": stderr,
        "parsed": parsed,
    }


def get_core_status(install_dir: str | Path) -> dict[str, Any]:
    res = run_core_cli(install_dir, ["service", "status"])
    text = (res.get("stdout") or "").lower()
    if not res["ok"] and res.get("returncode") == 127:
        state = "unavailable"
    elif "running" in text:
        state = "running"
    elif "stopped" in text:
        state = "stopped"
    else:
        state = res.get("stdout") or "unknown"
    return {
        "ok": res["ok"],
        "service_state": state,
        "raw": res.get("stdout") or res.get("stderr") or "",
    }


def get_current_account(install_dir: str | Path, target: str = "agy") -> dict[str, Any]:
    """Query active account saved in a client target via standalone Manager CLI."""
    res = run_core_cli(install_dir, ["account", "current", "--target", target])
    combined = "\n".join(p for p in (res.get("stdout", ""), res.get("stderr", ""), res.get("error", "")) if p)
    pid = parse_desktop_owner_pid(combined)
    out: dict[str, Any] = {
        "ok": res["ok"],
        "target": target,
        "stdout": res.get("stdout", ""),
        "stderr": res.get("stderr", ""),
        "parsed": res.get("parsed"),
    }
    if pid is not None:
        out["reason"] = "desktop_owns_profile"
        out["desktop_pid"] = pid
    elif not res["ok"] and res.get("error"):
        out["reason"] = "unavailable"
        out["error"] = res["error"]
    return out


def get_switch_status(install_dir: str | Path) -> dict[str, Any]:
    """Query standalone Manager CLI account switch-status."""
    res = run_core_cli(install_dir, ["account", "switch-status"])
    combined = "\n".join(p for p in (res.get("stdout", ""), res.get("stderr", ""), res.get("error", "")) if p)
    pid = parse_desktop_owner_pid(combined)
    out: dict[str, Any] = {
        "ok": res["ok"],
        "stdout": res.get("stdout", ""),
        "stderr": res.get("stderr", ""),
        "parsed": res.get("parsed"),
    }
    if pid is not None:
        out["reason"] = "desktop_owns_profile"
        out["desktop_pid"] = pid
    return out


def switch_account(
    install_dir: str | Path,
    account_id: str,
    target: str = "agy",
    source: str = "cloud",
    auto_start_core: bool = True,
) -> dict[str, Any]:
    """Switch client account via official Antigravity Manager standalone CLI."""
    cmd = ["account", "switch", account_id, "--target", target, "--source", source]
    res = run_core_cli(install_dir, cmd, timeout_seconds=30)
    combined = "\n".join(p for p in (res.get("stdout", ""), res.get("stderr", ""), res.get("error", "")) if p)
    pid = parse_desktop_owner_pid(combined)
    if pid is not None:
        return {
            "ok": False,
            "account_id": account_id,
            "target": target,
            "source": source,
            "reason": "desktop_owns_profile",
            "desktop_pid": pid,
            "hint": "Close Antigravity Manager desktop GUI so standalone core can own the profile, or switch inside the desktop app.",
            "raw": combined.strip(),
        }

    if not res["ok"] and auto_start_core:
        svc = get_core_status(install_dir)
        if svc.get("service_state") == "stopped":
            run_core_cli(install_dir, ["service", "start"], timeout_seconds=30)
            res = run_core_cli(install_dir, cmd, timeout_seconds=30)
            combined = "\n".join(p for p in (res.get("stdout", ""), res.get("stderr", ""), res.get("error", "")) if p)
            pid = parse_desktop_owner_pid(combined)
            if pid is not None:
                return {
                    "ok": False,
                    "account_id": account_id,
                    "target": target,
                    "source": source,
                    "reason": "desktop_owns_profile",
                    "desktop_pid": pid,
                    "hint": "Close Antigravity Manager desktop GUI so standalone core can own the profile, or switch inside the desktop app.",
                    "raw": combined.strip(),
                }

    return {
        "ok": res["ok"],
        "account_id": account_id,
        "target": target,
        "source": source,
        "returncode": res.get("returncode"),
        "stdout": res.get("stdout", ""),
        "stderr": res.get("stderr", ""),
        "parsed": res.get("parsed"),
        "reason": None if res["ok"] else "switch_failed",
    }
