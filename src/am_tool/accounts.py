"""Strictly read-only SQLite reader for cloud_accounts.db quotas and model limits.

SECURITY BOUNDARY:
Never selects `token_json`, `device_profile_json`, or `device_history_json`.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SAFE_ACCOUNTS_SELECT = (
    "SELECT id, provider, email, name, quota_json, health_json, status, status_reason, "
    "is_active, created_at, last_used, proxy_priority, proxy_enabled "
    "FROM accounts ORDER BY is_active DESC, proxy_priority ASC, last_used DESC"
)

FALLBACK_CONTEXT_LIMITS: dict[str, int] = {
    "gemini-2.5": 1_000_000,
    "gemini-3": 1_000_000,
    "gemini-4": 1_000_000,
    "claude-sonnet-5": 1_000_000,
    "claude-opus-5": 1_000_000,
    "claude": 200_000,
    "gpt-": 128_000,
}


@dataclass
class QuotaBucket:
    bucket_id: str
    window: str
    display_name: str
    remaining_pct: float
    reset_time: str | None
    reset_in: str
    description: str = ""


@dataclass
class ModelQuota:
    model_id: str
    display_name: str
    percentage: float
    reset_time: str | None
    reset_in: str
    max_tokens: int
    max_output_tokens: int
    supports_thinking: bool = False
    recommended: bool = False


@dataclass
class AccountQuota:
    id: str
    provider: str
    email: str
    name: str | None
    status: str
    status_reason: str | None
    is_active: bool
    proxy_priority: int
    proxy_enabled: bool
    subscription_tier: str
    ai_credits: float
    credits_expiry: str
    quota_checked_at: str | None
    lowest_quota_pct: float | None
    quota_groups: list[dict[str, Any]] = field(default_factory=list)
    models: list[ModelQuota] = field(default_factory=list)


@dataclass
class AccountQuotaReport:
    db_path: str
    db_exists: bool
    account_count: int
    active_count: int
    lowest_quota_pct: float | None
    accounts: list[AccountQuota] = field(default_factory=list)
    model_context_limits: dict[str, int] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def mask_email_address(email: str) -> str:
    if "@" not in email:
        return email[:2] + "***" if len(email) > 2 else "***"
    local, domain = email.split("@", 1)
    masked = (local[:1] + "***") if len(local) <= 2 else f"{local[0]}***{local[-1]}"
    return f"{masked}@{domain}"


def format_reset_countdown(reset_iso: str | None, now: datetime | None = None) -> str:
    if not reset_iso:
        return "-"
    try:
        target = datetime.fromisoformat(reset_iso.replace("Z", "+00:00"))
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        current = now or datetime.now(timezone.utc)
        delta_s = int((target - current).total_seconds())
        if delta_s <= 0:
            return "due now"
        days, rem = divmod(delta_s, 86400)
        hours, rem = divmod(rem, 3600)
        minutes, _ = divmod(rem, 60)
        if days > 0:
            return f"{days}d {hours}h"
        if hours > 0:
            return f"{hours}h {minutes}m"
        return f"{minutes}m"
    except ValueError:
        return reset_iso


def infer_context_limit(model_name: str, known_limits: dict[str, int] | None = None) -> int:
    if not model_name:
        return 1_000_000
    low = model_name.lower().strip()
    if known_limits:
        if low in known_limits:
            return known_limits[low]
        for k, limit in known_limits.items():
            if low.startswith(k) or k.startswith(low):
                return limit
    for prefix, limit in FALLBACK_CONTEXT_LIMITS.items():
        if low.startswith(prefix):
            return limit
    return 200_000


def _open_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _ts_ms_to_iso(ts_ms: Any) -> str | None:
    if not isinstance(ts_ms, (int, float)) or ts_ms <= 0:
        return None
    sec = ts_ms / 1000.0 if ts_ms > 1e11 else float(ts_ms)
    return datetime.fromtimestamp(sec, tz=timezone.utc).isoformat()


def read_accounts_report(
    db_path: Path,
    account_filter: str | None = None,
    mask_email: bool = False,
    now: datetime | None = None,
) -> AccountQuotaReport:
    if not db_path.exists():
        return AccountQuotaReport(
            db_path=str(db_path),
            db_exists=False,
            account_count=0,
            active_count=0,
            lowest_quota_pct=None,
            error=f"Database not found: {db_path}",
        )

    accounts: list[AccountQuota] = []
    model_limits: dict[str, int] = {}
    overall_lowest: float | None = None

    try:
        conn = _open_readonly_sqlite(db_path)
        try:
            rows = conn.execute(SAFE_ACCOUNTS_SELECT).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return AccountQuotaReport(
            db_path=str(db_path),
            db_exists=True,
            account_count=0,
            active_count=0,
            lowest_quota_pct=None,
            error=str(exc),
        )

    for row in rows:
        raw_email = str(row["email"] or "")
        if account_filter and account_filter.lower() not in raw_email.lower() and account_filter.lower() != str(row["id"]).lower():
            continue

        quota_obj: dict[str, Any] = {}
        if row["quota_json"]:
            try:
                parsed = json.loads(row["quota_json"])
                if isinstance(parsed, dict):
                    quota_obj = parsed
            except (json.JSONDecodeError, TypeError):
                quota_obj = {}

        groups_out: list[dict[str, Any]] = []
        pct_candidates: list[float] = []

        for grp in quota_obj.get("quota_groups") or []:
            if not isinstance(grp, dict):
                continue
            buckets_out: list[dict[str, Any]] = []
            for b in grp.get("buckets") or []:
                if not isinstance(b, dict):
                    continue
                frac = b.get("remaining_fraction")
                rem_pct = round(float(frac) * 100.0, 2) if isinstance(frac, (int, float)) else 0.0
                pct_candidates.append(rem_pct)
                reset_t = b.get("reset_time")
                buckets_out.append(
                    asdict(
                        QuotaBucket(
                            bucket_id=str(b.get("bucket_id", "unknown")),
                            window=str(b.get("window", "unknown")),
                            display_name=str(b.get("display_name", b.get("bucket_id", "Quota"))),
                            remaining_pct=rem_pct,
                            reset_time=reset_t,
                            reset_in=format_reset_countdown(reset_t, now=now),
                            description=str(b.get("description", "")),
                        )
                    )
                )
            groups_out.append(
                {
                    "display_name": str(grp.get("display_name", "Group")),
                    "description": str(grp.get("description", "")),
                    "buckets": buckets_out,
                }
            )

        models_out: list[ModelQuota] = []
        raw_models = quota_obj.get("models") or {}
        if isinstance(raw_models, dict):
            for model_id, m_info in raw_models.items():
                if not isinstance(m_info, dict):
                    continue
                pct_val = float(m_info.get("percentage", 0))
                pct_candidates.append(pct_val)
                max_tok = int(m_info.get("max_tokens") or 0)
                if max_tok > 0:
                    model_limits[model_id.lower()] = max_tok
                reset_t = m_info.get("resetTime")
                models_out.append(
                    ModelQuota(
                        model_id=model_id,
                        display_name=str(m_info.get("display_name", model_id)),
                        percentage=round(pct_val, 2),
                        reset_time=reset_t,
                        reset_in=format_reset_countdown(reset_t, now=now),
                        max_tokens=max_tok,
                        max_output_tokens=int(m_info.get("max_output_tokens") or 0),
                        supports_thinking=bool(m_info.get("supports_thinking", False)),
                        recommended=bool(m_info.get("recommended", False)),
                    )
                )
        models_out.sort(key=lambda m: (m.percentage, m.model_id))

        acct_lowest = min(pct_candidates) if pct_candidates else None
        if acct_lowest is not None:
            overall_lowest = acct_lowest if overall_lowest is None else min(overall_lowest, acct_lowest)

        credits_info = quota_obj.get("ai_credits") if isinstance(quota_obj.get("ai_credits"), dict) else {}
        sub_info = quota_obj.get("subscription") if isinstance(quota_obj.get("subscription"), dict) else {}

        accounts.append(
            AccountQuota(
                id=str(row["id"]),
                provider=str(row["provider"] or "google"),
                email=mask_email_address(raw_email) if mask_email else raw_email,
                name=row["name"],
                status=str(row["status"] or "active"),
                status_reason=row["status_reason"],
                is_active=bool(row["is_active"]),
                proxy_priority=int(row["proxy_priority"] if row["proxy_priority"] is not None else 50),
                proxy_enabled=bool(row["proxy_enabled"] if row["proxy_enabled"] is not None else True),
                subscription_tier=str(quota_obj.get("subscription_tier") or "unknown"),
                ai_credits=float(credits_info.get("credits") or 0.0),
                credits_expiry=str(credits_info.get("expiryDate") or ""),
                quota_checked_at=_ts_ms_to_iso(sub_info.get("checked_at")),
                lowest_quota_pct=round(acct_lowest, 2) if acct_lowest is not None else None,
                quota_groups=groups_out,
                models=models_out,
            )
        )

    return AccountQuotaReport(
        db_path=str(db_path),
        db_exists=True,
        account_count=len(accounts),
        active_count=sum(1 for a in accounts if a.is_active),
        lowest_quota_pct=round(overall_lowest, 2) if overall_lowest is not None else None,
        accounts=accounts,
        model_context_limits=model_limits,
    )
