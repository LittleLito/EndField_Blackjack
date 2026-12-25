"""effects 的自检用例：python test_effects.py"""

import random
from dataclasses import replace

from baseline import raw_bust_probability
from effects import (
    CATALOG,
    ENCHANT_GOLD,
    ENCHANT_KINGDOM,
    ENCHANT_RECALL,
    REGULAR_EFFECTS,
    ADDITIONAL_EFFECTS,
    Effect,
    KnownEffects,
    apply_draw,
    apply_ops,
    blessing,
    draw_blessing,
    draw_table,
    drawn_card,
    hand_of,
    resolve_suits,
    round_start_modifiers,
    settle_score,
)
from round_dp import (
    STATUS_STAND,
    Card,
    Node,
    PlayerState,
    Policy,
    build_tree,
    draw_children,
    final_distribution,
    parse_card,
    parse_cards,
    root_node,
    temp_card,
    to_7,
)


def _next(node: Node, outcome) -> Node:
    """把 apply_draw 的结果接成下一节点（只用于单步连抽的测试）。"""
    return _node(
        points=outcome.points,
        soft_aces=outcome.soft_aces,
        limit=outcome.limit,
        extra=outcome.extra,
        guard_used=outcome.guard_used,
        limit_used=outcome.limit_used,
        limit_triggers=outcome.limit_triggers,
        prev_suit=outcome.prev_suit,
        prev_face=outcome.prev_face,
        changed=outcome.changed,
        recent=outcome.recent,
        bonus_points=outcome.bonus_points,
    )


def _node(**kwargs) -> Node:
    base = dict(mask=0, unknown_left=0, points=0, soft_aces=0, limit=21, extra=0)
    base.update(kwargs)
    return Node(**base)


def _state(**kwargs) -> PlayerState:
    base = dict(pid=0, known_deck=(), deck_count=0)
    base.update(kwargs)
    return PlayerState(**base)


def test_catalog_matches_rules():
    assert len(CATALOG) == 55
    assert len(ADDITIONAL_EFFECTS) == 4
    assert {effect.name for effect in ADDITIONAL_EFFECTS} == {"裁军", "命结", "消费主义", "孤注一掷"}


def test_kingdom_raises_limit_by_three():
    node = _node(points=18)
    outcome = apply_draw(node, parse_card("红桃5"), None, (), _state())
    assert outcome.busted
    saved = apply_draw(node, parse_card(f"红桃5/{ENCHANT_KINGDOM}"), None, (), _state())
    assert saved.limit == 24
    assert saved.points == 23
    assert not saved.busted


def test_recall_discards_only_when_it_would_bust():
    node = _node(points=18)
    state = _state()
    kept = apply_draw(node, parse_card(f"红桃2/{ENCHANT_RECALL}"), None, (), state)
    assert not kept.busted and kept.points == 20
    discarded = apply_draw(node, parse_card(f"红桃9/{ENCHANT_RECALL}"), None, (), state)
    assert discarded.points == 18 and not discarded.busted


def test_gold_and_color_do_not_touch_points():
    node = _node(points=10)
    plain = apply_draw(node, parse_card("红桃5"), None, (), _state())
    for enchant in (ENCHANT_GOLD, "多彩"):
        outcome = apply_draw(node, parse_card(f"红桃5/{enchant}"), None, (), _state())
        assert outcome.points == plain.points and outcome.limit == plain.limit


def test_blessing_draw_effects_apply():
    effects = (blessing("歌利亚"),)
    table = draw_table(effects)
    state = _state()
    number = apply_draw(_node(points=5), parse_card("红桃3"), table, effects, state)
    face = apply_draw(_node(points=5), parse_card("红桃K"), table, effects, state)
    assert number.points == 18
    assert face.points == 15


def test_limit_effects_trigger_on_every_draw():
    effects = (blessing("虚张声势"),)
    table = draw_table(effects)
    state = _state()
    first = apply_draw(_node(limit=46), parse_card("红桃2"), table, effects, state)
    second = apply_draw(
        _node(points=first.points, limit=first.limit), parse_card("红桃3"), table, effects, state
    )
    assert (first.limit, second.limit) == (41, 36)


