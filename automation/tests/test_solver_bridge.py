from __future__ import annotations

import json
import os
import statistics
from pathlib import Path

import pytest

from endfield_autotest.bridge import SolverClient, ensure_solver
from endfield_autotest.offline import OfflineSettings, run_offline
from endfield_autotest.offline import view_to_schema  # noqa: F401 - re-export exercised indirectly
from endfield_autotest.schema import (
    Card,
    DecisionRequest,
    DecisionResponse,
    PlayerState,
    RoundView,
    initial_beliefs,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = PROJECT_ROOT / "cases.json"


@pytest.fixture(scope="session")
def solver_exe() -> Path:
    return ensure_solver(build_if_missing=True)


def _case_to_view(case: dict) -> RoundView:
    wire = {
        "view": [
            {**{k: v for k, v in state.items() if k != "deck"}, "known_deck": state["deck"]}
            for state in case["view"]
        ],
        "effects": case["effects"],
    }
    return RoundView.from_wire(wire)


def test_json_decision_server_matches_exported_spec_case(solver_exe: Path) -> None:
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    case = next(item for item in cases if item["kind"] == "model")
    view = _case_to_view(case)
    with SolverClient(solver_exe) as client:
        response = client.decide(view, observer_pid=0, mode="equilibrium", request_id="pytest-case")
    assert response.ok
    assert response.action == case["expected"]["action"]
    assert response.value_if_stand == pytest.approx(case["expected"]["value_if_stand"], abs=1e-9)
    assert response.value_if_draw == pytest.approx(case["expected"]["value_if_draw"], abs=1e-9)
    assert response.value == pytest.approx(max(response.value_if_stand, response.value_if_draw))


def test_modes_baseline_mixture_blend(solver_exe: Path) -> None:
    case = next(item for item in json.loads(CASES_PATH.read_text(encoding="utf-8")) if item["kind"] == "model")
    view = _case_to_view(case)
    with SolverClient(solver_exe) as client:
        baseline = client.decide(view, mode="baseline", request_id="pytest-baseline")
        assert baseline.action in ("draw", "stand")
        assert baseline.value_if_stand == 0.0
        mixture = client.decide(
            view, mode="mixture", beliefs=initial_beliefs(0), request_id="pytest-mixture"
        )
        assert mixture.action in ("draw", "stand")
        assert mixture.value is not None and 0.0 <= mixture.value <= 1.0 + 1e-9
        blend = client.decide(view, mode="blend", courage=0.5, request_id="pytest-blend")
        assert blend.action in ("draw", "stand")


def test_update_beliefs_returns_normalised_posteriors(solver_exe: Path) -> None:
    case = next(item for item in json.loads(CASES_PATH.read_text(encoding="utf-8")) if item["kind"] == "model")
    view = _case_to_view(case)
    with SolverClient(solver_exe) as client:
        beliefs = client.update_beliefs(
            view, {1: "draw", 2: "stand", 3: "draw"}, observer_pid=0, beliefs=initial_beliefs(0)
        )
    assert set(beliefs) == {1, 2, 3}
    for weights in beliefs.values():
        assert sum(weights.values()) == pytest.approx(1.0)
        assert all(0.0 <= weight <= 1.0 for weight in weights.values())


def test_offline_harness_end_to_end(tmp_path: Path) -> None:
    store, report, markdown = run_offline(
        OfflineSettings(
            games=1,
            rounds=1,
            seed_start=0,
            arms=("model", "baseline"),
            run_id="pytest-offline",
            runs_root=tmp_path,
        )
    )
    assert store.events_path.exists()
    assert report["decisions"] > 0
    assert {event["kind"] for event in map(json.loads, store.events_path.read_text(encoding="utf-8").splitlines())} >= {
        "decision", "round_result"
    }
    assert report["arms"]["model"]["decisions"] == report["decisions"]
    assert report["arms"]["model"]["win_share_mean"] is not None
    assert "各评测臂" in markdown


def test_live_budget_keeps_exact_tree_for_yijisan_combo(solver_exe: Path) -> None:
    """124337 round 6 t19: 一即为三+双生子+命结 exact tree (~1.17M edges) must not
    silently fall back to the with-replacement approximation (which froze the
    limit/extra accumulation and flipped the decision to stand)."""
    runs = Path(__file__).resolve().parents[1] / "runs"
    request_path = runs / "cross-round-20261221-124337-t19" / "events.jsonl"
    if not request_path.is_file():
        pytest.skip("saved frame not present")
    events = [json.loads(line) for line in request_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    request = next(e for e in events if e.get("kind") == "decision")["request"]
    view = RoundView.from_wire(request)
    with SolverClient(solver_exe) as client:
        response = client.decide(view, observer_pid=0, mode="equilibrium", request_id="pytest-t19")
    assert response.ok
    assert response.action == "draw"
    assert response.value_if_draw is not None and response.value_if_draw > 0.9
    assert response.value_if_stand is not None and response.value_if_stand < 0.05
