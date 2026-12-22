"""Offline end-to-end harness.

This runs the *workspace's own* multi-round simulator, but replaces player 0's
model decision with a real call to the C# JSON decision server. Every decision
is recorded in the same event format a live MaaFramework session will use.

It is intentionally a mock-observation adapter: it proves the bridge, schema,
recording and evaluation loop without needing game UI calibration.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[2]
for _path in (PROJECT_ROOT, PROJECT_ROOT / "archive_python"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import simulate  # noqa: E402  (workspace simulator; executable reference)
from round_dp import WIN_SHARE  # noqa: E402

from .bridge import SolverClient, ensure_solver
from .evaluator import evaluate_run, render_markdown
from .schema import (  # noqa: E402
    Card,
    DecisionRequest,
    EffectSpec,
    PlayerState,
    RoundView,
)
from .storage import DEFAULT_RUNS_ROOT, RunStore, new_run_id

DEFAULT_OPPONENT_COURAGE = 0.4


def _to_card(card: Any) -> Card:
    return Card(card.rank, card.suit, card.enchant, card.bonus)


def view_to_schema(view: Sequence[Any], model: Any) -> RoundView:
    """Convert workspace round_dp.PlayerState[] + KnownEffects to our schema."""
    players = []
    for state in view:
        players.append(
            PlayerState(
                pid=state.pid,
                known_deck=tuple(_to_card(card) for card in state.known_deck),
                # simulate._make_view() always exposes the complete player.deck, but a
                # later player's round-start ops can modify an earlier player's deck
                # after that player's state.deck_count was snapshotted. The cards are
                # authoritative; use max() so the recorded observation is coherent.
                deck_count=max(int(state.deck_count or 0), len(state.known_deck)),
                hand=tuple(_to_card(card) for card in state.hand),
                points=state.points,
                limit=state.limit,
                extra=state.extra,
                status=state.status,
                soft_aces=state.soft_aces,
                guard_used=state.guard_used,
                limit_used=state.limit_used,
                limit_triggers=state.limit_triggers,
            )
        )
    effects = {
        pid: tuple(EffectSpec(effect.name, tuple(effect.suits)) for effect in items)
        for pid, items in model.effects.items()
    }
    return RoundView(tuple(players), effects)


@dataclass
class OfflineSettings:
    games: int = 8
    rounds: int = 4
    seed_start: int = 0
    arms: tuple[str, ...] = ("model", "baseline")
    baseline_courage: float = DEFAULT_OPPONENT_COURAGE
    run_id: str = ""
    runs_root: Path = DEFAULT_RUNS_ROOT
    solver_exe: str | None = None
    timeout: float = 180.0


class OfflineHarness:
    """Hooks into simulate.play_round/_decide while delegating to the C# server."""

    def __init__(self, settings: OfflineSettings, store: RunStore, solver: SolverClient) -> None:
        self.settings = settings
        self.store = store
        self.solver = solver
        self._original_decide = None
        self._original_play_round = None
        self.arm = "model"
        self.game_id = ""
        self.round_no = 0
        self.turn_no = 0
        self.last_action: str | None = None

    # ---- hooks ------------------------------------------------------------
    def _decide(
        self,
        observer: Any,
        view: Sequence[Any],
        model: Any,
        solution: Any = None,
        players: Sequence[Any] = (),
        baseline_trees: Any = None,
        utility: Any = WIN_SHARE,
    ) -> tuple[str, float | None]:
        """Replacement for simulate._decide.

        Only arm=model, observer pid 0 is routed through the external solver.
        Baseline arms and opponents use the workspace reference implementation.
        """
        assert self._original_decide is not None
        if self.arm != "model" or observer.pid != 0:
            return self._original_decide(
                observer, view, model, solution, players, baseline_trees, utility
            )

        self.turn_no += 1
        request_id = f"{self.game_id}:r{self.round_no}:t{self.turn_no}"
        try:
            round_view = view_to_schema(view, model)
            request = DecisionRequest(
                view=round_view,
                observer_pid=0,
                mode="equilibrium",
                request_id=request_id,
            )
            response = self.solver.call(request)
        except Exception as error:
            self.store.append(
                "error",
                arm=self.arm,
                game_id=self.game_id,
                round_no=self.round_no,
                turn_no=self.turn_no,
                message=f"{type(error).__name__}: {error}",
            )
            deck_summary = ", ".join(
                f"P{item.pid}:known={len(item.known_deck)}/count={item.deck_count}"
                for item in view
            )
            raise RuntimeError(
                f"{self.game_id} round {self.round_no} turn {self.turn_no}: "
                f"{type(error).__name__}: {error}; {deck_summary}"
            ) from error

        self.last_action = response.action
        self.store.append(
            "decision",
            game_id=self.game_id,
            arm=self.arm,
            round_no=self.round_no,
            turn_no=self.turn_no,
            is_initial=self.turn_no == 1,
            observer_pid=0,
            chosen_action=response.action,
            request=request.to_wire(),
            response=response.raw,
        )
        assert response.action is not None
        return response.action, response.value

    def _play_round(
        self,
        seed: int,
        players: Sequence[Any],
        prediction_sink: Any = None,
        stats_sink: Any = None,
        round_index: int = 1,
    ) -> dict[int, float]:
        assert self._original_play_round is not None
        self.game_id = f"offline-{seed:04d}"
        self.round_no = round_index
        self.turn_no = 0
        local_stats: list[dict[str, Any]] = []
        shares = self._original_play_round(
            seed, players, prediction_sink, local_stats, round_index
        )
        if stats_sink is not None:
            stats_sink.extend(local_stats)
        stats = local_stats[0] if local_stats else None
        self.store.append(
            "round_result",
            game_id=self.game_id,
            arm=self.arm,
            round_no=round_index,
            win_share=float(shares.get(0, 0.0)),
            stats=stats,
        )
        return shares

    # ---- lifecycle --------------------------------------------------------
    def __enter__(self) -> "OfflineHarness":
        self._original_decide = simulate._decide
        self._original_play_round = simulate.play_round
        simulate._decide = self._decide
        simulate.play_round = self._play_round
        return self

    def __exit__(self, *_: object) -> None:
        if self._original_decide is not None:
            simulate._decide = self._original_decide
        if self._original_play_round is not None:
            simulate.play_round = self._original_play_round


