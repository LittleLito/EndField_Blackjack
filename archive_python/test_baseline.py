"""baseline 的自检用例：python test_baseline.py"""

from baseline import (
    baseline_policy,
    bust_probability,
    compare,
    stand_profile,
    stands_ahead,
)
from round_dp import (
    STATUS_BUST,
    STATUS_STAND,
    WIN_SHARE,
    PlayerState,
    Policy,
    VisibleOnlyModel,
    build_tree,
    parse_cards,
)

MODEL = VisibleOnlyModel()


def _tree(player, view):
    return build_tree(player, MODEL, view)


def test_bust_probability_extremes():
    safe = PlayerState.of(0, known_deck=parse_cards("红桃2 梅花3"))
    risky = PlayerState.of(0, known_deck=parse_cards("红桃K 梅花K"), hand=parse_cards("黑桃K 方片K"))
    half = PlayerState.of(0, known_deck=parse_cards("红桃2 红桃K"), hand=parse_cards("黑桃9 梅花9"))
    safe_tree = _tree(safe, (safe,))
    risky_tree = _tree(risky, (risky,))
    half_tree = _tree(half, (half,))
    assert bust_probability(safe_tree, safe_tree.root) == 0.0
    assert bust_probability(risky_tree, risky_tree.root) == 1.0
    assert abs(bust_probability(half_tree, half_tree.root) - 0.5) < 1e-9


def test_baseline_follows_zero_and_hundred_percent():
    safe = PlayerState.of(0, known_deck=parse_cards("红桃2 梅花3"))
    risky = PlayerState.of(0, known_deck=parse_cards("红桃K 梅花K"), hand=parse_cards("黑桃K 方片K"))
    safe_tree = _tree(safe, (safe,))
    risky_tree = _tree(risky, (risky,))
    assert baseline_policy(safe, safe_tree, (safe,), courage=0.0).draw_prob(safe_tree.root) == 1.0
    assert baseline_policy(risky, risky_tree, (risky,), courage=1.0).draw_prob(risky_tree.root) == 0.0


def test_baseline_draws_when_a_stander_is_ahead():
    me = PlayerState.of(0, known_deck=parse_cards("红桃2 红桃K"), hand=parse_cards("黑桃9 梅花9"))
    ahead = PlayerState.of(1, hand=parse_cards("黑桃K 方片9"), status=STATUS_STAND)
    behind = PlayerState.of(1, hand=parse_cards("黑桃2 梅花3"), status=STATUS_STAND)
    view_ahead = (me, ahead)
    view_behind = (me, behind)
    tree_ahead = _tree(me, view_ahead)
    tree_behind = _tree(me, view_behind)
    assert abs(bust_probability(tree_ahead, tree_ahead.root) - 0.5) < 1e-9
    assert stands_ahead(tree_ahead.root, me, view_ahead)
    assert not stands_ahead(tree_behind.root, me, view_behind)
    assert baseline_policy(me, tree_ahead, view_ahead, courage=0.0).draw_prob(tree_ahead.root) == 1.0
    assert baseline_policy(me, tree_behind, view_behind, courage=0.0).draw_prob(tree_behind.root) == 0.0


def test_baseline_ignores_busted_players():
    me = PlayerState.of(0, known_deck=parse_cards("红桃2 红桃K"), hand=parse_cards("黑桃9 梅花9"))
    busted = PlayerState.of(
        1, hand=parse_cards("黑桃K 方片K 红桃5"), points=25, status=STATUS_BUST
    )
    view = (me, busted)
    tree = _tree(me, view)
    assert not stands_ahead(tree.root, me, view)


def test_baseline_uses_courage_in_between():
    me = PlayerState.of(0, known_deck=parse_cards("红桃2 红桃K"), hand=parse_cards("黑桃9 梅花9"))
    view = (me,)
    tree = _tree(me, view)
    assert baseline_policy(me, tree, view, courage=0.5).draw_prob(tree.root) == 1.0
    assert baseline_policy(me, tree, view, courage=0.4).draw_prob(tree.root) == 0.0


def test_baseline_stands_when_deck_is_empty():
    me = PlayerState.of(0, hand=parse_cards("黑桃5"))
    view = (me,)
    tree = _tree(me, view)
    assert baseline_policy(me, tree, view, courage=1.0).draw_prob(tree.root) == 0.0


def test_stand_profile_accumulates_by_depth():
    me = PlayerState.of(0, known_deck=parse_cards("红桃2 梅花3"), hand=parse_cards("黑桃5"))
    tree = _tree(me, (me,))
    profile = stand_profile(me, tree, Policy({tree.root: 1.0}))
    assert profile[0] == {}
    assert abs(sum(profile[1].values()) - 1.0) < 1e-9


def test_compare_returns_valid_values():
    view = (
        PlayerState.of(0, known_deck=parse_cards("红桃5 梅花9"), hand=parse_cards("黑桃9")),
        PlayerState.of(1, deck_count=8),
        PlayerState.of(2, deck_count=8),
        PlayerState.of(3, deck_count=8),
    )
    for opponents in ("model", "baseline"):
        result = compare(view, 0, courage=0.2, opponents=opponents)
        assert WIN_SHARE.bust <= result.model_value <= WIN_SHARE.first
        assert WIN_SHARE.bust <= result.baseline_value <= WIN_SHARE.first
        assert result.model_action in ("draw", "stand")
        assert result.baseline_action in ("draw", "stand")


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
