"""Custom aerospace/telemetry Rich visual design for AM-TOOL."""

from __future__ import annotations

import sys
from typing import Any

from rich import box
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

from am_tool import APP_NAME, APP_TAGLINE, __version__
from am_tool.accounts import AccountQuotaReport
from am_tool.alerts import Alert
from am_tool.cost import CostReport
from am_tool.usage import TokenUsageReport

AM_THEME = Theme(
    {
        "brand": "bold #38BDF8",
        "accent": "#38BDF8",
        "muted": "#64748B",
        "border": "#475569",
        "ok": "bold #10B981",
        "warn": "bold #F59E0B",
        "crit": "bold #EF4444",
    }
)

console = Console(theme=AM_THEME)


def _supports_unicode() -> bool:
    enc = (sys.stdout.encoding or "").lower()
    return "utf" in enc


def meter_bar(pct: float, width: int = 12) -> str:
    clamped = max(0.0, min(100.0, pct))
    filled = int(round((clamped / 100.0) * width))
    fill_ch, empty_ch = ("\u2588", "\u2591") if _supports_unicode() else ("#", "-")
    return f"{fill_ch * filled}{empty_ch * (width - filled)}"


def quota_style(pct: float | None) -> str:
    if pct is None:
        return "muted"
    if pct <= 5.0:
        return "crit"
    if pct <= 20.0:
        return "warn"
    return "ok"


def context_style(pct: float) -> str:
    if pct >= 92.0:
        return "crit"
    if pct >= 80.0:
        return "warn"
    return "accent"


def _fmt_tok(n: int) -> str:
    return f"{n:,}"


def render_brand_header(
    accounts: AccountQuotaReport,
    usage: TokenUsageReport,
    cost: CostReport,
    alerts: list[Alert],
    service_state: str,
    active_procs: list[str] | None = None,
) -> Panel:
    title_line = Text()
    title_line.append(f" {APP_NAME} v{__version__} ", style="bold #0F172A on #38BDF8")
    title_line.append(f"  {APP_TAGLINE}", style="brand")

    q_val = accounts.lowest_quota_pct
    q_txt = f"{q_val:.1f}%" if q_val is not None else "n/a"
    q_st = quota_style(q_val)
    c_st = context_style(usage.peak_context_pct)
    crit_cnt = sum(1 for a in alerts if a.severity == "critical")
    al_st = "crit" if crit_cnt else ("warn" if alerts else "ok")
    core_st = "ok" if service_state == "running" else "muted"
    apps_txt = ", ".join(active_procs) if active_procs else "idle"

    kpi = Table.grid(expand=True, padding=(0, 2))
    for _ in range(4):
        kpi.add_column(ratio=1)

    kpi.add_row(
        f"[muted]APPS[/muted]   [bold]{apps_txt}[/bold]",
        f"[muted]CORE[/muted]   [{core_st}]{service_state.upper()}[/{core_st}]",
        f"[muted]ACCTS[/muted]  [bold]{accounts.account_count}[/bold]",
        f"[muted]MIN QUOTA[/muted]  [{q_st}]{q_txt}[/{q_st}]",
    )
    kpi.add_row(
        f"[muted]TOKENS ({usage.window})[/muted]  [accent]{_fmt_tok(usage.total_tokens)}[/accent]",
        f"[muted]PEAK CTX[/muted]   [{c_st}]{usage.peak_context_pct:.1f}%[/{c_st}]",
        f"[muted]EST COST[/muted]   [ok]${cost.total_usd:.4f}[/ok]",
        f"[muted]ALERTS[/muted]     [{al_st}]{len(alerts)} active[/{al_st}]",
    )

    body = Group(title_line, Text(""), kpi)
    return Panel(body, border_style="border", box=box.ROUNDED, padding=(0, 1))


def render_accounts_table(accounts: AccountQuotaReport) -> Table:
    table = Table(title="Account Quota Pools", box=box.SIMPLE_HEAVY, border_style="border", expand=True)
    table.add_column("Account", style="bold")
    table.add_column("Tier", width=7)
    table.add_column("State", width=11)
    table.add_column("Min Pool", width=20)
    table.add_column("Buckets & Reset Window")
    table.add_column("Credits", justify="right", width=8)

    for acct in accounts.accounts:
        badge = " [accent](active)[/accent]" if acct.is_active else ""
        parts: list[str] = []
        for grp in acct.quota_groups:
            for b in grp.get("buckets", []):
                rem = float(b.get("remaining_pct", 0.0))
                st = quota_style(rem)
                parts.append(f"[{st}]{b.get('bucket_id')}: {rem:.1f}%[/{st}] [muted]({b.get('reset_in')})[/muted]")
        lowest = acct.lowest_quota_pct
        lst = quota_style(lowest)
        low_txt = f"[{lst}]{meter_bar(lowest)} {lowest:.1f}%[/{lst}]" if lowest is not None else "[muted]n/a[/muted]"
        s_col = "ok" if acct.status == "active" else ("warn" if acct.status == "rate_limited" else "crit")
        table.add_row(
            f"{acct.email}{badge}",
            acct.subscription_tier,
            f"[{s_col}]{acct.status}[/{s_col}]",
            low_txt,
            "\n".join(parts) if parts else "[muted]No quota buckets cached[/muted]",
            f"{acct.ai_credits:.0f}",
        )
    if not accounts.accounts:
        table.add_row("[muted]No accounts found[/muted]", "-", "-", "-", accounts.error or "-", "-")
    return table


