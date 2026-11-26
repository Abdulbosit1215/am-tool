"""Interactive Arrow-Key & Number-Hotkey Menu TUI for AM-TOOL."""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from typing import Callable

from rich import box
from rich.console import Group
from rich.live import Live
from rich.panel import Panel
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

from am_tool.accounts import read_accounts_report
from am_tool.alerts import evaluate_alerts, filter_alerts_by_cooldown, reset_alert_cooldown
from am_tool.agy_hook import get_hook_status, install_hook, uninstall_hook
from am_tool.config import ToolConfig, save_config, set_config_value
from am_tool.core_bridge import get_core_status, get_current_account, run_core_cli
from am_tool.cost import calculate_cost_report
from am_tool.notify import send_alert_toast
from am_tool.storage import save_snapshot
from am_tool.switcher import execute_switch, rank_candidates, read_switch_history
from am_tool.ui import (
    build_overview_group,
    console,
    render_accounts_table,
    render_alerts_panel,
    render_brand_header,
    render_candidates_table,
    render_context_table,
    render_cost_table,
    render_models_table,
    render_switch_history_table,
    render_tokens_table,
)
from am_tool.usage import read_usage_report
from am_tool.wakeup import (
    detect_running_processes,
    get_wakeup_status,
    install_wakeup,
    uninstall_wakeup,
)


@dataclass
class MenuItem:
    hotkey: str
    label: str
    desc: str


MENU_ITEMS: list[MenuItem] = [
    MenuItem("1", "Live Dashboard", "Auto-refreshing telemetry screen (Ctrl+C to return)"),
    MenuItem("2", "Quota & Limits", "Account quota pools, reset timers & per-model caps"),
    MenuItem("3", "Tokens & Context", "Model token usage, session context fill & live agy"),
    MenuItem("4", "Estimated Cost", "Estimated USD spend by model and window"),
    MenuItem("5", "Alerts & Toasts", "Active threshold alerts, test toast & cooldown reset"),
    MenuItem("6", "Wake-Up & agy Hook", "Configure Windows auto-wake daemon & agy hook"),
    MenuItem("7", "Manager Core", "Inspect, start or stop standalone Manager core service"),
    MenuItem("S", "Switch Accounts", "Auto-switch & quota-ranked account switcher"),
    MenuItem("8", "Settings", "Edit quota/context/cost thresholds & default window"),
    MenuItem("9", "Save Snapshot", "Export point-in-time JSON report to ~/.am-tool"),
    MenuItem("0", "Exit", "Quit AM-TOOL"),
]


def _collect_state(cfg: ToolConfig, window: str):
    accounts = read_accounts_report(cfg.accounts_db_path, mask_email=cfg.mask_email)
    usage = read_usage_report(
        cfg.audit_db_path,
        window=window,
        model_context_limits=accounts.model_context_limits,
        live_agy_path=cfg.live_agy_path,
    )
    cost = calculate_cost_report(usage, cfg.pricing)
    alerts = evaluate_alerts(accounts, usage, cost, cfg.thresholds)
    svc = get_core_status(cfg.install_path)
    procs = detect_running_processes(cfg.watch_processes)
    return accounts, usage, cost, alerts, str(svc.get("service_state", "unknown")), procs


def _render_menu_panel(selected_idx: int) -> Panel:
    grid = Table(box=None, expand=True, show_header=False, padding=(0, 1))
    grid.add_column("Pick", width=5)
    grid.add_column("Action", width=22)
    grid.add_column("Description", style="muted")

    for idx, item in enumerate(MENU_ITEMS):
        is_sel = idx == selected_idx
        cursor = "[bold #0F172A on #38BDF8] > [/]" if is_sel else "   "
        key_style = "bold #38BDF8" if is_sel else "muted"
        lbl_style = "bold #38BDF8" if is_sel else "bold"
        grid.add_row(f"{cursor}[{key_style}]{item.hotkey}[/{key_style}]", f"[{lbl_style}]{item.label}[/{lbl_style}]", item.desc)

    footer = Text("\n  Keys: [Up/Down] Move   [Enter] Open   [0-9, S] Quick Jump   [R] Refresh", style="muted")
    return Panel(Group(grid, footer), title="Command Menu", border_style="#38BDF8", box=box.ROUNDED)