def test_seize_city_raises_limit_each_time():
    effects = (blessing("夺城"),)
    table = draw_table(effects)
    state = _state()
    first = apply_draw(_node(), parse_card("红桃8"), table, effects, state)
    second = apply_draw(
        _node(points=first.points, limit=first.limit), parse_card("黑桃9"), table, effects, state
    )
    assert (first.limit, second.limit) == (25, 29)


def test_king_of_kings_caps_at_three_triggers():
    effects = (blessing("列王"),)
    table = draw_table(effects)
    state = _state(hand=parse_cards("黑桃J"))
    node = _node(limit=60)
    limits = []
    for card in parse_cards("红桃Q 梅花K 方片J 黑桃Q"):
        outcome = apply_draw(node, card, table, effects, state)
        limits.append(outcome.limit)
        state = _state(hand=state.hand + (card,))
        node = _node(
            points=outcome.points, limit=outcome.limit, limit_triggers=outcome.limit_triggers
        )
    assert limits == [63, 66, 69, 69]


def test_bust_guard_variants():
    state = _state()
    node = _node(points=20)
    guard = apply_draw(node, parse_card("红桃9"), None, (blessing("命结"),), state)
    assert not guard.busted and guard.points == 8
    ballad = apply_draw(_node(points=15), parse_card("红桃9"), None, (blessing("7的挽歌"),), state)
    assert not ballad.busted and ballad.points == 21
    too_far = apply_draw(_node(points=20), parse_card("红桃9"), None, (blessing("7的挽歌"),), state)
    assert too_far.busted


def test_settle_rules():
    hand = parse_cards("红桃J 黑桃Q 梅花K")
    state = _state(hand=hand, points=30, limit=21, extra=0)
    assert settle_score(root_node(state), state, (blessing("三位魔王"),)) == 66
    seven = _state(hand=parse_cards("红桃7 黑桃7"), points=14, limit=21)
    assert settle_score(root_node(seven), seven, (blessing("末位之金"),)) == 14


def test_cut_army_discards_first_card_when_fourth_drawn():
    effects = (blessing("裁军"),)
    state = _state()
    node = _node()
    points = []
    for card in parse_cards("红桃2 黑桃3 梅花4 方片5"):
        outcome = apply_draw(node, card, None, effects, state)
        points.append(outcome.points)
        node = _next(node, outcome)
    # 抽第 4 张时丢弃第 1 张（红桃2），点数实时变为 3+4+5=12
    assert points == [2, 5, 9, 12]
    assert [card.rank for card in node.recent] == ["3", "4", "5"]
    assert settle_score(node, state, effects) == 12


def test_cut_army_discards_oldest_with_aces_and_bonuses():
    effects = (blessing("裁军"),)
    state = _state()
    node = _node()
    # A(11) + 9 + 5 = 25 > 21 → A 变 1：点数 15；再抽 4 → 丢 A → 9+5+4 = 18
    for card in parse_cards("黑桃A 红桃9 梅花5 方片4"):
        outcome = apply_draw(node, card, None, effects, state)
        node = _next(node, outcome)
    assert node.points == 18 and node.soft_aces == 0


def test_bleed_reduces_points_permanently_floor_two():
    effects = (blessing("换血"),)
    table = draw_table(effects)
    state = _state()
    # 点数 ≥5 的数字牌：本次抽到按 -1 计，牌面也变成 -1（永久）
    nine = apply_draw(_node(points=0), parse_card("红桃9"), table, effects, state)
    assert nine.points == 8
    assert nine.card == Card("9", "H", "", -1)
    assert nine.card.points == 8
    # 点数 <5 的数字牌不受影响
    four = apply_draw(_node(points=0), parse_card("红桃4"), table, effects, state)
    assert four.points == 4 and four.card.bonus == 0
    # 肖像牌不受影响（换血只对数字牌）
    face = apply_draw(_node(points=0), parse_card("红桃K"), table, effects, state)
    assert face.points == 10 and face.card == parse_card("红桃K")
    # 已经减到 2 点的牌保持 2（不能再减）
    low = replace(parse_card("红桃5"), bonus=-3)
    assert low.points == 2
    assert drawn_card(low, effects).points == 2
    assert drawn_card(parse_card("红桃5"), effects).points == 4


