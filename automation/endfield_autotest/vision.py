"""OCR-based screen analysis helpers (MaaFramework Tasker + MaaEnd OCR models).

The battle UI has not been calibrated yet, but the OCR path and several
invariants have been verified on public screenshots:

* draw / stand buttons contain the texts 抽牌 / 停牌
* HUD labels 点数上限 / 额外点数 / 巫术祝福 / 牌库 / 萝卜点 are recognized
* the game also shows a 爆牌机率 hint (which deliberately ignores blessings)

Everything here is layout-tolerant: labels are found by text, and values are
matched to the nearest numeric box. This gives a starting point for declaring
ROIs once a real full-screen capture is available.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Sequence

AUTOMATION_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OCR_MODEL_DIR = Path(r"C:\D\Games\MaaEnd-win-x86_64-v2.23.0\resource\model\ocr")
DEFAULT_MAA_OPTION_DIR = AUTOMATION_ROOT / ".maa_runtime" / "ocr"
TEMP_TK_TITLE = "EndfieldAutoTest OCR Host"

# Vocabulary variants (simplified / traditional; OCR may drop punctuation).
LIMIT_LABELS = ("点数上限", "點數上限")
EXTRA_LABELS = ("额外点数", "額外點數")
BLESSING_LABELS = ("巫术祝福", "巫術祝福")
DECK_LABELS = ("牌库", "牌庫")
RADISH_LABELS = ("萝卜点", "蘿蔔點")
BUST_LABELS = ("爆牌机率", "爆牌概率")


@dataclass(frozen=True)
class OcrItem:
    text: str
    score: float | None
    box: tuple[int, int, int, int]  # x, y, width, height (image pixels)

    @property
    def center(self) -> tuple[int, int]:
        x, y, w, h = self.box
        return x + w // 2, y + h // 2

    @property
    def right(self) -> int:
        return self.box[0] + self.box[2]

    @property
    def bottom(self) -> int:
        return self.box[1] + self.box[3]

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "score": self.score, "box": list(self.box)}


@dataclass
class ScreenAnalysis:
    width: int
    height: int
    items: list[OcrItem] = field(default_factory=list)
    hud: dict[str, Any] = field(default_factory=dict)
    buttons: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "ocr_count": len(self.items),
            "hud": self.hud,
            "buttons": self.buttons,
            "warnings": self.warnings,
            "items": [item.to_dict() for item in self.items],
        }


def _normalize_box(box: Any) -> tuple[int, int, int, int]:
    if hasattr(box, "x"):
        return int(box.x), int(box.y), int(box.width), int(box.height)
    values = list(box)
    if len(values) != 4:
        raise ValueError(f"无法解析 OCR box: {box!r}")
    return int(values[0]), int(values[1]), int(values[2]), int(values[3])


class MaaOcr:
    """Bind MaaFramework Resource(Tasker) to an existing Win32 controller.

    ``controller`` must be a live ``maa.controller.Win32Controller`` (e.g.
    ``Win32Session.controller``). The caller owns it.
    """

    def __init__(
        self,
        controller: Any,
        *,
        model_dir: str | os.PathLike[str] | None = None,
        option_dir: str | os.PathLike[str] | None = None,
    ) -> None:
        self.model_dir = Path(
            model_dir or os.environ.get("ENDFIELD_OCR_MODEL_DIR") or DEFAULT_OCR_MODEL_DIR
        )
        if not self.model_dir.is_dir():
            raise FileNotFoundError(
                f"OCR 模型目录不存在: {self.model_dir}。请设置 ENDFIELD_OCR_MODEL_DIR，"
                "或确认 MaaEnd 的 resource/model/ocr 存在。"
            )
        # Import after maa_io has chosen the framework DLL directory.
        from maa.pipeline import JOCR, JRecognitionType
        from maa.resource import Resource
        from maa.tasker import Tasker
        from maa.toolkit import Toolkit

        Toolkit.init_option(str(option_dir or os.environ.get("ENDFIELD_MAA_OPTION_DIR") or DEFAULT_MAA_OPTION_DIR))
        self._jocr = JOCR
        self._reco_type = JRecognitionType.OCR
        self.resource = Resource()
        job = self.resource.post_ocr_model(str(self.model_dir))
        job.wait()
        if not job.succeeded:
            raise RuntimeError(f"MaaFramework OCR 模型加载失败: {self.model_dir}")
        self.tasker = Tasker()
        if not self.tasker.bind(self.resource, controller) or not self.tasker.inited:
            raise RuntimeError("MaaFramework Tasker 绑定失败（Resource/Controller 无效）")
        self._controller = controller

    def recognize(
        self,
        image: Any,
        *,
        roi: tuple[int, int, int, int] | None = None,
        expected: Sequence[str] | None = None,
        threshold: float = 0.3,
    ) -> list[OcrItem]:
        """Run OCR on a BGR ndarray (as returned by MaaFW) and return all text boxes."""
        if image is None or getattr(image, "size", 0) == 0:
            raise ValueError("OCR 输入为空图像")
        height, width = image.shape[:2]
        box = roi if roi and roi[2] > 0 and roi[3] > 0 else (0, 0, int(width), int(height))
        jocr = self._jocr(roi=tuple(int(v) for v in box), expected=list(expected or []))
        # jocr.threshold / fields are mutable dataclass fields; keep default behavior
        # unless the caller needs a stricter filter.
        try:
            jocr.threshold = threshold  # type: ignore[attr-defined]
        except Exception:
            pass
        job = self.tasker.post_recognition(self._reco_type, jocr, image)
        job.wait()
        if not job.succeeded:
            raise RuntimeError("MaaFramework OCR 识别任务失败")
        detail = job.get()
        if detail is None:
            return []
        items: list[OcrItem] = []
        seen: set[tuple[str, tuple[int, int, int, int]]] = set()
        for node in getattr(detail, "nodes", []):
            reco = getattr(node, "recognition", None)
            if reco is None:
                continue
            for result in getattr(reco, "all_results", []) or []:
                text = str(getattr(result, "text", "") or "").strip()
                if not text:
                    continue
                raw_box = getattr(result, "box", None)
                if raw_box is None:
                    continue
                ocr_box = _normalize_box(raw_box)
                score_raw = getattr(result, "score", None)
                score = float(score_raw) if score_raw is not None else None
                key = (text, ocr_box)
                if key in seen:
                    continue
                seen.add(key)
                items.append(OcrItem(text, score, ocr_box))
        items.sort(key=lambda item: (item.box[1], item.box[0]))
        return items


@contextlib.contextmanager
def temporary_tk_controller() -> Iterator[Any]:
    """A disposable Win32 controller for static-image OCR (no game needed).

    Yields the connected ``maa.controller.Win32Controller`` from a temporary Tk
    window, because ``Tasker.bind`` requires a controller even though
    ``post_recognition(image=...)`` supplies the screenshot directly.
    """
    from .maa_io import Win32Session, list_windows

    title = f"{TEMP_TK_TITLE} {uuid.uuid4().hex[:8]}"
    child_code = (
        "import tkinter as tk; r=tk.Tk(); r.title(%r); r.geometry('320x200+60+60'); "
        "r.after(120000, r.destroy); r.mainloop()" % title
    )
    child = subprocess.Popen([sys.executable, "-c", child_code])
    session: Any = None
    try:
        target = None
        for _ in range(80):
            target = next((item for item in list_windows() if item.window_name == title), None)
            if target is not None:
                break
            time.sleep(0.15)
        if target is None:
            raise RuntimeError("无法创建 OCR 用的临时 Tk 窗口")
        session = Win32Session(target.hwnd, capture_method="FramePool", input_method="PostMessage")
        session.connect()
        yield session.controller
    finally:
        if session is not None:
            session.close()
        child.terminate()
        try:
            child.wait(timeout=3)
        except Exception:
            child.kill()


def load_image_bgr(path: str | os.PathLike[str]) -> Any:
    from PIL import Image
    import numpy as np

    image = Image.open(path).convert("RGB")
    return np.asarray(image)[:, :, ::-1].copy()


def annotate_image(image_bgr: Any, items: Sequence[OcrItem], path: str | os.PathLike[str]) -> Path:
    """Draw OCR boxes and indices; return the saved path.

    Chinese labels may depend on a system CJK font; if unavailable, only
    rectangles and numbers are drawn.
    """
    from PIL import Image, ImageDraw, ImageFont

    rgb = image_bgr[:, :, ::-1].copy()
    image = Image.fromarray(rgb)
    draw = ImageDraw.Draw(image)
    font = None
    for candidate in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ):
        try:
            font = ImageFont.truetype(candidate, 14)
            break
        except OSError:
            continue
    for index, item in enumerate(items):
        x, y, w, h = item.box
        draw.rectangle((x, y, x + w, y + h), outline=(255, 64, 64), width=2)
        label = f"{index}:{item.text}"
        if font is not None:
            draw.text((x, max(0, y - 16)), label, fill=(255, 235, 0), font=font)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target)
    return target


def _strip(text: str) -> str:
    return re.sub(r"\s+", "", text)


_VARIANT_TRANSLATION = str.maketrans(
    {
        "點": "点", "數": "数", "額": "额", "蘿": "萝", "蔔": "卜", "葡": "卜",
        "萄": "卜", "術": "术", "庫": "库", "機": "机", "輪": "轮", "場": "场",
        "對": "对", "戰": "战", "張": "张", "選": "选", "擇": "择",
    }
)


def _normalize(text: str) -> str:
    """Normalize traditional/OCR variants and strip whitespace/punctuation."""
    compact = _strip(text).translate(_VARIANT_TRANSLATION)
    return re.sub(r"^[·•\-—]+|[：:。.!！]+$", "", compact)


def _is_label(item: OcrItem, labels: Sequence[str]) -> bool:
    text = _normalize(item.text)
    return any(text == _normalize(label) for label in labels)


def _contains_any(text: str, labels: Sequence[str]) -> bool:
    compact = _normalize(text)
    return any(_normalize(label) in compact for label in labels)


def _nearest_value(items: Sequence[OcrItem], label: OcrItem, pattern: re.Pattern[str]) -> OcrItem | None:
    """Closest OCR box matching value pattern to the right of or below a label."""
    candidates: list[tuple[float, OcrItem]] = []
    for item in items:
        if item is label or not pattern.search(_normalize(item.text)):
            continue
        ix, iy = item.center
        # Value boxes are either to the right of the label or directly below
        # it. A value may extend slightly to the left (e.g. 1/4 under 巫術祝福),
        # so allow its center to start near the label's left edge.
        if ix < label.box[0] - 10 or iy < label.box[1] - 8:
            continue
        # Prefer boxes that share the label's row or column; score by the edge
        # gap so a value from an unrelated card description is rejected later.
        dx = max(0, item.box[0] - label.right)
        dy = max(0, item.box[1] - label.bottom)
        distance = (dx * dx + dy * dy) ** 0.5
        candidates.append((distance, item))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[0][1]


def parse_hud(items: Sequence[OcrItem], *, width: int | None = None, height: int | None = None) -> dict[str, Any]:
    """Extract HUD values from OCR text boxes.

    Matches the labels observed on the shop HUD screenshot:
    点数上限 / 额外点数 / 巫术祝福 / 牌库 / 萝卜点 / 第 N 轮.
    This is intentionally generic and reports source boxes so calibration can
    tighten it without changing callers.
    """
    number = re.compile(r"^\d+$")
    fraction = re.compile(r"^\d+\s*/\s*\d+$")
    round_pattern = re.compile(r"(\d+)\s*[轮輪]")
    result: dict[str, Any] = {}
    extent = min(width or 1209, height or 596)
    max_value_distance = max(45.0, 0.08 * extent)
    for key, labels, pattern in (
        ("limit", LIMIT_LABELS, number),
        ("extra", EXTRA_LABELS, number),
        ("blessing_count", BLESSING_LABELS, fraction),
        ("deck_count", DECK_LABELS, number),
        ("radish", RADISH_LABELS, fraction),
    ):
        candidates: list[tuple[float, OcrItem, OcrItem]] = []
        for label in (item for item in items if _is_label(item, labels)):
            value = _nearest_value(items, label, pattern)
            if value is None:
                continue
            lx, ly = label.center
            vx, vy = value.center
            distance = ((max(0, vx - label.right)) ** 2 + (max(0, vy - label.bottom)) ** 2) ** 0.5
            # HUD values are close to their labels; reject a number from a card
            # description appearing elsewhere on screen.
            if distance <= max_value_distance:
                candidates.append((distance, label, value))
        if not candidates:
            continue
        _, label, value = min(candidates, key=lambda pair: pair[0])
        raw = _normalize(value.text)
        if key in ("limit", "extra", "deck_count"):
            result[key] = int(raw)
        elif key == "blessing_count":
            a, b = raw.split("/")
            result[key] = {"current": int(a), "max": int(b)}
        elif key == "radish":
            a, b = raw.split("/")
            result[key] = {"current": int(a), "max": int(b)}
        result.setdefault("source", {})[key] = {
            "label": label.to_dict(),
            "value": value.to_dict(),
        }
    for item in items:
        match = round_pattern.search(_normalize(item.text))
        if match and "round" not in result:
            result["round"] = int(match.group(1))
            result.setdefault("source", {})["round"] = item.to_dict()
    bust_label = next((item for item in items if _is_label(item, BUST_LABELS)), None)
    if bust_label is not None:
        pct = next(
            (item for item in items if re.search(r"\d+(?:\.\d+)?\s*%", item.text)),
            None,
        )
        if pct is not None:
            result["bust_percent"] = float(re.search(r"\d+(?:\.\d+)?", pct.text).group(0))
            result.setdefault("source", {})["bust_percent"] = {"label": bust_label.to_dict(), "value": pct.to_dict()}
    return result


def locate_buttons(items: Sequence[OcrItem]) -> dict[str, dict[str, Any]]:
    """Find action buttons by their visible text (draw/stand)."""
    result: dict[str, dict[str, Any]] = {}
    for action, patterns in (("draw", ("抽牌",)), ("stand", ("停牌",))):
        candidates = []
        for item in items:
            text = _normalize(item.text)
            text = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", text)
            if not any(text == pattern or (text.endswith(pattern) and len(text) <= 4) for pattern in patterns):
                continue
            if item.score is not None and item.score < 0.8:
                continue
            candidates.append(item)
        if not candidates:
            continue
        best = max(candidates, key=lambda item: (item.score or 0.0, item.box[2] * item.box[3]))
        x, y = best.center
        result[action] = {"x": x, "y": y, "box": list(best.box), "text": best.text, "score": best.score}
    return result


def analyze_items(items: Sequence[OcrItem], width: int, height: int) -> ScreenAnalysis:
    buttons = locate_buttons(items)
    hud = parse_hud(items, width=width, height=height)
    warnings: list[str] = []
    if not buttons:
        warnings.append("没有在 OCR 文字中找到“抽牌”或“停牌”按钮；请确认当前是决策界面。")
    if not hud:
        warnings.append("没有解析到 HUD 数值；可能 ROI/语言不同或界面处于动画中。")
    return ScreenAnalysis(width=int(width), height=int(height), items=list(items), hud=hud, buttons=buttons, warnings=warnings)


def analyze_image_bgr(image_bgr: Any, controller: Any, *, model_dir: str | None = None) -> ScreenAnalysis:
    height, width = image_bgr.shape[:2]
    ocr = MaaOcr(controller, model_dir=model_dir)
    items = ocr.recognize(image_bgr)
    return analyze_items(items, width, height)


def analyze_static_image(path: str | os.PathLike[str], *, model_dir: str | None = None) -> tuple[ScreenAnalysis, Any]:
    """Analyze a standalone image using a disposable Tk controller; returns (analysis, image_bgr)."""
    image = load_image_bgr(path)
    with temporary_tk_controller() as controller:
        analysis = analyze_image_bgr(image, controller, model_dir=model_dir)
    return analysis, image


__all__ = [
    "DEFAULT_OCR_MODEL_DIR",
    "MaaOcr",
    "OcrItem",
    "ScreenAnalysis",
    "analyze_image_bgr",
    "analyze_items",
    "analyze_static_image",
    "annotate_image",
    "load_image_bgr",
    "locate_buttons",
    "parse_hud",
    "temporary_tk_controller",
]
