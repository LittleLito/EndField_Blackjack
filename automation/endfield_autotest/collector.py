"""One-pass collector for the four-player info panels (calibration / timing).

Triggered from the elevated bridge as:
    bridge_call.py capture --collect-info --run-id tour-01

It waits for a real decision screen (fixed bottom buttons), then for each of
self / left / top / right: clicks the calibrated entry, captures the hand page,
switches to 巫术祝福, switches to 牌库, parses what it can, closes the panel.
All screenshots and per-step timings are written under runs/<id>/tour/.
"""

from __future__ import annotations

import copy
import json
import os
import queue
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from .board import BoardRecognizer
from .bridge import SolverClient
from .controls import load_controls
from .info import (
    SUIT_ROW_ORDER,
    blessing_scroll_thumb_end,
    merge_blessing_panels,
    needs_blessing_scroll,
    read_blessing_panel,
    read_deck_panel,
    read_hand_panel,
    read_info_sidebar,
    remaining_deck_entries,
    remove_hand_cards,
    resolve_hand_cards,
)
from .info_probe import _is_decision, _is_info_panel
from .live_display import (
    publish_error,
    publish_progress,
    publish_result,
    publish_waiting,
)
from .maa_io import Win32Session
from .schema import Card, EffectSpec, PlayerState, RoundView
from .storage import DEFAULT_RUNS_ROOT, RunStore, new_run_id
from .vision import MaaOcr

PLAYER_ENTRIES: dict[str, tuple[int, int]] = {
    "self": (628, 515),
    "left": (120, 405),
    "top": (775, 43),
    "right": (1145, 405),
}
TAB_BLESS = (847, 177)
TAB_DECK = (1169, 179)
CLOSE = (1232, 27)


def _live_controls(args: Any):
    """Read the GUI-owned switches; a missing file means both on (legacy)."""
    return load_controls(getattr(args, "control_file", "") or None)


def _auto_click_requested(args: Any) -> bool:
    """Whether the current screen may be clicked after solving."""
    if bool(getattr(args, "no_auto_click", False)):
        return False
    controls = _live_controls(args)
    return bool(controls.auto_predict and controls.auto_click)


def _publish_auto_result(result: dict[str, Any]) -> bool:
    """Final display snapshot: clicked / prediction-only / error are different."""
    auto = result.get("auto") or {}
    if auto.get("clicked"):
        return publish_result(result, "clicked", history=True)
    if auto.get("click_skipped_reason"):
        return publish_result(
            result, "decision", note="自动点选决策已关闭 · 仅显示胜率预测", history=True
        )
    return publish_result(result, "error", history=True)


# Swiping inside the blessing list scrolls content upward (reveals lower rows).
BLESSING_SWIPE = (760, 525, 760, 300, 260)  # x1,y1,x2,y2,duration_ms
BLESSING_SCROLL_SETTLE = 0.40
BLESSING_SCROLL_MAX_EXTRA = 4

# Interface-dwell timing: +30% over the previous .40/.20/.15 defaults, plus a
# short adaptive "two frames agree" check for hand/blessing pages.
DEFAULT_OPEN_WAIT = 0.52
DEFAULT_TAB_WAIT = 0.26
DEFAULT_CLOSE_WAIT = 0.20
HAND_STABLE_ROI = (430, 300, 520, 250)       # x, y, w, h: hand cards area
BLESS_STABLE_ROI = (420, 245, 760, 345)      # x, y, w, h: blessing list area
PAGE_STABLE_STEP = 0.08
PAGE_STABLE_MAX_EXTRA = 0.40
PAGE_STABLE_DIFF = 1.0
# A swallowed tab click leaves the panel on the hand page: the blessing/deck
# ROI is then identical to the hand frame (measured 0.01-0.02 on the failed
# 122854-t1 top frame vs >=4.7 on every real page switch). Re-click the tab.
TAB_PAGE_RETRIES = 2
BLESS_SAME_PAGE_DIFF = 1.0


def _blessing_content_diff(previous: Any, current: Any) -> float:
    """Mean absolute pixel difference inside the blessing list (not scrollbar)."""
    y1, y2, x1, x2 = 245, 590, 420, 1180
    a = np.asarray(previous[y1:y2, x1:x2]).astype("int16")
    b = np.asarray(current[y1:y2, x1:x2]).astype("int16")
    if a.shape != b.shape or a.size == 0:
        return 0.0
    return float(np.abs(a - b).mean())


def _roi_mean_abs_diff(previous: Any, current: Any, roi: tuple[int, int, int, int]) -> float:
    x, y, w, h = roi
    a = np.asarray(previous[y:y + h, x:x + w]).astype("int16")
    b = np.asarray(current[y:y + h, x:x + w]).astype("int16")
    if a.shape != b.shape or a.size == 0:
        return 0.0
    return float(np.abs(a - b).mean())


def capture_page_settled(
    session: Win32Session,
    *,
    wait_first: float,
    roi: tuple[int, int, int, int],
    max_extra: float = PAGE_STABLE_MAX_EXTRA,
    step: float = PAGE_STABLE_STEP,
    threshold: float = PAGE_STABLE_DIFF,
) -> tuple[Any, float]:
    """Capture after wait_first, then wait until two consecutive frames match.

    This catches slide-in/fade animations of the hand/info panels and the
    blessing list.  Returns (latest_image, extra_seconds_after_wait_first).
    """
    time.sleep(wait_first)
    started = time.perf_counter()
    previous = session.capture()
    while time.perf_counter() - started < max_extra:
        time.sleep(step)
        current = session.capture()
        diff = _roi_mean_abs_diff(previous, current, roi)
        previous = current
        if diff < threshold:
            break
    return previous, round(time.perf_counter() - started, 3)


def capture_blessing_scroll_images(
    session: Win32Session,
    initial_image: Any,
    *,
    max_extra: int = BLESSING_SCROLL_MAX_EXTRA,
    swipe_ms: int = BLESSING_SWIPE[4],
    settle: float = BLESSING_SCROLL_SETTLE,
) -> list[Any]:
    """Capture extra blessing pages when the list thumb indicates overflow.

    The thumb is full-height (bottom≈516) when all blessings fit; more than
    four blessings shorten it and leave rows below. Each swipe moves the list
    upward; we stop once the thumb reaches the bottom or the content stops
    changing. A scrollbar drag is attempted as a fallback if a list swipe did
    not move the content.
    """
    images: list[Any] = []
    previous = initial_image
    for _ in range(max_extra):
        if not needs_blessing_scroll(previous):
            break
        before_end = blessing_scroll_thumb_end(previous)
        session.swipe(
            BLESSING_SWIPE[0], BLESSING_SWIPE[1],
            BLESSING_SWIPE[2], BLESSING_SWIPE[3],
            duration_ms=swipe_ms,
        )
        current, _ = capture_page_settled(
            session, wait_first=settle, roi=BLESS_STABLE_ROI,
            max_extra=0.32, step=0.08, threshold=1.0,
        )
        diff = _blessing_content_diff(previous, current)
        if diff < 1.0:
            # List touch-drag may be disabled on a given Unity build; try
            # dragging the right-edge scrollbar from its middle toward bottom.
            mid_y = int((blessing_scroll_thumb_end(previous) or 400) - 100)
            try:
                session.swipe(1206, max(270, mid_y), 1206, 540, duration_ms=300)
                current, _ = capture_page_settled(
                    session, wait_first=settle, roi=BLESS_STABLE_ROI,
                    max_extra=0.32, step=0.08, threshold=1.0,
                )
                diff = _blessing_content_diff(previous, current)
            except Exception:  # noqa: BLE001
                diff = 0.0
        if diff < 1.0 and before_end == blessing_scroll_thumb_end(current):
            break
        images.append(current)
        previous = current
        if not needs_blessing_scroll(current):
            break
    return images


