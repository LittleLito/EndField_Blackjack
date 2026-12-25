"""单轮决策求解器（方式 1）：只用公开可见状态，隐藏牌库内容与隐藏效果留接口。"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, replace
from itertools import product
from typing import Callable, Mapping, NamedTuple, Optional, Protocol, Sequence

RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
RANK_INDEX = {rank: index for index, rank in enumerate(RANKS)}
SUITS = {"S": "黑桃", "H": "红桃", "C": "梅花", "D": "方片"}
UNKNOWN_SUIT = "?"
STATUS_ACTIVE = "active"
STATUS_STAND = "stand"
STATUS_BUST = "bust"
EXACT_DECK_SIZE = 20
MAX_TREE_EDGES = 300_000
# 裁军 的手牌队列让精确树随牌数爆炸（10 张牌 ~17 万边、11 张牌超 30 万边）：
# 牌库超过这个张数直接走有放回近似；精确树预算也封顶，避免白费一次注定超预算的展开。
HAND_LIMIT_EXACT_DECK_SIZE = 9
HAND_LIMIT_MAX_EDGES = 40_000
MAX_SOFT_ACES = 8
NONE_SUIT = 5
COLOR_SUIT = 4
SUIT_INDEX = {"S": 0, "H": 1, "C": 2, "D": 3}
# 一即为三 的临时牌：模拟器里随机附术；模型搜索树里按"无附术"（下标 4）处理，见 _expand_outcome
TEMP_ENCHANTS = ("多彩", "黄金", "回溯", "王国", "")
PLAIN_TEMP = 4
_ENCHANT_ORDER = {"": 0, "多彩": 1, "黄金": 2, "回溯": 3, "王国": 4}

_SUIT_ALIASES = {"黑桃": "S", "红桃": "H", "梅花": "C", "方片": "D"}
_CARD_RE = re.compile(r"^(黑桃|红桃|梅花|方片|[SHCD])\s*(A|10|[2-9JQK])$", re.IGNORECASE)


@dataclass(frozen=True)
class Card:
    rank: str
    suit: str
    enchant: str = ""
    bonus: int = 0

    @property
    def value(self) -> int:
        if self.rank == "A":
            return 11
        if self.rank in ("J", "Q", "K"):
            return 10
        return int(self.rank)

    @property
    def points(self) -> int:
        """实际计点：牌面基础值加上祝福造成的修正（换血、7的引力等）。"""
        return max(1, self.value + self.bonus)

    @property
    def is_number(self) -> bool:
        return self.rank not in ("A", "J", "Q", "K")

    @property
    def is_face(self) -> bool:
        return self.rank in ("J", "Q", "K")

    def __str__(self) -> str:
        base = f"{SUITS.get(self.suit, '未知花色')}{self.rank}"
        if self.enchant:
            base = f"{base}·{self.enchant}"
        return f"{base}({self.points})" if self.bonus else base


def parse_card(text: str) -> Card:
    body, _, enchant = text.strip().partition("/")
    match = _CARD_RE.match(body)
    if not match:
        raise ValueError(f"无法解析卡牌: {text!r}")
    suit = _SUIT_ALIASES.get(match.group(1), match.group(1).upper())
    return Card(match.group(2).upper(), suit, enchant.strip())


def parse_cards(text: str) -> tuple[Card, ...]:
    return tuple(parse_card(token) for token in text.split())


def to_7(card: Card) -> Card:
    """将牌的点数变为 7（保留花色与附术）：7的挽歌 / 7的执着。"""
    return replace(card, rank="7", bonus=0)


def temp_card(kind: int) -> Card:
    """一即为三 洗入的临时牌：无花色、点数 3；kind 0..3 对应随机附术，4 表示无附术（模型树近似）。"""
    return Card("3", "", TEMP_ENCHANTS[kind])


def temp_count(temps: int, kind: int) -> int:
    """temps 用 4 位一个计数打包各附术种类的临时牌张数（共 len(TEMP_ENCHANTS) 种）。"""
    return (temps >> (4 * kind)) & 0xF


def card_key(card: Card) -> tuple:
    """牌面的确定性排序键（Python / C# 两端一致，用于"并列时取谁"的裁决）。"""
    return (
        RANK_INDEX[card.rank],
        SUIT_INDEX.get(card.suit, 4),
        _ENCHANT_ORDER.get(card.enchant, 4),
        card.bonus,
    )


def settle(cards: Sequence[Card], limit: int) -> tuple[int, int, bool]:
    """返回 (点数, 按 11 计的 A 张数, 是否爆牌)。"""
    points = sum(card.value for card in cards)
    aces = sum(1 for card in cards if card.rank == "A")
    while points > limit and aces > 0:
        points -= 10
        aces -= 1
    return points, aces, points > limit


def remaining_known(initial_deck: Sequence[Card], hand: Sequence[Card]) -> tuple[Card, ...]:
    """从公开的初始牌库中扣除已明示的手牌，得到观察者确知的剩余牌。"""
    remaining = list(initial_deck)
    for card in hand:
        if card in remaining:
            remaining.remove(card)
    return tuple(remaining)


