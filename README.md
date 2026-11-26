# AM-TOOL — Antigravity Manager Command Center

Standalone Python CLI & interactive Menu TUI for monitoring **Antigravity Manager** (`Draculabo/AntigravityManager`) and the official **Antigravity CLI (`agy`)**.

## Features
- **Interactive Menu TUI (`am-tool`)**: Arrow-key / number-hotkey menu with live KPI header (`APPS`, `CORE`, `MIN QUOTA`, `TOKENS`, `CONTEXT`, `EST. COST`, `ALERTS`), live dashboard, interactive threshold editor, and service controls.
- **Quota & Limits (`am-tool limits`)**: Reads `%USERPROFILE%\.antigravity-agent\cloud_accounts.db` strictly read-only (`mode=ro`, zero secrets touched) for account quota pools, 5h/weekly resets, per-model percentages, AI credits, and `max_tokens`.
- **Tokens & Context Window (`am-tool tokens`, `am-tool ctx`)**: Reads `request-audit.db` strictly read-only (omitting `request_headers`, `response_headers`, and payloads), cleanly separates proxy `model` calls from background `ipc` calls (`--include-ipc`), computes context fill %, and merges live `agy` `statusLine` telemetry.
- **Estimated Spend (`am-tool cost`)**: Configurable per-1M token list-price USD breakdown across Gemini, Claude, and GPT model families.
- **Wake-Up & Low-Quota Alerts (`am-tool wakeup`, `am-tool alerts`, `am-tool hook`)**: Detects when Antigravity opens (`Antigravity.exe`, `Antigravity IDE.exe`, `antigravity-manager.exe`, `agy.exe`), fires cooldown-deduplicated Windows toast notifications, and opens a live monitor console.

- **Auto-Switch & Account Switching (`am-tool switch`)**: Ranks accounts by tier, 5h/weekly quota, and proxy priority, automatically or manually switches targets (`agy`, `classic`, `ide`) via Antigravity Manager's official standalone CLI, and records non-secret switch history.
  - *Note*: If Antigravity Manager Desktop GUI is open, it owns the profile lock (`desktop_owns_profile`). Close the Desktop GUI for standalone core switches, or use the desktop app directly.

## Command Quick Reference
```bash
am-tool                           # Interactive Menu TUI (0-9, S)
am-tool overview                  # Tactical summary dashboard
am-tool live                      # Auto-refreshing live monitor
am-tool limits --models           # Account pools & model limits
am-tool switch candidates         # Quota-ranked switch candidates
am-tool switch auto --dry-run     # Preview automatic switch decision
am-tool switch enable             # Enable auto-switch on wakeup / live watch
am-tool switch now [ACCOUNT]      # Switch immediately to best or named account
am-tool tokens --window 7d        # Token breakdown by model
am-tool ctx                       # Context window fill per session
am-tool cost --window 7d          # Estimated USD spend
am-tool alerts check --notify     # Evaluate thresholds & notify
am-tool wakeup install            # Register Windows login watcher
am-tool hook install              # Wire official `agy` statusLine hook
am-tool core status               # Inspect Manager standalone core service
am-tool settings show             # View JSON config (~/.am-tool/config.json)
am-tool export save               # Save point-in-time JSON snapshot
```