def _deck_page_brightness(image: Any) -> tuple[float, float] | None:
    """Return (bright-pixel fraction, p95 max-channel) for the deck card area.

    While the 牌库 tab is fading in, all normal white faces are still dim
    (p95≈205-228, bright fraction 0-0.06) and look like 回溯 to the colour
    classifier. A fully rendered page has p95≈249-254 and fraction≥0.10 even
    with several dark enchantment cards.
    """
    try:
        region = np.asarray(image)[250:540, 500:1000]
        if region.size == 0:
            return None
        mx = region.max(axis=2).astype("float32")
        return float((mx > 225).mean()), float(np.percentile(mx, 95))
    except Exception:
        return None


def deck_page_ready(image: Any) -> bool:
    values = _deck_page_brightness(image)
    if values is None:
        return True
    fraction, p95 = values
    return fraction >= 0.07 and p95 >= 236.0


def capture_deck_page_ready(
    session: Win32Session,
    *,
    wait_first: float,
    max_extra: float = 1.0,
    step: float = 0.07,
) -> tuple[Any, float, int]:
    """Wait for the deck tab fade-in to finish (adaptive; no cost if already bright)."""
    time.sleep(wait_first)
    start = time.perf_counter()
    image = session.capture()
    tries = 0
    while not deck_page_ready(image) and time.perf_counter() - start < max_extra:
        time.sleep(step)
        image = session.capture()
        tries += 1
    return image, round(time.perf_counter() - start, 3), tries


def capture_deck_page_with_retries(
    session: Win32Session,
    *,
    wait_first: float,
    max_retries: int = TAB_PAGE_RETRIES,
) -> tuple[Any, float, int, int]:
    """Deck page capture that re-clicks 牌库 when the page never opened.

    A click can be swallowed (observed: 122854-t1 top stayed on the hand page
    for both 巫术祝福 and 牌库, so the deck OCR parsed the hand page). Returns
    (image, settle_extra_s, ready_tries, tab_retries).
    """
    image, settle_extra_s, ready_tries = capture_deck_page_ready(session, wait_first=wait_first)
    tab_retries = 0
    while not deck_page_ready(image) and tab_retries < max_retries:
        tab_retries += 1
        session.click(*TAB_DECK, hold_ms=100)
        retry_image, extra_s, tries = capture_deck_page_ready(session, wait_first=wait_first)
        settle_extra_s = round(settle_extra_s + extra_s, 3)
        ready_tries += tries
        image = retry_image
    return image, settle_extra_s, ready_tries, tab_retries


def capture_bless_page_settled(
    session: Win32Session,
    hand_image: Any,
    *,
    wait_first: float,
    max_retries: int = TAB_PAGE_RETRIES,
) -> tuple[Any, float, int]:
    """Blessing page capture that re-clicks 巫术祝福 if the panel still shows 手牌."""
    image, settle_extra_s = capture_page_settled(
        session, wait_first=wait_first, roi=BLESS_STABLE_ROI
    )
    tab_retries = 0
    while (
        _roi_mean_abs_diff(hand_image, image, BLESS_STABLE_ROI) < BLESS_SAME_PAGE_DIFF
        and tab_retries < max_retries
    ):
        tab_retries += 1
        session.click(*TAB_BLESS, hold_ms=100)
        image, extra_s = capture_page_settled(
            session, wait_first=wait_first, roi=BLESS_STABLE_ROI
        )
        settle_extra_s = round(settle_extra_s + extra_s, 3)
    return image, settle_extra_s, tab_retries


def _flat_name(texts: list[str]) -> str:
    return " ".join(texts).replace(" ", "")