@dataclass(frozen=True)
class PlayerState:
    pid: int
    known_deck: tuple[Card, ...]
    deck_count: int
    hand: tuple[Card, ...] = ()
    points: int = 0
    limit: int = 21
    extra: int = 0
    status: str = STATUS_ACTIVE
    soft_aces: int = 0
    guard_used: bool = False
    limit_used: bool = False
    limit_triggers: int = 0

    @classmethod
    def of(
        cls,
        pid: int,
        known_deck: Sequence[Card] = (),
        deck_count: Optional[int] = None,
        hand: Sequence[Card] = (),
        limit: int = 21,
        extra: int = 0,
        status: str = STATUS_ACTIVE,
        points: Optional[int] = None,
        soft_aces: Optional[int] = None,
        guard_used: bool = False,
        limit_used: bool = False,
        limit_triggers: int = 0,
    ) -> "PlayerState":
        """确知牌多于可见张数时（牌被删改过）视为全部未知；点数缺省时按手牌推算。"""
        known = tuple(known_deck)
        count = len(known) if deck_count is None else deck_count
        if len(known) > count:
            known = ()
        if points is None or soft_aces is None:
            settled, aces, _ = settle(hand, limit)
            points = settled if points is None else points
            soft_aces = aces if soft_aces is None else soft_aces
        return cls(
            pid,
            known,
            count,
            tuple(hand),
            points,
            limit,
            extra,
            status,
            soft_aces,
            guard_used,
            limit_used,
            limit_triggers,
        )

    @property
    def unknown_count(self) -> int:
        return max(0, self.deck_count - len(self.known_deck))


RoundView = tuple[PlayerState, ...]


class Node(NamedTuple):
    """某个玩家在轮内的搜索状态：mask 标记确知牌中已抽走的下标。

    prev_suit / prev_face 记录本轮上一次抽到的牌（积累、传承的"连续抽到"）；
    changed 是 7的挽歌 改过点数的牌下标；temps / hand_temps 是 一即为三 的临时牌
    （4 种附术各占 4 位计数）；recent / bonus_points 是 裁军 的手牌队列与非手牌点数。
    """

    mask: int
    unknown_left: int
    points: int
    soft_aces: int
    limit: int
    extra: int
    guard_used: bool = False
    limit_used: bool = False
    limit_triggers: int = 0
    scenario: int = 0
    prev_suit: int = NONE_SUIT
    prev_face: bool = False
    changed: int = -1
    temps: int = 0
    hand_temps: int = 0
    recent: tuple = ()
    bonus_points: int = 0


class Outcome(NamedTuple):
    points: int
    soft_aces: int
    limit: int
    extra: int
    busted: bool
    guard_used: bool = False
    limit_used: bool = False
    limit_triggers: int = 0
    scenario: int = 0
    prev_suit: int = NONE_SUIT
    prev_face: bool = False
    changed: int = -1
    temp_added: int = -1
    recent: tuple = ()
    bonus_points: int = 0
    elegy: bool = False
    add_temp: bool = False
    discarded: bool = False
    card: Optional[Card] = None


class LatentModel(Protocol):
    """隐变量接口：方式 1 用 VisibleOnlyModel，后续隐变量模型在此替换。

    on_draw 返回 [(概率, 结果)]，单一结果时给一项即可。
    """

    def on_draw(
        self, node: Node, card: Card, player: PlayerState, view: RoundView
    ) -> Sequence[tuple[float, Outcome]]: ...

    def on_settle(self, node: Node, player: PlayerState, view: RoundView) -> float: ...

    def unknown_rank_probs(self, player: PlayerState) -> dict[str, float]: ...


def standard_draw(node: Node, card: Card) -> Outcome:
    points = node.points + card.value
    aces = node.soft_aces + (1 if card.rank == "A" else 0)
    while points > node.limit and aces > 0:
        points -= 10
        aces -= 1
    return Outcome(points, aces, node.limit, node.extra, points > node.limit)


class VisibleOnlyModel:
    def on_draw(
        self, node: Node, card: Card, player: PlayerState, view: RoundView
    ) -> list[tuple[float, Outcome]]:
        return [(1.0, standard_draw(node, card))]

    def on_settle(self, node: Node, player: PlayerState, view: RoundView) -> float:
        """返回该节点的结算分（点数 + 额外点数 + 结算加成）。"""
        return node.points + node.extra

    def unknown_rank_probs(self, player: PlayerState) -> dict[str, float]:
        return {rank: 1 / len(RANKS) for rank in RANKS}

    def effects_of(self, player: PlayerState) -> Sequence:
        return ()

    def pick_of_3(self, player: PlayerState) -> bool:
        return False


def hand_limit_of(effects: Sequence) -> int:
    """裁军 的手牌上限（没有则 0）。"""
    limits = [getattr(effect, "hand_limit", 0) for effect in effects]
    limits = [value for value in limits if value]
    return min(limits) if limits else 0


def has_rule(effects: Sequence, rule: str) -> bool:
    return any(rule in getattr(effect, "dynamic_draw", ()) for effect in effects)


def tracks_hand_temps(effects: Sequence) -> bool:
    """是否需要把"抽到的临时牌"计入手牌：只有检查手牌的祝福（双生子、列王、按手牌结算的）需要。

    裁军 的手牌由 recent 队列表示，不需要另记。
    """
    if hand_limit_of(effects):
        return False
    for effect in effects:
        if any(rule in getattr(effect, "dynamic_draw", ()) for rule in ("twin", "hand_all_face")):
            return True
        if (
            getattr(effect, "settle_per_hand", 0)
            or getattr(effect, "settle_per_5_hand", 0)
            or getattr(effect, "settle_hand_15", 0)
            or getattr(effect, "settle_face_2plus", 0)
            or getattr(effect, "settle_jqk_66", False)
            or getattr(effect, "settle_per_suit", 0)
            or getattr(effect, "settle_all_same_suit", 0)
        ):
            return True
    return False


def root_node(player: PlayerState, effects: Sequence = ()) -> Node:
    prev_suit, prev_face = NONE_SUIT, False
    if has_rule(effects, "consecutive_suit") or has_rule(effects, "consecutive_face"):
        if player.hand:
            last = player.hand[-1]
            prev_suit = COLOR_SUIT if last.enchant == "多彩" else SUIT_INDEX.get(last.suit, NONE_SUIT)
            prev_face = last.is_face
    recent: tuple = ()
    bonus_points = 0
    hand_limit = hand_limit_of(effects)
    if hand_limit and player.hand:
        recent = tuple(player.hand[-hand_limit:])
        cards_sum = sum(card.points for card in recent)
        aces = sum(1 for card in recent if card.rank == "A")
        folded = cards_sum - 10 * max(0, aces - player.soft_aces)
        bonus_points = player.points - folded
    return Node(
        0,
        player.unknown_count,
        player.points,
        player.soft_aces,
        player.limit,
        player.extra,
        player.guard_used,
        player.limit_used,
        player.limit_triggers,
        prev_suit=prev_suit,
        prev_face=prev_face,
        recent=recent,
        bonus_points=bonus_points,
    )


