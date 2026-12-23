"""State-machine test for auto_round_loop without touching the game."""

from __future__ import annotations

import json
import time
import types
from pathlib import Path

from endfield_autotest import cross_round as cr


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


def test_cross_round_continues_after_shop_and_does_not_double_click(tmp_path, monkeypatch) -> None:
    # Screen sequence: decision → (click; old screen still visible) → decision →
    # shop (human) → next-round decision → match end.
    sequence = _States(
        ["decision", "decision", "decision", "shop", "decision", "decision", "match_end"]
    )
    collect_calls: list[str] = []
    published: list[tuple[str, str]] = []

    monkeypatch.setattr(cr, "Win32Session", lambda **kwargs: _FakeSession())
    monkeypatch.setattr(cr, "MaaOcr", lambda controller: object())
    monkeypatch.setattr(cr, "detect_ui_state", sequence)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)

    def fake_publish_progress(run_id, phase, *, note="", result=None):
        published.append((str(run_id), str(note)))
        return True

    def fake_publish_waiting(run_id="", **kwargs):
        published.append((str(run_id), str(kwargs.get("note", ""))))
        return True

    monkeypatch.setattr(cr, "publish_progress", fake_publish_progress)
    monkeypatch.setattr(cr, "publish_waiting", fake_publish_waiting)

    def fake_collect(args):
        run_id = args.run_id
        collect_calls.append(run_id)
        out = tmp_path / run_id / "tour"
        out.mkdir(parents=True, exist_ok=True)
        result = {
            "run_id": run_id,
            "total_s": 6.9,
            "board": {"round_no": 1, "turn_no": len(collect_calls)},
            "auto": {
                "clicked": [1123, 683],
                "solve_at_s": 7.0,
                "click_at_s": 7.1,
                "warnings": [],
                "response": {
                    "action": "draw",
                    "value_if_stand": 0.01,
                    "value_if_draw": 0.2,
                    "elapsed_ms": 80,
                },
            },
        }
        (out / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return 0

    import endfield_autotest.collector as collector

    monkeypatch.setattr(collector, "collect_fast_info", fake_collect)

    args = types.SimpleNamespace(
        run_id="cross-round-unit",
        runs_root=str(tmp_path),
        cross_stop_file=str(tmp_path / "stop.flag"),
        cross_poll=0.0,
        cross_decision_settle=0.0,
        cross_max_minutes=0.0,
        wait_new_decision=False,
        hwnd=0,
        method="",
        input_method="",
        config=None,
    )
    rc = cr.auto_round_loop(args)
    assert rc == 0
    # First decision handled; the still-visible decision screen after the click
    # must NOT trigger another decision; after shop the next-round decision IS handled.
    assert collect_calls == ["cross-round-unit-t1", "cross-round-unit-t2"]
    assert any("商店" in note for _, note in published)
    stop_file = tmp_path / "stop.flag"
    assert not stop_file.exists()  # loop cleans its stop marker
    manifest = json.loads((tmp_path / "cross-round-unit-loop" / "loop.json").read_text(encoding="utf-8"))
    assert manifest["mode"] == "cross_round"
    assert manifest["clicked_decisions"] == 2
    assert manifest["stop_reason"] == "终局结算"
    assert [item["run_id"] for item in manifest["iterations"]] == collect_calls


def test_cross_round_waits_at_shop_without_acting_until_decision(tmp_path, monkeypatch) -> None:
    sequence = _States(["shop", "decision", "decision", "match_end"])
    collect_calls: list[str] = []

    monkeypatch.setattr(cr, "Win32Session", lambda **kwargs: _FakeSession())
    monkeypatch.setattr(cr, "MaaOcr", lambda controller: object())
    monkeypatch.setattr(cr, "detect_ui_state", sequence)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    monkeypatch.setattr(cr, "publish_progress", lambda *a, **k: True)
    monkeypatch.setattr(cr, "publish_waiting", lambda *a, **k: True)

    import endfield_autotest.collector as collector

    def fake_collect(args):
        collect_calls.append(args.run_id)
        out = tmp_path / args.run_id / "tour"
        out.mkdir(parents=True, exist_ok=True)
        (out / "result.json").write_text(
            json.dumps({"run_id": args.run_id, "auto": {"clicked": [1, 2], "response": {"action": "stand"}}}),
            encoding="utf-8",
        )
        return 0

    monkeypatch.setattr(collector, "collect_fast_info", fake_collect)
    args = types.SimpleNamespace(
        run_id="cross-round-shop-start",
        runs_root=str(tmp_path),
        cross_stop_file=str(tmp_path / "stop.flag"),
        cross_poll=0.0,
        cross_decision_settle=0.0,
        cross_max_minutes=0.0,
        wait_new_decision=False,
        hwnd=0,
        method="",
        input_method="",
        config=None,
    )
    assert cr.auto_round_loop(args) == 0
    assert collect_calls == ["cross-round-shop-start-t1"]


def test_auto_round_loop_does_not_collect_when_prediction_is_off(tmp_path, monkeypatch) -> None:
    from endfield_autotest.controls import AutomationControls, controls_path, save_controls

    save_controls(AutomationControls(False, False), controls_path(tmp_path / "live-display"))
    sequence = _States(["decision", "decision", "match_end"])
    collect_calls: list[str] = []
    published: list[str] = []

    monkeypatch.setattr(cr, "Win32Session", lambda **kwargs: _FakeSession())
    monkeypatch.setattr(cr, "MaaOcr", lambda controller: object())
    monkeypatch.setattr(cr, "detect_ui_state", sequence)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        cr, "publish_progress", lambda run_id, phase, *, note="", result=None: published.append(note) or True
    )
    monkeypatch.setattr(cr, "publish_waiting", lambda *a, **k: True)

    import endfield_autotest.collector as collector

    monkeypatch.setattr(collector, "collect_fast_info", lambda args: collect_calls.append(args.run_id) or 0)
    args = types.SimpleNamespace(
        run_id="cross-round-predict-off",
        runs_root=str(tmp_path),
        cross_stop_file=str(tmp_path / "stop.flag"),
        cross_poll=0.0,
        cross_decision_settle=0.0,
        cross_max_minutes=0.0,
        wait_new_decision=False,
        hwnd=0,
        method="",
        input_method="",
        config=None,
    )
    assert cr.auto_round_loop(args) == 0
    assert collect_calls == []
    assert any("自动胜率预测已关闭" in note for note in published)