def collect_info(args: Any) -> int:
    try:
        from .live import load_live_config

        cfg = load_live_config(getattr(args, "config", None))
    except Exception:
        cfg = None
    capture_method = getattr(args, "method", "") or (cfg.capture_method if cfg else "ScreenDC")
    input_method = getattr(args, "input_method", "") or (cfg.input_method if cfg else "Seize")

    run_id = getattr(args, "run_id", "") or new_run_id("tour")
    store = RunStore(run_id=run_id, root=Path(getattr(args, "runs_root", "") or DEFAULT_RUNS_ROOT))
    players_arg = getattr(args, "players", "") or "self,left,top,right"
    players = [p.strip() for p in players_arg.split(",") if p.strip()]
    for p in players:
        if p not in PLAYER_ENTRIES:
            print(f"[collect] 未知玩家: {p}")
            return 2

    result: dict[str, Any] = {"run_id": run_id, "players": {}, "warnings": [], "auto": {"enabled": False}}
    open_wait = float(getattr(args, "open_wait", DEFAULT_OPEN_WAIT) or DEFAULT_OPEN_WAIT)
    tab_wait = float(getattr(args, "tab_wait", DEFAULT_TAB_WAIT) or DEFAULT_TAB_WAIT)
    close_wait = float(getattr(args, "close_wait", DEFAULT_CLOSE_WAIT) or DEFAULT_CLOSE_WAIT)
    auto_decide = bool(getattr(args, "auto_decide", False))
    solver: SolverClient | None = None
    if auto_decide:
        # Pre-warm the C# process before waiting for the decision window.
        solver = SolverClient(timeout=60).start()
        result["auto"] = {"enabled": True}
    publish_waiting(run_id, note="等待决策界面（串行采集）")
    try:
        with Win32Session(
            hwnd=getattr(args, "hwnd", 0) or None,
            capture_method=capture_method,
            input_method=input_method,
        ) as session:
            ocr = MaaOcr(session.controller)
            if getattr(args, "wait_new_decision", False):
                # If invoked while a decision is already on screen, let that turn
                # finish (timeout auto-stands) and catch the next fresh decision.
                end_deadline = time.monotonic() + 25.0
                while time.monotonic() < end_deadline:
                    if not _is_decision(ocr, session.capture()):
                        break
                    time.sleep(0.25)
            # Wait up to 35s for the actual decision screen.
            wait_start = time.monotonic()
            image = None
            while time.monotonic() - wait_start < 35:
                image = session.capture()
                if _is_decision(ocr, image):
                    break
                time.sleep(0.3)
            else:
                print("[collect] 未在 35 秒内等到决策界面")
                publish_error(run_id, "未在 35 秒内等到决策界面", history=False)
                return 2
            decision_at = time.perf_counter()
            result["wait_for_decision_s"] = round(decision_at - wait_start, 3)
            publish_progress(run_id, "collecting", note="已检测到决策界面，正在串行采集 4 名玩家信息")

            board_path = store.file("tour/board-before.png")
            session.save(image, board_path)
            t_board = time.perf_counter()
            recognizer = BoardRecognizer(ocr)
            if auto_decide:
                # Inside the 20s window only header/timer/status badges are
                # required; points/limits come from the info sidebars.
                board = recognizer.recognize_quick(image)
            else:
                board = recognizer.recognize(image)
            result["board"] = board.to_dict()
            result["board_parse_s"] = round(time.perf_counter() - t_board, 3)
            result["board_screenshot"] = str(board_path)
            print(f"[collect] decision at +{time.perf_counter() - decision_at:.2f}s; timer={board.timer}; "
                  f"board_parse={result['board_parse_s']}s")

            for player in players:
                t_player = time.perf_counter()
                entry = PLAYER_ENTRIES[player]
                record: dict[str, Any] = {"entry": list(entry), "steps": []}
                session.click(entry[0], entry[1], hold_ms=100)
                hand_image, _ = capture_page_settled(
                    session, wait_first=open_wait, roi=HAND_STABLE_ROI
                )
                opened = _is_info_panel(ocr, hand_image)
                record["opened"] = opened
                if not opened:
                    record["error"] = "info panel did not open"
                    result["players"][player] = record
                    result["warnings"].append(f"{player}: panel did not open")
                    print(f"[collect] {player}: panel did not open at +{time.perf_counter() - decision_at:.2f}s")
                    continue
                hand_path = store.file(f"tour/{player}-hand.png")
                session.save(hand_image, hand_path)
                hand = read_hand_panel(ocr, hand_image)
                sidebar = read_info_sidebar(ocr, hand_image)
                record["hand"] = hand.to_dict()
                record["sidebar"] = sidebar.to_dict()
                record["steps"].append({"page": "hand", "at_s": round(time.perf_counter() - decision_at, 3),
                                        "screenshot": str(hand_path)})

                session.click(*TAB_BLESS, hold_ms=100)
                bless_image, _, _ = capture_bless_page_settled(
                    session, hand_image, wait_first=tab_wait
                )
                bless_path = store.file(f"tour/{player}-bless.png")
                session.save(bless_image, bless_path)
                bless_images = [bless_image]
                extra_bless = capture_blessing_scroll_images(session, bless_image)
                for extra_index, extra_image in enumerate(extra_bless, start=2):
                    extra_path = store.file(f"tour/{player}-bless-{extra_index}.png")
                    session.save(extra_image, extra_path)
                    bless_images.append(extra_image)
                panels = [
                    read_blessing_panel(ocr, img, check_count=(idx == 0))
                    for idx, img in enumerate(bless_images)
                ]
                bless = merge_blessing_panels(panels)
                record["blessings"] = bless.to_dict()
                record["blessing_extra_pages"] = len(extra_bless)
                record["steps"].append({"page": "bless", "at_s": round(time.perf_counter() - decision_at, 3),
                                        "screenshot": str(bless_path)})

                session.click(*TAB_DECK, hold_ms=100)
                deck_image, deck_settle_extra_s, deck_ready_tries, deck_tab_retries = (
                    capture_deck_page_with_retries(session, wait_first=tab_wait)
                )
                deck_ready = deck_page_ready(deck_image)
                if not deck_ready:
                    result.setdefault("warnings", []).append(
                        f"{player} 牌库页渐显未完成，附术可能误判"
                    )
                deck_path = store.file(f"tour/{player}-deck.png")
                session.save(deck_image, deck_path)
                deck = read_deck_panel(ocr, deck_image)
                hand_cards = resolve_hand_cards(hand, deck, hand_image, deck_image)
                remaining = remove_hand_cards(deck, hand_cards)
                enriched_remaining = remaining_deck_entries(deck, hand_cards, hand.enchants)
                record["deck"] = deck.to_dict()
                record["hand_cards"] = [list(card) for card in hand_cards]
                record["hand_card"] = list(hand_cards[0]) if len(hand_cards) == 1 else None
                record["deck_remaining"] = remaining
                record["deck_remaining_enriched"] = enriched_remaining
                record["deck_ready"] = bool(deck_ready)
                record["deck_settle_extra_s"] = deck_settle_extra_s
                record["deck_ready_tries"] = deck_ready_tries
                record["steps"].append({"page": "deck", "at_s": round(time.perf_counter() - decision_at, 3),
                                        "screenshot": str(deck_path)})

                session.click(*CLOSE, hold_ms=100)
                time.sleep(close_wait)
                record["total_s"] = round(time.perf_counter() - t_player, 3)
                record["end_at_s"] = round(time.perf_counter() - decision_at, 3)
                result["players"][player] = record
                print(f"[collect] {player}: {record['total_s']:.2f}s "
                      f"(end +{record['end_at_s']:.2f}s) hand={record['hand'].get('declared_count')} "
                      f"cards={record.get('hand_cards')} bless={record['blessings'].get('names')} "
                      f"deck={record['deck'].get('counts')}")

            if result.get("board", {}).get("quick"):
                result["board"]["scores"] = {
                    key: (result["players"].get(key, {}).get("sidebar") or {}).get("points")
                    for key in ("top", "left", "right", "self")
                }
                result["board"]["limits"] = {
                    key: (result["players"].get(key, {}).get("sidebar") or {}).get("limit")
                    for key in ("top", "left", "right", "self")
                }
                result["board"]["is_decision_screen"] = True

            result["total_s"] = round(time.perf_counter() - decision_at, 3)
            result["total_ocr_s"] = round(sum(record.get("total_s", 0) for record in result["players"].values()), 3)
            result["observation"] = _build_observation(
                result, getattr(args, "hidden_tracker", None)
            )
            if auto_decide:
                publish_result(result, "ready", note="采集完成，等待 C# 求解")
            else:
                publish_result(result, "ready", note="采集完成", history=True)
            store.write_json("tour/result.json", result)
            store.append("info_tour", **{k: v for k, v in result.items() if k != "run_id"})
            print(f"[collect] total_s={result['total_s']} players={list(result['players'])}")
            print(f"[collect] result={store.file('tour/result.json')}")
            if auto_decide:
                if solver is None or result["observation"] is None:
                    result["auto"]["error"] = "no observation or solver"
                    print("[auto] 无法形成有效 observation，未执行决策")
                else:
                    view = RoundView.from_wire(result["observation"])
                    warnings: list[str] = []
                    view.validate_for_decision(0, warnings=warnings)
                    t_solve = time.perf_counter()
                    response = solver.decide(
                        view, observer_pid=0, mode="equilibrium",
                        request_id=f"auto-{run_id}",
                    )
                    solve_at_s = time.perf_counter() - decision_at
                    result["auto"].update(
                        {
                            "solve_s": round(time.perf_counter() - t_solve, 3),
                            "solve_at_s": round(solve_at_s, 3),
                            "warnings": warnings,
                            "response": response.raw,
                        }
                    )
                    publish_result(result, "decision", note="C# 求解完成")
                    print(
                        f"[auto] solver at +{solve_at_s:.2f}s action={response.action} "
                        f"U停={response.value_if_stand:.4f} U抽={response.value_if_draw:.4f}"
                    )
                    if _auto_click_requested(args):
                        check_image = session.capture()
                        still_decision = _is_decision(ocr, check_image)
                        result["auto"]["still_decision_before_click"] = still_decision
                        if still_decision and response.action in ("draw", "stand"):
                            cx, cy = (1123, 683) if response.action == "draw" else (147, 683)
                            click_at = time.perf_counter() - decision_at
                            session.click(cx, cy, hold_ms=80)
                            result["auto"]["click_at_s"] = round(click_at, 3)
                            result["auto"]["clicked"] = [cx, cy]
                            after_img = session.capture()
                            after_path = store.file("tour/after-action.png")
                            session.save(after_img, after_path)
                            result["auto"]["after_screenshot"] = str(after_path)
                            store.append(
                                "decision",
                                arm="model",
                                game_id=f"auto-{run_id}",
                                round_no=(result.get("board") or {}).get("round_no"),
                                turn_no=1,
                                is_initial=True,
                                observer_pid=0,
                                chosen_action=response.action,
                                request=view.to_wire(),
                                response=response.raw,
                                auto_timing=result["auto"],
                            )
                            store.append(
                                "action_executed", action=response.action, x=cx, y=cy,
                                source="auto_turn",
                                at_s=round(time.perf_counter() - decision_at, 3),
                            )
                            print(
                                f"[auto] CLICKED {response.action} at ({cx},{cy}) +{click_at:.2f}s "
                                f"(total incl. settle +{time.perf_counter() - decision_at:.2f}s)"
                            )
                        else:
                            result["auto"]["error"] = "decision screen no longer active; no click"
                            store.append("error", message="auto_turn skipped click: decision window ended")
                            print("[auto] 决策阶段已结束，未点击")
                    else:
                        result["auto"]["click_skipped_reason"] = "auto_click_off"
                        print("[auto] 自动点选决策已关闭，仅显示胜率预测（未点击）")
                    store.write_json("tour/result.json", result)
                if auto_decide:
                    _publish_auto_result(result)
            return 0
    except Exception as error:  # noqa: BLE001
        print(f"[collect] 失败: {type(error).__name__}: {error}")
        store.append("info_tour_error", message=f"{type(error).__name__}: {error}")
        publish_error(run_id, f"{type(error).__name__}: {error}")
        return 1
    finally:
        if solver is not None:
            solver.close()


