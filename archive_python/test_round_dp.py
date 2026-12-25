"""round_dp 的自检用例：python test_round_dp.py"""

from round_dp import (
    RANK_UTILITY,
    STATUS_BUST,
    STATUS_STAND,
    WIN_SHARE,
    Card,
    Node,
    Outcome,
    PlayerState,
    Policy,
    Utility,
    VisibleOnlyModel,
    best_response,
    build_tree,
    draw_children,
    expected_utility,
    final_distribution,
    hand_at,
    parse_cards,
    policy_value,
    rank_utility,
    recommend,
    remaining_known,
    root_node,
    settle,
    solve,
)

MODEL = VisibleOnlyModel()


def _tree(player: PlayerState):
    return build_tree(player, MODEL, (player,))


def test_settle_handles_flexible_ace():
    assert settle(parse_cards("红桃A 黑桃9"), 21) == (20, 1, False)
    assert settle(parse_cards("红桃A 黑桃9 梅花5"), 21) == (15, 0, False)
    assert settle(parse_cards("红桃K 黑桃K"), 21) == (20, 0, False)
    assert settle(parse_cards("红桃K 黑桃K 梅花2"), 21) == (22, 0, True)


def test_settle_respects_changed_limit():
    assert settle(parse_cards("红桃K 黑桃K 梅花2"), 22) == (22, 0, False)


def test_remaining_known_subtracts_revealed_hand():
    initial = parse_cards("红桃9 黑桃K 梅花2 方片A")
    assert remaining_known(initial, parse_cards("黑桃K 梅花2")) == parse_cards("红桃9 方片A")
    assert remaining_known(initial, parse_cards("黑桃K 黑桃K")) == parse_cards("红桃9 梅花2 方片A")


def test_expected_utility_counts_busted_opponents_as_lost():
    assert expected_utility(5, [{None: 1.0}], WIN_SHARE) == 1.0
    assert expected_utility(20, [{19: 1.0}], WIN_SHARE) == 1.0
    assert expected_utility(18, [{19: 1.0}], WIN_SHARE) == 0.0


def test_expected_utility_splits_ties():
    assert abs(expected_utility(10, [{10: 1.0}], WIN_SHARE) - 0.5) < 1e-9
    assert abs(expected_utility(10, [{10: 1.0}, {10: 1.0}], WIN_SHARE) - 1 / 3) < 1e-9
    assert abs(expected_utility(11, [{10: 0.5, 12: 0.5}], WIN_SHARE) - 0.5) < 1e-9


def test_rank_utility_follows_settlement_table():
    utility = rank_utility(radish_loss=3, radish_shadow=0.5)
    assert utility == Utility(3.5, 1.0, 0.0, 0.0, -1.0)
    assert expected_utility(20, [{19: 1.0}], utility) == 3.5
    assert expected_utility(18, [{19: 1.0}], utility) == 1.0
    assert expected_utility(18, [{19: 1.0}, {20: 1.0}], utility) == 0.0
    assert abs(expected_utility(19, [{19: 1.0}], utility) - 2.25) < 1e-9
    assert expected_utility(18, [{None: 1.0}, {None: 1.0}], utility) == 3.5


def test_rank_utility_prefers_safe_second_place_over_risky_first():
    me = PlayerState.of(0, known_deck=parse_cards("红桃9 黑桃K"), hand=parse_cards("黑桃5 红桃7"))
    tree = _tree(me)
    others = [{20: 1.0}]
    assert best_response(me, tree, others, WIN_SHARE).policy.draw_prob(tree.root) == 1.0
    assert best_response(me, tree, others, RANK_UTILITY).policy.draw_prob(tree.root) == 0.0


def test_draw_children_uniform_over_known_indices():
    player = PlayerState.of(0, known_deck=parse_cards("红桃9 红桃9 黑桃K"))
    children = draw_children(player, root_node(player), MODEL, (player,))
    assert len(children) == 3
    assert all(abs(probability - 1 / 3) < 1e-9 for probability, _ in children)


