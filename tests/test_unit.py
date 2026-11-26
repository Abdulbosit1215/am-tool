"""Isolated unit tests for standalone am-tool."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from am_tool.accounts import SAFE_ACCOUNTS_SELECT, mask_email_address, read_accounts_report
from am_tool.agy_hook import collect_hook, install_hook, uninstall_hook
from am_tool.alerts import evaluate_alerts, filter_alerts_by_cooldown, reset_alert_cooldown
from am_tool.config import AlertThresholds, load_config, reset_config, set_config_value
from am_tool.cost import calculate_cost_report
from am_tool.usage import SAFE_REQUEST_LOGS_SELECT, read_usage_report
from am_tool.wakeup import get_wakeup_status, install_wakeup, uninstall_wakeup

SENTINEL_OAUTH_SECRET = "SECRET_REFRESH_TOKEN_DO_NOT_LEAK_9911"
SENTINEL_AUTH_HEADER = "Bearer SECRET_PROXY_HEADER_DO_NOT_LEAK_7733"


def _create_accounts_db(db_path: Path, quota_pct: float = 12.0, bucket_frac: float = 0.14) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE accounts (
            id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            email TEXT NOT NULL,
            name TEXT,
            token_json TEXT NOT NULL,
            quota_json TEXT,
            health_json TEXT,
            device_profile_json TEXT,
            device_history_json TEXT,
            created_at INTEGER NOT NULL,
            last_used INTEGER NOT NULL,
            status TEXT DEFAULT 'active',
            status_reason TEXT,
            is_active INTEGER DEFAULT 0,
            proxy_priority INTEGER NOT NULL DEFAULT 50,
            proxy_enabled INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    quota_payload = {
        "subscription_tier": "pro",
        "ai_credits": {"credits": 42, "expiryDate": "2026-12-31"},
        "subscription": {"checked_at": 1795729678624},
        "quota_groups": [
            {
                "display_name": "Gemini Pro",
                "description": "Weekly pool",
                "buckets": [
                    {
                        "bucket_id": "gemini-weekly",
                        "window": "weekly",
                        "remaining_fraction": bucket_frac,
                        "reset_time": "2026-12-03T07:27:50Z",
                        "display_name": "Weekly Limit Remaining",
                    }
                ],
            }
        ],
        "models": {
            "gemini-4-neon-high": {
                "percentage": quota_pct,
                "resetTime": "2026-11-27T07:00:00Z",
                "display_name": "Gemini 4 Neon (High)",
                "supports_thinking": True,
                "recommended": True,
                "max_tokens": 1_000_000,
                "max_output_tokens": 65_536,
            },
            "claude-sonnet-5-5-medium": {
                "percentage": 85,
                "resetTime": "2026-11-27T07:00:00Z",
                "display_name": "Claude Sonnet 5.5 (Medium)",
                "supports_thinking": True,
                "recommended": True,
                "max_tokens": 200_000,
                "max_output_tokens": 64_000,
            },
        },
    }
    now_ms = int(time.time() * 1000)
    conn.execute(
        "INSERT INTO accounts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "acct-1",
            "google",
            "alice.dev@example.com",
            "Alice",
            json.dumps({"refresh_token": SENTINEL_OAUTH_SECRET}),
            json.dumps(quota_payload),
            None,
            json.dumps({"machine_id": SENTINEL_OAUTH_SECRET}),
            None,
            now_ms,
            now_ms,
            "active",
            None,
            1,
            10,
            1,
        ),
    )
    conn.commit()
    conn.close()


def _create_audit_db(db_path: Path, now_ms: int | None = None) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE request_logs (
            id TEXT PRIMARY KEY,
            timestamp INTEGER NOT NULL,
            completed_at INTEGER,
            protocol TEXT NOT NULL,
            traffic_class TEXT NOT NULL,
            operation TEXT,
            model TEXT,
            mapped_model TEXT,
            attributed_account_id TEXT,
            physical_model TEXT,
            physical_model_family TEXT,
            session_id TEXT,
            request_headers TEXT NOT NULL,
            status INTEGER,
            duration_ms INTEGER,
            outcome TEXT NOT NULL,
            response_headers TEXT,
            input_tokens INTEGER,
            output_tokens INTEGER,
            cached_tokens INTEGER,
            reasoning_tokens INTEGER
        )
        """
    )
    t_now = now_ms if now_ms is not None else int(time.time() * 1000)
    old_ms = t_now - (48 * 3600 * 1000)
    rows = [
        ("r1", t_now - 10_000, t_now - 8_000, "anthropic", "model", "messages", "claude-sonnet-5-5-medium", "claude-sonnet-5-5-medium", "acct-1", "claude-sonnet-5-5-medium", "claude", "sess-high-ctx", json.dumps({"authorization": SENTINEL_AUTH_HEADER}), 200, 2000, "completed", "{}", 90_000, 4_000, 100_000, 2_000),
        ("r2", t_now - 5_000, t_now - 4_000, "gemini", "model", "generateContent", "gemini-4-neon-high", "gemini-4-neon-high", "acct-1", "gemini-4-neon-high", "gemini", "sess-gem", json.dumps({"x-api-key": SENTINEL_AUTH_HEADER}), 200, 1000, "completed", "{}", 500_000, 10_000, 250_000, 5_000),
        ("r-ipc", t_now - 2_000, t_now - 1_900, "ipc", "ipc", "ipc", None, None, None, None, None, None, "{}", 200, 12, "completed", "{}", 0, 0, 0, 0),
        ("r-old", old_ms, old_ms + 500, "gemini", "model", "generateContent", "gemini-4-neon-high", "gemini-4-neon-high", "acct-1", "gemini-4-neon-high", "gemini", "sess-old", "{}", 200, 500, "completed", "{}", 123_456, 1_000, 0, 0),
    ]
    conn.executemany("INSERT INTO request_logs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()


def test_accounts_security_and_masking(tmp_path: Path) -> None:
    assert "token_json" not in SAFE_ACCOUNTS_SELECT
    assert "device_profile_json" not in SAFE_ACCOUNTS_SELECT

    db = tmp_path / "cloud_accounts.db"
    _create_accounts_db(db, quota_pct=12.0, bucket_frac=0.14)
    rep = read_accounts_report(db, mask_email=True)

    assert rep.account_count == 1
    assert rep.lowest_quota_pct == 12.0
    assert rep.accounts[0].email == "a***v@example.com"
    assert mask_email_address("ab@x.uz") == "a***@x.uz"
    assert SENTINEL_OAUTH_SECRET not in json.dumps(rep.to_dict())


def test_usage_separates_ipc_and_blocks_headers(tmp_path: Path) -> None:
    assert "request_headers" not in SAFE_REQUEST_LOGS_SELECT
    assert "response_headers" not in SAFE_REQUEST_LOGS_SELECT

    audit_db = tmp_path / "proxy-state" / "request-audit.db"
    now_ms = int(time.time() * 1000)
    _create_audit_db(audit_db, now_ms=now_ms)

    rep_default = read_usage_report(
        audit_db,
        window="24h",
        model_context_limits={"claude-sonnet-5-5-medium": 200_000, "gemini-4-neon-high": 1_000_000},
        now_ms=now_ms,
    )
    assert rep_default.total_requests == 2
    assert rep_default.model_requests == 2
    assert rep_default.ipc_requests == 1
    assert rep_default.total_tokens == 961_000
    assert rep_default.peak_context_pct == 95.0
    assert SENTINEL_AUTH_HEADER not in json.dumps(rep_default.to_dict())

    rep_with_ipc = read_usage_report(audit_db, window="24h", include_ipc=True, now_ms=now_ms)
    assert rep_with_ipc.total_requests == 3


def test_cost_alerts_and_cooldown(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AM_TOOL_DISABLE_TOAST", "1")
    acc_db = tmp_path / "cloud_accounts.db"
    audit_db = tmp_path / "proxy-state" / "request-audit.db"
    now_ms = int(time.time() * 1000)
    _create_accounts_db(acc_db, quota_pct=4.0, bucket_frac=0.14)
    _create_audit_db(audit_db, now_ms=now_ms)

    cfg = load_config(data_dir=tmp_path, state_dir=tmp_path / "state")
    acct_rep = read_accounts_report(acc_db)
    usage_rep = read_usage_report(audit_db, window="24h", model_context_limits=acct_rep.model_context_limits, now_ms=now_ms)
    cost_rep = calculate_cost_report(usage_rep, cfg.pricing)
    assert cost_rep.total_usd > 0.5

    found = evaluate_alerts(acct_rep, usage_rep, cost_rep, AlertThresholds(max_daily_cost_usd=0.5))
    assert {"quota", "context", "cost"}.issubset({a.category for a in found})

    fresh = filter_alerts_by_cooldown(found, cfg.alert_state_path, cooldown_seconds=900, now_epoch=1000.0)
    assert len(fresh) == len(found)
    assert filter_alerts_by_cooldown(found, cfg.alert_state_path, cooldown_seconds=900, now_epoch=1200.0) == []
    reset_alert_cooldown(cfg.alert_state_path)
    assert len(filter_alerts_by_cooldown(found, cfg.alert_state_path, cooldown_seconds=900, now_epoch=1201.0)) == len(found)


def test_settings_hook_and_wakeup_temp(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AM_TOOL_DISABLE_TOAST", "1")
    cfg = load_config(data_dir=tmp_path / "data", state_dir=tmp_path / "state")
    set_config_value(cfg, "thresholds.min_quota_warn_pct", "15")
    assert load_config(state_dir=tmp_path / "state").thresholds.min_quota_warn_pct == 15.0
    assert reset_config(tmp_path / "state").thresholds.min_quota_warn_pct == 20.0

    bar, saved = collect_hook(
        json.dumps({"model": {"display_name": "Gemini 4 Neon"}, "context_window": {"used_percentage": 7.5}, "quota": {"g": {"remaining_fraction": 0.5}}, "cost": {"total_usd": 0.2}}),
        cfg,
        notify=False,
    )
    assert "Gemini 4 Neon" in bar and "ctx 7.5%" in bar and "$0.200" in bar
    assert saved["context_window"]["used_percentage"] == 7.5

    sfile = tmp_path / "agy" / "settings.json"
    sfile.parent.mkdir(parents=True, exist_ok=True)
    sfile.write_text(json.dumps({"verbosity": "high"}), encoding="utf-8")
    assert install_hook(settings_path=sfile)["ok"] is True
    assert "am_tool.cli" in json.loads(sfile.read_text(encoding="utf-8"))["statusLine"]["command"]
    assert uninstall_hook(settings_path=sfile)["removed"] is True
    assert json.loads(sfile.read_text(encoding="utf-8"))["verbosity"] == "high"

    startup = tmp_path / "Startup"
    assert install_wakeup(cfg, mode="popup", startup_dir=startup)["installed"] is True
    assert get_wakeup_status(startup_dir=startup)["uses_am_tool"] is True
    assert uninstall_wakeup(startup_dir=startup)["removed"] is True


def test_switcher_ranking_weekly_disqualification_and_cooldown(tmp_path: Path, monkeypatch) -> None:
    from am_tool.switcher import execute_switch, plan_auto_switch, rank_candidates, read_switch_history

    monkeypatch.setenv("AM_TOOL_DISABLE_TOAST", "1")
    db = tmp_path / "cloud_accounts.db"
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE accounts (
            id TEXT PRIMARY KEY, provider TEXT NOT NULL, email TEXT NOT NULL, name TEXT,
            token_json TEXT NOT NULL, quota_json TEXT, health_json TEXT,
            device_profile_json TEXT, device_history_json TEXT,
            created_at INTEGER NOT NULL, last_used INTEGER NOT NULL,
            status TEXT DEFAULT 'active', status_reason TEXT,
            is_active INTEGER DEFAULT 0, proxy_priority INTEGER NOT NULL DEFAULT 50,
            proxy_enabled INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    now_ms = int(time.time() * 1000)

    def _q(tier: str, h5: float, wk: float) -> str:
        return json.dumps({
            "subscription_tier": tier,
            "quota_groups": [{"display_name": "Pool", "buckets": [
                {"bucket_id": "gemini-5h", "window": "5h", "remaining_fraction": h5, "reset_time": "2026-11-27T08:00:00Z"},
                {"bucket_id": "gemini-weekly", "window": "weekly", "remaining_fraction": wk, "reset_time": "2026-12-03T08:00:00Z"},
            ]}],
            "models": {"gemini-4-neon-high": {"percentage": int(h5 * 100), "max_tokens": 1_000_000, "max_output_tokens": 65536}},
        })

    rows = [
        ("a-cur", "google", "cur@example.com", "Cur", "{}", _q("pro", 0.08, 0.70), None, None, None, now_ms, now_ms, "active", None, 1, 10, 1),
        ("a-wklow", "google", "wklow@example.com", "WkLow", "{}", _q("ultra", 0.95, 0.04), None, None, None, now_ms, now_ms, "active", None, 0, 10, 1),
        ("a-best", "google", "best@example.com", "Best", "{}", _q("pro", 0.90, 0.80), None, None, None, now_ms, now_ms, "active", None, 0, 10, 1),
    ]
    conn.executemany("INSERT INTO accounts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()

    cfg = load_config(data_dir=tmp_path, state_dir=tmp_path / "state")
    set_config_value(cfg, "auto_switch.enabled", "true")
    set_config_value(cfg, "auto_switch.target", "agy")
    set_config_value(cfg, "auto_switch.family", "gemini")
    set_config_value(cfg, "auto_switch.trigger_quota_pct", "15")
    reloaded = load_config(data_dir=tmp_path, state_dir=tmp_path / "state")
    assert reloaded.auto_switch.enabled is True
    assert reloaded.auto_switch.family == "gemini"

    rep = read_accounts_report(db)
    ranked = rank_candidates(rep, family="gemini")
    assert ranked[0].account_id == "a-best"
    wklow = next(c for c in ranked if c.account_id == "a-wklow")
    assert wklow.eligible is False
    assert "weekly_exhausted" in (wklow.disqualify_reason or "")

    dec = plan_auto_switch(rep, reloaded.auto_switch, now_epoch=5000.0, last_switch_epoch=0.0)
    assert dec.should_switch is True
    assert dec.candidate_account_id == "a-best"

    cool_dec = plan_auto_switch(rep, reloaded.auto_switch, now_epoch=5100.0, last_switch_epoch=5000.0)
    assert cool_dec.should_switch is False
    assert "cooldown_active" in cool_dec.reason

    dry = execute_switch(reloaded, dry_run=True)
    assert dry["ok"] is True and dry["dry_run"] is True and dry["would_switch_to"] == "a-best"

    monkeypatch.setattr(
        "am_tool.switcher.switch_account",
        lambda *a, **kw: {"ok": False, "reason": "desktop_owns_profile", "desktop_pid": 27808, "hint": "Close desktop GUI"},
    )
    blocked = execute_switch(reloaded, force=True, notify=True)
    assert blocked["ok"] is False
    assert blocked["bridge"]["reason"] == "desktop_owns_profile"
    hist = read_switch_history(reloaded.switch_history_path)
    assert len(hist) == 1 and hist[0]["reason"] == "desktop_owns_profile"
