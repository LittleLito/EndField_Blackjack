from __future__ import annotations

import pytest

from endfield_autotest.schema import Card, EffectSpec, PlayerState, RoundView, ValidationError
from endfield_autotest.tracking import diff_states, update_draw, update_turn_draws


def C(text: str) -> Card:
    return Card.from_compact(text)


def make_view(p0: dict, effects: dict | None = None) -> RoundView:
    players = [PlayerState(pid=0, **p0)]
    for pid in range(1, 4):
        players.append(PlayerState(pid=pid, known_deck=(C("C4"),), deck_count=1))
    base_effects = {0: (), 1: (), 2: (), 3: ()}
    base_effects.update(effects or {})
    return RoundView(tuple(players), base_effects)


def replace_p0(view: RoundView, p0: PlayerState) -> RoundView:
    return RoundView((p0, *view.players[1:]), view.effects)


def test_simple_draw_moves_card_and_updates_points() -> None:
    view = make_view(dict(known_deck=(C("S7"), C("H2")), points=0, hand=()))
    update = update_draw(view, 0, C("S7"))
    assert update.after.points == 7
    assert update.after.hand == (C("S7"),)
    assert update.after.known_deck == (C("H2"),)
    assert update.after.deck_count == 1
    assert update.after.soft_aces == 0
    assert update.after.status == "active"
    assert update.after.guard_used is False


def test_ace_softens_and_then_drops_when_busting() -> None:
    view = make_view(
        dict(
            points=8, hand=(C("H8"),),
            known_deck=(C("SA"), C("D3"), C("C2")),
        )
    )
    first = update_draw(view, 0, C("SA"))
    assert first.after.points == 19 and first.after.soft_aces == 1
    second = update_draw(replace_p0(view, first.after), 0, C("D3"))
    assert second.after.points == 12
    assert second.after.soft_aces == 0
    assert second.after.status == "active"


def test_bust_sets_status_and_keeps_points() -> None:
    view = make_view(
        dict(
            points=20, hand=(C("H10"), C("HK")),
            known_deck=(C("SK"), C("D2")),
        )
    )
    update = update_draw(view, 0, C("SK"))
    assert update.after.points == 30
    assert update.after.status == "bust"
    assert update.after.hand[-1] == C("SK")


def test_effect_replay_uses_explicit_suit_choice() -> None:
    view = make_view(
        dict(points=0, hand=(), known_deck=(C("H5"), C("S5"), C("D2"))),
        effects={0: (EffectSpec("“壮大”", ("H",)),)},
    )
    first = update_draw(view, 0, C("H5"))
    assert first.after.points == 5
    assert first.after.limit == 22  # 21 + 1 for the chosen heart
    assert first.after.limit_used is True
    second = update_draw(replace_p0(view, first.after), 0, C("S5"))
    assert second.after.points == 10
    assert second.after.limit == 22  # spade is not the chosen suit


def test_suit_choice_missing_falls_back_with_warning() -> None:
    view = make_view(
        dict(points=0, hand=(), known_deck=(C("H5"), C("H6"), C("S5"), C("D2"))),
        effects={0: (EffectSpec("“壮大”"),)},
    )
    update = update_draw(view, 0, C("H5"))
    assert any("未提供已选花色" in warning for warning in update.warnings)
    # H is the unambiguous majority suit
    assert update.after.limit == 22


def test_update_turn_draws_updates_each_player_independently() -> None:
    view = make_view(dict(known_deck=(C("S7"), C("H2")), points=0, hand=()))
    updated, updates = update_turn_draws(view, {0: C("S7"), 1: C("C4")})
    assert len(updates) == 2
    assert updated.player(0).points == 7
    assert updated.player(1).points == 4
    assert updated.player(1).hand == (C("C4"),)
    assert updated.player(0).known_deck == (C("H2"),)


def test_partial_deck_accepts_unknown_draw_with_warning() -> None:
    view = make_view(dict(points=0, hand=(), known_deck=(), deck_count=5))
    update = update_draw(view, 0, C("S7"))
    assert update.after.deck_count == 4
    assert update.after.known_deck == ()
    assert update.after.points == 7
    assert update.warnings


def test_inconsistent_draw_is_rejected() -> None:
    view = make_view(dict(known_deck=(C("S7"), C("H2")), points=0, hand=()))
    with pytest.raises(ValidationError, match="不在 pid 0 的完整已知牌库"):
        update_draw(view, 0, C("DK"))


def test_diff_states_reports_screen_mismatch() -> None:
    view = make_view(dict(known_deck=(C("S7"), C("H2")), points=0, hand=()))
    predicted = update_draw(view, 0, C("S7")).after
    observed = PlayerState(
        pid=0, known_deck=predicted.known_deck, deck_count=1, hand=predicted.hand,
        points=9, limit=21,
    )
    diffs = diff_states(predicted, observed)
    assert any("points" in diff for diff in diffs)
