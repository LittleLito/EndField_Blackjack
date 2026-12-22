"""Readers for the player-information panel tabs (calibrated on real 1280x720 frames).

Observed 2026-12-19 in training mode:
* opening a player's name opens "玩家信息"; tabs = 巫术祝福 / 手牌 / 牌库
* 牌库 rows are ordered spades, diamonds, clubs, hearts (one row per suit)
  with a count badge; each card's top-left rank is OCR-readable when cropped
* 手牌 page shows current hand cards; the count line is "当前手牌 n/15"
* 巫术祝福 page lists blessings by name and description, count "n/4"

The card-face overlay that marks a card currently in hand (a white hand cursor)
can prevent OCR of that single rank. The deck reader returns ``None`` for such
slots; a collector should fill it from the hand page (or from an identifiable
same-suit hand card). This is intentional rather than guessing a rank.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np

from .board import crop_upscaled
from .enchant import UNKNOWN as ENCHANT_UNKNOWN
from .enchant import classify_enchant_bgr
from .schema import BLESSING_NAMES, RANKS
from .vision import MaaOcr, OcrItem, _normalize

# 1280x720 reference layout.
SUIT_ROW_ORDER = ("S", "D", "C", "H")  # visual top-to-bottom in the real 牌库 page
ROW_CARD_Y = (258, 328, 402, 471)
ROW_COUNT_ROIS = (
    (454, 286, 56, 40),
    (454, 361, 56, 40),
    (454, 433, 56, 40),
    (454, 508, 56, 40),
)
CARD_X0 = 514.0
CARD_STEP = 54.5
CARD_RANK_ROI = (4, 1, 26, 28)
DECK_TOTAL_ROI = (1020, 218, 180, 38)
HAND_COUNT_ROI = (1000, 218, 215, 40)
HAND_RANK_ROI = (773, 340, 42, 38)
# With an extra blessing the header expands left to show
# "常规祝福 4/4   附加祝福 1"; wide ROI covers both layouts.
BLESSING_COUNT_ROI = (850, 205, 400, 55)
BLESSING_NAME_REGION = (485, 245, 140, 325)
# Vertical scrollbar on the right edge of the blessing list. The thumb spans
# y≈258..516 when everything fits; it is shorter when more rows exist below.
BLESSING_SCROLLBAR_ROI = (1195, 240, 24, 350)
BLESSING_SCROLL_END_Y = 512  # thumb bottom < this => content overflows / not at bottom
INFO_POINTS_ROI = (85, 390, 95, 48)
INFO_EXTRA_ROI = (235, 390, 90, 48)
INFO_LIMIT_ROI = (105, 425, 140, 32)
INFO_DEFAULT_TAB = "hand"


def _pixels(roi: tuple[int, int, int, int], width: int, height: int) -> tuple[int, int, int, int]:
    sx, sy = width / 1280, height / 720
    x, y, w, h = roi
    return int(round(x * sx)), int(round(y * sy)), int(round(w * sx)), int(round(h * sy))


def _read_roi(ocr: MaaOcr, image: Any, roi: tuple[int, int, int, int], scale: int = 2) -> list[OcrItem]:
    let = _pixels(roi, image.shape[1], image.shape[0])
    crop, _, _ = crop_upscaled(image, let, scale=scale)
    return ocr.recognize(crop)


def _rank_from_text(text: str) -> str | None:
    compact = re.sub(r"[^0-9A-Za-z]", "", text).upper()
    compact = compact.replace("O", "0") if compact == "O" else compact
    if compact in ("10",) or (len(compact) == 1 and compact in "23456789JQKA"):
        return "10" if compact == "10" else compact
    # common OCR confusion: a lone zero-like glyph does not identify a rank
    return None


@dataclass
class DeckPanel:
    total: int | None = None
    counts: dict[str, int | None] = field(default_factory=dict)
    rows: dict[str, list[str | None]] = field(default_factory=dict)
    enchants: dict[str, list[str]] = field(default_factory=dict)
    relaxed_enchants: dict[str, list[str]] = field(default_factory=dict)
    raw_card_text: dict[str, list[str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def cards_flat(self) -> list[tuple[str, str]]:
        return [(suit, rank) for suit, ranks in self.rows.items() for rank in ranks if rank]

    def unknown_slots(self) -> list[tuple[str, int]]:
        return [(suit, index) for suit, ranks in self.rows.items() for index, rank in enumerate(ranks) if rank is None]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "counts": self.counts,
            "rows": self.rows,
            "enchants": self.enchants,
            "relaxed_enchants": self.relaxed_enchants,
            "unknown_slots": self.unknown_slots(),
            "warnings": self.warnings,
        }


@dataclass
class BlessingPanel:
    declared_count: int | None = None
    max_regular: int = 4
    additional_count: int = 0
    names: list[str] = field(default_factory=list)
    pages: int = 1
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "declared_count": self.declared_count,
            "max_regular": self.max_regular,
            "additional_count": self.additional_count,
            "names": self.names,
            "pages": self.pages,
            "warnings": self.warnings,
        }


@dataclass
class HandPanel:
    declared_count: int | None = None
    max_hand: int | None = None
    raw_ranks: list[str] = field(default_factory=list)
    ranks: list[str | None] = field(default_factory=list)
    colors: list[str] = field(default_factory=list)
    enchants: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "declared_count": self.declared_count,
            "max_hand": self.max_hand,
            "raw_ranks": self.raw_ranks,
            "ranks": self.ranks,
            "colors": self.colors,
            "enchants": self.enchants,
            "warnings": self.warnings,
        }


@dataclass
class InfoSidebar:
    points: int | None = None
    extra: int = 0
    limit: int | None = None
    extra_visible: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "points": self.points,
            "extra": self.extra,
            "limit": self.limit,
            "extra_visible": self.extra_visible,
        }


def read_info_sidebar(ocr: MaaOcr, image: Any) -> InfoSidebar:
    """Read 当前点数 / 额外点数 / 点数上限 from the cyan sidebar."""
    sidebar = InfoSidebar()
    points_items = _read_roi(ocr, image, INFO_POINTS_ROI, scale=3)
    for item in points_items:
        match = re.search(r"\d+", item.text)
        if match and (item.score is None or item.score >= 0.5):
            sidebar.points = int(match.group(0))
            break
    extra_items = _read_roi(ocr, image, INFO_EXTRA_ROI, scale=3)
    for item in extra_items:
        match = re.search(r"(?<![A-Za-z])(\d+)(?![A-Za-z])", item.text)
        if match and (item.score is None or item.score >= 0.6):
            sidebar.extra = int(match.group(1))
            sidebar.extra_visible = True
            break
    limit_items = _read_roi(ocr, image, INFO_LIMIT_ROI, scale=3)
    for item in limit_items:
        match = re.search(r"(\d+)\s*(?:点数上限|點數上限|上限)", item.text)
        if not match:
            match = re.search(r"\d+", item.text)
        if match and (item.score is None or item.score >= 0.5):
            sidebar.limit = int(match.group(1) if match.lastindex else match.group(0))
            break
    return sidebar


def _visual_deck_counts(image: Any) -> dict[str, int] | None:
    """Count cards per suit row by bright card-background column runs.

    At 720p a card is 47x64 with an 8px gap; the page background is dark.
    This avoids five count/total OCR calls (~0.3-0.5s per player) and prevents
    a tiny row badge like "1" from being misread as "10" (which would trigger
    OCR on many empty slots). Returns None when the frame size/layout differs,
    in which case the caller falls back to the calibrated count-badge OCR.
    """
    height, width = image.shape[:2]
    if abs(width - 1280) > 5 or abs(height - 720) > 5:
        return None
    counts: dict[str, int] = {}
    for row_index, suit in enumerate(SUIT_ROW_ORDER):
        y = ROW_CARD_Y[row_index]
        band = image[y + 3 : y + 62, 500:1000]
        if band.size == 0:
            return None
        mask = band.max(axis=2) > 85
        columns = mask.sum(axis=0) > 8
        runs = 0
        start = None
        for index, filled in enumerate(columns):
            if filled and start is None:
                start = index
            elif not filled and start is not None:
                if index - start >= 20:
                    runs += 1
                start = None
        if start is not None and len(columns) - start >= 20:
            runs += 1
        counts[suit] = runs
    if sum(counts.values()) == 0 or sum(counts.values()) > 30:
        return None
    return counts


def _ocr_deck_counts(ocr: MaaOcr, image: Any, panel: DeckPanel) -> None:
    """Fallback count/total OCR for non-standard frames."""
    for suit, roi in zip(SUIT_ROW_ORDER, ROW_COUNT_ROIS):
        count_items = _read_roi(ocr, image, roi, scale=3)
        value = None
        best = sorted(count_items, key=lambda it: -(it.score or 0.0))
        for item in best:
            if item.score is not None and item.score < 0.45:
                continue
            match = re.search(r"\d+", item.text)
            if match:
                value = int(match.group(0))
                break
        panel.counts[suit] = value
        if value is None:
            panel.warnings.append(f"{suit} 花色行计数未识别")

    total_items = _read_roi(ocr, image, DECK_TOTAL_ROI, scale=2)
    for item in total_items:
        match = re.search(r"\d+", item.text)
        if match:
            panel.total = int(match.group(0))
            break
    if panel.total is None:
        known = [v for v in panel.counts.values() if v is not None]
        if len(known) == 4:
            panel.total = sum(known)
            panel.warnings.append("总计 OCR 缺失，使用四花色计数之和")
        else:
            panel.warnings.append("无法解析牌库总计")
    else:
        # If exactly one row badge was unreadable and the other three already
        # account for the total, the missing row is empty (0). This recovers
        # the common 0-card row case without guessing a non-zero count.
        unknown_suits = [suit for suit, count in panel.counts.items() if count is None]
        known_sum = sum(count for count in panel.counts.values() if count is not None)
        if len(unknown_suits) == 1 and known_sum == panel.total:
            panel.counts[unknown_suits[0]] = 0
            panel.warnings.append(f"{unknown_suits[0]} 行计数未识别，已知三行之和等于总计，按 0 处理")

    # Guard against an obvious count-OCR inflation (e.g. "1" read as "10"):
    # if one row alone claims >= total while other rows are non-empty, the
    # maximum it can hold is total minus the other rows. Fixing this before the
    # slot loop avoids reading many empty slots (which cost time inside 20s).
    if panel.total is not None and all(v is not None for v in panel.counts.values()):
        for suit, count in list(panel.counts.items()):
            if count is None:
                continue
            others = sum(v for s, v in panel.counts.items() if s != suit and v is not None)
            if count > panel.total or (count == panel.total and others > 0):
                inferred = panel.total - others
                if 0 <= inferred < count:
                    panel.counts[suit] = inferred
                    panel.warnings.append(
                        f"{suit} 行计数 {count} 与总计 {panel.total} 冲突，按剩余 {inferred} 张处理"
                    )


def read_deck_panel(ocr: MaaOcr, image: Any) -> DeckPanel:
    """Parse the 牌库 tab: counts per suit + OCR of each card's top-left rank."""
    panel = DeckPanel()
    visual_counts = _visual_deck_counts(image)
    if visual_counts is not None:
        panel.counts = visual_counts
        panel.total = sum(visual_counts.values())
    else:
        _ocr_deck_counts(ocr, image, panel)

    for row_index, suit in enumerate(SUIT_ROW_ORDER):
        count = panel.counts.get(suit)
        if count is None:
            panel.rows[suit] = []
            panel.enchants[suit] = []
            panel.relaxed_enchants[suit] = []
            panel.raw_card_text[suit] = []
            continue
        y = ROW_CARD_Y[row_index]
        ranks: list[str | None] = []
        enchants: list[str] = []
        relaxed_enchants: list[str] = []
        raw_texts: list[str] = []
        for slot in range(count):
            x = CARD_X0 + CARD_STEP * slot
            rx, ry, rw, rh = CARD_RANK_ROI
            roi = (int(round(x + rx)), y + ry, rw, rh)
            candidates: list[tuple[float, str]] = []
            raw_parts: list[str] = []
            # Try the calibrated top-left crop first, then a wider fallback crop.
            # A hand-cursor overlay on the drawn card may hide its rank from OCR;
            # in that case we leave None for resolve_hand_cards() to fill.
            # scale 3 is ~2x faster for deck row tiles and was equally/more
            # accurate in the real-frame comparison; keep scale 4 as fallback.
            for try_roi, try_scale in ((roi, 3), ((int(round(x + 2)), y + 3, 30, 28), 4)):
                try:
                    items = _read_roi(ocr, image, try_roi, scale=try_scale)
                except Exception as error:  # noqa: BLE001
                    panel.warnings.append(f"牌库 {suit} 第{slot + 1}张 OCR 失败: {error}")
                    continue
                raw_parts.append(" | ".join(item.text for item in items))
                for item in items:
                    if item.score is not None and item.score < 0.5:
                        continue
                    rank = _rank_from_text(item.text)
                    if rank is not None:
                        candidates.append((item.score or 0.0, rank))
                if candidates and max(candidates)[0] >= 0.75:
                    break
            raw_texts.append(" || ".join(raw_parts))
            ranks.append(max(candidates)[1] if candidates else None)
            # Enchantment is shown by the whole card-face background. Deck-page
            # cards are 47x64 at 720p; hand-marked deck slots are darkened by the
            # cursor overlay, so their reading is overridden from the hand page.
            cx0 = int(round(x))
            card_crop = image[y : y + 64, cx0 : cx0 + 47]
            prediction = classify_enchant_bgr(card_crop, kind="deck")
            enchants.append(prediction.enchant)
            relaxed = classify_enchant_bgr(card_crop, kind="deck", threshold=80.0)
            relaxed_enchants.append(relaxed.enchant)
        panel.rows[suit] = ranks
        panel.enchants[suit] = enchants
        panel.relaxed_enchants[suit] = relaxed_enchants
        panel.raw_card_text[suit] = raw_texts

    if panel.total is not None and all(v is not None for v in panel.counts.values()):
        if sum(panel.counts.values()) != panel.total:
            panel.warnings.append(
                f"四花色计数之和 {sum(panel.counts.values())} != 总计 {panel.total}"
            )
            # The four row badges are read individually; each row's card slots
            # are also read individually. Prefer their sum over a single noisy
            # total-digit OCR result.
            panel.total = sum(v for v in panel.counts.values() if v is not None)
    return panel


