"""Eliminated (已淘汰/bust) players have no sidebar points; still build a valid view."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from endfield_autotest.collector import _build_observation

AUTOMATION = Path(__file__).resolve().parents[1]
RUNS = AUTOMATION / "runs"


@pytest.mark.parametrize("turn", [18, 19])
def test_eliminated_players_without_sidebar_points_still_build_observation(turn: int) -> None:
    path = RUNS / f"cross-round-20261220-223221-037f-t{turn}" / "tour" / "result.json"
    if not path.is_file():
        pytest.skip("saved eliminated-player run not present")
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result.get("observation") is None  # old build rejected points=None
    obs = _build_observation(result)
    assert obs is not None
    by_pid = {state["pid"]: state for state in obs["view"]}
    assert by_pid[2]["status"] == "bust" and by_pid[3]["status"] == "bust"
    assert by_pid[2]["points"] == 0 and by_pid[3]["points"] == 0
    assert len(by_pid[0]["hand"]) == 1 and len(by_pid[1]["hand"]) == 1


def test_dash_points_with_empty_hand_treats_as_zero() -> None:
    """124337-t11: active right player showed 当前点数 "-" with 0/15 hand cards."""
    path = RUNS / "cross-round-20261221-124337-t11" / "tour" / "result.json"
    if not path.is_file():
        pytest.skip("saved frame not present")
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result.get("observation") is None  # old build rejected points=None
    obs = _build_observation(result)
    assert obs is not None
    by_pid = {state["pid"]: state for state in obs["view"]}
    assert by_pid[3]["status"] == "active"
    assert by_pid[3]["points"] == 0 and by_pid[3]["extra"] == 1 and by_pid[3]["limit"] == 18
    assert by_pid[3]["hand"] == []
    assert by_pid[3]["deck_count"] == 14


def test_unknown_deck_slots_stay_in_deck_count() -> None:
    """Unreadable slots are dropped from known_deck but remain unknown deck cards."""
    path = RUNS / "cross-round-20261221-122854-t9" / "tour" / "result.json"
    if not path.is_file():
        pytest.skip("saved frame not present")
    result = json.loads(path.read_text(encoding="utf-8"))
    obs = _build_observation(result)
    assert obs is not None
    by_pid = {state["pid"]: state for state in obs["view"]}
    # left: 总计 13, hand 1, 11 readable + 1 unreadable slot -> deck_count 12
    assert len(by_pid[1]["known_deck"]) == 11
    assert by_pid[1]["deck_count"] == 12
    # right: 总计 13, hand 1, 11 readable + 1 unreadable slot -> deck_count 12
    assert len(by_pid[3]["known_deck"]) == 11
    assert by_pid[3]["deck_count"] == 12


def test_unready_deck_page_rejects_the_observation() -> None:
    """122854-t1 top deck page never opened; its OCR was the hand page."""
    path = RUNS / "cross-round-20261221-122854-t1" / "tour" / "result.json"
    if not path.is_file():
        pytest.skip("saved frame not present")
    result = json.loads(path.read_text(encoding="utf-8"))
    assert result["players"]["top"]["deck"]["total"] == 2  # parsed from the hand page
    result = json.loads(json.dumps(result))
    result["players"]["top"]["deck_ready"] = False
    assert _build_observation(result) is None