def hand_at(player: PlayerState, node: Node) -> tuple[Card, ...]:
    """节点处已知的手牌；未知牌只记张数，不在此列。"""
    drawn = tuple(card for i, card in enumerate(player.known_deck) if node.mask >> i & 1)
    return player.hand + drawn


def _advance(
    node: Node,
    outcome: Outcome,
    index: Optional[int],
    deplete: bool,
    temp_kind: Optional[int] = None,
    unknown: bool = False,
    record_hand_temps: bool = True,
) -> Optional[Node]:
    if outcome.busted:
        return None
    changed = outcome.changed if outcome.changed >= 0 else node.changed
    if not deplete:
        # 有放回近似下同一张牌可能被反复抽到，上限/额外点数/软 A 张数都会无界累积；
        # 保留首次上限变化，其余增量丢弃，A 张数封顶（标准牌库只有 4 张 A）
        return Node(
            node.mask,
            node.unknown_left,
            outcome.points,
            min(outcome.soft_aces, MAX_SOFT_ACES),
            outcome.limit if not node.limit_used else node.limit,
            node.extra,
            outcome.guard_used,
            outcome.limit_used,
            node.limit_triggers,
            0,
            outcome.prev_suit,
            outcome.prev_face,
            node.changed,
            node.temps,
            node.hand_temps,
            outcome.recent,
            outcome.bonus_points,
        )
    temps = node.temps
    hand_temps = node.hand_temps
    if temp_kind is not None:
        temps -= 1 << (4 * temp_kind)
        if record_hand_temps:
            hand_temps += 1 << (4 * temp_kind)
    if outcome.temp_added >= 0:
        temps += 1 << (4 * outcome.temp_added)
    if index is None:
        return Node(
            node.mask,
            node.unknown_left - (1 if unknown else 0),
            outcome.points,
            outcome.soft_aces,
            outcome.limit,
            outcome.extra,
            outcome.guard_used,
            outcome.limit_used,
            outcome.limit_triggers,
            0,
            outcome.prev_suit,
            outcome.prev_face,
            changed,
            temps,
            hand_temps,
            outcome.recent,
            outcome.bonus_points,
        )
    return Node(
        node.mask | 1 << index,
        node.unknown_left,
        outcome.points,
        outcome.soft_aces,
        outcome.limit,
        outcome.extra,
        outcome.guard_used,
        outcome.limit_used,
        outcome.limit_triggers,
        0,
        outcome.prev_suit,
        outcome.prev_face,
        changed,
        temps,
        hand_temps,
        outcome.recent,
        outcome.bonus_points,
    )


def _expand_outcome(
    player: PlayerState,
    node: Node,
    outcome: Outcome,
    probability: float,
    known_left: Sequence[int],
    drawn_index: Optional[int],
    deplete: bool,
) -> list[tuple[float, Outcome]]:
    """抽牌结果的随机分支（只用于精确模式）：

    - 7的挽歌：把牌库中随机 1 张牌的点数变为 7（按剩余牌的牌型分支，重复牌合并）；
    - 一即为三：向牌库洗入 1 张点数为 3 的临时牌。模型树里按"无附术"的 3 点牌近似：
      精确地做随机附术会让状态无界——王国 临时牌每次让点数与上限同步 +3（可无限续抽），
      回溯 临时牌弃牌后点数不变还能再洗入回溯（成环）；模拟器里仍按规则随机附术。
    """
    branches = [(probability, outcome)]
    if not deplete or outcome.busted:
        return branches
    if outcome.elegy:
        remaining = [i for i in known_left if i != drawn_index]
        if remaining:
            kinds: dict[Card, list] = {}
            for i in remaining:
                entry = kinds.setdefault(player.known_deck[i], [0, i])
                entry[0] += 1
            expanded: list[tuple[float, Outcome]] = []
            for count, rep in kinds.values():
                for probability_i, outcome_i in branches:
                    expanded.append(
                        (
                            probability_i * count / len(remaining),
                            outcome_i._replace(changed=rep),
                        )
                    )
            branches = expanded
    if outcome.add_temp:
        branches = [
            (probability_i, outcome_i._replace(temp_added=PLAIN_TEMP))
            for probability_i, outcome_i in branches
        ]
    return branches


def _draw_branches(
    player: PlayerState,
    node: Node,
    model: LatentModel,
    view: RoundView,
    card: Card,
    known_left: Sequence[int],
    index: Optional[int],
    temp_kind: Optional[int],
    record_hand_temps: bool = True,
) -> list[tuple[float, Optional[Node]]]:
    """抽到 card 时的全部分支 [(分支概率, 子节点)]；概率条件于抽到这张牌（和为 1）。"""
    branches: list[tuple[float, Optional[Node]]] = []
    for probability, outcome in model.on_draw(node, card, player, view):
        for branch_probability, expanded in _expand_outcome(
            player, node, outcome, probability, known_left, index, True
        ):
            branches.append(
                (
                    branch_probability,
                    _advance(
                        node,
                        expanded,
                        index,
                        True,
                        temp_kind=temp_kind,
                        record_hand_temps=record_hand_temps,
                    ),
                )
            )
    return branches


