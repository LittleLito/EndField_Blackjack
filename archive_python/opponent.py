"""对手模型混合与在线识别：自洽均衡 ↔ 显示概率基线族。

真实对手多半是看游戏显示的爆牌概率、按某个勇气值行动的人，而不是互为最优响应的均衡玩家。
这里给每位对手维护一个候选模型的后验（均衡 + 若干勇气值的基线），按其每回合实际动作做
贝叶斯更新，再用后验加权的最终分布作为自己的对手模型。
"""

from dataclasses import dataclass, field
from typing import Optional

from baseline import baseline_policy
from effects import settle_score
from round_dp import (
    STATUS_BUST,
    STATUS_STAND,
    PlayerState,
    Policy,
    Tree,
    final_distribution,
    root_node,
)

CANDIDATE_COURAGES = (0.2, 0.4, 0.6)
LIKELIHOOD_NOISE = 0.1
MIN_WEIGHT = 0.02
EQUILIBRIUM = "equilibrium"


def candidate_keys() -> tuple[str, ...]:
    return (EQUILIBRIUM,) + tuple(f"baseline:{courage}" for courage in CANDIDATE_COURAGES)


@dataclass
class OpponentBelief:
    """单个对手的候选模型后验。"""

    weights: dict[str, float] = field(
        default_factory=lambda: {key: 1.0 / len(candidate_keys()) for key in candidate_keys()}
    )

    def update(self, likelihoods: dict[str, float]) -> None:
        total = 0.0
        for key in self.weights:
            self.weights[key] *= likelihoods[key]
            total += self.weights[key]
        for key in self.weights:
            self.weights[key] /= total


def _candidate(
    state: PlayerState,
    view: tuple[PlayerState, ...],
    solution: object,
    baseline_trees: dict,
    key: str,
) -> tuple[Policy, Tree]:
    """候选模型在该对手当前状态下的策略与对应的树。"""
    if key == EQUILIBRIUM:
        return solution.policies[state.pid], solution.trees[state.pid]
    tree = baseline_trees[state.pid]
    return baseline_policy(state, tree, view, float(key.split(":")[1])), tree


def mixture_distribution(
    state: PlayerState,
    view: tuple[PlayerState, ...],
    model: object,
    solution: object,
    baseline_trees: dict,
    belief: OpponentBelief,
) -> dict:
    """按后验加权的对手最终结算分分布。"""
    if state.status == STATUS_BUST:
        return {None: 1.0}
    if state.status == STATUS_STAND:
        effects = model.effects.get(state.pid, ())
        return {settle_score(root_node(state, effects), state, effects): 1.0}
    result: dict = {}
    for key, weight in belief.weights.items():
        if weight < MIN_WEIGHT:
            continue
        if key == EQUILIBRIUM:
            distribution = solution.distributions[state.pid]
        else:
            policy, tree = _candidate(state, view, solution, baseline_trees, key)
            distribution = final_distribution(state, tree, policy)
        for score, probability in distribution.items():
            result[score] = result.get(score, 0.0) + weight * probability
    total = sum(result.values())
    return {score: probability / total for score, probability in result.items()}


def action_likelihoods(
    state: PlayerState,
    view: tuple[PlayerState, ...],
    solution: object,
    baseline_trees: dict,
    drew: bool,
) -> dict[str, float]:
    """各候选模型对"该对手本回合抽牌/停牌"的似然。

    候选策略本身是确定性的，用 LIKELIHOOD_NOISE 平滑，避免一次不一致就把后验打到 0。
    """
    likelihoods = {}
    for key in candidate_keys():
        policy, tree = _candidate(state, view, solution, baseline_trees, key)
        draw_probability = policy.draw_prob(tree.root)
        observed = draw_probability if drew else 1.0 - draw_probability
        likelihoods[key] = (1.0 - 2.0 * LIKELIHOOD_NOISE) * observed + LIKELIHOOD_NOISE
    return likelihoods


def observe(
    observer_beliefs: dict,
    view: tuple[PlayerState, ...],
    solution: object,
    baseline_trees: dict,
    actions: dict,
    observer_pid: int,
) -> None:
    """按本回合观测到的对手动作更新后验（已停牌/爆牌的对手没有新信息）。"""
    for state in view:
        if state.pid == observer_pid or state.pid not in actions:
            continue
        belief = observer_beliefs.setdefault(state.pid, OpponentBelief())
        belief.update(
            action_likelihoods(state, view, solution, baseline_trees, actions[state.pid] == "draw")
        )
