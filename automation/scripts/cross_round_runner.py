"""Cross-round orchestrator for the normal (non-elevated) desktop side.

Unlike the long ``capture --auto-rounds`` bridge request, this runner only
occupies the elevated bridge for *one decision at a time*:

    local ScreenDC capture + OCR (state polling)  →  bridge_call capture --auto-decide
    →  wait for the click to settle / next state  →  ...

So console logs are live, the bridge is idle while you manually clear 点数小结
and shop, and closing the console / running stop_cross_round_auto.bat stops the
loop cleanly without leaving a long bridge request behind.

Entry point: ``start_cross_round_auto.bat`` (recommended).
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve()
AUTOMATION = HERE.parents[1]
if str(AUTOMATION) not in sys.path:
    sys.path.insert(0, str(AUTOMATION))

from endfield_autotest import cross_round as cr  # noqa: E402
from endfield_autotest.controls import controls_path as live_controls_path, load_controls  # noqa: E402
from endfield_autotest.live_display import publish_progress, publish_waiting  # noqa: E402
from endfield_autotest.maa_io import Win32Session  # noqa: E402
from endfield_autotest.storage import DEFAULT_RUNS_ROOT, RunStore, new_run_id  # noqa: E402
from endfield_autotest.vision import MaaOcr  # noqa: E402

BRIDGE_STATUS = AUTOMATION / ".elevated_bridge" / "status.json"
BRIDGE_CALL = HERE.parent / "bridge_call.py"
BRIDGE_DECISION_TIMEOUT = "180"


def _pid_alive(pid: int) -> bool:
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        kernel32.CloseHandle(handle)
        return True
    except Exception:
        return False


def _acquire_lock(lock_file: Path) -> int | None:
    """Return the old live PID if another runner holds the lock."""
    try:
        if lock_file.is_file():
            old = int(json.loads(lock_file.read_text(encoding="utf-8")).get("pid", 0))
            if old and old != os.getpid() and _pid_alive(old):
                return old
    except Exception:
        pass
    try:
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        lock_file.write_text(
            json.dumps({"pid": os.getpid(), "started_at": time.time()}), encoding="utf-8"
        )
    except Exception:
        pass
    return None


def _bridge_ready() -> bool:
    try:
        data = json.loads(BRIDGE_STATUS.read_text(encoding="utf-8"))
        if data.get("state") != "ready":
            return False
        pid = int(data.get("pid", 0))
        return bool(pid) and _pid_alive(pid)
    except Exception:
        return False


def _session_options(args: argparse.Namespace) -> tuple[str, str]:
    try:
        from endfield_autotest.live import load_live_config

        cfg = load_live_config(getattr(args, "config", None))
    except Exception:
        cfg = None
    capture_method = getattr(args, "method", "") or (cfg.capture_method if cfg else "ScreenDC")
    # This side only captures/polls; the elevated bridge performs all input.
    # PostMessage avoids needless Seize setup in the non-elevated process.
    input_method = getattr(args, "input_method", "") or "PostMessage"
    return capture_method, input_method


def _run_bridge_decision(
    args: argparse.Namespace, run_id: str, control_file: Path | None = None
) -> int:
    cmd = [
        sys.executable,
        str(BRIDGE_CALL),
        "capture",
        "--collect-info",
        "--auto-decide",
        "--run-id",
        run_id,
    ]
    if control_file is not None:
        cmd += ["--control-file", str(control_file)]
    if getattr(args, "players", ""):
        cmd += ["--players", str(args.players)]
    if getattr(args, "runs_root", ""):
        cmd += ["--runs-root", str(args.runs_root)]
    if getattr(args, "hwnd", 0):
        cmd += ["--hwnd", str(args.hwnd)]
    if getattr(args, "method", ""):
        cmd += ["--method", str(args.method)]
    if getattr(args, "input_method", ""):
        cmd += ["--input-method", str(args.input_method)]
    env = os.environ.copy()
    env["ENDFIELD_BRIDGE_TIMEOUT"] = BRIDGE_DECISION_TIMEOUT
    print("[cross] 调用管理员桥：采集 4 家 → C# 求解 → 按开关决定是否点击（约 7 秒）...", flush=True)
    completed = subprocess.run(cmd, cwd=str(AUTOMATION), env=env)
    return int(completed.returncode)


def run(args: argparse.Namespace) -> int:
    base = getattr(args, "run_id", "") or new_run_id("cross-round")
    root = Path(getattr(args, "runs_root", "") or DEFAULT_RUNS_ROOT)
    controls_file = live_controls_path(root / "live-display")
    control_state = load_controls(controls_file)
    loop_store = RunStore(run_id=f"{base}-loop", root=root)
    stop_file = Path(getattr(args, "stop_file", "") or cr.cross_round_stop_path(root))
    lock_file = Path(getattr(args, "lock_file", "") or (root / "live-display" / "cross-round.lock"))
    poll_s = max(0.2, float(getattr(args, "poll", cr.CROSS_POLL_S) or cr.CROSS_POLL_S))
    _settle_raw = getattr(args, "decision_settle", None)
    decision_settle_s = (
        cr.DECISION_SETTLE_S if _settle_raw is None else max(0.0, float(_settle_raw))
    )
    max_minutes = float(getattr(args, "max_minutes", 0) or 0)
    capture_method, input_method = _session_options(args)
    hwnd = getattr(args, "hwnd", 0) or None
    try:
        stop_file.unlink()
    except OSError:
        pass

    records: list[dict[str, Any]] = []
    iterations = 0
    clicked = 0
    stop_reason = ""
    started = time.monotonic()
    last_state: str | None = None
    last_note: str | None = None
    need_clear = bool(getattr(args, "wait_new_decision", False))

    def halted() -> bool:
        return stop_file.is_file() or (
            max_minutes > 0 and time.monotonic() - started >= max_minutes * 60
        )

    def write_manifest() -> None:
        loop_store.write_json(
            "loop.json",
            {
                "mode": "cross_round_client",
                "base_run_id": base,
                "requested_decisions": None,
                "decisions_attempted": iterations,
                "clicked_decisions": clicked,
                "stop_reason": stop_reason or "running",
                "last_state": last_state,
                "controls": {
                    "auto_predict": control_state.auto_predict,
                    "auto_click": control_state.auto_click,
                },
                "iterations": records,
            },
        )

    def publish_status(state: str) -> None:
        nonlocal last_state, last_note
        note = cr.status_note_for_state(state)
        if state != last_state or note != last_note:
            publish_progress(base, "waiting", note=note)
            print(f"[cross] {note}", flush=True)
            last_state, last_note = state, note
            write_manifest()

    print(f"[cross] 跨轮自动决策开启（客户端调度）：base={base}", flush=True)
    print("[cross] 决策界面自动采集/判断/点击；点数小结与商店由你手动操作，退出商店后自动继续。", flush=True)
    print("[cross] 请让游戏窗口保持在前台；实时状态可看采集监视 GUI。", flush=True)
    if not _bridge_ready():
        print("[cross] 错误：管理员桥未就绪。请先运行 scripts\\start_elevated_bridge.bat（管理员）。", flush=True)
        return 3
    old_pid = _acquire_lock(lock_file)
    if old_pid is not None:
        print(
            f"[cross] 已有跨轮自动决策在运行（pid={old_pid}），本次不重复启动。"
            "如需重启，先运行 stop_cross_round_auto.bat。",
            flush=True,
        )
        return 0
    publish_waiting(base, note="跨轮自动决策已开启 · 等待决策界面")
    write_manifest()

    try:
        while True:
            if halted():
                stop_reason = "手动停止" if stop_file.is_file() else "达到时限"
                break

            # ---------- local screen polling; no bridge request held ----------
            state: str | None = None
            try:
                with Win32Session(
                    hwnd=hwnd, capture_method=capture_method, input_method=input_method
                ) as session:
                    ocr = MaaOcr(session.controller)
                    decision_since: float | None = None
                    while True:
                        if halted():
                            stop_reason = "手动停止" if stop_file.is_file() else "达到时限"
                            break
                        image = session.capture()
                        state = cr.detect_ui_state(ocr, image)

                        if need_clear:
                            if state == "decision":
                                publish_status("clearing")
                                time.sleep(cr.CLEAR_POLL_S)
                                continue
                            need_clear = False
                            last_state = None
                            last_note = None

                        new_controls = load_controls(controls_file)
                        if new_controls != control_state:
                            control_state = new_controls
                            print(
                                "[cross] 自动开关：自动胜率预测="
                                + ("开" if control_state.auto_predict else "关")
                                + "，自动点选决策="
                                + ("开" if control_state.auto_click else "关"),
                                flush=True,
                            )
                            write_manifest()
                        if state == "decision" and not control_state.auto_predict:
                            # 预测关闭：不采集、不求解、不点击；继续轻量轮询。
                            decision_since = None
                            publish_status("predict_off")
                            time.sleep(poll_s)
                            continue

                        if state == "decision":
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
                            print("[cross] 检测到终局结算，跨轮自动决策停止。", flush=True)
                            break
                        if state == "lobby" and iterations > 0:
                            stop_reason = "已返回大厅"
                            print("[cross] 检测到已返回大厅，跨轮自动决策停止。", flush=True)
                            break
                        publish_status(state)
                        time.sleep(poll_s)
                    if stop_reason:
                        break
            except KeyboardInterrupt:
                stop_reason = "手动中断"
                print("\n[cross] 收到 Ctrl+C，准备停止。", flush=True)
                break
            except Exception as error:  # noqa: BLE001
                print(f"[cross] 状态检测异常（稍后重试）: {type(error).__name__}: {error}", flush=True)
                publish_progress(base, "waiting", note="跨轮 · 状态检测异常，重试中")
                time.sleep(1.0)
                continue

            if state != "decision":
                continue

            control_state = load_controls(controls_file)
            if not control_state.auto_predict:
                continue

            # ---------- one decision through the elevated bridge ----------
            if halted():
                stop_reason = "手动停止" if stop_file.is_file() else "达到时限"
                break
            if not _bridge_ready():
                stop_reason = "管理员桥不可用"
                print("[cross] 管理员桥已不可用，停止。", flush=True)
                break
            iterations += 1
            run_id = f"{base}-t{iterations}"
            print(f"[cross] === decision {iterations}: run_id={run_id} ===", flush=True)
            try:
                rc = _run_bridge_decision(args, run_id, controls_file)
            except KeyboardInterrupt:
                stop_reason = "手动中断"
                print("\n[cross] 收到 Ctrl+C，准备停止。", flush=True)
                break
            except Exception as error:  # noqa: BLE001
                print(f"[cross] 调用管理员桥失败: {type(error).__name__}: {error}", flush=True)
                rc = 1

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
            need_clear = True  # never re-fire on the same still-visible decision
            write_manifest()
            if rc in (3, 4):
                stop_reason = "管理员桥不可用"
                print(f"[cross] 管理员桥返回 rc={rc}，停止。", flush=True)
                break
            if rc != 0:
                print(f"[cross] 本次采集未完成（rc={rc}）；继续检测下一决策。", flush=True)
            elif not record.get("clicked"):
                print("[cross] 本次未点击；继续检测下一决策。", flush=True)
            time.sleep(0.15)
    finally:
        try:
            lock_file.unlink()
        except OSError:
            pass
        try:
            stop_file.unlink()
        except OSError:
            pass
        if stop_reason == "手动中断":
            try:
                publish_progress(base, "waiting", note="跨轮已停止 · 手动中断")
            except Exception:
                pass
        elif stop_reason:
            try:
                publish_progress(base, "waiting", note=f"跨轮已停止 · {stop_reason}")
                print(f"[cross] 结束：{stop_reason}；完成 {clicked}/{iterations} 次点击。", flush=True)
            except Exception:
                pass
        write_manifest()
    return 0 if clicked or stop_reason else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="跨轮连续自动决策（客户端调度，推荐）")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--runs-root", default=str(DEFAULT_RUNS_ROOT))
    parser.add_argument("--config", default=None)
    parser.add_argument("--hwnd", type=int, default=0)
    parser.add_argument("--method", default="")
    parser.add_argument("--input-method", default="")
    parser.add_argument("--players", default="self,left,top,right")
    parser.add_argument("--poll", type=float, default=cr.CROSS_POLL_S)
    parser.add_argument("--decision-settle", type=float, default=cr.DECISION_SETTLE_S)
    parser.add_argument("--max-minutes", type=float, default=0.0)
    parser.add_argument("--stop-file", default="")
    parser.add_argument("--wait-new-decision", action="store_true")
    args = parser.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
