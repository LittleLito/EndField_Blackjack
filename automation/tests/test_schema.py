from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from endfield_autotest.schema import (
    BLESSING_NAMES,
    Card,
    DecisionRequest,
    EffectSpec,
    PlayerState,
    RoundView,
    ValidationError,
    Utility,
    canonical_blessing_name,
    initial_beliefs,
    normalize_effects,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def empty_view(points: int = 0) -> RoundView:
    return RoundView(
        tuple(PlayerState(pid, points=points if pid == 0 else 0) for pid in range(4)),
        {pid: () for pid in range(4)},
    )


def test_card_wire_roundtrip_and_human_parsing() -> None:
    card = Card("10", "H", "多彩", 2)
    assert card.to_wire() == [9, 1, 0, 2]
    assert Card.from_wire(card.to_wire()) == card
    assert card.to_compact() == "H10/多彩+2"
    assert Card.from_compact("H10/多彩+2") == card
    assert Card.from_compact("红桃10·多彩+2") == card
    assert Card.from_compact("黑桃A").to_wire() == [0, 0, -1, 0]
    assert Card.from_compact("C7/-1").bonus == -1


def test_blessing_name_aliases_and_suit_validation() -> None:
    assert canonical_blessing_name("变彩") == "“变彩”"
    effect = normalize_effects({0: [{"name": "变彩", "suits": ["红桃"]}]})[0][0]
    assert effect == EffectSpec("“变彩”", ("H",))
    with pytest.raises(ValidationError):
        EffectSpec("“变彩”", ("H", "S"))
    assert "“变彩”" in BLESSING_NAMES


def test_player_state_rejects_inconsistent_observation() -> None:
    with pytest.raises(ValidationError, match="超过牌库总数"):
        PlayerState(0, known_deck=(Card("A", "S"),), deck_count=0)
    with pytest.raises(ValidationError, match="soft_aces"):
        PlayerState(0, hand=(Card("A", "S"),), soft_aces=2)
    with pytest.raises(ValidationError):
        PlayerState(0, status="unknown")


def test_round_view_requires_explicit_effects_for_all_players() -> None:
    players = tuple(PlayerState(pid) for pid in range(4))
    with pytest.raises(ValidationError, match="effects"):
        RoundView(players, {0: ()})
    with pytest.raises(ValidationError, match="4 名玩家"):
        RoundView(players[:3], {0: (), 1: (), 2: ()})


def test_decision_request_wire_accepts_known_deck_and_deck_alias() -> None:
    wire = {
        "view": [
            {
                "pid": pid,
                "known_deck": [Card("A", "H").to_wire()] if pid == 0 else [],
                "deck_count": 10,
                "hand": [],
                "points": 0,
                "limit": 21,
                "extra": 0,
                "status": "active",
                "soft_aces": 0,
                "guard_used": False,
                "limit_used": False,
                "limit_triggers": 0,
            }
            for pid in range(4)
        ],
        "effects": {"0": [], "1": [], "2": [], "3": []},
    }
    view = RoundView.from_wire(wire)
    assert view.player(0).unknown_count == 9
    assert view.player(1).deck_count == 10
    request = DecisionRequest(view=view, request_id="x", utility=Utility())
    restored = RoundView.from_wire(request.to_wire())
    assert restored == view


def test_evaluator_averages_round_results(tmp_path) -> None:
    from endfield_autotest.evaluator import evaluate_events, render_markdown

    events = [
        {"kind": "decision", "arm": "model", "game_id": "g0", "round_no": 1, "turn_no": 1,
         "is_initial": True, "chosen_action": "draw",
         "request": {"mode": "equilibrium"},
         "response": {"action": "draw", "value": 0.5, "value_if_draw": 0.5, "value_if_stand": 0.3, "elapsed_ms": 10, "converged": True}},
        {"kind": "round_result", "arm": "model", "game_id": "g0", "round_no": 1,
         "win_share": 1.0, "stats": {"busted": False, "score": 21, "draws": 2}},
    ]
    report = evaluate_events(events)
    assert report["decisions"] == 1
    assert report["arms"]["model"]["win_share_mean"] == pytest.approx(1.0)
    assert report["calibration"]["brier"] == pytest.approx(0.25)
    assert "model" in render_markdown(report)


def test_evaluator_independent_ab_comparison_and_baseline_calibration_exclusion() -> None:
    from endfield_autotest.evaluator import evaluate_events, render_markdown

    events = []
    for arm, game, share in (("model", "m0", 1.0), ("model", "m1", 0.0), ("baseline", "b0", 0.0), ("baseline", "b1", 0.0)):
        events.append(
            {
                "kind": "decision", "arm": arm, "game_id": game, "round_no": 1, "turn_no": 1,
                "is_initial": True, "chosen_action": "draw",
                "request": {"mode": "baseline" if arm == "baseline" else "equilibrium"},
                "response": {"action": "draw", "mode": "baseline" if arm == "baseline" else "equilibrium",
                             "value": 0.0 if arm == "baseline" else 0.4,
                             "value_if_draw": 0.4, "value_if_stand": 0.2, "elapsed_ms": 5},
            }
        )
        events.append(
            {"kind": "round_result", "arm": arm, "game_id": game, "round_no": 1,
             "win_share": share, "stats": {"busted": False, "score": 20, "draws": 2}}
        )
    report = evaluate_events(events)
    assert report["calibration"]["n"] == 2  # baseline forecasts are not calibration samples
    assert report["paired_comparisons"] == []
    assert report["independent_comparisons"][0]["games_a"] == 2
    assert report["independent_comparisons"][0]["games_b"] == 2
    assert report["independent_comparisons"][0]["mean_difference"] == pytest.approx(0.5)
    assert "独立样本比较" in render_markdown(report)
