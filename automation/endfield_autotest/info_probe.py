"""Interactive calibration probe: find entry points for player-info panels.

This runs entirely inside the elevated helper (invoked as ``capture --probe-info-targets``
through the bridge). It waits for a decision screen, then clicks candidate targets
and checks whether the "// 玩家信息" header appears. Used to find the still-unknown
entry point for the player's own info panel and to measure UI latency. Training
mode timeouts safely auto-stand, so expired timers do not harm an account.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .board import crop_upscaled
from .maa_io import Win32Session
from .storage import DEFAULT_RUNS_ROOT, RunStore, new_run_id
from .vision import MaaOcr, load_image_bgr


@dataclass(frozen=True)
class Candidate:
    name: str
    x: int
    y: int


DEFAULT_CANDIDATES: tuple[Candidate, ...] = (
    Candidate("self_score", 628, 420),
    Candidate("self_deck_stack", 258, 505),
    Candidate("self_hand_card", 628, 515),
    Candidate("left_name", 120, 405),
    Candidate("top_name", 775, 43),
    Candidate("right_name", 1145, 405),
)


def _small_ocr(ocr: MaaOcr, image: Any, roi: tuple[int, int, int, int], scale: int = 2) -> list[str]:
    crop, _, _ = crop_upscaled(image, roi, scale=scale)
    return [item.text for item in ocr.recognize(crop)]


def _is_info_panel(ocr: MaaOcr, image: Any) -> bool:
    texts = _small_ocr(ocr, image, (0, 0, 240, 55), scale=2)
    joined = " ".join(texts)
    return "玩家信息" in joined or "玩家" in joined and "信息" in joined


def _is_decision(ocr: MaaOcr, image: Any) -> bool:
    """Check the fixed bottom button ROIs for 抽牌/停牌 (not floating action bubbles)."""
    draw_text = " ".join(_small_ocr(ocr, image, (1060, 650, 210, 65), scale=2))
    stand_text = " ".join(_small_ocr(ocr, image, (0, 650, 260, 65), scale=2))
    return "抽牌" in draw_text.replace(" ", "") or "停牌" in stand_text.replace(" ", "")


def run_info_probe(args: Any) -> int:
    cfg = None
    try:
        from .live import load_live_config

        cfg = load_live_config(getattr(args, "config", None))
    except Exception:
        cfg = None
    capture_method = getattr(args, "method", "") or (cfg.capture_method if cfg else "ScreenDC")
    input_method = getattr(args, "input_method", "") or (cfg.input_method if cfg else "Seize")

    run_id = getattr(args, "run_id", "") or new_run_id("probe-info")
    store = RunStore(run_id=run_id, root=Path(getattr(args, "runs_root", "") or DEFAULT_RUNS_ROOT))
    candidates = DEFAULT_CANDIDATES
    if getattr(args, "candidates", ""):
        parsed = []
        for part in args.candidates.split(","):
            name, _, coords = part.partition(":")
            x_str, _, y_str = coords.partition(":")
            if name and x_str and y_str:
                parsed.append(Candidate(name, int(x_str), int(y_str)))
        if parsed:
            candidates = tuple(parsed)

    out: list[dict[str, Any]] = []
    started = time.perf_counter()
    try:
        with Win32Session(
            hwnd=getattr(args, "hwnd", 0) or None,
            capture_method=capture_method,
            input_method=input_method,
        ) as session:
            ocr = MaaOcr(session.controller)
            # Wait up to 35s for a real decision screen (fixed bottom buttons).
            deadline = time.monotonic() + 35.0
            decision = None
            while time.monotonic() < deadline:
                image = session.capture()
                if _is_decision(ocr, image):
                    decision = image
                    break
                time.sleep(0.35)
            if decision is None:
                print(f"[probe-info] 未在 35 秒内等到决策界面（run={run_id}）")
                return 2
            decision_path = store.file("screens/probe-decision.png")
            session.save(decision, decision_path)
            decision_at = time.perf_counter()
            print(f"[probe-info] 决策界面出现（等待 {decision_at - started:.2f}s），开始试点击候选入口...")
            for candidate in candidates:
                t0 = time.perf_counter()
                session.click(candidate.x, candidate.y, hold_ms=110)
                time.sleep(0.55)
                after = session.capture()
                opened = _is_info_panel(ocr, after)
                elapsed = time.perf_counter() - t0
                record: dict[str, Any] = {
                    "candidate": candidate.name, "x": candidate.x, "y": candidate.y,
                    "info_opened": opened, "elapsed_s": round(elapsed, 3),
                    "since_decision_s": round(time.perf_counter() - decision_at, 3),
                }
                if opened:
                    path = store.file(f"screens/probe-{candidate.name}-opened.png")
                    session.save(after, path)
                    record["screenshot"] = str(path)
                out.append(record)
                print(f"[probe-info] {candidate.name} -> info={opened} ({elapsed:.2f}s; since decision {record['since_decision_s']:.2f}s)")
                if opened:
                    # Close via the known top-right X so subsequent candidates start clean.
                    session.click(1232, 27, hold_ms=100)
                    time.sleep(0.45)
                # If the decision screen is gone (timeout/phase change), stop probing.
                check = session.capture()
                if not _is_decision(ocr, check) and not opened:
                    record["decision_ended"] = True
                    print(f"[probe-info] 决策阶段已结束，停止（total {time.perf_counter() - decision_at:.2f}s）")
                    break
    except Exception as error:  # noqa: BLE001
        print(f"[probe-info] 失败: {type(error).__name__}: {error}")
        store.append("info_probe_error", message=f"{type(error).__name__}: {error}")
        return 1
    store.append("info_probe", candidates=out, run_id=run_id)
    print(f"[probe-info] 结果 {out}; run_dir={store.run_dir}")
    return 0