def test_draw_children_mixes_unknown_cards():
    player = PlayerState.of(0, known_deck=parse_cards("红桃9 黑桃K"), deck_count=5)
    assert player.unknown_count == 3
    children = draw_children(player, root_node(player), MODEL, (player,))
    known = [probability for probability, _ in children[:2]]
    unknown = [probability for probability, _ in children[2:]]
    assert all(abs(probability - 1 / 5) < 1e-9 for probability in known)
    assert len(unknown) == 13
    assert all(abs(probability - 3 / 65) < 1e-9 for probability in unknown)
    assert abs(sum(probability for probability, _ in children) - 1.0) < 1e-9


def test_unknown_cards_follow_rank_prior():
    player = PlayerState.of(0, deck_count=1)
    tree = _tree(player)
    dist = final_distribution(player, tree, Policy({tree.root: 1.0}))
    assert abs(dist[10] - 4 / 13) < 1e-9
    assert abs(dist[11] - 1 / 13) < 1e-9
    assert abs(sum(dist.values()) - 1.0) < 1e-9


def test_known_deck_larger_than_count_falls_back_to_unknown():
    player = PlayerState.of(0, known_deck=parse_cards("红桃9 黑桃K 梅花2 方片A 黑桃5"), deck_count=3)
    assert player.known_deck == ()
    assert player.unknown_count == 3


def test_distribution_accounts_for_duplicate_cards():
    player = PlayerState.of(0, known_deck=parse_cards("红桃9 红桃9 黑桃K"))
    tree = _tree(player)
    dist = final_distribution(player, tree, Policy({tree.root: 1.0}))
    assert abs(dist[9] - 2 / 3) < 1e-9
    assert abs(dist[10] - 1 / 3) < 1e-9


def test_distribution_sums_to_one():
    player = PlayerState.of(0, known_deck=parse_cards("红桃5 梅花9 方片A 黑桃2 黑桃K"), deck_count=7)
    tree = _tree(player)
    dist = final_distribution(player, tree, Policy({tree.root: 1.0}))
    assert abs(sum(dist.values()) - 1.0) < 1e-9


def test_best_response_stands_when_already_winning():
    me = PlayerState.of(0, known_deck=parse_cards("红桃5 梅花9"), hand=parse_cards("黑桃K 方片K"))
    tree = _tree(me)
    response = best_response(me, tree, [{19: 1.0}])
    assert response.policy.draw_prob(tree.root) == 0.0
    assert response.values[tree.root] == WIN_SHARE.first


def test_best_response_draws_when_behind():
    me = PlayerState.of(0, known_deck=parse_cards("红桃2 梅花3"), hand=parse_cards("黑桃5 红桃10"))
    tree = _tree(me)
    response = best_response(me, tree, [{19: 1.0}])
    assert response.policy.draw_prob(tree.root) == 1.0
    assert response.values[tree.root] == WIN_SHARE.first


def test_empty_deck_forces_stand():
    me = PlayerState.of(0, hand=parse_cards("黑桃5"))
    tree = _tree(me)
    response = best_response(me, tree, [{4: 1.0}])
    assert response.policy.draw_prob(tree.root) == 0.0
    assert response.values[tree.root] == WIN_SHARE.first


def test_best_response_matches_brute_force():
    me = PlayerState.of(0, known_deck=parse_cards("红桃9 黑桃K 梅花5"))
    tree = _tree(me)
    others = [{18: 0.6, 20: 0.4}]
    response = best_response(me, tree, others)
    nodes = list(tree.nodes)
    best = 0.0
    for bits in range(1 << len(nodes)):
        policy = Policy({node: float(bits >> index & 1) for index, node in enumerate(nodes)})
        best = max(best, policy_value(me, tree, policy, others))
    assert abs(best - response.values[tree.root]) < 1e-9


def test_policy_value_forced_actions():
    me = PlayerState.of(0, known_deck=parse_cards("红桃5 梅花9"), hand=parse_cards("黑桃K 方片K"))
    tree = _tree(me)
    assert policy_value(me, tree, Policy({}), [{19: 1.0}], force_root_draw=0.0) == WIN_SHARE.first
    assert policy_value(me, tree, Policy({}), [{19: 1.0}], force_root_draw=1.0) == WIN_SHARE.bust


