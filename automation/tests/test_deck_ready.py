"""The fast deck capture must wait out the fade-in dim state."""

from __future__ import annotations

from pathlib import Path

import pytest

from endfield_autotest.vision import load_image_bgr

AUTOMATION = Path(__file__).resolve().parents[1]
RUNS = AUTOMATION / "runs"


def _load(run: str, player: str = "self"):
    return load_image_bgr(str(RUNS / run / "tour" / f"{player}-deck.png"))


@pytest.mark.parametrize(
    "run,player",
    [
        ("multi-20261220-f-t1", "self"),   # serial, bright
        ("multi-20261220-c-t3", "top"),    # serial, bright with 7 enchant cards
        ("multi-20261220-b-t1", "top"),    # serial, bright with 4 enchant cards
    ],
)
def test_bright_deck_pages_are_ready(run: str, player: str) -> None:
    from endfield_autotest.collector import deck_page_ready

    frame = RUNS / run / "tour" / f"{player}-deck.png"
    if not frame.is_file():
        pytest.skip("frame not present")
    assert deck_page_ready(_load(run, player)) is True


@pytest.mark.parametrize(
    "run,player",
    [
        ("gui-live-demo-t1", "self"),
        ("gui-live-demo-t2", "right"),
        ("fast-20261220-e-t1", "left"),
        ("fast-20261220-f-t1", "top"),
    ],
)
def test_dim_fade_in_deck_pages_are_not_ready(run: str, player: str) -> None:
    from endfield_autotest.collector import deck_page_ready

    frame = RUNS / run / "tour" / f"{player}-deck.png"
    if not frame.is_file():
        pytest.skip("frame not present")
    assert deck_page_ready(_load(run, player)) is False



def test_failed_tab_click_leaves_bless_page_identical_to_hand_page() -> None:
    """122854-t1 top: both tab clicks were swallowed; the frames are all the hand page."""
    from endfield_autotest.collector import (
        BLESS_SAME_PAGE_DIFF, BLESS_STABLE_ROI, _roi_mean_abs_diff, deck_page_ready,
    )

    tour = RUNS / "cross-round-20261221-122854-t1" / "tour"
    hand_img = load_image_bgr(str(tour / "top-hand.png"))
    bless_img = load_image_bgr(str(tour / "top-bless.png"))
    assert _roi_mean_abs_diff(hand_img, bless_img, BLESS_STABLE_ROI) < BLESS_SAME_PAGE_DIFF
    assert deck_page_ready(load_image_bgr(str(tour / "top-deck.png"))) is False
    # A real page switch is far above the threshold.
    good_tour = RUNS / "cross-round-20261221-122854-t2" / "tour"
    good_diff = _roi_mean_abs_diff(
        load_image_bgr(str(good_tour / "self-hand.png")),
        load_image_bgr(str(good_tour / "self-bless.png")),
        BLESS_STABLE_ROI,
    )
    assert good_diff >= BLESS_SAME_PAGE_DIFF


def test_deck_capture_reclicks_tab_until_the_page_opens(monkeypatch) -> None:
    import numpy as np

    from endfield_autotest import collector

    monkeypatch.setattr(collector.time, "sleep", lambda _seconds: None)
    dark = np.zeros((720, 1280, 3), dtype=np.uint8)
    bright = np.full((720, 1280, 3), 250, dtype=np.uint8)

    class _Session:
        def __init__(self):
            self.opened = False
            self.clicks: list[tuple[int, int]] = []

        def capture(self):
            return bright if self.opened else dark

        def click(self, x, y, **kwargs):
            self.clicks.append((x, y))
            self.opened = True  # the re-click finally switches to 牌库

    session = _Session()
    image, _extra, _tries, retries = collector.capture_deck_page_with_retries(
        session, wait_first=0.0
    )
    assert collector.deck_page_ready(image) is True
    assert retries == 1
    assert session.clicks == [(collector.TAB_DECK[0], collector.TAB_DECK[1])]


def test_deck_capture_gives_up_after_bounded_retries(monkeypatch) -> None:
    import numpy as np

    from endfield_autotest import collector

    monkeypatch.setattr(collector.time, "sleep", lambda _seconds: None)
    dark = np.zeros((720, 1280, 3), dtype=np.uint8)

    class _Session:
        def __init__(self):
            self.clicks: list[tuple[int, int]] = []

        def capture(self):
            return dark

        def click(self, x, y, **kwargs):
            self.clicks.append((x, y))

    session = _Session()
    image, _extra, _tries, retries = collector.capture_deck_page_with_retries(
        session, wait_first=0.0
    )
    assert collector.deck_page_ready(image) is False
    assert retries == collector.TAB_PAGE_RETRIES
    assert len(session.clicks) == collector.TAB_PAGE_RETRIES


def test_bless_capture_reclicks_tab_when_frame_matches_hand(monkeypatch) -> None:
    import numpy as np

    from endfield_autotest import collector

    monkeypatch.setattr(collector.time, "sleep", lambda _seconds: None)
    hand = np.zeros((720, 1280, 3), dtype=np.uint8)
    switched = np.full((720, 1280, 3), 120, dtype=np.uint8)
    switched[245:590, 420:1180] = 200

    class _Session:
        def __init__(self):
            self.switched = False
            self.clicks: list[tuple[int, int]] = []

        def capture(self):
            return switched if self.switched else hand

        def click(self, x, y, **kwargs):
            self.clicks.append((x, y))
            self.switched = True  # the re-click finally switches to 巫术祝福

    session = _Session()
    image, _extra, retries = collector.capture_bless_page_settled(
        session, hand, wait_first=0.0
    )
    assert retries == 1
    assert session.clicks == [(collector.TAB_BLESS[0], collector.TAB_BLESS[1])]
    assert (
        collector._roi_mean_abs_diff(hand, image, collector.BLESS_STABLE_ROI)
        >= collector.BLESS_SAME_PAGE_DIFF
    )
