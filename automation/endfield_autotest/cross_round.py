"""Cross-round continuous auto-decision loop.

用法：``capture --collect-info --auto-decide --auto-rounds``（推荐用
``start_cross_round_auto.bat``）。

状态机：
- 检测到真正的决策界面（底部抽牌/停牌按钮可见，且未在“发牌中”）→ 调快速采集/C# 求解/点击；
- 点击后先等当前决策界面消失，避免对同一个决策重复点击；
- 非决策界面（点数小结 / 商店 / 发牌中 / 匹配大厅）只轮询等待，由用户手动操作；
- 商店退出后自动检测到下一轮决策并继续；
- 终局结算（或完成过决策后回到大厅）结束循环；
- 可按 ``scripts/stop_cross_round_auto.bat`` 写停止标记（或超时）退出。
"""

from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any

from .hidden_state import RoundTracker
from .controls import controls_path, load_controls
from .info_probe import _is_decision, _small_ocr
from .live_display import publish_progress, publish_waiting
from .maa_io import Win32Session
from .storage import DEFAULT_RUNS_ROOT, RunStore, new_run_id
from .vision import MaaOcr

CROSS_POLL_S = 0.55
CLEAR_POLL_S = 0.32
DECISION_SETTLE_S = 1.2

# Short status notes shown in the GUI phase badge while the loop waits.
STATE_NOTES = {
    "shop": "跨轮 · 商店：请手动选购并退出",
    "round_summary": "跨轮 · 点数小结：请手动继续",
    "dealing": "跨轮 · 发牌中，等待下一决策",
    "lobby": "跨轮 · 等待开始对局（请手动开局）",
    "unknown": "跨轮已开启 · 等待下一决策界面",
    "clearing": "跨轮 · 等待本次操作生效…",
    "stabilizing": "跨轮 · 决策界面已出现，等待画面稳定…",
    "predict_off": "自动胜率预测已关闭 · 开启后自动开始",
}


def _joined_roi(ocr: MaaOcr, image: Any, roi: tuple[int, int, int, int], scale: int = 2) -> str:
    return "".join(_small_ocr(ocr, image, roi, scale=scale)).replace(" ", "")


def _is_dealing_text(ocr: MaaOcr, image: Any) -> bool:
    text = _joined_roi(ocr, image, (80, 45, 220, 95), scale=2)
    return "发牌中" in text or "首张牌发牌" in text


def detect_ui_state(ocr: MaaOcr, image: Any) -> str:
    """Classify the current 1280x720 game screen cheaply.

    Returns one of: decision, shop, round_summary, match_end, lobby, dealing,
    unknown.  A decision is only reported when the fixed bottom 抽牌/停牌
    buttons are visible AND the deal animation text is gone.
    """
    if _is_decision(ocr, image):
        return "dealing" if _is_dealing_text(ocr, image) else "decision"

    top = _joined_roi(ocr, image, (540, 10, 740, 110), scale=1)
    if "结束购买" in top or "商店即将关闭" in top:
        return "shop"

    left = _joined_roi(ocr, image, (20, 115, 300, 90), scale=2)
    if "点数小结" in left:
        return "round_summary"
    if "终局结算" in left:
        return "match_end"

    bottom_right = _joined_roi(ocr, image, (880, 610, 360, 95), scale=2)
    if "再来一局" in bottom_right or "前往大厅" in bottom_right:
        return "match_end"
    if "开始匹配" in bottom_right or "训练模式" in bottom_right:
        return "lobby"

    if _is_dealing_text(ocr, image):
        return "dealing"

    # Fallback for a shop screen whose header buttons were misread.
    side = _joined_roi(ocr, image, (180, 75, 170, 65), scale=2)
    if "商店" in side:
        return "shop"
    return "unknown"


def cross_round_stop_path(runs_root: Path | str | None = None) -> Path:
    root = Path(runs_root) if runs_root else DEFAULT_RUNS_ROOT
    return root / "live-display" / "cross-round.stop"


