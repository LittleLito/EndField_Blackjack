"""Run artifact storage: JSONL event log + screenshots + report files."""

from __future__ import annotations

import json
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .schema import SCHEMA_VERSION

AUTOMATION_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RUNS_ROOT = AUTOMATION_ROOT / "runs"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def new_run_id(prefix: str = "run") -> str:
    return f"{prefix}-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"


@dataclass
class RunStore:
    """Append-only runs/<id>/events.jsonl plus auxiliary files."""

    run_id: str = ""
    root: Path = DEFAULT_RUNS_ROOT
    events_path: Path | None = None

    def __post_init__(self) -> None:
        if not self.run_id:
            self.run_id = new_run_id()
        self.root = Path(self.root)
        self.run_dir = self.root / self.run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.events_path = self.run_dir / "events.jsonl"
        self._lock = threading.Lock()
        self._event_count = 0

    def append(self, kind: str, **payload: Any) -> dict[str, Any]:
        event = {
            "schema_version": SCHEMA_VERSION,
            "kind": kind,
            "ts": now_iso(),
            **payload,
        }
        line = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        with self._lock:
            with self.events_path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
            self._event_count += 1
        return event

    def write_json(self, name: str, data: Any) -> Path:
        path = self.run_dir / name
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def write_text(self, name: str, text: str) -> Path:
        path = self.run_dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def file(self, relative: str) -> Path:
        path = self.run_dir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def finalize(self, report: dict[str, Any], markdown: str) -> tuple[Path, Path]:
        return self.write_json("report.json", report), self.write_text("report.md", markdown)


def read_events(source: str | Path) -> list[dict[str, Any]]:
    """Read events from a run directory or a JSONL file."""
    path = Path(source)
    if path.is_dir():
        path = path / "events.jsonl"
    if not path.is_file():
        raise FileNotFoundError(f"找不到事件文件: {path}")
    events: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError as error:
            raise ValueError(f"{path}:{line_number} 不是合法 JSON: {error}") from error
    return events


def iter_events(source: str | Path) -> Iterator[dict[str, Any]]:
    yield from read_events(source)


def sleep_seconds(seconds: float) -> None:
    time.sleep(max(0.0, seconds))
