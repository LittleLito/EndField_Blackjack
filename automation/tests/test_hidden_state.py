"""Hidden-state tracker tests on real saved observations (no game needed)."""

from __future__ import annotations

import json
from pathlib import Path

from endfield_autotest.collector import _build_observation
from endfield_autotest.hidden_state import RoundTracker
from endfield_autotest.schema import RoundView

RUN_BASE = Path(__file__).resolve().parents[1] / "runs" / "cross-round-20261221-105153"


def _result(index: int) -> dict:
    path = RUN_BASE.parent / f"{RUN_BASE.name}-t{index}" / "tour" / "result.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _view(index: int) -> RoundView:
    return RoundView.from_wire(_result(index)["observation"])


def _observe(tr: RoundTracker, *indices: int) -> RoundView:
    view: RoundView | None = None
    for index in indices:
        result = _result(index)
        view = tr.observe(
            RoundView.from_wire(result["observation"]),
            turn_no=result["board"].get("turn_no"),
            round_no=result["board"].get("round_no"),
        )
    assert view is not None
    return view


def test_tracker_keeps_limit_triggers_and_guard_used_from_real_round() -> None:
    tr = RoundTracker()
    _observe(tr, *range(1, 16))
    after_16 = _observe(tr, 16)
    # Round 5's initial HK (top, 列王) already triggered +3 at the first screen.
    assert after_16.player(2).limit_triggers == 1
    assert [p.limit_triggers for p in after_16.players] == [0, 0, 1, 0]

    # Drawing C2 at t17 does not trigger 列王 again: the hand after the draw
    # is [HK, C2], not all face cards.
    after_17 = _observe(tr, 17)
    assert after_17.player(2).limit_triggers == 1

    # At t25 self draws C10 while holding 命结; the guard is consumed.
    after_24 = _observe(tr, *range(18, 25))
    assert after_24.player(0).guard_used is False
    after_25 = _observe(tr, 25)
    assert after_25.player(0).guard_used is True
    assert after_25.player(0).points == 4  # 命结: excess becomes the current points
    assert after_25.player(0).limit_used is True


def test_limit_used_round_start_tracks_initial_deal_effects() -> None:
    tr = RoundTracker()
    after_1 = _observe(tr, 1)
    assert all(not p.limit_used for p in after_1.players)

    after_2 = _observe(tr, 2)
    assert all(not p.limit_used for p in after_2.players)

    # Round 2's deal triggered 忌惮 (+2) before the first decision screen.
    after_3 = _observe(tr, 3)
    assert all(p.limit_used for p in after_3.players)

    # Round 6: only self's deal triggered 黑色幽默 (+1); the others are already bust.
    after_21 = _observe(tr, 21)
    assert after_21.player(0).limit_used is True
    assert all(not after_21.player(pid).limit_used for pid in (1, 2, 3))


def test_tracker_only_changes_the_three_hidden_fields() -> None:
    tr = RoundTracker()
    for index in range(1, 26):
        raw = _view(index)
        result = _result(index)
        annotated = tr.observe(
            raw,
            turn_no=result["board"].get("turn_no"),
            round_no=result["board"].get("round_no"),
        )
        for before, after in zip(raw.players, annotated.players):
            assert after.pid == before.pid
            assert after.known_deck == before.known_deck
            assert after.hand == before.hand
            assert after.points == before.points
            assert after.limit == before.limit
            assert after.extra == before.extra
            assert after.status == before.status
            assert after.soft_aces == before.soft_aces
            assert annotated.effects == raw.effects


def test_build_observation_carries_tracker_into_wire() -> None:
    tr = RoundTracker()
    for index in range(1, 16):
        result = _result(index)
        tr.observe(
            RoundView.from_wire(result["observation"]),
            turn_no=result["board"].get("turn_no"),
            round_no=result["board"].get("round_no"),
        )

    result = _result(16)
    wire = _build_observation(result, tr)
    assert wire is not None
    view = RoundView.from_wire(wire)
    assert [p.limit_triggers for p in view.players] == [0, 0, 1, 0]
    assert wire["meta"]["hidden_state"]["counters"]["2"]["limit_triggers"] == 1
    assert wire["meta"]["hidden_tracker_ephemeral"] is False


def test_tracker_warns_when_started_mid_round() -> None:
    result = _result(17)  # round 5 turn 2: past turn 1
    tr = RoundTracker()
    view = tr.observe(
        RoundView.from_wire(result["observation"]),
        turn_no=result["board"].get("turn_no"),
    )
    assert tr.snapshot()["started_mid_round"] is True
    assert tr.warnings
    assert view.player(0).guard_used is False  # cannot be known from a cold start


def test_tracker_export_state_keeps_continuity_across_processes(tmp_path) -> None:
    """Client-driven cross-round runs a fresh subprocess per decision."""
    from pathlib import Path

    from endfield_autotest.collector import (
        load_persistent_tracker,
        persistent_tracker_path,
        save_persistent_tracker,
    )

    path = persistent_tracker_path(
        "cross-round-20261221-122854-t6", tmp_path
    )
    assert path == Path(tmp_path) / "cross-round-20261221-122854-loop" / "hidden_tracker.json"
    assert persistent_tracker_path("fast-tour-20261221-101010-abcd", tmp_path) is None

    tr = RoundTracker()
    for index in range(1, 16):
        result = _result(index)
        tr.observe(
            RoundView.from_wire(result["observation"]),
            turn_no=result["board"].get("turn_no"),
            round_no=result["board"].get("round_no"),
        )
    save_persistent_tracker(path, tr)

    fresh = load_persistent_tracker(path)
    assert fresh.snapshot() == tr.snapshot()
    assert fresh.last_view is not None

    result = _result(16)
    view = fresh.observe(
        RoundView.from_wire(result["observation"]),
        turn_no=result["board"].get("turn_no"),
        round_no=result["board"].get("round_no"),
    )
    assert [p.limit_triggers for p in view.players] == [0, 0, 1, 0]
    assert fresh.snapshot()["started_mid_round"] is False


def test_cross_round_122854_counts_stay_continuous_for_king_triggers(tmp_path) -> None:
    """122854 round 5: 列王 triggers at t9 (initial JS) and t10 (drew KH) => 2."""
    from endfield_autotest.collector import _build_observation, persistent_tracker_path

    base = Path(__file__).resolve().parents[1] / "runs"
    tracker = None
    path = persistent_tracker_path("cross-round-20261221-122854-t10", tmp_path)
    for turn in (9, 10):
        result = json.loads(
            (base / f"cross-round-20261221-122854-t{turn}" / "tour" / "result.json")
            .read_text(encoding="utf-8")
        )
        from endfield_autotest.collector import load_persistent_tracker, save_persistent_tracker

        tracker = load_persistent_tracker(path)
        wire = _build_observation(result, tracker)
        save_persistent_tracker(path, tracker)
        assert wire is not None
    view = RoundView.from_wire(wire)
    # t9: limit 24 = 21 + 3 (列王 on the initial JS); t10: limit 27 (+3 again on KH).
    assert view.player(0).limit_triggers == 2
    assert wire["meta"]["hidden_tracker_ephemeral"] is False
