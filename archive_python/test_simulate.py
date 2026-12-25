"""simulate 的自检用例：python test_simulate.py"""

import contextlib
import io

from effects import ENCHANT_GOLD, ENCHANT_KINGDOM, blessing
from opponent import OpponentBelief, candidate_keys
from round_dp import Utility, parse_cards, rank_utility
from simulate import (
    Player,
    calibration_report,
    play_round,
    realized_utility,
    round_rewards,
    round_utilities,
    settle_rewards,
)


def _player(radish: float) -> Player:
    return Player(pid=0, strategy="model", effects=(), courage=0.0, deck=[], radish=radish)


def test_round_rewards_match_rules():
    assert round_rewards(1) == ((6, 0), (5, 1), (4, 1), (4, 1), (3, 1))
    assert round_rewards(6) == ((8, 0), (7, 3), (6, 3), (6, 3), (5, 3))
    assert round_rewards(15) == round_rewards(8)


def test_settle_rewards_splits_ties_and_treats_bust_as_unlisted():
    grants = settle_rewards({0: 20, 1: 20, 2: 15, 3: None}, round_rewards(1))
    assert grants[0] == (5.5, 0.5)
    assert grants[1] == (5.5, 0.5)
    assert grants[2] == (4.0, 1.0)
    assert grants[3] == (3.0, 1.0)


def test_realized_utility_matches_rank_utility():
    rewards = round_rewards(1)
    utility = rank_utility(rewards[1][1], 0.5)
    assert realized_utility((6.0, 0.0), rewards, 0.5) == utility.first
    assert realized_utility((5.0, 1.0), rewards, 0.5) == utility.second
    assert realized_utility((4.0, 1.0), rewards, 0.5) == utility.third
    assert realized_utility((3.0, 1.0), rewards, 0.5) == utility.bust


def test_round_utilities_use_non_first_place_radish_loss():
    rewards = round_rewards(6)
    utilities = round_utilities([_player(10.0)], rewards)
    expected = Utility(2.0 + 6.75 / 10 * 3, 1.0, 0.0, 0.0, -1.0)
    assert abs(utilities[0].first - expected.first) < 1e-12
    assert utilities[0][1:] == expected[1:]


def test_opponent_belief_moves_towards_consistent_candidate():
    belief = OpponentBelief()
    assert set(belief.weights) == set(candidate_keys())
    assert abs(sum(belief.weights.values()) - 1.0) < 1e-12
    belief.update({key: 0.9 if key == "baseline:0.4" else 0.1 for key in candidate_keys()})
    assert belief.weights["baseline:0.4"] > 0.5
    assert abs(sum(belief.weights.values()) - 1.0) < 1e-12


def test_calibration_report_prints_bins_and_brier():
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        calibration_report([(0.1, 0.0), (0.3, 1.0), (0.5, 0.5)])
    text = buffer.getvalue()
    assert "Brier" in text and "预测区间" in text


def _baseline_player(pid: int, deck: str, effects: tuple = ()) -> Player:
    return Player(
        pid=pid,
        strategy="baseline",
        effects=effects,
        courage=0.5,
        deck=list(parse_cards(deck)),
    )


def test_bleed_and_enchant_loss_persist_in_deck_after_round():
    bleed = _baseline_player(0, "红桃9", (blessing("换血"),))
    kingdom = _baseline_player(1, "红桃5/王国")
    gold = _baseline_player(2, "黑桃6/黄金")
    plain = _baseline_player(3, "梅花2")
    play_round(0, [bleed, kingdom, gold, plain], round_index=1)
    assert bleed.deck[0].bonus == -1 and bleed.deck[0].points == 8
    assert kingdom.deck[0].enchant == "" and kingdom.deck[0].points == 5
    assert gold.deck[0].enchant == ""


def test_legacy_grants_gold_on_consecutive_faces_in_simulation():
    legacy = _baseline_player(0, "红桃J 黑桃Q", (blessing("传承"),))
    others = [_baseline_player(pid, "梅花2") for pid in (1, 2, 3)]
    play_round(0, [legacy, *others], round_index=1)
    # 顺序随机：两张肖像牌都抽到后，第二张（连续抽到肖像牌）获得附术·黄金
    gilded = [card for card in legacy.deck if card.enchant == ENCHANT_GOLD]
    assert len(gilded) == 1 and gilded[0].is_face
    assert len(legacy.deck) == 2


def test_one_becomes_three_shuffles_temp_card_in_simulation():
    player = _baseline_player(0, "红桃2", (blessing("一即为三"),))
    others = [_baseline_player(pid, "梅花K") for pid in (1, 2, 3)]
    play_round(0, [player, *others], round_index=1)
    temps = [card for card in player.deck if card.suit == "" and card.rank == "3"]
    assert temps and len(player.deck) > 1
    assert temps[0].enchant in ("", "多彩", "黄金", "回溯", "王国")


def test_kingdom_enchant_still_flagged():
    assert ENCHANT_KINGDOM == "王国"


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