def _pause() -> None:
    console.print("\n[muted]Press Enter to return to menu...[/muted]", end="")
    try:
        input()
    except (EOFError, KeyboardInterrupt):
        pass


def _read_menu_choice(selected_idx: int, on_redraw: Callable[[int], None]) -> tuple[str, int]:
    """Read arrow keys + Enter or digit hotkey cleanly on Windows TTY."""
    if sys.platform == "win32" and sys.stdin.isatty():
        import msvcrt

        while True:
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                ext = msvcrt.getwch()
                if ext == "H":  # Up
                    selected_idx = (selected_idx - 1) % len(MENU_ITEMS)
                    on_redraw(selected_idx)
                elif ext == "P":  # Down
                    selected_idx = (selected_idx + 1) % len(MENU_ITEMS)
                    on_redraw(selected_idx)
                continue
            if ch in ("\r", "\n"):
                return MENU_ITEMS[selected_idx].hotkey, selected_idx
            if ch in {"r", "R"}:
                return "refresh", selected_idx
            if ch in {"q", "Q", "\x03"}:
                return "0", selected_idx
            if ch.upper() in {m.hotkey for m in MENU_ITEMS}:
                return ch.upper(), selected_idx
    else:
        raw = Prompt.ask("\nSelect action [0-9, S or r]", default=MENU_ITEMS[selected_idx].hotkey).strip().upper()
        if raw in {"R", "REFRESH"}:
            return "refresh", selected_idx
        if raw in {"Q", "QUIT", "EXIT"}:
            return "0", selected_idx
        return raw, selected_idx


def _handle_live(cfg: ToolConfig, window: str) -> None:
    try:
        with Live(console=console, refresh_per_second=2, screen=False) as live:
            while True:
                accounts, usage, cost, alerts, svc_state, procs = _collect_state(cfg, window)
                live.update(build_overview_group(accounts, usage, cost, alerts, svc_state, procs))
                time.sleep(3)
    except KeyboardInterrupt:
        pass


def _handle_quota(cfg: ToolConfig, window: str) -> None:
    console.clear()
    accounts, _, _, _, _, _ = _collect_state(cfg, window)
    console.print(render_accounts_table(accounts))
    show_m = Prompt.ask("Show per-model caps too?", choices=["y", "n"], default="y")
    if show_m == "y":
        console.print(render_models_table(accounts))
    _pause()


def _handle_tokens_context(cfg: ToolConfig, window: str) -> None:
    console.clear()
    _, usage, _, _, _, _ = _collect_state(cfg, window)
    console.print(render_tokens_table(usage))
    console.print(render_context_table(usage))
    _pause()


def _handle_cost(cfg: ToolConfig, window: str) -> None:
    console.clear()
    _, _, cost, _, _, _ = _collect_state(cfg, window)
    console.print(render_cost_table(cost))
    _pause()


def _handle_alerts(cfg: ToolConfig, window: str) -> None:
    while True:
        console.clear()
        accounts, usage, cost, alerts, _, _ = _collect_state(cfg, window)
        console.print(render_alerts_panel(alerts))
        choice = Prompt.ask("\nAction: [1] Send Test Toast  [2] Notify Active Now  [3] Clear Cooldown  [0] Back", choices=["1", "2", "3", "0"], default="0")
        if choice == "0":
            return
        if choice == "1":
            res = send_alert_toast("Test Alert", "AM-TOOL notifications are working.")
            console.print(res)
            _pause()
        elif choice == "2":
            fresh = filter_alerts_by_cooldown(alerts, cfg.alert_state_path, 0)
            for al in fresh[:2]:
                send_alert_toast(al.title, al.message, severity=al.severity)
            console.print(f"[ok]Dispatched {min(len(fresh), 2)} toast notification(s).[/ok]")
            _pause()
        elif choice == "3":
            reset_alert_cooldown(cfg.alert_state_path)
            console.print("[ok]Alert cooldown timers cleared.[/ok]")
            _pause()


