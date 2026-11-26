"""Subprocess wrapper for the Antigravity Manager standalone core service."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any


def resolve_core_paths(install_dir: str | Path) -> tuple[Path, Path]:
    root = Path(install_dir).expanduser()
    return (
        root / "resources" / "standalone" / "node" / "node.exe",
        root / "resources" / "standalone" / "cli" / "main.cjs",
    )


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
