"""Regression checks for the 2026-12-22 live-display GUI red-line trim."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

AUTOMATION = Path(__file__).resolve().parents[1]
SAMPLE = AUTOMATION / "runs" / "scroll-20261220-f-t1" / "tour" / "result.json"


def _gui_module():
    spec = importlib.util.spec_from_file_location(
        "live_display_gui_under_test", AUTOMATION / "scripts" / "live_display_gui.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_timing_rows_inserts_solve_time_between_collect_and_solve_done() -> None:
    gui = _gui_module()
    result = json.loads(SAMPLE.read_text(encoding="utf-8"))
    rows = gui._timing_rows(result)
    labels = [label for label, _value in rows]
    i = labels.index("采集总耗时")
    assert labels[i + 1] == "求解耗时"
    assert labels[i + 2] == "求解完成 @"
    assert dict(rows)["求解耗时"] == f"{result['auto']['solve_s']} s"

    assert "点击时估算余量" not in labels
    assert "点击前仍为决策界面" not in labels


def test_red_struck_gui_texts_and_rows_are_removed() -> None:
    source = (AUTOMATION / "scripts" / "live_display_gui.py").read_text(encoding="utf-8")
    for removed in (
        "未抽牌堆",
        "滚动 ",
        "点击时估算余量",
        "点击前仍为决策界面",
        "模型建议",
        "iterations=",
    ):
        assert removed not in source, removed


def test_action_caption_adds_exclamation_only_for_real_actions() -> None:
    gui = _gui_module()
    assert gui._action_caption("draw") == "抽牌！"
    assert gui._action_caption("stand") == "停牌！"
    assert gui._action_caption(None) == "—"


def test_status_box_text_drops_cross_round_prefix() -> None:
    gui = _gui_module()
    assert gui._strip_cross_round_prefix("跨轮 · 等待决策界面") == "等待决策界面"
    assert gui._strip_cross_round_prefix("跨轮 · 状态检测异常，重试中") == "状态检测异常，重试中"
    assert gui._strip_cross_round_prefix("等待决策界面…") == "等待决策界面…"


def test_tangtang_sticker_asset_is_present() -> None:
    gui = _gui_module()
    assert gui.TANGTANG_IMAGE.is_file()
    assert gui.TANGTANG_IMAGE.name == "tangtang.png"


def test_auto_toggles_are_the_far_right_column_of_the_decision_bar() -> None:
    source = (AUTOMATION / "scripts" / "live_display_gui.py").read_text(encoding="utf-8")
    assert "control_bar" not in source
    block = source[source.index("def _build_decision_panel"):source.index("def _tangtang_photo")]
    assert "columns.grid_columnconfigure(4, weight=0)" in block
    assert "col4.grid(row=0, column=4" in block
    assert 'self.auto_predict_toggle.pack(anchor="w")' in block
    assert 'self.auto_click_toggle.pack(anchor="w", pady=(4, 0))' in block
    assert "self._update_control_widgets()" in block