def _choose_of_three(
    player: PlayerState,
    node: Node,
    model: LatentModel,
    view: RoundView,
    kinds: list[tuple[Card, list[tuple[float, Optional[Node]]], float]],
    total: int,
) -> list[tuple[float, Optional[Node]]]:
    """入伍检查：查看 3 张牌并选 1 张。

    精确枚举 3 张牌的多重集（C(N,3) 个），每个多重集里选"抽到后结算分"最高的牌
    （爆牌计 -1000；并列时取牌面序最小者，与 C# 端一致）。这是静态准则近似：
    完整最优还要看抽到之后的续抽价值，这里用立即可得的结算分代表。
    """
    priorities = []
    for card, branches, weight in kinds:
        score_sum = 0.0
        prob_sum = 0.0
        for probability, child in branches:
            prob_sum += probability
            score_sum += probability * (
                -1000.0 if child is None else float(model.on_settle(child, player, view))
            )
        priorities.append(score_sum / prob_sum if prob_sum > 0 else -1e9)
    n = len(kinds)
    counts = [int(weight) for _, _, weight in kinds]
    keys = [card_key(card) for card, _, _ in kinds]
    chosen_prob = [0.0] * n
    denominator = total * (total - 1) * (total - 2) / 6.0
    for i in range(n):
        for j in range(i, n):
            for k in range(j, n):
                ways = 1.0
                for t in {i, j, k}:
                    multiplicity = (i == t) + (j == t) + (k == t)
                    ways *= math.comb(counts[t], multiplicity)
                if ways == 0:
                    continue
                best = i
                for t in (j, k):
                    if priorities[t] > priorities[best] or (
                        priorities[t] == priorities[best] and keys[t] < keys[best]
                    ):
                        best = t
                chosen_prob[best] += ways / denominator
    children: list[tuple[float, Optional[Node]]] = []
    for idx, (_, branches, _) in enumerate(kinds):
        if chosen_prob[idx] <= 0.0:
            continue
        for probability, child in branches:
            children.append((chosen_prob[idx] * probability, child))
    return children


def draw_children(
    player: PlayerState,
    node: Node,
    model: LatentModel,
    view: RoundView,
    deplete: bool = True,
) -> list[tuple[float, Optional[Node]]]:
    """抽一张牌：返回 [(概率, 下一节点)]，爆牌时下一节点为 None。

    deplete=False 时按有放回抽样近似，不记录抽走了哪些牌，用于超大牌库：
    此时不做 7的挽歌/一即为三 的分支，也不建模 入伍检查 的 3 选 1。
    """
    known_left = [i for i in range(len(player.known_deck)) if not node.mask >> i & 1]
    temp_total = sum(temp_count(node.temps, kind) for kind in range(len(TEMP_ENCHANTS)))
    total = len(known_left) + temp_total + node.unknown_left
    if total == 0:
        return []
    effects = model.effects_of(player) if hasattr(model, "effects_of") else ()
    record_hand = tracks_hand_temps(effects)
    # 每个牌种：(代表牌, 抽到该牌种的全部分支 [(条件概率, 子节点)], 该牌种在剩余牌库里的张数)
    kinds: list[tuple[Card, list[tuple[float, Optional[Node]]], float]] = []
    if deplete:
        for index in known_left:
            card = (
                to_7(player.known_deck[index])
                if index == node.changed
                else player.known_deck[index]
            )
            kinds.append(
                (card, _draw_branches(player, node, model, view, card, known_left, index, None), 1.0)
            )
        for kind in range(len(TEMP_ENCHANTS)):
            count = temp_count(node.temps, kind)
            if count:
                card = temp_card(kind)
                kinds.append(
                    (
                        card,
                        _draw_branches(
                            player, node, model, view, card, known_left, None, kind, record_hand
                        ),
                        float(count),
                    )
                )
    else:
        grouped: dict[str, list[int]] = {}
        for index in known_left:
            grouped.setdefault(player.known_deck[index].rank, []).append(index)
        for indices in grouped.values():
            card = player.known_deck[indices[0]]
            if card.enchant:
                # 有放回近似下同一张牌可能被反复抽到，一次性附术会无限叠加，故按普通牌处理
                card = replace(card, enchant="")
            branches = [
                (probability, _advance(node, outcome, indices[0], False))
                for probability, outcome in model.on_draw(node, card, player, view)
            ]
            kinds.append((card, branches, float(len(indices))))
    pick_of_3 = getattr(model, "pick_of_3", None)
    if deplete and node.unknown_left == 0 and total >= 12 and pick_of_3 is not None and pick_of_3(player):
        return _choose_of_three(player, node, model, view, kinds, total)
    children: list[tuple[float, Optional[Node]]] = []
    for _, branches, weight in kinds:
        for probability, child in branches:
            children.append((probability * weight / total, child))
    if node.unknown_left:
        share = node.unknown_left / total
        for rank, rank_probability in model.unknown_rank_probs(player).items():
            card = Card(rank, UNKNOWN_SUIT)
            for probability, outcome in model.on_draw(node, card, player, view):
                children.append(
                    (
                        share * rank_probability * probability,
                        _advance(node, outcome, None, deplete, unknown=True),
                    )
                )
    return children


def settle_score(node: Node, player: PlayerState, model: LatentModel, view: RoundView) -> float:
    """该节点的结算分，由模型给出（祝福可能改写点数或追加加成）。"""
    return model.on_settle(node, player, view)


class Utility(NamedTuple):
    """名次效用：并列时按所占名次区间取平均，爆牌的对手不占名次。"""

    first: float
    second: float
    third: float
    fourth: float
    bust: float

    def of_rank(self, rank: int) -> float:
        return (self.first, self.second, self.third, self.fourth)[min(rank, 4) - 1]

    def tied(self, rank: int, size: int) -> float:
        return sum(self.of_rank(item) for item in range(rank, rank + size)) / size


WIN_SHARE = Utility(1.0, 0.0, 0.0, 0.0, 0.0)


