"""Local elevated command bridge for MaaFramework capture/click calibration.

The Endfield client runs with ``requireAdministrator``. A medium-integrity
process can capture it with ScreenDC but MaaFW's Seize input is blocked by
UIPI, so clicks do not reach the game. The user launches this script once as
Administrator; it then runs *only* allow-listed commands of this project's
``endfield_autotest`` CLI, requested via a local JSON file:

    automation/.elevated_bridge/request.json
      {"id": "...", "argv": ["click", "856", "658", "--capture-after"]}

Responses are written atomically to ``response.json`` in the same folder.
No network listener is opened and no arbitrary shell is executed.

Run: right-click scripts/start_elevated_bridge.bat -> Run as administrator
     (or an elevated terminal: .venv\\Scripts\\python.exe scripts\\elevated_bridge.py)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
AUTOMATION_ROOT = HERE.parent
BRIDGE_DIR = AUTOMATION_ROOT / ".elevated_bridge"
REQUEST = BRIDGE_DIR / "request.json"
RESPONSE = BRIDGE_DIR / "response.json"
STATUS = BRIDGE_DIR / "status.json"
LOG = BRIDGE_DIR / "bridge.log"
ALLOWED = {"capture", "click", "recommend", "analyze-screenshot", "probe", "evaluate", "record-round"}
CONSOLE_PYTHON = AUTOMATION_ROOT / ".venv" / "Scripts" / "python.exe"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _log(message: str) -> None:
    line = f"[{_now()}] {message}"
    try:
        if sys.stdout is not None:
            print(line, flush=True)
    except Exception:
        pass
    try:
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def _write_atomic(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _run(argv: list[str], timeout: float) -> dict:
    if not argv or argv[0] not in ALLOWED:
        return {"returncode": 2, "stdout": "", "stderr": f"command not allowed: {argv[:1]}"}
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    started = time.monotonic()
    python_exe = CONSOLE_PYTHON if CONSOLE_PYTHON.is_file() else Path(sys.executable)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        completed = subprocess.run(
            [str(python_exe), "-m", "endfield_autotest", *argv],
            cwd=str(AUTOMATION_ROOT),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creationflags,
        )
        return {
            "returncode": completed.returncode,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
            "duration_s": round(time.monotonic() - started, 3),
        }
    except subprocess.TimeoutExpired as error:
        return {
            "returncode": 124,
            "stdout": (error.stdout or "") if isinstance(error.stdout, str) else "",
            "stderr": f"timeout after {timeout}s",
            "duration_s": round(time.monotonic() - started, 3),
        }


def main() -> int:
    BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
    for stale in (REQUEST, RESPONSE):
        try:
            stale.unlink()
        except FileNotFoundError:
            pass
    _write_atomic(STATUS, {"state": "ready", "pid": os.getpid(), "started_at": _now(), "cwd": str(AUTOMATION_ROOT)})
    _log(f"bridge ready pid={os.getpid()} cwd={AUTOMATION_ROOT}")
    try:
        while True:
            if not REQUEST.exists():
                time.sleep(0.12)
                continue
            claimed = BRIDGE_DIR / "processing.json"
            try:
                os.replace(REQUEST, claimed)
                payload = json.loads(claimed.read_text(encoding="utf-8"))
            except Exception as error:  # noqa: BLE001
                _log(f"bad request: {error}")
                try:
                    claimed.unlink()
                except OSError:
                    pass
                continue
            finally:
                try:
                    claimed.unlink()
                except OSError:
                    pass
            request_id = str(payload.get("id", ""))
            argv = [str(item) for item in payload.get("argv", [])]
            if argv and argv[0] == "__ping__":
                _write_atomic(RESPONSE, {"id": request_id, "returncode": 0, "stdout": "pong", "stderr": ""})
                continue
            if argv and argv[0] == "__quit__":
                _write_atomic(RESPONSE, {"id": request_id, "returncode": 0, "stdout": "bye", "stderr": ""})
                _log("quit requested")
                break
            timeout = float(payload.get("timeout", 180))
            _log(f"run {request_id}: {argv}")
            try:
                result = _run(argv, timeout)
            except Exception:  # noqa: BLE001
                result = {"returncode": 1, "stdout": "", "stderr": traceback.format_exc()}
            result["id"] = request_id
            _write_atomic(RESPONSE, result)
            _log(f"done {request_id}: rc={result.get('returncode')}")
    finally:
        try:
            _write_atomic(STATUS, {"state": "stopped", "pid": os.getpid(), "stopped_at": _now()})
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:
        try:
            with LOG.open("a", encoding="utf-8") as _handle:
                _handle.write(f"[{_now()}] fatal:\n{traceback.format_exc()}\n")
        except OSError:
            pass
        raise