def test_kingdom_and_gold_lose_enchant_after_drawn():
    state = _state()
    kingdom = apply_draw(_node(), parse_card(f"红桃5/{ENCHANT_KINGDOM}"), None, (), state)
    assert kingdom.limit == 24 and kingdom.card.enchant == ""
    gold = apply_draw(_node(), parse_card(f"红桃5/{ENCHANT_GOLD}"), None, (), state)
    assert gold.card.enchant == ""
    recall = apply_draw(_node(), parse_card(f"红桃5/{ENCHANT_RECALL}"), None, (), state)
    assert recall.card.enchant == ENCHANT_RECALL


def test_legacy_needs_consecutive_faces_and_grants_gold():
    effects = (blessing("传承"),)
    state = _state()
    first = apply_draw(_node(), parse_card("红桃J"), None, effects, state)
    assert first.extra == 0 and first.prev_face and first.card.enchant == ""
    second = apply_draw(_next(_node(), first), parse_card("黑桃Q"), None, effects, state)
    assert second.extra == 3
    assert second.card.enchant == ENCHANT_GOLD
    # 中间隔了一张非肖像牌就不再"连续"
    third = apply_draw(_next(_node(), second), parse_card("梅花3"), None, effects, state)
    assert third.extra == 3 and not third.prev_face
    fourth = apply_draw(_next(_node(), third), parse_card("方片K"), None, effects, state)
    assert fourth.extra == 3
    # 已有附术的肖像牌不额外赋予黄金
    with_enchant = apply_draw(
        _node(extra=0, prev_face=True), parse_card(f"红桃J/{ENCHANT_RECALL}"), None, effects, state
    )
    assert with_enchant.extra == 3 and with_enchant.card.enchant == ENCHANT_RECALL


def test_accumulate_needs_consecutive_same_suit():
    effects = (blessing("“积累”"),)
    assert not effects[0].needs_suit_choice and effects[0].suits == ()
    state = _state()
    first = apply_draw(_node(), parse_card("红桃2"), None, effects, state)
    assert first.extra == 0 and first.prev_suit == 1
    second = apply_draw(_next(_node(), first), parse_card("红桃9"), None, effects, state)
    assert second.extra == 1
    other = apply_draw(_next(_node(), second), parse_card("黑桃9"), None, effects, state)
    assert other.extra == 1 and other.prev_suit == 0
    # 多彩视为任意花色：与上一张黑桃相连，下一张也沿用它
    color = apply_draw(_next(_node(), other), parse_card("方片3/多彩"), None, effects, state)
    assert color.extra == 2 and color.prev_suit == 4
    again = apply_draw(_next(_node(), color), parse_card("梅花4"), None, effects, state)
    assert again.extra == 3


def test_elegy_turns_deck_card_into_seven():
    effects = (blessing("7的挽歌"),)
    model = KnownEffects({0: effects})
    # 14 + J(10) = 24 > 21 爆牌且 ≤ 24 → 阻止爆牌设 21，并把剩余牌库里唯一一张牌变为 7 点
    me = PlayerState.of(0, known_deck=parse_cards("红桃J 黑桃2"), points=14)
    tree = build_tree(me, model, (me,))
    root_children = tree.nodes[tree.root].children
    assert len(root_children) == 2
    jack_child = next(child for _, child in root_children if child.changed == 1)
    # 抽到红桃J 后：阻止爆牌、点数设为 21、guard_used、changed=1（黑桃2 → 黑桃7）
    assert jack_child.points == 21 and jack_child.guard_used
    # 从该子节点继续抽剩下的那张（此时是 7 点）：21 + 7 = 28 > 21 爆牌
    outcomes = [child for _, child in tree.nodes[jack_child].children]
    assert all(child is None or child.points == 28 for child in outcomes)
    jack_outcome = apply_draw(
        _node(points=14, limit=21), parse_card("红桃J"), None, effects, _state()
    )
    assert jack_outcome.points == 21 and jack_outcome.guard_used and jack_outcome.elegy
    follow = apply_draw(
        _node(points=21, limit=21, guard_used=True),
        to_7(parse_card("黑桃2")),
        None,
        effects,
        _state(),
    )
    assert follow.points == 28 and follow.busted


