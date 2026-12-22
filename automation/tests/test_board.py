from __future__ import annotations

import sys
from pathlib import Path

import pytest

from endfield_autotest.board import action_text

AUTOMATION_ROOT = Path(__file__).resolve().parents[1]
DECISION_FRAME = AUTOMATION_ROOT / "runs" / "live-20261219" / "screens" / "028-round3-decision.png"


def test_action_text_mapping() -> None:
    assert action_text("draw") == "抽牌"
    assert action_text("stand") == "停牌"


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_board_recognizer_on_real_decision_frame() -> None:
    if not DECISION_FRAME.is_file():
        pytest.skip("recorded real decision frame is not present")
    from endfield_autotest.board import recognize_board_from_file
    from endfield_autotest.vision import DEFAULT_OCR_MODEL_DIR

    if not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("MaaEnd OCR model directory is not present")
    try:
        snapshot = recognize_board_from_file(str(DECISION_FRAME))
    except Exception as error:  # pragma: no cover - depends on interactive desktop
        pytest.skip(f"MaaFW OCR unavailable: {type(error).__name__}: {error}")
    assert snapshot.width == 1280 and snapshot.height == 720
    assert (snapshot.round_no, snapshot.turn_no) == (3, 1)
    assert snapshot.timer == 11
    assert snapshot.scores == {"top": 10, "left": 10, "right": 3, "self": 2}
    assert snapshot.limits == {"top": 25, "left": 21, "right": 22, "self": 21}
    assert snapshot.bust_percent == 0.0
    assert snapshot.is_decision_screen is True
    assert set(snapshot.buttons) == {"draw", "stand"}
    assert abs(snapshot.buttons["draw"]["x"] - 1122) <= 3
    assert abs(snapshot.buttons["stand"]["x"] - 147) <= 3
    assert abs(snapshot.buttons["draw"]["y"] - 682) <= 3


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_midround_player_status_badges_on_real_frames() -> None:
    """The 3rd decision of round 3 has one busted and one standing opponent."""
    midround = AUTOMATION_ROOT / "runs" / "multi-20261220-b-t3" / "tour" / "board-before.png"
    fresh = AUTOMATION_ROOT / "runs" / "multi-20261220-b-t2" / "tour" / "board-before.png"
    if not midround.is_file() or not fresh.is_file():
        pytest.skip("multi-turn live board frames are not present")
    from endfield_autotest.board import recognize_board_from_file
    from endfield_autotest.vision import DEFAULT_OCR_MODEL_DIR

    if not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("MaaEnd OCR model directory is not present")
    try:
        mid = recognize_board_from_file(str(midround))
        early = recognize_board_from_file(str(fresh))
    except Exception as error:  # pragma: no cover
        pytest.skip(f"MaaFW OCR unavailable: {type(error).__name__}: {error}")
    assert mid.statuses == {"self": "active", "top": "active", "left": "bust", "right": "stand"}
    assert early.statuses == {"self": "active", "top": "active", "left": "active", "right": "active"}
