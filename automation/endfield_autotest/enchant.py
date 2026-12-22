"""Card-enchantment recognition from face background colour/pattern.

The four enchantments do not carry text; the game tints/patterns the whole card
face while keeping rank and suit ink. Reference crops (720p) supplied by the
user live in ``automation/reference/enchant/``:

* 正常 — near-white/very light blue paper
* 黄金 — gold/yellow background
* 多彩 — pastel pink/blue gradient
* 王国 — sky-blue background with a grey crown top-right
* 回溯 — grey background with concentric rings

We classify from *background* pixels only, masking out dark ink and saturated
magenta/red ink (rank and hearts/diamonds). On real deck-page frames from
``auto-20261219-c`` the background mean vectors match the reference means
almost exactly, so a nearest-reference centroid classifier is sufficient. Hand
cards are rendered brighter/larger than deck rows, so a chroma/brightness rule
set is used there. Unknown results are represented as ``"?"``; the collector
overrides hand-marked deck slots using the corresponding hand-page result.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

AUTOMATION_ROOT = Path(__file__).resolve().parent.parent
REFERENCE_DIR = AUTOMATION_ROOT / "reference" / "enchant"
REFERENCE_FILES = {
    "正常": "",
    "回溯": "回溯",
    "多彩": "多彩",
    "王国": "王国",
    "黄金": "黄金",
}
VALID_ENCHANTS = ("", "多彩", "黄金", "回溯", "王国")
UNKNOWN = "?"


@dataclass(frozen=True)
class EnchantPrediction:
    enchant: str  # "", one of four names, or "?" (unknown)
    label: str
    best_distance: float | None = None
    margin: float | None = None
    mean_rgb: tuple[float, float, float] | None = None
    background_pixels: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "enchant": self.enchant,
            "label": self.label,
            "best_distance": self.best_distance,
            "margin": self.margin,
            "mean_rgb": list(self.mean_rgb) if self.mean_rgb else None,
            "background_pixels": self.background_pixels,
        }


def background_stats_rgb(image_rgb: Any) -> tuple[np.ndarray, np.ndarray, int] | None:
    """Return (mean RGB, std RGB, pixel count) for non-ink background pixels."""
    arr = np.asarray(image_rgb).astype("int16")
    if arr.ndim != 3 or arr.shape[2] < 3:
        return None
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    mx = arr[:, :, :3].max(axis=2)
    # Dark ink (spades/clubs, black numerals) and saturated magenta/red ink
    # (hearts/diamonds). Gold background has G ~150-180, so require G<105 to
    # keep it out of the red-ink mask.
    ink = (mx < 105) | ((r > 150) & (g < 105) & (r > g + 55) & (r > b + 25))
    bg = arr[:, :, :3][~ink]
    if bg.shape[0] < 50:
        return None
    return bg.mean(axis=0), bg.std(axis=0), int(bg.shape[0])


@lru_cache(maxsize=1)
def _reference_features() -> tuple[tuple[str, str, np.ndarray], ...]:
    entries: list[tuple[str, str, np.ndarray]] = []
    for filename, enchant in REFERENCE_FILES.items():
        path = REFERENCE_DIR / f"{filename}.png"
        if not path.is_file():
            continue
        from PIL import Image

        arr = np.asarray(Image.open(path).convert("RGB"))
        stats = background_stats_rgb(arr)
        if stats is None:
            continue
        entries.append((filename, enchant, stats[0]))
    if not entries:
        raise FileNotFoundError(f"未找到附术参考图: {REFERENCE_DIR}")
    return tuple(entries)


def _mean_rgb_to_dict(mean: np.ndarray | None) -> tuple[float, float, float] | None:
    if mean is None:
        return None
    return float(mean[0]), float(mean[1]), float(mean[2])


def _classify_hand_rules(mean: np.ndarray) -> EnchantPrediction:
    """Rule-based classification for the brighter, larger hand-page card art."""
    r, g, b = (float(mean[0]), float(mean[1]), float(mean[2]))
    chroma = max(r, g, b) - min(r, g, b)
    brightness = (r + g + b) / 3.0
    if r - b > 55 and g - b > 25 and r > g:
        label, label_cn = "gold", "黄金"
    elif b - r > 30 and g - r > 20:
        label, label_cn = "kingdom", "王国"
    elif b - r > 12 and b - g > 12 and r >= g - 10:
        label, label_cn = "color", "多彩"
    elif chroma < 30 and brightness < 235:
        label, label_cn = "recall", "回溯"
    else:
        label, label_cn = "normal", ""
    return EnchantPrediction(
        enchant=label_cn,
        label=label,
        margin=None,
        mean_rgb=_mean_rgb_to_dict(mean),
        background_pixels=0,
    )


def classify_enchant_rgb(
    image_rgb: Any, *, kind: str = "deck", threshold: float = 55.0
) -> EnchantPrediction:
    """Classify a card crop given in RGB order. ``kind`` is 'deck' or 'hand'.

    ``threshold`` is the maximum mean-RGB distance to the nearest reference for
    deck-page cards. The default 55 keeps hand-cursor overlay slots unknown so
    they can be removed using the hand page; a relaxed 80 is applied later only
    to unknown slots that remain after removing the hand cards (these are
    darkened but genuinely enchanted faces, e.g. 王国 at distance 61).
    """
    stats = background_stats_rgb(image_rgb)
    if stats is None:
        return EnchantPrediction(enchant=UNKNOWN, label="unknown")
    mean, _, pixels = stats
    if kind == "hand":
        pred = _classify_hand_rules(mean)
        return EnchantPrediction(
            enchant=pred.enchant,
            label=pred.label,
            mean_rgb=_mean_rgb_to_dict(mean),
            background_pixels=pixels,
        )
    scored: list[tuple[float, str, str]] = []
    for filename, enchant, centroid in _reference_features():
        distance = float(np.linalg.norm(mean - centroid))
        label = {
            "": "normal", "黄金": "gold", "王国": "kingdom",
            "多彩": "color", "回溯": "recall",
        }.get(enchant, filename)
        scored.append((distance, enchant, label))
    scored.sort(key=lambda item: item[0])
    best_dist, best_enchant, best_label = scored[0]
    margin = float(scored[1][0] - scored[0][0]) if len(scored) > 1 else None
    if best_dist > threshold:
        return EnchantPrediction(
            enchant=UNKNOWN,
            label="unknown",
            best_distance=round(best_dist, 2),
            margin=round(margin, 2) if margin is not None else None,
            mean_rgb=_mean_rgb_to_dict(mean),
            background_pixels=pixels,
        )
    return EnchantPrediction(
        enchant=best_enchant,
        label=best_label,
        best_distance=round(best_dist, 2),
        margin=round(margin, 2) if margin is not None else None,
        mean_rgb=_mean_rgb_to_dict(mean),
        background_pixels=pixels,
    )


def classify_enchant_bgr(
    card_bgr: Any, *, kind: str = "deck", threshold: float = 55.0
) -> EnchantPrediction:
    arr = np.asarray(card_bgr)
    if arr.ndim != 3 or arr.shape[2] < 3:
        return EnchantPrediction(enchant=UNKNOWN, label="unknown")
    return classify_enchant_rgb(arr[:, :, 2::-1], kind=kind, threshold=threshold)


__all__ = [
    "EnchantPrediction",
    "REFERENCE_DIR",
    "UNKNOWN",
    "VALID_ENCHANTS",
    "background_stats_rgb",
    "classify_enchant_bgr",
    "classify_enchant_rgb",
]
