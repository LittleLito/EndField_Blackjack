"""Shared real-time feed for the live inspection GUI.

The collector atomically publishes ``current.json`` (last phase snapshot) and
appends finalized decisions to ``history.jsonl`` under
``automation/runs/live-display/`` (or ``ENDFIELD_LIVE_DISPLAY_DIR``).
All publish helpers are best-effort: a display write failure must never break
the 20-second gameplay path.
"""

from __future__ import annotations

import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .storage import DEFAULT_RUNS_ROOT

_SCHEMA_VERSION = 1
_LOCK = threading.Lock()


def display_dir() -> Path:
    override = os.environ.get("ENDFIELD_LIVE_DISPLAY_DIR")
    return Path(override) if override else (DEFAULT_RUNS_ROOT / "live-display")


def current_path() -> Path:
    return display_dir() / "current.json"


def history_path() -> Path:
    return display_dir() / "history.jsonl"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _write_current(snapshot: dict[str, Any]) -> bool:
    try:
        directory = display_dir()
        directory.mkdir(parents=True, exist_ok=True)
        target = current_path()
        tmp = target.with_name(f"current.json.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, target)
        return True
    except Exception as error:  # noqa: BLE001
        print(f"[display] 发布当前状态失败: {type(error).__name__}: {error}")
        return False


def _append_history(snapshot: dict[str, Any]) -> None:
    try:
        directory = display_dir()
        directory.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            with history_path().open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(snapshot, ensure_ascii=False) + "\n")
    except Exception as error:  # noqa: BLE001
        print(f"[display] 写入历史失败: {type(error).__name__}: {error}")


def publish_waiting(
    run_id: str = "",
    *,
    note: str = "等待决策界面",
    iteration: int | None = None,
    total_iterations: int | None = None,
) -> bool:
    return _write_current(
        {
            "schema_version": _SCHEMA_VERSION,
            "phase": "waiting",
            "updated_at": _now(),
            "run_id": run_id,
            "note": note,
            "iteration": iteration,
            "total_iterations": total_iterations,
            "result": None,
        }
    )


def publish_progress(
    run_id: str,
    phase: str = "collecting",
    *,
    note: str = "正在采集 4 名玩家信息",
    result: dict[str, Any] | None = None,
) -> bool:
    return _write_current(
        {
            "schema_version": _SCHEMA_VERSION,
            "phase": phase,
            "updated_at": _now(),
            "run_id": run_id,
            "note": note,
            "result": result,
        }
    )


def publish_result(
    result: dict[str, Any],
    phase: str,
    *,
    note: str = "",
    history: bool = False,
) -> bool:
    snapshot = {
        "schema_version": _SCHEMA_VERSION,
        "phase": phase,
        "updated_at": _now(),
        "run_id": result.get("run_id", ""),
        "note": note,
        "result": result,
    }
    ok = _write_current(snapshot)
    if history:
        _append_history(snapshot)
    return ok


def publish_error(run_id: str, error: str, *, history: bool = True) -> bool:
    snapshot = {
        "schema_version": _SCHEMA_VERSION,
        "phase": "error",
        "updated_at": _now(),
        "run_id": run_id,
        "note": error,
        "result": None,
    }
    ok = _write_current(snapshot)
    if history:
        _append_history(snapshot)
    return ok


__all__ = [
    "current_path",
    "display_dir",
    "history_path",
    "publish_error",
    "publish_progress",
    "publish_result",
    "publish_waiting",
]