def _detect_hand_card_centers(image: Any, n: int) -> list[float]:
    """Locate card columns for 6+ card hands (the 1-5 layout uses fixed slots).

    A 6-card hand stays in the same info-panel row but its slots shift: real
    frame centres are 615/692/769/845.5/922/999 (69px wide cards, ~77px step).
    Reading bright card columns handles that layout and any future 7-9 card
    hands whose spacing may differ.
    """
    if n <= 0:
        return []
    try:
        y1, y2, x1, x2 = 330, 450, 440, 1160
        region = np.asarray(image)[y1:y2, x1:x2]
        if region.size == 0:
            return []
        mx = region.max(axis=2)
        cols = (mx > 180).sum(axis=0)
        on = cols >= 18
        runs: list[tuple[int, int]] = []
        start: int | None = None
        for i, value in enumerate(on):
            if value and start is None:
                start = i
            if start is not None and (not value or i == len(on) - 1):
                end = i - 1 if not value else i
                width = end - start + 1
                if 40 <= width <= 95:
                    runs.append((x1 + start, x1 + end))
                start = None
        if len(runs) < n:
            return []
        if len(runs) > n:
            runs = sorted(runs, key=lambda pair: pair[1] - pair[0], reverse=True)[:n]
            runs.sort()
        return [round((a + b) / 2.0, 1) for a, b in runs]
    except Exception:
        return []


