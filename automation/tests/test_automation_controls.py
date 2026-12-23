"""Shared GUI/runner automation toggles (auto prediction + auto click)."""

from __future__ import annotations

import json
import importlib
from types import SimpleNamespace

from endfield_autotest import collector
from endfield_autotest.controls import (
    AutomationControls,
    controls_path,
    load_controls,
    save_controls,
    toggle_controls,
)


def test_missing_controls_file_means_legacy_both_on(tmp_path) -> None:
    path = controls_path(tmp_path)
    assert path == tmp_path / "controls.json"
    assert load_controls(path) == AutomationControls(True, True)


def test_save_load_roundtrip_and_click_dependency_is_normalized(tmp_path) -> None:
    path = tmp_path / "controls.json"
    assert save_controls(AutomationControls(True, True), path)
    assert load_controls(path) == AutomationControls(True, True)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["auto_predict"] is True and data["auto_click"] is True

    assert save_controls(AutomationControls(False, True), path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["auto_predict"] is False and data["auto_click"] is False
    assert load_controls(path) == AutomationControls(False, False)


def test_toggle_controls_enforces_prediction_dependency() -> None:
    state = toggle_controls(AutomationControls(), auto_predict=False)
    assert state == AutomationControls(False, False)

    # Turning prediction back on does not silently re-enable auto click.
    state = toggle_controls(state, auto_predict=True)
    assert state == AutomationControls(True, False)

    state = toggle_controls(state, auto_click=True)
    assert state == AutomationControls(True, True)

    # Trying to enable click while prediction is off is refused.
    assert toggle_controls(AutomationControls(False, False), auto_click=True) == AutomationControls(
        False, False
    )
    assert toggle_controls(AutomationControls(True, True), auto_predict=False) == AutomationControls(
        False, False
    )


def test_auto_click_requested_reads_live_controls_and_no_click_override(tmp_path) -> None:
    path = tmp_path / "controls.json"
    args = SimpleNamespace(control_file=str(path), no_auto_click=False)

    assert collector._auto_click_requested(args) is True
    save_controls(AutomationControls(True, False), path)
    assert collector._auto_click_requested(args) is False
    save_controls(AutomationControls(False, False), path)
    assert collector._auto_click_requested(args) is False
    save_controls(AutomationControls(True, True), path)
    assert collector._auto_click_requested(SimpleNamespace(control_file=str(path), no_auto_click=True)) is False


def test_prediction_only_result_is_decision_not_error(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(
        collector, "publish_result", lambda result, phase, **kw: calls.append((phase, kw))
    )
    collector._publish_auto_result({"run_id": "x", "auto": {"click_skipped_reason": "auto_click_off"}})
    assert calls[-1][0] == "decision"
    assert "仅显示胜率预测" in calls[-1][1]["note"]

    collector._publish_auto_result({"run_id": "x", "auto": {"error": "boom"}})
    assert calls[-1][0] == "error"
    collector._publish_auto_result({"run_id": "x", "auto": {"clicked": [1, 2]}})
    assert calls[-1][0] == "clicked"


def test_capture_cli_accepts_toggle_flags(monkeypatch) -> None:
    cli = importlib.import_module("endfield_autotest.__main__")
    from endfield_autotest import live

    seen = {}

    def fake_capture(args):
        seen["args"] = args
        return 0

    monkeypatch.setattr(live, "capture_command", fake_capture)
    assert cli.main([
        "capture", "--collect-info", "--auto-decide",
        "--no-auto-click", "--control-file", "custom-controls.json",
    ]) == 0
    assert seen["args"].no_auto_click is True
    assert seen["args"].control_file == "custom-controls.json"
