"""Quota-aware candidate ranking and safe account auto-switching engine."""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from am_tool.accounts import AccountQuota, AccountQuotaReport, read_accounts_report
from am_tool.config import AutoSwitchConfig, ToolConfig
from am_tool.core_bridge import switch_account
from am_tool.notify import send_alert_toast
from am_tool.storage import locked_save_json

TIER_WEIGHTS: dict[str, float] = {
    "ultra": 2.0,
    "pro": 1.5,
    "free": 1.0,
}

VALID_TARGETS = {"agy", "classic", "ide"}
VALID_FAMILIES = {"all", "gemini", "claude"}


@dataclass
class AccountCandidate:
    account_id: str
    email: str
    subscription_tier: str
    status: str
    is_active: bool
    proxy_enabled: bool
    proxy_priority: int
    effective_quota_pct: float | None
    weekly_quota_pct: float | None
    score: float
    eligible: bool
    disqualify_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SwitchDecision:
    should_switch: bool
    reason: str
    target: str
    family: str
    model: str | None
    current_account_id: str | None
    current_email: str | None
    current_quota_pct: float | None
    candidate_account_id: str | None
    candidate_email: str | None
    candidate_quota_pct: float | None
    gain_pct: float | None
    cooldown_remaining_seconds: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_weekly_bucket(bucket: dict[str, Any]) -> bool:
    win = str(bucket.get("window", "")).lower()
    bid = str(bucket.get("bucket_id", "")).lower()
    return "week" in win or "7d" in win or "week" in bid


def _bucket_matches_family(bucket_id: str, family: str) -> bool:
    bid = bucket_id.lower()
    if family == "all":
        return True
    if family == "gemini":
        return "gemini" in bid
    if family == "claude":
        return "claude" in bid or "3p" in bid or "gpt" in bid
    return True


def _model_matches_family(model_id: str, family: str) -> bool:
    mid = model_id.lower()
    if family == "all":
        return True
    if family == "gemini":
        return mid.startswith("gemini")
    if family == "claude":
        return mid.startswith("claude") or mid.startswith("gpt")
    return True


def score_account_quota(
    acct: AccountQuota,
    family: str = "all",
    model: str | None = None,
) -> tuple[float | None, float | None]:
    """Return (effective_quota_pct, weekly_quota_pct) for an account."""
    fam = (family or "all").lower()
    weekly_vals: list[float] = []
    bucket_vals: list[float] = []

    for grp in acct.quota_groups:
        for b in grp.get("buckets", []):
            bid = str(b.get("bucket_id", ""))
            if not _bucket_matches_family(bid, fam):
                continue
            rem = b.get("remaining_pct")
            if not isinstance(rem, (int, float)):
                continue
            val = float(rem)
            bucket_vals.append(val)
            if _is_weekly_bucket(b):
                weekly_vals.append(val)

    weekly_min = round(min(weekly_vals), 2) if weekly_vals else None

    if model:
        low_m = model.lower().strip()
        exact = [m.percentage for m in acct.models if m.model_id.lower() == low_m]
        if not exact:
            exact = [m.percentage for m in acct.models if low_m in m.model_id.lower()]
        if exact:
            eff = min(exact)
            if weekly_min is not None:
                eff = min(eff, weekly_min)
            return round(eff, 2), weekly_min
        return (round(min(bucket_vals), 2) if bucket_vals else None), weekly_min

    matching_models = [m.percentage for m in acct.models if _model_matches_family(m.model_id, fam)]
    if bucket_vals:
        # Favor buckets matching the family; fall back to model snapshots if needed.
        five_hour = [
            float(b.get("remaining_pct"))
            for grp in acct.quota_groups
            for b in grp.get("buckets", [])
            if _bucket_matches_family(str(b.get("bucket_id", "")), fam) and not _is_weekly_bucket(b)
            and isinstance(b.get("remaining_pct"), (int, float))
        ]
        if five_hour:
            base = min(five_hour)
        else:
            base = min(bucket_vals)
        if weekly_min is not None:
            base = min(base, weekly_min)
        return round(base, 2), weekly_min

    if matching_models:
        return round(min(matching_models), 2), weekly_min

    return acct.lowest_quota_pct, weekly_min


