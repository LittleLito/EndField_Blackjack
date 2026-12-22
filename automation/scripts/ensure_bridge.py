"""Ensure the elevated bridge is actually alive; start it via UAC if needed.

Called by ``start_cross_round_auto.bat`` before the runner starts.  A stale
``status.json`` must never make the runner wait forever for a dead bridge.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve()
AUTOMATION = HERE.parents[1]
BRIDGE_DIR = AUTOMATION / ".elevated_bridge"
STATUS = BRIDGE_DIR / "status.json"
REQUEST = BRIDGE_DIR / "request.json"
RESPONSE = BRIDGE_DIR / "response.json"
PS1 = AUTOMATION / "scripts" / "start_elevated_bridge.ps1"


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


def bridge_state() -> tuple[bool, int, str | None]:
    try:
        data = json.loads(STATUS.read_text(encoding="utf-8"))
        state = data.get("state")
        pid = int(data.get("pid", 0))
        if state == "ready" and pid and _pid_alive(pid):
            return True, pid, state
        return False, pid, state
    except Exception:
        return False, 0, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查/启动管理员桥")
    parser.add_argument("--check", action="store_true", help="只检查，不尝试启动")
    parser.add_argument("--timeout", type=float, default=30.0, help="等待桥就绪秒数")
    args = parser.parse_args(argv)

    ready, pid, state = bridge_state()
    if ready:
        print(f"[bridge] 管理员桥运行中 (PID {pid})")
        return 0
    if state == "ready" and pid:
        print(f"[bridge] 管理员桥状态过期：PID {pid} 已退出，需要重启。")
    else:
        print("[bridge] 管理员桥未运行。")
    if args.check:
        return 1

    # A dead bridge cannot consume stale requests; remove them so a new bridge
    # does not accidentally execute an old capture/click.
    for stale in (REQUEST, RESPONSE):
        try:
            stale.unlink()
        except OSError:
            pass

    print("[bridge] 正在请求以管理员身份启动管理员桥；请在 UAC 弹窗点“是”...", flush=True)
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS1)],
            cwd=str(AUTOMATION),
            timeout=120,
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
        )
    except Exception as error:  # noqa: BLE001
        print(f"[bridge] 启动脚本失败: {type(error).__name__}: {error}", flush=True)
        return 1
    if proc.returncode != 0:
        print(f"[bridge] 管理员启动未完成（PowerShell rc={proc.returncode}）。请确认 UAC 已允许，"
              "或手动运行 scripts\\start_elevated_bridge.bat。", flush=True)
        if proc.stderr and proc.stderr.strip():
            print(proc.stderr.strip()[-500:], flush=True)
        return 1

    deadline = time.monotonic() + args.timeout
    while time.monotonic() < deadline:
        ready, pid, state = bridge_state()
        if ready:
            print(f"[bridge] 管理员桥已启动 (PID {pid})", flush=True)
            return 0
        time.sleep(0.5)
    print("[bridge] 管理员桥仍未就绪：请检查弹出的管理员窗口/UAC，"
          "或手动运行 scripts\\start_elevated_bridge.bat。", flush=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
