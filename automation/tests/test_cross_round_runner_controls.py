"""Cross-round runner obeys the GUI-owned automation toggles."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

from endfield_autotest.controls import AutomationControls, controls_path, save_controls

AUTOMATION = Path(__file__).resolve().parents[1]


class _FakeSession:
    def __init__(self) -> None:
        self.controller = object()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def capture(self):
        return object()


class _States:
    def __init__(self, states: list[str]):
        self.states = list(states)
        self.calls = 0

    def __call__(self, ocr, image):
        self.calls += 1
        if not self.states:
            return "match_end"
        state = self.states[0]
        if len(self.states) > 1:
            self.states.pop(0)
        return state


def _runner_module():
    spec = importlib.util.spec_from_file_location(
        "cross_round_runner_under_test", AUTOMATION / "scripts" / "cross_round_runner.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _args(tmp_path: Path, name: str) -> SimpleNamespace:
    return SimpleNamespace(
        run_id=name,
        runs_root=str(tmp_path),
        stop_file=str(tmp_path / "cross-round.stop"),
        lock_file=str(tmp_path / "cross-round.lock"),
        poll=0.2,
        decision_settle=0.0,
        max_minutes=0.0,
        config=None,
        hwnd=0,
        method="",
        input_method="",
        players="",
        wait_new_decision=False,
    )


def _prepare(monkeypatch, runner, sequence):
    monkeypatch.setattr(runner, "Win32Session", lambda **kwargs: _FakeSession())
    monkeypatch.setattr(runner, "MaaOcr", lambda controller: object())
    monkeypatch.setattr(runner.cr, "detect_ui_state", sequence)
    monkeypatch.setattr(runner, "_bridge_ready", lambda: True)
    monkeypatch.setattr(runner.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(runner, "publish_progress", lambda *a, **k: True)
    monkeypatch.setattr(runner, "publish_waiting", lambda *a, **k: True)


def test_runner_does_not_call_bridge_while_auto_predict_is_off(tmp_path, monkeypatch) -> None:
    save_controls(AutomationControls(False, False), controls_path(tmp_path / "live-display"))
    runner = _runner_module()
    sequence = _States(["decision", "decision", "match_end"])
    _prepare(monkeypatch, runner, sequence)
    called: list[object] = []
    monkeypatch.setattr(runner, "_run_bridge_decision", lambda *a, **k: called.append((a, k)) or 0)

    assert runner.run(_args(tmp_path, "runner-prediction-off")) == 0
    assert called == []
    manifest = json.loads((tmp_path / "runner-prediction-off-loop" / "loop.json").read_text(encoding="utf-8"))
    assert manifest["controls"] == {"auto_predict": False, "auto_click": False}


def test_runner_passes_control_file_and_leaves_auto_click_to_the_collector(tmp_path, monkeypatch) -> None:
    save_controls(AutomationControls(True, False), controls_path(tmp_path / "live-display"))
    runner = _runner_module()
    sequence = _States(["decision", "decision"])
    _prepare(monkeypatch, runner, sequence)
    called: list[tuple[str, str]] = []

    def fake_bridge(args, run_id, control_file=None):
        called.append((run_id, str(control_file)))
        Path(args.stop_file).write_text("stop", encoding="ascii")
        return 0

    monkeypatch.setattr(runner, "_run_bridge_decision", fake_bridge)
    assert runner.run(_args(tmp_path, "runner-predict-only")) == 0
    assert called == [
        (
            "runner-predict-only-t1",
            str(controls_path(tmp_path / "live-display")),
        )
    ]
    manifest = json.loads((tmp_path / "runner-predict-only-loop" / "loop.json").read_text(encoding="utf-8"))
    assert manifest["controls"] == {"auto_predict": True, "auto_click": False}
