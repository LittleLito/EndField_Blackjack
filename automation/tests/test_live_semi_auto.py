from __future__ import annotations

import json
from pathlib import Path

from endfield_autotest.__main__ import main

AUTOMATION_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = AUTOMATION_ROOT / "examples" / "observation.example.json"


def test_semi_auto_recommend_record_round_and_report(tmp_path: Path, capsys) -> None:
    run_id = "pytest-live"
    code = main(
        [
            "recommend",
            "--observation", str(EXAMPLE),
            "--run-id", run_id,
            "--runs-root", str(tmp_path),
            "--game-id", "pytest-live-0",
            "--round-no", "1",
            "--turn-no", "1",
        ]
    )
    assert code == 0
    output = capsys.readouterr().out
    assert "建议:" in output
    events_path = tmp_path / run_id / "events.jsonl"
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    decision = next(event for event in events if event["kind"] == "decision")
    assert decision["request"]["observer_pid"] == 0
    assert decision["chosen_action"] is None
    assert decision["response"]["action"] in ("draw", "stand")

    code = main(
        [
            "record-round",
            "--run-id", run_id,
            "--runs-root", str(tmp_path),
            "--game-id", "pytest-live-0",
            "--round-no", "1",
            "--win-share", "1.0",
            "--score", "21",
            "--draws", "2",
        ]
    )
    assert code == 0
    code = main(["evaluate", str(tmp_path / run_id), "--save"])
    assert code == 0
    assert (tmp_path / run_id / "report.md").is_file()
    report = json.loads((tmp_path / run_id / "report.json").read_text(encoding="utf-8"))
    assert report["decisions"] == 1
    assert report["calibration"]["n"] == 1
    assert report["calibration"]["realized_mean"] == 1.0
