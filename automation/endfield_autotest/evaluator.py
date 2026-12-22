"""Evaluation and calibration report for a recorded run.

The inputs are the append-only JSONL events produced by either the offline
simulation adapter or a live MaaFramework session. The evaluator deliberately
depends on **outcomes** (round_result) rather than solver internals, so a live
round can be scored with exactly the same code as a simulated round.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable

from .storage import read_events


def _mean(values: list[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return ordered[index]


def _fmt(value: float | None, pattern: str = ".3f") -> str:
    return "—" if value is None else format(value, pattern)


def _normal_two_sided_p(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2.0))


def _collect(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[tuple[str, str, int], dict[str, Any]]]:
    decisions = [event for event in events if event.get("kind") == "decision"]
    round_results = [event for event in events if event.get("kind") == "round_result"]
    results_by_key: dict[tuple[str, str, int], dict[str, Any]] = {}
    for event in round_results:
        key = (str(event.get("arm", "model")), str(event.get("game_id", "")), int(event.get("round_no", 0)))
        results_by_key[key] = event
    return decisions, round_results, results_by_key


def _arm_summary(
    decisions: list[dict[str, Any]],
    round_results: list[dict[str, Any]],
    arm: str,
) -> dict[str, Any]:
    arm_rounds = [event for event in round_results if str(event.get("arm", "model")) == arm]
    arm_decisions = [event for event in decisions if str(event.get("arm", "model")) == arm]
    shares = [float(event["win_share"]) for event in arm_rounds if event.get("win_share") is not None]
    busted = [bool(event.get("stats", {}).get("busted")) for event in arm_rounds if event.get("stats", {}).get("busted") is not None]
    scores = [float(event["stats"]["score"]) for event in arm_rounds if event.get("stats", {}).get("score") is not None]
    draws = [float(event["stats"]["draws"]) for event in arm_rounds if event.get("stats", {}).get("draws") is not None]
    action_counts: Counter[str] = Counter()
    for event in arm_decisions:
        chosen = event.get("chosen_action")
        if chosen is None:
            chosen = event.get("response", {}).get("action")
        action_counts[str(chosen)] += 1
    latencies = [
        float(event["response"]["elapsed_ms"])
        for event in arm_decisions
        if event.get("response", {}).get("elapsed_ms") is not None
    ]
    modes = Counter(str(event.get("request", {}).get("mode", "equilibrium")) for event in arm_decisions)
    converged = [event["response"].get("converged") for event in arm_decisions if event.get("response", {}).get("converged") is not None]
    mismatches = 0
    for event in arm_decisions:
        expected_action = event.get("response", {}).get("action")
        chosen = event.get("chosen_action")
        if expected_action is not None and chosen is not None and expected_action != chosen:
            mismatches += 1
    return {
        "arm": arm,
        "rounds": len(arm_rounds),
        "decisions": len(arm_decisions),
        "win_share_mean": _mean(shares),
        "bust_rate": _mean([1.0 if value else 0.0 for value in busted]),
        "score_mean": _mean(scores),
        "draws_mean": _mean(draws),
        "action_counts": dict(action_counts),
        "draw_rate": (action_counts.get("draw", 0) / len(arm_decisions)) if arm_decisions else None,
        "mode_counts": dict(modes),
        "mean_solver_ms": _mean(latencies),
        "p95_solver_ms": _percentile(latencies, 0.95),
        "max_solver_ms": max(latencies) if latencies else None,
        "converged_rate": _mean([1.0 if value else 0.0 for value in converged]),
        "chosen_vs_solver_mismatches": mismatches,
    }


def _calibration(decisions: list[dict[str, Any]]) -> dict[str, Any]:
    """First-decision-of-round forecasts vs realized round win share."""
    pairs: list[tuple[float, float]] = []
    for event in decisions:
        if not event.get("is_initial", event.get("turn_no") == 1):
            continue
        response = event.get("response") or {}
        request = event.get("request") or {}
        if str(response.get("mode", request.get("mode", ""))).lower() == "baseline":
            continue
        predicted = response.get("value")
        realized = event.get("outcome_win_share")
        if predicted is None or realized is None:
            continue
        pairs.append((float(predicted), float(realized)))
    if not pairs:
        return {"n": 0}
    predicted_values = [pair[0] for pair in pairs]
    realized_values = [pair[1] for pair in pairs]
    brier = statistics.fmean((pred - actual) ** 2 for pred, actual in pairs)
    bins = []
    for index in range(5):
        low, high = index / 5, (index + 1) / 5
        part = [pair for pair in pairs if (low <= pair[0] < high) or (index == 4 and pair[0] == 1.0)]
        bins.append(
            {
                "low": low,
                "high": high,
                "n": len(part),
                "predicted": _mean([pair[0] for pair in part]),
                "realized": _mean([pair[1] for pair in part]),
            }
        )
    return {
        "n": len(pairs),
        "predicted_mean": _mean(predicted_values),
        "realized_mean": _mean(realized_values),
        "bias": _mean(predicted_values) - _mean(realized_values) if predicted_values else None,
        "brier": brier,
        "reliability_bins": bins,
    }


def _paired_comparison(round_results: list[dict[str, Any]], arm_a: str, arm_b: str) -> dict[str, Any] | None:
    """Compare two arms by paired game-level mean win share (same seeds / games)."""
    by_arm_game: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for event in round_results:
        if event.get("win_share") is None:
            continue
        arm = str(event.get("arm", "model"))
        by_arm_game[arm][str(event.get("game_id", ""))].append(float(event["win_share"]))
    a_games = by_arm_game.get(arm_a, {})
    b_games = by_arm_game.get(arm_b, {})
    common = sorted(set(a_games) & set(b_games))
    if not common:
        return None
    a_scores = [statistics.fmean(a_games[game]) for game in common]
    b_scores = [statistics.fmean(b_games[game]) for game in common]
    differences = [a - b for a, b in zip(a_scores, b_scores)]
    mean_difference = statistics.fmean(differences)
    if len(differences) < 2:
        se = None
        ci = None
        p_value = None
    else:
        se = statistics.stdev(differences) / math.sqrt(len(differences))
        ci = [mean_difference - 1.96 * se, mean_difference + 1.96 * se]
        if se > 0:
            p_value = _normal_two_sided_p(mean_difference / se)
        else:
            p_value = 1.0 if abs(mean_difference) < 1e-15 else 0.0
    return {
        "arm_a": arm_a,
        "arm_b": arm_b,
        "games": len(common),
        "mean_a": statistics.fmean(a_scores),
        "mean_b": statistics.fmean(b_scores),
        "mean_difference": mean_difference,
        "paired_se": se,
        "ci95": ci,
        "two_sided_p": p_value,
    }


def _unpaired_comparison(round_results: list[dict[str, Any]], arm_a: str, arm_b: str) -> dict[str, Any] | None:
    """Independent-samples comparison for live A/B runs (no shared game_id)."""
    by_arm_game: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for event in round_results:
        if event.get("win_share") is None:
            continue
        arm = str(event.get("arm", "model"))
        by_arm_game[arm][str(event.get("game_id", ""))].append(float(event["win_share"]))
    a_games = by_arm_game.get(arm_a, {})
    b_games = by_arm_game.get(arm_b, {})
    if not a_games or not b_games or set(a_games) & set(b_games):
        return None  # use paired comparison when the two arms share game ids
    a_scores = [statistics.fmean(values) for values in a_games.values()]
    b_scores = [statistics.fmean(values) for values in b_games.values()]
    if len(a_scores) < 2 or len(b_scores) < 2:
        return None
    mean_a, mean_b = statistics.fmean(a_scores), statistics.fmean(b_scores)
    var_a = statistics.variance(a_scores)
    var_b = statistics.variance(b_scores)
    se = math.sqrt(var_a / len(a_scores) + var_b / len(b_scores))
    difference = mean_a - mean_b
    if se > 0:
        z = difference / se
        p_value = _normal_two_sided_p(z)
        ci = [difference - 1.96 * se, difference + 1.96 * se]
    else:
        p_value = 1.0 if abs(difference) < 1e-15 else 0.0
        ci = [difference, difference]
    return {
        "arm_a": arm_a,
        "arm_b": arm_b,
        "comparison_type": "independent",
        "games_a": len(a_scores),
        "games_b": len(b_scores),
        "mean_a": mean_a,
        "mean_b": mean_b,
        "mean_difference": difference,
        "se": se,
        "ci95": ci,
        "two_sided_p": p_value,
    }


def evaluate_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    decisions, round_results, results_by_key = _collect(events)
    for event in decisions:
        arm = str(event.get("arm", "model"))
        result = results_by_key.get((arm, str(event.get("game_id", "")), int(event.get("round_no", 0))))
        if result is not None:
            event["outcome_win_share"] = result.get("win_share")
            event["outcome_stats"] = result.get("stats")
    observed_arms = {str(event.get("arm", "model")) for event in round_results + decisions}
    preferred_order = ["model", "baseline"]
    arms = [arm for arm in preferred_order if arm in observed_arms] + sorted(observed_arms - set(preferred_order))
    if not arms:
        arms = ["model"]
    arm_summaries = {arm: _arm_summary(decisions, round_results, arm) for arm in arms}
    calibration = _calibration(decisions)
    comparisons = []
    independent_comparisons = []
    for index, arm_a in enumerate(arms):
        for arm_b in arms[index + 1 :]:
            comparison = _paired_comparison(round_results, arm_a, arm_b)
            if comparison is not None:
                comparisons.append(comparison)
            independent = _unpaired_comparison(round_results, arm_a, arm_b)
            if independent is not None:
                independent_comparisons.append(independent)
    games = sorted({str(event.get("game_id", "")) for event in round_results if event.get("game_id") is not None})
    initial_predictions = [
        event.get("response", {}).get("value")
        for event in decisions
        if event.get("is_initial")
        and event.get("response", {}).get("value") is not None
        and str(event.get("response", {}).get("mode", event.get("request", {}).get("mode", ""))).lower() != "baseline"
    ]
    # Useful live metric: expected advantage of the selected action over the alternative.
    margins = []
    for event in decisions:
        response = event.get("response") or {}
        request = event.get("request") or {}
        if str(response.get("mode", request.get("mode", ""))).lower() == "baseline":
            continue
        stand, draw = response.get("value_if_stand"), response.get("value_if_draw")
        if stand is not None and draw is not None:
            margins.append(abs(float(draw) - float(stand)))
    return {
        "schema_version": 1,
        "events": len(events),
        "games": len(games),
        "decisions": len(decisions),
        "rounds": len(round_results),
        "arms": arm_summaries,
        "calibration": calibration,
        "paired_comparisons": comparisons,
        "independent_comparisons": independent_comparisons,
        "mean_action_margin": _mean(margins),
        "initial_prediction_mean": _mean([float(value) for value in initial_predictions]),
        "notes": [
            "calibration 仅使用每轮首次决策的预测值（与工作区 simulator 的 first_turn 口径一致）。",
            "paired_comparisons 按 game_id 配对；离线模拟中各臂共享 seed，因此可直接比较。",
            "实机 A/B 若两臂使用不同 game_id，则看 independent_comparisons（独立样本 Welch 近似，样本少时仅作参考）。",
            "converged 只在分布差小于 tolerance 时为 true；patience 提前停止（根动作已稳定）时也可能为 false，不代表求解失败。",
        ],
    }


def evaluate_run(source: str | Path) -> dict[str, Any]:
    path = Path(source)
    events = read_events(path)
    return evaluate_events(events)


def _md_table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    out.extend("| " + " | ".join(row) + " |" for row in rows)
    return "\n".join(out)


def render_markdown(report: dict[str, Any], title: str = "巫数乱斗自动测试评测报告") -> str:
    lines = [f"# {title}", ""]
    lines.append(
        f"- 事件 {report.get('events', 0)} 条；{report.get('games', 0)} 个局号；"
        f"{report.get('decisions', 0)} 条决策记录；各臂合计 {report.get('rounds', 0)} 条轮结算。"
    )
    lines.append("")
    lines.append("## 各评测臂")
    rows = []
    for arm, s in report.get("arms", {}).items():
        rows.append(
            [
                str(arm),
                str(s.get("rounds", 0)),
                str(s.get("decisions", 0)),
                _fmt(s.get("win_share_mean"), ".1%"),
                _fmt(s.get("bust_rate"), ".1%"),
                _fmt(s.get("score_mean"), ".2f"),
                _fmt(s.get("draws_mean"), ".2f"),
                _fmt(s.get("draw_rate"), ".1%"),
                _fmt(s.get("mean_solver_ms"), ".1f"),
                _fmt(s.get("converged_rate"), ".0%"),
                str(s.get("chosen_vs_solver_mismatches", 0)),
            ]
        )
    lines.append(
        _md_table(
            ["臂", "轮", "决策", "获胜份额", "爆牌率", "均分", "均抽牌", "抽牌率", "均耗时ms", "严格收敛", "动作偏差"],
            rows,
        )
    )
    lines.append("")
    calibr = report.get("calibration", {})
    lines.append("## 预测校准（每轮首次决策）")
    if calibr.get("n", 0) == 0:
        lines.append("")
        lines.append("没有可用的“预测值 + 实际结果”配对；请确认记录了轮次结果。")
    else:
        lines.append("")
        lines.append(
            f"- 样本 {calibr['n']}；预测均值 {_fmt(calibr.get('predicted_mean'), '.2%')}；"
            f"实际均值 {_fmt(calibr.get('realized_mean'), '.2%')}；"
            f"偏差 {_fmt(calibr.get('bias'), '+.2%')}；Brier {_fmt(calibr.get('brier'), '.4f')}。"
        )
        lines.append("")
        bin_rows = [
            [
                f"[{item['low']:.1f}, {item['high']:.1f})",
                str(item["n"]),
                _fmt(item.get("predicted"), ".2%"),
                _fmt(item.get("realized"), ".2%"),
            ]
            for item in calibr.get("reliability_bins", [])
        ]
        lines.append(_md_table(["预测区间", "样本", "预测均值", "实际均值"], bin_rows))
    lines.append("")
    lines.append("## 配对比较")
    comparisons = report.get("paired_comparisons", [])
    if not comparisons:
        lines.append("")
        lines.append("没有同 `game_id` 的两个臂，未做配对比较。")
    for comparison in comparisons:
        lines.append("")
        lines.append(
            f"- **{comparison['arm_a']} − {comparison['arm_b']}**：{comparison['games']} 局配对，"
            f"差 {comparison['mean_difference']:+.2%}，SE {_fmt(comparison['paired_se'], '.2%')}，"
            f"95% CI {_fmt(comparison['ci95'][0] if comparison['ci95'] else None, '+.2%')} ~ "
            f"{_fmt(comparison['ci95'][1] if comparison['ci95'] else None, '+.2%')}，"
            f"双侧 p={_fmt(comparison['two_sided_p'], '.3f')}。"
        )
    independent = report.get("independent_comparisons", [])
    if independent:
        lines.append("")
        lines.append("## 独立样本比较（实机 A/B 无共享局号时）")
    elif not comparisons:
        lines.append("")
        lines.append("当前只有单臂记录，或每个臂不足 2 个独立局号，未做组间比较。")
    for comparison in independent:
        lines.append("")
        lines.append(
            f"- **{comparison['arm_a']} − {comparison['arm_b']}**：{comparison['games_a']} 局 vs {comparison['games_b']} 局，"
            f"差 {comparison['mean_difference']:+.2%}，SE {comparison['se']:.2%}，"
            f"95% CI {comparison['ci95'][0]:+.2%} ~ {comparison['ci95'][1]:+.2%}，"
            f"双侧 p={_fmt(comparison['two_sided_p'], '.3f')}（Welch 正态近似）。"
        )
    lines.append("")
    lines.append("## 决策质量摘要")
    lines.append("")
    lines.append(f"- 动作平均绝对价值差（|U抽−U停|）：{_fmt(report.get('mean_action_margin'), '.4f')}。")
    lines.append(f"- 首次预测均值：{_fmt(report.get('initial_prediction_mean'), '.2%')}。")
    lines.append("")
    lines.append("## 口径说明")
    for note in report.get("notes", []):
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)
