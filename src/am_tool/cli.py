"""Standalone Click CLI entrypoint for `am-tool`."""

from __future__ import annotations

import json
import sys
import time
from typing import Any

import click
from rich.live import Live

from am_tool import __version__
from am_tool.accounts import read_accounts_report
from am_tool.agy_hook import collect_hook, get_hook_status, install_hook, uninstall_hook
from am_tool.alerts import evaluate_alerts, filter_alerts_by_cooldown, reset_alert_cooldown
from am_tool.config import ToolConfig, load_config, reset_config, save_config, set_config_value
from am_tool.core_bridge import get_core_status, get_current_account, get_switch_status, run_core_cli
from am_tool.cost import calculate_cost_report
from am_tool.menu import run_menu
from am_tool.notify import send_alert_toast
from am_tool.storage import list_snapshots, save_snapshot
from am_tool.switcher import (
    execute_switch,
    plan_auto_switch,
    rank_candidates,
    read_switch_history,
    read_switch_state,
)
from am_tool.ui import (
    build_overview_group,
    console,
    render_accounts_table,
    render_alerts_panel,
    render_candidates_table,
    render_context_table,
    render_cost_table,
    render_models_table,
    render_switch_history_table,
    render_tokens_table,
)
from am_tool.usage import WINDOW_SECONDS, read_usage_report
from am_tool.wakeup import (
    detect_running_processes,
    get_wakeup_status,
    install_wakeup,
    run_wakeup_cycle,
    run_wakeup_loop,
    uninstall_wakeup,
)


def _emit_json(data: Any) -> None:
    click.echo(json.dumps(data, indent=2, default=str))


class AliasedGroup(click.Group):
    """Support crisp short/legacy command aliases transparently."""

    ALIASES = {
        "status": "overview",
        "watch": "live",
        "quota": "limits",
        "context": "ctx",
    }

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        resolved = self.ALIASES.get(cmd_name, cmd_name)
        return super().get_command(ctx, resolved)


class ToolContext:
    def __init__(self, json_mode: bool, window: str, cfg: ToolConfig) -> None:
        self.json_mode = json_mode
        self.window = window
        self.cfg = cfg


def _collect_all(
    cfg: ToolConfig,
    window: str,
    account_filter: str | None = None,
    session_limit: int = 12,
    include_ipc: bool = False,
):
    accounts = read_accounts_report(cfg.accounts_db_path, account_filter=account_filter, mask_email=cfg.mask_email)
    usage = read_usage_report(
        cfg.audit_db_path,
        window=window,
        model_context_limits=accounts.model_context_limits,
        live_agy_path=cfg.live_agy_path,
        session_limit=session_limit,
        include_ipc=include_ipc,
    )
    cost = calculate_cost_report(usage, cfg.pricing)
    alerts = evaluate_alerts(accounts, usage, cost, cfg.thresholds)
    svc = get_core_status(cfg.install_path)
    return accounts, usage, cost, alerts, svc


@click.group(cls=AliasedGroup, invoke_without_command=True)
@click.option("--json", "json_mode", is_flag=True, help="Emit structured JSON output.")
@click.option("--window", type=click.Choice(list(WINDOW_SECONDS.keys())), default=None, help="Telemetry aggregation window.")
@click.option("--data-dir", type=click.Path(), default=None, help="Override ~/.antigravity-agent directory.")
@click.option("--state-dir", type=click.Path(), default=None, help="Override ~/.am-tool state directory.")
@click.option("--mask-email/--no-mask-email", default=None, help="Mask account email addresses.")
@click.version_option(version=__version__, prog_name="am-tool")
@click.pass_context
def cli(
    ctx: click.Context,
    json_mode: bool,
    window: str | None,
    data_dir: str | None,
    state_dir: str | None,
    mask_email: bool | None,
) -> None:
    """AM-TOOL — Antigravity Manager Command Center (quotas, tokens, context, cost & wake-up alerts)."""
    cfg = load_config(data_dir=data_dir, state_dir=state_dir, mask_email=mask_email)
    resolved_window = window or cfg.default_window or "24h"
    ctx.obj = ToolContext(json_mode=json_mode, window=resolved_window, cfg=cfg)
    if ctx.invoked_subcommand is None:
        run_menu(cfg, resolved_window)