def _save_bgr_image(image: Any, path: str | Path) -> None:
    """Worker-side screenshot save (PIL only, no controller/session access)."""
    from PIL import Image

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    rgb = image[:, :, ::-1] if getattr(image, "ndim", 0) == 3 and image.shape[2] >= 3 else image
    # compress_level=1 is ~2x faster than the default 6; files are ~1.5x larger.
    Image.fromarray(rgb).save(target, compress_level=1)


def _fast_ocr_worker(
    ocr: MaaOcr,
    jobs: "queue.Queue[dict[str, Any] | None]",
    board_box: dict[str, Any],
    records_box: dict[str, Any],
    timing_box: dict[str, Any],
) -> None:
    """Consume captured pages while the main thread keeps clicking/capturing.

    Only this worker touches ``ocr`` after the tour starts, so MaaFW's tasker is
    never used concurrently. Main-thread clicks/captures (controller operations)
    do overlap OCR; each image is handed over as a BGR ndarray snapshot.
    """
    states: dict[str, dict[str, Any]] = {}
    busy_s = 0.0
    worker_start = time.perf_counter()
    while True:
        job = jobs.get()
        if job is None:
            break
        kind = str(job.get("kind", ""))
        p = str(job.get("player", ""))
        try:
            if kind == "board":
                t0 = time.perf_counter()
                _save_bgr_image(job["image"], job["path"])
                board = BoardRecognizer(ocr).recognize_quick(job["image"])
                board_box["board"] = board
                board_box["parse_s"] = round(time.perf_counter() - t0, 3)
                busy_s += time.perf_counter() - t0
                continue
            if p not in states:
                states[p] = {
                    "entry": job.get("entry"),
                    "steps": [],
                    "ocr_s": 0.0,
                    "phase_s": {},
                    "bless_pages": [],
                    "opened": False,
                    "decision_at": job.get("decision_at", 0.0),
                    "t_player": job.get("t_player", 0.0),
                }
            st = states[p]
            _save_bgr_image(job["image"], job["path"])
            if kind == "hand":
                t0 = time.perf_counter()
                # Skip the separate panel-open OCR: a successfully parsed hand
                # count proves the panel is open; a failed click leaves no count.
                hand = read_hand_panel(ocr, job["image"])
                st["phase_s"]["hand"] = round(time.perf_counter() - t0, 3)
                opened = hand.declared_count is not None
                st["opened"] = bool(opened)
                if opened:
                    st["hand_image"] = job["image"]
                    st["hand"] = hand
                    t2 = time.perf_counter()
                    st["sidebar"] = read_info_sidebar(ocr, job["image"])
                    st["phase_s"]["sidebar"] = round(time.perf_counter() - t2, 3)
                st["ocr_s"] += time.perf_counter() - t0
            elif kind == "bless":
                if st.get("opened"):
                    t0 = time.perf_counter()
                    panel = read_blessing_panel(ocr, job["image"], check_count=False)
                    st["bless_pages"].append(panel)
                    st["phase_s"]["bless"] = round(
                        st["phase_s"].get("bless", 0.0) + time.perf_counter() - t0, 3
                    )
                    st["ocr_s"] += time.perf_counter() - t0
            elif kind == "deck":
                if st.get("opened"):
                    t0 = time.perf_counter()
                    deck = read_deck_panel(ocr, job["image"])
                    st["phase_s"]["deck"] = round(time.perf_counter() - t0, 3)
                    hand = st["hand"]
                    hand_image = st["hand_image"]
                    hand_cards = resolve_hand_cards(hand, deck, hand_image, job["image"])
                    remaining = remove_hand_cards(deck, hand_cards)
                    enriched = remaining_deck_entries(deck, hand_cards, hand.enchants)
                    bless = merge_blessing_panels(st.get("bless_pages", []))
                    st["ocr_s"] += time.perf_counter() - t0
                    record: dict[str, Any] = {
                        "entry": st.get("entry"),
                        "opened": True,
                        "hand": hand.to_dict(),
                        "sidebar": st["sidebar"].to_dict(),
                        "blessings": bless.to_dict(),
                        "blessing_extra_pages": max(
                            0, len(st.get("bless_pages", [])) - 1
                        ),
                        "deck": deck.to_dict(),
                        "deck_ready": bool(job.get("deck_ready", True)),
                        "hand_cards": [list(card) for card in hand_cards],
                        "hand_card": list(hand_cards[0]) if len(hand_cards) == 1 else None,
                        "deck_remaining": remaining,
                        "deck_remaining_enriched": enriched,
                        "ocr_s": round(st["ocr_s"], 3),
                        "phase_s": st["phase_s"],
                        "end_at_s": round(time.perf_counter() - job["decision_at"], 3),
                        "total_s": round(time.perf_counter() - job["t_player"], 3),
                        "worker_finished": True,
                    }
                    records_box[p] = record
                else:
                    records_box[p] = {
                        "entry": st.get("entry"),
                        "opened": False,
                        "error": "info panel did not open",
                        "steps": st["steps"],
                    }
            st["steps"].append(
                {
                    "page": kind,
                    "page_index": job.get("page_index", 1),
                    "capture_at_s": job.get("capture_at_s"),
                    "at_s": round(time.perf_counter() - job["decision_at"], 3),
                    "ocr_done_at_s": round(time.perf_counter() - job["decision_at"], 3),
                    "screenshot": str(job["path"]),
                }
            )
        except Exception as error:  # noqa: BLE001
            if kind != "board" and p:
                records_box[p] = {
                    "entry": job.get("entry"),
                    "opened": False,
                    "error": f"{type(error).__name__}: {error}",
                    "steps": (states.get(p) or {}).get("steps", []),
                }
            else:
                board_box["error"] = f"{type(error).__name__}: {error}"
        finally:
            if kind in ("hand", "bless", "deck") and p in states:
                # The record written on the deck job holds the same steps list.
                if p in records_box and records_box[p].get("opened"):
                    records_box[p]["steps"] = states[p]["steps"]
    timing_box["worker_busy_s"] = round(busy_s, 3)
    timing_box["worker_wall_s"] = round(time.perf_counter() - worker_start, 3)
    timing_box["ocr_sum_s"] = round(
        sum(float(state.get("ocr_s", 0.0)) for state in states.values()), 3
    )