def test_sampling_without_depletion_keeps_tree_small():
    cards = parse_cards(
        "红桃K 黑桃K 梅花K 方片K 红桃Q 黑桃Q 梅花Q 方片Q 红桃10 黑桃10 梅花10 方片10 "
        "红桃9 黑桃9 梅花9 方片9 红桃5 黑桃5 梅花5 方片5"
    )
    player = PlayerState.of(0, known_deck=cards)
    tree = build_tree(player, MODEL, (player,), deplete=False)
    assert not tree.deplete
    assert len(tree.nodes) < 500


def test_solve_switches_mode_by_deck_size():
    small = tuple(
        PlayerState.of(pid, known_deck=parse_cards("红桃5 梅花9 方片A 黑桃2")) for pid in range(4)
    )
    large = tuple(PlayerState.of(pid, deck_count=120) for pid in range(4))
    assert solve(small).trees[0].deplete
    assert not solve(large).trees[0].deplete


def test_duplicated_ranks_are_handled():
    player = PlayerState.of(
        0, known_deck=parse_cards("红桃K 黑桃K 梅花K 方片K 红桃K 红桃Q 黑桃Q 梅花Q 方片Q 红桃Q")
    )
    tree = _tree(player)
    dist = final_distribution(player, tree, Policy({tree.root: 1.0}))
    assert abs(dist[10] - 1.0) < 1e-9


def test_budget_fallback_switches_to_sampling():
    player = PlayerState.of(
        0, known_deck=parse_cards("红桃2 黑桃2 梅花2 方片2 红桃3 黑桃3 梅花3 方片3 红桃4 黑桃4 梅花4 方片4")
    )
    tree = build_tree(player, MODEL, (player,), max_edges=1000)
    assert not tree.deplete


def test_tree_drops_back_edges():
    class LoopModel(VisibleOnlyModel):
        def on_draw(self, node: Node, card: Card, player: PlayerState, view):
            (probability, base), = super().on_draw(node, card, player, view)
            if base.busted:
                return [(probability, base)]
            return [
                (probability, Outcome(node.points, node.soft_aces, node.limit, node.extra, False))
            ]

    player = PlayerState.of(0, known_deck=parse_cards("红桃5 黑桃9"))
    tree = build_tree(player, LoopModel(), (player,), deplete=False)
    assert all(child != node for node, info in tree.nodes.items() for _, child in info.children)
    dist = final_distribution(player, tree, Policy({tree.root: 1.0}))
    assert abs(sum(dist.values()) - 1.0) < 1e-9


def test_solve_handles_huge_decks():
    view = tuple(PlayerState.of(pid, deck_count=120) for pid in range(4))
    solution = solve(view)
    for pid, dist in solution.distributions.items():
        assert abs(sum(dist.values()) - 1.0) < 1e-9, pid


def test_solve_produces_valid_distributions():
    view = (
        PlayerState.of(0, known_deck=parse_cards("红桃5 梅花9 方片A 黑桃2")),
        PlayerState.of(1, known_deck=parse_cards("黑桃K 梅花K 红桃3")),
        PlayerState.of(2, known_deck=parse_cards("梅花7 方片7 黑桃7")),
        PlayerState.of(3, known_deck=parse_cards("红桃J 方片Q 梅花A")),
    )
    solution = solve(view)
    for pid, dist in solution.distributions.items():
        assert abs(sum(dist.values()) - 1.0) < 1e-9, pid


def test_recommend_stands_on_safe_lead():
    view = (
        PlayerState.of(0, known_deck=parse_cards("红桃5 梅花9"), hand=parse_cards("黑桃K 方片K")),
        PlayerState.of(1, known_deck=parse_cards("红桃2"), hand=parse_cards("梅花9 方片9"), status=STATUS_STAND),
        PlayerState.of(2, known_deck=parse_cards("红桃3"), hand=parse_cards("黑桃J 梅花8"), status=STATUS_BUST),
        PlayerState.of(3, known_deck=parse_cards("红桃4"), hand=parse_cards("方片10 梅花9"), status=STATUS_STAND),
    )
    decision = recommend(view, 0)
    assert decision.action == "stand"
    assert decision.value_if_stand == WIN_SHARE.first
    assert decision.value_if_draw < decision.value_if_stand


