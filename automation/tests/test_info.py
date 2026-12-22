from __future__ import annotations

import sys
from pathlib import Path

import pytest

AUTOMATION_ROOT = Path(__file__).resolve().parents[1]
SCREENS = AUTOMATION_ROOT / "runs" / "live-20261219" / "screens"


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_real_player_info_panel_readers() -> None:
    frames = {
        "deck": SCREENS / "022-deck-tab-after.png",
        "hand": SCREENS / "020-left-info-after.png",
        "bless": SCREENS / "021-blessings-tab-after.png",
    }
    if not all(path.is_file() for path in frames.values()):
        pytest.skip("recorded real player-info frames are not present")
    from endfield_autotest.info import read_blessing_panel, read_deck_panel, read_hand_panel
    from endfield_autotest.vision import DEFAULT_OCR_MODEL_DIR, MaaOcr, load_image_bgr, temporary_tk_controller

    if not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("MaaEnd OCR model directory is not present")
    try:
        with temporary_tk_controller() as controller:
            ocr = MaaOcr(controller)
            deck = read_deck_panel(ocr, load_image_bgr(str(frames["deck"])))
            hand = read_hand_panel(ocr, load_image_bgr(str(frames["hand"])))
            bless = read_blessing_panel(ocr, load_image_bgr(str(frames["bless"])))
    except Exception as error:  # pragma: no cover - interactive desktop required
        pytest.skip(f"MaaFW OCR unavailable: {type(error).__name__}: {error}")

    assert deck.total == 10
    assert deck.counts == {"S": 3, "D": 3, "C": 2, "H": 2}
    assert deck.rows == {
        "S": ["10", "Q", "K"],
        "D": ["A", "10", "9"],
        "C": ["J", "Q"],
        "H": ["6", "J"],
    }
    assert deck.unknown_slots() == []
    assert hand.declared_count == 1
    assert hand.max_hand == 15
    assert bless.declared_count == 2
    assert bless.names == ["“积累”", "列王"]


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_multi_card_hand_sidebar_and_resolution_on_real_frames() -> None:
    tour = SCREENS.parents[1] / "sample-r3t2" / "tour"
    if not (tour / "self-hand.png").is_file():
        pytest.skip("multi-card hand sample tour is not present")
    from endfield_autotest.info import (
        read_deck_panel, read_hand_panel, read_info_sidebar, remove_hand_cards, resolve_hand_cards,
    )
    from endfield_autotest.vision import DEFAULT_OCR_MODEL_DIR, MaaOcr, load_image_bgr, temporary_tk_controller

    if not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("MaaEnd OCR model directory is not present")
    try:
        with temporary_tk_controller() as controller:
            ocr = MaaOcr(controller)
            self_hand_img = load_image_bgr(str(tour / "self-hand.png"))
            hand = read_hand_panel(ocr, self_hand_img)
            deck = read_deck_panel(ocr, load_image_bgr(str(tour / "self-deck.png")))
            sidebar = read_info_sidebar(ocr, self_hand_img)
            cards = resolve_hand_cards(hand, deck, self_hand_img, load_image_bgr(str(tour / "self-deck.png")))
    except Exception as error:  # pragma: no cover
        pytest.skip(f"MaaFW OCR unavailable: {type(error).__name__}: {error}")
    assert hand.declared_count == 2
    assert hand.ranks == ["7", "K"]
    assert hand.colors == ["B", "R"]
    assert cards == [("C", "7"), ("H", "K")]
    assert sidebar.points == 17 and sidebar.limit == 21 and sidebar.extra == 0
    remaining = remove_hand_cards(deck, cards)
    assert sum(len(rows) for rows in remaining.values()) == 8
    assert "7" not in remaining["C"] and "K" not in remaining["H"]


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_three_and_wide_glyph_two_card_hands_on_live_frames() -> None:
    """3-card row (77px pitch) and a wide K/10 first card both read correctly."""
    cases = [
        (
            AUTOMATION_ROOT / "runs" / "multi-20261220-c-t3" / "tour", "top", 3,
            ["Q", "2", "10"], ["B", "R", "R"], ["", "", "多彩"],
            [("C", "Q"), ("D", "2"), ("D", "10")],
        ),
        (
            AUTOMATION_ROOT / "runs" / "multi-20261220-d-t2" / "tour", "right", 2,
            ["K", "10"], ["R", "B"], ["", ""],
            [("H", "K"), ("S", "10")],
        ),
        (
            # 7的引力 made the second card 9♥ fail at x=806,w=50; the shifted
            # fallback crops in read_hand_panel recover it without a false read.
            AUTOMATION_ROOT / "runs" / "multi-20261220-g-t4" / "tour", "left", 2,
            ["6", "9"], ["R", "R"], ["", ""],
            [("D", "6"), ("H", "9")],
        ),
    ]
    if any(not (tour / f"{player}-hand.png").is_file() for tour, player, *_ in cases):
        pytest.skip("live multi-card hand frames are not present")
    from endfield_autotest.info import read_deck_panel, read_hand_panel, resolve_hand_cards
    from endfield_autotest.vision import DEFAULT_OCR_MODEL_DIR, MaaOcr, load_image_bgr, temporary_tk_controller

    if not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("MaaEnd OCR model directory is not present")
    try:
        with temporary_tk_controller() as controller:
            ocr = MaaOcr(controller)
            for tour, player, count, ranks, colors, enchants, expected in cases:
                hand_img = load_image_bgr(str(tour / f"{player}-hand.png"))
                deck_img = load_image_bgr(str(tour / f"{player}-deck.png"))
                hand = read_hand_panel(ocr, hand_img)
                deck = read_deck_panel(ocr, deck_img)
                cards = resolve_hand_cards(hand, deck, hand_img, deck_img)
                assert (hand.declared_count, hand.ranks, hand.colors, hand.enchants) == (
                    count, ranks, colors, enchants,
                ), (tour.parent.name, player, hand.to_dict())
                assert cards == expected, (tour.parent.name, player, cards)
    except Exception as error:  # pragma: no cover
        pytest.fail(f"unexpected OCR test failure: {type(error).__name__}: {error}")