def collect_fast_info(args: Any) -> int:
    """Pipelined collector: main thread clicks/captures; one OCR worker parses.

    Only this worker touches the MaaOcr tasker during the tour; UI navigation
    continues while hand/sidebar/blessing/deck OCR runs in the background.
    Screenshot saving also happens in the worker. The result is the same
    RoundView wire shape as collect_info, with extra timing fields.
    """
    try:
        from .live import load_live_config

        cfg = load_live_config(getattr(args, "config", None))
    except Exception:
        cfg = None
    capture_method = getattr(args, "method", "") or (cfg.capture_method if cfg else "ScreenDC")
    input_method = getattr(args, "input_method", "") or (cfg.input_method if cfg else "Seize")
    run_id = getattr(args, "run_id", "") or new_run_id("fast-tour")
    store = RunStore(run_id=run_id, root=Path(getattr(args, "runs_root", "") or DEFAULT_RUNS_ROOT))
    players_arg = getattr(args, "players", "") or "self,left,top,right"
    players = [p.strip() for p in players_arg.split(",") if p.strip()]
    for p in players:
        if p not in PLAYER_ENTRIES:
            print(f"[fast] 未知玩家: {p}")
            return 2

    result: dict[str, Any] = {
        "run_id": run_id, "players": {}, "warnings": [], "auto": {"enabled": False},
        "fast_collect": True,
    }
    open_wait = float(getattr(args, "open_wait", DEFAULT_OPEN_WAIT) or DEFAULT_OPEN_WAIT)
    tab_wait = float(getattr(args, "tab_wait", DEFAULT_TAB_WAIT) or DEFAULT_TAB_WAIT)
    close_wait = float(getattr(args, "close_wait", DEFAULT_CLOSE_WAIT) or DEFAULT_CLOSE_WAIT)
    auto_decide = bool(getattr(args, "auto_decide", False))
    solver: SolverClient | None = None
    if auto_decide:
        solver = SolverClient(timeout=60).start()
        result["auto"] = {"enabled": True, "pipeline": "fast_collect"}
    publish_waiting(run_id, note="等待决策界面（快速管线）")
    try:
        with Win32Session(
            hwnd=getattr(args, "hwnd", 0) or None,
            capture_method=capture_method,
            input_method=input_method,
        ) as session:
            ocr = MaaOcr(session.controller)
            if getattr(args, "wait_new_decision", False):
                end_deadline = time.monotonic() + 25.0
                while time.monotonic() < end_deadline:
                    if not _is_decision(ocr, session.capture()):
                        break
                    time.sleep(0.25)
            wait_start = time.monotonic()
            image = None
            while time.monotonic() - wait_start < 35:
                image = session.capture()
                if _is_decision(ocr, image):
                    break
                time.sleep(0.3)
            else:
                print("[fast] 未在 35 秒内等到决策界面")
                publish_error(run_id, "未在 35 秒内等到决策界面", history=False)
                return 2
            decision_at = time.perf_counter()
            result["wait_for_decision_s"] = round(decision_at - wait_start, 3)
            publish_progress(run_id, "collecting", note="已检测到决策界面，正在采集 4 名玩家信息")
            board_path = store.file("tour/board-before.png")
            board_box: dict[str, Any] = {}
            records_box: dict[str, Any] = {}
            timing_box: dict[str, Any] = {}
            jobs: "queue.Queue[dict[str, Any] | None]" = queue.Queue()
            worker = threading.Thread(
                target=_fast_ocr_worker,
                args=(ocr, jobs, board_box, records_box, timing_box),
                name="endfield-fast-ocr",
                daemon=True,
            )
            worker.start()
            jobs.put({"kind": "board", "image": image, "path": board_path})
            main_timings: list[dict[str, Any]] = []
            t_tour_start = time.perf_counter()
            for player in players:
                entry = PLAYER_ENTRIES[player]
                t_player = time.perf_counter()
                t_entry = time.perf_counter()
                session.click(entry[0], entry[1], hold_ms=100)
                hand_image, hand_settle_extra_s = capture_page_settled(
                    session, wait_first=open_wait, roi=HAND_STABLE_ROI
                )
                hand_capture_at_s = round(time.perf_counter() - decision_at, 3)
                hand_path = store.file(f"tour/{player}-hand.png")
                jobs.put({
                    "kind": "hand", "player": player, "image": hand_image,
                    "path": str(hand_path), "capture_at_s": hand_capture_at_s,
                    "decision_at": decision_at, "t_player": t_player, "entry": list(entry),
                })
                session.click(*TAB_BLESS, hold_ms=100)
                bless_image, bless_settle_extra_s, bless_tab_retries = capture_bless_page_settled(
                    session, hand_image, wait_first=tab_wait
                )
                bless_capture_at_s = round(time.perf_counter() - decision_at, 3)
                bless_path = store.file(f"tour/{player}-bless.png")
                jobs.put({
                    "kind": "bless", "player": player, "image": bless_image, "page_index": 1,
                    "path": str(bless_path), "capture_at_s": bless_capture_at_s,
                    "decision_at": decision_at, "t_player": t_player, "entry": list(entry),
                })
                extra_bless_images = capture_blessing_scroll_images(session, bless_image)
                for extra_index, extra_image in enumerate(extra_bless_images, start=2):
                    extra_capture_at_s = round(time.perf_counter() - decision_at, 3)
                    extra_path = store.file(f"tour/{player}-bless-{extra_index}.png")
                    jobs.put({
                        "kind": "bless", "player": player, "image": extra_image,
                        "page_index": extra_index,
                        "path": str(extra_path), "capture_at_s": extra_capture_at_s,
                        "decision_at": decision_at, "t_player": t_player, "entry": list(entry),
                    })
                session.click(*TAB_DECK, hold_ms=100)
                # The card list fades in after switching tabs; a fixed 0.2s
                # wait catches a dim state under OCR CPU load and would make
                # every normal white card look like grey 回溯. Wait until the
                # page is actually bright (usually one extra short poll); a
                # swallowed tab click is retried inside the helper.
                deck_image, deck_settle_extra_s, deck_ready_tries, deck_tab_retries = (
                    capture_deck_page_with_retries(session, wait_first=tab_wait)
                )
                deck_ready = deck_page_ready(deck_image)
                deck_brightness = _deck_page_brightness(deck_image)
                if not deck_ready:
                    result.setdefault("warnings", []).append(
                        f"{player} 牌库页未能打开或渐显未完成 (brightness={deck_brightness})"
                    )
                deck_capture_at_s = round(time.perf_counter() - decision_at, 3)
                deck_path = store.file(f"tour/{player}-deck.png")
                jobs.put({
                    "kind": "deck", "player": player, "image": deck_image,
                    "path": str(deck_path), "capture_at_s": deck_capture_at_s,
                    "decision_at": decision_at, "t_player": t_player, "entry": list(entry),
                    "deck_ready": bool(deck_ready),
                })
                session.click(*CLOSE, hold_ms=100)
                time.sleep(close_wait)
                close_at_s = round(time.perf_counter() - decision_at, 3)
                main_timings.append({
                    "player": player,
                    "entry_clicked_at_s": round(t_entry - decision_at, 3),
                    "hand_capture_at_s": hand_capture_at_s,
                    "bless_capture_at_s": bless_capture_at_s,
                    "deck_capture_at_s": deck_capture_at_s,
                    "close_at_s": close_at_s,
                    "main_player_s": round(time.perf_counter() - t_player, 3),
                    "hand_stable_extra_s": hand_settle_extra_s,
                    "bless_stable_extra_s": bless_settle_extra_s,
                    "bless_tab_retries": bless_tab_retries,
                    "bless_extra_pages": len(extra_bless_images),
                    "deck_ready": bool(deck_ready),
                    "deck_brightness": list(deck_brightness) if deck_brightness else None,
                    "deck_settle_extra_s": deck_settle_extra_s,
                    "deck_ready_tries": deck_ready_tries,
                    "deck_tab_retries": deck_tab_retries,
                })
            actions_end_s = round(time.perf_counter() - decision_at, 3)
            jobs.put(None)
            worker.join(timeout=15.0)
            worker_alive = worker.is_alive()
            total_s = round(time.perf_counter() - decision_at, 3)
            result["tour_actions_s"] = actions_end_s
            result["total_s"] = total_s
            result["main_timings"] = main_timings
            result["ocr_worker_busy_s"] = timing_box.get("worker_busy_s")
            result["ocr_worker_wall_s"] = timing_box.get("worker_wall_s")
            result["ocr_sum_s"] = timing_box.get("ocr_sum_s")
            result["ocr_worker_alive_after_join"] = worker_alive
            board = board_box.get("board")
            if board is not None:
                result["board"] = board.to_dict()
                result["board_parse_s"] = board_box.get("parse_s")
                result["board_screenshot"] = str(board_path)
            else:
                result["board"] = {"quick": True, "statuses": {k: "active" for k in ("self", "top", "left", "right")}}
                result["board_parse_s"] = None
                result["warnings"].append(f"快速牌桌 OCR 未完成: {board_box.get('error')}")
            result["players"] = {
                p: records_box.get(p, {"opened": False, "error": "OCR worker produced no record"})
                for p in players
            }
            for p in players:
                rec = result["players"][p]
                if rec.get("opened"):
                    print(
                        f"[fast] {p}: done@+{rec.get('end_at_s')}s ocr={rec.get('ocr_s')}s "
                        f"hand={rec['hand'].get('declared_count')} cards={rec.get('hand_cards')} "
                        f"bless={rec['blessings'].get('names')} deck={rec['deck'].get('counts')}"
                    )
                else:
                    print(f"[fast] {p}: FAILED {rec.get('error')}")
            if result.get("board", {}).get("quick"):
                result["board"]["scores"] = {
                    key: (result["players"].get(key, {}).get("sidebar") or {}).get("points")
                    for key in ("top", "left", "right", "self")
                }
                result["board"]["limits"] = {
                    key: (result["players"].get(key, {}).get("sidebar") or {}).get("limit")
                    for key in ("top", "left", "right", "self")
                }
                result["board"]["is_decision_screen"] = True
            hidden_tracker = getattr(args, "hidden_tracker", None)
            tracker_path = None
            if hidden_tracker is None:
                tracker_path = persistent_tracker_path(run_id, store.root)
                hidden_tracker = load_persistent_tracker(tracker_path)
            result["observation"] = _build_observation(result, hidden_tracker)
            if tracker_path is not None:
                save_persistent_tracker(tracker_path, hidden_tracker)
            if auto_decide:
                publish_result(result, "ready", note="采集完成，等待 C# 求解")
            else:
                publish_result(result, "ready", note="采集完成", history=True)
            store.write_json("tour/result.json", result)
            store.append("info_tour", **{k: v for k, v in result.items() if k != "run_id"})
            print(
                f"[fast] actions={actions_end_s}s total={total_s}s "
                f"board={result.get('board_parse_s')}s worker_wall={result.get('ocr_worker_wall_s')}s "
                f"observation={bool(result['observation'])}"
            )
            if auto_decide:
                if solver is None or result["observation"] is None:
                    result["auto"]["error"] = "no observation or solver"
                    print("[auto] 无法形成有效 observation，未执行决策")
                else:
                    view = RoundView.from_wire(result["observation"])
                    warnings: list[str] = []
                    view.validate_for_decision(0, warnings=warnings)
                    t_solve = time.perf_counter()
                    response = solver.decide(
                        view, observer_pid=0, mode="equilibrium",
                        request_id=f"auto-{run_id}",
                    )
                    solve_at_s = time.perf_counter() - decision_at
                    result["auto"].update({
                        "solve_s": round(time.perf_counter() - t_solve, 3),
                        "solve_at_s": round(solve_at_s, 3),
                        "warnings": warnings,
                        "response": response.raw,
                    })
                    publish_result(result, "decision", note="C# 求解完成")
                    print(
                        f"[auto] solver at +{solve_at_s:.2f}s action={response.action} "
                        f"U停={response.value_if_stand:.4f} U抽={response.value_if_draw:.4f}"
                    )
                    if _auto_click_requested(args):
                        check_image = session.capture()
                        still_decision = _is_decision(ocr, check_image)
                        result["auto"]["still_decision_before_click"] = still_decision
                        if still_decision and response.action in ("draw", "stand"):
                            cx, cy = (1123, 683) if response.action == "draw" else (147, 683)
                            click_at = time.perf_counter() - decision_at
                            session.click(cx, cy, hold_ms=80)
                            result["auto"]["click_at_s"] = round(click_at, 3)
                            result["auto"]["clicked"] = [cx, cy]
                            after_img = session.capture()
                            after_path = store.file("tour/after-action.png")
                            session.save(after_img, after_path)
                            result["auto"]["after_screenshot"] = str(after_path)
                            store.append(
                                "decision", arm="model", game_id=f"auto-{run_id}",
                                round_no=(result.get("board") or {}).get("round_no"),
                                turn_no=(result.get("board") or {}).get("turn_no", 1),
                                is_initial=True, observer_pid=0,
                                chosen_action=response.action, request=view.to_wire(),
                                response=response.raw, auto_timing=result["auto"],
                            )
                            store.append(
                                "action_executed", action=response.action, x=cx, y=cy,
                                source="auto_turn_fast", at_s=round(time.perf_counter() - decision_at, 3),
                            )
                            print(
                                f"[auto] CLICKED {response.action} at ({cx},{cy}) +{click_at:.2f}s "
                                f"(total incl. settle +{time.perf_counter() - decision_at:.2f}s)"
                            )
                        else:
                            result["auto"]["error"] = "decision screen no longer active; no click"
                            store.append("error", message="auto_turn skipped click: decision window ended")
                            print("[auto] 决策阶段已结束，未点击")
                    else:
                        result["auto"]["click_skipped_reason"] = "auto_click_off"
                        print("[auto] 自动点选决策已关闭，仅显示胜率预测（未点击）")
                    store.write_json("tour/result.json", result)
                if auto_decide:
                    _publish_auto_result(result)
            return 0
    except Exception as error:  # noqa: BLE001
        print(f"[fast] 失败: {type(error).__name__}: {error}")
        store.append("info_tour_error", message=f"{type(error).__name__}: {error}")
        publish_error(run_id, f"{type(error).__name__}: {error}")
        return 1
    finally:
        if solver is not None:
            solver.close()


