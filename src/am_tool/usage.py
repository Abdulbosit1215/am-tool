"""Strictly read-only SQLite reader for request-audit.db token and context window metrics.

SECURITY BOUNDARY:
Never selects `request_headers`, `response_headers`, `audit_payloads`, or `audit_payload_chunks`.
Separates model generation requests (`traffic_class == 'model'`) from background `ipc`/`auxiliary` traffic.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from am_tool.accounts import infer_context_limit

WINDOW_SECONDS: dict[str, int | None] = {
    "1h": 3600,
    "5h": 5 * 3600,
    "24h": 24 * 3600,
    "7d": 7 * 86400,
    "30d": 30 * 86400,
    "all": None,
}

SAFE_REQUEST_LOGS_SELECT = (
    "SELECT id, timestamp, completed_at, protocol, traffic_class, operation, model, mapped_model, "
    "attributed_account_id, physical_model, physical_model_family, session_id, status, "
    "duration_ms, outcome, input_tokens, output_tokens, cached_tokens, reasoning_tokens "
    "FROM request_logs"
)


@dataclass
class ModelUsage:
    model: str
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    error_count: int = 0
    avg_duration_ms: float = 0.0
    max_context_tokens: int = 1_000_000
    peak_prompt_tokens: int = 0
    peak_context_pct: float = 0.0


@dataclass
class SessionContextStatus:
    session_id: str
    model: str
    requests: int
    latest_prompt_tokens: int
    peak_prompt_tokens: int
    context_limit: int
    used_pct: float
    remaining_tokens: int
    total_tokens: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    reasoning_tokens: int
    last_timestamp_iso: str | None


@dataclass
class TokenUsageReport:
    db_path: str
    db_exists: bool
    window: str
    include_ipc: bool
    total_requests: int
    model_requests: int
    ipc_requests: int
    counted_requests: int
    error_count: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    reasoning_tokens: int
    total_tokens: int
    avg_duration_ms: float
    by_model: list[ModelUsage] = field(default_factory=list)
    sessions: list[SessionContextStatus] = field(default_factory=list)
    peak_context_pct: float = 0.0
    live_agy: dict[str, Any] | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _normalize_ts_ms(ts: Any) -> int:
    if not isinstance(ts, (int, float)) or ts <= 0:
        return 0
    return int(ts * 1000) if ts < 1e11 else int(ts)


def _ts_ms_iso(ts_ms: int) -> str | None:
    if ts_ms <= 0:
        return None
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).isoformat()


def _open_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=3.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def read_live_agy_telemetry(live_agy_path: Path, max_age_seconds: int = 600) -> dict[str, Any] | None:
    if not live_agy_path.exists():
        return None
    try:
        payload = json.loads(live_agy_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return None
        recorded_at = float(payload.get("recorded_at_epoch", 0))
        payload["stale"] = bool(recorded_at and (time.time() - recorded_at) > max_age_seconds)
        return payload
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None


def read_usage_report(
    db_path: Path,
    window: str = "24h",
    model_context_limits: dict[str, int] | None = None,
    live_agy_path: Path | None = None,
    session_limit: int = 12,
    include_ipc: bool = False,
    now_ms: int | None = None,
) -> TokenUsageReport:
    if window not in WINDOW_SECONDS:
        raise ValueError(f"Unsupported window '{window}'. Choose from: {', '.join(WINDOW_SECONDS)}")

    live_agy = read_live_agy_telemetry(live_agy_path) if live_agy_path else None

    if not db_path.exists():
        peak_live = 0.0
        if live_agy and not live_agy.get("stale"):
            cw = live_agy.get("context_window") or {}
            if isinstance(cw.get("used_percentage"), (int, float)):
                peak_live = float(cw["used_percentage"])
        return TokenUsageReport(
            db_path=str(db_path),
            db_exists=False,
            window=window,
            include_ipc=include_ipc,
            total_requests=0,
            model_requests=0,
            ipc_requests=0,
            counted_requests=0,
            error_count=0,
            input_tokens=0,
            output_tokens=0,
            cached_tokens=0,
            reasoning_tokens=0,
            total_tokens=0,
            avg_duration_ms=0.0,
            peak_context_pct=round(peak_live, 2),
            live_agy=live_agy,
            error=f"Audit database not found: {db_path}",
        )

    current_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    win_sec = WINDOW_SECONDS[window]
    cutoff_ms = current_ms - (win_sec * 1000) if win_sec is not None else 0

    try:
        conn = _open_readonly_sqlite(db_path)
        try:
            rows = conn.execute(f"{SAFE_REQUEST_LOGS_SELECT} ORDER BY timestamp DESC").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return TokenUsageReport(
            db_path=str(db_path),
            db_exists=True,
            window=window,
            include_ipc=include_ipc,
            total_requests=0,
            model_requests=0,
            ipc_requests=0,
            counted_requests=0,
            error_count=0,
            input_tokens=0,
            output_tokens=0,
            cached_tokens=0,
            reasoning_tokens=0,
            total_tokens=0,
            avg_duration_ms=0.0,
            live_agy=live_agy,
            error=str(exc),
        )

    total_requests = model_requests = ipc_requests = counted_requests = error_count = 0
    tot_in = tot_out = tot_cached = tot_reason = 0
    durations: list[int] = []
    model_acc: dict[str, dict[str, Any]] = {}
    session_acc: dict[str, dict[str, Any]] = {}

    for row in rows:
        ts_ms = _normalize_ts_ms(row["timestamp"])
        if win_sec is not None and ts_ms > 0 and ts_ms < cutoff_ms:
            continue

        traffic_class = str(row["traffic_class"] or "model")
        is_model_row = traffic_class == "model"
        if is_model_row:
            model_requests += 1
        else:
            ipc_requests += 1
            if not include_ipc:
                continue

        total_requests += 1
        in_tok = int(row["input_tokens"] or 0)
        out_tok = int(row["output_tokens"] or 0)
        cache_tok = int(row["cached_tokens"] or 0)
        reason_tok = int(row["reasoning_tokens"] or 0)
        if any(row[col] is not None for col in ("input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens")):
            counted_requests += 1

        tot_in += in_tok
        tot_out += out_tok
        tot_cached += cache_tok
        tot_reason += reason_tok

        status_code = row["status"]
        outcome = str(row["outcome"] or "")
        is_err = (isinstance(status_code, int) and status_code >= 400) or outcome in {"error", "failed", "aborted"}
        if is_err:
            error_count += 1

        if isinstance(row["duration_ms"], (int, float)) and row["duration_ms"] >= 0:
            durations.append(int(row["duration_ms"]))

        model_name = str(row["physical_model"] or row["mapped_model"] or row["model"] or ("ipc-internal" if not is_model_row else "unknown"))
        ctx_limit = infer_context_limit(model_name, model_context_limits)
        prompt_size = in_tok + cache_tok

        m_entry = model_acc.setdefault(
            model_name,
            {
                "requests": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_tokens": 0,
                "reasoning_tokens": 0,
                "error_count": 0,
                "durations": [],
                "max_context_tokens": ctx_limit,
                "peak_prompt_tokens": 0,
            },
        )
        m_entry["requests"] += 1
        m_entry["input_tokens"] += in_tok
        m_entry["output_tokens"] += out_tok
        m_entry["cached_tokens"] += cache_tok
        m_entry["reasoning_tokens"] += reason_tok
        if is_err:
            m_entry["error_count"] += 1
        if isinstance(row["duration_ms"], (int, float)) and row["duration_ms"] >= 0:
            m_entry["durations"].append(int(row["duration_ms"]))
        if prompt_size > m_entry["peak_prompt_tokens"]:
            m_entry["peak_prompt_tokens"] = prompt_size

        sess_key = str(row["session_id"] or f"req:{row['id']}")
        if sess_key not in session_acc:
            session_acc[sess_key] = {
                "session_id": sess_key,
                "model": model_name,
                "requests": 0,
                "latest_prompt_tokens": prompt_size,
                "peak_prompt_tokens": prompt_size,
                "context_limit": ctx_limit,
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_tokens": 0,
                "reasoning_tokens": 0,
                "last_ts_ms": ts_ms,
            }
        s_entry = session_acc[sess_key]
        s_entry["requests"] += 1
        s_entry["input_tokens"] += in_tok
        s_entry["output_tokens"] += out_tok
        s_entry["cached_tokens"] += cache_tok
        s_entry["reasoning_tokens"] += reason_tok
        if prompt_size > s_entry["peak_prompt_tokens"]:
            s_entry["peak_prompt_tokens"] = prompt_size

    by_model: list[ModelUsage] = []
    for model_name, m in model_acc.items():
        m_total = m["input_tokens"] + m["output_tokens"] + m["cached_tokens"] + m["reasoning_tokens"]
        ctx_lim = max(1, m["max_context_tokens"])
        by_model.append(
            ModelUsage(
                model=model_name,
                requests=m["requests"],
                input_tokens=m["input_tokens"],
                output_tokens=m["output_tokens"],
                cached_tokens=m["cached_tokens"],
                reasoning_tokens=m["reasoning_tokens"],
                total_tokens=m_total,
                error_count=m["error_count"],
                avg_duration_ms=round(sum(m["durations"]) / len(m["durations"]), 1) if m["durations"] else 0.0,
                max_context_tokens=m["max_context_tokens"],
                peak_prompt_tokens=m["peak_prompt_tokens"],
                peak_context_pct=round((m["peak_prompt_tokens"] / ctx_lim) * 100.0, 2),
            )
        )
    by_model.sort(key=lambda item: (-item.total_tokens, -item.requests, item.model))

    sessions: list[SessionContextStatus] = []
    peak_context_pct = 0.0
    for s in list(session_acc.values())[: max(1, session_limit)]:
        lim = max(1, s["context_limit"])
        used_pct = round((s["latest_prompt_tokens"] / lim) * 100.0, 2)
        if used_pct > peak_context_pct:
            peak_context_pct = used_pct
        s_total = s["input_tokens"] + s["output_tokens"] + s["cached_tokens"] + s["reasoning_tokens"]
        sessions.append(
            SessionContextStatus(
                session_id=s["session_id"],
                model=s["model"],
                requests=s["requests"],
                latest_prompt_tokens=s["latest_prompt_tokens"],
                peak_prompt_tokens=s["peak_prompt_tokens"],
                context_limit=s["context_limit"],
                used_pct=used_pct,
                remaining_tokens=max(0, s["context_limit"] - s["latest_prompt_tokens"]),
                total_tokens=s_total,
                input_tokens=s["input_tokens"],
                output_tokens=s["output_tokens"],
                cached_tokens=s["cached_tokens"],
                reasoning_tokens=s["reasoning_tokens"],
                last_timestamp_iso=_ts_ms_iso(s["last_ts_ms"]),
            )
        )

    if live_agy and not live_agy.get("stale"):
        cw = live_agy.get("context_window") or {}
        if isinstance(cw.get("used_percentage"), (int, float)):
            peak_context_pct = max(peak_context_pct, float(cw["used_percentage"]))

    grand_total = tot_in + tot_out + tot_cached + tot_reason
    return TokenUsageReport(
        db_path=str(db_path),
        db_exists=True,
        window=window,
        include_ipc=include_ipc,
        total_requests=total_requests,
        model_requests=model_requests,
        ipc_requests=ipc_requests,
        counted_requests=counted_requests,
        error_count=error_count,
        input_tokens=tot_in,
        output_tokens=tot_out,
        cached_tokens=tot_cached,
        reasoning_tokens=tot_reason,
        total_tokens=grand_total,
        avg_duration_ms=round(sum(durations) / len(durations), 1) if durations else 0.0,
        by_model=by_model,
        sessions=sessions,
        peak_context_pct=round(peak_context_pct, 2),
        live_agy=live_agy,
    )