def read_hand_panel(ocr: MaaOcr, image: Any) -> HandPanel:
    """Read 当前手牌 n/m and OCR each hand card's rank + red/black colour.

    Calibrated layout (720p): cards are 69 px wide, 77 px apart, row centred
    at x=804.5. n=1: x=804.5; n=2: x=766/843; n=3: x=727/804/881. For n>5
    cards are located visually from bright card columns (6-card row centres
    615/692/769/845.5/922/999). Rank is read from each card's top-left corner;
    colour comes from the reddish pixels in its centre. Suit is resolved
    against the deck page by rank+colour+enchant.
    """
    panel = HandPanel()
    items = _read_roi(ocr, image, HAND_COUNT_ROI, scale=2)
    text = " ".join(item.text for item in items)
    match = re.search(r"(\d+)\s*/\s*(\d+)", text)
    if match:
        panel.declared_count = int(match.group(1))
        panel.max_hand = int(match.group(2))
    else:
        panel.warnings.append("无法解析 当前手牌 n/m 计数")
    n = panel.declared_count or 0
    centres: list[float] = []
    if 1 <= n <= 5:
        centres = [804.5 + (index - (n - 1) / 2.0) * 77.0 for index in range(n)]
    elif n > 5:
        centres = _detect_hand_card_centers(image, n)
        if len(centres) != n:
            # Calibrated 6-card layout: actual centres 615..999 (step ~76.8,
            # row centre ~807). Use the same row for any larger hand as a
            # fallback if visual detection cannot isolate every card.
            centres = [807.0 + (index - (n - 1) / 2.0) * 77.0 for index in range(n)]
    if centres:
        for index, centre_x in enumerate(centres):
            # Rank tiles sit at the card's top-left; start the crop a little
            # left of the card centre (wide "10"/"K" glyphs need the margin).
            rx = int(round(centre_x - 37))
            rank: str | None = None
            best_score = -1.0
            last_error: Exception | None = None
            # OCR of a 15px glyph is sensitive to a 1-2 px crop shift. Try the
            # calibrated box then slightly shifted/taller variants; live 9♥
            # (after 7的引力) failed at x=806,w=50 but read at x=804,w=50 and
            # x=806,w=46, so one fallback is enough for these layout jitters.
            for attempt_roi in (
                (rx, 340, 50, 38),
                (rx - 2, 338, 50, 40),
                (rx - 6, 338, 46, 42),
                (rx + 2, 338, 46, 42),
            ):
                try:
                    rank_items = _read_roi(ocr, image, attempt_roi, scale=3)
                except Exception as error:  # noqa: BLE001
                    last_error = error
                    continue
                for item in rank_items:
                    if item.score is not None and item.score < 0.6:
                        continue
                    parsed = _rank_from_text(item.text)
                    if parsed is not None and (item.score or 0.0) > best_score:
                        rank = parsed
                        best_score = item.score or 0.0
                if best_score >= 0.8:
                    break
            if last_error is not None and rank is None:
                panel.warnings.append(f"手牌第{index + 1}张牌面 OCR 失败: {last_error}")
            panel.ranks.append(rank)
            if rank is None:
                panel.warnings.append(f"手牌第{index + 1}张牌面 OCR 未识别")
            # Colour test from the card's centre area.
            cx = int(round(centre_x))
            region = image[350:420, max(0, cx - 30) : min(image.shape[1], cx + 30)].astype("int32")
            redness = float((region[:, :, 2] - region[:, :, 1]).mean()) if region.size else 0.0
            panel.colors.append("R" if redness > 15.0 else "B")
            hand_crop = image[340:424, max(0, cx - 32) : min(image.shape[1], cx + 32)]
            enchant_pred = classify_enchant_bgr(hand_crop, kind="hand")
            panel.enchants.append(enchant_pred.enchant)
            if enchant_pred.enchant == ENCHANT_UNKNOWN:
                panel.warnings.append(f"手牌第{index + 1}张附术识别不确定")
            if rank is not None:
                panel.raw_ranks.append(rank)
    return panel