def status_note_for_state(state: str) -> str:
    return STATE_NOTES.get(state, STATE_NOTES["unknown"])


def _load_live_session_options(args: Any) -> tuple[str, str]:
    try:
        from .live import load_live_config

        cfg = load_live_config(getattr(args, "config", None))
    except Exception:
        cfg = None
    capture_method = getattr(args, "method", "") or (cfg.capture_method if cfg else "ScreenDC")
    input_method = getattr(args, "input_method", "") or (cfg.input_method if cfg else "Seize")
    return capture_method, input_method


def auto_round_loop(args: Any) -> int:
    """Keep handling decision screens across rounds until match end/stop."""
    from .collector import collect_fast_info

    base = getattr(args, "run_id", "") or new_run_id("cross-round")
    root = Path(getattr(args, "runs_root", "") or DEFAULT_RUNS_ROOT)
    controls_file = controls_path(root / "live-display")
    loop_store = RunStore(run_id=f"{base}-loop", root=root)
    stop_file = Path(getattr(args, "cross_stop_file", "") or cross_round_stop_path(root))
    poll_s = max(0.2, float(getattr(args, "cross_poll", CROSS_POLL_S) or CROSS_POLL_S))
    _settle_raw = getattr(args, "cross_decision_settle", None)
    decision_settle_s = (
        DECISION_SETTLE_S if _settle_raw is None else max(0.0, float(_settle_raw))
    )
    max_minutes = float(getattr(args, "cross_max_minutes", 0) or 0)
    capture_method, input_method = _load_live_session_options(args)
    hwnd = getattr(args, "hwnd", 0) or None

    try:
        stop_file.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass

    records: list[dict[str, Any]] = []
    hidden_tracker = RoundTracker()
    iterations = 0
    clicked = 0
    stop_reason = ""
    started = time.monotonic()
    last_state: str | None = None
    last_note: str | None = None
    need_clear = bool(getattr(args, "wait_new_decision", False))

    def halted() -> bool:
        if stop_file.is_file():
            return True
        if max_minutes > 0 and time.monotonic() - started >= max_minutes * 60:
            return True
        return False

    def write_manifest() -> None:
        loop_store.write_json(
            "loop.json",
            {
                "mode": "cross_round",
                "base_run_id": base,
                "requested_decisions": None,
                "decisions_attempted": iterations,
                "clicked_decisions": clicked,
                "stop_reason": stop_reason or "running",
                "last_state": last_state,
                "hidden_state": hidden_tracker.snapshot(),
                "iterations": records,
            },
        )

    def publish_status(state: str) -> None:
        nonlocal last_state, last_note
        note = status_note_for_state(state)
        if state != last_state or note != last_note:
            publish_progress(base, "waiting", note=note)
            print(f"[cross] {note}")
            last_state, last_note = state, note
            write_manifest()

    def check_halt_reason() -> str | None:
        if stop_file.is_file():
            return "手动停止"
        if max_minutes > 0 and time.monotonic() - started >= max_minutes * 60:
            return "达到时限"
        return None

    print(f"[cross] 跨轮自动决策开启：base={base}")
    print("[cross] 决策界面自动处理；点数小结/商店由你手动操作，退出商店后自动继续；终局结算停止。")
    publish_waiting(base, note="跨轮自动决策已开启 · 等待决策界面")

    try:
        while True:
            reason = check_halt_reason()
            if reason:
                stop_reason = reason
                break

            # ---------- poll until a usable decision screen appears ----------
            try:
                with Win32Session(
                    hwnd=hwnd, capture_method=capture_method, input_method=input_method
                ) as session:
                    ocr = MaaOcr(session.controller)
                    decision_since: float | None = None
                    while True:
                        reason = check_halt_reason()
                        if reason:
                            stop_reason = reason
                            break
                        image = session.capture()
                        state = detect_ui_state(ocr, image)

                        if need_clear:
                            if state == "decision":
                                publish_status("clearing")
                                time.sleep(CLEAR_POLL_S)
                                continue
                            need_clear = False
                            last_state = None
                            last_note = None

                        if state == "decision" and not load_controls(controls_file).auto_predict:
                            decision_since = None
                            publish_status("predict_off")
                            time.sleep(poll_s)
                            continue

                        if state == "decision":
                            # Wait a moment for the buttons/deal animation to
                            # settle before touching info panels. Entering the
                            # first round can show the buttons while sidebar /
                            # hand text is still fading in.
                            now = time.monotonic()
                            if decision_since is None:
                                decision_since = now
                                publish_status("stabilizing")
                                time.sleep(0.25)
                                continue
                            if now - decision_since < decision_settle_s:
                                time.sleep(0.2)
                                continue
                            break
                        decision_since = None
                        if state == "match_end":
                            stop_reason = "终局结算"
                            print("[cross] 检测到终局结算，跨轮自动决策停止。")
                            break
                        if state == "lobby" and iterations > 0:
                            stop_reason = "已返回大厅"
                            print("[cross] 检测到已返回大厅，跨轮自动决策停止。")
                            break
                        publish_status(state)
                        time.sleep(poll_s)
                    if stop_reason:
                        break
            except Exception as error:  # noqa: BLE001
                print(f"[cross] 状态检测异常（稍后重试）: {type(error).__name__}: {error}")
                publish_progress(base, "waiting", note=f"跨轮 · 状态检测异常，重试中")
                time.sleep(1.0)
                continue

            # ---------- decision screen is live: collect → solve → click ----------
            reason = check_halt_reason()
            if reason:
                stop_reason = reason
                break
            if not load_controls(controls_file).auto_predict:
                continue
            iterations += 1
            run_id = f"{base}-t{iterations}"
            iteration_args = copy.copy(args)
            iteration_args.run_id = run_id
            iteration_args.wait_new_decision = False
            # Same tracker object for the whole loop: it carries guard_used /
            # limit_used / limit_triggers from one decision screen to the next
            # and resets itself when board turn_no == 1.
            iteration_args.hidden_tracker = hidden_tracker
            iteration_args.control_file = str(controls_file)
            print(f"[cross] === decision {iterations}: run_id={run_id} ===")
            rc = collect_fast_info(iteration_args)

            result_path = root / run_id / "tour" / "result.json"
            result: dict[str, Any] | None = None
            if result_path.is_file():
                try:
                    result = json.loads(result_path.read_text(encoding="utf-8"))
                except Exception:
                    result = None
            record: dict[str, Any] = {"iteration": iterations, "run_id": run_id, "rc": rc}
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
                        "round_no": (result.get("board") or {}).get("round_no"),
                        "turn_no": (result.get("board") or {}).get("turn_no"),
                    }
                )
                if auto.get("clicked"):
                    clicked += 1
            records.append(record)
            last_state = "after_decision"
            last_note = None
            # Whatever happened, do not immediately re-fire on the same screen:
            # wait until the decision screen disappears before looking for the next.
            need_clear = True
            write_manifest()
            if rc != 0:
                print(f"[cross] 本次采集未完成（rc={rc}）；继续自动检测下一决策，不退出。")
            elif not record.get("clicked"):
                print("[cross] 本次未点击；继续自动检测下一决策。")
            time.sleep(0.15)
    finally:
        try:
            stop_file.unlink()
        except OSError:
            pass
        if stop_reason:
            note = f"跨轮已停止 · {stop_reason}"
            publish_progress(base, "waiting", note=note)
            print(f"[cross] 结束：{stop_reason}；完成 {clicked}/{iterations} 次点击。")
        write_manifest()
    return 0 if clicked or stop_reason in ("终局结算", "已返回大厅", "手动停止", "达到时限") else 1


__all__ = [
    "CROSS_POLL_S",
    "CLEAR_POLL_S",
    "STATE_NOTES",
    "auto_round_loop",
    "cross_round_stop_path",
    "detect_ui_state",
    "status_note_for_state",
]
