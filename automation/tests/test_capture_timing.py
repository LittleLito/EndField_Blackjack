"""+30% interface dwell defaults and adaptive two-frame stability capture."""

from __future__ import annotations

import numpy as np

from endfield_autotest import collector


class _FakeSession:
    def __init__(self, frames):
        self.frames = list(frames)
        self.calls = 0

    def capture(self):
        index = min(self.calls, len(self.frames) - 1)
        self.calls += 1
        return self.frames[index]


def test_interface_dwell_defaults_are_about_thirty_percent_longer() -> None:
    assert collector.DEFAULT_OPEN_WAIT >= 0.4 * 1.3 - 1e-9
    assert collector.DEFAULT_TAB_WAIT >= 0.2 * 1.3 - 1e-9
    assert collector.DEFAULT_CLOSE_WAIT >= 0.15 * 1.3 - 1e-9
    assert collector.BLESSING_SCROLL_SETTLE >= 0.30 * 1.3 - 1e-9
    assert (collector.DEFAULT_OPEN_WAIT, collector.DEFAULT_TAB_WAIT, collector.DEFAULT_CLOSE_WAIT) == (0.52, 0.26, 0.20)
    assert collector.BLESSING_SCROLL_SETTLE == 0.40


def test_capture_page_settled_waits_for_two_matching_frames(monkeypatch) -> None:
    zero = np.zeros((80, 80, 3), dtype=np.uint8)
    moving = zero.copy()
    moving[0:20, 0:20] = 255
    stable = moving.copy()
    session = _FakeSession([zero, moving, stable])
    slept: list[float] = []
    monkeypatch.setattr(collector.time, "sleep", lambda seconds: slept.append(seconds))
    image, extra = collector.capture_page_settled(
        session, wait_first=0.1, roi=(0, 0, 40, 40), max_extra=1.0, step=0.05
    )
    assert session.calls == 3  # initial + moving probe + stable probe
    assert np.array_equal(image, stable)
    assert slept[0] == 0.1 and 0.05 in slept
    assert extra >= 0


def test_capture_page_settled_accepts_immediately_when_static(monkeypatch) -> None:
    zero = np.zeros((80, 80, 3), dtype=np.uint8)
    session = _FakeSession([zero, zero, zero])
    monkeypatch.setattr(collector.time, "sleep", lambda _seconds: None)
    image, _extra = collector.capture_page_settled(
        session, wait_first=0.0, roi=(0, 0, 40, 40), max_extra=1.0, step=0.0
    )
    assert session.calls == 2
    assert np.array_equal(image, zero)