def normalize_blessing_key(text: str) -> str:
    value = _normalize(text)
    value = value.replace("“", "").replace("”", "").replace('"', "").replace("'", "")
    value = re.sub(r"[「」『』]", "", value)
    # Additional-blessing rows often OCR with a leading circled ordinal
    # (e.g. "②孤注一掷", "②命结", "②裁军").  Strip circled/dingbat digits so
    # the name matches the catalog instead of producing a false
    # "4+2 but only 5 matched" warning.
    value = re.sub(r"[\u2460-\u24ff\u2776-\u2793\u3251-\u325f\u32b1-\u32bf]", "", value)
    return value.casefold()


def hand_card_is_red(hand_image: Any) -> bool:
    """Colour test on the single-card hand area: red suits vs black suits."""
    region = hand_image[350:420, 775:835].astype("int32")
    if region.size == 0:
        return False
    redness = float((region[:, :, 2] - region[:, :, 1]).mean())  # BGR: R-G
    return redness > 15.0


def _card_center_mean(deck_image: Any, row_index: int, slot: int) -> float | None:
    y = ROW_CARD_Y[row_index]
    x = int(round(CARD_X0 + CARD_STEP * slot))
    region = deck_image[y + 22 : y + 45, x + 18 : x + 44]
    if region.size == 0:
        return None
    return float(region.mean())