def test_one_becomes_three_shuffles_temp_card():
    effects = (blessing("一即为三"),)
    model = KnownEffects({0: effects})
    me = PlayerState.of(0, known_deck=parse_cards("红桃2"))
    tree = build_tree(me, model, (me,))
    children = tree.nodes[tree.root].children
    # 抽牌后向牌库洗入 1 张点数为 3 的临时牌（模型树里按无附术处理，见 _expand_outcome 注释）
    assert len(children) == 1
    probability, after_two = children[0]
    assert abs(probability - 1.0) < 1e-9
    assert after_two.points == 2 and after_two.temps == 1 << (16)
    # 接着抽到这张临时牌：+3 点数，并再洗入 1 张
    follow = tree.nodes[after_two].children
    assert len(follow) == 1
    after_five = follow[0][1]
    assert after_five.points == 5 and after_five.temps == 1 << 16


def test_dread_raises_other_players_limit_in_tree():
    model = KnownEffects({0: (), 1: (blessing("忌惮"),)})
    me = PlayerState.of(0, known_deck=parse_cards("红桃2"))
    other = PlayerState.of(1, known_deck=parse_cards("黑桃3"))
    tree = build_tree(me, model, (me, other))
    child = tree.nodes[tree.root].children[0][1]
    # 其他仍活跃的忌惮持有者：按"同步抽牌"近似，我每次抽牌上限 +2
    assert child.limit == 23
    other_stood = replace(other, status=STATUS_STAND)
    tree2 = build_tree(me, model, (me, other_stood))
    assert tree2.nodes[tree2.root].children[0][1].limit == 21
    # 自己的忌惮仍是每次抽牌自己 +2（静态表）
    mine = KnownEffects({0: (blessing("忌惮"),)})
    solo = build_tree(me, mine, (me,))
    assert solo.nodes[solo.root].children[0][1].limit == 23


def test_charge_pick_of_three_prefers_best_card():
    effects = (blessing("入伍检查"),)
    model = KnownEffects({0: effects})
    # 11 张黑桃2 + 1 张红桃K：查看 3 张选 1 张 → 3 张里有 K 就选 K（概率 C(11,2)/C(12,3) ... = 1/4）
    deck = parse_cards(" ".join(["黑桃2"] * 11 + ["红桃K"]))
    me = PlayerState.of(0, known_deck=deck)
    tree = build_tree(me, model, (me,))
    children = tree.nodes[tree.root].children
    by_rank = {}
    for probability, child in children:
        by_rank.setdefault(None if child is None else child.points, 0.0)
        if child is not None:
            by_rank[child.points] += probability
    assert abs(by_rank[10] - 0.25) < 1e-9 and abs(by_rank[2] - 0.75) < 1e-9
    # 牌库不足 12 张时按普通随机抽牌
    small = PlayerState.of(0, known_deck=parse_cards(" ".join(["黑桃2"] * 10 + ["红桃K"])))
    small_tree = build_tree(small, model, (small,))
    k_prob = sum(
        probability
        for probability, child in small_tree.nodes[small_tree.root].children
        if child is not None and child.points == 10
    )
    assert abs(k_prob - 1 / 11) < 1e-9


def test_round_start_modifiers_depend_on_deck():
    deck = parse_cards("红桃K 黑桃K 梅花K 方片K 红桃K 黑桃K")
    limit, _ = round_start_modifiers((blessing("兵源完备"),), deck)
    assert limit == 21 + 2
    limit, extra = round_start_modifiers((blessing("授勋"),), deck)
    assert limit == 21 and extra == len(deck)


def test_deck_operations():
    rng = random.Random(0)
    deck = list(parse_cards("红桃2 黑桃3 梅花4 方片5"))
    apply_ops(("add_10_enchanted", "delete_2_non_face"), rng, deck)
    assert len(deck) == 3
    assert any(card.rank == "10" and card.enchant for card in deck)
    apply_ops(("value_shift",), rng, deck)
    assert any(card.bonus != 0 for card in deck)


def test_draw_blessing_avoids_duplicates():
    rng = random.Random(0)
    owned: tuple = ()
    for _ in range(80):
        effect = draw_blessing(rng, owned, additional=False)
        if effect is None:
            break
        assert effect not in owned
        owned = owned + (effect,)
    assert len(owned) == len(REGULAR_EFFECTS)


