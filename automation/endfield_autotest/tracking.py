"""Shadow state tracking from observed draws.

The live UI may show current points/limit/extra but not the per-round counters
``guard_used / limit_used / limit_triggers`` (or may not expose the full hand
in one place). Given a previous public state and the card a player drew, this
module replays the workspace's rule model (``effects.apply_draw``) to predict
the new state and counters. The caller can then reconcile the prediction with
whatever the screen displays.

This is a rule-replay helper, not a second solver: it deliberately reuses
``effects.apply_draw`` and the canonical 55-blessing catalog.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[2]
for _path in (PROJECT_ROOT, PROJECT_ROOT / "archive_python"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import effects as engine_effects  # noqa: E402
import round_dp as engine  # noqa: E402

from .schema import Card, EffectSpec, PlayerState, RoundView, ValidationError  # noqa: E402

_BY_NAME = {effect.name: effect for effect in engine_effects.CATALOG}


@dataclass(frozen=True)
class DrawUpdate:
    pid: int
    card: Card
    before: PlayerState
    after: PlayerState
    predicted: dict[str, Any]
    warnings: tuple[str, ...] = ()


def _to_engine_card(card: Card) -> Any:
    return engine.Card(card.rank, card.suit, card.enchant, card.bonus)


def _to_engine_state(state: PlayerState) -> Any:
    return engine.PlayerState.of(
        state.pid,
        known_deck=tuple(_to_engine_card(card) for card in state.known_deck),
        deck_count=state.deck_count,
        hand=tuple(_to_engine_card(card) for card in state.hand),
        limit=state.limit,
        extra=state.extra,
        status=state.status,
        points=state.points,
        soft_aces=state.soft_aces,
        guard_used=state.guard_used,
        limit_used=state.limit_used,
        limit_triggers=state.limit_triggers,
    )


def resolve_engine_effects(
    specs: Sequence[EffectSpec], known_deck: Sequence[Card], *, pid: int = 0
) -> tuple[tuple[Any, ...], tuple[str, ...]]:
    """Map schema EffectSpecs to engine Effect objects with explicit suit choices."""
    resolved: list[Any] = []
    warnings: list[str] = []
    deck = tuple(_to_engine_card(card) for card in known_deck)
    for spec in specs:
        base = _BY_NAME.get(spec.name)
        if base is None:
            raise ValidationError(f"模型中找不到祝福: {spec.name}")
        if base.needs_suit_choice:
            if spec.suits:
                resolved.append(replace(base, suits=tuple(spec.suits)))
            else:
                chosen = engine_effects.chosen_suit(base, deck)
                resolved.append(replace(base, suits=(chosen,)))
                warnings.append(
                    f"pid {pid} 的 {spec.name} 未提供已选花色；回退为牌库多数花色 {chosen}"
                )
        else:
            resolved.append(base)
    return tuple(resolved), tuple(warnings)


def update_draw(view: RoundView, pid: int, card: Card) -> DrawUpdate:
    """Apply one observed draw for ``pid`` and return the predicted new state.

    Only *one player's* state is changed. If a card is not present in a fully
    known deck, a ValidationError is raised (that would mean the observation or
    the previous state was wrong). When the deck is only partially known, the
    card may legitimately be unknown: the known list is left unchanged and
    ``deck_count`` is decremented.
    """
    if pid not in view.effects:
        raise ValidationError(f"effects 缺少玩家 {pid}")
    me = view.player(pid)
    if me.status != "active":
        raise ValidationError(f"pid {pid} 状态为 {me.status}，不能再抽牌")
    if card not in me.hand and card not in me.known_deck:
        # A card can be an observed draw even if the prior known_deck snapshot
        # was incomplete, but it cannot already be in hand.
        pass
    if card in me.hand:
        raise ValidationError(f"抽到的牌 {card} 已在 pid {pid} 手牌中，观察有误")

    known = list(me.known_deck)
    deck_was_complete = len(me.known_deck) == me.deck_count
    warnings: list[str] = []
    if card in known:
        known.remove(card)
    else:
        if deck_was_complete:
            raise ValidationError(
                f"抽到的牌 {card} 不在 pid {pid} 的完整已知牌库中（共 {len(known)} 张）"
            )
        warnings.append(f"抽到的牌 {card} 不在已知牌库子集中，按未知牌处理（仅减少牌库总数）")
    if me.deck_count <= 0:
        raise ValidationError(f"pid {pid} 牌库为空但观察到抽牌")

    engine_me = _to_engine_state(me)
    engine_card = _to_engine_card(card)
    resolved, suit_warnings = resolve_engine_effects(view.effects[pid], me.known_deck, pid=pid)
    warnings.extend(suit_warnings)
    table = engine_effects.draw_table(resolved)
    outcome = engine_effects.apply_draw(
        engine.root_node(engine_me),
        engine_card,
        table,
        resolved,
        engine_me,
    )

    new_state = PlayerState(
        pid=pid,
        known_deck=tuple(known),
        deck_count=me.deck_count - 1,
        hand=me.hand + (card,),
        points=outcome.points,
        limit=outcome.limit,
        extra=outcome.extra,
        status="bust" if outcome.busted else "active",
        soft_aces=outcome.soft_aces,
        guard_used=outcome.guard_used,
        limit_used=outcome.limit_used,
        limit_triggers=outcome.limit_triggers,
    )
    predicted = {
        "points": outcome.points,
        "limit": outcome.limit,
        "extra": outcome.extra,
        "soft_aces": outcome.soft_aces,
        "status": new_state.status,
        "guard_used": outcome.guard_used,
        "limit_used": outcome.limit_used,
        "limit_triggers": outcome.limit_triggers,
    }
    return DrawUpdate(pid, card, me, new_state, predicted, tuple(warnings))


def update_turn_draws(view: RoundView, draws: Mapping[int, Card]) -> tuple[RoundView, list[DrawUpdate]]:
    """Apply the draws observed in one turn (one card per drawing player)."""
    players = list(view.players)
    updates: list[DrawUpdate] = []
    for pid in sorted(draws):
        current = RoundView(tuple(players), view.effects)
        update = update_draw(current, pid, draws[pid])
        updates.append(update)
        players = [update.after if player.pid == pid else player for player in players]
    return RoundView(tuple(players), view.effects), updates


def diff_states(
    predicted: PlayerState,
    observed: PlayerState,
    *,
    fields: Sequence[str] = (
        "points", "limit", "extra", "soft_aces", "status",
        "guard_used", "limit_used", "limit_triggers",
    ),
    compare_hand: bool = True,
    compare_deck: bool = True,
) -> list[str]:
    """Return human-readable differences between predicted and screen-observed state."""
    diffs: list[str] = []
    for field in fields:
        left, right = getattr(predicted, field), getattr(observed, field)
        if left != right:
            diffs.append(f"{field}: 预测={left!r} 观测={right!r}")
    if compare_hand and predicted.hand != observed.hand:
        diffs.append(
            "hand: 预测=["
            + " ".join(card.to_compact() for card in predicted.hand)
            + "] 观测=["
            + " ".join(card.to_compact() for card in observed.hand)
            + "]"
        )
    if compare_deck and predicted.known_deck != observed.known_deck:
        diffs.append(
            f"known_deck: 预测 {len(predicted.known_deck)} 张，观测 {len(observed.known_deck)} 张"
        )
    if predicted.deck_count != observed.deck_count:
        diffs.append(f"deck_count: 预测={predicted.deck_count} 观测={observed.deck_count}")
    return diffs


__all__ = [
    "DrawUpdate",
    "diff_states",
    "resolve_engine_effects",
    "update_draw",
    "update_turn_draws",
]
