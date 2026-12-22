"""Unified launcher invariants: GUI title match, hidden-entry scripts, PID checks."""

from __future__ import annotations

import importlib.util
import os
import re
from pathlib import Path

AUTOMATION = Path(__file__).resolve().parents[1]


def _supervisor_module():
    spec = importlib.util.spec_from_file_location(
        "suite_supervisor_under_test", AUTOMATION / "scripts" / "suite_supervisor.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_supervisor_gui_keywords_match_the_real_gui_title() -> None:
    gui_source = (AUTOMATION / "scripts" / "live_display_gui.py").read_text(encoding="utf-8")
    match = re.search(r'APP_TITLE\s*=\s*"([^"]+)"', gui_source)
    assert match is not None
    title = match.group(1)
    supervisor = _supervisor_module()
    assert all(keyword in title for keyword in supervisor._GUI_KEYWORDS), (title, supervisor._GUI_KEYWORDS)


def test_start_all_entry_uses_hidden_pythonw_and_crlf() -> None:
    bat = (AUTOMATION / "start_all.bat").read_bytes()
    assert b"\r\n" in bat
    assert b"\n" not in bat.replace(b"\r\n", b"")
    assert b"pythonw.exe" in bat and b"suite_supervisor.py" in bat
    vbs = (AUTOMATION / "start_all.vbs").read_bytes()
    assert b"\r\n" in vbs
    assert b"suite_supervisor.py" in vbs and b"pythonw.exe" in vbs


def test_supervisor_pid_alive_helper() -> None:
    supervisor = _supervisor_module()
    assert supervisor._pid_alive(os.getpid()) is True
    assert supervisor._pid_alive(0) is False