def resolve_hand_cards(
    hand: HandPanel, deck: DeckPanel, hand_image: Any, deck_image: Any
) -> list[tuple[str, str]]:
    """Identify each hand card's suit + rank using deck-page candidates.

    The hand page gives each card's rank and red/black colour; the deck page
    lists all cards by suit row. Same-rank candidates are narrowed by colour,
    then the hand-cursor overlay (lower centre brightness) breaks ties.
    """
    ranks: list[str | None]
    if hand.ranks:
        ranks = list(hand.ranks)
    elif hand.declared_count == 1 and hand.raw_ranks:
        ranks = [hand.raw_ranks[0]]
    else:
        ranks = []
    colors = list(hand.colors)
    if not colors and len(ranks) == 1:
        colors = ["R" if hand_card_is_red(hand_image) else "B"]
    hand_enchants = list(hand.enchants)
    used: set[tuple[str, int]] = set()
    result: list[tuple[str, str] | None] = [None] * len(ranks)
    for index, rank in enumerate(ranks):
        if rank is None:
            continue
        red = colors[index] == "R" if index < len(colors) else None
        same_rank: list[tuple[str, int]] = []
        for suit in SUIT_ROW_ORDER:
            for slot, slot_rank in enumerate(deck.rows.get(suit, [])):
                if slot_rank != rank or (suit, slot) in used:
                    continue
                same_rank.append((suit, slot))

        def deck_enchant(suit: str, slot: int) -> str:
            values = deck.enchants.get(suit, [])
            return values[slot] if slot < len(values) else ENCHANT_UNKNOWN

        # Colour is reliable on the bright hand page. If no same-colour
        # candidate exists, leave this card unresolved so the hand-overlay
        # fallback below can repair a misspelled/None deck-row slot; do NOT
        # accept an opposite-colour same-rank card (e.g. black 10 -> H10 when
        # the real card is in an OCR-missed column slot).
        same_color = list(same_rank)
        if red is not None:
            same_color = [item for item in same_color if (item[0] in ("D", "H")) == red]
        candidates = list(same_color)
        hand_enchant = hand_enchants[index] if index < len(hand_enchants) else None
        if hand_enchant not in (None, ENCHANT_UNKNOWN):
            if hand_enchant == "":
                # A normal hand card cannot be one of the noticeably coloured
                # enchantment cards; unknown deck slots (hand overlay) stay valid.
                normal_like = [
                    item for item in candidates if deck_enchant(*item) in ("", ENCHANT_UNKNOWN)
                ]
                if normal_like:
                    candidates = normal_like
            else:
                exact = [item for item in candidates if deck_enchant(*item) == hand_enchant]
                if exact:
                    candidates = exact
                elif len(candidates) > 1:
                    # Hand-page classification is less battle-tested; if no deck
                    # candidate agrees, fall back to rank+colour candidates.
                    pass
        if not candidates:
            candidates = list(same_color)
        if not candidates:
            continue
        if len(candidates) == 1:
            chosen = candidates[0]
        else:
            scored = []
            for suit, slot in candidates:
                mean = _card_center_mean(deck_image, SUIT_ROW_ORDER.index(suit), slot)
                if mean is not None:
                    scored.append((mean, suit, slot))
            scored.sort()
            chosen = (scored[0][1], scored[0][2]) if scored else candidates[0]
        used.add(chosen)
        result[index] = (chosen[0], rank)

    # Fallback for hand-overlay cards whose deck-row OCR rank was misread
    # (common for dimmed hand cards, e.g. Q read as 2 or a missing rank).
    # The hand page is bright and reliable for rank/colour; the corresponding
    # deck slot is almost always marked with unknown enchantment (the dark
    # hand-cursor overlay) and has lower centre brightness. Match remaining
    # hand cards to such unused slots, repair the deck row rank, then subtract
    # them normally so known_deck stays consistent.
    for index, rank in enumerate(ranks):
        if result[index] is not None or rank is None:
            continue
        red = colors[index] == "R" if index < len(colors) else None
        row_suits = [
            suit
            for suit in SUIT_ROW_ORDER
            if red is None or ((suit in ("D", "H")) == red)
        ]
        candidates: list[tuple[str, int, str | None, str, float | None]] = []
        for suit in row_suits:
            row = deck.rows.get(suit, [])
            enchants = deck.enchants.get(suit, [])
            for slot, slot_rank in enumerate(row):
                if (suit, slot) in used:
                    continue
                enchant = enchants[slot] if slot < len(enchants) else ENCHANT_UNKNOWN
                mean = _card_center_mean(deck_image, SUIT_ROW_ORDER.index(suit), slot)
                candidates.append((suit, slot, slot_rank, enchant, mean))
        if not candidates:
            continue

        def fallback_score(item: tuple[str, int, str | None, str, float | None]) -> tuple[float, ...]:
            _suit, _slot, slot_rank, enchant, mean = item
            return (
                0 if enchant == ENCHANT_UNKNOWN else 1,
                0 if slot_rank is None else 1,
                mean if mean is not None else 9999.0,
            )

        suit, slot, _old_rank, enchant, _mean = min(candidates, key=fallback_score)
        result[index] = (suit, rank)
        used.add((suit, slot))
        deck.rows[suit][slot] = rank
        hand_enchant = hand_enchants[index] if index < len(hand_enchants) else None
        if (
            enchant == ENCHANT_UNKNOWN
            and hand_enchant not in (None, ENCHANT_UNKNOWN)
            and suit in deck.enchants
            and slot < len(deck.enchants[suit])
        ):
            deck.enchants[suit][slot] = hand_enchant
    return [item for item in result if item is not None]


