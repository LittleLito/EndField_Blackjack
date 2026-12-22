"""One-click lifecycle supervisor for the Endfield blackjack suite.

Double-click ``start_all.bat`` (or start_all.vbs).  This supervisor runs hidden
(no console) and:

1. Ensures the elevated bridge is actually alive (UAC once; bridge runs as
   pythonw in the background, no terminal window);
2. Starts the cross-round auto-decision runner hidden (no terminal window);
3. Starts the live-display GUI (the only visible window);
4. Monitors the GUI window; when it is closed, stops the runner and quits the
   elevated bridge, cleans locks, and exits.

If a suite instance is already running, a second launch just brings its GUI to
the front.  If an older standalone GUI/runner/bridge is running, the supervisor
adopts them and still cleans them up when the GUI is closed.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
import traceback
import uuid
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve()
AUTOMATION = HERE.parents[1]
SCRIPTS = HERE.parent
RUNS = AUTOMATION / "runs"
LIVE_DIR = RUNS / "live-display"
PYTHON = AUTOMATION / ".venv" / "Scripts" / "python.exe"
PYTHONW = AUTOMATION / ".venv" / "Scripts" / "pythonw.exe"
ENSURE_BRIDGE = SCRIPTS / "ensure_bridge.py"
RUNNER = SCRIPTS / "cross_round_runner.py"
GUI = SCRIPTS / "live_display_gui.py"

SUITE_LOCK = LIVE_DIR / "suite.lock"
SUITE_STATE = LIVE_DIR / "suite.json"
CROSS_LOCK = LIVE_DIR / "cross-round.lock"
CROSS_STOP = LIVE_DIR / "cross-round.stop"
RUNNER_LOG = LIVE_DIR / "cross-round.log"
GUI_LOG = LIVE_DIR / "live-display-gui.log"
LAUNCHER_LOG = LIVE_DIR / "suite-launcher.log"

BRIDGE_DIR = AUTOMATION / ".elevated_bridge"
BRIDGE_STATUS = BRIDGE_DIR / "status.json"
BRIDGE_REQUEST = BRIDGE_DIR / "request.json"
BRIDGE_RESPONSE = BRIDGE_DIR / "response.json"

_GUI_KEYWORDS = ("巫数乱斗", "监视器")


# --------------------------------------------------------------------------- logging
def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _setup_logging():
    LIVE_DIR.mkdir(parents=True, exist_ok=True)
    handle = LAUNCHER_LOG.open("a", encoding="utf-8", buffering=1)
    sys.stdout = handle
    sys.stderr = handle
    return handle


def log(message: str) -> None:
    try:
        print(f"[{_now()}] {message}", flush=True)
    except Exception:
        pass


# --------------------------------------------------------------------------- win32 helpers
def _pid_alive(pid: int) -> bool:
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        kernel32.CloseHandle(handle)
        return True
    except Exception:
        return False


def _find_gui_windows() -> list[tuple[int, str]]:
    result: list[tuple[int, str]] = []
    try:
        user32 = ctypes.windll.user32
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value
                if all(keyword in title for keyword in _GUI_KEYWORDS):
                    result.append((int(hwnd), title))
            except Exception:
                pass
            return True

        user32.EnumWindows(enum_proc(callback), 0)
    except Exception:
        pass
    return result


def _focus_gui() -> bool:
    windows = _find_gui_windows()
    if not windows:
        return False
    try:
        user32 = ctypes.windll.user32
        hwnd = windows[0][0]
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _message_box(text: str, title: str = "Endfield 跨轮自动测试", *, error: bool = True) -> None:
    try:
        flags = 0x40000 | 0x10000 | (0x10 if error else 0x40)  # TOPMOST|SETFOREGROUND|ICON
        ctypes.windll.user32.MessageBoxW(0, text, title, flags)
    except Exception:
        pass


def _creationflags_hidden() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run_hidden(args: list[str], *, timeout: float | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        args,
        cwd=str(AUTOMATION),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_creationflags_hidden(),
    )


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# --------------------------------------------------------------------------- lock
def _acquire_suite_lock() -> tuple[int | None, bool]:
    """Return (old live pid, acquired).  A second launch focuses the existing GUI."""
    try:
        old = _read_json(SUITE_LOCK)
        old_pid = int(old.get("pid", 0))
        if old_pid and old_pid != os.getpid() and _pid_alive(old_pid):
            if _focus_gui():
                log(f"已有套件实例在运行（supervisor pid={old_pid}），已把 GUI 调到前台。")
                return old_pid, False
            log(f"发现旧 supervisor pid={old_pid} 但找不到 GUI，尝试结束旧实例后重启。")
            subprocess.run(
                ["taskkill", "/PID", str(old_pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_creationflags_hidden(),
            )
            time.sleep(1.0)
    except Exception:
        pass
    _write_json_atomic(SUITE_LOCK, {"pid": os.getpid(), "started_at": _now()})
    return None, True


def _release_suite_lock() -> None:
    try:
        cur = _read_json(SUITE_LOCK)
        if int(cur.get("pid", 0)) in (0, os.getpid()):
            SUITE_LOCK.unlink()
    except OSError:
        pass
    except Exception:
        pass


# --------------------------------------------------------------------------- bridge
def bridge_state() -> tuple[bool, int, str | None]:
    data = _read_json(BRIDGE_STATUS)
    try:
        pid = int(data.get("pid", 0))
    except Exception:
        pid = 0
    state = data.get("state")
    return bool(pid and state == "ready" and _pid_alive(pid)), pid, state


def ensure_bridge() -> bool:
    ready, pid, state = bridge_state()
    if ready:
        log(f"管理员桥已在运行（PID {pid}），复用。")
        return True
    log(f"管理员桥未运行/状态过期（state={state}, pid={pid}），请求以管理员身份启动（UAC 请点“是”）...")
    try:
        result = _run_hidden([str(PYTHON), str(ENSURE_BRIDGE)], timeout=170)
        if result.stdout:
            for line in result.stdout.rstrip().splitlines():
                log(f"[bridge-setup] {line}")
        if result.returncode != 0:
            log(f"ensure_bridge 返回 {result.returncode}")
            return False
    except Exception as error:  # noqa: BLE001
        log(f"调用 ensure_bridge 失败: {type(error).__name__}: {error}")
        return False
    ready, pid, state = bridge_state()
    log(f"管理员桥就绪={ready} pid={pid} state={state}")
    return ready


def quit_bridge() -> None:
    ready, pid, _state = bridge_state()
    if not ready:
        log("管理员桥已不在运行，无需退出。")
        return
    log(f"向管理员桥发送退出请求（PID {pid}）...")
    request_id = uuid.uuid4().hex[:12]
    try:
        try:
            BRIDGE_RESPONSE.unlink()
        except OSError:
            pass
        _write_json_atomic(
            BRIDGE_REQUEST,
            {"id": request_id, "argv": ["__quit__"], "timeout": 5.0},
        )
    except Exception as error:  # noqa: BLE001
        log(f"写桥退出请求失败: {type(error).__name__}: {error}")
        return
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        data = _read_json(BRIDGE_STATUS)
        state = data.get("state")
        try:
            cur_pid = int(data.get("pid", 0))
        except Exception:
            cur_pid = 0
        if state == "stopped" or cur_pid != pid or not _pid_alive(pid):
            log(f"管理员桥已退出（state={state}）。")
            return
        time.sleep(0.2)
    log("警告：管理员桥在 25 秒内未确认退出；可能仍有请求在处理。")


# --------------------------------------------------------------------------- runner
def _runner_lock_pid() -> int:
    try:
        return int(_read_json(CROSS_LOCK).get("pid", 0))
    except Exception:
        return 0


def start_runner() -> subprocess.Popen | None:
    pid = _runner_lock_pid()
    if pid and _pid_alive(pid):
        log(f"检测到跨轮测试已在运行（PID {pid}），复用。")
        return None
    try:
        CROSS_LOCK.unlink()
    except OSError:
        pass
    try:
        CROSS_STOP.unlink()
    except OSError:
        pass

    LIVE_DIR.mkdir(parents=True, exist_ok=True)
    log_handle = RUNNER_LOG.open("a", encoding="utf-8")
    log_handle.write(f"\n[{_now()}] --- suite start runner ---\n")
    log_handle.flush()
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    run_id = f"cross-round-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    log(f"启动跨轮测试进程（无终端）：{run_id}")
    proc = subprocess.Popen(
        [str(PYTHON), str(RUNNER), "--run-id", run_id],
        cwd=str(AUTOMATION),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        creationflags=_creationflags_hidden(),
    )
    try:
        log_handle.close()
    except Exception:
        pass

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        lock_pid = _runner_lock_pid()
        if lock_pid and _pid_alive(lock_pid):
            log(f"跨轮测试已启动（runner PID {lock_pid}, launcher {proc.pid}）。")
            return proc
        if proc.poll() is not None:
            break
        time.sleep(0.2)
    tail = ""
    try:
        tail = "\n".join(RUNNER_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-12:])
    except Exception:
        pass
    raise RuntimeError(f"跨轮测试进程未正常启动（exit={proc.poll()}）。日志末尾：\n{tail}")


def stop_runner(runner_proc: subprocess.Popen | None) -> None:
    lock_pid = _runner_lock_pid()
    log(f"停止跨轮测试（lock PID {lock_pid or '?'}）...")
    try:
        CROSS_STOP.parent.mkdir(parents=True, exist_ok=True)
        CROSS_STOP.write_text("stop", encoding="ascii")
    except OSError as error:
        log(f"写停止标记失败: {error}")

    deadline = time.monotonic() + 18.0
    while time.monotonic() < deadline:
        lock_pid = _runner_lock_pid()
        lock_alive = bool(lock_pid and _pid_alive(lock_pid))
        proc_alive = runner_proc.poll() is None if runner_proc is not None else False
        if not lock_alive and not proc_alive:
            log("跨轮测试已退出。")
            break
        time.sleep(0.25)
    else:
        targets: list[int] = []
        lock_pid = _runner_lock_pid()
        if lock_pid and _pid_alive(lock_pid):
            targets.append(lock_pid)
        if runner_proc is not None and runner_proc.poll() is None:
            targets.append(runner_proc.pid)
        for target in dict.fromkeys(targets):
            log(f"跨轮测试未在超时内退出，强制结束 PID {target} 进程树。")
            subprocess.run(
                ["taskkill", "/PID", str(target), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_creationflags_hidden(),
            )
        time.sleep(0.6)

    for stale in (CROSS_STOP, CROSS_LOCK):
        try:
            stale.unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------- GUI
def start_gui() -> subprocess.Popen | None:
    windows = _find_gui_windows()
    if windows:
        log(f"检测到已有 GUI 窗口（hwnd={windows[0][0]}），复用并置前。")
        _focus_gui()
        return None

    LIVE_DIR.mkdir(parents=True, exist_ok=True)
    log_handle = GUI_LOG.open("a", encoding="utf-8")
    log_handle.write(f"\n[{_now()}] --- suite start GUI ---\n")
    log_handle.flush()
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    log("启动实时监视 GUI（唯一可见窗口）。")
    # Must use pythonw (GUI subsystem): launching Tk through a hidden console
    # python.exe (CREATE_NO_WINDOW) leaves its first window hidden by Windows.
    proc = subprocess.Popen(
        [str(PYTHONW), str(GUI)],
        cwd=str(AUTOMATION),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
    )
    try:
        log_handle.close()
    except Exception:
        pass

    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if _find_gui_windows():
            _focus_gui()
            log("GUI 已出现并置前。")
            return proc
        if proc.poll() is not None:
            break
        time.sleep(0.25)
    tail = ""
    try:
        tail = "\n".join(GUI_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-12:])
    except Exception:
        pass
    try:
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_creationflags_hidden(),
        )
    except Exception:
        pass
    raise RuntimeError(f"GUI 未在 20 秒内出现（exit={proc.poll()}）。日志末尾：\n{tail}")


# --------------------------------------------------------------------------- state / cleanup
def _write_suite_state(*, bridge_pid: int | None = None, runner_pid: int | None = None,
                       gui_pid: int | None = None) -> None:
    payload = _read_json(SUITE_STATE)
    payload.update({"supervisor_pid": os.getpid(), "updated_at": _now()})
    if bridge_pid is not None:
        payload["bridge_pid"] = bridge_pid
    if runner_pid is not None:
        payload["runner_pid"] = runner_pid
    if gui_pid is not None:
        payload["gui_pid"] = gui_pid
    windows = _find_gui_windows()
    if windows:
        payload["gui_hwnd"] = windows[0][0]
    _write_json_atomic(SUITE_STATE, payload)


def _cleanup(runner_proc: subprocess.Popen | None, gui_proc: subprocess.Popen | None) -> None:
    log("开始清理：停止跨轮测试并退出管理员桥。")
    try:
        stop_runner(runner_proc)
    except Exception as error:  # noqa: BLE001
        log(f"停止 runner 异常: {type(error).__name__}: {error}")
    try:
        quit_bridge()
    except Exception as error:  # noqa: BLE001
        log(f"退出桥异常: {type(error).__name__}: {error}")
    # Never leave a hidden GUI behind if startup failed halfway.
    if gui_proc is not None and not _find_gui_windows() and gui_proc.poll() is None:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(gui_proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_creationflags_hidden(),
            )
        except Exception:
            pass
    try:
        SUITE_STATE.unlink()
    except OSError:
        pass
    _release_suite_lock()
    log("套件已停止。")


def main() -> int:
    log_handle = _setup_logging()
    try:
        log(f"===== suite supervisor start pid={os.getpid()} =====")
        old_pid, acquired = _acquire_suite_lock()
        if not acquired:
            return 0

        runner_proc: subprocess.Popen | None = None
        gui_proc: subprocess.Popen | None = None
        try:
            if not ensure_bridge():
                raise RuntimeError(
                    "管理员桥未能启动。请确认 UAC 弹窗点“是”，或手动运行 "
                    "scripts\\start_elevated_bridge.bat 后重试。"
                )
            ready, bridge_pid, _ = bridge_state()
            _write_suite_state(bridge_pid=bridge_pid if ready else None)
            runner_proc = start_runner()
            _write_suite_state(runner_pid=_runner_lock_pid() or None)
            gui_proc = start_gui()
            _write_suite_state(gui_pid=gui_proc.pid if gui_proc is not None else None)
            log("套件运行中：关闭 GUI 窗口将自动停止跨轮测试并退出管理员桥。")
            while True:
                if not _find_gui_windows():
                    log("检测到 GUI 窗口已关闭。")
                    break
                time.sleep(0.4)
            return 0
        except Exception as error:  # noqa: BLE001
            log("启动/运行失败:\n" + traceback.format_exc())
            _message_box(
                f"套件启动失败：{error}\n\n详细日志：{LAUNCHER_LOG}",
                error=True,
            )
            return 1
        finally:
            _cleanup(runner_proc, gui_proc)
    finally:
        try:
            log(f"===== suite supervisor exit pid={os.getpid()} =====")
            log_handle.close()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:
        try:
            with LAUNCHER_LOG.open("a", encoding="utf-8") as _h:
                _h.write(f"[{_now()}] fatal:\n{traceback.format_exc()}\n")
        except OSError:
            pass
        raise