@cli.command()
@click.option("--include-ipc", is_flag=True, help="Include non-model IPC rows in token metrics.")
@click.pass_obj
def overview(state: ToolContext, include_ipc: bool) -> None:
    """Show tactical telemetry overview (also: status)."""
    accounts, usage, cost, alerts, svc = _collect_all(state.cfg, state.window, include_ipc=include_ipc)
    procs = detect_running_processes(state.cfg.watch_processes)
    payload = {
        "window": state.window,
        "service": svc,
        "running_processes": procs,
        "wakeup": get_wakeup_status(),
        "hook": get_hook_status(state.cfg),
        "accounts": accounts.to_dict(),
        "usage": usage.to_dict(),
        "cost": cost.to_dict(),
        "alerts": [a.to_dict() for a in alerts],
    }
    if state.json_mode:
        _emit_json(payload)
        return
    console.print(build_overview_group(accounts, usage, cost, alerts, str(svc.get("service_state", "unknown")), procs))


@cli.command()
@click.option("--account", "account_filter", default=None, help="Filter accounts by email or ID.")
@click.option("--low-only", is_flag=True, help="Only list models at or below warning threshold.")
@click.option("--models", "show_models", is_flag=True, help="Show full per-model quota & context limits.")
@click.pass_obj
def limits(state: ToolContext, account_filter: str | None, low_only: bool, show_models: bool) -> None:
    """Inspect account quota pools, resets & model caps (also: quota)."""
    accounts = read_accounts_report(state.cfg.accounts_db_path, account_filter=account_filter, mask_email=state.cfg.mask_email)
    if state.json_mode:
        _emit_json(accounts.to_dict())
        return
    console.print(render_accounts_table(accounts))
    if show_models or low_only:
        console.print(render_models_table(accounts, low_only=low_only, threshold=state.cfg.thresholds.min_quota_warn_pct))


@cli.command()
@click.option("--window", "win_override", type=click.Choice(list(WINDOW_SECONDS.keys())), default=None)
@click.option("--top", default=12, show_default=True)
@click.option("--include-ipc", is_flag=True, help="Include background IPC rows alongside model requests.")
@click.pass_obj
def tokens(state: ToolContext, win_override: str | None, top: int, include_ipc: bool) -> None:
    """Show token consumption breakdown by model."""
    win = win_override or state.window
    accounts = read_accounts_report(state.cfg.accounts_db_path, mask_email=state.cfg.mask_email)
    usage = read_usage_report(
        state.cfg.audit_db_path,
        window=win,
        model_context_limits=accounts.model_context_limits,
        live_agy_path=state.cfg.live_agy_path,
        session_limit=top,
        include_ipc=include_ipc,
    )
    if state.json_mode:
        _emit_json(usage.to_dict())
        return
    console.print(render_tokens_table(usage, top_n=top))


@cli.command()
@click.option("--window", "win_override", type=click.Choice(list(WINDOW_SECONDS.keys())), default=None)
@click.option("--limit", default=10, show_default=True)
@click.option("--include-ipc", is_flag=True)
@click.pass_obj
def ctx(state: ToolContext, win_override: str | None, limit: int, include_ipc: bool) -> None:
    """Inspect active session and live agy context window fill (also: context)."""
    win = win_override or state.window
    accounts = read_accounts_report(state.cfg.accounts_db_path, mask_email=state.cfg.mask_email)
    usage = read_usage_report(
        state.cfg.audit_db_path,
        window=win,
        model_context_limits=accounts.model_context_limits,
        live_agy_path=state.cfg.live_agy_path,
        session_limit=limit,
        include_ipc=include_ipc,
    )
    if state.json_mode:
        _emit_json({"window": win, "peak_context_pct": usage.peak_context_pct, "live_agy": usage.live_agy, "sessions": [s.__dict__ for s in usage.sessions]})
        return
    console.print(render_context_table(usage, limit=limit))


