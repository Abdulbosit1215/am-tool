"""End-to-end tests for standalone am-tool CLI & zero cli-anything independence check."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from am_tool.accounts import read_accounts_report
from am_tool.config import load_config
from am_tool.core_bridge import get_core_status
from am_tool.cost import calculate_cost_report
from am_tool.usage import read_usage_report


def _resolve_am_tool() -> list[str]:
    path = shutil.which("am-tool")
    if path:
        return [path]
    roaming = Path.home() / "AppData" / "Roaming" / "Python" / f"Python{sys.version_info.major}{sys.version_info.minor}" / "Scripts" / "am-tool.exe"
    if roaming.exists():
        return [str(roaming)]
    return [sys.executable, "-m", "am_tool.cli"]


def test_real_dbs_readonly_and_no_cli_anything_in_source() -> None:
    src_root = Path(__file__).resolve().parents[1] / "src" / "am_tool"
    for py_file in src_root.glob("*.py"):
        content = py_file.read_text(encoding="utf-8").lower()
        assert "cli-anything" not in content
        assert "cli_anything" not in content

    cfg = load_config()
    if cfg.accounts_db_path.exists():
        rep = read_accounts_report(cfg.accounts_db_path, mask_email=True)
        assert rep.db_exists is True
        dumped = json.dumps(rep.to_dict())
        assert "refresh_token" not in dumped

    if cfg.audit_db_path.exists():
        usage = read_usage_report(cfg.audit_db_path, window="all")
        assert usage.db_exists is True
        assert calculate_cost_report(usage, cfg.pricing).estimated is True

    assert "service_state" in get_core_status(cfg.install_path)


class TestAmToolSubprocess:
    CLI = _resolve_am_tool()

    def _run(self, args: list[str], stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["AM_TOOL_DISABLE_TOAST"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            self.CLI + args,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=True,
        )

    def test_help_has_no_cli_anything(self) -> None:
        res = self._run(["--help"])
        low = res.stdout.lower()
        assert "cli-anything" not in low
        assert "overview" in low
        assert "limits" in low
        assert "wakeup" in low
        assert "hook" in low

    def test_json_commands(self) -> None:
        for cmd in (
            ["overview"],
            ["limits", "--models"],
            ["tokens"],
            ["ctx"],
            ["cost"],
            ["alerts", "check"],
            ["switch", "candidates"],
            ["switch", "auto", "--dry-run"],
            ["switch", "status"],
            ["switch", "history"],
        ):
            res = self._run(["--json", "--mask-email", *cmd])
            assert isinstance(json.loads(res.stdout), dict)

    def test_wakeup_once_and_export_roundtrip(self, tmp_path: Path) -> None:
        state_dir = tmp_path / "state"
        dm = self._run(["--json", "--state-dir", str(state_dir), "wakeup", "once", "--mode", "toast-only", "--no-toast"])
        assert "active_processes" in json.loads(dm.stdout)

        saved = self._run(["--json", "--state-dir", str(state_dir), "export", "save", "--label", "smoke"])
        s_obj = json.loads(saved.stdout)
        assert s_obj["ok"] is True
        assert Path(s_obj["path"]).exists()

    def test_interactive_menu_exit_via_hotkey(self, tmp_path: Path) -> None:
        state_dir = tmp_path / "state"
        res = self._run(["--state-dir", str(state_dir)], stdin_text="0\n")
        assert "AM-TOOL" in res.stdout
        assert "Command Menu" in res.stdout