def rank_candidates(
    report: AccountQuotaReport,
    family: str = "all",
    model: str | None = None,
) -> list[AccountCandidate]:
    """Score and sort managed accounts best-first for switching."""
    candidates: list[AccountCandidate] = []
    for acct in report.accounts:
        eff, weekly = score_account_quota(acct, family=family, model=model)
        reason: str | None = None
        eligible = True
        if acct.status != "active":
            eligible = False
            reason = f"status={acct.status}"
        elif not acct.proxy_enabled:
            eligible = False
            reason = "proxy_disabled"
        elif weekly is not None and weekly <= 5.0:
            eligible = False
            reason = f"weekly_exhausted({weekly:.1f}%)"
        elif eff is None:
            eligible = False
            reason = "no_quota_data"

        tier_w = TIER_WEIGHTS.get(acct.subscription_tier.lower(), 1.0)
        eff_val = eff if eff is not None else 0.0
        weekly_bonus = (weekly * 0.15) if weekly is not None else 0.0
        prio_bonus = max(0.0, (100 - acct.proxy_priority) * 0.01)
        score = round((eff_val * tier_w) + weekly_bonus + prio_bonus, 3) if eligible else -1.0

        candidates.append(
            AccountCandidate(
                account_id=acct.id,
                email=acct.email,
                subscription_tier=acct.subscription_tier,
                status=acct.status,
                is_active=acct.is_active,
                proxy_enabled=acct.proxy_enabled,
                proxy_priority=acct.proxy_priority,
                effective_quota_pct=eff,
                weekly_quota_pct=weekly,
                score=score,
                eligible=eligible,
                disqualify_reason=reason,
            )
        )

    candidates.sort(key=lambda c: (not c.eligible, -c.score, c.proxy_priority, c.account_id))
    return candidates