@cli.command()
@click.option("--window", "win_override", type=click.Choice(list(WINDOW_SECONDS.keys())), default=None)
@click.option("--include-ipc", is_flag=True)
@click.pass_obj
def cost(state: ToolContext, win_override: str | None, include_ipc: bool) -> None:
    """Estimate USD spend across models and sessions."""
    win = win_override or state.window
    accounts = read_accounts_report(state.cfg.accounts_db_path, mask_email=state.cfg.mask_email)
    usage = read_usage_report(
        state.cfg.audit_db_path,
        window=win,
        model_context_limits=accounts.model_context_limits,
        live_agy_path=state.cfg.live_agy_path,
        include_ipc=include_ipc,
    )
    cost_rep = calculate_cost_report(usage, state.cfg.pricing)
    if state.json_mode:
        _emit_json(cost_rep.to_dict())
        return
    console.print(render_cost_table(cost_rep))


@cli.command()
@click.option("--interval", default=3, show_default=True)
@click.option("--notify/--no-notify", default=True, show_default=True)
@click.option("--exit-when-closed", is_flag=True, help="Exit once all Antigravity processes close.")
@click.pass_obj
def live(state: ToolContext, interval: int, notify: bool, exit_when_closed: bool) -> None:
    """Auto-refreshing live terminal dashboard (also: watch)."""
    saw_active = False
    try:
        with Live(console=console, refresh_per_second=2, screen=False) as live_view:
            while True:
                accounts, usage, cost_rep, found, svc = _collect_all(state.cfg, state.window)
                procs = detect_running_processes(state.cfg.watch_processes)
                if procs:
                    saw_active = True
                if notify and found:
                    fresh = filter_alerts_by_cooldown(found, state.cfg.alert_state_path, state.cfg.thresholds.toast_cooldown_seconds)
                    for al in fresh[:2]:
                        send_alert_toast(al.title, al.message, severity=al.severity)
                if state.cfg.auto_switch.enabled:
                    execute_switch(state.cfg, auto_only=True, notify=notify)
                live_view.update(build_overview_group(accounts, usage, cost_rep, found, str(svc.get("service_state", "unknown")), procs))
                if exit_when_closed and saw_active and not procs:
                    break
                time.sleep(max(1, interval))
    except KeyboardInterrupt:
        pass


