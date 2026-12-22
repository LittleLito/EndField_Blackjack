"""Fast OCR reader for the four-player decision board (1280x720 reference).

Calibrated on real training-mode frames (2026-12-19):
* four score boxes: top, left, right, self
* limit label directly below each score
* countdown number at the centre
* bottom-left 停牌 and bottom-right 抽牌 buttons
* optional 爆牌概率 percentage

Full-screen OCR missed some cold-coloured score digits; cropping each small ROI
and upscaling 3x made all scores/limits/timer read at score 1.0 (checked on a
real decision frame). This reader is deliberately pinned to that calibrated
layout; when the UI resolution changes it scales the reference ROIs.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Sequence

from .vision import MaaOcr, OcrItem, analyze_image_bgr, load_image_bgr, temporary_tk_controller

REFERENCE_WIDTH = 1280
REFERENCE_HEIGHT = 720
# x, y, w, h in 1280x720 screenshot coordinates.
DEFAULT_ROIS: dict[str, tuple[int, int, int, int]] = {
    "header": (125, 3, 270, 54),
    "score_top": (585, 195, 85, 55),
    "limit_top": (570, 248, 140, 35),
    "score_left": (480, 292, 80, 55),
    "limit_left": (445, 354, 140, 35),
    "score_right": (720, 292, 80, 55),
    "limit_right": (690, 352, 140, 35),
    "score_self": (600, 392, 80, 55),
    "limit_self": (560, 442, 150, 40),
    "status_top": (600, 143, 120, 42),
    "status_left": (340, 315, 115, 45),
    "status_right": (865, 315, 115, 45),
    "timer": (575, 315, 130, 42),
    "stand_button": (0, 645, 260, 75),
    "draw_button": (1020, 645, 260, 75),
    "bust_probability": (1020, 592, 220, 62),
}


@dataclass
class BoardSnapshot:
    width: int
    height: int
    round_no: int | None = None
    turn_no: int | None = None
    timer: int | None = None
    scores: dict[str, int | None] = field(default_factory=dict)
    limits: dict[str, int | None] = field(default_factory=dict)
    statuses: dict[str, str] = field(default_factory=dict)
    buttons: dict[str, dict[str, Any]] = field(default_factory=dict)
    bust_percent: float | None = None
    is_decision_screen: bool = False
    quick: bool = False
    timings_ms: dict[str, float] = field(default_factory=dict)
    raw_roi_text: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "round_no": self.round_no,
            "turn_no": self.turn_no,
            "timer": self.timer,
            "scores": self.scores,
            "limits": self.limits,
            "statuses": self.statuses,
            "buttons": self.buttons,
            "bust_percent": self.bust_percent,
            "is_decision_screen": self.is_decision_screen,
            "quick": self.quick,
            "timings_ms": self.timings_ms,
            "warnings": self.warnings,
            "raw_roi_text": self.raw_roi_text,
        }

    @property
    def self_score(self) -> int | None:
        return self.scores.get("self")

    @property
    def self_limit(self) -> int | None:
        return self.limits.get("self")


def _plain(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _number(text: str) -> int | None:
    match = re.search(r"\d+", text)
    return int(match.group(0)) if match else None


def _status_from_text(text: str) -> str | None:
    value = _plain(text)
    if "爆牌" in value:
        return "bust"
    if "停牌" in value:
        return "stand"
    if "决策完成" in value:
        return "active"
    if "淘汰" in value or "出局" in value:
        return "bust"
    return None


def _scale_roi(roi: tuple[int, int, int, int], width: int, height: int) -> tuple[int, int, int, int]:
    sx, sy = width / REFERENCE_WIDTH, height / REFERENCE_HEIGHT
    x, y, w, h = roi
    return int(round(x * sx)), int(round(y * sy)), int(round(w * sx)), int(round(h * sy))


def crop_upscaled(image: Any, roi: tuple[int, int, int, int], scale: int = 3) -> tuple[Any, tuple[int, int, int, int], float]:
    """Crop a BGR ndarray ROI and upscale it with Lanczos; returns (bgr, roi, actual_scale)."""
    from PIL import Image
    import numpy as np

    x, y, w, h = (max(0, int(v)) for v in roi)
    x2, y2 = min(int(image.shape[1]), x + w), min(int(image.shape[0]), y + h)
    if x2 <= x or y2 <= y:
        raise ValueError(f"无效 ROI: {roi}，图像 {image.shape[1]}x{image.shape[0]}")
    rgb = image[y:y2, x:x2, ::-1]
    pil = Image.fromarray(rgb)
    real_scale = float(scale)
    if scale > 1:
        pil = pil.resize((pil.width * scale, pil.height * scale), Image.Resampling.LANCZOS)
    arr = np.asarray(pil)[:, :, ::-1].copy()
    return arr, (x, y, x2 - x, y2 - y), real_scale


def _unscale_item(item: OcrItem, origin: tuple[int, int], scale: float) -> OcrItem:
    x, y, w, h = item.box
    return OcrItem(
        text=item.text,
        score=item.score,
        box=(
            int(round(origin[0] + x / scale)),
            int(round(origin[1] + y / scale)),
            int(round(w / scale)),
            int(round(h / scale)),
        ),
    )


class BoardRecognizer:
    """OCR the decision board ROIs with a connected MaaOcr instance."""

    def __init__(self, ocr: MaaOcr, *, rois: dict[str, tuple[int, int, int, int]] | None = None) -> None:
        self.ocr = ocr
        self.rois = dict(ROIS if rois is None else rois)
        self._last_image: Any = None
        self._last_dimensions: tuple[int, int] | None = None

    def _read_roi(self, image: Any, key: str, *, scale: int = 3) -> tuple[list[OcrItem], float]:
        t0 = time.perf_counter()
        roi = _scale_roi(self.rois[key], image.shape[1], image.shape[0])
        crop, origin, actual_scale = crop_upscaled(image, roi, scale=scale)
        items = self.ocr.recognize(crop)
        mapped = [_unscale_item(item, origin, actual_scale) for item in items]
        return mapped, (time.perf_counter() - t0) * 1000.0

    def recognize(self, image: Any) -> BoardSnapshot:
        height, width = int(image.shape[0]), int(image.shape[1])
        snapshot = BoardSnapshot(width=width, height=height)
        raw: dict[str, list[dict[str, Any]]] = {}
        timings: dict[str, float] = {}

        def read(key: str, *, scale: int = 3) -> list[OcrItem]:
            try:
                items, elapsed = self._read_roi(image, key, scale=scale)
            except Exception as error:  # noqa: BLE001
                snapshot.warnings.append(f"OCR {key} 失败: {type(error).__name__}: {error}")
                return []
            timings[key] = round(timings.get(key, 0.0) + elapsed, 2)
            raw[key] = [item.to_dict() for item in items]
            return items

        header = read("header", scale=2)
        header_text = " ".join(_plain(item.text) for item in header)
        round_match = re.search(r"(\d+)\s*轮", header_text)
        turn_match = re.search(r"第\s*(\d+)\s*回合", header_text)
        snapshot.round_no = int(round_match.group(1)) if round_match else None
        snapshot.turn_no = int(turn_match.group(1)) if turn_match else None

        for name in ("top", "left", "right", "self"):
            score_items = read(f"score_{name}", scale=3)
            limit_items = read(f"limit_{name}", scale=3)
            score = None
            for item in sorted(score_items, key=lambda it: -(it.score or 0)):
                if item.text.strip() and (item.score is None or item.score >= 0.5):
                    value = _number(item.text)
                    if value is not None:
                        score = value
                        break
            limit = None
            for item in sorted(limit_items, key=lambda it: -(it.score or 0)):
                text = _plain(item.text)
                match = re.search(r"(?:点数上限|點數上限|上限)[^\d]{0,3}(\d+)", text)
                if match:
                    limit = int(match.group(1))
                    break
            snapshot.scores[name] = score
            snapshot.limits[name] = limit
            if score is None:
                snapshot.warnings.append(f"未能从 OCR 解析 {name} 分数")
            if limit is None:
                snapshot.warnings.append(f"未能从 OCR 解析 {name} 点数上限")

        timer_items = read("timer", scale=3)
        for item in sorted(timer_items, key=lambda it: -(it.score or 0)):
            value = _number(item.text)
            if value is not None and value <= 60:
                snapshot.timer = value
                break

        # Buttons: use the calibrated ROI crops (faster/more reliable than full-frame OCR).
        for action, key in (("draw", "draw_button"), ("stand", "stand_button")):
            items = read(key, scale=2)
            candidates = []
            for item in items:
                text = _plain(item.text)
                if (text == action_text(action)) or (text.endswith(action_text(action)) and len(text) <= 4):
                    if item.score is None or item.score >= 0.8:
                        candidates.append(item)
            if candidates:
                best = max(candidates, key=lambda it: it.score or 0.0)
                x, y, w, h = best.box
                snapshot.buttons[action] = {
                    "x": x + w // 2, "y": y + h // 2,
                    "box": list(best.box), "text": best.text, "score": best.score,
                }
            else:
                snapshot.warnings.append(f"未在 {key} ROI 中识别到 {action_text(action)} 按钮")

        bust_items = read("bust_probability", scale=2)
        for item in bust_items:
            match = re.search(r"(\d+(?:\.\d+)?)\s*%", _plain(item.text))
            if match:
                snapshot.bust_percent = float(match.group(1))
                break

        # Player status badges appear over each opponent's hand: 决策完成
        # (active, has acted this turn), 停牌 (standing), 爆牌 (bust).
        # This matters for mid-round decisions; at a fresh round start all are
        # normally active/决策完成.
        statuses = {"self": "active", "top": "active", "left": "active", "right": "active"}
        for name in ("top", "left", "right"):
            try:
                items = read(f"status_{name}", scale=2)
            except Exception:  # noqa: BLE001
                items = []
            for item in sorted(items, key=lambda it: -(it.score or 0)):
                parsed = _status_from_text(item.text)
                if parsed is not None:
                    statuses[name] = parsed
                    break
        snapshot.statuses = statuses

        snapshot.timings_ms = timings
        snapshot.raw_roi_text = raw
        snapshot.is_decision_screen = bool(snapshot.buttons.get("draw") or snapshot.buttons.get("stand")) and (
            snapshot.timer is not None or bool(snapshot.buttons)
        )
        return snapshot

    def recognize_quick(self, image: Any) -> BoardSnapshot:
        """Fast path for auto-decide: only header, timer and status badges.

        Scores/limits are read more reliably from the info-panel sidebars;
        buttons are not needed because the action coordinates are calibrated.
        Skipping the 11 score/limit/button/bust OCRs saves ~0.8s inside the
        20s decision window while keeping the mid-round status inputs.
        """
        height, width = int(image.shape[0]), int(image.shape[1])
        snapshot = BoardSnapshot(width=width, height=height, quick=True)
        raw: dict[str, list[dict[str, Any]]] = {}
        timings: dict[str, float] = {}

        def read(key: str, *, scale: int = 3) -> list[OcrItem]:
            try:
                items, elapsed = self._read_roi(image, key, scale=scale)
            except Exception as error:  # noqa: BLE001
                snapshot.warnings.append(f"OCR {key} 失败: {type(error).__name__}: {error}")
                return []
            timings[key] = round(timings.get(key, 0.0) + elapsed, 2)
            raw[key] = [item.to_dict() for item in items]
            return items

        header = read("header", scale=2)
        header_text = " ".join(_plain(item.text) for item in header)
        round_match = re.search(r"(\d+)\s*轮", header_text)
        turn_match = re.search(r"第\s*(\d+)\s*回合", header_text)
        snapshot.round_no = int(round_match.group(1)) if round_match else None
        snapshot.turn_no = int(turn_match.group(1)) if turn_match else None

        timer_items = read("timer", scale=3)
        for item in sorted(timer_items, key=lambda it: -(it.score or 0)):
            value = _number(item.text)
            if value is not None and value <= 60:
                snapshot.timer = value
                break

        statuses = {"self": "active", "top": "active", "left": "active", "right": "active"}
        for name in ("top", "left", "right"):
            for item in sorted(read(f"status_{name}", scale=2), key=lambda it: -(it.score or 0)):
                parsed = _status_from_text(item.text)
                if parsed is not None:
                    statuses[name] = parsed
                    break
        snapshot.statuses = statuses
        snapshot.timings_ms = timings
        snapshot.raw_roi_text = raw
        snapshot.is_decision_screen = snapshot.timer is not None
        return snapshot


def action_text(action: str) -> str:
    return "抽牌" if action == "draw" else "停牌"


def recognize_board_with_ocr(ocr: MaaOcr, image: Any) -> BoardSnapshot:
    return BoardRecognizer(ocr).recognize(image)


def recognize_board_from_image(image: Any) -> BoardSnapshot:
    """One-shot convenience for a standalone screenshot (uses a temporary Tk controller)."""
    with temporary_tk_controller() as controller:
        ocr = MaaOcr(controller)
        return BoardRecognizer(ocr).recognize(image)


def recognize_board_from_file(path: str) -> BoardSnapshot:
    return recognize_board_from_image(load_image_bgr(path))


__all__ = [
    "BoardRecognizer",
    "BoardSnapshot",
    "DEFAULT_ROIS",
    "ROIS",
    "action_text",
    "crop_upscaled",
    "recognize_board_from_file",
    "recognize_board_from_image",
    "recognize_board_with_ocr",
]

# Alias used in tests/logs.
ROIS = DEFAULT_ROIS
