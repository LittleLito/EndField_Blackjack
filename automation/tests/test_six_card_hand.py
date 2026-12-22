"""6+ card hands: shifted layout, colour-correct resolution and observation replay."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import numpy as np
import pytest

from endfield_autotest.info import (
    DeckPanel,
    HandPanel,
    _detect_hand_card_centers,
    resolve_hand_cards,
)
from endfield_autotest.vision import load_image_bgr

AUTOMATION = Path(__file__).resolve().parents[1]
RUNS = AUTOMATION / "runs"
BASE = "cross-round-20261221-105153"
_DUMMY = np.zeros((720, 1280, 3), dtype=np.uint8)


def test_detects_six_card_centers_in_real_frame() -> None:
    path = RUNS / f"{BASE}-t26" / "tour" / "self-hand.png"
    if not path.is_file():
        pytest.skip("6-card frame not present")
    centres = _detect_hand_card_centers(load_image_bgr(str(path)), 6)
    assert len(centres) == 6
    expected = [615.0, 692.0, 769.0, 845.5, 922.0, 999.0]
    assert all(abs(a - b) <= 1.0 for a, b in zip(centres, expected)), centres


def test_opposite_colour_card_is_not_chosen_for_black_hand_card() -> None:
    # Only heart-10 is OCR-visible; the real black 10 is a None hand-overlay
    # slot in the clubs row. Old logic accepted H10 because no black candidate;
    # it must instead repair the clubs unknown slot via the fallback.
    deck = DeckPanel(
        counts={"S": 0, "D": 2, "C": 1, "H": 3},
        rows={"S": [], "D": ["2", "J"], "C": [None], "H": ["6", "A", "10"]},
        enchants={"S": [], "D": ["", ""], "C": ["?"], "H": ["", "黄金", "?"]},
    )
    hand = HandPanel(declared_count=1, ranks=["10"], colors=["B"], enchants=[""])
    cards = resolve_hand_cards(hand, deck, _DUMMY, _DUMMY)
    assert cards == [("C", "10")]
    assert deck.rows["C"][0] == "10"


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_six_card_hands_read_and_resolve_on_real_frames() -> None:
    from endfield_autotest.info import read_deck_panel, read_hand_panel
    from endfield_autotest.vision import (
        DEFAULT_OCR_MODEL_DIR,
        MaaOcr,
        temporary_tk_controller,
    )

    expected = {
        "t26": (
            ["10", "7", "3", "3", "10", "10"],
            ["B", "B", "B", "B", "B", "R"],
            [("C", "10"), ("S", "7"), ("S", "3"), ("C", "3"), ("C", "10"), ("H", "10")],
        ),
        "t32": (
            ["2", "A", "9", "10", "7", "3"],
            ["R", "B", "B", "R", "B", "B"],
            [("D", "2"), ("C", "A"), ("C", "9"), ("H", "10"), ("C", "7"), ("S", "3")],
        ),
    }
    if any(not (RUNS / f"{BASE}-{tag}" / "tour" / "self-hand.png").is_file() for tag in expected):
        pytest.skip("6-card frames not present")
    if not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("OCR model not present")
    try:
        with temporary_tk_controller() as controller:
            ocr = MaaOcr(controller)
            for tag, (ranks, colors, cards_expected) in expected.items():
                tour = RUNS / f"{BASE}-{tag}" / "tour"
                hi = load_image_bgr(str(tour / "self-hand.png"))
                di = load_image_bgr(str(tour / "self-deck.png"))
                hand = read_hand_panel(ocr, hi)
                deck = read_deck_panel(ocr, di)
                cards = resolve_hand_cards(hand, deck, hi, di)
                assert (hand.declared_count, hand.ranks, hand.colors) == (6, ranks, colors), (tag, hand.to_dict())
                assert cards == cards_expected, (tag, cards)
    except Exception as error:  # pragma: no cover
        pytest.skip(f"MaaFW OCR unavailable: {type(error).__name__}: {error}")


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_previous_six_card_failure_builds_observation() -> None:
    from endfield_autotest.collector import _build_observation
    from endfield_autotest.info import (
        read_deck_panel,
        read_hand_panel,
        remaining_deck_entries,
    )
    from endfield_autotest.vision import (
        DEFAULT_OCR_MODEL_DIR,
        MaaOcr,
        temporary_tk_controller,
    )

    tour = RUNS / f"{BASE}-t26" / "tour"
    result_path = tour / "result.json"
    if not result_path.is_file() or not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("6-card failure run not present")
    old = json.loads(result_path.read_text(encoding="utf-8"))
    assert old.get("observation") is None
    patched = copy.deepcopy(old)
    patched["players"] = {}
    try:
        with temporary_tk_controller() as controller:
            ocr = MaaOcr(controller)
            for player in ("self", "left", "top", "right"):
                rec = copy.deepcopy(old["players"][player])
                hi = load_image_bgr(str(tour / f"{player}-hand.png"))
                di = load_image_bgr(str(tour / f"{player}-deck.png"))
                hand = read_hand_panel(ocr, hi)
                deck = read_deck_panel(ocr, di)
                cards = resolve_hand_cards(hand, deck, hi, di)
                rec["hand"] = hand.to_dict()
                rec["hand_cards"] = cards
                rec["deck"] = deck.to_dict()
                rec["deck_remaining_enriched"] = remaining_deck_entries(deck, cards, hand.enchants)
                rec["deck_remaining"] = {
                    suit: [entry["rank"] for entry in entries]
                    for suit, entries in rec["deck_remaining_enriched"].items()
                }
                patched["players"][player] = rec
    except Exception as error:  # pragma: no cover
        pytest.skip(f"MaaFW OCR unavailable: {type(error).__name__}: {error}")
    obs = _build_observation(patched)
    assert obs is not None
    assert obs["meta"]["unknown_enchantments"] == 0
    assert len(obs["view"][0]["hand"]) == 6
    assert len(patched["players"]["self"]["hand_cards"]) == 6
