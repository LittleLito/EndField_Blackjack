"""多轮对局模拟：全员可见规则下，模型与基线的逐轮胜率对比。

牌库与所有祝福、附术效果全员可见；游戏内显示的爆牌概率只按当前点数上限和牌库计算。
轮次之间是商店：祝福与卡包按胜负分布获取，祝福带来的牌库操作与永久修正同时生效。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from typing import Optional, Sequence

from baseline import baseline_policy, raw_probabilities, stand_profile
from effects import (
    ENCHANTMENTS,
    MAX_REGULAR_BLESSINGS,
    Effect,
    KnownEffects,
    apply_draw,
    apply_ops,
    chosen_suit,
    draw_blessing,
    in_suit,
    round_start_modifiers,
    settle_score,
    with_chosen_suit,
)
from opponent import OpponentBelief, mixture_distribution, observe
from round_dp import (
    EXACT_DECK_SIZE,
    RANKS,
    STATUS_ACTIVE,
    STATUS_BUST,
    STATUS_STAND,
    SUITS,
    TEMP_ENCHANTS,
    WIN_SHARE,
    Card,
    PlayerState,
    Utility,
    VisibleOnlyModel,
    best_response,
    build_tree,
    card_key,
    final_distribution,
    hand_limit_of,
    policy_value,
    rank_utility,
    recommend_from_solution,
    root_node,
    solve,
    to_7,
)

SPECS = (("model", 0.0), ("mixture", 0.0), ("oracle", 0.0), ("baseline", 0.5))
REFERENCE_COURAGE = 0.2
SOLVE_ITERATIONS = 30
# 单轮抽牌次数上限（模拟器保险）：裁军 + 一即为三 且牌库全是 3 点临时牌时点数恒为 9、显示爆牌
# 概率恒为 0，基线会一直抽下去（模型平局时会停牌）。正常对局远到不了这个数。
MAX_DRAWS_PER_ROUND = 30
BLESSING_GAIN = {
    False: {"winner": (0.85, 0.10, 0.05), "loser": (0.30, 0.50, 0.20)},
    True: {"winner": (0.95, 0.05, 0.00), "loser": (0.70, 0.25, 0.05)},
}
_REWARDS = {
    1: ((6, 0), (5, 1), (4, 1), (4, 1), (3, 1)),
    2: ((6, 0), (5, 2), (4, 2), (4, 2), (3, 2)),
    3: ((6, 0), (5, 2), (4, 2), (4, 2), (3, 2)),
    4: ((6, 0), (5, 3), (4, 3), (4, 3), (3, 3)),
    5: ((6, 0), (5, 3), (4, 3), (4, 3), (3, 3)),
    6: ((8, 0), (7, 3), (6, 3), (6, 3), (5, 3)),
    7: ((9, 0), (8, 3), (7, 3), (7, 3), (6, 3)),
}
_LAST_REWARDS = ((10, 0), (9, 3), (8, 3), (8, 3), (7, 3))


def round_rewards(round_index: int) -> tuple[tuple[int, int], ...]:
    """规则结算表：第 1~4 名与"未列名次"（爆牌）各自的 (金块, 扣萝卜点)。"""
    return _REWARDS.get(round_index, _LAST_REWARDS)


def radish_shadow(player: "Player", rewards: tuple[tuple[int, int], ...]) -> float:
    """每点萝卜点折算成的金块数：把"再活一轮"的平均收入摊到剩余萝卜点上。"""
    return sum(gold for gold, _ in rewards[:4]) / 4 / max(1.0, player.radish)


def settle_rewards(
    scores: dict[int, Optional[int]], rewards: tuple[tuple[int, int], ...]
) -> dict[int, tuple[float, float]]:
    """按结算分发放 (金块, 扣萝卜点)；并列按所占名次区间取平均，爆牌归入"未列名次"。"""
    grants = {}
    for pid, score in scores.items():
        if score is None:
            grants[pid] = (float(rewards[4][0]), float(rewards[4][1]))
            continue
        others = [value for other, value in scores.items() if other != pid and value is not None]
        rank = sum(1 for value in others if value > score)
        size = 1 + sum(1 for value in others if value == score)
        grants[pid] = (
            sum(rewards[item][0] for item in range(rank, rank + size)) / size,
            sum(rewards[item][1] for item in range(rank, rank + size)) / size,
        )
    return grants


def realized_utility(
    grant: tuple[float, float], rewards: tuple[tuple[int, int], ...], shadow: float
) -> float:
    """实际发放折算成的名次效用，与 rank_utility 同零点（第 3/4 名为 0）。"""
    gold, loss = grant
    return (gold - shadow * loss) - (rewards[2][0] - shadow * rewards[2][1])


def round_utilities(
    players: Sequence["Player"], rewards: tuple[tuple[int, int], ...]
) -> dict[int, Utility]:
    """每位玩家本轮的名次效用（可选口径，默认目标仍是单轮胜率）。

    本轮非第 1 名的扣点 r（第 1 名不扣点）与各自的影子价格。
    """
    return {
        player.pid: rank_utility(rewards[1][1], radish_shadow(player, rewards))
        for player in players
    }


def spec_label(spec: tuple[str, float]) -> str:
    strategy, courage = spec
    if strategy == "model":
        return "模型"
    if strategy == "mixture":
        return "混合"
    if strategy == "oracle":
        return "Oracle"
    return f"基线(c={courage})"


@dataclass
class Player:
    pid: int
    strategy: str
    effects: tuple[Effect, ...]
    courage: float
    deck: list[Card]
    bonus_limit: int = 0
    bonus_extra: int = 0
    radish: float = 10.0
    gold: float = 0.0
    beliefs: dict = field(default_factory=dict)


def _make_view(players: Sequence[Player], states: dict[int, PlayerState]) -> tuple[PlayerState, ...]:
    """牌库全员可见，所以每个观察者看到的状态完全相同。"""
    return tuple(replace(states[player.pid], known_deck=tuple(player.deck)) for player in players)


def _actual_distribution(
    state: PlayerState,
    view: tuple[PlayerState, ...],
    model: KnownEffects,
    solution: object,
    players: Sequence[Player],
    baseline_trees: Optional[dict] = None,
) -> dict:
    """对手真实策略诱导的最终结算分分布（Oracle 臂用）。"""
    if state.status == STATUS_BUST:
        return {None: 1.0}
    if state.status == STATUS_STAND:
        effects = model.effects.get(state.pid, ())
        return {settle_score(root_node(state, effects), state, effects): 1.0}
    player = next(item for item in players if item.pid == state.pid)
    if player.strategy == "baseline":
        tree = (baseline_trees or {}).get(state.pid) or build_tree(
            state, VisibleOnlyModel(), view, deplete=state.deck_count <= EXACT_DECK_SIZE
        )
        return final_distribution(state, tree, baseline_policy(state, tree, view, player.courage))
    return final_distribution(state, solution.trees[state.pid], solution.policies[state.pid])


def _decide(
    observer: Player,
    view: tuple[PlayerState, ...],
    model: KnownEffects,
    solution: Optional[object] = None,
    players: Sequence[Player] = (),
    baseline_trees: Optional[dict] = None,
    utility: Utility = WIN_SHARE,
) -> tuple[str, Optional[float]]:
    """返回 (动作, 模型自身预测的效用)；基线不对对手建模，故无预测值。

    model 用自洽均衡；oracle 用对手的真实策略（基线按显示概率 + 勇气值，模型按均衡策略）；
    solution 由 play_round 每个回合算一次共享。
    """
    me = next(state for state in view if state.pid == observer.pid)
    if observer.strategy == "baseline":
        tree = (baseline_trees or {}).get(observer.pid) or build_tree(
            me, VisibleOnlyModel(), view, deplete=me.deck_count <= EXACT_DECK_SIZE
        )
        policy = baseline_policy(me, tree, view, observer.courage)
        return ("draw" if policy.draw_prob(tree.root) > 0.5 else "stand"), None
    if observer.strategy == "mixture":
        others = [
            mixture_distribution(
                state,
                view,
                model,
                solution,
                baseline_trees or {},
                observer.beliefs.setdefault(state.pid, OpponentBelief()),
            )
            for state in view
            if state.pid != observer.pid
        ]
        my_tree = solution.trees[observer.pid]
        policy = best_response(me, my_tree, others, utility).policy
        predicted = policy_value(me, my_tree, policy, others, utility=utility)
        return ("draw" if policy.draw_prob(my_tree.root) > 0.5 else "stand"), predicted
    if observer.strategy == "oracle":
        others = [
            _actual_distribution(state, view, model, solution, players, baseline_trees)
            for state in view
            if state.pid != observer.pid
        ]
        my_tree = solution.trees[observer.pid]
        policy = best_response(me, my_tree, others, utility).policy
        predicted = policy_value(me, my_tree, policy, others, utility=utility)
        return ("draw" if policy.draw_prob(my_tree.root) > 0.5 else "stand"), predicted
    solution = solution or solve(view, model)
    decision = recommend_from_solution(view, observer.pid, solution)
    return decision.action, decision.value


def _stream(seed: int, round_index: int, pid: int, purpose: str) -> random.Random:
    """按 (局, 轮, 玩家, 用途) 独立的随机流（共同随机数）。

    同一局号下不同策略组合共享同一套随机数：某位玩家本轮第 k 次抽牌、商店第 j 次
    购买落在同一个随机数上，策略差异不再带动整条随机流的错位，配对差值的方差因此下降。
    """
    return random.Random(f"{seed}:{round_index}:{pid}:{purpose}")


def play_round(
    seed: int,
    players: Sequence[Player],
    prediction_sink: Optional[list] = None,
    stats_sink: Optional[list] = None,
    round_index: int = 1,
) -> dict[int, float]:
    rewards = round_rewards(round_index)
    shadows = {player.pid: radish_shadow(player, rewards) for player in players}
    states = {}
    for player in players:
        rng = _stream(seed, round_index, player.pid, "ops")
        for effect in player.effects:
            apply_ops(
                effect.round_start_ops,
                rng,
                player.deck,
                others=[other.deck for other in players if other.pid != player.pid],
            )
            apply_ops(effect.draw_ops, rng, player.deck)
        limit, extra = round_start_modifiers(player.effects, player.deck)
        states[player.pid] = PlayerState.of(
            player.pid,
            deck_count=len(player.deck),
            limit=limit + player.bonus_limit,
            extra=extra + player.bonus_extra,
        )
    draw_rng = {player.pid: _stream(seed, round_index, player.pid, "draw") for player in players}

    model = KnownEffects(
        {player.pid: player.effects for player in players},
        {player.pid: player.deck for player in players},
    )
    tree_cache: dict = {}
    first_turn = True
    warm: dict[int, dict] = {}
    drawn_cards: dict[int, list] = {player.pid: [] for player in players}
    draw_counts: dict[int, int] = {player.pid: 0 for player in players}
    while True:
        active = [player for player in players if states[player.pid].status == STATUS_ACTIVE]
        if not active:
            break
        view = _make_view(players, states)
        solution = None
        if any(player.strategy in ("model", "mixture", "oracle") for player in active):
            solution = solve(
                view,
                model,
                iterations=SOLVE_ITERATIONS,
                initial=warm or None,
                tree_cache=tree_cache,
            )
            warm = solution.distributions
        needs_all_trees = any(player.strategy in ("mixture", "oracle") for player in active)
        baseline_trees = {
            player.pid: build_tree(
                states[player.pid],
                VisibleOnlyModel(),
                view,
                deplete=states[player.pid].deck_count <= EXACT_DECK_SIZE,
            )
            for player in active
            if needs_all_trees or player.strategy == "baseline"
        }
        actions = {}
        for player in active:
            action, predicted = _decide(
                player, view, model, solution, players, baseline_trees
            )
            actions[player.pid] = action
            if prediction_sink is not None and first_turn and player.pid == 0:
                prediction_sink.append(predicted)
        for player in active:
            if player.strategy == "mixture":
                observe(player.beliefs, view, solution, baseline_trees, actions, player.pid)
        first_turn = False
        for player in active:
            state = states[player.pid]
            if (
                actions[player.pid] == "stand"
                or not player.deck
                or draw_counts[player.pid] >= MAX_DRAWS_PER_ROUND
            ):
                states[player.pid] = replace(state, status=STATUS_STAND)
                continue
            pid = player.pid
            effects = model.effects.get(pid, ())
            rng = draw_rng[pid]
            table = model.tables.get(pid)
            node = root_node(state, effects)
            if any(effect.draw_pick_of_3 for effect in effects) and len(player.deck) >= 12:
                card = _reveal_and_choose(player, state, effects, table, rng)
            else:
                card = player.deck.pop(rng.randrange(len(player.deck)))
            outcome = apply_draw(node, card, table, effects, state)
            if outcome.elegy and player.deck:
                # 7的挽歌：牌库中随机 1 张牌的点数变为 7
                target = rng.randrange(len(player.deck))
                player.deck[target] = to_7(player.deck[target])
            if any("add_temp" in effect.dynamic_draw for effect in effects):
                # 一即为三：向牌库洗入 1 张点数为 3、带随机附术的临时牌
                player.deck.append(Card("3", "", ENCHANTMENTS[rng.randrange(len(ENCHANTMENTS))]))
            card_after = outcome.card if outcome.card is not None else card
            drawn_cards[pid].append(card_after)
            draw_counts[pid] += 1
            if outcome.discarded:
                new_hand = state.hand  # 回溯：丢弃这张牌，不进手牌
            else:
                new_hand = state.hand + (card_after,)
                hand_limit = hand_limit_of(effects)
                if hand_limit:
                    new_hand = new_hand[-hand_limit:]  # 裁军：手牌上限恒为 3 张
            states[pid] = PlayerState(
                pid=pid,
                known_deck=(),
                deck_count=len(player.deck),
                hand=new_hand,
                points=outcome.points,
                limit=outcome.limit,
                extra=outcome.extra,
                status=STATUS_BUST if outcome.busted else STATUS_ACTIVE,
                soft_aces=outcome.soft_aces,
                guard_used=outcome.guard_used,
                limit_used=outcome.limit_used,
                limit_triggers=outcome.limit_triggers,
            )
            if any("all_limit" in effect.dynamic_draw for effect in effects):
                # 忌惮：持有者抽牌时，所有仍活跃的玩家本轮点数上限 +2
                for other in players:
                    if other.pid != pid and states[other.pid].status == STATUS_ACTIVE:
                        states[other.pid] = replace(
                            states[other.pid], limit=states[other.pid].limit + 2
                        )

    scores = {}
    for player in players:
        state = states[player.pid]
        if state.status == STATUS_BUST:
            scores[player.pid] = None
        else:
            effects = model.effects.get(player.pid, ())
            visible = replace(state, known_deck=tuple(player.deck))
            scores[player.pid] = settle_score(root_node(visible, effects), visible, effects)
    best = max((score for score in scores.values() if score is not None), default=None)
    winners = [pid for pid, score in scores.items() if score is not None and score == best]
    share = 1 / len(winners) if winners else 0.0
    grants = settle_rewards(scores, rewards)
    if stats_sink is not None:
        stats_sink.append(
            {
                "busted": states[0].status == STATUS_BUST,
                "score": scores[0],
                "draws": draw_counts[0],
                "utility": realized_utility(grants[0], rewards, shadows[0]),
                "gold": grants[0][0],
                "radish_loss": grants[0][1],
            }
        )
    for player in players:
        gold, loss = grants[player.pid]
        player.gold += gold
        player.radish = max(0.0, player.radish - loss)
        hand = states[player.pid].hand
        # 本轮抽到的所有牌（含 回溯 弃掉的、裁军 丢弃的）都回收进牌库
        player.deck.extend(drawn_cards[player.pid])
        rng = _stream(seed, round_index, player.pid, "settle")
        effects = model.effects.get(player.pid, ())
        for effect in effects:
            apply_ops(effect.settle_ops, rng, player.deck, hand=hand)
    return {pid: (share if pid in winners else 0.0) for pid in scores}


def _reveal_and_choose(player, state, effects, table, rng):
    """入伍检查：查看牌库 3 张牌，选"抽到后结算分"最高的一张（并列取牌面序最小者）。

    选择准则与建树时的静态准则一致（round_dp._choose_of_three）：
    抽到后的结算分（爆牌计 -1000）最高者当选，而不是完整的最优续局价值。
    """
    n = len(player.deck)
    pool = list(range(n))
    chosen = []
    for k in range(3):
        j = k + rng.randrange(n - k)
        pool[k], pool[j] = pool[j], pool[k]
        chosen.append(pool[k])
    best_index = None
    best_priority = None
    best_key = None
    for index in chosen:
        card = player.deck[index]
        outcome = apply_draw(root_node(state, effects), card, table, effects, state)
        if outcome.busted:
            priority = -1000.0
        else:
            remaining = tuple(c for i, c in enumerate(player.deck) if i != index)
            after_card = outcome.card if outcome.card is not None else card
            after_state = replace(
                state,
                known_deck=remaining,
                hand=state.hand + (after_card,),
                points=outcome.points,
                soft_aces=outcome.soft_aces,
                limit=outcome.limit,
                extra=outcome.extra,
                guard_used=outcome.guard_used,
                limit_used=outcome.limit_used,
                limit_triggers=outcome.limit_triggers,
            )
            priority = settle_score(root_node(after_state, effects), after_state, effects)
        key = card_key(card)
        if (
            best_index is None
            or priority > best_priority
            or (priority == best_priority and key < best_key)
        ):
            best_index, best_priority, best_key = index, priority, key
    return player.deck.pop(best_index)


PACKS = (
    "小牌牌包",
    "大牌牌包",
    "肖像牌牌包",
    "红桃牌牌包",
    "方片牌牌包",
    "黑桃牌牌包",
    "梅花牌牌包",
    "附术牌牌包",
    "随机变化",
    "花色变化",
    "附术变化",
)
_SMALL_RANKS = ("2", "3", "4", "5", "6")
_BIG_RANKS = ("7", "8", "9", "10")
_FACE_RANKS = ("J", "Q", "K")
_SUIT_CODES = ("S", "H", "C", "D")
_PACK_SUITS = {"红桃牌牌包": "H", "方片牌牌包": "D", "黑桃牌牌包": "S", "梅花牌牌包": "C"}
_CHANGE_POOL = (
    ("变7", "变A")
    + tuple(f"变{suit}" for suit in _SUIT_CODES)
    + tuple(f"附术·{enchant}" for enchant in ENCHANTMENTS)
    + ("删除",)
)


def _apply_change(card: Card, change: str) -> Optional[Card]:
    """对一张牌施加一项变化效果；删除时返回 None。"""
    if change == "删除":
        return None
    if change == "变7":
        return replace(card, rank="7")
    if change == "变A":
        return replace(card, rank="A")
    if change.startswith("附术·"):
        return replace(card, enchant=change.split("·")[1])
    return replace(card, suit=change[1:])


def _open_pack(rng: random.Random, deck: list[Card]) -> None:
    """开一个卡包：牌包类从 3 张里选 1 张加入牌库，变化类从牌库 7 张里选 1 张施加变化。

    选择本身是玩家决策，这里按均匀随机简化。
    """
    kind = rng.choice(PACKS)
    if kind in ("随机变化", "花色变化", "附术变化"):
        if not deck:
            return
        index = deck.index(rng.choice(rng.sample(deck, min(7, len(deck)))))
        if kind == "随机变化":
            change = rng.choice(rng.sample(_CHANGE_POOL, 4))
        elif kind == "花色变化":
            change = f"变{rng.choice(_SUIT_CODES)}"
        else:
            change = f"附术·{rng.choice(ENCHANTMENTS)}"
        changed = _apply_change(deck[index], change)
        if changed is None:
            if len(deck) > 6:
                deck.pop(index)
        else:
            deck[index] = changed
        return
    if kind in _PACK_SUITS:
        options = [Card(rng.choice(RANKS), _PACK_SUITS[kind]) for _ in range(3)]
    elif kind == "小牌牌包":
        options = [Card(rng.choice(_SMALL_RANKS), rng.choice(_SUIT_CODES)) for _ in range(3)]
    elif kind == "大牌牌包":
        options = [Card(rng.choice(_BIG_RANKS), rng.choice(_SUIT_CODES)) for _ in range(3)]
    elif kind == "肖像牌牌包":
        options = [Card(rng.choice(_FACE_RANKS), rng.choice(_SUIT_CODES)) for _ in range(3)]
    else:
        options = [
            Card(rng.choice(RANKS), rng.choice(_SUIT_CODES), rng.choice(ENCHANTMENTS))
            for _ in range(3)
        ]
    deck.append(rng.choice(options))


def choose_suit_once(effect: Effect, deck: Sequence[Card], rng) -> Effect:
    """获得祝福时选一次花色（默认取牌库里最多的），之后不再随牌库变化重新解析。"""
    if not effect.needs_suit_choice or effect.suits:
        return effect
    return with_chosen_suit(effect, chosen_suit(effect, deck))


def _shop_visit(seed: int, round_index: int, player: Player, won: bool) -> None:
    """轮次之间的商店：祝福与卡包各按同一分布抽 0~2 个，并结算获取带来的副作用。

    第 j 次购买用独立的随机流，购买次数不同也不会让后续的祝福/卡包错位。
    """
    regular = sum(1 for effect in player.effects if not effect.additional)
    distribution = BLESSING_GAIN[regular >= MAX_REGULAR_BLESSINGS]["winner" if won else "loser"]
    count_rng = _stream(seed, round_index, player.pid, "shop-count")
    purchases = count_rng.choices(range(len(distribution)), distribution)[0]
    for index in range(purchases):
        rng = _stream(seed, round_index, player.pid, f"blessing:{index}")
        regular = sum(1 for effect in player.effects if not effect.additional)
        effect = draw_blessing(rng, player.effects, additional=regular >= MAX_REGULAR_BLESSINGS)
        if effect is None:
            break
        effect = choose_suit_once(effect, player.deck, rng)
        player.effects = player.effects + (effect,)
        apply_ops(effect.acquire_ops, rng, player.deck)
    shop_rng = _stream(seed, round_index, player.pid, "shop-ops")
    for effect in player.effects:
        apply_ops(effect.shop_ops, shop_rng, player.deck)
        # 变彩：进入商店时重复"变一张 + 上限 +1"
        player.bonus_limit += effect.shop_limit

    before = len(player.deck)
    packs = count_rng.choices(range(len(distribution)), distribution)[0]
    for index in range(packs):
        _open_pack(_stream(seed, round_index, player.pid, f"pack:{index}"), player.deck)
    roll_rng = _stream(seed, round_index, player.pid, "shop-rolls")
    gained = [player.deck[index] for index in range(before, len(player.deck))]
    for card in gained:
        for effect in player.effects:
            if effect.duplicate_gained:
                player.deck.append(replace(card))
            if effect.gain_limit_chance and roll_rng.random() < effect.gain_limit_chance:
                player.bonus_limit += 1
            if effect.gain_suit_limit and effect.suits and in_suit(card, effect.suits[0]):
                player.bonus_limit += 1
    for _ in range(purchases):
        for effect in player.effects:
            if effect.purchase_extra_chance and roll_rng.random() < effect.purchase_extra_chance:
                player.bonus_extra += 1


def simulate_game(
    seed: int,
    specs: Sequence[tuple[str, float]],
    rounds: int = 5,
    predictions: Optional[list] = None,
    stats: Optional[list] = None,
) -> list[float]:
    """返回玩家 0 在每一轮的获胜份额；predictions / stats 收集每轮的预测与结算统计。"""
    rng = _stream(seed, 0, 0, "init")
    deck = [Card(rank, suit) for rank in RANKS for suit in SUITS]
    rng.shuffle(deck)
    players = []
    for pid, (strategy, courage) in enumerate(specs):
        cards = deck[pid * 10 : (pid + 1) * 10]
        for index in range(len(cards)):
            if rng.random() < 0.1:
                cards[index] = replace(cards[index], enchant=rng.choice(ENCHANTMENTS))
        players.append(
            Player(pid=pid, strategy=strategy, effects=(), courage=courage, deck=cards)
        )
    results = []
    for index in range(rounds):
        sink = [] if predictions is not None else None
        round_stats = [] if stats is not None else None
        shares = play_round(seed, players, sink, round_stats, index + 1)
        results.append(shares[0])
        if predictions is not None:
            predictions.append(sink[0] if sink else None)
        if stats is not None:
            stats.append(round_stats[0])
        for player in players:
            _shop_visit(seed, index + 1, player, shares[player.pid] > 0)
    return results


def _simulate_task(task):
    mine, theirs, game, rounds = task
    stats: list = []
    predictions: list = []
    shares = simulate_game(
        game, [mine, theirs, theirs, theirs], rounds, predictions=predictions, stats=stats
    )
    return shares, [record["utility"] for record in stats], predictions


def _sweep_task(task):
    courage, opponents, game, rounds = task
    stats: list = []
    shares = simulate_game(game, [("baseline", courage)] + list(opponents), rounds, stats=stats)
    return shares, stats


def courage_sweep(
    games: int = 300,
    rounds: int = 6,
    workers: Optional[int] = None,
    courages: Sequence[float] = tuple(index / 10 for index in range(11)),
) -> None:
    """基线玩家的勇气值扫描：胜率、爆牌率、平均点数与抽牌数。"""
    import os
    import statistics
    from concurrent.futures import ProcessPoolExecutor

    workers = workers or os.cpu_count() or 4
    settings = (
        ("对手=模型", [("model", 0.0)] * 3),
        ("对手=基线(c=0.2)", [("baseline", 0.2)] * 3),
    )
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for label, opponents in settings:
            print(f"\n== {label}，{games} 局 × {rounds} 轮 ==")
            print("勇气值   胜率±标准误      爆牌率   平均点数   平均抽牌数")
            for courage in courages:
                tasks = [(courage, opponents, game, rounds) for game in range(games)]
                results = list(pool.map(_sweep_task, tasks, chunksize=2))
                shares = [share for game, _ in results for share in game]
                records = [record for _, stats in results for record in stats]
                win = statistics.mean(shares)
                error = statistics.stdev(shares) / len(shares) ** 0.5
                bust = sum(record["busted"] for record in records) / len(records)
                scores = [record["score"] for record in records if record["score"] is not None]
                draws = statistics.mean(record["draws"] for record in records)
                print(
                    f"{courage:5.2f}   {win:6.2%}±{error:.2%}   {bust:6.1%}   "
                    f"{statistics.mean(scores):6.2f}   {draws:6.2f}",
                    flush=True,
                )


def _surface_task(task):
    mine, theirs, game, rounds = task
    return simulate_game(game, [("baseline", mine)] + [("baseline", theirs)] * 3, rounds)


def courage_surface(
    games: int = 200,
    rounds: int = 6,
    workers: Optional[int] = None,
    courages: Sequence[float] = tuple(index / 10 for index in range(11)),
) -> list[list[float]]:
    """玩家与对手都用基线时的胜率曲面：行 = 玩家勇气值，列 = 对手勇气值。"""
    import os
    import statistics
    from concurrent.futures import ProcessPoolExecutor

    workers = workers or os.cpu_count() or 4
    grid: list[list[float]] = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for mine in courages:
            row = []
            for theirs in courages:
                tasks = [(mine, theirs, game, rounds) for game in range(games)]
                results = list(pool.map(_surface_task, tasks, chunksize=2))
                row.append(statistics.mean(share for game in results for share in game))
            grid.append(row)
            print(
                f"玩家 c={mine:.1f}  " + " ".join(f"{value:5.1%}" for value in row), flush=True
            )
    plot_surface(grid, courages)
    return grid


def plot_surface(grid: list[list[float]], courages: Sequence[float], path: str = "courage_surface.png") -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
    plt.rcParams["axes.unicode_minus"] = False
    values = np.array(grid)
    figure = plt.figure(figsize=(15, 6))
    surface = figure.add_subplot(1, 2, 1, projection="3d")
    mesh_x, mesh_y = np.meshgrid(courages, courages)
    surface.plot_surface(mesh_x, mesh_y, values, cmap="viridis", edgecolor="none")
    surface.set_xlabel("对手勇气值")
    surface.set_ylabel("玩家勇气值")
    surface.set_zlabel("玩家获胜份额")
    # 玩家勇气值由近到远 1 → 0，让曲面的高台面朝镜头而不是看背面
    surface.set_ylim(courages[-1] + 0.05, courages[0] - 0.05)
    surface.view_init(elev=26, azim=-58)
    heat = figure.add_subplot(1, 2, 2)
    image = heat.imshow(
        values,
        origin="lower",
        cmap="viridis",
        aspect="auto",
        extent=[courages[0] - 0.05, courages[-1] + 0.05, courages[0] - 0.05, courages[-1] + 0.05],
    )
    for row, mine in enumerate(courages):
        for column, theirs in enumerate(courages):
            heat.text(theirs, mine, f"{values[row][column]:.0%}", ha="center", va="center", fontsize=6, color="white")
    heat.set_xlabel("对手勇气值")
    heat.set_ylabel("玩家勇气值")
    figure.colorbar(image, ax=heat, label="玩家获胜份额")
    figure.suptitle("基线对基线：玩家勇气值 × 对手勇气值 的胜率曲面")
    figure.tight_layout()
    figure.savefig(path, dpi=120)
    print(f"曲面图已保存到 {path}")


def experiment(
    games: int = 100, rounds: int = 5, workers: Optional[int] = None
) -> dict[tuple[tuple[str, float], tuple[str, float]], tuple[list[list[float]], list[list[float]], list[list[Optional[float]]]]]:
    """策略组合的逐轮获胜份额、名次效用与首回合预测；同一局号在所有组合下共享同一套随机数（配对设计）。"""
    import os
    from concurrent.futures import ProcessPoolExecutor

    workers = workers or os.cpu_count() or 4
    data: dict = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for mine in SPECS:
            for theirs in SPECS:
                tasks = [(mine, theirs, game, rounds) for game in range(games)]
                results = list(pool.map(_simulate_task, tasks, chunksize=2))
                shares = [item[0] for item in results]
                utilities = [item[1] for item in results]
                predictions = [item[2] for item in results]
                data[(mine, theirs)] = (shares, utilities, predictions)
                means = [
                    sum(game[index] for game in shares) / games for index in range(rounds)
                ]
                utility_means = [
                    sum(game[index] for game in utilities) / games for index in range(rounds)
                ]
                print(
                    f"玩家={spec_label(mine):10s} 对手={spec_label(theirs):10s} "
                    + "  ".join(
                        f"第{index + 1}轮 {value:6.1%}" for index, value in enumerate(means)
                    ),
                    flush=True,
                )
                print(
                    " " * 22
                    + "  ".join(
                        f"第{index + 1}轮 {value:6.3f}"
                        for index, value in enumerate(utility_means)
                    ),
                    flush=True,
                )
    return data


def calibration_report(pairs: Sequence[tuple[float, float]], bins: int = 5) -> None:
    """预测胜率 vs 实际获胜份额：均值偏差、Brier 分数与分箱可靠性表。"""
    import statistics

    predicted = [item[0] for item in pairs]
    realized = [item[1] for item in pairs]
    brier = statistics.mean((p - r) ** 2 for p, r in pairs)
    print(
        f"  样本 {len(pairs)}  预测均值 {statistics.mean(predicted):6.2%}  "
        f"实际均值 {statistics.mean(realized):6.2%}  "
        f"偏差 {statistics.mean(predicted) - statistics.mean(realized):+6.2%}  Brier {brier:.4f}"
    )
    print("  预测区间      样本   预测均值   实际均值")
    for index in range(bins):
        low, high = index / bins, (index + 1) / bins
        bucket = [
            (p, r) for p, r in pairs if low <= p < high or (index == bins - 1 and p >= high)
        ]
        if not bucket:
            continue
        print(
            f"  [{low:.1f},{high:.1f})  {len(bucket):5d}   "
            f"{statistics.mean(p for p, _ in bucket):7.2%}   "
            f"{statistics.mean(r for _, r in bucket):7.2%}"
        )


def report(data: dict, rounds: int) -> None:
    """配对差值的显著性检验（* 表示 5% 水平显著）与预测校准。"""
    import statistics

    games = len(next(iter(data.values()))[0])
    base = SPECS[-1]

    def summarize(diffs: list[float], percent: bool) -> str:
        mean = statistics.mean(diffs)
        error = statistics.stdev(diffs) / games**0.5
        mark = "*" if abs(mean) > 1.96 * error else " "
        if percent:
            return f"{mean:+6.2%}±{error:.2%}{mark}"
        return f"{mean:+7.3f}±{error:.3f}{mark}"

    print(f"\n== 配对差值显著性检验（{games} 局，* 表示 5% 水平显著）==")
    for theirs in SPECS:
        for label, position, percent in (("获胜份额", 0, True), ("名次效用", 1, False)):
            print(f"\n对手={spec_label(theirs)}  指标={label}")
            for mine in SPECS[:-1]:
                per_round = [
                    [
                        data[(mine, theirs)][position][game][index]
                        - data[(base, theirs)][position][game][index]
                        for game in range(games)
                    ]
                    for index in range(rounds)
                ]
                overall = [
                    sum(per_round[index][game] for index in range(rounds)) / rounds
                    for game in range(games)
                ]
                print(
                    f"  {spec_label(mine)}−基线 逐轮: "
                    + "  ".join(summarize(diffs, percent) for diffs in per_round)
                )
                print(f"  {spec_label(mine)}−基线 {rounds} 轮平均: {summarize(overall, percent)}")

    print("\n== 预测校准（每轮首回合预测的获胜份额 vs 实际）==")
    for mine in SPECS[:-1]:
        for theirs in SPECS:
            shares, _, predictions = data[(mine, theirs)]
            pairs = [
                (prediction, share)
                for game_shares, game_predictions in zip(shares, predictions)
                for share, prediction in zip(game_shares, game_predictions)
                if prediction is not None
            ]
            if not pairs:
                continue
            print(f"\n玩家={spec_label(mine)}  对手={spec_label(theirs)}")
            calibration_report(pairs)


def plot(data: dict, rounds: int, path: str = "simulation.png") -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
    plt.rcParams["axes.unicode_minus"] = False
    figure, axes = plt.subplots(1, len(SPECS), figsize=(5 * len(SPECS), 4.5), sharey=True)
    for index, theirs in enumerate(SPECS):
        axis = axes[index]
        for mine in SPECS:
            shares = data[(mine, theirs)][0]
            means = [
                sum(game[index] for game in shares) / len(shares) for index in range(rounds)
            ]
            axis.plot(range(1, rounds + 1), means, marker="o", label=spec_label(mine))
        axis.set_title(f"对手：{spec_label(theirs)}")
        axis.set_xlabel("轮次")
        axis.set_xticks(range(1, rounds + 1))
        axis.grid(alpha=0.3)
        if index == 0:
            axis.set_ylabel("玩家获胜份额")
        axis.legend()
    figure.suptitle("多轮对局：玩家策略（线）× 对手策略（子图）的逐轮获胜份额")
    figure.tight_layout()
    figure.savefig(path, dpi=120)
    print(f"图已保存到 {path}")


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    games = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 6
    result = experiment(games=games, rounds=rounds)
    report(result, rounds)
    plot(result, rounds)
