"""Points-modifier semantics confirmed from the live 7的引力 deck history.

The game only shows the *effective* number on a card face (no separate base
rank / bonus badge): after 7的引力 the deck row literally shows 7 where a
6♦ used to be.  On a real run a 5♦ moved 5→6→7 over two shop activations and
then stayed at 7, so 7的引力 is evaluated on **current points**, not on the
printed base value.  The collector therefore treats the OCR number as the
current effective point (rank = shown number, bonus = 0) instead of inventing
a base rank, and the rule model was corrected to match.
"""

from __future__ import annotations

import random
import sys

from endfield_autotest import tracking  # noqa: F401 - puts archive_python on sys.path
import effects as engine_effects
import round_dp as engine_round


def _cards():
    return list(engine_round.parse_cards("方片5 方片6 方片8 红桃7 黑桃A 梅花K 红桃10"))


def test_value_shift_uses_current_points_and_stops_at_seven() -> None:
    deck = _cards()
    rng = random.Random(0)
    engine_effects.apply_ops(("value_shift",), rng, deck)
    assert [(c.rank, c.points) for c in deck] == [
        ("5", 6), ("6", 7), ("8", 7), ("7", 7), ("A", 11), ("K", 10), ("10", 9),
    ]
    engine_effects.apply_ops(("value_shift",), rng, deck)
    # 5→6→7; anything already at 7 does not become 8 or 6.
    assert [(c.rank, c.points) for c in deck] == [
        ("5", 7), ("6", 7), ("8", 7), ("7", 7), ("A", 11), ("K", 10), ("10", 8),
    ]
    engine_effects.apply_ops(("value_shift",), rng, deck)
    # 10→9→8→7: every number keeps moving toward 7 and stops there.
    assert [(c.rank, c.points) for c in deck] == [
        ("5", 7), ("6", 7), ("8", 7), ("7", 7), ("A", 11), ("K", 10), ("10", 7),
    ]