def read_switch_state(state_path: Path) -> dict[str, Any]:
    if not state_path.exists():
        return {}
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def read_switch_history(history_path: Path, limit: int = 20) -> list[dict[str, Any]]:
    if not history_path.exists():
        return []
    try:
        raw = json.loads(history_path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return raw[: max(1, limit)]
        return []
    except (OSError, json.JSONDecodeError):
        return []


def _append_switch_history(history_path: Path, entry: dict[str, Any], max_items: int = 100) -> None:
    existing = read_switch_history(history_path, limit=max_items)
    existing.insert(0, entry)
    locked_save_json(history_path, existing[:max_items], indent=2)


def plan_auto_switch(
    report: AccountQuotaReport,
    cfg_switch: AutoSwitchConfig,
    now_epoch: float | None = None,
    last_switch_epoch: float = 0.0,
    force: bool = False,
) -> SwitchDecision:
    """Evaluate whether an automatic account switch should happen."""
    now = now_epoch if now_epoch is not None else time.time()
    candidates = rank_candidates(report, family=cfg_switch.family, model=cfg_switch.model)

    current = next((c for c in candidates if c.is_active), None)
    if current is None and candidates:
        current = next((c for c in candidates if not c.eligible), candidates[-1])

    cur_id = current.account_id if current else None
    cur_email = current.email if current else None
    cur_pct = current.effective_quota_pct if current else None

    alternatives = [c for c in candidates if c.eligible and c.account_id != cur_id]
    best = alternatives[0] if alternatives else None

    if not force and cfg_switch.cooldown_seconds > 0 and last_switch_epoch > 0:
        elapsed = now - last_switch_epoch
        if elapsed < cfg_switch.cooldown_seconds:
            rem = int(cfg_switch.cooldown_seconds - elapsed)
            return SwitchDecision(
                should_switch=False,
                reason=f"cooldown_active ({rem}s remaining)",
                target=cfg_switch.target,
                family=cfg_switch.family,
                model=cfg_switch.model,
                current_account_id=cur_id,
                current_email=cur_email,
                current_quota_pct=cur_pct,
                candidate_account_id=best.account_id if best else None,
                candidate_email=best.email if best else None,
                candidate_quota_pct=best.effective_quota_pct if best else None,
                gain_pct=None,
                cooldown_remaining_seconds=rem,
            )

    if best is None or best.effective_quota_pct is None:
        return SwitchDecision(
            should_switch=False,
            reason="no_eligible_alternative",
            target=cfg_switch.target,
            family=cfg_switch.family,
            model=cfg_switch.model,
            current_account_id=cur_id,
            current_email=cur_email,
            current_quota_pct=cur_pct,
            candidate_account_id=None,
            candidate_email=None,
            candidate_quota_pct=None,
            gain_pct=None,
        )

    cur_val = cur_pct if cur_pct is not None else 0.0
    gain = round(best.effective_quota_pct - cur_val, 2)

    if not force and cur_pct is not None and cur_pct > cfg_switch.trigger_quota_pct:
        return SwitchDecision(
            should_switch=False,
            reason=f"current_quota_healthy ({cur_pct:.1f}% > trigger {cfg_switch.trigger_quota_pct:.1f}%)",
            target=cfg_switch.target,
            family=cfg_switch.family,
            model=cfg_switch.model,
            current_account_id=cur_id,
            current_email=cur_email,
            current_quota_pct=cur_pct,
            candidate_account_id=best.account_id,
            candidate_email=best.email,
            candidate_quota_pct=best.effective_quota_pct,
            gain_pct=gain,
        )

    if best.effective_quota_pct < cfg_switch.min_candidate_quota_pct:
        return SwitchDecision(
            should_switch=False,
            reason=f"best_candidate_below_floor ({best.effective_quota_pct:.1f}% < {cfg_switch.min_candidate_quota_pct:.1f}%)",
            target=cfg_switch.target,
            family=cfg_switch.family,
            model=cfg_switch.model,
            current_account_id=cur_id,
            current_email=cur_email,
            current_quota_pct=cur_pct,
            candidate_account_id=best.account_id,
            candidate_email=best.email,
            candidate_quota_pct=best.effective_quota_pct,
            gain_pct=gain,
        )

    if not force and cur_pct is not None and gain < cfg_switch.min_gain_pct:
        return SwitchDecision(
            should_switch=False,
            reason=f"insufficient_gain (+{gain:.1f}% < +{cfg_switch.min_gain_pct:.1f}%)",
            target=cfg_switch.target,
            family=cfg_switch.family,
            model=cfg_switch.model,
            current_account_id=cur_id,
            current_email=cur_email,
            current_quota_pct=cur_pct,
            candidate_account_id=best.account_id,
            candidate_email=best.email,
            candidate_quota_pct=best.effective_quota_pct,
            gain_pct=gain,
        )

    return SwitchDecision(
        should_switch=True,
        reason="forced" if force else "quota_below_trigger",
        target=cfg_switch.target,
        family=cfg_switch.family,
        model=cfg_switch.model,
        current_account_id=cur_id,
        current_email=cur_email,
        current_quota_pct=cur_pct,
        candidate_account_id=best.account_id,
        candidate_email=best.email,
        candidate_quota_pct=best.effective_quota_pct,
        gain_pct=gain,
    )


def _find_account(report: AccountQuotaReport, account_query: str) -> AccountQuota | None:
    q = account_query.lower().strip()
    exact = next((a for a in report.accounts if a.id.lower() == q or a.email.lower() == q), None)
    if exact:
        return exact
    return next((a for a in report.accounts if q in a.email.lower() or q in a.id.lower()), None)


def execute_switch(
    cfg: ToolConfig,
    account_id: str | None = None,
    target: str | None = None,
    family: str | None = None,
    model: str | None = None,
    trigger_pct: float | None = None,
    dry_run: bool = False,
    force: bool = False,
    notify: bool = False,
    auto_only: bool = False,
) -> dict[str, Any]:
    """Plan or execute either a targeted switch or a quota-driven auto-switch."""
    resolved_target = (target or cfg.auto_switch.target or "agy").lower()
    if resolved_target not in VALID_TARGETS:
        return {"ok": False, "error": f"Invalid target '{resolved_target}'. Choose agy, classic, or ide."}

    resolved_family = (family or cfg.auto_switch.family or "all").lower()
    if resolved_family not in VALID_FAMILIES:
        return {"ok": False, "error": f"Invalid family '{resolved_family}'. Choose all, gemini, or claude."}

    report = read_accounts_report(cfg.accounts_db_path, mask_email=cfg.mask_email)
    if not report.db_exists:
        return {"ok": False, "error": report.error or "cloud_accounts.db missing", "switched": False}

    state = read_switch_state(cfg.switch_state_path)
    last_ts = float(state.get("last_switch_epoch") or 0.0)

    if account_id:
        acct = _find_account(report, account_id)
        if not acct:
            return {"ok": False, "error": f"No matching account found for '{account_id}'", "switched": False}
        eff, _ = score_account_quota(acct, family=resolved_family, model=model or cfg.auto_switch.model)
        chosen_id = acct.id
        chosen_email = acct.email
        chosen_pct = eff
        decision = SwitchDecision(
            should_switch=True,
            reason="manual_target",
            target=resolved_target,
            family=resolved_family,
            model=model or cfg.auto_switch.model,
            current_account_id=None,
            current_email=None,
            current_quota_pct=None,
            candidate_account_id=chosen_id,
            candidate_email=chosen_email,
            candidate_quota_pct=chosen_pct,
            gain_pct=None,
        )
    else:
        effective_cfg = AutoSwitchConfig(
            enabled=cfg.auto_switch.enabled,
            target=resolved_target,
            family=resolved_family,
            model=model if model is not None else cfg.auto_switch.model,
            trigger_quota_pct=trigger_pct if trigger_pct is not None else cfg.auto_switch.trigger_quota_pct,
            min_candidate_quota_pct=cfg.auto_switch.min_candidate_quota_pct,
            min_gain_pct=cfg.auto_switch.min_gain_pct,
            cooldown_seconds=cfg.auto_switch.cooldown_seconds,
            auto_start_core=cfg.auto_switch.auto_start_core,
        )
        decision = plan_auto_switch(report, effective_cfg, last_switch_epoch=last_ts, force=force)
        if not decision.should_switch or not decision.candidate_account_id:
            return {
                "ok": True,
                "switched": False,
                "dry_run": dry_run,
                "decision": decision.to_dict(),
            }
        chosen_id = decision.candidate_account_id
        chosen_email = decision.candidate_email or chosen_id
        chosen_pct = decision.candidate_quota_pct

    if dry_run:
        return {
            "ok": True,
            "switched": False,
            "dry_run": True,
            "would_switch_to": chosen_id,
            "would_switch_email": chosen_email,
            "decision": decision.to_dict(),
        }

    bridge_res = switch_account(
        cfg.install_path,
        chosen_id,
        target=resolved_target,
        source="cloud",
        auto_start_core=cfg.auto_switch.auto_start_core,
    )
    now = time.time()
    hist_entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "ok": bool(bridge_res.get("ok")),
        "mode": "auto" if auto_only or not account_id else "manual",
        "target": resolved_target,
        "from_account_id": decision.current_account_id,
        "to_account_id": chosen_id,
        "to_email": chosen_email,
        "to_quota_pct": chosen_pct,
        "reason": bridge_res.get("reason") or decision.reason,
    }
    _append_switch_history(cfg.switch_history_path, hist_entry)

    if bridge_res.get("ok"):
        locked_save_json(
            cfg.switch_state_path,
            {"last_switch_epoch": now, "last_target": resolved_target, "last_account_id": chosen_id},
            indent=2,
        )
        if notify:
            send_alert_toast(
                "Account Auto-Switched",
                f"{resolved_target} switched to {chosen_email} ({chosen_pct:.0f}% quota)" if chosen_pct is not None else f"{resolved_target} switched to {chosen_email}",
                severity="warning",
            )
    elif notify and bridge_res.get("reason") == "desktop_owns_profile":
        send_alert_toast(
            "Auto-Switch Blocked by Desktop Lock",
            f"Close Manager desktop GUI (PID {bridge_res.get('desktop_pid')}) or switch in UI; target candidate {chosen_email}.",
            severity="warning",
        )

    return {
        "ok": bool(bridge_res.get("ok")),
        "switched": bool(bridge_res.get("ok")),
        "dry_run": False,
        "decision": decision.to_dict(),
        "bridge": bridge_res,
    }