def resolve_hand_card(
    hand: HandPanel, deck: DeckPanel, hand_image: Any, deck_image: Any
) -> tuple[str, str] | None:
    """Backward-compatible single-card helper."""
    cards = resolve_hand_cards(hand, deck, hand_image, deck_image)
    return cards[0] if cards else None


def remove_hand_cards(
    deck: DeckPanel, hand_cards: Sequence[tuple[str, str]]
) -> dict[str, list[str]]:
    """Return remaining deck rows after subtracting the hand cards."""
    rows = {
        suit: [rank for rank in deck.rows.get(suit, []) if rank is not None]
        for suit in SUIT_ROW_ORDER
    }
    for suit, rank in hand_cards:
        if suit in rows and rank in rows[suit]:
            rows[suit].remove(rank)
    return rows


def remaining_deck_entries(
    deck: DeckPanel,
    hand_cards: Sequence[tuple[str, str]],
    hand_enchants: Sequence[str] | None = None,
) -> dict[str, list[dict[str, str]]]:
    """Remove hand cards from deck rows while preserving each card's enchantment.

    A hand card is identified by (suit, rank) and, when known, its enchantment.
    The hand-page reading breaks ties for duplicate cards: the hand-marked deck
    slot is usually classified as unknown due to the cursor overlay, so unknown
    slots are preferred for normal hand cards as well.
    """
    slots: dict[str, list[list[str]]] = {}
    for suit in SUIT_ROW_ORDER:
        enchants = deck.enchants.get(suit, [])
        relaxed = deck.relaxed_enchants.get(suit, [])
        row: list[list[str]] = []
        for index, rank in enumerate(deck.rows.get(suit, [])):
            if rank is None:
                continue
            enchant = enchants[index] if index < len(enchants) else ENCHANT_UNKNOWN
            relaxed_enchant = relaxed[index] if index < len(relaxed) else enchant
            row.append([rank, enchant, relaxed_enchant])
        slots[suit] = row
    enchants_arg = list(hand_enchants or [])
    for idx, (suit, rank) in enumerate(hand_cards):
        row = slots.get(suit, [])
        hand_enc = enchants_arg[idx] if idx < len(enchants_arg) else ENCHANT_UNKNOWN
        choices = [(i, item) for i, item in enumerate(row) if item[0] == rank]
        if choices:
            def score(item: tuple[int, list[str]]) -> int:
                enc = item[1][1]
                if hand_enc == "":
                    # Overlay slots read as unknown are the most likely match
                    # for a normal hand card, even when a same-rank normal copy
                    # also exists in the deck (e.g. several 7s from 7的引力).
                    if enc == ENCHANT_UNKNOWN:
                        return 0
                    return 1 if enc == "" else 2
                if hand_enc not in (None, ENCHANT_UNKNOWN):
                    if enc == hand_enc:
                        return 0
                    if enc == ENCHANT_UNKNOWN:
                        return 1
                    return 2
                return 0 if enc == ENCHANT_UNKNOWN else 1
            pick = min(choices, key=score)[0]
            row.pop(pick)
    return {
        suit: [
            {
                "rank": entry[0],
                # Strict classification keeps hand-overlay slots as "?" so they
                # can be matched/removed via the hand page. Once the hand cards
                # are removed, remaining unknown slots are darkened real
                # enchantments (e.g. 王国 dist 61, 回溯 dist 64); use the
                # relaxed classification for them.
                "enchant": (
                    entry[2] if entry[1] == ENCHANT_UNKNOWN else entry[1]
                ),
            }
            for entry in slots[suit]
        ]
        for suit in SUIT_ROW_ORDER
    }