def rank_utility(radish_loss: float = 1.0, radish_shadow: float = 0.0) -> Utility:
    """按规则结算表的名次效用：以金块为单位、以第 3/4 名为零点。

    第 1 名多 2 金块且不扣萝卜点，第 2 名多 1 金块，爆牌落入"未列名次"少 1 金块；
    radish_shadow 是每点萝卜点折算成的金块数。
    """
    return Utility(2.0 + radish_shadow * radish_loss, 1.0, 0.0, 0.0, -1.0)


RANK_UTILITY = rank_utility()


def expected_utility(
    score: float, others: Sequence[dict[Optional[int], float]], utility: Utility
) -> float:
    """以 score 收手时的期望名次效用。

    对手按"高于 / 持平 / 低于"分类枚举；爆牌的对手不占名次。
    """
    if not others:
        return utility.of_rank(1)
    # 求和顺序与 C# 的 UtilityCurve.Expected 对齐：above 按分数降序累加、
    # 组合按 code 从最低位到最高位解码，保证两端的浮点结果一致。
    above = []
    for dist in others:
        running = 0.0
        for value, prob in sorted(
            ((value, prob) for value, prob in dist.items() if value is not None),
            key=lambda item: -item[0],
        ):
            if value <= score:
                break
            running += prob
        above.append(running)
    equal = [dist.get(score, 0.0) for dist in others]
    below = [1.0 - above[index] - equal[index] for index in range(len(others))]
    total = 0.0
    length = len(others)
    combos = 3 ** length
    for code in range(combos):
        probability = 1.0
        above_count = 0
        equal_count = 0
        rest = code
        for index in range(length):
            kind = rest % 3
            rest //= 3
            if kind == 0:
                probability *= above[index]
                above_count += 1
            elif kind == 1:
                probability *= equal[index]
                equal_count += 1
            else:
                probability *= below[index]
        total += probability * utility.tied(1 + above_count, 1 + equal_count)
    return total


def _utility_lookup(
    others: Sequence[dict[Optional[int], float]], utility: Utility
) -> Callable[[float], float]:
    """按结算分缓存名次效用，搜索树上大量节点共用同一批对手分布。"""
    cache: dict[float, float] = {}

    def lookup(score: float) -> float:
        if score not in cache:
            cache[score] = expected_utility(score, others, utility)
        return cache[score]

    return lookup


@dataclass
class Policy:
    """节点 -> 抽牌概率；缺失节点按停牌处理。"""

    table: dict[Node, float]

    def draw_prob(self, node: Node) -> float:
        return self.table.get(node, 0.0)


@dataclass
class TreeNode:
    children: list[tuple[float, Optional[Node]]]
    score: int


@dataclass
class Tree:
    root: Node
    nodes: dict[Node, TreeNode]
    deplete: bool


def _prune_back_edges(nodes: dict[Node, TreeNode], root: Node) -> None:
    """去掉回边，让搜索树保持无环。

    有放回近似下牌不会被消耗，爆牌保护类效果（命结把点数改成超出上限的部分、7的挽歌把点数
    设回 21）可能让状态回到树上已有的节点形成环；而分布传播与反向归纳都按无环图递归。
    回边丢弃后把该节点剩余分支的概率重新归一化。
    """
    color: dict[Node, int] = {root: 1}
    back: list[tuple[Node, int]] = []
    stack = [(root, iter(enumerate(nodes[root].children)))]
    while stack:
        node, children = stack[-1]
        advanced = False
        for index, (_, child) in children:
            if child is None:
                continue
            state = color.get(child, 0)
            if state == 1:
                back.append((node, index))
                continue
            if state == 0:
                color[child] = 1
                stack.append((child, iter(enumerate(nodes[child].children))))
                advanced = True
                break
        if not advanced:
            color[node] = 2
            stack.pop()
    if not back:
        return
    dropped: dict[Node, set[int]] = {}
    for node, index in back:
        dropped.setdefault(node, set()).add(index)
    for node, indices in dropped.items():
        info = nodes[node]
        kept = [item for index, item in enumerate(info.children) if index not in indices]
        total = sum(probability for probability, _ in kept)
        info.children = (
            [(probability / total, child) for probability, child in kept] if total else []
        )


def build_tree(
    player: PlayerState,
    model: LatentModel,
    view: RoundView,
    deplete: bool = True,
    max_edges: int = MAX_TREE_EDGES,
) -> Tree:
    """展开该玩家在当前公开信念下的全部可达节点，迭代中反复复用。

    精确模式超出边数预算时退回有放回抽样，避免超大牌库撑爆内存。
    """
    effects = model.effects_of(player) if hasattr(model, "effects_of") else ()
    if deplete and hand_limit_of(effects):
        if player.deck_count > HAND_LIMIT_EXACT_DECK_SIZE:
            deplete = False
        else:
            max_edges = min(max_edges, HAND_LIMIT_MAX_EDGES)
    root = root_node(player, effects)
    nodes: dict[Node, TreeNode] = {}
    stack = [root]
    edges = 0
    while stack:
        node = stack.pop()
        if node in nodes:
            continue
        if edges >= max_edges:
            if not deplete:
                dims = {
                    name: len({getattr(node, name) for node in nodes})
                    for name in ("mask", "unknown_left", "points", "soft_aces", "limit", "extra")
                }
                raise RuntimeError(
                    f"玩家 {player.pid} 的搜索树超出 {max_edges} 边预算，各维度取值数 {dims}"
                )
            return build_tree(player, model, view, deplete=False, max_edges=MAX_TREE_EDGES)
        children = draw_children(player, node, model, view, deplete)
        edges += len(children)
        nodes[node] = TreeNode(children, settle_score(node, player, model, view))
        for _, child in children:
            if child is not None and child not in nodes:
                stack.append(child)
    # 回溯附术牌 + 一即为三 等组合可能让精确模式也出现环（抽到回溯牌弃掉、点数不变），
    # 去回边后重新归一化：对"重复抽到等价于再来一次"的自环来说这与解无穷级数等价。
    _prune_back_edges(nodes, root)
    return Tree(root, nodes, deplete)


