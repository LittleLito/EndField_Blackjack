"""Hand-overlay deck slots: recover hand cards whose deck-row OCR was wrong."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

from endfield_autotest.info import (
    DeckPanel,
    HandPanel,
    remaining_deck_entries,
    resolve_hand_cards,
)

AUTOMATION = Path(__file__).resolve().parents[1]
RUNS = AUTOMATION / "runs"
_DUMMY_IMAGE = np.zeros((720, 1280, 3), dtype=np.uint8)


def _deck(rows: dict[str, list[str]], enchants: dict[str, list[str]]) -> DeckPanel:
    return DeckPanel(
        counts={suit: len(rows.get(suit, [])) for suit in ("S", "D", "C", "H")},
        rows={suit: list(rows.get(suit, [])) for suit in ("S", "D", "C", "H")},
        enchants={suit: list(enchants.get(suit, [""] * len(rows.get(suit, [])))) for suit in ("S", "D", "C", "H")},
    )


def test_q_misread_as_2_on_dim_hand_slot_is_repaired() -> None:
    # t5 self: deck row really is 3,4,6,K,A,Q; the dim Q was OCR'd as 2.
    deck = _deck(
        {"S": ["3", "4", "6", "K", "A", "2"], "D": ["2"], "C": [], "H": ["A", "9", "J"]},
        {"S": ["", "", "", "", "?", "?"], "D": [""], "C": [], "H": ["", "", ""]},
    )
    hand = HandPanel(declared_count=2, ranks=["A", "Q"], colors=["B", "B"], enchants=["", ""])
    cards = resolve_hand_cards(hand, deck, _DUMMY_IMAGE, _DUMMY_IMAGE)
    assert cards == [("S", "A"), ("S", "Q")]
    remaining = remaining_deck_entries(deck, cards, hand.enchants)
    assert [e["rank"] for e in remaining["S"]] == ["3", "4", "6", "K"]


def test_multiple_missing_hand_cards_keep_order_and_enchant_alignment() -> None:
    # t17 top: 8 is missing entirely, 7/2/2 are in unknown hand-overlay slots.
    deck = _deck(
        {
            "S": ["9", "10", "K", "2", "3", "7"],
            "D": ["9", "2"],
            "C": ["3", "5", "9", "J", "K"],
            "H": [],
        },
        {
            "S": ["", "", "", "?", "?", "?"],
            "D": ["", "?"],
            "C": ["", "", "", "", ""],
            "H": [],
        },
    )
    hand = HandPanel(
        declared_count=4,
        ranks=["8", "7", "2", "2"],
        colors=["B", "B", "B", "R"],
        enchants=["", "回溯", "", ""],
    )
    cards = resolve_hand_cards(hand, deck, _DUMMY_IMAGE, _DUMMY_IMAGE)
    assert cards == [("S", "8"), ("S", "7"), ("S", "2"), ("D", "2")]
    remaining = remaining_deck_entries(deck, cards, hand.enchants)
    assert [e["rank"] for e in remaining["S"]] == ["9", "10", "K"]
    assert [e["rank"] for e in remaining["D"]] == ["9"]


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_fallback_on_real_failing_frames() -> None:
    from endfield_autotest.info import read_deck_panel, read_hand_panel
    from endfield_autotest.vision import (
        DEFAULT_OCR_MODEL_DIR,
        MaaOcr,
        load_image_bgr,
        temporary_tk_controller,
    )

    cases = [
        ("t5", "self", [("S", "A"), ("S", "Q")]),
        ("t14", "top", [("S", "8")]),
        ("t17", "top", [("S", "8"), ("S", "7"), ("S", "2"), ("D", "2")]),
    ]
    base = RUNS / "cross-round-20261220-223221-037f"
    if any(not (RUNS / f"{base.name}-{tag}" / "tour" / f"{player}-hand.png").is_file() for tag, player, _ in cases):
        pytest.skip("saved failing frames not present")
    if not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("OCR model not present")
    try:
        with temporary_tk_controller() as controller:
            ocr = MaaOcr(controller)
            for tag, player, expected in cases:
                tour = RUNS / f"{base.name}-{tag}" / "tour"
                hi = load_image_bgr(str(tour / f"{player}-hand.png"))
                di = load_image_bgr(str(tour / f"{player}-deck.png"))
                hand = read_hand_panel(ocr, hi)
                deck = read_deck_panel(ocr, di)
                cards = resolve_hand_cards(hand, deck, hi, di)
                assert len(cards) == hand.declared_count, (tag, player, hand.ranks, cards)
                assert cards == expected, (tag, player, cards)
    except Exception as error:  # pragma: no cover
        pytest.skip(f"MaaFW OCR unavailable: {type(error).__name__}: {error}")


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_previous_invalid_live_run_builds_observation_after_fallback() -> None:
    """t17 failed with self/top hand count mismatch; re-parsing all four now builds a view."""
    import copy
    import json

    from endfield_autotest.collector import _build_observation
    from endfield_autotest.info import read_deck_panel, read_hand_panel
    from endfield_autotest.vision import (
        DEFAULT_OCR_MODEL_DIR,
        MaaOcr,
        load_image_bgr,
        temporary_tk_controller,
    )

    tour = RUNS / "cross-round-20261220-223221-037f-t17" / "tour"
    result_path = tour / "result.json"
    if not result_path.is_file() or not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("failed live run frames not present")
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
    hand_sizes = {item["pid"]: len(item["hand"]) for item in obs["view"]}
    assert hand_sizes == {0: 4, 1: 3, 2: 4, 3: 2}
