"""全员可见的祝福与附术效果：按玩家已知祝福 + 牌面附术结算。

祝福按触发时机拆成字段：抽牌时（按牌面）、爆牌时、轮初、结算时、以及对牌库的操作。
未列出的行为表示该祝福不产生该类效果；经济类（金块、萝卜点）不在单轮模型范围内。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional, Sequence

from round_dp import (
    COLOR_SUIT,
    NONE_SUIT,
    RANKS,
    RANK_INDEX,
    TEMP_ENCHANTS,
    UNKNOWN_SUIT,
    Card,
    Node,
    Outcome,
    PlayerState,
    RoundView,
    hand_limit_of,
    has_rule,
    temp_card,
    temp_count,
    to_7,
)

ENCHANT_COLOR = "多彩"
ENCHANT_GOLD = "黄金"
ENCHANT_RECALL = "回溯"
ENCHANT_KINGDOM = "王国"
ENCHANTMENTS = (ENCHANT_COLOR, ENCHANT_GOLD, ENCHANT_RECALL, ENCHANT_KINGDOM)
SUIT_CODES = ("S", "H", "C", "D")
SUIT_INDEX = {suit: index for index, suit in enumerate(SUIT_CODES)}
MAX_REGULAR_BLESSINGS = 4


@dataclass(frozen=True)
class Effect:
    """一个祝福的完整刻画；未列出的行为表示该祝福不产生该类效果。"""

    name: str
    # —— 抽牌时（按牌面）——
    points: int = 0
    limit: int = 0
    extra: int = 0
    number_only: bool = False
    face_only: bool = False
    min_value: int = 0
    max_value: int = 0
    suits: tuple[str, ...] = ()
    dynamic_draw: tuple[str, ...] = ()
    limit_max_triggers: int = 0
    # —— 爆牌时（每轮限一次）——
    bust_guard: bool = False
    bust_guard_excess: bool = False
    bust_guard_if_le_24: bool = False
    bust_guard_if_excess_ge_9: int = 0
    bust_guard_to_7: bool = False
    bust_limit_bonus: int = 0
    # —— 轮初 ——
    base_limit: int = 0
    base_extra: int = 0
    limit_per_5_deck: int = 0
    extra_if_all_face: int = 0
    extra_if_all_same_suit: int = 0
    limit_per_2_suit: int = 0
    extra_per_2_suit: int = 0
    needs_suit_choice: bool = False
    # —— 结算 ——
    settle: int = 0
    settle_per_hand: int = 0
    settle_per_5_hand: int = 0
    settle_per_3_deck: int = 0
    settle_face_2plus: int = 0
    settle_hand_15: int = 0
    settle_exact_21_double: bool = False
    settle_jqk_66: bool = False
    settle_per_suit: int = 0
    settle_all_same_suit: int = 0
    settle_ops: tuple[str, ...] = ()
    # —— 牌库操作 ——
    acquire_ops: tuple[str, ...] = ()
    shop_ops: tuple[str, ...] = ()
    round_start_ops: tuple[str, ...] = ()
    draw_ops: tuple[str, ...] = ()
    # —— 其他 ——
    additional: bool = False
    hand_limit: int = 0
    draw_pick_of_3: bool = False
    duplicate_gained: bool = False
    gain_limit_chance: float = 0.0
    gain_suit_limit: bool = False
    shop_limit: int = 0
    purchase_extra_chance: float = 0.0

    def applies(self, card: Card) -> bool:
        if self.number_only and not card.is_number:
            return False
        if self.face_only and not card.is_face:
            return False
        if self.min_value and card.points < self.min_value:
            return False
        if self.max_value and card.points > self.max_value:
            return False
        if self.suits and card.enchant != ENCHANT_COLOR and card.suit not in self.suits:
            return False
        return True


NO_EFFECT = Effect("无")

CATALOG: tuple[Effect, ...] = (
    Effect("众魂", settle_ops=("enchant_hand",)),
    Effect("忌惮", base_limit=-5, limit=2, dynamic_draw=("all_limit",)),
    Effect("簇拥", base_extra=2, settle_per_5_hand=2),
    Effect("一即为三", dynamic_draw=("add_temp",)),
    Effect("双生子", dynamic_draw=("twin",)),
    Effect("末位之金", settle_hand_15=10),
    Effect("换血", dynamic_draw=("bleed",)),
    Effect(
        "食腐者",
        base_limit=2,
        acquire_ops=("add_10_enchanted",),
        shop_ops=("add_10_enchanted",),
    ),
    Effect("歌利亚", base_limit=5, points=10, number_only=True),
    Effect("不义之财"),
    Effect("玫瑰回应", base_limit=3, round_start_ops=("copy_max_number",)),
    Effect("虚张声势", base_limit=25, limit=-5),
    Effect("夺城", limit=4, number_only=True, min_value=8),
    Effect("复生", bust_limit_bonus=2),
    Effect("联姻", settle_face_2plus=3, settle_ops=("random_to_face",)),
    Effect("授勋", extra_if_all_face=1, acquire_ops=("delete_2_non_face",)),
    Effect("众王之礼", acquire_ops=("add_2_face_enchanted",)),
    Effect("暴君", bust_guard_if_excess_ge_9=10),
    Effect("传承", dynamic_draw=("consecutive_face",)),
    Effect("三位魔王", settle_jqk_66=True),
    Effect("列王", dynamic_draw=("hand_all_face",), limit_max_triggers=3),
    Effect("7的执着", settle_ops=("enchant_recall",), shop_ops=("set_7",)),
    Effect("7的赠物", settle_ops=("enchant_hand_7_gold",)),
    Effect("7的引力", acquire_ops=("value_shift",), shop_ops=("value_shift",)),
    Effect("7的解放", settle_exact_21_double=True),
    Effect("7的挽歌", bust_guard_if_le_24=True, bust_guard_to_7=True),
    Effect("7的膨胀", settle_ops=("all_7",)),
    Effect("扩军", duplicate_gained=True, acquire_ops=("add_recall_ace",)),
    Effect("新兵训练", base_limit=-4, gain_limit_chance=0.5),
    Effect("入伍检查", draw_pick_of_3=True),
    Effect("精英化", acquire_ops=("elite",)),
    Effect("兵源完备", limit_per_5_deck=2),
    Effect("消耗战", settle_per_3_deck=1),
    Effect(
        "“变彩”",
        base_limit=1,
        needs_suit_choice=True,
        shop_limit=1,
        acquire_ops=("suit_one",),
        shop_ops=("suit_one",),
    ),
    Effect("“汇聚”", needs_suit_choice=True, gain_suit_limit=True),
    Effect("“集群”", settle_all_same_suit=6),
    Effect("“壮大”", limit=1, needs_suit_choice=True),
    Effect("“同化”", extra_if_all_same_suit=8),
    Effect("“分支”", limit_per_2_suit=1, extra_per_2_suit=1, needs_suit_choice=True),
    Effect("“积累”", dynamic_draw=("consecutive_suit",)),
    Effect("花车游行", settle_per_suit=1, shop_ops=("enchant_color",)),
    Effect("绯色之形", limit=1, suits=("H", "D")),
    Effect("黑色幽默", limit=1, suits=("S", "C")),
    Effect("昭示赤诚", extra=1, suits=("H",), settle_ops=("suit3_color",)),
    Effect("昭示哀悼", extra=1, suits=("S",), settle_ops=("suit3_minus",)),
    Effect("昭示规则", extra=1, suits=("D",)),
    Effect("昭示奔放", extra=1, suits=("C",), settle_ops=("suit3_ace",)),
    Effect("容器扩张", base_limit=4),
    Effect("数值膨胀", base_extra=3),
    Effect("金块增殖"),
    Effect("永续支票", acquire_ops=("enchant_gold",), shop_ops=("enchant_gold",)),
    Effect("裁军", additional=True, hand_limit=3),
    Effect("命结", additional=True, base_limit=3, bust_guard_excess=True),
    Effect("消费主义", additional=True, purchase_extra_chance=0.5),
    Effect("孤注一掷", additional=True, base_limit=6, base_extra=6),
)
REGULAR_EFFECTS = tuple(effect for effect in CATALOG if not effect.additional)
ADDITIONAL_EFFECTS = tuple(effect for effect in CATALOG if effect.additional)
_BY_NAME = {effect.name: effect for effect in CATALOG}


def blessing(name: str) -> Effect:
    return _BY_NAME[name]


def draw_blessing(rng, owned: Sequence[Effect], additional: bool) -> Optional[Effect]:
    """抽一个尚未拥有的祝福；池子抽空时返回 None。"""
    pool = [
        effect
        for effect in (ADDITIONAL_EFFECTS if additional else REGULAR_EFFECTS)
        if effect not in owned
    ]
    return rng.choice(pool) if pool else None


def chosen_suit(effect: Effect, deck: Sequence[Card]) -> str:
    """需要选花色的祝福：取牌库里最多的花色。"""
    if not deck:
        return "S"
    counts = {suit: sum(1 for card in deck if card.suit == suit) for suit in SUIT_CODES}
    return max(counts, key=counts.get)


def in_suit(card: Card, suit: str) -> bool:
    """这张牌是否算作该花色：附术·多彩可以被视为任意花色。"""
    return card.suit == suit or card.enchant == ENCHANT_COLOR


def distinct_suits(cards: Sequence[Card]) -> int:
    """这些牌最多能凑出几种花色：多彩牌各自顶一个还没有的花色。"""
    printed = {card.suit for card in cards if card.enchant != ENCHANT_COLOR}
    colors = sum(1 for card in cards if card.enchant == ENCHANT_COLOR)
    return min(len(SUIT_CODES), len(printed) + colors)


def all_same_suit(cards: Sequence[Card]) -> bool:
    """这些牌是否全部可以视为同一花色（多彩牌可适配任意花色）。"""
    printed = {card.suit for card in cards if card.enchant != ENCHANT_COLOR}
    return len(printed) <= 1


def with_chosen_suit(effect: Effect, suit: str) -> Effect:
    """把祝福落到选定花色上，并把它带的"变一张牌的花色"操作改写成带花色的形式。"""
    def rewrite(ops: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(f"suit_one:{suit}" if op == "suit_one" else op for op in ops)

    return replace(
        effect,
        suits=(suit,),
        acquire_ops=rewrite(effect.acquire_ops),
        shop_ops=rewrite(effect.shop_ops),
    )


def resolve_suits(effects: Sequence[Effect], deck: Sequence[Card]) -> tuple[Effect, ...]:
    """把需要选花色的祝福落到具体花色上。"""
    resolved = []
    for effect in effects:
        if effect.needs_suit_choice:
            suit = effect.suits[0] if effect.suits else chosen_suit(effect, deck)
            resolved.append(with_chosen_suit(effect, suit))
        else:
            resolved.append(effect)
    return tuple(resolved)


def draw_table(effects: Sequence[Effect]) -> Optional[tuple[tuple[int, int, int], ...]]:
    """按 (点数, 花色) 预计算静态抽牌修正 (点数, 上限, 额外点数)；无静态效果时返回 None。

    末尾追加 13 项给附术·多彩牌（可视为任意花色）。
    """
    static = [effect for effect in effects if effect.points or effect.limit or effect.extra]
    if not static:
        return None
    table = []
    for rank in RANKS:
        for suit in SUIT_CODES:
            card = Card(rank, suit)
            table.append(
                (
                    sum(effect.points for effect in static if effect.applies(card)),
                    sum(effect.limit for effect in static if effect.applies(card)),
                    sum(effect.extra for effect in static if effect.applies(card)),
                )
            )
    for rank in RANKS:
        card = Card(rank, SUIT_CODES[0], ENCHANT_COLOR)
        table.append(
            (
                sum(effect.points for effect in static if effect.applies(card)),
                sum(effect.limit for effect in static if effect.applies(card)),
                sum(effect.extra for effect in static if effect.applies(card)),
            )
        )
    return tuple(table)


def drawn_card(card: Card, effects: Sequence[Effect], changed: bool = False) -> Card:
    """一张牌被抽到之后的永久牌面修正（与抽牌顺序无关的部分）。

    - 7的挽歌：被改过点数的那张牌按 7 点算；
    - 附术·王国 / 黄金：抽到后失去附术；
    - 换血：点数 ≥5 的数字牌点数 -1（永久，最低到 2）。
    """
    if changed:
        card = to_7(card)
    if card.enchant in (ENCHANT_KINGDOM, ENCHANT_GOLD):
        card = replace(card, enchant="")
    if has_rule(effects, "bleed") and card.is_number and card.points >= 5:
        card = replace(card, bonus=max(2, card.points - 1) - card.value)
    return card


def hand_of(player: PlayerState, node: Node, effects: Sequence[Effect] = ()) -> tuple[Card, ...]:
    """节点处的手牌（含抽牌时的永久修正）。裁军 时手牌就是最近 3 张的队列。"""
    if hand_limit_of(effects):
        return tuple(node.recent)
    drawn = tuple(
        drawn_card(card, effects, changed=(node.changed == index))
        for index, card in enumerate(player.known_deck)
        if node.mask >> index & 1
    )
    temps: list[Card] = []
    for kind in range(len(TEMP_ENCHANTS)):
        count = temp_count(node.hand_temps, kind)
        if count:
            temps.extend([drawn_card(temp_card(kind), effects)] * count)
    return player.hand + drawn + tuple(temps)


def deck_of(player: PlayerState, node: Node) -> tuple[Card, ...]:
    """节点处仍在牌库里的牌（含被 7的挽歌 改过点数的牌与 一即为三 洗入的临时牌）。"""
    cards = [
        to_7(card) if node.changed == index else card
        for index, card in enumerate(player.known_deck)
        if not node.mask >> index & 1
    ]
    for kind in range(len(TEMP_ENCHANTS)):
        count = temp_count(node.temps, kind)
        if count:
            cards.extend([temp_card(kind)] * count)
    return tuple(cards)


def apply_draw(
    node: Node,
    card: Card,
    table: Optional[tuple],
    effects: Sequence[Effect],
    player: PlayerState,
    passive_limit: int = 0,
) -> Outcome:
    """一次抽牌的完整结算：祝福抽牌效果 + 牌面附术 + 爆牌处理。

    passive_limit 是其他玩家（仍活跃的）忌惮带来的每次抽牌上限 +2 的"同步抽牌"近似；
    模拟器里对手抽牌时会直接改所有人的上限，不传这个参数。
    """
    rules = {rule for effect in effects for rule in effect.dynamic_draw}
    hand_limit = hand_limit_of(effects)

    # 抽到后的牌面（永久）：王国/黄金失去附术；换血把点数 ≥5 的数字牌 -1（最低 2）
    after = card
    if after.enchant in (ENCHANT_KINGDOM, ENCHANT_GOLD):
        after = replace(after, enchant="")
    if "bleed" in rules and after.is_number and after.points >= 5:
        after = replace(after, bonus=max(2, after.points - 1) - after.value)

    # 静态抽牌表
    points_delta = limit_delta = extra_delta = 0
    if table is not None:
        if card.enchant == ENCHANT_COLOR:
            index = len(RANKS) * len(SUIT_CODES) + RANK_INDEX[card.rank]
            points_delta, limit_delta, extra_delta = table[index]
        elif card.suit in SUIT_INDEX:
            index = RANK_INDEX[card.rank] * len(SUIT_CODES) + SUIT_INDEX[card.suit]
            points_delta, limit_delta, extra_delta = table[index]
        else:
            # 无花色临时牌（非多彩）：逐条按牌面判断
            points_delta = sum(e.points for e in effects if e.applies(card))
            limit_delta = sum(e.limit for e in effects if e.applies(card))
            extra_delta = sum(e.extra for e in effects if e.applies(card))

    # 依赖手牌 / 上一张牌的动态效果
    hand = hand_of(player, node, effects)
    dyn_limit = dyn_extra = triggers = 0
    if "twin" in rules:
        if any(other.points == after.points for other in hand):
            dyn_extra += 1
        else:
            dyn_limit += 1
    cur_suit = COLOR_SUIT if card.enchant == ENCHANT_COLOR else SUIT_INDEX.get(card.suit, NONE_SUIT)
    if "consecutive_suit" in rules:
        # 积累：连续抽到相同花色的牌（多彩视为任意花色）
        if node.prev_suit != NONE_SUIT and (
            node.prev_suit == COLOR_SUIT or cur_suit == COLOR_SUIT or node.prev_suit == cur_suit
        ):
            dyn_extra += 1
    if "consecutive_face" in rules and card.is_face and node.prev_face:
        # 传承：连续抽到肖像牌；若它无附术，额外赋予这张牌附术·黄金
        dyn_extra += 3
        if card.enchant == "":
            after = replace(after, enchant=ENCHANT_GOLD)
    if "hand_all_face" in rules and all(other.is_face for other in hand + (after,)):
        # 实机对账：列王 的“手牌中只有肖像牌”看的是抽牌后的手牌（含刚抽到的 after）。
        cap = max(
            effect.limit_max_triggers
            for effect in effects
            if "hand_all_face" in effect.dynamic_draw
        )
        if cap == 0 or node.limit_triggers < cap:
            dyn_limit += 3
            triggers = 1

    limit = node.limit + limit_delta + dyn_limit + passive_limit
    extra = node.extra + extra_delta + dyn_extra
    # limit_used 只给有放回近似用：首次上限变化后不再跟踪后续增量，否则状态空间无界
    limit_used = node.limit_used or limit_delta + dyn_limit + passive_limit != 0
    limit_triggers = node.limit_triggers + triggers

    if hand_limit:
        # 裁军：手牌上限始终为 hand_limit 张，抽第 4 张时丢弃第 1 张；
        # 点数 = 当前手牌点数和 + 非手牌点数修正，按手牌实时重算（不含被丢弃的牌）
        recent = tuple(node.recent) + (after,)
        if len(recent) > hand_limit:
            recent = recent[-hand_limit:]
        bonus = node.bonus_points + points_delta
        total = sum(c.points for c in recent) + bonus
        aces = sum(1 for c in recent if c.rank == "A")
        while total > limit and aces > 0:
            total -= 10
            aces -= 1
    else:
        recent = ()
        bonus = 0
        total = node.points + after.points + points_delta
        aces = node.soft_aces + (1 if after.rank == "A" else 0)
        while total > limit and aces > 0:
            total -= 10
            aces -= 1

    if card.enchant == ENCHANT_KINGDOM:
        limit += 3
        while total > limit and aces > 0:
            total -= 10
            aces -= 1

    prev_suit = cur_suit if "consecutive_suit" in rules else node.prev_suit
    prev_face = card.is_face if "consecutive_face" in rules else node.prev_face

    busted = total > limit
    guard_used = node.guard_used
    elegy = False
    if busted and not guard_used:
        for effect in effects:
            if effect.bust_limit_bonus:
                limit += effect.bust_limit_bonus
            elif effect.bust_guard_if_excess_ge_9 and total - limit >= 9:
                limit += effect.bust_guard_if_excess_ge_9
            elif effect.bust_guard_if_le_24 and total <= 24:
                before = total
                total = 21
                if hand_limit:
                    bonus += total - before
                elegy = effect.bust_guard_to_7
            elif effect.bust_guard_excess:
                before = total
                total -= limit
                if hand_limit:
                    bonus += total - before
            elif effect.bust_guard:
                total = limit
            else:
                continue
            guard_used = True
            while total > limit and aces > 0:
                total -= 10
                aces -= 1
            busted = total > limit
            if not busted:
                break
    add_temp = "add_temp" in rules
    if busted and card.enchant == ENCHANT_RECALL:
        # 回溯：丢弃这张牌（不计入连续抽到，也不进手牌队列）
        return Outcome(
            node.points,
            node.soft_aces,
            limit,
            extra,
            False,
            guard_used,
            limit_used,
            limit_triggers,
            prev_suit=node.prev_suit,
            prev_face=node.prev_face,
            changed=node.changed,
            recent=node.recent,
            bonus_points=node.bonus_points,
            add_temp=add_temp,
            discarded=True,
            card=card,
        )
    return Outcome(
        total,
        aces,
        limit,
        extra,
        busted,
        guard_used,
        limit_used,
        limit_triggers,
        prev_suit=prev_suit,
        prev_face=prev_face,
        changed=node.changed,
        recent=recent,
        bonus_points=bonus,
        elegy=elegy and not busted,
        add_temp=add_temp and not busted,
        card=after,
    )


def round_start_modifiers(effects: Sequence[Effect], deck: Sequence[Card]) -> tuple[int, int]:
    """每轮开始时的 (上限, 额外点数)，含依赖牌库的祝福。"""
    limit = 21 + sum(effect.base_limit for effect in effects)
    extra = sum(effect.base_extra for effect in effects)
    for effect in effects:
        if effect.limit_per_5_deck:
            limit += effect.limit_per_5_deck * (len(deck) // 5)
        if effect.extra_if_all_face and deck and all(card.is_face for card in deck):
            extra += effect.extra_if_all_face * len(deck)
        if effect.extra_if_all_same_suit and deck and all_same_suit(deck):
            extra += effect.extra_if_all_same_suit
        if effect.limit_per_2_suit or effect.extra_per_2_suit:
            suit = effect.suits[0] if effect.suits else chosen_suit(effect, deck)
            count = sum(1 for card in deck if in_suit(card, suit))
            limit += effect.limit_per_2_suit * (count // 2)
            extra += effect.extra_per_2_suit * (count // 2)
    return limit, extra


def settle_score(node: Node, player: PlayerState, effects: Sequence[Effect]) -> float:
    """结算分：点数 + 额外点数 + 各祝福的结算加成（含依赖手牌/牌库的规则）。

    裁军 的实时点数已在 apply_draw 里按最近 3 张手牌重算，node.points 就是当前点数。
    """
    hand = hand_of(player, node, effects)
    deck = deck_of(player, node)
    points = float(node.points)
    extra = node.extra
    for effect in effects:
        extra += effect.settle
        if effect.settle_per_hand:
            extra += effect.settle_per_hand * len(hand)
        if effect.settle_per_5_hand:
            extra += effect.settle_per_5_hand * (len(hand) // 5)
        if effect.settle_per_3_deck:
            extra += effect.settle_per_3_deck * (len(deck) // 3)
        if effect.settle_face_2plus and sum(1 for card in hand if card.is_face) >= 2:
            extra += effect.settle_face_2plus
        if effect.settle_hand_15 and len(hand) >= 15:
            extra += effect.settle_hand_15
        if effect.settle_per_suit:
            extra += effect.settle_per_suit * distinct_suits(hand)
        if effect.settle_all_same_suit and hand and all_same_suit(hand):
            extra += effect.settle_all_same_suit
        if effect.settle_exact_21_double and node.points == 21:
            points *= 2
        if effect.settle_jqk_66 and sorted(card.rank for card in hand) == ["J", "K", "Q"]:
            points = 66
    return points + extra


def apply_ops(
    ops: Sequence[str],
    rng,
    deck: list[Card],
    hand: Sequence[Card] = (),
    others: Sequence[list[Card]] = (),
) -> None:
    """对牌库施加祝福带来的操作；hand 是本轮已抽出的牌（结算后已回收进牌库尾部）。"""
    for op in ops:
        if op == "add_10_enchanted":
            deck.append(Card("10", rng.choice(SUIT_CODES), rng.choice(ENCHANTMENTS)))
        elif op == "add_3_enchanted":
            deck.append(Card("3", rng.choice(SUIT_CODES), rng.choice(ENCHANTMENTS)))
        elif op == "add_2_face_enchanted":
            for _ in range(2):
                deck.append(
                    Card(
                        rng.choice(("J", "Q", "K")),
                        rng.choice(SUIT_CODES),
                        rng.choice(ENCHANTMENTS),
                    )
                )
        elif op == "add_recall_ace":
            deck.append(Card("A", rng.choice(SUIT_CODES), ENCHANT_RECALL))
        elif op == "add_1_color_ace":
            deck.append(Card("A", rng.choice(SUIT_CODES), ENCHANT_COLOR))
        elif op == "delete_2_non_face":
            for _ in range(2):
                candidates = [index for index, card in enumerate(deck) if not card.is_face]
                if candidates:
                    deck.pop(rng.choice(candidates))
        elif op == "elite":
            if len(deck) >= 12:
                for _ in range(3):
                    if len(deck) > 6:
                        deck.pop(rng.randrange(len(deck)))
                for _ in range(3):
                    deck.append(Card("A", rng.choice(SUIT_CODES), rng.choice(ENCHANTMENTS)))
        elif op == "enchant_gold" and deck:
            index = rng.randrange(len(deck))
            deck[index] = replace(deck[index], enchant=ENCHANT_GOLD)
        elif op == "enchant_color" and deck:
            index = rng.randrange(len(deck))
            deck[index] = replace(deck[index], enchant=ENCHANT_COLOR)
        elif op == "enchant_recall" and deck:
            # 7的执着：手牌中有 7 才给牌库随机 1 张附术·回溯
            if any(card.rank == "7" for card in hand):
                index = rng.randrange(len(deck))
                deck[index] = replace(deck[index], enchant=ENCHANT_RECALL)
        elif op == "set_7" and deck:
            index = rng.randrange(len(deck))
            deck[index] = to_7(deck[index])
        elif op == "random_to_face" and deck:
            # 联姻：只有手牌不足 2 张肖像牌时才把牌库里 1 张变成肖像牌
            if sum(1 for card in hand if card.is_face) < 2:
                index = rng.randrange(len(deck))
                deck[index] = replace(deck[index], rank=rng.choice(("J", "Q", "K")))
        elif op.startswith("suit_one:") and deck:
            # 变彩：变成获得时选定的那个花色
            index = rng.randrange(len(deck))
            deck[index] = replace(deck[index], suit=op.split(":")[1])
        elif op == "value_shift":
            # 实机对账：7的引力按当前点数 Points 判定（已含此前的点数修正）。
            deck[:] = [
                replace(card, bonus=card.bonus + (1 if card.points < 7 else -1))
                if card.is_number and card.points != 7
                else card
                for card in deck
            ]
        elif op == "copy_max_number":
            numbers = [card for card in deck if card.is_number]
            if numbers:
                best = max(numbers, key=lambda card: card.points)
                for other in others:
                    other.append(replace(best))
        elif op == "enchant_hand":
            start = max(0, len(deck) - len(hand))
            if len(hand) >= 4:
                for index in range(start, len(deck)):
                    deck[index] = replace(deck[index], enchant=rng.choice(ENCHANTMENTS))
        elif op == "enchant_hand_7_gold":
            start = max(0, len(deck) - len(hand))
            if sum(1 for card in hand if card.rank == "7") >= 2:
                for index in range(start, len(deck)):
                    if deck[index].rank == "7":
                        deck[index] = replace(deck[index], enchant=ENCHANT_GOLD)
        elif op == "all_7":
            if hand and all(card.rank == "7" for card in hand):
                for _ in range(2):
                    deck.append(Card("7", rng.choice(SUIT_CODES), rng.choice(ENCHANTMENTS)))
            else:
                deck[:] = [card for card in deck if card.rank == "7" or card not in hand]
        elif op == "suit3_color" and deck:
            if sum(1 for card in hand if in_suit(card, "H")) >= 3:
                index = rng.randrange(len(deck))
                deck[index] = replace(deck[index], enchant=ENCHANT_COLOR)
        elif op == "suit3_minus" and deck:
            if sum(1 for card in hand if in_suit(card, "S")) >= 3:
                numbers = [index for index, card in enumerate(deck) if card.is_number]
                for index in rng.sample(numbers, min(2, len(numbers))):
                    deck[index] = replace(deck[index], bonus=deck[index].bonus - 1)
        elif op == "suit3_ace":
            if sum(1 for card in hand if in_suit(card, "C")) >= 3:
                deck.append(Card("A", rng.choice(SUIT_CODES), ENCHANT_COLOR))


class KnownEffects:
    """全员可见时的模型：祝福按玩家效果表，附术按牌面。"""

    def __init__(
        self,
        effects: dict[int, Sequence[Effect]],
        decks: Optional[dict[int, Sequence[Card]]] = None,
    ) -> None:
        decks = decks or {}
        self.effects = {
            pid: resolve_suits(value, decks.get(pid, ())) for pid, value in effects.items()
        }
        self.tables = {pid: draw_table(value) for pid, value in self.effects.items()}

    def on_draw(
        self, node: Node, card: Card, player: PlayerState, view: RoundView
    ) -> list[tuple[float, Outcome]]:
        effects = self.effects.get(player.pid, ())
        # 忌惮（其他人持有的、仍活跃的）：按"同步抽牌"近似，我每次抽牌也让他们各 +2 上限
        passive = 0
        for pid, other_effects in self.effects.items():
            if pid == player.pid or not any("all_limit" in e.dynamic_draw for e in other_effects):
                continue
            other = next((state for state in view if state.pid == pid), None)
            if other is None or other.status == "active":
                passive += 2
        return [
            (
                1.0,
                apply_draw(
                    node, card, self.tables.get(player.pid), effects, player, passive_limit=passive
                ),
            )
        ]

    def on_settle(self, node: Node, player: PlayerState, view: RoundView) -> float:
        return settle_score(node, player, self.effects.get(player.pid, ()))

    def unknown_rank_probs(self, player: PlayerState) -> dict[str, float]:
        return {rank: 1 / len(RANKS) for rank in RANKS}

    def effects_of(self, player: PlayerState) -> Sequence[Effect]:
        return self.effects.get(player.pid, ())

    def pick_of_3(self, player: PlayerState) -> bool:
        return any(effect.draw_pick_of_3 for effect in self.effects.get(player.pid, ()))