def _handle_wakeup_hook(cfg: ToolConfig) -> None:
    while True:
        console.clear()
        w = get_wakeup_status()
        h = get_hook_status(cfg)
        console.print(Panel(
            f"[bold]Wake-Up Startup Watcher:[/bold] {'INSTALLED (' + str(w['mode']) + ')' if w['installed'] else 'NOT INSTALLED'}\n"
            f"  Path: {w['path']}\n\n"
            f"[bold]Official agy CLI Hook:[/bold] {'CONFIGURED' if h['configured'] else 'NOT CONFIGURED'}\n"
            f"  Settings: {h['settings_path']}\n"
            f"  Live telemetry present: {h['live_telemetry_exists']}",
            title="Wake-Up Daemon & agy Hook",
            border_style="#38BDF8",
            box=box.ROUNDED,
        ))
        ch = Prompt.ask(
            "Action: [1] Install Wake-Up (popup)  [2] Install Wake-Up (toast-only)  [3] Remove Wake-Up  [4] Install agy Hook  [5] Remove agy Hook  [0] Back",
            choices=["1", "2", "3", "4", "5", "0"],
            default="0",
        )
        if ch == "0":
            return
        if ch == "1":
            console.print(install_wakeup(cfg, mode="popup"))
        elif ch == "2":
            console.print(install_wakeup(cfg, mode="toast-only"))
        elif ch == "3":
            console.print(uninstall_wakeup())
        elif ch == "4":
            console.print(install_hook())
        elif ch == "5":
            console.print(uninstall_hook())
        _pause()


def _handle_core_service(cfg: ToolConfig) -> None:
    while True:
        console.clear()
        st = get_core_status(cfg.install_path)
        console.print(Panel(f"[bold]Manager Standalone Core:[/bold] {st['service_state']}\nRaw: {st['raw']}", title="Core Service", border_style="#38BDF8"))
        ch = Prompt.ask("Action: [1] Start Core  [2] Stop Core  [0] Back", choices=["1", "2", "0"], default="0")
        if ch == "0":
            return
        cmd = ["service", "start"] if ch == "1" else ["service", "stop"]
        console.print(run_core_cli(cfg.install_path, cmd))
        _pause()


def _handle_switch(cfg: ToolConfig, window: str) -> None:
    while True:
        console.clear()
        accounts, _, _, _, _, _ = _collect_state(cfg, window)
        candidates = rank_candidates(accounts, family=cfg.auto_switch.family, model=cfg.auto_switch.model)
        cur_cli = get_current_account(cfg.install_path, target=cfg.auto_switch.target)
        asw = cfg.auto_switch
        console.print(Panel(
            f"[bold]Auto-Switch:[/bold] {'ENABLED' if asw.enabled else 'DISABLED'}  |  "
            f"[bold]Target:[/bold] {asw.target}  |  [bold]Family:[/bold] {asw.family}  |  "
            f"[bold]Trigger <=[/bold] {asw.trigger_quota_pct:.0f}%  |  [bold]Min Gain +[/bold] {asw.min_gain_pct:.0f}%\n"
            f"[bold]Standalone CLI Lock:[/bold] {cur_cli.get('reason') or cur_cli.get('stdout') or 'ready'}",
            title="Account Auto-Switcher",
            border_style="#38BDF8",
            box=box.ROUNDED,
        ))
        console.print(render_candidates_table(candidates))
        ch = Prompt.ask(
            "Action: [1] Dry-Run Auto-Switch  [2] Auto-Switch Now  [3] Switch to Specific Account  [4] Toggle Auto-Switch  [5] Edit Target/Family/Trigger  [6] History  [0] Back",
            choices=["1", "2", "3", "4", "5", "6", "0"],
            default="0",
        )
        if ch == "0":
            return
        if ch == "1":
            console.print(execute_switch(cfg, dry_run=True))
            _pause()
        elif ch == "2":
            force = Prompt.ask("Force switch even if current quota is above trigger?", choices=["y", "n"], default="n") == "y"
            console.print(execute_switch(cfg, force=force, notify=True))
            _pause()
        elif ch == "3":
            target_id = Prompt.ask("Account email or ID (leave empty for #1 ranked)", default="")
            tgt = Prompt.ask("Client target", choices=["agy", "classic", "ide"], default=asw.target)
            console.print(execute_switch(cfg, account_id=target_id or None, target=tgt, force=True, notify=True))
            _pause()
        elif ch == "4":
            cfg.auto_switch.enabled = not cfg.auto_switch.enabled
            save_config(cfg)
            console.print(f"[ok]Auto-switch is now {'ENABLED' if cfg.auto_switch.enabled else 'DISABLED'}.[/ok]")
            _pause()
        elif ch == "5":
            tgt = Prompt.ask("Target client", choices=["agy", "classic", "ide"], default=asw.target)
            fam = Prompt.ask("Quota family", choices=["all", "gemini", "claude"], default=asw.family)
            trig = Prompt.ask("Trigger quota %", default=str(asw.trigger_quota_pct))
            set_config_value(cfg, "auto_switch.target", tgt)
            set_config_value(cfg, "auto_switch.family", fam)
            set_config_value(cfg, "auto_switch.trigger_quota_pct", trig)
            _pause()
        elif ch == "6":
            console.print(render_switch_history_table(read_switch_history(cfg.switch_history_path, limit=15)))
            _pause()


