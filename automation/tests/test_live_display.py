"""Tests for the live-display feed (current snapshot + finalized history)."""

from __future__ import annotations

import json
from pathlib import Path

from endfield_autotest import live_display as feed

AUTOMATION = Path(__file__).resolve().parents[1]
SAMPLE = AUTOMATION / "runs" / "scroll-20261220-f-t1" / "tour" / "result.json"


def test_waiting_then_final_snapshot_and_history(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ENDFIELD_LIVE_DISPLAY_DIR", str(tmp_path / "live-display"))
    assert feed.publish_waiting("run-test", note="等待决策界面", iteration=1, total_iterations=3)
    current = json.loads(feed.current_path().read_text(encoding="utf-8"))
    assert current["phase"] == "waiting" and current["result"] is None
    assert current["iteration"] == 1 and current["total_iterations"] == 3

    result = json.loads(SAMPLE.read_text(encoding="utf-8"))
    assert feed.publish_result(result, "ready")
    assert feed.publish_result(result, "clicked", history=True)
    current = json.loads(feed.current_path().read_text(encoding="utf-8"))
    assert current["phase"] == "clicked"
    assert current["result"]["run_id"] == result["run_id"]
    assert current["result"]["auto"]["clicked"]
    lines = feed.history_path().read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    item = json.loads(lines[0])
    assert item["phase"] == "clicked" and item["result"]["auto"]["clicked"]


def test_error_snapshot_does_not_break_feed(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("ENDFIELD_LIVE_DISPLAY_DIR", str(tmp_path / "live-display"))
    assert feed.publish_error("run-err", "未在 35 秒内等到决策界面", history=False)
    current = json.loads(feed.current_path().read_text(encoding="utf-8"))
    assert current["phase"] == "error" and "35" in current["note"]
    assert not feed.history_path().exists()