def auto_turn_loop(args: Any) -> int:
    """Run several consecutive collect→C#→click decisions in one process.

    After the first iteration every iteration waits for the current decision
    screen to clear and then for the next fresh decision, so the 20s countdown
    starts near 19s again. If a round ends and the game sits in the shop/result
    screen instead of the next decision, the loop stops cleanly and leaves the
    per-iteration evidence in a loop manifest under runs/<base>-loop/loop.json.
    """
    total = max(1, int(getattr(args, "auto_turns", 1) or 1))
    base = getattr(args, "run_id", "") or new_run_id("auto-loop")
    root = Path(getattr(args, "runs_root", "") or DEFAULT_RUNS_ROOT)
    loop_store = RunStore(run_id=f"{base}-loop", root=root)
    records: list[dict[str, Any]] = []
    from .hidden_state import RoundTracker

    hidden_tracker = RoundTracker()
    clicked = 0
    for index in range(total):
        run_id = f"{base}-t{index + 1}"
        iteration_args = copy.copy(args)
        iteration_args.run_id = run_id
        iteration_args.wait_new_decision = bool(
            getattr(args, "wait_new_decision", False) or index > 0
        )
        iteration_args.hidden_tracker = hidden_tracker
        print(
            f"[loop] === decision {index + 1}/{total}: run_id={run_id} "
            f"wait_new_decision={iteration_args.wait_new_decision} ==="
        )
        collector_fn = (
            collect_fast_info
            if (getattr(args, "fast_collect", False) or getattr(args, "auto_decide", False))
            else collect_info
        )
        rc = collector_fn(iteration_args)
        record: dict[str, Any] = {"iteration": index + 1, "run_id": run_id, "rc": rc}
        result_path = root / run_id / "tour" / "result.json"
        result: dict[str, Any] | None = None
        if result_path.is_file():
            try:
                result = json.loads(result_path.read_text(encoding="utf-8"))
            except Exception:
                result = None
        if result is not None:
            auto = result.get("auto") or {}
            response = auto.get("response") or {}
            record.update(
                {
                    "action": response.get("action"),
                    "value_if_stand": response.get("value_if_stand"),
                    "value_if_draw": response.get("value_if_draw"),
                    "elapsed_ms": response.get("elapsed_ms"),
                    "total_s": result.get("total_s"),
                    "solve_at_s": auto.get("solve_at_s"),
                    "click_at_s": auto.get("click_at_s"),
                    "clicked": auto.get("clicked"),
                    "auto_error": auto.get("error"),
                    "warnings": auto.get("warnings"),
                    "unknown_enchantments": (result.get("observation") or {})
                    .get("meta", {})
                    .get("unknown_enchantments"),
                    "hidden_state": (result.get("observation") or {})
                    .get("meta", {})
                    .get("hidden_state"),
                }
            )
            if auto.get("clicked"):
                clicked += 1
        records.append(record)
        loop_store.write_json(
            "loop.json",
            {
                "base_run_id": base,
                "requested_decisions": total,
                "clicked_decisions": clicked,
                "hidden_state": hidden_tracker.snapshot(),
                "iterations": records,
            },
        )
        if rc != 0:
            print(f"[loop] 第 {index + 1} 次采集未完成（rc={rc}），循环停止；可能已到商店/结算。")
            break
        if not record.get("clicked"):
            print(f"[loop] 第 {index + 1} 次没有成功点击，循环停止。")
            break
    print(
        f"[loop] 完成 {clicked}/{total} 次点击；manifest={loop_store.file('loop.json')}"
    )
    return 0 if clicked else 1