def render_models_table(accounts: AccountQuotaReport, low_only: bool = False, threshold: float = 20.0) -> Table:
    table = Table(title="Per-Model Quotas & Context Caps", box=box.SIMPLE_HEAVY, border_style="border", expand=True)
    table.add_column("Account")
    table.add_column("Model ID", style="bold")
    table.add_column("Remaining", width=20)
    table.add_column("Resets In", width=11)
    table.add_column("Max Context", justify="right", width=12)
    table.add_column("Max Output", justify="right", width=11)

    for acct in accounts.accounts:
        for m in acct.models:
            if low_only and m.percentage > threshold:
                continue
            st = quota_style(m.percentage)
            table.add_row(
                acct.email,
                m.model_id,
                f"[{st}]{meter_bar(m.percentage)} {m.percentage:.0f}%[/{st}]",
                m.reset_in,
                _fmt_tok(m.max_tokens) if m.max_tokens else "-",
                _fmt_tok(m.max_output_tokens) if m.max_output_tokens else "-",
            )
    return table


def render_tokens_table(usage: TokenUsageReport, top_n: int = 12) -> Group:
    table = Table(title=f"Token Telemetry by Model (window: {usage.window})", box=box.SIMPLE_HEAVY, border_style="border", expand=True)
    table.add_column("Model", style="bold")
    table.add_column("Reqs", justify="right", width=6)
    table.add_column("Input", justify="right")
    table.add_column("Cached", justify="right")
    table.add_column("Output", justify="right")
    table.add_column("Reasoning", justify="right")
    table.add_column("Total", justify="right", style="accent")
    table.add_column("Peak Ctx", justify="right", width=10)

    for m in usage.by_model[:top_n]:
        cst = context_style(m.peak_context_pct)
        table.add_row(
            m.model,
            str(m.requests),
            _fmt_tok(m.input_tokens),
            _fmt_tok(m.cached_tokens),
            _fmt_tok(m.output_tokens),
            _fmt_tok(m.reasoning_tokens),
            _fmt_tok(m.total_tokens),
            f"[{cst}]{m.peak_context_pct:.1f}%[/{cst}]",
        )
    if not usage.by_model:
        table.add_row("[muted]No model proxy requests in window[/muted]", "0", "0", "0", "0", "0", "0", "-")

    items: list[Any] = [table]
    if usage.ipc_requests and not usage.include_ipc:
        items.append(Text(f"  Note: {usage.ipc_requests} background IPC audit record(s) omitted (pass --include-ipc to include).", style="muted"))
    return Group(*items)


def render_context_table(usage: TokenUsageReport, limit: int = 10) -> Table:
    table = Table(title=f"Context Window Fill (window: {usage.window})", box=box.SIMPLE_HEAVY, border_style="border", expand=True)
    table.add_column("Session")
    table.add_column("Model", style="bold")
    table.add_column("Prompt Tokens", justify="right")
    table.add_column("Limit", justify="right")
    table.add_column("Fill Gauge", width=22)
    table.add_column("Remaining", justify="right")

    if usage.live_agy and not usage.live_agy.get("stale"):
        cw = usage.live_agy.get("context_window") or {}
        live_pct = float(cw.get("used_percentage") or 0.0)
        live_lim = int(cw.get("context_window_size") or 0)
        live_cur = cw.get("current_usage") or {}
        live_prompt = int(live_cur.get("input_tokens") or 0) + int(live_cur.get("cache_read_input_tokens") or 0)
        mod = (usage.live_agy.get("model") or {}).get("display_name") or "agy live"
        st = context_style(live_pct)
        rem = max(0, live_lim - live_prompt) if live_lim else 0
        table.add_row(
            "[brand]agy-live[/brand]",
            str(mod),
            _fmt_tok(live_prompt),
            _fmt_tok(live_lim) if live_lim else "-",
            f"[{st}]{meter_bar(live_pct)} {live_pct:.1f}%[/{st}]",
            _fmt_tok(rem) if live_lim else "-",
        )

    for s in usage.sessions[:limit]:
        st = context_style(s.used_pct)
        table.add_row(
            s.session_id[:18],
            s.model,
            _fmt_tok(s.latest_prompt_tokens),
            _fmt_tok(s.context_limit),
            f"[{st}]{meter_bar(s.used_pct)} {s.used_pct:.1f}%[/{st}]",
            _fmt_tok(s.remaining_tokens),
        )
    if not usage.sessions and not (usage.live_agy and not usage.live_agy.get("stale")):
        table.add_row("[muted]No active sessions recorded in window[/muted]", "-", "0", "-", "-", "-")
    return table


