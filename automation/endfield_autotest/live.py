"""Semi-automatic live loop: MaaFramework capture -> observation JSON -> C# decision.

This is the bridge between the verified offline harness and a fully calibrated
vision observer. Until screenshot ROIs are calibrated, an observation JSON can
be filled from a captured screenshot; the decision, click and event log path are
already the same ones a future automatic observer will feed.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from .bridge import PROJECT_ROOT, SolverClient
from .evaluator import evaluate_run, render_markdown
from .maa_io import (
    DEFAULT_CAPTURE_METHOD,
    DEFAULT_INPUT_METHOD,
    MaaIOError,
    Win32Session,
)
from .schema import DecisionRequest, RoundView, ValidationError
from .storage import DEFAULT_RUNS_ROOT, RunStore, new_run_id

DEFAULT_LIVE_CONFIG = PROJECT_ROOT / "automation" / "resources" / "live_config.json"


@dataclass(frozen=True)
class LiveConfig:
    capture_method: str = DEFAULT_CAPTURE_METHOD
    input_method: str = DEFAULT_INPUT_METHOD
    keyboard_method: str | None = None
    actions: dict[str, dict[str, int | None]] | None = None
    option_dir: str | None = None


def load_live_config(path: str | os.PathLike[str] | None = None) -> LiveConfig:
    config_path = Path(path) if path else DEFAULT_LIVE_CONFIG
    if not config_path.is_file():
        return LiveConfig(actions={})
    data = json.loads(config_path.read_text(encoding="utf-8"))
    return LiveConfig(
        capture_method=str(data.get("capture_method", DEFAULT_CAPTURE_METHOD)),
        input_method=str(data.get("input_method", DEFAULT_INPUT_METHOD)),
        keyboard_method=data.get("keyboard_method"),
        actions=dict(data.get("actions", {})),
        option_dir=data.get("option_dir"),
    )


def load_observation(path: str | os.PathLike[str]) -> tuple[RoundView, dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or "view" not in data:
        raise ValidationError("observation 文件必须包含 view 与 effects（格式见 examples/observation.example.json）")
    return RoundView.from_wire(data), dict(data.get("meta", {}))


def _store_for(run_id: str, runs_root: str | os.PathLike[str]) -> RunStore:
    root = Path(runs_root)
    if not run_id:
        run_id = new_run_id("live")
    return RunStore(run_id=run_id, root=root)


def capture_command(args: argparse.Namespace) -> int:
    if getattr(args, "auto_rounds", False):
        from .cross_round import auto_round_loop

        args.collect_info = True
        args.auto_decide = True
        return auto_round_loop(args)
    if getattr(args, "collect_info", False):
        from .collector import auto_turn_loop, collect_fast_info, collect_info

        if int(getattr(args, "auto_turns", 1) or 1) > 1:
            return auto_turn_loop(args)
        if getattr(args, "fast_collect", False) or getattr(args, "auto_decide", False):
            return collect_fast_info(args)
        return collect_info(args)
    if getattr(args, "probe_info_targets", False):
        from .info_probe import run_info_probe

        return run_info_probe(args)
    config = load_live_config(args.config)
    method = args.method or config.capture_method
    input_method = args.input_method or config.input_method
    analysis_summary = None
    annotated_path = None
    analysis_json_path = None
    try:
        with Win32Session(
            hwnd=args.hwnd or None,
            capture_method=method,
            input_method=input_method,
            keyboard_method=config.keyboard_method,
            option_dir=config.option_dir,
        ) as session:
            image = session.capture()
            store = _store_for(args.run_id, args.runs_root or DEFAULT_RUNS_ROOT)
            tag = args.tag or datetime.now().strftime("shot-%H%M%S")
            safe_tag = "".join(char if char.isalnum() or char in "-_" else "_" for char in tag)
            path = store.file(f"screens/{safe_tag}.png")
            session.save(image, path)
            hwnd = session.hwnd
            shape = [int(value) for value in image.shape]
            if getattr(args, "analyze", False):
                from .vision import analyze_image_bgr, annotate_image

                analysis = analyze_image_bgr(
                    image, session.controller, model_dir=getattr(args, "ocr_model_dir", None)
                )
                annotated = annotate_image(image, analysis.items, store.file(f"screens/{safe_tag}.annotated.png"))
                payload = analysis.to_dict()
                json_path = store.write_json(f"screens/{safe_tag}.ocr.json", payload)
                analysis_summary = {
                    "hud": {key: value for key, value in payload["hud"].items() if key != "source"},
                    "buttons": payload["buttons"],
                    "warnings": payload["warnings"],
                    "ocr_count": payload["ocr_count"],
                    "annotated": str(annotated),
                    "json": str(json_path),
                }
                annotated_path = str(annotated)
                analysis_json_path = str(json_path)
    except Exception as error:  # noqa: BLE001 - CLI should return a clear diagnostic
        print(json.dumps({"ok": False, "error": f"{type(error).__name__}: {error}"}, ensure_ascii=False))
        return 1
    event = store.append(
        "capture",
        screenshot=str(path),
        hwnd=hwnd,
        shape=shape,
        capture_method=method,
        input_method=input_method,
    )
    if analysis_summary is not None:
        store.append(
            "screen_analysis",
            screenshot=str(path),
            annotated=annotated_path,
            json_path=analysis_json_path,
            **{key: value for key, value in analysis_summary.items() if key not in ("annotated", "json")},
        )
    result = {
        "ok": True,
        "run_id": store.run_id,
        "run_dir": str(store.run_dir),
        "screenshot": str(path),
        "hwnd": hwnd,
        "shape": shape,
        "capture_method": method,
        "analysis": analysis_summary,
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def recommend_command(args: argparse.Namespace) -> int:
    try:
        view, meta = load_observation(args.observation)
        warnings: list[str] = []
        view.validate_for_decision(args.observer_pid, warnings=warnings)
        arm = getattr(args, "arm", "model")
        mode = "baseline" if arm == "baseline" else (getattr(args, "mode", None) or "equilibrium")
        request = DecisionRequest(
            view=view,
            observer_pid=args.observer_pid,
            mode=mode,
            request_id=f"live-{uuid.uuid4().hex[:10]}",
            courage=args.courage,
        )
        with SolverClient(args.solver_exe, timeout=args.timeout) as client:
            response = client.call(request)
    except Exception as error:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(error).__name__}: {error}"}, ensure_ascii=False, indent=2))
        return 1

    execute = bool(args.execute)
    chosen_action = response.action if execute else None
    store: RunStore | None = None
    if execute or args.record or args.run_id:
        store = _store_for(args.run_id, args.runs_root or DEFAULT_RUNS_ROOT)
        store.append(
            "decision",
            arm=arm,
            game_id=args.game_id or "live",
            round_no=args.round_no,
            turn_no=args.turn_no,
            is_initial=args.turn_no == 1,
            observer_pid=args.observer_pid,
            chosen_action=chosen_action,
            request=request.to_wire(),
            response=response.raw,
            observation_meta=meta,
        )
        if execute and response.action is not None:
            config = load_live_config(args.config)
            target = (config.actions or {}).get(response.action, {})
            x, y = target.get("x"), target.get("y")
            ocr_buttons = bool(getattr(args, "ocr_buttons", False))
            if (x is None or y is None) and not ocr_buttons:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "error": f"live_config.json 尚未配置动作 {response.action} 的点击坐标；"
                                     "请先运行 capture，标定坐标后重试，加 --ocr-buttons 试用 OCR 找按钮，或去掉 --execute。",
                            "action": response.action,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 3
            ocr_used = False
            pre_path = None
            after_path = None
            try:
                with Win32Session(
                    hwnd=args.hwnd or None,
                    capture_method=config.capture_method,
                    input_method=config.input_method,
                    keyboard_method=config.keyboard_method,
                    option_dir=config.option_dir,
                ) as session:
                    if x is None or y is None:
                        # Experimental fallback: capture the current frame, locate
                        # 抽牌/停牌 by MaaFramework OCR, and click the text box center.
                        image = session.capture()
                        pre_path = store.file(
                            f"screens/preclick-{datetime.now().strftime('%H%M%S')}.png"
                        )
                        session.save(image, pre_path)
                        from .vision import analyze_image_bgr

                        analysis = analyze_image_bgr(image, session.controller)
                        button = analysis.buttons.get(response.action)
                        if button is None:
                            raise RuntimeError(
                                f"OCR 未在当前画面找到动作 {response.action} 的按钮候选；"
                                f"OCR 文字数={len(analysis.items)}，警告={analysis.warnings}"
                            )
                        x, y = int(button["x"]), int(button["y"])
                        ocr_used = True
                    session.click(int(x), int(y), settle=args.settle, hold_ms=getattr(args, "hold_ms", 0))
                    if args.capture_after:
                        image = session.capture()
                        after_path = store.file(
                            f"screens/after-{datetime.now().strftime('%H%M%S')}.png"
                        )
                        session.save(image, after_path)
            except Exception as error:  # noqa: BLE001
                store.append("error", message=f"click failed: {type(error).__name__}: {error}")
                print(json.dumps({"ok": False, "error": f"点击失败: {type(error).__name__}: {error}"}, ensure_ascii=False, indent=2))
                return 4
            store.append(
                "action_executed", action=response.action, x=int(x), y=int(y),
                after_screenshot=str(after_path) if after_path else None,
                before_screenshot=str(pre_path) if pre_path else None,
                source="ocr" if ocr_used else "config",
            )

    labels = {"draw": "抽牌", "stand": "停牌"}
    print("=" * 68)
    print(view.summary())
    print("-" * 68)
    for warning in warnings:
        print(f"⚠ {warning}")
    if response.action is not None:
        if response.mode == "baseline":
            print(f"建议: {labels.get(response.action, response.action)} ({response.action})  [baseline 对照臂]")
        else:
            print(
                f"建议: {labels.get(response.action, response.action)} ({response.action})  "
                f"U停={response.value_if_stand:.6f}  U抽={response.value_if_draw:.6f}  "
                f"U={response.value:.6f}  Δ={abs(response.value_if_draw - response.value_if_stand):.6f}"
            )
        print(f"solver: mode={response.mode} iterations={response.iterations} converged={response.converged} elapsed_ms={response.elapsed_ms}")
        if execute:
            print(f"已通过 MaaFramework 点击动作 {response.action}" + (f"；运行目录 {store.run_dir}" if store else ""))
        elif store:
            print(f"仅记录建议（未执行点击）；运行目录 {store.run_dir}")
    print("=" * 68)
    return 0


def record_round_command(args: argparse.Namespace) -> int:
    if not Path(args.runs_root).joinpath(args.run_id, "events.jsonl").exists():
        print(f"找不到运行目录: {Path(args.runs_root) / args.run_id}")
        return 1
    store = RunStore(run_id=args.run_id, root=Path(args.runs_root))
    stats = {
        "busted": args.busted,
        "score": args.score,
        "draws": args.draws,
    }
    store.append(
        "round_result",
        game_id=args.game_id,
        arm=getattr(args, "arm", "model"),
        round_no=args.round_no,
        win_share=args.win_share,
        stats=stats,
    )
    if args.report:
        report = evaluate_run(store.run_dir)
        store.finalize(report, render_markdown(report))
    print(json.dumps({"ok": True, "run_dir": str(store.run_dir), "round_no": args.round_no, "win_share": args.win_share}, ensure_ascii=False))
    return 0


def click_command(args: argparse.Namespace) -> int:
    """One explicit click through MaaFW (used for calibration and navigation)."""
    config = load_live_config(args.config)
    method = getattr(args, "method", "") or config.capture_method
    input_method = getattr(args, "input_method", "") or config.input_method
    store: RunStore | None = None
    after_path = None
    before_path = None
    try:
        with Win32Session(
            hwnd=args.hwnd or None,
            capture_method=method,
            input_method=input_method,
            keyboard_method=config.keyboard_method,
            option_dir=config.option_dir,
        ) as session:
            if args.before_capture:
                store = _store_for(args.run_id, args.runs_root or DEFAULT_RUNS_ROOT)
                before_path = store.file(
                    f"screens/{args.tag or 'before'}-before.png"
                )
                session.save(session.capture(), before_path)
            session.click(int(args.x), int(args.y), settle=args.settle, hold_ms=getattr(args, "hold_ms", 80))
            if args.capture_after:
                if store is None:
                    store = _store_for(args.run_id, args.runs_root or DEFAULT_RUNS_ROOT)
                after_path = store.file(
                    f"screens/{args.tag or 'click'}-after.png"
                )
                session.save(session.capture(), after_path)
    except Exception as error:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(error).__name__}: {error}"}, ensure_ascii=False, indent=2))
        return 1
    if store is not None:
        store.append(
            "manual_click",
            x=int(args.x),
            y=int(args.y),
            before_screenshot=str(before_path) if before_path else None,
            after_screenshot=str(after_path) if after_path else None,
            input_method=input_method,
        )
    print(
        json.dumps(
            {
                "ok": True,
                "x": int(args.x),
                "y": int(args.y),
                "before_screenshot": str(before_path) if before_path else None,
                "after_screenshot": str(after_path) if after_path else None,
                "run_dir": str(store.run_dir) if store is not None else None,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def report_command(args: argparse.Namespace) -> int:
    try:
        report = evaluate_run(args.run)
        markdown = render_markdown(report)
        if args.save:
            run_dir = Path(args.run)
            run_dir = run_dir if run_dir.is_dir() else run_dir.parent
            (run_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            (run_dir / "report.md").write_text(markdown, encoding="utf-8")
        print(markdown)
        return 0
    except Exception as error:  # noqa: BLE001
        print(f"评估失败: {type(error).__name__}: {error}")
        return 1


__all__ = [
    "capture_command",
    "click_command",
    "load_live_config",
    "load_observation",
    "recommend_command",
    "record_round_command",
    "report_command",
]
