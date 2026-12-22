"""Client for the local elevated bridge: send one allow-listed CLI request and wait.

Usage:
    python scripts/bridge_call.py capture --run-id live --tag 010 --analyze
    python scripts/bridge_call.py click 856 658 --capture-after --run-id live --tag after-click

Run this from the normal terminal after the user has started the elevated bridge
(scripts/start_elevated_bridge.bat). The bridge is local-file only.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
import ctypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUTOMATION_ROOT = HERE.parent
BRIDGE_DIR = AUTOMATION_ROOT / ".elevated_bridge"
REQUEST = BRIDGE_DIR / "request.json"
RESPONSE = BRIDGE_DIR / "response.json"
STATUS = BRIDGE_DIR / "status.json"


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


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
    if not STATUS.is_file():
        print("elevated bridge is not running: status.json missing. 请先以管理员运行 scripts/start_elevated_bridge.bat")
        return 3
    try:
        status = json.loads(STATUS.read_text(encoding="utf-8"))
    except Exception as error:
        print(f"cannot read bridge status: {error}")
        return 3
    if status.get("state") != "ready":
        print(f"elevated bridge not ready: {status}")
        return 3
    try:
        bridge_pid = int(status.get("pid", 0))
    except Exception:
        bridge_pid = 0
    if not bridge_pid or not _pid_alive(bridge_pid):
        print(
            f"管理员桥未运行（status.json 里的 PID {bridge_pid or '?'} 已退出）。"
            "请重新运行 scripts\\start_elevated_bridge.bat，或直接双击 start_cross_round_auto.bat（会自动请求启动）。",
            file=sys.stderr,
        )
        return 3
    # Remove a stale response so we cannot match the wrong id.
    try:
        RESPONSE.unlink()
    except FileNotFoundError:
        pass
    request_id = uuid.uuid4().hex[:12]
    default_timeout = "28800" if "--auto-rounds" in argv else "300"
    run_timeout = float(os.environ.get("ENDFIELD_BRIDGE_TIMEOUT", default_timeout))
    payload = {"id": request_id, "argv": argv, "timeout": run_timeout}
    tmp = REQUEST.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, REQUEST)
    deadline = time.monotonic() + run_timeout + 10
    last_alive_check = time.monotonic()
    while time.monotonic() < deadline:
        if time.monotonic() - last_alive_check >= 1.0:
            last_alive_check = time.monotonic()
            if not _pid_alive(bridge_pid):
                print(
                    f"管理员桥进程已退出（PID {bridge_pid}）；停止等待。"
                    "请重新运行 scripts\\start_elevated_bridge.bat 或 start_cross_round_auto.bat。",
                    file=sys.stderr,
                )
                return 3
        if RESPONSE.is_file():
            try:
                data = json.loads(RESPONSE.read_text(encoding="utf-8"))
            except Exception:
                time.sleep(0.1)
                continue
            if data.get("id") != request_id:
                time.sleep(0.1)
                continue
            if data.get("stdout"):
                print(data["stdout"], end="" if data["stdout"].endswith("\n") else "\n")
            if data.get("stderr"):
                print(data["stderr"], file=sys.stderr, end="" if data["stderr"].endswith("\n") else "\n")
            print(f"[bridge] rc={data.get('returncode')} duration={data.get('duration_s', '?')}s", file=sys.stderr)
            return int(data.get("returncode", 1))
        time.sleep(0.15)
    print(f"timeout waiting for elevated bridge response (id={request_id})", file=sys.stderr)
    return 4


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
