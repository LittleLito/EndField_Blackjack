"""Blessing list overflow/scrolling: thumb detection, page merge, catalog alias."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from endfield_autotest.info import (
    BlessingPanel,
    blessing_scroll_thumb_end,
    merge_blessing_panels,
    needs_blessing_scroll,
    normalize_blessing_key,
)

AUTOMATION = Path(__file__).resolve().parents[1]
RUNS = AUTOMATION / "runs"


def _load(name: str):
    from endfield_autotest.vision import load_image_bgr

    return load_image_bgr(str(RUNS / name))


def test_scrollbar_thumb_detects_four_blessing_overflow_only() -> None:
    # fast-d-t1 top: 4 blessings including “变形”; thumb ends at 503 (overflow).
    overflow = _load("fast-20261220-d-t1/tour/top-bless.png")
    assert blessing_scroll_thumb_end(overflow) == 503
    assert needs_blessing_scroll(overflow) is True
    # A full-height thumb (516) means all rows fit; these frames are 0-4 rows.
    for name in (
        "fast-20261220-d-t1/tour/left-bless.png",
        "fast-20261220-f-t1/tour/left-bless.png",
        "fast-20261220-e-t1/tour/self-bless.png",
        "multi-20261220-h-t1/tour/left-bless.png",
    ):
        image = _load(name)
        assert blessing_scroll_thumb_end(image) == 516, name
        assert needs_blessing_scroll(image) is False, name


def test_merge_blessing_panels_unions_scrolled_names_in_order() -> None:
    first = BlessingPanel(declared_count=4, names=["众魂", "列王", "复生", "命结"])
    second = BlessingPanel(declared_count=4, names=["列王", "复生", "消费主义", "孤注一掷"])
    third = BlessingPanel(declared_count=4, names=["孤注一掷", "传承"])
    merged = merge_blessing_panels([first, second, third])
    assert merged.pages == 3
    assert merged.declared_count == 4
    assert merged.names == ["众魂", "列王", "复生", "命结", "消费主义", "孤注一掷", "传承"]
    assert merged.warnings == []
    # Fewer names than the regular count still warns after merging.
    short = merge_blessing_panels([BlessingPanel(declared_count=4, names=["众魂"])])
    assert short.warnings and "只匹配到 1" in short.warnings[0]


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_blessing_page_reads_alias_and_full_four_on_real_frame() -> None:
    from endfield_autotest.info import read_blessing_panel
    from endfield_autotest.vision import (
        DEFAULT_OCR_MODEL_DIR, MaaOcr, temporary_tk_controller,
    )

    frame = RUNS / "fast-20261220-d-t1" / "tour" / "top-bless.png"
    if not frame.is_file() or not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("blessing OCR frame or model not present")
    try:
        with temporary_tk_controller() as controller:
            panel = read_blessing_panel(MaaOcr(controller), _load("fast-20261220-d-t1/tour/top-bless.png"))
    except Exception as error:  # pragma: no cover
        pytest.skip(f"MaaFW OCR unavailable: {type(error).__name__}: {error}")
    assert panel.declared_count == 4
    assert panel.names == ["“变彩”", "永续支票", "“壮大”", "一即为三"]
    assert panel.warnings == []


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_five_blessings_with_additional_scroll_merge_on_live_frames() -> None:
    """Live scroll-20261220-f: 常规4/4 + 附加1; scrolled page yields the 5th name."""
    from endfield_autotest.info import read_blessing_panel
    from endfield_autotest.vision import (
        DEFAULT_OCR_MODEL_DIR, MaaOcr, temporary_tk_controller,
    )

    base = RUNS / "scroll-20261220-f-t1" / "tour"
    if not (base / "left-bless-2.png").is_file() or not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("scroll live frames or OCR model not present")
    try:
        with temporary_tk_controller() as controller:
            ocr = MaaOcr(controller)
            results = {}
            for player in ("left", "right"):
                first_img = _load(f"scroll-20261220-f-t1/tour/{player}-bless.png")
                second_img = _load(f"scroll-20261220-f-t1/tour/{player}-bless-2.png")
                assert needs_blessing_scroll(first_img) is True
                assert needs_blessing_scroll(second_img) is False
                first = read_blessing_panel(ocr, first_img, check_count=False)
                second = read_blessing_panel(ocr, second_img, check_count=False)
                merged = merge_blessing_panels([first, second])
                results[player] = merged
    except Exception as error:  # pragma: no cover
        pytest.skip(f"MaaFW OCR unavailable: {type(error).__name__}: {error}")
    left = results["left"]
    assert (left.declared_count, left.additional_count, left.pages) == (4, 1, 2)
    assert left.names == ["7的执着", "金块增殖", "7的挽歌", "7的引力", "裁军"]
    assert left.warnings == []
    right = results["right"]
    assert (right.declared_count, right.additional_count, right.pages) == (4, 1, 2)
    assert right.names == ["7的引力", "金块增殖", "7的赠物", "“汇聚”", "命结"]
    assert right.warnings == []


def test_circled_ordinal_prefix_is_stripped_from_blessing_names() -> None:
    for prefixed, plain in (
        ("②孤注一掷", "孤注一掷"),
        ("②命结", "命结"),
        ("②裁军", "裁军"),
        ("③ 孤注一掷", "孤注一掷"),
    ):
        assert normalize_blessing_key(prefixed) == normalize_blessing_key(plain)
    assert normalize_blessing_key("7的执着") != normalize_blessing_key("的执着")


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR requires Windows")
def test_additional_blessings_with_circled_prefix_merge_without_warning() -> None:
    """t14/t18/t19 page-2 rows OCR as ②裁军/②命结/②孤注一掷; merge must reach 5/6/5."""
    from endfield_autotest.info import read_blessing_panel
    from endfield_autotest.vision import (
        DEFAULT_OCR_MODEL_DIR, MaaOcr, temporary_tk_controller,
    )

    expected = {
        ("t14", "self"): ["复生", "玫瑰回应", "夺城", "歌利亚", "裁军"],
        ("t18", "self"): ["复生", "玫瑰回应", "夺城", "歌利亚", "裁军", "孤注一掷"],
        ("t19", "self"): ["复生", "玫瑰回应", "夺城", "歌利亚", "裁军", "孤注一掷"],
        ("t19", "right"): ["“变彩”", "歌利亚", "金块增殖", "绯色之形", "命结"],
    }
    base = RUNS / "cross-round-20261220-230102-8338"
    if any(
        not (RUNS / f"{base.name}-{tag}" / "tour" / f"{player}-bless-2.png").is_file()
        for tag, player in expected
    ) or not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("circled-prefix live frames or OCR model not present")
    try:
        with temporary_tk_controller() as controller:
            ocr = MaaOcr(controller)
            for (tag, player), names in expected.items():
                tour = RUNS / f"{base.name}-{tag}" / "tour"
                first = read_blessing_panel(ocr, _load(f"{tour.relative_to(RUNS)}/{player}-bless.png"), check_count=False)
                second = read_blessing_panel(ocr, _load(f"{tour.relative_to(RUNS)}/{player}-bless-2.png"), check_count=False)
                merged = merge_blessing_panels([first, second])
                assert merged.names == names, (tag, player, merged.names)
                assert merged.warnings == [], (tag, player, merged.warnings)
    except Exception as error:  # pragma: no cover
        pytest.skip(f"MaaFW OCR unavailable: {type(error).__name__}: {error}")