_CATALOG_KEYS = {normalize_blessing_key(name): name for name in BLESSING_NAMES}
_CATALOG_KEYS.update({normalize_blessing_key("“" + name + "”"): name for name in BLESSING_NAMES})
# 2026-12-20 live frame 4/4 showed “变形” with the same description as the
# catalog's “变彩” (pick a suit, change a random deck card to it, +1 limit;
# repeated in shop). Treat it as the same canonical effect for the C# model.
_CATALOG_KEYS[normalize_blessing_key("变形")] = "“变彩”"


def blessing_scroll_thumb_end(image: Any) -> int | None:
    """Return the bottom y of the bright scrollbar thumb (720p), or None."""
    if image is None or getattr(image, "ndim", 0) != 3:
        return None
    height, width = image.shape[:2]
    if abs(width - 1280) > 5 or abs(height - 720) > 5:
        return None
    x, y, w, h = BLESSING_SCROLLBAR_ROI
    strip = image[y : y + h, x : x + w].astype("int32").mean(axis=2)
    bright = strip.max(axis=1) > 100
    best: tuple[int, int] | None = None
    start: int | None = None
    for index, value in enumerate(bright):
        if value and start is None:
            start = index
        elif not value and start is not None:
            if best is None or index - start > best[1] - best[0]:
                best = (start, index)
            start = None
    if start is not None and (best is None or len(bright) - start > best[1] - best[0]):
        best = (start, len(bright))
    if best is None:
        return None
    return int(y + best[1] - 1)