def _handle_settings(cfg: ToolConfig) -> str:
    while True:
        console.clear()
        t = cfg.thresholds
        console.print(Panel(
            f"[1] min_quota_warn_pct    : {t.min_quota_warn_pct}%\n"
            f"[2] min_quota_crit_pct    : {t.min_quota_crit_pct}%\n"
            f"[3] max_context_warn_pct  : {t.max_context_warn_pct}%\n"
            f"[4] max_daily_cost_usd    : ${t.max_daily_cost_usd}\n"
            f"[5] default_window        : {cfg.default_window}\n"
            f"[6] mask_email            : {cfg.mask_email}",
            title="Thresholds & Settings",
            border_style="#38BDF8",
        ))
        ch = Prompt.ask("Pick setting to edit or [0] Back", choices=["1", "2", "3", "4", "5", "6", "0"], default="0")
        if ch == "0":
            return cfg.default_window
        key_map = {
            "1": ("thresholds.min_quota_warn_pct", str(t.min_quota_warn_pct)),
            "2": ("thresholds.min_quota_crit_pct", str(t.min_quota_crit_pct)),
            "3": ("thresholds.max_context_warn_pct", str(t.max_context_warn_pct)),
            "4": ("thresholds.max_daily_cost_usd", str(t.max_daily_cost_usd)),
            "5": ("default_window", cfg.default_window),
            "6": ("mask_email", str(cfg.mask_email).lower()),
        }
        k, cur = key_map[ch]
        val = Prompt.ask(f"New value for {k}", default=cur)
        try:
            set_config_value(cfg, k, val)
            console.print(f"[ok]Saved {k} = {val}[/ok]")
        except ValueError as exc:
            console.print(f"[crit]{exc}[/crit]")
        _pause()


def run_menu(cfg: ToolConfig, window: str) -> None:
    """Run the interactive navigable AM-TOOL Menu TUI."""
    selected = 0
    while True:
        accounts, usage, cost, alerts, svc_state, procs = _collect_state(cfg, window)

        def _draw(sel: int) -> None:
            console.clear()
            console.print(render_brand_header(accounts, usage, cost, alerts, svc_state, procs))
            console.print(_render_menu_panel(sel))

        _draw(selected)
        choice, selected = _read_menu_choice(selected, _draw)
        if choice == "refresh":
            continue
        if choice == "0":
            console.print("\n[muted]Closed AM-TOOL.[/muted]")
            break
        if choice == "1":
            _handle_live(cfg, window)
        elif choice == "2":
            _handle_quota(cfg, window)
        elif choice == "3":
            _handle_tokens_context(cfg, window)
        elif choice == "4":
            _handle_cost(cfg, window)
        elif choice == "5":
            _handle_alerts(cfg, window)
        elif choice == "6":
            _handle_wakeup_hook(cfg)
        elif choice == "7":
            _handle_core_service(cfg)
        elif choice == "S":
            _handle_switch(cfg, window)
        elif choice == "8":
            window = _handle_settings(cfg)
        elif choice == "9":
            path = save_snapshot(
                cfg.snapshots_dir,
                {
                    "window": window,
                    "service": svc_state,
                    "accounts": accounts.to_dict(),
                    "usage": usage.to_dict(),
                    "cost": cost.to_dict(),
                    "alerts": [a.to_dict() for a in alerts],
                },
            )
            console.print(f"\n[ok]Snapshot saved:[/ok] {path}")
            _pause()
