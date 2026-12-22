"""MaaFramework I/O layer for Windows (maafw Python binding).

Why this layer is thin: the game-specific logic (observation, decision, test
oracle) must not depend on MaaFramework internals. This module is the only
place that imports ``maa`` and owns screenshot/input. It can be swapped for an
ADB controller later without touching the runner or evaluator.

The venv installs the official ``maafw==6.1.0rc1`` Python binding matching the
installed MaaFramework 6.1.0-rc.1 package. By default we point it at that
installed package's ``bin`` via ``MAAFW_BINARY_PATH`` (the wheel bundles the
same DLL bytes). Override with ``ENDFIELD_MAA_BIN`` for a different build.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

AUTOMATION_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MAA_BIN = Path(r"C:\D\Programs\MAA-win-x86_64-v6.1.0-rc.1\bin")
DEFAULT_OPTION_DIR = AUTOMATION_ROOT / ".maa_runtime"
# MaaEnd's proven Win32-Front pair on the PC client: ScreenDC + Seize.
# Both require the game window to be foreground and the tool to run elevated
# (Endfield.exe is requireAdministrator). FramePool/PrintWindow + PostMessage
# are available as less intrusive fallbacks for non-anticheat windows.
DEFAULT_CAPTURE_METHOD = "ScreenDC"
DEFAULT_INPUT_METHOD = "Seize"


class MaaIOError(RuntimeError):
    pass


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    class_name: str
    window_name: str

    def to_dict(self) -> dict[str, Any]:
        return {"hwnd": self.hwnd, "class_name": self.class_name, "window_name": self.window_name}


def _maa():
    """Import maafw lazily after selecting which MaaFramework DLL directory to load."""
    bin_dir = os.environ.get("ENDFIELD_MAA_BIN") or str(DEFAULT_MAA_BIN)
    if Path(bin_dir).is_dir():
        os.environ.setdefault("MAAFW_BINARY_PATH", bin_dir)
    import maa  # noqa: F401
    from maa.controller import (  # noqa: F401
        MaaWin32InputMethodEnum,
        MaaWin32ScreencapMethodEnum,
        Win32Controller,
    )
    from maa.toolkit import Toolkit  # noqa: F401

    return maa, Toolkit, Win32Controller, MaaWin32ScreencapMethodEnum, MaaWin32InputMethodEnum


def _enum_by_name(enum_type: Any, value: str | int) -> Any:
    if isinstance(value, int):
        return enum_type(value)
    try:
        return enum_type[value]
    except KeyError as error:
        valid = ", ".join(item.name for item in enum_type if item.value not in (0, -1))
        raise MaaIOError(f"未知 MaaFramework 枚举名 {value!r}；可用: {valid}") from error


def _init_toolkit(option_dir: str | os.PathLike[str] | None = None) -> Any:
    _maa_, Toolkit, *_ = _maa()
    directory = Path(option_dir or os.environ.get("ENDFIELD_MAA_OPTION_DIR") or DEFAULT_OPTION_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    ok = Toolkit.init_option(str(directory))
    # Toolkit.init_option returns None in some builds; only treat explicit False as failure.
    if ok is False:
        raise MaaIOError(f"Toolkit.init_option 失败: {directory}")
    return Toolkit


def list_windows(option_dir: str | os.PathLike[str] | None = None) -> list[WindowInfo]:
    Toolkit = _init_toolkit(option_dir)
    return [
        WindowInfo(int(item.hwnd), str(item.class_name), str(item.window_name))
        for item in Toolkit.find_desktop_windows()
    ]


def find_endfield_windows(
    windows: list[WindowInfo] | None = None, *, option_dir: str | os.PathLike[str] | None = None
) -> list[WindowInfo]:
    windows = list_windows(option_dir) if windows is None else windows
    # MaaEnd's own Win32-Front controller uses the same pair: UnityWndClass + Endfield.
    return [
        item for item in windows
        if item.class_name == "UnityWndClass" and "endfield" in item.window_name.casefold()
    ]


def find_window_by_hwnd(hwnd: int, *, option_dir: str | os.PathLike[str] | None = None) -> WindowInfo | None:
    return next((item for item in list_windows(option_dir) if item.hwnd == hwnd), None)


class Win32Session:
    """Connected MaaFramework Win32 controller with screenshot + click helpers."""

    def __init__(
        self,
        hwnd: int | None = None,
        *,
        capture_method: str | int = DEFAULT_CAPTURE_METHOD,
        input_method: str | int = DEFAULT_INPUT_METHOD,
        keyboard_method: str | int | None = None,
        option_dir: str | os.PathLike[str] | None = None,
    ) -> None:
        self.hwnd = hwnd
        self.capture_method_name = str(capture_method)
        self.input_method_name = str(input_method)
        self.keyboard_method_name = str(keyboard_method) if keyboard_method is not None else str(input_method)
        self.option_dir = option_dir
        self.controller: Any = None
        self.image_shape: tuple[int, ...] | None = None

    def connect(self) -> "Win32Session":
        _, _, Win32Controller, ScreencapEnum, InputEnum = _maa()
        _init_toolkit(self.option_dir)
        if self.hwnd is None:
            candidates = find_endfield_windows(option_dir=self.option_dir)
            if not candidates:
                all_windows = list_windows(self.option_dir)
                unity = [item for item in all_windows if item.class_name == "UnityWndClass"]
                hint = f"发现 Unity 窗口: {unity}" if unity else "没有发现 UnityWndClass 窗口"
                raise MaaIOError(
                    "未找到 Endfield 窗口（Class=UnityWndClass, 标题含 Endfield）。"
                    f"{hint}；请手动打开游戏，或用 --hwnd 指定窗口。"
                )
            self.hwnd = candidates[0].hwnd
        screencap = _enum_by_name(ScreencapEnum, self.capture_method_name)
        mouse = _enum_by_name(InputEnum, self.input_method_name)
        keyboard = _enum_by_name(InputEnum, self.keyboard_method_name)
        self.controller = Win32Controller(
            hWnd=self.hwnd, screencap_method=screencap, mouse_method=mouse, keyboard_method=keyboard
        )
        job = self.controller.post_connection()
        job.wait()
        if not job.succeeded:
            raise MaaIOError(
                f"Win32Controller 连接失败（hwnd={self.hwnd}, capture={self.capture_method_name}, "
                f"input={self.input_method_name}）。请尝试其他截图/输入方式；若游戏以管理员权限运行，"
                "本进程通常也需要管理员权限。"
            )
        return self

    def capture(self) -> Any:
        """Return a BGR uint8 ndarray, shape (height, width, 3)."""
        if self.controller is None:
            raise MaaIOError("Win32Session 尚未 connect()")
        job = self.controller.post_screencap()
        job.wait()
        if not job.succeeded:
            raise MaaIOError(
                f"MaaFramework 截图失败（hwnd={self.hwnd}, method={self.capture_method_name}）。"
                "可改用 FramePool/PrintWindow/ScreenDC 重试；独占全屏或权限不一致时会失败。"
            )
        image = job.get()
        if image is None or getattr(image, "size", 0) == 0:
            raise MaaIOError("MaaFramework 返回了空截图")
        self.image_shape = tuple(image.shape)
        return image

    def save(self, image: Any, path: str | os.PathLike[str]) -> Path:
        """Save a BGR ndarray as PNG without adding an OpenCV dependency."""
        from PIL import Image

        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        rgb = image[:, :, ::-1] if getattr(image, "ndim", 0) == 3 and image.shape[2] >= 3 else image
        Image.fromarray(rgb).save(target)
        return target

    def capture_to(self, path: str | os.PathLike[str]) -> tuple[Path, tuple[int, ...]]:
        image = self.capture()
        return self.save(image, path), tuple(image.shape)

    def click(self, x: int, y: int, *, settle: float = 0.0, hold_ms: int = 0) -> None:
        if self.controller is None:
            raise MaaIOError("Win32Session 尚未 connect()")
        x, y = int(x), int(y)
        if hold_ms and hold_ms > 0:
            # SeizeInput exposes TouchDown/TouchUp (its click() is deprecated).
            # A short hold is more reliable for Unity buttons than a zero-delay
            # down/up pair.
            down = self.controller.post_touch_down(x, y)
            down.wait()
            time.sleep(max(0, int(hold_ms)) / 1000.0)
            up = self.controller.post_touch_up()
            up.wait()
            succeeded = down.succeeded and up.succeeded
        else:
            job = self.controller.post_click(x, y)
            job.wait()
            succeeded = job.succeeded
        if not succeeded:
            raise MaaIOError(
                f"MaaFramework 点击失败（hwnd={self.hwnd}, x={x}, y={y}, method={self.input_method_name}）。"
                "若游戏以管理员权限运行，请以管理员身份运行本工具，或改用 Seize/SendMessage。"
            )
        if settle > 0:
            time.sleep(settle)

    def swipe(
        self, x1: int, y1: int, x2: int, y2: int,
        *, duration_ms: int = 280, settle: float = 0.0,
    ) -> None:
        """Touch-drag gesture (Seize) for scrolling the blessing list.

        MaaFW's ``post_swipe`` did not deliver drag events to a synthetic Tk
        target, while manual post_touch_down/move/up did (verified in an earlier
        Tk self-test). Interpolate positions so Unity ScrollRect sees a real
        drag rather than a teleport.
        """
        if self.controller is None:
            raise MaaIOError("Win32Session 尚未 connect()")
        x1, y1, x2, y2 = int(x1), int(y1), int(x2), int(y2)
        steps = max(4, min(30, int(duration_ms // 18)))
        down = self.controller.post_touch_down(x1, y1)
        down.wait()
        ok = bool(down.succeeded)
        time.sleep(0.06)
        for index in range(1, steps + 1):
            fraction = index / steps
            x = int(round(x1 + (x2 - x1) * fraction))
            y = int(round(y1 + (y2 - y1) * fraction))
            move = self.controller.post_touch_move(x, y)
            move.wait()
            ok = ok and bool(move.succeeded)
            time.sleep(max(0.0, duration_ms / 1000.0 / steps))
        time.sleep(0.04)
        up = self.controller.post_touch_up()
        up.wait()
        ok = ok and bool(up.succeeded)
        if not ok:
            raise MaaIOError(
                f"MaaFramework 滑动失败（hwnd={self.hwnd}, ({x1},{y1})->({x2},{y2}), "
                f"method={self.input_method_name}）"
            )
        if settle > 0:
            time.sleep(settle)

    def scroll(self, dx: int, dy: int, *, settle: float = 0.0) -> None:
        """Wheel scroll helper (kept for calibration/fallback experiments)."""
        if self.controller is None:
            raise MaaIOError("Win32Session 尚未 connect()")
        job = self.controller.post_scroll(int(dx), int(dy))
        job.wait()
        if not job.succeeded:
            raise MaaIOError(
                f"MaaFramework 滚轮失败（hwnd={self.hwnd}, dx={dx}, dy={dy}, "
                f"method={self.input_method_name}）"
            )
        if settle > 0:
            time.sleep(settle)

    def close(self) -> None:
        # Win32Controller has no explicit close in maafw 6.0; dropping the reference is enough.
        self.controller = None

    def __enter__(self) -> "Win32Session":
        return self.connect()

    def __exit__(self, *_: object) -> None:
        self.close()


def probe_command(capture_path: str = "", hwnd: int = 0, method: str = "FramePool", input_method: str = "PostMessage") -> int:
    """CLI: list candidate windows and optionally capture a screenshot."""
    try:
        windows = list_windows()
    except Exception as error:  # noqa: BLE001 - diagnostic CLI should explain any import failure
        print(f"[probe] 无法加载 MaaFramework：{type(error).__name__}: {error}")
        return 1
    unity = [item for item in windows if item.class_name == "UnityWndClass"]
    endfield = find_endfield_windows(windows)
    print(f"[probe] 桌面窗口 {len(windows)} 个；UnityWndClass {len(unity)} 个；匹配 Endfield {len(endfield)} 个")
    for item in endfield or unity:
        print(f"  hwnd={item.hwnd} class={item.class_name!r} title={item.window_name!r}")
    if not capture_path:
        return 0 if endfield or hwnd else 2
    try:
        target_hwnd = hwnd or (endfield[0].hwnd if endfield else (unity[0].hwnd if unity else None))
        if target_hwnd is None:
            print("[probe] 没有可截图的 Unity/Endfield 窗口；请先手动打开游戏。")
            return 2
        with Win32Session(target_hwnd, capture_method=method, input_method=input_method) as session:
            path, shape = session.capture_to(capture_path)
        print(f"[probe] 截图成功: {path} (h={shape[0]}, w={shape[1]}, c={shape[2]})")
        return 0
    except Exception as error:  # noqa: BLE001
        print(f"[probe] 截图失败：{type(error).__name__}: {error}")
        return 1


__all__ = [
    "DEFAULT_MAA_BIN",
    "MaaIOError",
    "Win32Session",
    "WindowInfo",
    "find_endfield_windows",
    "find_window_by_hwnd",
    "list_windows",
    "probe_command",
]