def threshold_policy(
    player: PlayerState, tree: Tree, stand_at: Optional[int] = None
) -> Policy:
    if player.status != STATUS_ACTIVE:
        return Policy({})
    threshold = player.limit - 4 if stand_at is None else stand_at
    return Policy({node: (1.0 if node.points < threshold else 0.0) for node in tree.nodes})


def final_distribution(player: PlayerState, tree: Tree, policy: Policy) -> dict[Optional[int], float]:
    """该玩家最终结算分的分布，None 表示爆牌。"""
    if player.status == STATUS_BUST:
        return {None: 1.0}
    if player.status == STATUS_STAND:
        return {tree.nodes[tree.root].score: 1.0}

    memo: dict[Node, dict[Optional[int], float]] = {}

    def distribute(node: Node) -> dict[Optional[int], float]:
        if node in memo:
            return memo[node]
        info = tree.nodes[node]
        result: dict[Optional[int], float] = {}
        draw_probability = policy.draw_prob(node) if info.children else 0.0
        if draw_probability < 1.0:
            result[info.score] = result.get(info.score, 0.0) + (1.0 - draw_probability)
        if draw_probability > 0.0:
            for probability, child in info.children:
                sub = {None: 1.0} if child is None else distribute(child)
                for score, prob in sub.items():
                    result[score] = result.get(score, 0.0) + draw_probability * probability * prob
        memo[node] = result
        return result

    return distribute(tree.root)


@dataclass
class BestResponse:
    policy: Policy
    values: dict[Node, float]


def best_response(
    player: PlayerState,
    tree: Tree,
    others: Sequence[dict[Optional[int], float]],
    utility: Utility = WIN_SHARE,
) -> BestResponse:
    """对手最终分布固定时，该玩家在当前信念下的精确最优策略。"""
    lookup = _utility_lookup(others, utility)
    if player.status != STATUS_ACTIVE:
        value = (
            utility.bust
            if player.status == STATUS_BUST
            else lookup(tree.nodes[tree.root].score)
        )
        return BestResponse(Policy({}), {tree.root: value})

    memo: dict[Node, tuple[float, float]] = {}

    def search(node: Node) -> tuple[float, float]:
        if node in memo:
            return memo[node]
        info = tree.nodes[node]
        stand_value = lookup(info.score)
        draw_value = 0.0
        for probability, child in info.children:
            draw_value += probability * (utility.bust if child is None else search(child)[0])
        if not info.children:
            result = (stand_value, 0.0)
        elif draw_value > stand_value:
            result = (draw_value, 1.0)
        else:
            result = (stand_value, 0.0)
        memo[node] = result
        return result

    search(tree.root)
    return BestResponse(
        Policy({node: choice for node, (_, choice) in memo.items()}),
        {node: value for node, (value, _) in memo.items()},
    )


def policy_value(
    player: PlayerState,
    tree: Tree,
    policy: Policy,
    others: Sequence[dict[Optional[int], float]],
    force_root_draw: Optional[float] = None,
    utility: Utility = WIN_SHARE,
) -> float:
    """按给定策略行动时的期望名次效用，可强制根节点的动作。"""
    memo: dict[tuple[Node, Optional[float]], float] = {}
    lookup = _utility_lookup(others, utility)

    def evaluate(node: Node, forced: Optional[float]) -> float:
        key = (node, forced)
        if key in memo:
            return memo[key]
        info = tree.nodes[node]
        stand_value = lookup(info.score)
        if not info.children:
            value = stand_value
        else:
            draw_value = sum(
                probability * (utility.bust if child is None else evaluate(child, None))
                for probability, child in info.children
            )
            draw_probability = policy.draw_prob(node) if forced is None else forced
            value = draw_probability * draw_value + (1 - draw_probability) * stand_value
        memo[key] = value
        return value

    return evaluate(tree.root, force_root_draw)


def mix_distributions(
    left: dict[Optional[int], float], right: dict[Optional[int], float], weight: float
) -> dict[Optional[int], float]:
    keys = set(left) | set(right)
    return {
        key: (1 - weight) * left.get(key, 0.0) + weight * right.get(key, 0.0) for key in keys
    }


def distribution_distance(
    left: dict[Optional[int], float], right: dict[Optional[int], float]
) -> float:
    keys = set(left) | set(right)
    return max((abs(left.get(key, 0.0) - right.get(key, 0.0)) for key in keys), default=0.0)


def average_distributions(
    distributions: Sequence[dict[Optional[int], float]]
) -> dict[Optional[int], float]:
    result: dict[Optional[int], float] = {}
    for dist in distributions:
        for key, prob in dist.items():
            result[key] = result.get(key, 0.0) + prob / len(distributions)
    return result


@dataclass
class Solution:
    """均衡解；trees 只含未爆牌的玩家（爆牌者不需要搜索树）。"""

    policies: dict[int, Policy]
    distributions: dict[int, dict[Optional[int], float]]
    trees: dict[int, Tree]
    iterations: int
    converged: bool


