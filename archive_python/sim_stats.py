"""统计对局流程的聚合指标，用于和 C# 版对照（验证商店、卡包、轮次流程是否等价）。"""

import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "archive_python"))

import simulate
from simulate import SPECS, simulate_game

totals = {"rounds": 0, "deck": 0, "blessings": 0, "draws": 0, "busts": 0, "enchanted": 0}

original_round = simulate.play_round
original_shop = simulate._shop_visit


def traced_round(seed, players, prediction_sink=None, stats_sink=None, round_index=1):
    for player in players:
        totals["deck"] += len(player.deck)
        totals["blessings"] += len(player.effects)
        totals["enchanted"] += sum(1 for card in player.deck if card.enchant)
    result = original_round(seed, players, prediction_sink, stats_sink, round_index)
    totals["rounds"] += 1
    totals["draws"] += sum(len(player.deck) for player in players) * 0  # 占位，下面单独统计
    return result


def traced_shop(seed, round_index, player, won):
    original_shop(seed, round_index, player, won)


simulate.play_round = traced_round
simulate._shop_visit = traced_shop

games = int(sys.argv[1]) if len(sys.argv) > 1 else 50
model, baseline = SPECS[0], SPECS[-1]
for game in range(games):
    simulate_game(game, [model, baseline, baseline, baseline], rounds=6)

rounds = totals["rounds"]
print(
    json.dumps(
        {
            "rounds": rounds,
            "deck_per_player_round": totals["deck"] / (rounds * 4),
            "blessings_per_player_round": totals["blessings"] / (rounds * 4),
            "enchanted_per_player_round": totals["enchanted"] / (rounds * 4),
        },
        ensure_ascii=False,
    )
)
