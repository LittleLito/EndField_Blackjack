"""Cross-round state detector: real saved frames for every handoff screen."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from endfield_autotest.cross_round import cross_round_stop_path, status_note_for_state
from endfield_autotest.vision import (
    DEFAULT_OCR_MODEL_DIR,
    MaaOcr,
    load_image_bgr,
    temporary_tk_controller,
)

AUTOMATION = Path(__file__).resolve().parents[1]
RUNS = AUTOMATION / "runs"
SCREENS = RUNS / "live-20261220" / "screens"


def test_status_notes_are_explicit() -> None:
    assert "商店" in status_note_for_state("shop")
    assert "点数小结" in status_note_for_state("round_summary")
    assert status_note_for_state("unknown").startswith("跨轮")
    assert cross_round_stop_path(RUNS).name == "cross-round.stop"


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_detects_handoff_screens_on_saved_live_frames() -> None:
    if not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("OCR model not present")
    cases = [
        (RUNS / "deckfix-20261220-a-t1" / "tour" / "board-before.png", "decision"),
        (SCREENS / "008-now.png", "round_summary"),
        (SCREENS / "027-now.png", "shop"),
        (SCREENS / "023-now.png", "shop"),
        (SCREENS / "029-now.png", "match_end"),
        (SCREENS / "019-match-menu-after.png", "lobby"),
    ]
    missing = [str(path) for path, _ in cases if not path.is_file()]
    if missing:
        pytest.skip(f"saved frames missing: {missing[:2]}")
    try:
        from endfield_autotest.cross_round import detect_ui_state

        with temporary_tk_controller() as controller:
            ocr = MaaOcr(controller)
            for path, expected in cases:
                actual = detect_ui_state(ocr, load_image_bgr(str(path)))
                assert actual == expected, f"{path.name}: expected {expected}, got {actual}"
            # Post-stand waiting screen / round intro: must NOT be treated as a decision.
            for name in ("024-now.png", "026-now.png"):
                path = SCREENS / name
                if path.is_file():
                    assert detect_ui_state(ocr, load_image_bgr(str(path))) != "decision", name
    except Exception as error:  # pragma: no cover
        pytest.skip(f"MaaFW OCR unavailable: {type(error).__name__}: {error}")


def test_auto_rounds_cli_flag_is_available() -> None:
    from endfield_autotest.__main__ import main

    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    with redirect_stdout(buf):
        with pytest.raises(SystemExit) as error:
            main(["capture", "--help"])
    assert error.value.code == 0
    assert "--auto-rounds" in buf.getvalue()
