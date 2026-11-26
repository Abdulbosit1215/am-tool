"""Atomic/locked JSON persistence helpers and snapshot exports."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def locked_save_json(path: str | Path, data: Any, **dump_kwargs: Any) -> None:
    """Atomically write JSON with exclusive file locking where supported."""
    target = str(path)
    parent = os.path.dirname(os.path.abspath(target))
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        handle = open(target, "r+", encoding="utf-8")
    except FileNotFoundError:
        handle = open(target, "w", encoding="utf-8")
    with handle as f:
        locked = False
        lock_mode = "none"
        try:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            locked = True
            lock_mode = "fcntl"
        except (ImportError, OSError):
            try:
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                locked = True
                lock_mode = "msvcrt"
            except (ImportError, OSError):
                pass
        try:
            f.seek(0)
            f.truncate()
            json.dump(data, f, **dump_kwargs)
            f.flush()
        finally:
            if locked:
                if lock_mode == "fcntl":
                    import fcntl

                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                elif lock_mode == "msvcrt":
                    import msvcrt

                    try:
                        f.seek(0)
                        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass


def save_snapshot(snapshots_dir: Path, payload: dict[str, Any], label: str | None = None) -> Path:
    """Write a timestamped JSON telemetry snapshot."""
    snapshots_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe_label = "".join(c if c.isalnum() or c in "-_" else "_" for c in label) if label else ""
    filename = f"snapshot_{stamp}_{safe_label}.json" if safe_label else f"snapshot_{stamp}.json"
    out_path = snapshots_dir / filename
    locked_save_json(out_path, payload, indent=2)
    return out_path


def list_snapshots(snapshots_dir: Path) -> list[dict[str, Any]]:
    """List exported JSON snapshots newest-first."""
    if not snapshots_dir.exists():
        return []
    items: list[dict[str, Any]] = []
    for p in sorted(snapshots_dir.glob("snapshot_*.json"), reverse=True):
        stat = p.stat()
        items.append(
            {
                "name": p.name,
                "path": str(p),
                "size_bytes": stat.st_size,
                "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            }
        )
    return items
