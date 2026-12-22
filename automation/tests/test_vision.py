from __future__ import annotations

import sys
from pathlib import Path

import pytest

from endfield_autotest.vision import (
    DEFAULT_OCR_MODEL_DIR,
    OcrItem,
    locate_buttons,
    parse_hud,
)

AUTOMATION_ROOT = Path(__file__).resolve().parents[1]
REFERENCE_SHOP = AUTOMATION_ROOT / "reference" / "bahamut" / "vg9FT4i.png"


def _item(text: str, box: tuple[int, int, int, int], score: float = 0.99) -> OcrItem:
    return OcrItem(text=text, score=score, box=box)


def test_parse_hud_handles_traditional_and_description_noise() -> None:
    items = [
        _item("點数上限", (51, 415, 68, 23), 0.89),  # mixed variant recognized by OCR
        _item("21", (128, 419, 20, 16), 1.0),
        _item("本輪額外點數", (613, 356, 127, 21), 0.93),  # card description must be ignored
        _item("36", (725, 407, 45, 35), 0.97),
        _item("額外點數", (51, 448, 68, 22), 0.89),
        _item("3", (133, 454, 11, 14), 1.0),
        _item("巫術祝福", (204, 501, 65, 22), 1.0),
        _item("1/4", (205, 530, 43, 29), 1.0),
        _item("牌庫", (630, 500, 39, 23), 0.85),
        _item("10", (634, 526, 39, 33), 1.0),
        _item("蘿萄點", (26, 501, 50, 22), 0.88),  # OCR typo variant of 蘿蔔點
        _item("9/10", (21, 527, 63, 32), 1.0),
        _item("2輪", (158, 7, 48, 37), 1.0),
    ]
    hud = parse_hud(items, width=1209, height=596)
    assert hud["limit"] == 21
    assert hud["extra"] == 3  # not 36 from the card description
    assert hud["blessing_count"] == {"current": 1, "max": 4}
    assert hud["deck_count"] == 10
    assert hud["radish"] == {"current": 9, "max": 10}
    assert hud["round"] == 2


def test_locate_buttons_selects_high_confidence_exact_text() -> None:
    items = [
        _item("抽牌時，若這張牌為梅花", (10, 10, 150, 20)),
        _item("抽牌", (85, 33, 45, 25), 0.999),
        _item("停牌", (88, 23, 42, 24), 0.999),
        _item("停牌", (900, 900, 20, 20), 0.5),
    ]
    buttons = locate_buttons(items)
    assert buttons["draw"]["x"] == 107 and buttons["draw"]["y"] == 45
    assert buttons["stand"]["x"] == 109 and buttons["stand"]["y"] == 35


@pytest.mark.skipif(sys.platform != "win32", reason="MaaFW Win32 OCR probe requires Windows")
def test_reference_shop_screenshot_hud_ocr() -> None:
    if not REFERENCE_SHOP.is_file() or not DEFAULT_OCR_MODEL_DIR.is_dir():
        pytest.skip("reference screenshot or MaaEnd OCR model is not present")
    from endfield_autotest.vision import analyze_static_image

    try:
        analysis, _ = analyze_static_image(REFERENCE_SHOP)
    except Exception as error:  # pragma: no cover - requires a desktop session
        pytest.skip(f"MaaFW OCR probe unavailable: {type(error).__name__}: {error}")
    assert analysis.width == 1209 and analysis.height == 596
    assert analysis.hud.get("limit") == 21
    assert analysis.hud.get("extra") == 3
    assert analysis.hud.get("deck_count") == 10
    assert analysis.hud.get("blessing_count") == {"current": 1, "max": 4}
    assert analysis.hud.get("radish") == {"current": 9, "max": 10}
    assert analysis.hud.get("round") == 2