def _specs(arm: str, courage: float) -> list[tuple[str, float]]:
    opponents = [("baseline", courage)] * 3
    if arm == "model":
        # "external" is not a built-in strategy: our hook supplies pid 0's action.
        return [("external", 0.0), *opponents]
    if arm == "baseline":
        return [("baseline", courage), *opponents]
    raise ValueError(f"未知评测臂: {arm}")


def run_offline(settings: OfflineSettings | None = None) -> tuple[RunStore, dict[str, Any], str]:
    settings = settings or OfflineSettings()
    for arm in settings.arms:
        if arm not in ("model", "baseline"):
            raise ValueError(f"未知评测臂: {arm}（可选 model, baseline）")
    if settings.games < 1 or settings.rounds < 1:
        raise ValueError("games 和 rounds 必须 >= 1")
    ensure_solver(build_if_missing=False)
    run_id = settings.run_id or new_run_id("offline")
    existing_events = Path(settings.runs_root) / run_id / "events.jsonl"
    if existing_events.exists():
        raise ValueError(
            f"run_id 已存在: {run_id}。为避免新旧事件混合，请换一个 run_id"
            f"（或手动删除 {existing_events}）。"
        )
    store = RunStore(run_id=run_id, root=settings.runs_root)
    store.append(
        "session_start",
        harness="offline",
        settings={
            "games": settings.games,
            "rounds": settings.rounds,
            "seed_start": settings.seed_start,
            "arms": list(settings.arms),
            "baseline_courage": settings.baseline_courage,
        },
    )
    with SolverClient(settings.solver_exe, timeout=settings.timeout) as solver, OfflineHarness(settings, store, solver) as harness:
        for arm in settings.arms:
            harness.arm = arm
            for seed in range(settings.seed_start, settings.seed_start + settings.games):
                simulate.simulate_game(seed, _specs(arm, settings.baseline_courage), rounds=settings.rounds)
    store.append("session_end", arms=list(settings.arms), games=settings.games, rounds=settings.rounds)
    report = evaluate_run(store.run_dir)
    markdown = render_markdown(report)
    store.finalize(report, markdown)
    return store, report, markdown


def _parse_arms(value: str) -> tuple[str, ...]:
    arms = tuple(item.strip() for item in value.split(",") if item.strip())
    if not arms:
        raise argparse.ArgumentTypeError("arms 不能为空")
    return arms


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="巫数乱斗离线端到端测试（不接触游戏）")
    parser.add_argument("--games", type=int, default=8, help="每个评测臂的局数（默认 8）")
    parser.add_argument("--rounds", type=int, default=4, help="每局轮数（默认 4）")
    parser.add_argument("--seed", type=int, default=0, help="起始局号（默认 0）")
    parser.add_argument("--arms", type=_parse_arms, default=("model", "baseline"), help="逗号分隔：model,baseline")
    parser.add_argument("--courage", type=float, default=DEFAULT_OPPONENT_COURAGE, help="基线对手勇气值（默认 0.4）")
    parser.add_argument("--run-id", default="", help="自定义 run_id")
    parser.add_argument("--runs-root", default=str(DEFAULT_RUNS_ROOT), help="输出目录根")
    parser.add_argument("--solver-exe", default=None, help="自定义 C# 求解器可执行文件")
    parser.add_argument("--timeout", type=float, default=180.0, help="单次求解超时（秒）")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    settings = OfflineSettings(
        games=args.games,
        rounds=args.rounds,
        seed_start=args.seed,
        arms=args.arms,
        baseline_courage=args.courage,
        run_id=args.run_id,
        runs_root=Path(args.runs_root),
        solver_exe=args.solver_exe,
        timeout=args.timeout,
    )
    store, report, markdown = run_offline(settings)
    if not args.quiet:
        print(markdown)
        print(f"产物目录: {store.run_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