def test_recommend_respects_changed_limit_and_extra():
    view = (
        PlayerState.of(0, known_deck=parse_cards("红桃2"), hand=parse_cards("黑桃K 方片K"), limit=22),
        PlayerState.of(1, known_deck=parse_cards("红桃3"), hand=parse_cards("梅花10 方片9"), extra=1, status=STATUS_STAND),
    )
    decision = recommend(view, 0)
    assert decision.action == "draw"
    assert decision.value_if_draw > decision.value_if_stand


def test_recommend_handles_opponents_with_unknown_decks():
    me = PlayerState.of(0, known_deck=parse_cards("红桃5 梅花9"), hand=parse_cards("黑桃K 方片K"))
    few = (me, PlayerState.of(1, deck_count=2))
    many = (me, PlayerState.of(1, deck_count=9))
    assert recommend(few, 0).action == "stand"
    assert recommend(many, 0).value_if_stand <= recommend(few, 0).value_if_stand


def test_model_hook_can_change_dynamics():
    class BonusModel(VisibleOnlyModel):
        def on_draw(self, node: Node, card: Card, player: PlayerState, view):
            (probability, base), = super().on_draw(node, card, player, view)
            return [
                (
                    probability,
                    Outcome(base.points + 5, base.soft_aces, base.limit, base.extra, base.busted),
                )
            ]

        def on_settle(self, node: Node, player: PlayerState, view) -> float:
            return node.points + node.extra + 3

    me = PlayerState.of(0, known_deck=parse_cards("红桃5"), hand=parse_cards("黑桃2"))
    plain_tree = build_tree(me, MODEL, (me,))
    bonus_tree = build_tree(me, BonusModel(), (me,))
    plain = final_distribution(me, plain_tree, Policy({plain_tree.root: 1.0}))
    boosted = final_distribution(me, bonus_tree, Policy({bonus_tree.root: 1.0}))
    assert plain == {7: 1.0}
    assert boosted == {15: 1.0}


def test_model_can_branch_on_bust():
    class GuardModel(VisibleOnlyModel):
        def on_draw(self, node: Node, card: Card, player: PlayerState, view):
            (probability, base), = super().on_draw(node, card, player, view)
            if not base.busted or node.guard_used:
                return [(probability, base)]
            saved = Outcome(base.limit, base.soft_aces, base.limit, base.extra, False, True)
            return [(probability * 0.5, base), (probability * 0.5, saved)]

    me = PlayerState.of(0, known_deck=parse_cards("红桃K"), hand=parse_cards("黑桃K 方片K"))
    tree = build_tree(me, GuardModel(), (me,))
    dist = final_distribution(me, tree, Policy({tree.root: 1.0}))
    assert abs(dist[None] - 0.5) < 1e-9
    assert abs(dist[21] - 0.5) < 1e-9


def test_model_can_inspect_hand_at_settle():
    class HandBonusModel(VisibleOnlyModel):
        def on_settle(self, node: Node, player: PlayerState, view) -> float:
            return node.points + node.extra + len(hand_at(player, node)) * 2

    me = PlayerState.of(0, known_deck=parse_cards("红桃5"), hand=parse_cards("黑桃2"))
    tree = build_tree(me, HandBonusModel(), (me,))
    dist = final_distribution(me, tree, Policy({tree.root: 1.0}))
    assert dist == {11: 1.0}


def test_stand_and_bust_players_have_point_mass():
    stood = PlayerState.of(1, known_deck=parse_cards("红桃5"), hand=parse_cards("黑桃9"), status=STATUS_STAND)
    busted = PlayerState.of(2, known_deck=parse_cards("红桃5"), hand=parse_cards("黑桃9"), status=STATUS_BUST)
    assert final_distribution(stood, _tree(stood), Policy({})) == {9: 1.0}
    assert final_distribution(busted, _tree(busted), Policy({})) == {None: 1.0}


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