@cli.group(invoke_without_command=True)
@click.pass_context
def switch(ctx: click.Context) -> None:
    """Rank accounts by quota and manually or automatically switch clients."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(switch_status)


@switch.command("candidates")
@click.option("--family", type=click.Choice(["all", "gemini", "claude"]), default=None)
@click.option("--model", default=None, help="Filter/score against a specific model ID.")
@click.pass_obj
def switch_candidates(state: ToolContext, family: str | None, model: str | None) -> None:
    """Show quota-ranked candidate accounts."""
    fam = family or state.cfg.auto_switch.family
    mod = model if model is not None else state.cfg.auto_switch.model
    report = read_accounts_report(state.cfg.accounts_db_path, mask_email=state.cfg.mask_email)
    ranked = rank_candidates(report, family=fam, model=mod)
    if state.json_mode:
        _emit_json({"family": fam, "model": mod, "candidates": [c.to_dict() for c in ranked]})
    else:
        console.print(render_candidates_table(ranked, title=f"Ranked Candidates (family={fam}{f', model={mod}' if mod else ''})"))


@switch.command("now")
@click.argument("account", required=False)
@click.option("--target", type=click.Choice(["agy", "classic", "ide"]), default=None)
@click.option("--family", type=click.Choice(["all", "gemini", "claude"]), default=None)
@click.option("--model", default=None)
@click.option("--dry-run", is_flag=True, help="Show planned switch without executing.")
@click.option("--notify", is_flag=True, help="Send Windows toast notification.")
@click.pass_obj
def switch_now(
    state: ToolContext,
    account: str | None,
    target: str | None,
    family: str | None,
    model: str | None,
    dry_run: bool,
    notify: bool,
) -> None:
    """Switch client to ACCOUNT (email/ID) or top-ranked healthy account."""
    res = execute_switch(
        state.cfg,
        account_id=account,
        target=target,
        family=family,
        model=model,
        dry_run=dry_run,
        force=True,
        notify=notify,
    )
    _emit_json(res) if state.json_mode else console.print(res)
    if not res.get("ok") and not dry_run:
        raise SystemExit(1)


@switch.command("auto")
@click.option("--target", type=click.Choice(["agy", "classic", "ide"]), default=None)
@click.option("--family", type=click.Choice(["all", "gemini", "claude"]), default=None)
@click.option("--model", default=None)
@click.option("--trigger", type=float, default=None, help="Trigger threshold quota %.")
@click.option("--dry-run", is_flag=True, help="Evaluate auto-switch without applying.")
@click.option("--force", is_flag=True, help="Bypass trigger threshold & cooldown.")
@click.option("--notify", is_flag=True, help="Send Windows toast notification.")
@click.pass_obj
def switch_auto(
    state: ToolContext,
    target: str | None,
    family: str | None,
    model: str | None,
    trigger: float | None,
    dry_run: bool,
    force: bool,
    notify: bool,
) -> None:
    """Evaluate current quota vs threshold and switch to best candidate if needed."""
    res = execute_switch(
        state.cfg,
        target=target,
        family=family,
        model=model,
        trigger_pct=trigger,
        dry_run=dry_run,
        force=force,
        notify=notify,
        auto_only=True,
    )
    _emit_json(res) if state.json_mode else console.print(res)


@switch.command("enable")
@click.option("--target", type=click.Choice(["agy", "classic", "ide"]), default=None)
@click.option("--family", type=click.Choice(["all", "gemini", "claude"]), default=None)
@click.option("--trigger", type=float, default=None)
@click.pass_obj
def switch_enable(state: ToolContext, target: str | None, family: str | None, trigger: float | None) -> None:
    """Enable automatic account switching in wakeup daemon and live watch."""
    state.cfg.auto_switch.enabled = True
    if target:
        state.cfg.auto_switch.target = target
    if family:
        state.cfg.auto_switch.family = family
    if trigger is not None:
        state.cfg.auto_switch.trigger_quota_pct = trigger
    save_config(state.cfg)
    out = {"ok": True, "auto_switch": state.cfg.to_dict()["auto_switch"]}
    _emit_json(out) if state.json_mode else console.print(f"[ok]Auto-switch enabled[/ok] (target={state.cfg.auto_switch.target}, family={state.cfg.auto_switch.family}, trigger<={state.cfg.auto_switch.trigger_quota_pct}%)")


@switch.command("disable")
@click.pass_obj
def switch_disable(state: ToolContext) -> None:
    """Disable automatic account switching."""
    state.cfg.auto_switch.enabled = False
    save_config(state.cfg)
    out = {"ok": True, "enabled": False}
    _emit_json(out) if state.json_mode else console.print("[warn]Auto-switch disabled.[/warn]")


@switch.command("status")
@click.pass_obj
def switch_status(state: ToolContext) -> None:
    """Show auto-switch configuration, candidate preview, and standalone CLI lock state."""
    report = read_accounts_report(state.cfg.accounts_db_path, mask_email=state.cfg.mask_email)
    decision = plan_auto_switch(
        report,
        state.cfg.auto_switch,
        last_switch_epoch=float(read_switch_state(state.cfg.switch_state_path).get("last_switch_epoch") or 0.0),
    )
    payload = {
        "auto_switch": state.cfg.to_dict()["auto_switch"],
        "decision": decision.to_dict(),
        "current_cli": get_current_account(state.cfg.install_path, target=state.cfg.auto_switch.target),
        "bridge_switch_status": get_switch_status(state.cfg.install_path),
    }
    _emit_json(payload) if state.json_mode else console.print(payload)


@switch.command("history")
@click.option("--limit", default=15, show_default=True)
@click.pass_obj
def switch_history(state: ToolContext, limit: int) -> None:
    """List recent account switch events."""
    items = read_switch_history(state.cfg.switch_history_path, limit=limit)
    _emit_json({"history": items}) if state.json_mode else console.print(render_switch_history_table(items))


@cli.group(invoke_without_command=True)
@click.pass_context
def alerts(ctx: click.Context) -> None:
    """Check thresholds and dispatch Windows toast notifications."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(alerts_check)