def test_suit_choice_resolves_to_dominant_suit():
    deck = parse_cards("红桃2 红桃3 红桃4 黑桃5")
    resolved = resolve_suits((blessing("“壮大”"),), deck)
    assert resolved[0].suits == ("H",)


def test_known_effects_applies_blessings_and_enchants():
    model = KnownEffects({0: (blessing("歌利亚"),)})
    me = PlayerState.of(0, known_deck=parse_cards("红桃3"))
    tree = build_tree(me, model, (me,))
    assert final_distribution(me, tree, Policy({tree.root: 1.0})) == {13: 1.0}


def test_used_bust_guard_is_not_reused():
    effects = (blessing("命结"),)
    model = KnownEffects({0: effects})
    deck = parse_cards("红桃K")
    hand = parse_cards("黑桃K 方片K")
    fresh = PlayerState.of(0, known_deck=deck, hand=hand)
    used = PlayerState.of(0, known_deck=deck, hand=hand, guard_used=True)
    fresh_tree = build_tree(fresh, model, (fresh,))
    used_tree = build_tree(used, model, (used,))
    assert fresh_tree.nodes[fresh_tree.root].children[0][1] is not None
    assert used_tree.nodes[used_tree.root].children[0][1] is None


def test_color_enchant_counts_as_any_suit_on_draw():
    effects = (blessing("绯色之形"),)
    table = draw_table(effects)
    state = _state()
    plain = apply_draw(_node(), parse_card("黑桃5"), table, effects, state)
    color = apply_draw(_node(), parse_card("黑桃5/多彩"), table, effects, state)
    assert plain.limit == 21
    assert color.limit == 22


def test_color_enchant_counts_as_any_suit_on_settle():
    hand = parse_cards("红桃2 红桃3/多彩")
    state = _state(hand=hand, points=5, limit=21)
    assert settle_score(root_node(state), state, (blessing("“集群”"),)) == 11
    assert settle_score(root_node(state), state, (blessing("花车游行"),)) == 7


def test_marriage_only_converts_deck_without_two_faces():
    rng = random.Random(0)
    deck = list(parse_cards("红桃2 黑桃3 梅花4 方片5"))
    apply_ops(("random_to_face",), rng, deck, hand=parse_cards("红桃J 黑桃Q"))
    assert all(not card.is_face for card in deck)
    apply_ops(("random_to_face",), rng, deck, hand=parse_cards("红桃J 黑桃2"))
    assert any(card.is_face for card in deck)


def test_seven_obsession_needs_a_seven_in_hand():
    rng = random.Random(0)
    deck = list(parse_cards("红桃2 黑桃3 梅花4 方片5"))
    apply_ops(("enchant_recall",), rng, deck, hand=parse_cards("红桃2 黑桃3"))
    assert all(card.enchant != ENCHANT_RECALL for card in deck)
    apply_ops(("enchant_recall",), rng, deck, hand=parse_cards("红桃7 黑桃3"))
    assert any(card.enchant == ENCHANT_RECALL for card in deck)


def test_color_shift_uses_chosen_suit_and_repeats_in_shop():
    effect = resolve_suits((blessing("“变彩”"),), parse_cards("红桃2 红桃3 红桃4"))[0]
    assert effect.suits == ("H",)
    assert effect.acquire_ops == ("suit_one:H",) and effect.shop_ops == ("suit_one:H",)
    assert effect.shop_limit == 1
    deck = list(parse_cards("黑桃2 黑桃3 梅花4 方片5"))
    apply_ops(effect.shop_ops, random.Random(0), deck)
    assert sum(1 for card in deck if card.suit == "H") == 1


def test_displayed_bust_probability_ignores_effects():
    me = PlayerState.of(
        0, known_deck=parse_cards("红桃K 红桃K 红桃2"), hand=parse_cards("黑桃K 梅花5")
    )
    assert me.points == 15
    raw = raw_bust_probability(me.points, me.soft_aces, me.limit, me.known_deck)
    assert abs(raw - 2 / 3) < 1e-9
    guarded = KnownEffects({0: (blessing("命结"),)})
    tree = build_tree(me, guarded, (me,))
    assert all(child is not None for _, child in tree.nodes[tree.root].children)


def main():
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    for test in tests:
        test()
        print(f"通过: {test.__name__}")
    print(f"\n共 {len(tests)} 项全部通过")


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    main()