def persistent_tracker_path(run_id: str, root: Path | str) -> Path | None:
    """State file shared by the per-decision subprocesses of one client-driven run.

    The cross-round runner spawns a fresh ``capture --auto-decide`` bridge call
    for every decision (run ids ``<base>-tN``), so an in-memory tracker would be
    recreated on every turn and lose guard_used / limit_used / limit_triggers.
    Persisting it under ``runs/<base>-loop/`` keeps the same continuity as the
    in-process ``auto_round_loop``.  Ad-hoc run ids without ``-tN`` stay
    ephemeral.
    """
    base, sep, suffix = run_id.rpartition("-t")
    if not sep or not base or not suffix.isdigit():
        return None
    return Path(root) / f"{base}-loop" / "hidden_tracker.json"


def load_persistent_tracker(path: Path | None) -> Any:
    from .hidden_state import RoundTracker

    if path is not None and path.is_file():
        try:
            return RoundTracker.from_state(json.loads(path.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001 - a corrupt state file starts fresh
            pass
    return RoundTracker()


def save_persistent_tracker(path: Path | None, tracker: Any) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(tracker.export_state(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001 - persistence is best-effort
        pass


def _soft_aces_from_hand(hand: tuple[Card, ...], limit: int) -> int:
    if not any(card.rank == "A" for card in hand):
        return 0
    try:
        import sys
        from pathlib import Path as _Path

        root = _Path(__file__).resolve().parents[2]
        for _path in (root, root / "archive_python"):
            if str(_path) not in sys.path:
                sys.path.insert(0, str(_path))
        import round_dp as engine

        cards = [engine.Card(card.rank, card.suit, card.enchant, card.bonus) for card in hand]
        _, aces, _ = engine.settle(cards, limit)
        return int(aces)
    except Exception:
        return 0


def _build_observation(
    tour: dict[str, Any], tracker: Any = None
) -> dict[str, Any] | None:
    """Merge tour panels into the canonical RoundView wire format.

    pid mapping: 0=self, 1=left, 2=top, 3=right.  ``tracker`` (a
    ``hidden_state.RoundTracker`` owned by the caller) persists the round's
    hidden counters across consecutive decisions.  Without a tracker a
    one-off tracker is used: it still fills the turn-1 counters, but cannot
    know draws from earlier turns.
    """
    pid_map = {"self": 0, "left": 1, "top": 2, "right": 3}
    board_statuses = (tour.get("board") or {}).get("statuses") or {}
    players: list[PlayerState] = []
    effects: dict[int, tuple[EffectSpec, ...]] = {}
    for key in ("self", "left", "top", "right"):
        rec = tour.get("players", {}).get(key)
        if not rec or not rec.get("opened"):
            return None
        if rec.get("deck_ready") is False:
            # The 牌库 tab never opened / never became readable; the deck OCR
            # would describe whatever page was on screen (e.g. the hand page).
            return None
        status = board_statuses.get(key, "active")
        if status not in ("active", "stand", "bust"):
            status = "active"
        hand_cards = rec.get("hand_cards") or []
        if not hand_cards and rec.get("hand_card"):
            hand_cards = [rec["hand_card"]]
        sidebar = rec.get("sidebar") or {}
        board = tour.get("board") or {}
        if status == "bust" and (
            sidebar.get("points") is None or sidebar.get("limit") is None
        ):
            # Eliminated players' info panels hide the points readout; the
            # board marks them 已淘汰 → bust. Their points are irrelevant to
            # the remaining active players, so fill a valid placeholder from
            # the board (or 0) instead of rejecting the whole observation.
            if sidebar.get("points") is None:
                sidebar = {**sidebar, "points": (board.get("scores") or {}).get(key) or 0}
            if sidebar.get("limit") is None:
                sidebar = {
                    **sidebar,
                    "limit": (board.get("limits") or {}).get(key) or 21,
                }
        if sidebar.get("points") is None and status != "bust" and not hand_cards:
            # Round-start screens can show 当前点数 "-" for an active player
            # with zero hand cards (observed at round 4 turn 1: right had
            # 0/15 hand, "-" points, +1 extra, limit 18). Treat "-" as 0
            # points instead of dropping the whole decision.
            sidebar = {**sidebar, "points": (board.get("scores") or {}).get(key) or 0}
        if sidebar.get("points") is None or sidebar.get("limit") is None:
            return None
        # 牌面显示的是当前有效点数（7的引力 / 换血 直接改写数字，没有独立
        # bonus 徽标）：OCR 的 rank 即当前点数，bonus 固定 0。见 meta.point_policy。
        hand_enchant_values = list((rec.get("hand") or {}).get("enchants") or [])
        valid_enchant = {"", "多彩", "黄金", "回溯", "王国"}
        hand_tuple_list: list[Card] = []
        unknown_enchantments = 0
        for index, hc in enumerate(hand_cards):
            enchant = hand_enchant_values[index] if index < len(hand_enchant_values) else ""
            if enchant not in valid_enchant:
                unknown_enchantments += 1
                enchant = ""
            hand_tuple_list.append(Card(hc[1], hc[0], enchant))
        hand_tuple: tuple[Card, ...] = tuple(hand_tuple_list)
        if rec.get("hand", {}).get("declared_count") not in (0, None) and len(hand_tuple) != int(
            rec.get("hand", {}).get("declared_count", 0)
        ):
            return None
        enriched = rec.get("deck_remaining_enriched")
        known_cards: list[Card] = []
        if enriched:
            for suit in SUIT_ROW_ORDER:
                for entry in enriched.get(suit, []):
                    enchant = entry.get("enchant", "")
                    if enchant not in valid_enchant:
                        unknown_enchantments += 1
                        enchant = ""
                    known_cards.append(Card(entry["rank"], suit, enchant))
        else:
            rows = rec.get("deck_remaining") or {}
            known_cards = [
                Card(rank, suit) for suit in SUIT_ROW_ORDER for rank in rows.get(suit, [])
            ]
        known = tuple(known_cards)
        # 牌库页的“总计”包含手牌；未读出点数的槽位(unknown_slots)不进入
        # known_deck，但仍是牌库里的未知牌，必须计入 deck_count。
        deck_info = rec.get("deck") or {}
        total = deck_info.get("total")
        unknown_slots = deck_info.get("unknown_slots") or []
        deck_count = len(known)
        if isinstance(total, int) and total >= len(known) + len(hand_cards):
            deck_count = total - len(hand_cards)
        elif unknown_slots:
            deck_count = len(known) + len(unknown_slots)
        pid = pid_map[key]
        players.append(
            PlayerState(
                pid=pid,
                known_deck=known,
                deck_count=deck_count,
                hand=hand_tuple,
                points=int(sidebar["points"]),
                limit=int(sidebar["limit"]),
                extra=int(sidebar.get("extra", 0) or 0),
                status=status,
                soft_aces=_soft_aces_from_hand(hand_tuple, int(sidebar["limit"])),
                guard_used=False,
                limit_used=False,
                limit_triggers=0,
            )
        )
        effects[pid] = tuple(EffectSpec(name) for name in rec.get("blessings", {}).get("names", []))
    try:
        view = RoundView(tuple(players), effects)
        from .hidden_state import RoundTracker

        ephemeral_tracker = tracker is None
        if tracker is None:
            tracker = RoundTracker()
        board = tour.get("board") or {}
        try:
            view = tracker.observe(
                view,
                turn_no=board.get("turn_no"),
                round_no=board.get("round_no"),
            )
        except Exception as error:  # noqa: BLE001 - never drop an observation
            tracker.warnings.append(f"hidden state tracker failed: {error!r}")
        representation = view.to_wire()
        representation["meta"] = {
            "source": "live info tour",
            "note": "chosen suits of choice blessings remain unavailable (majority-suit fallback); card numbers are the displayed effective points (point modifiers are already baked into the shown rank, bonus=0); unknowns become none/majority fallback",
            "unknown_enchantments": unknown_enchantments,
            "point_policy": "effective-point re-base (screen shows the modified number; rank=shown, bonus=0)",
            "hidden_state": tracker.snapshot(),
            "hidden_tracker_ephemeral": ephemeral_tracker,
        }
        return representation
    except Exception:
        return None
