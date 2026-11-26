"""Alert threshold evaluation and notification cooldown persistence."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from am_tool.accounts import AccountQuotaReport
from am_tool.config import AlertThresholds
from am_tool.cost import CostReport
from am_tool.storage import locked_save_json
from am_tool.usage import TokenUsageReport


@dataclass
class Alert:
    id: str
    severity: str
    category: str
    title: str
    message: str
    value: float
    threshold: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_alerts(
    accounts: AccountQuotaReport,
    usage: TokenUsageReport,
    cost: CostReport,
    thresholds: AlertThresholds,
) -> list[Alert]:
    alerts: list[Alert] = []

    for acct in accounts.accounts:
        for grp in acct.quota_groups:
            for bucket in grp.get("buckets", []):
                rem = float(bucket.get("remaining_pct", 100.0))
                b_id = str(bucket.get("bucket_id", "quota"))
                reset_in = str(bucket.get("reset_in", "unknown"))
                if rem <= thresholds.min_quota_crit_pct:
                    alerts.append(
                        Alert(
                            id=f"quota:crit:{acct.id}:{b_id}",
                            severity="critical",
                            category="quota",
                            title=f"Critical quota on {acct.email}",
                            message=f"{b_id} is down to {rem:.1f}% (resets in {reset_in}).",
                            value=rem,
                            threshold=thresholds.min_quota_crit_pct,
                        )
                    )
                elif rem <= thresholds.min_quota_warn_pct:
                    alerts.append(
                        Alert(
                            id=f"quota:warn:{acct.id}:{b_id}",
                            severity="warning",
                            category="quota",
                            title=f"Low quota on {acct.email}",
                            message=f"{b_id} at {rem:.1f}% (resets in {reset_in}).",
                            value=rem,
                            threshold=thresholds.min_quota_warn_pct,
                        )
                    )

        if acct.models:
            min_model = min(acct.models, key=lambda m: m.percentage)
            if min_model.percentage <= thresholds.min_quota_crit_pct:
                alerts.append(
                    Alert(
                        id=f"model_quota:crit:{acct.id}:{min_model.model_id}",
                        severity="critical",
                        category="quota",
                        title=f"Model quota critical ({min_model.model_id})",
                        message=f"{acct.email}: {min_model.model_id} at {min_model.percentage:.0f}% (resets in {min_model.reset_in}).",
                        value=min_model.percentage,
                        threshold=thresholds.min_quota_crit_pct,
                    )
                )
            elif min_model.percentage <= thresholds.min_quota_warn_pct:
                alerts.append(
                    Alert(
                        id=f"model_quota:warn:{acct.id}:{min_model.model_id}",
                        severity="warning",
                        category="quota",
                        title=f"Model quota low ({min_model.model_id})",
                        message=f"{acct.email}: {min_model.model_id} at {min_model.percentage:.0f}% (resets in {min_model.reset_in}).",
                        value=min_model.percentage,
                        threshold=thresholds.min_quota_warn_pct,
                    )
                )

    if usage.sessions:
        top_sess = max(usage.sessions, key=lambda s: s.used_pct)
        if top_sess.used_pct >= thresholds.max_context_crit_pct:
            alerts.append(
                Alert(
                    id=f"context:crit:{top_sess.session_id}",
                    severity="critical",
                    category="context",
                    title="Context window nearly full",
                    message=f"Session {top_sess.session_id[:16]} ({top_sess.model}) at {top_sess.used_pct:.1f}% - consider /compact.",
                    value=top_sess.used_pct,
                    threshold=thresholds.max_context_crit_pct,
                )
            )
        elif top_sess.used_pct >= thresholds.max_context_warn_pct:
            alerts.append(
                Alert(
                    id=f"context:warn:{top_sess.session_id}",
                    severity="warning",
                    category="context",
                    title="Context window high",
                    message=f"Session {top_sess.session_id[:16]} ({top_sess.model}) at {top_sess.used_pct:.1f}%.",
                    value=top_sess.used_pct,
                    threshold=thresholds.max_context_warn_pct,
                )
            )

    if usage.live_agy and not usage.live_agy.get("stale"):
        cw = usage.live_agy.get("context_window") or {}
        live_pct = cw.get("used_percentage")
        if isinstance(live_pct, (int, float)):
            if live_pct >= thresholds.max_context_crit_pct:
                alerts.append(
                    Alert(
                        id="context:crit:live_agy",
                        severity="critical",
                        category="context",
                        title="Live agy context nearly full",
                        message=f"Active agy CLI context is at {live_pct:.1f}%.",
                        value=float(live_pct),
                        threshold=thresholds.max_context_crit_pct,
                    )
                )
            elif live_pct >= thresholds.max_context_warn_pct:
                alerts.append(
                    Alert(
                        id="context:warn:live_agy",
                        severity="warning",
                        category="context",
                        title="Live agy context high",
                        message=f"Active agy CLI context is at {live_pct:.1f}%.",
                        value=float(live_pct),
                        threshold=thresholds.max_context_warn_pct,
                    )
                )

    if cost.total_usd >= thresholds.max_daily_cost_usd:
        alerts.append(
            Alert(
                id=f"cost:warn:window:{cost.window}",
                severity="warning",
                category="cost",
                title=f"Estimated spend cap reached ({cost.window})",
                message=f"Estimated spend is ${cost.total_usd:.2f} (threshold ${thresholds.max_daily_cost_usd:.2f}).",
                value=cost.total_usd,
                threshold=thresholds.max_daily_cost_usd,
            )
        )
    if cost.max_session_usd >= thresholds.max_session_cost_usd:
        alerts.append(
            Alert(
                id="cost:warn:session",
                severity="warning",
                category="cost",
                title="High single-session estimated spend",
                message=f"Top session reached ${cost.max_session_usd:.2f} (threshold ${thresholds.max_session_cost_usd:.2f}).",
                value=cost.max_session_usd,
                threshold=thresholds.max_session_cost_usd,
            )
        )

    rank = {"critical": 0, "warning": 1}
    alerts.sort(key=lambda a: (rank.get(a.severity, 9), a.category, a.id))
    return alerts


def filter_alerts_by_cooldown(
    alerts: list[Alert],
    alert_state_path: Path,
    cooldown_seconds: int,
    now_epoch: float | None = None,
) -> list[Alert]:
    if not alerts:
        return []
    now = now_epoch if now_epoch is not None else time.time()
    state: dict[str, float] = {}
    if alert_state_path.exists():
        try:
            raw = json.loads(alert_state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                state = {str(k): float(v) for k, v in raw.items()}
        except (OSError, json.JSONDecodeError, ValueError):
            state = {}

    to_notify: list[Alert] = []
    for alert in alerts:
        last_sent = state.get(alert.id, 0.0)
        if cooldown_seconds <= 0 or (now - last_sent) >= cooldown_seconds:
            to_notify.append(alert)
            state[alert.id] = now

    if to_notify:
        locked_save_json(alert_state_path, state, indent=2)
    return to_notify


def reset_alert_cooldown(alert_state_path: Path) -> None:
    locked_save_json(alert_state_path, {}, indent=2)
