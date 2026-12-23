"""Shared user switches for the live automation pipeline.

The live-display GUI writes ``controls.json`` next to ``current.json`` (the
live-display feed directory).  The cross-round runner and the capture CLI read
it, so a toggle takes effect without restarting anything.

* ``auto_predict`` — when a decision screen appears, collect all four panels,
  ask C# for the win-share prediction and publish it to the display.
* ``auto_click`` — after solving, click the recommended 抽牌/停牌 button.
  It is subordinate to ``auto_predict``: with prediction off, clicking is
  always off too.

A missing or unreadable file means the historical default (both on), so the
existing pipeline behaves exactly as before until the user touches a toggle.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

CONTROLS_FILENAME = "controls.json"
CONTROLS_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class AutomationControls:
    auto_predict: bool = True
    auto_click: bool = True

    def normalized(self) -> "AutomationControls":
        """auto_click cannot stay on while auto_predict is off."""
        if not self.auto_predict and self.auto_click:
            return AutomationControls(auto_predict=False, auto_click=False)
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "auto_predict": self.auto_predict,
            "auto_click": self.auto_click,
        }


def controls_path(feed_dir: Path | str | None = None) -> Path:
    """Path of controls.json (defaults to the shared live-display feed dir)."""
    if feed_dir is None:
        from .live_display import display_dir

        feed_dir = display_dir()
    return Path(feed_dir) / CONTROLS_FILENAME


def load_controls(path: Path | str | None = None) -> AutomationControls:
    """Read controls; missing/invalid file falls back to both-on."""
    if path is None:
        path = controls_path()
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return AutomationControls()
    if not isinstance(data, dict):
        return AutomationControls()
    auto_predict = data.get("auto_predict", True)
    auto_click = data.get("auto_click", True)
    if not isinstance(auto_predict, bool) or not isinstance(auto_click, bool):
        return AutomationControls()
    return AutomationControls(auto_predict, auto_click).normalized()


def save_controls(
    controls: AutomationControls, path: Path | str | None = None
) -> bool:
    """Atomically persist the toggles for the runner / capture subprocess."""
    if path is None:
        path = controls_path()
    target = Path(path)
    payload = {
        "schema_version": CONTROLS_SCHEMA_VERSION,
        **controls.normalized().to_dict(),
        "updated_at": datetime.now().astimezone().isoformat(timespec="milliseconds"),
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
        return True
    except OSError:
        return False


def toggle_controls(
    controls: AutomationControls, *, auto_predict: bool | None = None,
    auto_click: bool | None = None,
) -> AutomationControls:
    """Return the new state after one user toggle (with dependency applied)."""
    predict = controls.auto_predict if auto_predict is None else bool(auto_predict)
    click = controls.auto_click if auto_click is None else bool(auto_click)
    if not predict:
        click = False
    return AutomationControls(predict, click).normalized()


__all__ = [
    "AutomationControls",
    "CONTROLS_FILENAME",
    "CONTROLS_SCHEMA_VERSION",
    "controls_path",
    "load_controls",
    "save_controls",
    "toggle_controls",
]