def solve(
    view: Sequence[PlayerState],
    model: Optional[LatentModel] = None,
    iterations: int = 60,
    damping: float = 0.6,
    tolerance: float = 1e-6,
    init_stand_at: Optional[int] = None,
    exact_deck_size: int = EXACT_DECK_SIZE,
    initial: Optional[dict[int, dict[Optional[int], float]]] = None,
    utilities: Optional[Mapping[int, Utility]] = None,
    tree_cache: Optional[dict[int, tuple[PlayerState, Tree]]] = None,
    patience: int = 2,
) -> Solution:
    """对"每个玩家最终结算分分布"做阻尼不动点迭代，再给出各自的最优响应。

    initial 给出时作为迭代起点（热启动），否则用阈值策略初始化。
    utilities 按玩家给名次效用（缺省全部用 WIN_SHARE，即单轮胜率）。
    tree_cache 按玩家记住"上次建树时的状态 + 那棵树"，状态没变就直接复用。
    patience 轮内所有玩家的根动作都不再变化就提前停止。
    """
    model = model or VisibleOnlyModel()
    view = tuple(view)
    utilities = {
        player.pid: (utilities or {}).get(player.pid, WIN_SHARE) for player in view
    }
    trees: dict[int, Tree] = {}
    for player in view:
        if player.status == STATUS_BUST:
            continue
        cached = (tree_cache or {}).get(player.pid)
        if cached is not None and cached[0] == player:
            trees[player.pid] = cached[1]
            continue
        tree = build_tree(player, model, view, deplete=player.deck_count <= exact_deck_size)
        if tree_cache is not None:
            tree_cache[player.pid] = (player, tree)
        trees[player.pid] = tree

    distributions: dict[int, dict[Optional[int], float]] = {}
    for player in view:
        if initial is not None and player.pid in initial:
            distributions[player.pid] = dict(initial[player.pid])
        elif player.status == STATUS_BUST:
            distributions[player.pid] = {None: 1.0}
        else:
            tree = trees[player.pid]
            distributions[player.pid] = final_distribution(
                player, tree, threshold_policy(player, tree, init_stand_at)
            )

    history = [distributions]
    converged = False
    early = False
    iteration = 0
    previous: dict[int, float] = {}
    stable = 0
    for iteration in range(1, iterations + 1):
        updated: dict[int, dict[Optional[int], float]] = {}
        actions: dict[int, float] = {}
        for player in view:
            if player.status == STATUS_BUST:
                updated[player.pid] = distributions[player.pid]
                continue
            others = [distributions[q.pid] for q in view if q.pid != player.pid]
            tree = trees[player.pid]
            response = best_response(player, tree, others, utilities[player.pid])
            actions[player.pid] = response.policy.draw_prob(tree.root)
            induced = final_distribution(player, tree, response.policy)
            updated[player.pid] = mix_distributions(distributions[player.pid], induced, damping)
        delta = max(
            distribution_distance(distributions[p.pid], updated[p.pid]) for p in view
        )
        distributions = updated
        history.append(distributions)
        if delta < tolerance:
            converged = True
            break
        if actions == previous:
            stable += 1
            if stable >= patience:
                early = True
                break
        else:
            stable = 0
        previous = actions
    if not converged and not early:
        tail = history[len(history) // 2 :]
        distributions = {
            p.pid: average_distributions([step[p.pid] for step in tail]) for p in view
        }
    policies: dict[int, Policy] = {}
    for player in view:
        if player.status == STATUS_BUST:
            policies[player.pid] = Policy({})
            continue
        policies[player.pid] = best_response(
            player,
            trees[player.pid],
            [distributions[q.pid] for q in view if q.pid != player.pid],
            utilities[player.pid],
        ).policy
    return Solution(policies, distributions, trees, iteration, converged)


@dataclass
class Decision:
    action: str
    value_if_stand: float
    value_if_draw: float
    value: float
    draw_prob: float


def conditional_value(
    view: Sequence[PlayerState],
    pid: int,
    solution: Solution,
    forced_root: float,
    utilities: Optional[Mapping[int, Utility]] = None,
    iterations: int = 6,
    damping: float = 0.6,
    tolerance: float = 1e-6,
) -> float:
    """强制根节点动作后，对手针对这个动作重新求最优响应时，我的期望效用（条件重解）。

    常规求解里"停"与"抽"共用同一组对手分布，等于假设对手不会因我的选择而改变打法；
    这里把我的最终分布钉在"根动作强制为 forced_root、其余按最优响应"上，再让对手对它迭代。
    """
    view = tuple(view)
    me = next(player for player in view if player.pid == pid)
    tree = solution.trees[pid]
    utility = (utilities or {}).get(pid, WIN_SHARE)
    distributions = dict(solution.distributions)
    for _ in range(iterations):
        my_others = [distributions[player.pid] for player in view if player.pid != pid]
        response = best_response(me, tree, my_others, utility)
        policy = Policy(dict(response.policy.table))
        policy.table[tree.root] = forced_root
        my_distribution = final_distribution(me, tree, policy)
        updated: dict[int, dict[Optional[int], float]] = {}
        for player in view:
            if player.pid == pid or player.status == STATUS_BUST:
                updated[player.pid] = distributions[player.pid]
                continue
            player_utility = (utilities or {}).get(player.pid, WIN_SHARE)
            others = [
                my_distribution if other.pid == pid else distributions[other.pid]
                for other in view
                if other.pid != player.pid
            ]
            player_response = best_response(
                player, solution.trees[player.pid], others, player_utility
            )
            updated[player.pid] = mix_distributions(
                distributions[player.pid],
                final_distribution(player, solution.trees[player.pid], player_response.policy),
                damping,
            )
        delta = max(
            distribution_distance(distributions[p.pid], updated[p.pid]) for p in view
        )
        distributions = updated
        if delta < tolerance:
            break
    final_others = [distributions[player.pid] for player in view if player.pid != pid]
    final_response = best_response(me, tree, final_others, utility)
    return policy_value(me, tree, final_response.policy, final_others, forced_root, utility)


def recommend_from_solution(
    view: Sequence[PlayerState],
    pid: int,
    solution: Solution,
    utilities: Optional[Mapping[int, Utility]] = None,
) -> Decision:
    """在已算好的均衡解上做条件重解，给出"停/抽"各自的值。"""
    tree = solution.trees[pid]
    stand_value = conditional_value(view, pid, solution, 0.0, utilities)
    draw_value = conditional_value(view, pid, solution, 1.0, utilities)
    action = "draw" if draw_value > stand_value else "stand"
    return Decision(
        action=action,
        value_if_stand=stand_value,
        value_if_draw=draw_value,
        value=max(stand_value, draw_value),
        draw_prob=solution.policies[pid].draw_prob(tree.root),
    )


def recommend(
    view: Sequence[PlayerState],
    pid: int,
    model: Optional[LatentModel] = None,
    iterations: int = 60,
    damping: float = 0.6,
    tolerance: float = 1e-6,
    init_stand_at: Optional[int] = None,
    exact_deck_size: int = EXACT_DECK_SIZE,
    utilities: Optional[Mapping[int, Utility]] = None,
    tree_cache: Optional[dict[int, tuple[PlayerState, Tree]]] = None,
    patience: int = 2,
) -> Decision:
    model = model or VisibleOnlyModel()
    view = tuple(view)
    me = next(player for player in view if player.pid == pid)
    if me.status != STATUS_ACTIVE:
        raise ValueError(f"玩家 {pid} 已停牌或爆牌，无需决策")
    solution = solve(
        view,
        model,
        iterations,
        damping,
        tolerance,
        init_stand_at,
        exact_deck_size,
        utilities=utilities,
        tree_cache=tree_cache,
        patience=patience,
    )
    return recommend_from_solution(view, pid, solution, utilities)


def _format_distribution(dist: dict[Optional[int], float], top: int = 5) -> str:
    items = sorted(dist.items(), key=lambda item: -item[1])[:top]
    parts = [f"{'爆牌' if score is None else score}点 {prob:.1%}" for score, prob in items]
    return "，".join(parts)


def _demo() -> None:
    import random

    rng = random.Random(20251216)
    deck = [Card(rank, suit) for rank in RANKS for suit in SUITS]
    rng.shuffle(deck)
    view = tuple(
        PlayerState.of(pid, known_deck=deck[pid * 10 : (pid + 1) * 10]) for pid in range(4)
    )

    print("== 轮初：四人初始牌库全公开，牌库未变动 ==")
    for player in view:
        print(f"玩家{player.pid} 牌库: {' '.join(str(card) for card in player.known_deck)}")

    solution = solve(view)
    print(
        f"\n迭代 {solution.iterations} 轮，"
        f"{'已收敛' if solution.converged else '未收敛，已改用后半程平均分布'}"
    )
    for player in view:
        print(
            f"玩家{player.pid} 预测结算分: "
            f"{_format_distribution(solution.distributions[player.pid])}"
        )

    decision = recommend(view, 0)
    print(
        f"\n玩家0 建议: {'抽牌' if decision.action == 'draw' else '停牌'}"
        f"（停牌效用 {decision.value_if_stand:.3f}，抽牌效用 {decision.value_if_draw:.3f}）"
    )

    print("\n== 轮中：对手牌库内容不可见，只知已明示手牌与剩余张数 ==")
    initial_one = parse_cards("黑桃K 梅花K 红桃3 方片7 黑桃9 梅花2 红桃A 方片4 黑桃5 梅花8")
    initial_three = parse_cards("红桃A 黑桃9 方片J 梅花5 红桃2 黑桃6 梅花10 方片3 红桃8 黑桃Q")
    hand_one = parse_cards("黑桃K 方片7")
    hand_three = parse_cards("红桃A 黑桃9")
    mid = (
        PlayerState.of(0, known_deck=parse_cards("红桃5 梅花9 方片A 黑桃2"), hand=parse_cards("红桃9 梅花7"), limit=24, extra=2),
        PlayerState.of(1, known_deck=remaining_known(initial_one, hand_one), deck_count=9, hand=hand_one, status=STATUS_STAND),
        PlayerState.of(2, deck_count=7, hand=parse_cards("黑桃J 红桃J 红桃4"), limit=22, status=STATUS_BUST),
        PlayerState.of(3, known_deck=remaining_known(initial_three, hand_three), deck_count=12, hand=hand_three, extra=1),
    )
    for player in mid:
        print(
            f"玩家{player.pid}: 点数 {player.points}，上限 {player.limit}，额外 {player.extra}，"
            f"状态 {player.status}，牌库 {player.deck_count} 张"
            f"（确知 {len(player.known_deck)}，未知 {player.unknown_count}）"
        )
    decision = recommend(mid, 0)
    print(
        f"玩家0 建议: {'抽牌' if decision.action == 'draw' else '停牌'}"
        f"（停牌效用 {decision.value_if_stand:.3f}，抽牌效用 {decision.value_if_draw:.3f}）"
    )

    print("\n== 牌库膨胀到几十张、含重复牌（不假设全场仍是一副牌）==")
    grown = parse_cards("红桃K 黑桃K 梅花K 方片K 红桃K 红桃Q 黑桃Q 梅花Q 方片Q 红桃Q")
    grown += parse_cards(
        " ".join(f"红桃{rank} 黑桃{rank}" for rank in ("2", "3", "4", "5", "6", "7", "8", "9", "10", "A"))
    ) * 2
    big = (
        PlayerState.of(0, known_deck=grown),
        PlayerState.of(1, deck_count=30),
        PlayerState.of(2, deck_count=80),
        PlayerState.of(3, known_deck=parse_cards("红桃5 梅花9"), deck_count=12),
    )
    solution = solve(big)
    for player in big:
        tree = solution.trees[player.pid]
        print(
            f"玩家{player.pid}: 牌库 {player.deck_count} 张（确知 {len(player.known_deck)}，"
            f"未知 {player.unknown_count}），{'精确抽样' if tree.deplete else '有放回近似'}，"
            f"{len(tree.nodes)} 个节点"
        )
    decision = recommend(big, 0)
    print(
        f"玩家0 建议: {'抽牌' if decision.action == 'draw' else '停牌'}"
        f"（停牌效用 {decision.value_if_stand:.3f}，抽牌效用 {decision.value_if_draw:.3f}）"
    )


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    _demo()
