"""Enchantment recognition from face background colours on the accurate references."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from endfield_autotest.enchant import (
    REFERENCE_DIR,
    UNKNOWN,
    classify_enchant_bgr,
    classify_enchant_rgb,
)
from endfield_autotest.info import DeckPanel, remaining_deck_entries

AUTOMATION = Path(__file__).resolve().parents[1]
TOUR = AUTOMATION / "runs" / "auto-20261219-c" / "tour"
ROWS_Y = [258, 328, 402, 471]
SUITS = ["S", "D", "C", "H"]


def _load_rgb(path: Path) -> np.ndarray:
    from PIL import Image

    return np.asarray(Image.open(path).convert("RGB"))


def _load_bgr(path: Path) -> np.ndarray:
    from endfield_autotest.vision import load_image_bgr

    return load_image_bgr(str(path))


def _crop_card(image_bgr: np.ndarray, suit: str, slot: int) -> np.ndarray:
    x = int(round(514 + 54.5 * slot))
    y = ROWS_Y[SUITS.index(suit)]
    return image_bgr[y : y + 64, x : x + 47]


@pytest.mark.parametrize(
    ("name", "expected"),
    [("正常", ""), ("回溯", "回溯"), ("多彩", "多彩"), ("王国", "王国"), ("黄金", "黄金")],
)
def test_reference_cards_classify_on_deck_and_hand_rules(name: str, expected: str) -> None:
    rgb = _load_rgb(REFERENCE_DIR / f"{name}.png")
    assert classify_enchant_rgb(rgb, kind="deck").enchant == expected
    # Hand-page colours are brighter, so a separate rule set is used; the
    # supplied reference cards should still land in the same class.
    assert classify_enchant_rgb(rgb, kind="hand").enchant == expected


def test_labelled_real_deck_cards_cover_all_four_enchantments() -> None:
    """auto-20261219-c contains real examples of all four enchants + normals."""
    expected = {
        "left": {("H", 2): "黄金", ("H", 0): "", ("H", 1): ""},
        "top": {
            ("S", 0): "王国", ("S", 1): "王国", ("D", 3): "王国", ("C", 2): "王国",
            ("H", 1): "多彩", ("D", 0): "", ("H", 0): "",
        },
        "right": {("S", 0): "回溯", ("H", 1): "回溯", ("D", 0): "", ("C", 0): ""},
        "self": {("D", 0): "", ("H", 0): ""},
    }
    for player, cards in expected.items():
        image = _load_bgr(TOUR / f"{player}-deck.png")
        for (suit, slot), enchant in cards.items():
            got = classify_enchant_bgr(_crop_card(image, suit, slot), kind="deck")
            assert got.enchant == enchant, (player, suit, slot, got.to_dict())


def test_hand_overlay_slot_is_unknown_not_misread_as_recall() -> None:
    # left's hand card 9♠ carries the dark hand-cursor overlay; its colour must
    # not be mistaken for 回溯. The hand page later supplies the real enchant.
    left = _load_bgr(TOUR / "left-deck.png")
    assert classify_enchant_bgr(_crop_card(left, "S", 2), kind="deck").enchant == UNKNOWN
    right = _load_bgr(TOUR / "right-deck.png")
    assert classify_enchant_bgr(_crop_card(right, "S", 1), kind="deck").enchant == UNKNOWN


def test_remaining_deck_entries_preserves_enchant_and_removes_hand_card() -> None:
    deck = DeckPanel()
    deck.rows = {"S": ["7", "6"], "D": ["3"], "C": [], "H": ["9", "Q"]}
    deck.enchants = {"S": ["回溯", UNKNOWN], "D": [""], "C": [], "H": ["", "回溯"]}
    remaining = remaining_deck_entries(deck, [("S", "6")], [""])
    assert remaining["S"] == [{"rank": "7", "enchant": "回溯"}]
    assert remaining["H"] == [
        {"rank": "9", "enchant": ""}, {"rank": "Q", "enchant": "回溯"}
    ]
    assert sum(len(v) for v in remaining.values()) == 4
    # A coloured hand card narrows duplicate ranks by its hand-page enchant.
    remaining2 = remaining_deck_entries(deck, [("H", "Q")], ["回溯"])
    assert [item["rank"] for item in remaining2["H"]] == ["9"]


def test_normal_hand_prefers_overlay_slot_among_duplicate_ranks() -> None:
    """Live 7的引力 decks contain several same-rank 7s (one hand overlay)."""
    deck = DeckPanel()
    deck.rows = {"S": ["6", "7", "7"], "D": [], "C": [], "H": []}
    deck.enchants = {"S": ["", "", UNKNOWN], "D": [], "C": [], "H": []}
    remaining = remaining_deck_entries(deck, [("S", "7")], [""])
    assert remaining["S"] == [
        {"rank": "6", "enchant": ""},
        {"rank": "7", "enchant": ""},
    ]


def test_relaxed_threshold_recovers_darkened_enchanted_cards_and_after_hand_removal() -> None:
    """Some live 王国/回溯 faces are ~20% darker; strict keeps overlays unknown."""
    deck_img = _load_bgr(TOUR.parents[1] / "fast-20261220-d-t2" / "tour" / "right-deck.png")
    if not deck_img.size:
        pytest.skip("fast-d live frame not present")
    d3 = _crop_card(deck_img, "D", 2)
    hj = _crop_card(deck_img, "H", 2)
    assert classify_enchant_bgr(d3, kind="deck").enchant == UNKNOWN
    assert classify_enchant_bgr(hj, kind="deck").enchant == UNKNOWN
    assert classify_enchant_bgr(d3, kind="deck", threshold=80.0).enchant == "王国"
    assert classify_enchant_bgr(hj, kind="deck", threshold=80.0).enchant == "回溯"
    # A remaining unknown slot is resolved by relaxed enchant; a strict known
    # overlay-unknown slot is normally removed via the hand page before this.
    deck = DeckPanel()
    deck.rows = {"S": ["7"], "D": [], "C": [], "H": []}
    deck.enchants = {"S": [UNKNOWN], "D": [], "C": [], "H": []}
    deck.relaxed_enchants = {"S": ["回溯"], "D": [], "C": [], "H": []}
    result = remaining_deck_entries(deck, [], [])
    assert result["S"] == [{"rank": "7", "enchant": "回溯"}]


def test_visual_deck_row_counts_avoid_count_ocr() -> None:
    from endfield_autotest.info import _visual_deck_counts

    base = TOUR.parents[1] / "fast-20261220-e-t1" / "tour"
    if not (base / "self-deck.png").is_file():
        pytest.skip("fast-e live frames are not present")
    expected = {
        "self": {"S": 0, "D": 2, "C": 5, "H": 3},
        "left": {"S": 2, "D": 6, "C": 0, "H": 2},
        "top": {"S": 3, "D": 1, "C": 3, "H": 3},
        "right": {"S": 4, "D": 1, "C": 2, "H": 3},
    }
    for player, counts in expected.items():
        assert _visual_deck_counts(_load_bgr(base / f"{player}-deck.png")) == counts