def render_cost_table(cost: CostReport) -> Table:
    table = Table(title=f"Estimated Spend ({cost.currency}, window: {cost.window})", box=box.SIMPLE_HEAVY, border_style="border", expand=True)
    table.add_column("Model", style="bold")
    table.add_column("Profile", style="muted")
    table.add_column("Input $", justify="right")
    table.add_column("Cached $", justify="right")
    table.add_column("Output $", justify="right")
    table.add_column("Reason $", justify="right")
    table.add_column("Total $", justify="right", style="ok")

    for m in cost.by_model:
        table.add_row(m.model, m.pricing_profile, f"${m.input_usd:.4f}", f"${m.cached_usd:.4f}", f"${m.output_usd:.4f}", f"${m.reasoning_usd:.4f}", f"${m.total_usd:.4f}")
    table.add_row(
        "[bold]TOTAL (estimated)[/bold]",
        "-",
        f"${cost.input_usd:.4f}",
        f"${cost.cached_usd:.4f}",
        f"${cost.output_usd:.4f}",
        f"${cost.reasoning_usd:.4f}",
        f"[ok]${cost.total_usd:.4f}[/ok]",
    )
    return table


def render_alerts_panel(alerts: list[Alert]) -> Panel:
    if not alerts:
        return Panel("[ok]All quotas, context windows, and spend levels are healthy.[/ok]", title="Alerts", border_style="border", box=box.ROUNDED)
    lines = Text()
    for al in alerts:
        st = "crit" if al.severity == "critical" else "warn"
        tag = "CRITICAL" if al.severity == "critical" else "WARNING"
        lines.append(f"[{tag}] ", style=st)
        lines.append(f"{al.title}: ", style="bold")
        lines.append(f"{al.message}\n")
    border = "#EF4444" if any(a.severity == "critical" for a in alerts) else "#F59E0B"
    return Panel(lines, title=f"Active Alerts ({len(alerts)})", border_style=border, box=box.ROUNDED)


def render_candidates_table(candidates: list[Any], title: str = "Ranked Account Switch Candidates") -> Table:
    table = Table(title=title, box=box.SIMPLE_HEAVY, border_style="border", expand=True)
    table.add_column("#", justify="right", width=3)
    table.add_column("Account", style="bold")
    table.add_column("Tier", width=7)
    table.add_column("Target Quota", width=20)
    table.add_column("Weekly", justify="right", width=9)
    table.add_column("Score", justify="right", width=8)
    table.add_column("Status / Note")

    for idx, c in enumerate(candidates, start=1):
        badge = " [accent](active)[/accent]" if c.is_active else ""
        q = c.effective_quota_pct
        q_st = quota_style(q)
        q_txt = f"[{q_st}]{meter_bar(q)} {q:.1f}%[/{q_st}]" if q is not None else "[muted]n/a[/muted]"
        w_txt = f"{c.weekly_quota_pct:.1f}%" if c.weekly_quota_pct is not None else "-"
        sc_txt = f"{c.score:.1f}" if c.eligible else "-"
        note = "[ok]eligible[/ok]" if c.eligible else f"[crit]{c.disqualify_reason}[/crit]"
        table.add_row(str(idx), f"{c.email}{badge}", c.subscription_tier, q_txt, w_txt, sc_txt, note)
    if not candidates:
        table.add_row("-", "[muted]No accounts found[/muted]", "-", "-", "-", "-", "-")
    return table


def render_switch_history_table(history: list[dict[str, Any]]) -> Table:
    table = Table(title="Recent Account Switch History", box=box.SIMPLE_HEAVY, border_style="border", expand=True)
    table.add_column("Time", width=20)
    table.add_column("Mode", width=8)
    table.add_column("Target", width=8)
    table.add_column("To Account", style="bold")
    table.add_column("Quota", justify="right", width=8)
    table.add_column("Outcome")

    for item in history:
        ok = bool(item.get("ok"))
        out = f"[ok]OK[/ok] ({item.get('reason', '')})" if ok else f"[crit]BLOCKED/FAIL[/crit] ({item.get('reason', '')})"
        q = item.get("to_quota_pct")
        q_txt = f"{float(q):.0f}%" if isinstance(q, (int, float)) else "-"
        table.add_row(
            str(item.get("timestamp", ""))[:19],
            str(item.get("mode", "-")),
            str(item.get("target", "-")),
            str(item.get("to_email") or item.get("to_account_id") or "-"),
            q_txt,
            out,
        )
    if not history:
        table.add_row("[muted]No switch events recorded yet[/muted]", "-", "-", "-", "-", "-")
    return table


def build_overview_group(
    accounts: AccountQuotaReport,
    usage: TokenUsageReport,
    cost: CostReport,
    alerts: list[Alert],
    service_state: str,
    active_procs: list[str] | None = None,
) -> Group:
    return Group(
        render_brand_header(accounts, usage, cost, alerts, service_state, active_procs),
        render_alerts_panel(alerts),
        render_accounts_table(accounts),
        render_context_table(usage, limit=5),
        render_tokens_table(usage, top_n=6),
    )