@alerts.command("check")
@click.option("--notify", is_flag=True)
@click.option("--strict", is_flag=True)
@click.pass_obj
def alerts_check(state: ToolContext, notify: bool, strict: bool) -> None:
    _, _, _, found, _ = _collect_all(state.cfg, state.window)
    sent: list[dict[str, Any]] = []
    if notify and found:
        fresh = filter_alerts_by_cooldown(found, state.cfg.alert_state_path, state.cfg.thresholds.toast_cooldown_seconds)
        for al in fresh:
            sent.append(send_alert_toast(al.title, al.message, severity=al.severity))
    if state.json_mode:
        _emit_json({"alerts": [a.to_dict() for a in found], "notifications": sent})
    else:
        console.print(render_alerts_panel(found))
    if strict and found:
        raise SystemExit(2)


@alerts.command("test")
@click.pass_obj
def alerts_test(state: ToolContext) -> None:
    res = send_alert_toast("Test Notification", "AM-TOOL alerts are ready.")
    _emit_json(res) if state.json_mode else console.print(res)


@alerts.command("clear")
@click.pass_obj
def alerts_clear(state: ToolContext) -> None:
    reset_alert_cooldown(state.cfg.alert_state_path)
    _emit_json({"ok": True}) if state.json_mode else console.print("[ok]Alert cooldown cleared.[/ok]")


@cli.group(invoke_without_command=True)
@click.pass_context
def wakeup(ctx: click.Context) -> None:
    """Manage automatic wake-up watcher when Antigravity opens."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(wakeup_status)


@wakeup.command("status")
@click.pass_obj
def wakeup_status(state: ToolContext) -> None:
    res = get_wakeup_status()
    _emit_json(res) if state.json_mode else console.print(res)


@wakeup.command("install")
@click.option("--mode", type=click.Choice(["popup", "toast-only"]), default="popup", show_default=True)
@click.option("--interval", default=5, show_default=True)
@click.pass_obj
def wakeup_install(state: ToolContext, mode: str, interval: int) -> None:
    res = install_wakeup(state.cfg, mode=mode, interval_seconds=interval)
    _emit_json(res) if state.json_mode else console.print(f"[ok]Wake-up watcher installed:[/ok] {res['path']} (mode={mode})")


@wakeup.command("uninstall")
@click.pass_obj
def wakeup_uninstall(state: ToolContext) -> None:
    res = uninstall_wakeup()
    _emit_json(res) if state.json_mode else console.print(res)


@wakeup.command("once")
@click.option("--mode", type=click.Choice(["popup", "toast-only"]), default="popup", show_default=True)
@click.option("--no-toast", is_flag=True)
@click.pass_obj
def wakeup_once(state: ToolContext, mode: str, no_toast: bool) -> None:
    result, _, _ = run_wakeup_cycle(state.cfg, mode=mode, was_active=False, notify=not no_toast)
    _emit_json(result.to_dict()) if state.json_mode else console.print(result.to_dict())


@wakeup.command("run")
@click.option("--mode", type=click.Choice(["popup", "toast-only"]), default="popup", show_default=True)
@click.option("--interval", default=5, show_default=True)
@click.option("--no-toast", is_flag=True)
@click.pass_obj
def wakeup_run(state: ToolContext, mode: str, interval: int, no_toast: bool) -> None:
    run_wakeup_loop(state.cfg, interval_seconds=interval, mode=mode, notify=not no_toast)


@cli.group(invoke_without_command=True)
@click.pass_context
def hook(ctx: click.Context) -> None:
    """Configure official `agy` CLI statusLine live telemetry hook."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(hook_status)


