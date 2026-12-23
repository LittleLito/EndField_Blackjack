r"""Real-time GUI for verifying live 巫数乱斗 observation, enchantments and C# decisions.

Usage:
    .\.venv\Scripts\python.exe scripts\live_display_gui.py
    .\.venv\Scripts\python.exe scripts\live_display_gui.py --feed-dir runs\my_feed

The collector publishes snapshots to ``automation/runs/live-display/current.json``
and appends finalized decisions to ``history.jsonl``.  This GUI only reads those
files and never talks to the game; it refreshes whenever a new snapshot arrives.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

import tkinter as tk
from tkinter import ttk

HERE = Path(__file__).resolve()
AUTOMATION = HERE.parents[1]
if str(AUTOMATION) not in sys.path:
    sys.path.insert(0, str(AUTOMATION))

from endfield_autotest.schema import Card, SUIT_NAMES  # noqa: E402
from endfield_autotest.controls import (  # noqa: E402
    AutomationControls,
    controls_path,
    load_controls,
    save_controls,
    toggle_controls,
)

APP_TITLE = "巫数乱斗 · 实机采集监视器"
# Palette (dark, game-like)
BG = "#0c121a"
PANEL = "#151f2b"
PANEL_ALT = "#1b2939"
HEADER_BG = "#101a25"
LINE = "#2c3d52"
TEXT = "#e8f0f8"
MUTED = "#8fa2b8"
ACCENT = "#55c8ff"
GREEN = "#42d392"
YELLOW = "#ffcc66"
RED = "#ff7777"
PURPLE = "#b795ff"

SEAT_ORDER = ((0, "self", "我方"), (1, "left", "左家"), (2, "top", "上家"), (3, "right", "右家"))
SUIT_SYMBOL = {"S": "♠", "H": "♥", "C": "♣", "D": "♦"}
SUIT_ORDER = ("S", "H", "C", "D")
ENCHANT_STYLE = {
    "": ("#1f3043", "#344b63", "#e8f1fb"),
    "多彩": ("#493573", "#b38cff", "#ffeaff"),
    "黄金": ("#6a4d0d", "#ffd166", "#fff5d4"),
    "回溯": ("#465569", "#b8c8dc", "#f3f8ff"),
    "王国": ("#164b68", "#75d7ff", "#e2faff"),
}
STATUS_STYLE = {
    "active": ("进行中", "#143b2d", GREEN),
    "stand": ("停牌", "#4b3a12", YELLOW),
    "bust": ("爆牌", "#4c2020", RED),
}
PHASE_STYLE = {
    "waiting": ("等待决策界面…", "#4b3b15", YELLOW),
    "collecting": ("采集中…", "#123b4c", ACCENT),
    "ready": ("采集完成，等待求解", "#123b4c", ACCENT),
    "decision": ("模型已求解", "#123b4c", ACCENT),
    "clicked": ("已点击执行", "#143b2d", GREEN),
    "error": ("未点击 / 错误", "#4c2020", RED),
}
ACTION_CN = {"draw": "抽牌", "stand": "停牌", None: "—"}
TANGTANG_IMAGE = AUTOMATION / "resources" / "tangtang.png"
TANGTANG_SIZE = 96


def _action_caption(action: Any) -> str:
    """Large action caption: 抽牌！ / 停牌！ (unknown/None stays —)."""
    caption = ACTION_CN.get(action, "—")
    return f"{caption}！" if action in ("draw", "stand") else caption


def _strip_cross_round_prefix(text: str) -> str:
    """The status box no longer carries the useless “跨轮 · ” prefix."""
    text = str(text or "")
    for prefix in ("跨轮 · ", "跨轮· ", "跨轮 ·", "跨轮·"):
        if text.startswith(prefix):
            return text[len(prefix):].lstrip()
    return text


def _font(size: int, bold: bool = False) -> tuple[str, int, str] | tuple[str, int]:
    return ("Microsoft YaHei UI", size, "bold") if bold else ("Microsoft YaHei UI", size)


def _short_time(iso: Any) -> str:
    text = str(iso or "")
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%H:%M:%S")
    except Exception:
        return text[-8:] if len(text) >= 8 else text


def _decode_card(value: Any) -> dict[str, Any] | None:
    try:
        card = Card.from_wire(value) if isinstance(value, (list, tuple)) else value
        return {"rank": card.rank, "suit": card.suit, "enchant": card.enchant, "bonus": card.bonus}
    except Exception:
        return None


def _pct(value: Any) -> str:
    try:
        number = float(value)
    except Exception:
        return "—"
    return f"{number * 100:.2f}%"


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _load_history(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except Exception:
                continue
            if isinstance(item, dict):
                entries.append(item)
    except Exception:
        pass
    return entries


def _timing_rows(result: dict[str, Any]) -> list[tuple[str, str]]:
    """Labels/values in the bottom timing column (kept separately testable)."""
    auto = result.get("auto") or {}
    rows: list[tuple[str, str]] = []
    if result.get("wait_for_decision_s") is not None:
        rows.append(("等决策界面", f"{result.get('wait_for_decision_s')} s"))
    if result.get("board_parse_s") is not None:
        rows.append(("牌桌快速 OCR", f"{result.get('board_parse_s')} s"))
    if result.get("tour_actions_s") is not None:
        rows.append(("点击/截图动作", f"{result.get('tour_actions_s')} s"))
    if result.get("total_s") is not None:
        rows.append(("采集总耗时", f"{result.get('total_s')} s"))
    if auto.get("solve_s") is not None:
        rows.append(("求解耗时", f"{auto.get('solve_s')} s"))
    if auto.get("solve_at_s") is not None:
        rows.append(("求解完成 @", f"+{auto.get('solve_at_s')} s"))
    if auto.get("click_at_s") is not None:
        rows.append(("点击 @", f"+{auto.get('click_at_s')} s"))
    if auto.get("clicked"):
        rows.append(("已点击坐标", str(tuple(auto.get("clicked")))))
    return rows


class LiveDisplayApp(tk.Tk):
    def __init__(self, feed_dir: Path | None):
        super().__init__()
        self.title(APP_TITLE)
        self.configure(bg=BG)
        self.feed_dir = feed_dir or Path(os.environ.get("ENDFIELD_LIVE_DISPLAY_DIR") or (AUTOMATION / "runs" / "live-display"))
        self.controls_file = controls_path(self.feed_dir)
        self.controls = load_controls(self.controls_file)
        self.auto_predict_var = tk.BooleanVar(master=self, value=self.controls.auto_predict)
        self.auto_click_var = tk.BooleanVar(master=self, value=self.controls.auto_click)
        self._last_controls_sig: tuple[int, int] | None = None
        self.auto_predict_toggle: tk.Checkbutton | None = None
        self.auto_click_toggle: tk.Checkbutton | None = None
        self.current_file = self.feed_dir / "current.json"
        self.history_file = self.feed_dir / "history.jsonl"
        self.current_snapshot: dict[str, Any] | None = None
        self.history: list[dict[str, Any]] = []
        self.follow_latest = True
        self.view_pos: int | None = None  # index in chronological history; None=latest/follow
        self._last_current_sig: tuple[int, int] | None = None
        self._last_history_sig: tuple[int, int] | None = None
        self._last_render_key: Any = None
        self._photo_images: list[Any] = []
        self._status_message = ""
        self._last_error = ""

        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        width = min(1600, max(1200, screen_w - 40))
        height = min(820, max(720, screen_h - 360))
        self.geometry(f"{width}x{height}+{max(0, (screen_w - width) // 2)}+{max(0, (screen_h - height) // 2)}")
        self.minsize(1200, 640)

        self._build_shell(width, height)
        self._load_initial()
        self._refresh(force=True)
        self.after(280, self._poll)

    # ------------------------------------------------------------------ shell
    def _build_shell(self, width: int, height: int) -> None:
        header = tk.Frame(self, bg=HEADER_BG)
        header.pack(fill="x", side="top")
        left = tk.Frame(header, bg=HEADER_BG)
        left.pack(side="left", fill="y", padx=18, pady=10)
        tk.Label(left, text=APP_TITLE, bg=HEADER_BG, fg=TEXT, font=_font(20, True)).pack(anchor="w")
        right = tk.Frame(header, bg=HEADER_BG)
        right.pack(side="right", fill="y", padx=14, pady=9)
        self.phase_label = tk.Label(right, text="等待数据", bg="#263445", fg=TEXT, font=_font(11, True), padx=12, pady=3)
        self.phase_label.pack(side="right", padx=(10, 0))
        self.round_label = tk.Label(right, text="—", bg=HEADER_BG, fg=TEXT, font=_font(14, True))
        self.round_label.pack(side="right", padx=10)
        self.timer_label = tk.Label(right, text="timer —", bg=HEADER_BG, fg=ACCENT, font=_font(12, True))
        self.timer_label.pack(side="right", padx=4)
        # History controls live in the first header row right beside the
        # timer/round status (no second toolbar).
        self.follow_btn = tk.Button(
            right, text="跟随最新", command=self._follow_latest,
            bg="#1f6a8a", fg="#e9fbff", activebackground="#2b83a8", activeforeground="#ffffff",
            relief="flat", bd=0, font=_font(9, True), padx=10, pady=3, cursor="hand2",
        )
        self.follow_btn.pack(side="right", padx=(6, 10))
        tk.Button(
            right, text="下一张 ▶", command=self._next_history,
            bg="#243649", fg=TEXT, activebackground="#314b63", activeforeground="#ffffff",
            relief="flat", bd=0, font=_font(9), padx=9, pady=3, cursor="hand2",
        ).pack(side="right", padx=3)
        tk.Button(
            right, text="◀ 上一张", command=self._prev_history,
            bg="#243649", fg=TEXT, activebackground="#314b63", activeforeground="#ffffff",
            relief="flat", bd=0, font=_font(9), padx=9, pady=3, cursor="hand2",
        ).pack(side="right", padx=3)

        # Scrollable body: on smaller displays or 20-card decks the 2x2 玩家
        # panels can be taller than the window; a wheel/scrollbar reveals the
        # rest without clipping the screenshot/warning area.
        self.body_wrap = tk.Frame(self, bg=BG)
        self.body_wrap.pack(fill="both", expand=True, padx=12, pady=(8, 6))
        self.canvas = tk.Canvas(self.body_wrap, bg=BG, highlightthickness=0)
        self.vscroll = tk.Scrollbar(self.body_wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vscroll.set)
        self.vscroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=BG)
        self._body_window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._on_body_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.bind_all("<MouseWheel>", self._on_mousewheel)

    def _update_control_widgets(self) -> None:
        """auto_click is unavailable while auto_predict is off."""
        predict_toggle = getattr(self, "auto_predict_toggle", None)
        click_toggle = getattr(self, "auto_click_toggle", None)
        try:
            if predict_toggle is not None and predict_toggle.winfo_exists():
                predict_toggle.configure(
                    text="自动胜率预测：" + ("开" if self.controls.auto_predict else "关"),
                    fg=TEXT if self.controls.auto_predict else MUTED,
                )
            if click_toggle is not None and click_toggle.winfo_exists():
                click_toggle.configure(
                    text="自动点选决策：" + ("开" if self.controls.auto_click else "关"),
                    fg=TEXT if self.controls.auto_click else MUTED,
                    state="normal" if self.controls.auto_predict else "disabled",
                )
        except Exception:
            pass

    def _set_controls(self, controls: AutomationControls, *, persist: bool) -> None:
        controls = controls.normalized()
        self.controls = controls
        self.auto_predict_var.set(controls.auto_predict)
        self.auto_click_var.set(controls.auto_click)
        if persist and not save_controls(controls, self.controls_file):
            self._status_message = "无法写入自动开关 controls.json"
        try:
            stat = self.controls_file.stat()
            self._last_controls_sig = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            self._last_controls_sig = None
        self._update_control_widgets()

    def _on_auto_predict_toggle(self) -> None:
        self._set_controls(
            toggle_controls(
                self.controls, auto_predict=bool(self.auto_predict_var.get())
            ),
            persist=True,
        )

    def _on_auto_click_toggle(self) -> None:
        self._set_controls(
            toggle_controls(
                self.controls, auto_click=bool(self.auto_click_var.get())
            ),
            persist=True,
        )

    def _sync_controls_from_disk(self) -> None:
        """Pick up changes made by another process (and the initial file)."""
        try:
            stat = self.controls_file.stat()
            sig: tuple[int, int] | None = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            sig = None
        if sig == self._last_controls_sig:
            return
        self._last_controls_sig = sig
        controls = load_controls(self.controls_file)
        if controls == self.controls:
            return
        self.controls = controls
        self.auto_predict_var.set(controls.auto_predict)
        self.auto_click_var.set(controls.auto_click)
        self._update_control_widgets()

    def _on_body_configure(self, _event=None) -> None:
        self._sync_body_size()

    def _sync_body_size(self) -> None:
        try:
            width = max(1, self.canvas.winfo_width())
            height = max(self.canvas.winfo_height(), self.body.winfo_reqheight())
            self.canvas.itemconfigure(self._body_window, width=width, height=height)
            self.canvas.configure(scrollregion=(0, 0, width, height))
        except Exception:
            pass

    def _on_canvas_configure(self, event) -> None:
        try:
            self.canvas.itemconfigure(self._body_window, width=event.width)
            self.after_idle(self._sync_body_size)
        except Exception:
            pass

    def _on_mousewheel(self, event) -> None:
        try:
            delta = int(-event.delta / 120)
            if delta:
                self.canvas.yview_scroll(delta * 3, "units")
        except Exception:
            pass

    # --------------------------------------------------------------- feed load
    def _load_initial(self) -> None:
        self.history = _load_history(self.history_file)
        if self.history:
            try:
                st = self.history_file.stat()
                self._last_history_sig = (st.st_mtime_ns, st.st_size)
            except OSError:
                pass
        if self.current_file.is_file():
            try:
                st = self.current_file.stat()
                self._last_current_sig = (st.st_mtime_ns, st.st_size)
                self.current_snapshot = _load_json(self.current_file)
            except OSError:
                pass
        if not self.history and self.current_snapshot and self.current_snapshot.get("result"):
            # Old/simple feed without history: use current as a one-entry history.
            self.history = [self.current_snapshot]

    def _poll(self) -> None:
        try:
            self._poll_once()
            self._refresh()
        except Exception as error:  # noqa: BLE001
            self._last_error = f"{type(error).__name__}: {error}"
            traceback.print_exc()
        self.after(280, self._poll)

    def _poll_once(self) -> None:
        self._sync_controls_from_disk()
        try:
            if self.current_file.is_file():
                st = self.current_file.stat()
                sig = (st.st_mtime_ns, st.st_size)
                if sig != self._last_current_sig:
                    data = _load_json(self.current_file)
                    if isinstance(data, dict):
                        self.current_snapshot = data
                        self._last_current_sig = sig
        except OSError:
            pass
        try:
            if self.history_file.is_file():
                st = self.history_file.stat()
                sig = (st.st_mtime_ns, st.st_size)
                if sig != self._last_history_sig:
                    self.history = _load_history(self.history_file)
                    self._last_history_sig = sig
                    if self.follow_latest:
                        self.view_pos = None
                    else:
                        self._clamp_view_pos()
        except OSError:
            pass

    def _clamp_view_pos(self) -> None:
        if not self.history:
            self.view_pos = None
        elif self.view_pos is not None:
            self.view_pos = max(0, min(len(self.history) - 1, int(self.view_pos)))

    def _follow_latest(self) -> None:
        self.follow_latest = True
        self.view_pos = None
        self._refresh(force=True)

    def _current_view_snapshot(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Return (display snapshot, status snapshot)."""
        waiting = self.current_snapshot
        if self.follow_latest or self.view_pos is None:
            if waiting and waiting.get("result") and waiting.get("phase") in ("ready", "decision", "clicked", "error"):
                return waiting, waiting
            if self.history:
                return self.history[-1], waiting
            return None, waiting
        self._clamp_view_pos()
        if self.history and self.view_pos is not None:
            return self.history[self.view_pos], waiting
        return (self.history[-1] if self.history else None), waiting

    # ---------------------------------------------------------------- controls
    def _prev_history(self) -> None:
        if not self.history:
            return
        self.follow_latest = False
        if self.view_pos is None:
            self.view_pos = max(0, len(self.history) - 2)
        else:
            self.view_pos = max(0, self.view_pos - 1)
        self._refresh(force=True)

    def _next_history(self) -> None:
        if not self.history:
            return
        self.follow_latest = False
        if self.view_pos is None:
            self.view_pos = len(self.history) - 1
        else:
            self.view_pos = min(len(self.history) - 1, self.view_pos + 1)
        self._refresh(force=True)

    def _open_screenshots(self, result: dict[str, Any] | None) -> None:
        if not result:
            return
        candidates: list[Path] = []
        board = result.get("board_screenshot")
        if board:
            candidates.append(Path(board).parent)
        for rec in (result.get("players") or {}).values():
            for step in rec.get("steps") or []:
                shot = step.get("screenshot")
                if shot:
                    candidates.append(Path(shot).parent)
        for path in candidates:
            if path.is_dir():
                try:
                    os.startfile(str(path))
                except Exception as error:  # noqa: BLE001
                    self._status_message = f"无法打开截图目录: {error}"
                return

    # ----------------------------------------------------------------- render
    def _refresh(self, force: bool = False) -> None:
        display, status = self._current_view_snapshot()
        result = (display or {}).get("result") if display else None
        status_phase = (status or {}).get("phase") if status else None
        phase_snap = status if status_phase in ("waiting", "collecting", "error") else display
        phase = (phase_snap or {}).get("phase") or ("clicked" if result and (result.get("auto") or {}).get("clicked") else "ready" if result else "waiting")
        key = (
            (display or {}).get("updated_at"), phase, phase_snap.get("updated_at") if phase_snap else None,
            self.view_pos, len(self.history), self.follow_latest,
            (result or {}).get("run_id"), self._status_message,
        )
        self._update_chrome(display, result, status, phase, phase_snap)
        if not force and key == self._last_render_key:
            return
        self._last_render_key = key
        self._rebuild_body(display, result)
        self.after_idle(self._sync_body_size)

    def _update_chrome(self, display, result, status, phase, phase_snap) -> None:
        label, bg, fg = PHASE_STYLE.get(phase, (phase or "—", "#263445", TEXT))
        note = str((phase_snap or {}).get("note") or "")
        if phase == "waiting" and note:
            label = note
        elif phase == "waiting" and display and self.follow_latest:
            label = "等待下一个决策界面…（下方为上一轮信息）"
        elif phase == "collecting" and display and self.follow_latest:
            label = "采集中…（下方为上一轮信息）"
        if phase == "error" and status and status.get("note"):
            label = "未点击 / 错误"
        self.phase_label.configure(
            text=_strip_cross_round_prefix(label), bg=bg, fg=fg
        )
        board = (result or {}).get("board") or {}
        rnd, turn = board.get("round_no"), board.get("turn_no")
        if result:
            self.round_label.configure(text=f"第 {rnd if rnd is not None else '?'} 轮 · 第 {turn if turn is not None else '?'} 回合")
            self.timer_label.configure(text=f"检测时 timer {board.get('timer', '—')}")
        else:
            self.round_label.configure(text="尚未采集")
            self.timer_label.configure(text="timer —")
        self.follow_btn.configure(
            bg="#1f6a8a" if self.follow_latest else "#263445",
            fg="#e9fbff" if self.follow_latest else MUTED,
        )

    def _clear(self, widget: tk.Widget) -> None:
        for child in widget.winfo_children():
            child.destroy()

    def _rebuild_body(self, display: dict[str, Any] | None, result: dict[str, Any] | None) -> None:
        self._clear(self.body)
        self._photo_images = []
        if not result:
            if display and display.get("phase") == "error":
                text = display.get("note") or "未知错误"
            elif display and display.get("phase") in ("waiting", "collecting"):
                text = "等待决策界面与采集数据…\n\n在 automation 目录运行自动决策命令后，本窗口会自动更新。"
            else:
                text = (
                    "尚无实机数据。\n\n"
                    "1) 启动游戏并打开管理员桥\n"
                    "2) 运行：\n"
                    "   .\\.venv\\Scripts\\python.exe scripts\\bridge_call.py capture --collect-info --auto-decide --auto-turns 3 --run-id auto-demo\n\n"
                    "本窗口会自动读取 runs/live-display/current.json 并实时刷新。"
                )
            box = tk.Frame(self.body, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
            box.pack(fill="both", expand=True, padx=40, pady=30)
            tk.Label(box, text=text, bg=PANEL, fg=TEXT, font=_font(16), justify="center").pack(expand=True)
            return

        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(0, weight=1)
        width_hint = max(1200, int(self.canvas.winfo_width() or 1600))
        card_wrap = max(220, width_hint // 4 - 62)
        deck_cols = 5 if width_hint >= 1500 else 4
        hand_cols = 5 if width_hint >= 1500 else 4

        # Four player columns across the top use the wide/landscape screen
        # instead of growing two very tall rows; the decision strip sits
        # underneath. This keeps the default window usable without scrolling.
        players_frame = tk.Frame(self.body, bg=BG)
        players_frame.grid(row=0, column=0, sticky="nsew")
        for column in range(4):
            players_frame.grid_columnconfigure(column, weight=1, uniform="player")
        players_frame.grid_rowconfigure(0, weight=1, uniform="player")

        observation = result.get("observation") if isinstance(result.get("observation"), dict) else None
        states_by_pid = {int(s.get("pid", -1)): s for s in (observation or {}).get("view", [])}
        raw_players = result.get("players") or {}
        for order, (pid, key, seat) in enumerate(SEAT_ORDER):
            card = tk.Frame(players_frame, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
            card.grid(row=0, column=order, sticky="nsew", padx=4, pady=4)
            self._build_player_card(
                card, seat, pid, key, states_by_pid.get(pid), raw_players.get(key) or {},
                (observation or {}).get("effects", {}).get(str(pid), []),
                wrap=card_wrap, deck_cols=deck_cols, hand_cols=hand_cols,
            )

        decision = tk.Frame(self.body, bg=PANEL, highlightbackground=LINE, highlightthickness=1)
        decision.grid(row=1, column=0, sticky="ew", pady=(8, 4))
        self._build_decision_panel(decision, result)

    # ------------------------------------------------------------ player card
    def _build_player_card(
        self, parent, seat, pid, key, state, raw, effects, *,
        wrap: int = 560, deck_cols: int = 5, hand_cols: int = 5,
    ) -> None:
        head = tk.Frame(parent, bg=PANEL)
        head.pack(fill="x", padx=12, pady=(8, 2))
        tk.Label(head, text=f"{seat}  ·  P{pid}", bg=PANEL, fg=TEXT, font=_font(13, True)).pack(side="left")
        raw_hand = raw.get("hand") or {}
        if state is None:
            tk.Label(parent, text=raw.get("error") or "本轮未形成 observation", bg=PANEL, fg=RED, font=_font(10)).pack(anchor="w", padx=14, pady=10)
            return

        status = str(state.get("status", "active"))
        st_text, st_bg, st_fg = STATUS_STYLE.get(status, (status, "#263445", TEXT))
        tk.Label(head, text=st_text, bg=st_bg, fg=st_fg, font=_font(9, True), padx=8, pady=1).pack(side="right")

        points, limit, extra = state.get("points"), state.get("limit"), state.get("extra", 0)
        stats = tk.Frame(parent, bg=PANEL)
        stats.pack(fill="x", padx=12, pady=(2, 0))
        tk.Label(stats, text=str(points), bg=PANEL, fg=ACCENT, font=_font(26, True)).pack(side="left", anchor="s")
        tk.Label(stats, text=f"/ {limit} 点数上限", bg=PANEL, fg=MUTED, font=_font(10)).pack(side="left", anchor="s", padx=(4, 10), pady=(0, 5))
        extra_text = f"额外点数 +{extra}"
        tk.Label(stats, text=extra_text, bg="#25384d", fg=GREEN if int(extra or 0) > 0 else MUTED, font=_font(9, True), padx=7, pady=3).pack(side="left", anchor="s", pady=(0, 4))
        raw_bless = raw.get("blessings") or {}
        declared = raw_hand.get("declared_count")
        hand = state.get("hand") or []
        known = state.get("known_deck") or []
        hand_ok = declared is None or int(declared) == len(hand)
        meta_text = (
            f"手牌 {len(hand)}" + (f"/{declared}" if declared is not None else "")
            + f"  ·  牌库 {len(known)}" + (f"（state.count {state.get('deck_count')}）" if state.get("deck_count") != len(known) else "")
            + f"  ·  软A {state.get('soft_aces', 0)}"
        )
        counters = (
            f"保护已用 {'是' if state.get('guard_used') else '否'}  ·  "
            f"限次已用 {'是' if state.get('limit_used') else '否'}  ·  "
            f"限次触发 {state.get('limit_triggers', 0)}"
        )
        tk.Label(parent, text=counters, bg=PANEL, fg=MUTED, font=_font(9)).pack(anchor="w", padx=13, pady=(0, 2))

        # Hand
        tk.Label(parent, text=f"手牌 ({len(hand)})", bg=PANEL, fg=MUTED, font=_font(9, True)).pack(anchor="w", padx=13, pady=(3, 0))
        hand_box = tk.Frame(parent, bg=PANEL)
        hand_box.pack(fill="x", padx=12, pady=(1, 3))
        hand_cards = [c for c in (_decode_card(v) for v in hand) if c]
        if hand_cards:
            self._pack_card_chips(hand_box, hand_cards, per_row=hand_cols, big=True)
        else:
            tk.Label(hand_box, text="（空）", bg=PANEL, fg=MUTED, font=_font(9)).pack(anchor="w")

        # Deck (grouped by suit)
        tk.Label(parent, text="牌库", bg=PANEL, fg=MUTED, font=_font(9, True)).pack(anchor="w", padx=13, pady=(3, 0))
        deck_box = tk.Frame(parent, bg=PANEL)
        deck_box.pack(fill="x", padx=12, pady=(1, 3))
        known_cards = [c for c in (_decode_card(v) for v in known) if c]
        if not known_cards:
            tk.Label(deck_box, text="（空）", bg=PANEL, fg=MUTED, font=_font(9)).pack(anchor="w")
        else:
            for suit in SUIT_ORDER:
                row_cards = [c for c in known_cards if c["suit"] == suit]
                if not row_cards:
                    continue
                line = tk.Frame(deck_box, bg=PANEL)
                line.pack(fill="x", anchor="w", pady=1)
                tk.Label(
                    line, text=f"{SUIT_SYMBOL.get(suit, suit)} {len(row_cards)}", bg=PANEL,
                    fg="#ff8a9d" if suit in ("H", "D") else "#e8f1fb", font=_font(9, True), width=3, anchor="w",
                ).pack(side="left", anchor="n", padx=(0, 2))
                holder = tk.Frame(line, bg=PANEL)
                holder.pack(side="left", fill="x")
                for idx, card in enumerate(row_cards):
                    chip = self._make_card_chip(holder, card, big=False)
                    chip.grid(row=idx // deck_cols, column=idx % deck_cols, padx=(0, 3), pady=1, sticky="w")

        # Blessings
        names = [str(e.get("name")) for e in (effects or []) if isinstance(e, dict) and e.get("name")]
        if not names:
            names = list(raw_bless.get("names") or [])
        count_parts = []
        if raw_bless.get("declared_count") is not None:
            count_parts.append(f"常规 {raw_bless.get('declared_count')}/{raw_bless.get('max_regular', 4)}")
        if raw_bless.get("additional_count"):
            count_parts.append(f"附加 {raw_bless.get('additional_count')}")
        bless_title = f"祝福 ({len(names)})" + ("  ·  " + " / ".join(count_parts) if count_parts else "")
        tk.Label(parent, text=bless_title, bg=PANEL, fg=MUTED, font=_font(9, True), wraplength=wrap, justify="left").pack(anchor="w", padx=13, pady=(3, 0))
        bless_text = "  ·  ".join(names) if names else "（无）"
        tk.Label(
            parent, text=bless_text, bg=PANEL, fg=TEXT if names else MUTED, font=_font(10),
            wraplength=wrap, justify="left", anchor="w",
        ).pack(fill="x", padx=13, pady=(1, 2))

        # Per-player raw warnings (keep short)
        raw_warnings: list[str] = []
        for source in ("blessings", "deck", "hand"):
            raw_warnings.extend((raw.get(source) or {}).get("warnings") or [])
        if raw_warnings:
            text = "采集警告: " + "；".join(str(w) for w in raw_warnings[:3])
            if len(raw_warnings) > 3:
                text += f" …(+{len(raw_warnings) - 3})"
            tk.Label(parent, text=text, bg=PANEL, fg=YELLOW, font=_font(8), wraplength=wrap, justify="left", anchor="w").pack(fill="x", padx=13, pady=(1, 2))

    def _make_card_chip(self, parent: tk.Widget, card: dict[str, Any], *, big: bool) -> tk.Label:
        suit = card.get("suit", "")
        enchant = card.get("enchant") or ""
        bg, border, fg = ENCHANT_STYLE.get(enchant, ENCHANT_STYLE[""])
        text = f"{SUIT_SYMBOL.get(suit, suit)}{card.get('rank', '?')}"
        if enchant:
            text += f"·{enchant}"
        bonus = int(card.get("bonus") or 0)
        if bonus:
            text += f"{bonus:+d}"
        return tk.Label(
            parent, text=text, bg=bg, fg=fg, font=_font(11 if big else 9, True),
            padx=6 if big else 4, pady=2 if big else 1,
            highlightbackground=border, highlightthickness=1,
        )

    def _pack_card_chips(self, parent: tk.Widget, cards: list[dict[str, Any]], *, per_row: int, big: bool) -> None:
        holder = tk.Frame(parent, bg=PANEL)
        holder.pack(side="left", anchor="w")
        for idx, card in enumerate(cards):
            chip = self._make_card_chip(holder, card, big=big)
            chip.grid(row=idx // per_row, column=idx % per_row, padx=(0, 4), pady=2, sticky="w")

    # ----------------------------------------------------------- decision side
    def _build_decision_panel(self, parent: tk.Frame, result: dict[str, Any]) -> None:
        auto = result.get("auto") or {}
        response = auto.get("response") if isinstance(auto.get("response"), dict) else {}
        board = result.get("board") or {}

        columns = tk.Frame(parent, bg=PANEL)
        columns.pack(fill="x", padx=12, pady=(6, 6))
        columns.grid_columnconfigure(0, weight=0)
        columns.grid_columnconfigure(1, weight=1)
        columns.grid_columnconfigure(2, weight=1)
        columns.grid_columnconfigure(3, weight=1)
        columns.grid_columnconfigure(4, weight=0)

        # --- Tangtang sticker at the far bottom-left + action caption
        col0 = tk.Frame(columns, bg=PANEL)
        col0.grid(row=0, column=0, sticky="nw", padx=(0, 18))
        sticker = self._tangtang_photo()
        if sticker is not None:
            tk.Label(col0, image=sticker, bg=PANEL).pack(side="left", anchor="s")
        action = response.get("action")
        action_text = _action_caption(action)
        action_color = GREEN if action == "draw" else (YELLOW if action == "stand" else MUTED)
        action_line = tk.Frame(col0, bg=PANEL)
        action_line.pack(side="left", anchor="s", padx=(8, 0), pady=(0, 8))
        tk.Label(action_line, text=action_text, bg=PANEL, fg=action_color, font=_font(31, True)).pack(side="left")

        # --- U(stand), U(draw), draw_prob
        col1 = tk.Frame(columns, bg=PANEL)
        col1.grid(row=0, column=1, sticky="nw", padx=(0, 18))
        self._value_row(col1, "U(停牌)", response.get("value_if_stand"), "#9aa8b8", padx=0)
        self._value_row(col1, "U(抽牌)", response.get("value_if_draw"), ACCENT, padx=0)
        if response.get("draw_prob") is not None:
            self._value_row(col1, "策略抽牌概率", response.get("draw_prob"), PURPLE, small=True, padx=0)

        # --- timing table
        col2 = tk.Frame(columns, bg=PANEL)
        col2.grid(row=0, column=2, sticky="nw", padx=(0, 18))
        rows = _timing_rows(result)
        for label_text, value_text in rows:
            line = tk.Frame(col2, bg=PANEL)
            line.pack(fill="x", pady=0)
            tk.Label(line, text=label_text, bg=PANEL, fg=MUTED, font=_font(8), width=16, anchor="w").pack(side="left")
            tk.Label(line, text=value_text, bg=PANEL, fg=TEXT, font=_font(8, True), anchor="w").pack(side="left")

        # --- screenshot + open-folder button
        col3 = tk.Frame(columns, bg=PANEL)
        col3.grid(row=0, column=3, sticky="nw")
        shot = result.get("board_screenshot")
        if shot and Path(shot).is_file():
            try:
                from PIL import Image, ImageTk

                image = Image.open(shot).convert("RGB")
                image.thumbnail((205, 116), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(image)
                self._photo_images.append(photo)
                tk.Label(col3, image=photo, bg=PANEL).pack(anchor="w", pady=(0, 4))
            except Exception:
                pass
        tk.Button(
            col3, text="打开本轮截图目录", command=lambda: self._open_screenshots(result),
            bg="#25384d", fg=TEXT, activebackground="#33536d", activeforeground="#ffffff",
            relief="flat", bd=0, font=_font(8, True), padx=8, pady=3, cursor="hand2",
        ).pack(anchor="w")

        # --- a separate far-right column in the same bottom bar: model toggles
        col4 = tk.Frame(columns, bg=PANEL)
        col4.grid(row=0, column=4, sticky="nw", padx=(14, 0))
        self.auto_predict_toggle = tk.Checkbutton(
            col4, text="自动胜率预测", variable=self.auto_predict_var,
            command=self._on_auto_predict_toggle, indicatoron=False,
            bg="#243649", fg=TEXT, selectcolor="#1f6a8a",
            activebackground="#314b63", activeforeground="#ffffff",
            disabledforeground="#5e7188", relief="flat", bd=0,
            font=_font(9, True), padx=10, pady=4, cursor="hand2", highlightthickness=0,
        )
        self.auto_predict_toggle.pack(anchor="w")
        self.auto_click_toggle = tk.Checkbutton(
            col4, text="自动点选决策", variable=self.auto_click_var,
            command=self._on_auto_click_toggle, indicatoron=False,
            bg="#243649", fg=TEXT, selectcolor="#1f6a8a",
            activebackground="#314b63", activeforeground="#ffffff",
            disabledforeground="#5e7188", relief="flat", bd=0,
            font=_font(9, True), padx=10, pady=4, cursor="hand2", highlightthickness=0,
        )
        self.auto_click_toggle.pack(anchor="w", pady=(4, 0))
        self._update_control_widgets()

    def _tangtang_photo(self) -> Any | None:
        """Small Tangtang sticker with the transparent background flattened to PANEL."""
        try:
            from PIL import Image, ImageTk

            if not TANGTANG_IMAGE.is_file():
                return None
            image = Image.open(TANGTANG_IMAGE).convert("RGBA")
            image.thumbnail((TANGTANG_SIZE, TANGTANG_SIZE), Image.Resampling.LANCZOS)
            canvas = Image.new("RGBA", image.size, PANEL)
            canvas.alpha_composite(image)
            photo = ImageTk.PhotoImage(canvas.convert("RGB"))
            self._photo_images.append(photo)
            return photo
        except Exception:
            return None

    def _value_row(self, parent: tk.Frame, title: str, value: Any, color: str, *, small: bool = False, padx: int = 14) -> None:
        frame = tk.Frame(parent, bg=PANEL)
        frame.pack(fill="x", padx=padx, pady=(3, 0))
        tk.Label(frame, text=title, bg=PANEL, fg=MUTED, font=_font(9), width=11, anchor="w").pack(side="left")
        tk.Label(frame, text=_pct(value), bg=PANEL, fg=color, font=_font(13 if not small else 10, True)).pack(side="left", padx=(0, 6))
        bar = tk.Canvas(frame, width=95, height=9, bg="#26374a", highlightthickness=0)
        bar.pack(side="right", padx=(4, 0))
        try:
            frac = max(0.0, min(1.0, float(value)))
        except Exception:
            frac = 0.0
        bar.create_rectangle(0, 0, int(95 * frac), 9, fill=color, outline="")


def main() -> int:
    parser = argparse.ArgumentParser(description="实机采集监视 GUI")
    parser.add_argument("--feed-dir", default="", help="live-display feed directory (default automation/runs/live-display)")
    args = parser.parse_args()
    feed = Path(args.feed_dir).resolve() if args.feed_dir else None
    app = LiveDisplayApp(feed)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
