"""基线策略：按游戏显示的爆牌概率 + 勇气值决定抽牌，并用于对比模型效果。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

from round_dp import (
    EXACT_DECK_SIZE,
    STATUS_ACTIVE,
    STATUS_BUST,
    STATUS_STAND,
    WIN_SHARE,
    Card,
    LatentModel,
    Node,
    PlayerState,
    Policy,
    Solution,
    Tree,
    Utility,
    VisibleOnlyModel,
    best_response,
    build_tree,
    final_distribution,
    policy_value,
    solve,
)


def bust_probability(tree: Tree, node: Node) -> float:
    """该节点抽一张牌后立即爆牌的概率（按建树所用的模型）。"""
    return sum(
        probability for probability, child in tree.nodes[node].children if child is None
    )


def raw_bust_probability(points: int, soft_aces: int, limit: int, cards: Sequence[Card]) -> float:
    """游戏内显示的爆牌概率：只按当前点数、上限和牌库计算，不计任何祝福与附术效果。"""
    if not cards:
        return 0.0
    busts = 0
    for card in cards:
        total = points + card.value
        aces = soft_aces + (1 if card.rank == "A" else 0)
        while total > limit and aces > 0:
            total -= 10
            aces -= 1
        busts += total > limit
    return busts / len(cards)


def raw_probabilities(tree: Tree, deck: Sequence[Card]) -> dict[Node, float]:
    """树上每个节点的游戏显示爆牌概率（忽略效果，只看点数、上限与剩余牌库）。"""
    return {
        node: raw_bust_probability(
            node.points,
            node.soft_aces,
            node.limit,
            [card for index, card in enumerate(deck) if not node.mask >> index & 1],
        )
        for node in tree.nodes
    }


def depth_of(player: PlayerState, node: Node) -> int:
    """该节点已经抽过的牌数（= 轮内的回合序号）。"""
    return bin(node.mask).count("1") + (player.unknown_count - node.unknown_left)


def stand_profile(
    player: PlayerState, tree: Tree, policy: Policy
) -> list[dict[float, float]]:
    """按抽牌深度统计"已停牌且结算分为 s"的累积概率。"""
    depths = {node: depth_of(player, node) for node in tree.nodes}
    reach: dict[Node, float] = {tree.root: 1.0}
    stands: dict[int, dict[float, float]] = {}
    for node in sorted(tree.nodes, key=lambda item: depths[item]):
        probability = reach.get(node, 0.0)
        if probability <= 0.0:
            continue
        info = tree.nodes[node]
        draw_probability = policy.draw_prob(node) if info.children else 0.0
        if draw_probability < 1.0:
            bucket = stands.setdefault(depths[node], {})
            bucket[info.score] = bucket.get(info.score, 0.0) + probability * (
                1 - draw_probability
            )
        if draw_probability > 0.0:
            for child_probability, child in info.children:
                if child is not None:
                    reach[child] = (
                        reach.get(child, 0.0)
                        + probability * draw_probability * child_probability
                    )
    profile: list[dict[float, float]] = []
    running: dict[float, float] = {}
    for depth in range(max(stands) + 1 if stands else 0):
        for score, probability in stands.get(depth, {}).items():
            running[score] = running.get(score, 0.0) + probability
        profile.append(dict(running))
    return profile


def stands_ahead(
    node: Node,
    me: PlayerState,
    view: Sequence[PlayerState],
    depth: int = 0,
    profiles: Optional[dict[int, list[dict[float, float]]]] = None,
) -> float:
    """存在未爆牌、已停牌且点数（含额外点数）更高者的概率。

    缺省只看决策时刻的公开状态（0 或 1）；给定 profiles 时，对仍在场的玩家按该深度
    估计其"已停牌且分数更高"的概率。
    """
    my_score = node.points + node.extra
    none_probability = 1.0
    for other in view:
        if other.pid == me.pid or other.status == STATUS_BUST:
            continue
        if other.status == STATUS_STAND:
            if other.points + other.extra > my_score:
                return 1.0
        elif profiles is not None:
            profile = profiles.get(other.pid)
            if profile:
                bucket = profile[min(depth, len(profile) - 1)]
                none_probability *= 1.0 - sum(
                    probability for score, probability in bucket.items() if score > my_score
                )
    return 1.0 - none_probability


def baseline_policy(
    me: PlayerState,
    tree: Tree,
    view: Sequence[PlayerState],
    courage: float,
    probabilities: Optional[dict[Node, float]] = None,
    profiles: Optional[dict[int, list[dict[float, float]]]] = None,
) -> Policy:
    """爆牌概率 0% 抽、100% 停；否则有人已停牌且点数更高就抽，再否则按勇气值抽。

    probabilities 缺省时用建树模型的爆牌概率；传入 raw_probabilities 的结果即按游戏显示值行动。
    profiles 给定时启用动态 stands_ahead（按抽牌深度估计）。
    """
    table: dict[Node, float] = {}
    for node in tree.nodes:
        if not tree.nodes[node].children:
            table[node] = 0.0
            continue
        probability = (
            probabilities[node] if probabilities is not None else bust_probability(tree, node)
        )
        if probability <= 0.0:
            draw = 1.0
        elif probability >= 1.0:
            draw = 0.0
        elif stands_ahead(node, me, view, depth_of(me, node), profiles) >= 0.5:
            draw = 1.0
        else:
            draw = 1.0 if probability <= courage else 0.0
        table[node] = draw
    return Policy(table)


@dataclass
class Comparison:
    model_value: float
    baseline_value: float
    model_action: str
    baseline_action: str

    @property
    def gain(self) -> float:
        return self.model_value - self.baseline_value


def compare(
    view: Sequence[PlayerState],
    pid: int,
    model: Optional[LatentModel] = None,
    courage: float = 0.2,
    opponents: str = "model",
    solution: Optional[Solution] = None,
    utility: Utility = WIN_SHARE,
) -> Comparison:
    """同一局面下，模型策略与基线策略的期望效用（全体玩家共用同一效用）。

    opponents="model" 时对手按模型均衡策略行动；"baseline" 时对手也按基线行动。
    """
    model = model or VisibleOnlyModel()
    view = tuple(view)
    me = next(player for player in view if player.pid == pid)
    if opponents == "model":
        solution = solution or solve(
            view, model, utilities={player.pid: utility for player in view}
        )
        trees = solution.trees
        distributions = solution.distributions
    else:
        trees = {
            player.pid: build_tree(
                player, model, view, deplete=player.deck_count <= EXACT_DECK_SIZE
            )
            for player in view
        }
        distributions = {
            player.pid: final_distribution(
                player, trees[player.pid], baseline_policy(player, trees[player.pid], view, courage)
            )
            for player in view
        }
    tree = trees[pid]
    others = [distributions[q.pid] for q in view if q.pid != pid]
    model_policy = best_response(me, tree, others, utility).policy
    base_policy = baseline_policy(me, tree, view, courage)
    return Comparison(
        model_value=policy_value(me, tree, model_policy, others, utility=utility),
        baseline_value=policy_value(me, tree, base_policy, others, utility=utility),
        model_action="draw" if model_policy.draw_prob(tree.root) > 0.5 else "stand",
        baseline_action="draw" if base_policy.draw_prob(tree.root) > 0.5 else "stand",
    )


def _random_view(rng, mid_round: bool) -> tuple[PlayerState, ...]:
    from round_dp import RANKS, SUITS, Card, STATUS_BUST, settle

    deck = [Card(rank, suit) for rank in RANKS for suit in SUITS]
    rng.shuffle(deck)
    view = []
    for pid in range(4):
        cards = deck[pid * 10 : (pid + 1) * 10]
        drawn = rng.randint(0, 3) if mid_round else 0
        hand, remaining = cards[:drawn], cards[drawn:]
        points, _, busted = settle(hand, 21)
        if busted:
            status = STATUS_BUST
        elif pid != 0 and points >= 17 and rng.random() < 0.7:
            status = STATUS_STAND
        else:
            status = STATUS_ACTIVE
        known = remaining if pid == 0 or not mid_round else ()
        view.append(
            PlayerState.of(
                pid,
                known_deck=known,
                deck_count=len(remaining),
                hand=hand,
                status=status,
            )
        )
    return tuple(view)


def experiment(
    count: int = 200, mid_round: bool = True, courages: Sequence[float] = (0.0, 0.1, 0.2, 0.3, 0.5)
) -> None:
    import random

    rng = random.Random(20251217)
    views = []
    while len(views) < count:
        view = _random_view(rng, mid_round)
        if view[0].status == STATUS_ACTIVE:
            views.append(view)

    label = "轮中（对手牌库不可见）" if mid_round else "轮初（牌库全公开）"
    print(f"== {label}，{count} 个随机局面 ==")
    for opponents in ("model", "baseline"):
        solutions = [solve(view) for view in views] if opponents == "model" else [None] * count
        print(f"\n对手按{'模型均衡' if opponents == 'model' else '基线'}策略行动：")
        print("勇气值  基线效用  模型效用  效用差   差值标准误  根节点动作一致率")
        for courage in courages:
            model_total = baseline_total = agree = 0.0
            gains = []
            for view, solution in zip(views, solutions):
                result = compare(
                    view, 0, courage=courage, opponents=opponents, solution=solution
                )
                model_total += result.model_value
                baseline_total += result.baseline_value
                gains.append(result.gain)
                agree += result.model_action == result.baseline_action
            baseline_mean = baseline_total / count
            model_mean = model_total / count
            mean_gain = sum(gains) / count
            variance = sum((gain - mean_gain) ** 2 for gain in gains) / max(1, count - 1)
            error = (variance / count) ** 0.5
            print(
                f"{courage:5.2f}   {baseline_mean:8.3f}  {model_mean:8.3f}  {mean_gain:+7.3f}"
                f"   {error:9.3f}   {agree / count:7.1%}"
            )


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    experiment(count=150, mid_round=True)
    print()
    experiment(count=150, mid_round=False)