def needs_blessing_scroll(image: Any) -> bool:
    """True when the blessing list thumb stops above the bottom (more rows)."""
    end = blessing_scroll_thumb_end(image)
    return end is not None and end < BLESSING_SCROLL_END_Y


def merge_blessing_panels(panels: Sequence[BlessingPanel]) -> BlessingPanel:
    """Union names across scrolled pages, preserving first-seen order."""
    merged = BlessingPanel(pages=len(panels))
    if not panels:
        return merged
    merged.declared_count = panels[0].declared_count
    merged.max_regular = panels[0].max_regular
    merged.additional_count = panels[0].additional_count
    for panel in panels:
        for name in panel.names:
            if name not in merged.names:
                merged.names.append(name)
    expected = (merged.declared_count or 0) + (merged.additional_count or 0)
    if expected > 0 and len(merged.names) < expected:
        merged.warnings.append(
            f"祝福声明 {merged.declared_count}+{merged.additional_count} 个，滚动合并后只匹配到 "
            f"{len(merged.names)} 个: {merged.names}"
        )
    return merged


def read_blessing_panel(
    ocr: MaaOcr, image: Any, *, check_count: bool = True
) -> BlessingPanel:
    """Parse 常规祝福 n/4 + blessing names from the name column."""
    panel = BlessingPanel()
    count_items = _read_roi(ocr, image, BLESSING_COUNT_ROI, scale=2)
    count_text = " ".join(item.text for item in count_items)
    match = re.search(r"(\d+)\s*/\s*4", count_text)
    if match:
        panel.declared_count = int(match.group(1))
    else:
        panel.warnings.append(f"未能解析 常规祝福 n/4（OCR: {count_text!r}）")
    extra_match = re.search(r"附加祝福\D{0,12}(\d+)", count_text)
    if extra_match:
        panel.additional_count = int(extra_match.group(1))

    name_region = _pixels(BLESSING_NAME_REGION, image.shape[1], image.shape[0])
    name_crop, _, _ = crop_upscaled(image, name_region, scale=2)
    name_items = ocr.recognize(name_crop)
    for item in sorted(name_items, key=lambda it: (it.box[1], it.box[0])):
        if item.score is not None and item.score < 0.7:
            continue
        key = normalize_blessing_key(item.text)
        canonical = _CATALOG_KEYS.get(key)
        if canonical is not None and canonical not in panel.names:
            panel.names.append(canonical)
    expected = (panel.declared_count or 0) + (panel.additional_count or 0)
    if check_count and expected > 0 and len(panel.names) < expected:
        panel.warnings.append(
            f"祝福声明 {panel.declared_count}+{panel.additional_count} 个，名称列匹配到 "
            f"{len(panel.names)} 个: {panel.names}"
        )
    return panel


__all__ = [
    "BLESSING_COUNT_ROI",
    "BLESSING_NAME_REGION",
    "BLESSING_SCROLLBAR_ROI",
    "blessing_scroll_thumb_end",
    "CARD_RANK_ROI",
    "DECK_TOTAL_ROI",
    "HAND_RANK_ROI",
    "ROW_COUNT_ROIS",
    "DeckPanel",
    "BlessingPanel",
    "HandPanel",
    "SUIT_ROW_ORDER",
    "normalize_blessing_key",
    "merge_blessing_panels",
    "needs_blessing_scroll",
    "read_blessing_panel",
    "read_deck_panel",
    "read_hand_panel",
    "remaining_deck_entries",
    "resolve_hand_cards",
]
