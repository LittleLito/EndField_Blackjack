"""Per-round hidden counters maintained from successive public observations.

The screen exposes the current ``points / limit / extra / soft_aces`` and the
hand/deck, but not the three round-internal counters the solver also needs:
``guard_used`` (one of the once-per-round bust guards fired), ``limit_used``
(any draw-time limit change happened) and ``limit_triggers`` (列王 triggers used).

``RoundTracker`` keeps those counters while the cross-round loop observes one
decision screen after another.  On a new round (``turn_no == 1``) it derives
the post-deal counters; on later turns it detects which players drew and
replays that draw through the shared rule model (``tracking``) to obtain the
guard transition.  Only the hidden counters are taken from the replay: the
visible fields are always the freshly observed ones, so a mismatch in a model
approximation can never overwrite what the game shows.

Deterministic bookkeeping (not left to the approximated model):

* 列王's "hand has only face cards" is checked **after** adding the drawn card
  (verified on a real frame: round 5 t16 top had HK => +3; after drawing C2 at
  t17 the limit only gained the +2 from 忌惮).  Both the C# solver and the
  archived Python rule model were corrected to match.
* An initial deal counts as the first draw for these counters (round 5 t16:
  忌惮 +2 and 列王 +3 were already present at the first decision screen).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Iterable

from .schema import RoundView

GUARD_BLESSINGS = frozenset(("复生", "暴君", "7的挽歌", "命结"))
_WANG_NAME = "列王"
_PASSIVE_LIMIT_NAME = "忌惮"


@dataclass(frozen=True, slots=True)
class HiddenCounters:
    guard_used: bool = False
    limit_used: bool = False
    limit_triggers: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "guard_used": self.guard_used,
            "limit_used": self.limit_used,
            "limit_triggers": self.limit_triggers,
        }


def _has(view: RoundView, pid: int, name: str) -> bool:
    return any(effect.name == name for effect in view.effects.get(pid, ()))


def _all_face(hand: Iterable[Any]) -> bool:
    cards = tuple(hand)
    return bool(cards) and all(card.is_face for card in cards)


def annotate_view(view: RoundView, counters: dict[int, HiddenCounters]) -> RoundView:
    """Return a copy of ``view`` with the three hidden counters filled in."""
    players = tuple(
        replace(
            player,
            guard_used=counters[player.pid].guard_used,
            limit_used=counters[player.pid].limit_used,
            limit_triggers=counters[player.pid].limit_triggers,
        )
        if player.pid in counters
        else player
        for player in view.players
    )
    return RoundView(players, view.effects)


class RoundTracker:
    """Cross-turn tracker for ``guard_used / limit_used / limit_triggers``.

    Feed it every complete observation before solving.  Call ``observe`` with
    the board's ``turn_no``; ``turn_no == 1`` starts a fresh round.  When no
    turn number is available the tracker cannot tell that a round changed and
    only annotates the round it was started in.
    """

    def __init__(self) -> None:
        self.counters: dict[int, HiddenCounters] = {}
        self.turn_no: int | None = None
        self.round_no: int | None = None
        self.last_view: RoundView | None = None
        self.warnings: list[str] = []
        self.history: list[dict[str, Any]] = []
        self._started_mid_round = False
        self._transitions = 0

    # ---------------------------------------------------------------- reset --
    def reset(self) -> None:
        self.counters = {}
        self.turn_no = None
        self.round_no = None
        self.last_view = None
        self._started_mid_round = False

    # ------------------------------------------------------------- observing --
    def observe(
        self,
        view: RoundView,
        *,
        turn_no: int | None = None,
        round_no: int | None = None,
    ) -> RoundView:
        """Annotate ``view`` with tracked hidden counters and update the state.

        The returned view is always built from the freshly observed visible
        fields; only the three hidden counters are replaced.
        """
        turn = int(turn_no) if turn_no is not None else None
        if turn is not None:
            self.round_no = int(round_no) if round_no is not None else self.round_no

        # A turn number going backwards means a round boundary whose turn-1
        # observation was lost (e.g. an OCR failure); start over rather than
        # replaying across rounds.  round_no itself is OCR-noisy and unused.
        turn_went_back = (
            turn is not None
            and self.turn_no is not None
            and turn < self.turn_no
        )
        is_new_round = self.last_view is None or turn_went_back or (turn is not None and turn == 1)
        if is_new_round:
            self._start_new_round(view, turn=turn)
            return self._remember(view)

        # A repeated observation of the same decision screen: just annotate.
        if turn is not None and self.turn_no is not None and turn == self.turn_no:
            return annotate_view(view, self.counters)

        # Same round, next turn (or an explicitly advanced observation).
        if turn is not None and self.turn_no is not None and turn > self.turn_no + 1:
            self.warnings.append(
                f"回合号从 {self.turn_no} 跳到 {turn}：中间的抽牌不可见，隐藏计数可能滞后"
            )
        self._advance(self.last_view, view)
        if turn is not None:
            self.turn_no = turn
        return self._remember(view)

    def _remember(self, view: RoundView) -> RoundView:
        annotated = annotate_view(view, self.counters)
        self.last_view = annotated
        self.history.append(
            {
                "turn_no": self.turn_no,
                "round_no": self.round_no,
                "counters": {str(pid): item.to_dict() for pid, item in self.counters.items()},
            }
        )
        # Bound the in-memory evidence list during very long games.
        if len(self.history) > 200:
            del self.history[:-200]
        return annotated

    def _start_new_round(self, view: RoundView, *, turn: int | None) -> None:
        self.counters = {
            player.pid: HiddenCounters(
                guard_used=False,
                limit_used=_limit_changed_at_round_start(view, player.pid),
                limit_triggers=(
                    1
                    if _has(view, player.pid, _WANG_NAME) and _all_face(player.hand)
                    else 0
                ),
            )
            for player in view.players
        }
        self.turn_no = turn
        self._started_mid_round = turn is not None and turn > 1
        self._transitions = 0
        if self._started_mid_round:
            self.warnings.append(
                f"从第 {turn} 回合开始跟踪，之前回合的隐藏计数未知；guard_used/limit_triggers 按 0 起点处理"
            )

    # -------------------------------------------------------------- advance --
    def _advance(self, previous: RoundView, current: RoundView) -> None:
        """Update counters for one resolved turn (after a click)."""
        self._transitions += 1
        counters = dict(self.counters)
        drawers = [
            pid
            for pid in counters
            if previous.player(pid).status == "active"
            and current.player(pid).status != "stand"
        ]
        if not drawers:
            return

        for pid in drawers:
            state = counters[pid]
            outcome = _infer_draw(previous, current, pid, drawers)
            if outcome is not None:
                state = replace(
                    state,
                    guard_used=state.guard_used or bool(outcome[0]),
                )
            # 列王: check the hand **after** adding the drawn card.
            if _has(previous, pid, _WANG_NAME) and _all_face(current.player(pid).hand):
                state = replace(state, limit_triggers=min(3, state.limit_triggers + 1))
            counters[pid] = state

        # The visible limit is authoritative.  A limit change from any draw
        # this round means limit_used for the approximation branch.
        for pid in counters:
            before = previous.player(pid).limit
            after = current.player(pid).limit
            if after != before:
                counters[pid] = replace(counters[pid], limit_used=True)

        self.counters = counters

    # --------------------------------------------------------------- export --
    def snapshot(self) -> dict[str, Any]:
        return {
            "turn_no": self.turn_no,
            "round_no": self.round_no,
            "started_mid_round": self._started_mid_round,
            "warnings": list(self.warnings),
            "counters": {str(pid): item.to_dict() for pid, item in self.counters.items()},
        }

    def to_dict(self) -> dict[str, Any]:
        return self.snapshot()

    def export_state(self) -> dict[str, Any]:
        """Full serializable state (incl. last view) for cross-process reuse.

        The client-driven cross-round runner starts a fresh subprocess for every
        decision; saving this under the run's loop directory keeps the hidden
        counters continuous from one decision screen to the next.
        """
        return {
            "version": 1,
            **self.snapshot(),
            "last_view": self.last_view.to_wire() if self.last_view is not None else None,
        }

    @classmethod
    def from_state(cls, data: dict[str, Any]) -> "RoundTracker":
        tracker = cls()
        tracker.round_no = data.get("round_no")
        tracker.turn_no = data.get("turn_no")
        tracker._started_mid_round = bool(data.get("started_mid_round", False))
        tracker.warnings = [str(item) for item in data.get("warnings") or []]
        tracker.counters = {
            int(pid): HiddenCounters(
                guard_used=bool(item.get("guard_used", False)),
                limit_used=bool(item.get("limit_used", False)),
                limit_triggers=int(item.get("limit_triggers", 0)),
            )
            for pid, item in (data.get("counters") or {}).items()
        }
        last_view = data.get("last_view")
        tracker.last_view = RoundView.from_wire(last_view) if last_view else None
        return tracker


# ------------------------------------------------------------------ helpers --
def _limit_changed_at_round_start(view: RoundView, pid: int) -> bool:
    """Whether the first deal already changed this player's limit.

    Compare the observed (post-deal) limit with the round-start formula.  The
    formula is the same one the solver uses; a failure (e.g. unknown suit for
    a choice blessing) simply leaves the flag false instead of guessing.
    """
    try:
        from . import tracking

        player = view.player(pid)
        deck = tuple(player.known_deck) + tuple(player.hand)
        effects, _ = tracking.resolve_engine_effects(
            view.effects.get(pid, ()), deck, pid=pid
        )
        engine_cards = [tracking._to_engine_card(card) for card in deck]
        base_limit, _ = tracking.engine_effects.round_start_modifiers(
            effects, engine_cards
        )
        return int(player.limit) != int(base_limit)
    except Exception:  # noqa: BLE001 - diagnostics must never drop a live observation
        return False


def _display_equal(outcome_card: Any, observed: Any) -> bool:
    """Compare a replayed drawn card by effective points + suit.

    The OCR hand page occasionally loses an enchant on the freshly drawn card
    (and 传承/王国/黄金 can legitimately change it), so enchant is deliberately
    not part of this key.  ``points`` is what the solver charges for the card.
    """
    if outcome_card is None or observed is None:
        return False
    try:
        return int(outcome_card.points) == int(observed.points) and str(
            outcome_card.suit
        ) == str(observed.suit)
    except Exception:  # noqa: BLE001
        return False


def _infer_draw(
    previous: RoundView,
    current: RoundView,
    pid: int,
    drawers: list[int],
) -> tuple[bool, Any] | None:
    """Replay which card ``pid`` drew, using the previous known deck.

    Returns ``(guard_used, outcome)`` for the best candidate.  We only use the
    guard flag from this replay; the visible fields are freshly observed.
    """
    try:
        from . import tracking

        player = previous.player(pid)
        observed = current.player(pid)
        after = observed.hand[-1] if observed.hand else None
        if after is None:
            return None

        # Actual rule: 忌惮 fires when its *holder* draws (not on every active
        # holder's every draw).  Only same-turn drawers can trigger it.
        passive = 0
        for other in drawers:
            if other != pid and _has(previous, other, _PASSIVE_LIMIT_NAME):
                passive += 2

        engine_player = tracking._to_engine_state(player)
        node = tracking.engine.root_node(engine_player)
        effects, _ = tracking.resolve_engine_effects(
            previous.effects.get(pid, ()), player.known_deck, pid=pid
        )
        table = tracking.engine_effects.draw_table(effects)

        best: tuple[int, Any] | None = None
        for card in player.known_deck:
            outcome = tracking.engine_effects.apply_draw(
                node,
                tracking._to_engine_card(card),
                table,
                effects,
                engine_player,
                passive_limit=passive,
            )
            if not _display_equal(outcome.card, after):
                continue
            predicted = (
                int(outcome.points),
                int(outcome.limit),
                int(outcome.extra),
                int(outcome.soft_aces),
                bool(outcome.busted),
            )
            target = (
                int(observed.points),
                int(observed.limit),
                int(observed.extra),
                int(observed.soft_aces),
                observed.status == "bust",
            )
            distance = sum(1 for left, right in zip(predicted, target) if left != right)
            if best is None or distance < best[0]:
                best = (distance, outcome)

        if best is None:
            return None
        return bool(best[1].guard_used), best[1]
    except Exception:  # noqa: BLE001 - tracking is best-effort, never fatal
        return None


__all__ = ["HiddenCounters", "RoundTracker", "annotate_view"]