@hook.command("status")
@click.pass_obj
def hook_status(state: ToolContext) -> None:
    res = get_hook_status(state.cfg)
    _emit_json(res) if state.json_mode else console.print(res)


@hook.command("install")
@click.pass_obj
def hook_install(state: ToolContext) -> None:
    res = install_hook()
    _emit_json(res) if state.json_mode else console.print(res)


@hook.command("uninstall")
@click.pass_obj
def hook_uninstall(state: ToolContext) -> None:
    res = uninstall_hook()
    _emit_json(res) if state.json_mode else console.print(res)


@hook.command("collect")
@click.option("--no-toast", is_flag=True)
@click.pass_obj
def hook_collect(state: ToolContext, no_toast: bool) -> None:
    bar, payload = collect_hook(sys.stdin.read(), state.cfg, notify=not no_toast)
    _emit_json({"bar": bar, "telemetry": payload}) if state.json_mode else click.echo(bar)


@cli.group(invoke_without_command=True)
@click.pass_context
def core(ctx: click.Context) -> None:
    """Control Antigravity Manager standalone core service."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(core_status)


@core.command("status")
@click.pass_obj
def core_status(state: ToolContext) -> None:
    res = get_core_status(state.cfg.install_path)
    _emit_json(res) if state.json_mode else console.print(f"Core service: [bold]{res['service_state']}[/bold]")


@core.command("start")
@click.pass_obj
def core_start(state: ToolContext) -> None:
    res = run_core_cli(state.cfg.install_path, ["service", "start"])
    _emit_json(res) if state.json_mode else console.print(res.get("stdout") or res.get("stderr") or res)


@core.command("stop")
@click.pass_obj
def core_stop(state: ToolContext) -> None:
    res = run_core_cli(state.cfg.install_path, ["service", "stop"])
    _emit_json(res) if state.json_mode else console.print(res.get("stdout") or res.get("stderr") or res)


@cli.group(invoke_without_command=True)
@click.pass_context
def settings(ctx: click.Context) -> None:
    """Inspect or update thresholds, watched processes, and pricing."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(settings_show)


@settings.command("show")
@click.pass_obj
def settings_show(state: ToolContext) -> None:
    _emit_json(state.cfg.to_dict())


@settings.command("set")
@click.argument("key")
@click.argument("value")
@click.pass_obj
def settings_set(state: ToolContext, key: str, value: str) -> None:
    updated = set_config_value(state.cfg, key, value)
    _emit_json(updated.to_dict()) if state.json_mode else console.print(f"[ok]Updated[/ok] {key}={value}")


@settings.command("reset")
@click.pass_obj
def settings_reset(state: ToolContext) -> None:
    updated = reset_config(state.cfg.state_dir)
    _emit_json(updated.to_dict()) if state.json_mode else console.print("[ok]Settings reset.[/ok]")


@cli.group(invoke_without_command=True)
@click.pass_context
def export(ctx: click.Context) -> None:
    """Save and list JSON telemetry snapshots."""
    if ctx.invoked_subcommand is None:
        ctx.invoke(export_list)


@export.command("save")
@click.option("--label", default=None)
@click.pass_obj
def export_save(state: ToolContext, label: str | None) -> None:
    accounts, usage, cost_rep, found, svc = _collect_all(state.cfg, state.window)
    out = save_snapshot(
        state.cfg.snapshots_dir,
        {
            "window": state.window,
            "service": svc,
            "accounts": accounts.to_dict(),
            "usage": usage.to_dict(),
            "cost": cost_rep.to_dict(),
            "alerts": [a.to_dict() for a in found],
        },
        label=label,
    )
    _emit_json({"ok": True, "path": str(out)}) if state.json_mode else console.print(f"[ok]Saved:[/ok] {out}")


@export.command("list")
@click.pass_obj
def export_list(state: ToolContext) -> None:
    items = list_snapshots(state.cfg.snapshots_dir)
    _emit_json(items) if state.json_mode else console.print(items)


def main() -> None:
    cli(prog_name="am-tool")


if __name__ == "__main__":
    main()
