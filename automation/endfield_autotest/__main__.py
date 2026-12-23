"""Command-line entry point: ``python -m endfield_autotest ...``."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from .evaluator import evaluate_run, render_markdown
from .storage import DEFAULT_RUNS_ROOT


def _add_common_live(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--runs-root", default=str(DEFAULT_RUNS_ROOT), help="运行产物根目录")
    parser.add_argument("--config", default=None, help="live_config.json 路径")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="endfield_autotest", description="巫数乱斗自动测试框架")
    subparsers = parser.add_subparsers(dest="command", required=True)

    offline_parser = subparsers.add_parser("offline", help="离线端到端模拟测试（不接触游戏）")
    offline_parser.add_argument("--games", type=int, default=8)
    offline_parser.add_argument("--rounds", type=int, default=4)
    offline_parser.add_argument("--seed", type=int, default=0)
    offline_parser.add_argument("--arms", default="model,baseline")
    offline_parser.add_argument("--courage", type=float, default=0.4)
    offline_parser.add_argument("--run-id", default="")
    offline_parser.add_argument("--runs-root", default="")
    offline_parser.add_argument("--solver-exe", default=None)
    offline_parser.add_argument("--timeout", type=float, default=180.0)
    offline_parser.add_argument("--quiet", action="store_true")

    eval_parser = subparsers.add_parser("evaluate", help="评估已有运行目录")
    eval_parser.add_argument("run", help="runs/<id> 目录或 events.jsonl")
    eval_parser.add_argument("--json", action="store_true", help="输出 JSON 而不仅是 Markdown")
    eval_parser.add_argument("--save", action="store_true", help="把 report.json/report.md 写回运行目录")

    probe_parser = subparsers.add_parser("probe", help="MaaFramework 窗口/截屏探测")
    probe_parser.add_argument("--capture", default="", help="截图保存路径")
    probe_parser.add_argument("--hwnd", type=int, default=0)
    probe_parser.add_argument("--method", default="ScreenDC", help="FramePool/PrintWindow/ScreenDC")
    probe_parser.add_argument("--input-method", default="Seize", help="Seize/PostMessage/SendMessage")

    analyze_parser = subparsers.add_parser("analyze-screenshot", help="用 MaaFramework OCR 分析静态截图：HUD 数值、抽/停按钮候选")
    analyze_parser.add_argument("image", help="PNG/JPEG 截图路径")
    analyze_parser.add_argument("--json", action="store_true", help="打印完整 JSON")
    analyze_parser.add_argument("--annotate", default="", help="输出带 OCR 框的标注图路径")
    analyze_parser.add_argument("--json-out", default="", help="把完整 JSON 写入文件")
    analyze_parser.add_argument("--all-text", action="store_true", help="逐行打印全部 OCR 文字")
    analyze_parser.add_argument("--model-dir", default=None, help="OCR 模型目录（默认 MaaEnd resource/model/ocr）")

    capture_parser = subparsers.add_parser("capture", help="用 MaaFramework 抓取游戏窗口截图并记入 live run")
    capture_parser.add_argument("--run-id", default="", help="已有 run_id；省略则新建 live-* run")
    _add_common_live(capture_parser)
    capture_parser.add_argument("--tag", default="", help="截图标签，默认 shot-HHMMSS")
    capture_parser.add_argument("--hwnd", type=int, default=0)
    capture_parser.add_argument("--method", default="", help="覆盖配置的截图方式")
    capture_parser.add_argument("--input-method", default="", help="覆盖配置的输入方式")
    capture_parser.add_argument("--analyze", action="store_true", help="同时用 MaaFramework OCR 分析 HUD 与抽/停按钮候选")
    capture_parser.add_argument("--ocr-model-dir", default=None, help="OCR 模型目录（默认 MaaEnd resource/model/ocr）")
    capture_parser.add_argument("--probe-info-targets", action="store_true", help="标定用：等决策界面后试点击候选入口，找玩家信息面板")
    capture_parser.add_argument("--candidates", default="", help="自定义候选，格式 name:x:y,...（配合 --probe-info-targets）")
    capture_parser.add_argument("--collect-info", action="store_true", help="等决策界面后完整采集 4 人信息面板（手牌/祝福/牌库）并计时")
    capture_parser.add_argument("--auto-decide", action="store_true", help="配合 --collect-info：用采集到的真实状态调用模型并自动点击抽/停牌")
    capture_parser.add_argument("--no-auto-click", action="store_true", help="配合 --auto-decide：只采集求解并显示胜率，不点击抽/停牌")
    capture_parser.add_argument("--control-file", default="", help="controls.json 路径（默认 live-display/controls.json）；求解/点击前会复查自动胜率预测与自动点选开关")
    capture_parser.add_argument("--auto-turns", type=int, default=1, help="--collect-info --auto-decide：连续自动决策次数（每轮等待新决策界面，默认1）")
    capture_parser.add_argument("--auto-rounds", action="store_true", help="跨轮连续自动决策：自动检测状态、决策界面自动抽/停；点数小结/商店由人工操作，退出商店后自动继续；终局结算停止（隐式开启 collect-info + auto-decide）")
    capture_parser.add_argument("--cross-poll", type=float, default=0.55, help="--auto-rounds 非决策状态轮询间隔秒（默认0.55）")
    capture_parser.add_argument("--cross-decision-settle", type=float, default=1.2, help="--auto-rounds 看到决策界面后等待画面稳定的秒数（默认1.2）")
    capture_parser.add_argument("--cross-max-minutes", type=float, default=0.0, help="--auto-rounds 最长运行分钟；0=不限（终局/停止文件）")
    capture_parser.add_argument("--cross-stop-file", default="", help="--auto-rounds 停止标记路径（默认 runs/live-display/cross-round.stop）")
    capture_parser.add_argument("--fast-collect", action="store_true", help="--collect-info：点击/截图与 OCR 并行（主线程导航，OCR 工作线程）的快速管线")
    capture_parser.add_argument("--wait-new-decision", action="store_true", help="--collect-info：若当前正处于决策界面，则等它结束并捕获下一个决策界面")
    capture_parser.add_argument("--players", default="self,left,top,right", help="--collect-info 采集的玩家顺序")
    capture_parser.add_argument("--open-wait", type=float, default=0.52, help="--collect-info 点击入口后基础等待秒数（原0.4，2026-12-21 +30%%；另有逐帧稳定等待）")
    capture_parser.add_argument("--tab-wait", type=float, default=0.26, help="--collect-info 切换选项卡后基础等待秒数（原0.2，+30%%；另有稳定/渐显等待）")
    capture_parser.add_argument("--close-wait", type=float, default=0.20, help="--collect-info 关闭面板后等待秒数（原0.15，+33%%）")

    rec_parser = subparsers.add_parser("recommend", help="从 observation JSON 调用模型并输出/执行抽牌或停牌")
    rec_parser.add_argument("--observation", required=True, help="观察 JSON 文件")
    rec_parser.add_argument("--observer-pid", type=int, default=0)
    rec_parser.add_argument("--arm", choices=["model", "baseline"], default="model", help="实机 A/B 对照臂")
    rec_parser.add_argument("--mode", choices=["equilibrium", "baseline", "mixture", "blend"], default=None, help="默认 equilibrium；baseline 臂自动用 baseline")
    rec_parser.add_argument("--courage", type=float, default=0.4, help="mode=baseline/blend 时的勇气值")
    rec_parser.add_argument("--record", action="store_true", help="把本次请求/响应写入 run（--run-id 已指定时自动记录）")
    rec_parser.add_argument("--run-id", default="")
    _add_common_live(rec_parser)
    rec_parser.add_argument("--game-id", default="live")
    rec_parser.add_argument("--round-no", type=int, default=1)
    rec_parser.add_argument("--turn-no", type=int, default=1)
    rec_parser.add_argument("--execute", action="store_true", help="按 live_config.json 的坐标通过 MaaFW 点击")
    rec_parser.add_argument("--ocr-buttons", action="store_true", help="实验性：无坐标时用 MaaFW OCR 找“抽牌/停牌”按钮并点击")
    rec_parser.add_argument("--hwnd", type=int, default=0)
    rec_parser.add_argument("--settle", type=float, default=1.0, help="点击后等待秒数")
    rec_parser.add_argument("--hold-ms", type=int, default=80, help="点击按住时长毫秒（Seize 的 TouchDown/TouchUp）")
    rec_parser.add_argument("--capture-after", action="store_true", help="点击后抓一张图存入 run")
    rec_parser.add_argument("--solver-exe", default=None)
    rec_parser.add_argument("--timeout", type=float, default=180.0)

    round_parser = subparsers.add_parser("record-round", help="向 live run 补记一轮实际结果，用于校准/评测")
    round_parser.add_argument("--run-id", required=True)
    _add_common_live(round_parser)
    round_parser.add_argument("--game-id", default="live")
    round_parser.add_argument("--arm", choices=["model", "baseline"], default="model")
    round_parser.add_argument("--round-no", type=int, required=True)
    round_parser.add_argument("--win-share", type=float, required=True, help="第一名=1；并列第一=1/并列人数；其他=0")
    round_parser.add_argument("--score", type=int, default=0)
    round_parser.add_argument("--draws", type=int, default=0)
    round_parser.add_argument("--busted", action="store_true")
    round_parser.add_argument("--report", action="store_true", help="写回 report.md/report.json")

    click_parser = subparsers.add_parser("click", help="通过 MaaFW 点击指定截图坐标（导航/标定用）")
    click_parser.add_argument("x", type=int)
    click_parser.add_argument("y", type=int)
    click_parser.add_argument("--hwnd", type=int, default=0)
    click_parser.add_argument("--method", default="", help="覆盖配置的截图方式")
    click_parser.add_argument("--input-method", default="", help="覆盖配置的输入方式")
    click_parser.add_argument("--settle", type=float, default=0.8)
    click_parser.add_argument("--hold-ms", type=int, default=80, help="点击按住时长毫秒")
    click_parser.add_argument("--capture-after", action="store_true")
    click_parser.add_argument("--before-capture", action="store_true")
    click_parser.add_argument("--run-id", default="")
    click_parser.add_argument("--tag", default="")
    _add_common_live(click_parser)

    args = parser.parse_args(argv)

    if args.command == "offline":
        from .offline import main as offline_main

        offline_argv: list[str] = []
        for key in ("games", "rounds", "seed", "courage", "timeout"):
            offline_argv += [f"--{key}", str(getattr(args, key))]
        offline_argv += ["--arms", args.arms]
        if args.run_id:
            offline_argv += ["--run-id", args.run_id]
        if args.runs_root:
            offline_argv += ["--runs-root", args.runs_root]
        if args.solver_exe:
            offline_argv += ["--solver-exe", args.solver_exe]
        if args.quiet:
            offline_argv.append("--quiet")
        return offline_main(offline_argv)

    if args.command == "evaluate":
        report = evaluate_run(args.run)
        markdown = render_markdown(report)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(markdown)
        if args.save:
            path = Path(args.run)
            run_dir = path if path.is_dir() else path.parent
            (run_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            (run_dir / "report.md").write_text(markdown, encoding="utf-8")
        return 0

    if args.command == "probe":
        from .maa_io import probe_command

        return probe_command(args.capture, args.hwnd, args.method, args.input_method)

    if args.command == "analyze-screenshot":
        from .vision import analyze_static_image, annotate_image

        try:
            analysis, image = analyze_static_image(args.image, model_dir=args.model_dir)
        except Exception as error:  # noqa: BLE001
            print(f"截图分析失败: {type(error).__name__}: {error}")
            return 1
        payload = analysis.to_dict()
        if args.json_out:
            path = Path(args.json_out)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.annotate:
            path = annotate_image(image, analysis.items, args.annotate)
            print(f"标注图: {path}")
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"截图: {analysis.width}x{analysis.height}; OCR {len(analysis.items)} 条")
            print("HUD:", json.dumps({k: v for k, v in analysis.hud.items() if k != "source"}, ensure_ascii=False))
            print("按钮候选:", json.dumps(analysis.buttons, ensure_ascii=False))
            for warning in analysis.warnings:
                print(f"⚠ {warning}")
            if args.all_text:
                for index, item in enumerate(analysis.items):
                    print(f"  [{index}] {item.text!r} score={item.score} box={item.box}")
        return 0

    if args.command == "capture":
        from .live import capture_command

        return capture_command(args)

    if args.command == "recommend":
        from .live import recommend_command

        return recommend_command(args)

    if args.command == "record-round":
        from .live import record_round_command

        return record_round_command(args)

    if args.command == "click":
        from .live import click_command

        return click_command(args)

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
