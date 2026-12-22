"""Long-lived JSON-lines client for the C# decision engine."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
import uuid
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import Any, Sequence

from .schema import (
    DecisionRequest,
    DecisionResponse,
    EffectSpec,
    PlayerState,
    RoundView,
    Utility,
    initial_beliefs,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SOLVER_PROJECT = PROJECT_ROOT / "csharp" / "EndField.Blackjack" / "EndField.Blackjack.csproj"
SOLVER_EXE_RELEASE = PROJECT_ROOT / "csharp" / "EndField.Blackjack" / "bin" / "Release" / "net10.0" / "EndField.Blackjack.exe"
SOLVER_EXE_DEBUG = PROJECT_ROOT / "csharp" / "EndField.Blackjack" / "bin" / "Debug" / "net10.0" / "EndField.Blackjack.exe"

_EOF = object()


class SolverError(RuntimeError):
    """The decision engine failed or returned an invalid response."""


def solver_executable(explicit: str | os.PathLike[str] | None = None, *, prefer_debug: bool = False) -> Path:
    """Locate the compiled solver, honouring ``ENDFIELD_SOLVER_EXE``."""
    if explicit is not None:
        path = Path(explicit)
        if not path.is_file():
            raise SolverError(f"指定的求解器不存在: {path}")
        return path
    env = os.environ.get("ENDFIELD_SOLVER_EXE")
    if env:
        path = Path(env)
        if not path.is_file():
            raise SolverError(f"ENDFIELD_SOLVER_EXE 指向的文件不存在: {path}")
        return path
    candidates = [SOLVER_EXE_DEBUG, SOLVER_EXE_RELEASE] if prefer_debug else [SOLVER_EXE_RELEASE, SOLVER_EXE_DEBUG]
    for path in candidates:
        if path.is_file():
            return path
    raise SolverError(
        f"找不到已编译求解器: {SOLVER_EXE_RELEASE}\n"
        "请先执行: dotnet build csharp/EndField.Blackjack/EndField.Blackjack.csproj -c Release"
    )


def build_solver(*, configuration: str = "Release") -> subprocess.CompletedProcess[str]:
    """Compile the workspace solver (no NuGet packages are required)."""
    return subprocess.run(
        ["dotnet", "build", str(SOLVER_PROJECT), "-c", configuration, "--nologo"],
        cwd=str(PROJECT_ROOT), text=True, encoding="utf-8", errors="replace", capture_output=True,
    )


def ensure_solver(*, build_if_missing: bool = True) -> Path:
    try:
        return solver_executable()
    except SolverError:
        if not build_if_missing:
            raise
        result = build_solver()
        if result.returncode != 0 or not SOLVER_EXE_RELEASE.is_file():
            raise SolverError(f"构建求解器失败:\n{result.stdout}\n{result.stderr}")
        return SOLVER_EXE_RELEASE


class SolverClient:
    """Persistent ``EndField.Blackjack.exe serve`` subprocess.

    A single process handles thousands of decisions without paying .NET startup
    cost each time. Requests and responses are UTF-8 JSON lines.
    """

    def __init__(
        self,
        executable: str | os.PathLike[str] | None = None,
        *,
        timeout: float = 180.0,
        auto_build: bool = False,
    ) -> None:
        self.executable = ensure_solver(build_if_missing=auto_build) if executable is None else solver_executable(executable)
        self.timeout = timeout
        self._process: subprocess.Popen[bytes] | None = None
        self._responses: queue.Queue[Any] = queue.Queue()
        self._stderr: deque[str] = deque(maxlen=40)
        self._lock = threading.Lock()

    # ---- process / stream management -------------------------------------
    def start(self) -> "SolverClient":
        if self._process is not None and self._process.poll() is None:
            return self
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        self._process = subprocess.Popen(
            [str(self.executable), "serve"],
            cwd=str(PROJECT_ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            creationflags=flags,
        )
        self._responses = queue.Queue()
        self._stderr.clear()
        # Bind the queues/process to the reader so a late EOF from an old process
        # can never poison a restarted process's response queue.
        threading.Thread(
            target=self._read_stdout,
            args=(self._process, self._responses),
            name="solver-stdout",
            daemon=True,
        ).start()
        threading.Thread(
            target=self._read_stderr,
            args=(self._process,),
            name="solver-stderr",
            daemon=True,
        ).start()
        return self

    def _read_stdout(self, process: subprocess.Popen[bytes], responses: queue.Queue[Any]) -> None:
        assert process.stdout
        try:
            for raw_line in process.stdout:
                text = raw_line.decode("utf-8-sig", errors="replace").strip()
                if text:
                    responses.put(text)
        except Exception as error:  # pragma: no cover - defensive
            responses.put(error)
        finally:
            responses.put(_EOF)

    def _read_stderr(self, process: subprocess.Popen[bytes]) -> None:
        assert process.stderr
        try:
            for raw_line in process.stderr:
                self._stderr.append(raw_line.decode("utf-8", errors="replace").rstrip())
        except Exception:
            pass

    def close(self) -> None:
        process = self._process
        self._process = None
        if process is None:
            return
        try:
            if process.stdin:
                process.stdin.close()
            process.wait(timeout=3)
        except Exception:
            process.kill()
            try:
                process.wait(timeout=3)
            except Exception:
                pass

    def __enter__(self) -> "SolverClient":
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.close()

    # ---- transport --------------------------------------------------------
    def call(self, request: DecisionRequest) -> DecisionResponse:
        """Send one request, preserving the caller's request_id for log correlation."""
        request_id = request.request_id or f"req-{uuid.uuid4().hex[:12]}"
        wire = replace(request, request_id=request_id).to_wire()
        wire["op"] = request.op
        payload = json.dumps(wire, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        operation = request.op
        with self._lock:
            self.start()
            assert self._process and self._process.stdin
            try:
                self._process.stdin.write(payload + b"\n")
                self._process.stdin.flush()
            except (BrokenPipeError, OSError) as error:
                raise SolverError(f"求解器进程已退出，无法发送请求: {error}；stderr: {self._stderr_tail()}") from error
            deadline = time.monotonic() + self.timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.close()
                    raise SolverError(f"求解器请求超时（{self.timeout:g}s，request_id={request_id}）；stderr: {self._stderr_tail()}")
                try:
                    item = self._responses.get(timeout=remaining)
                except queue.Empty:
                    continue
                if item is _EOF:
                    raise SolverError(f"求解器意外退出；stderr: {self._stderr_tail()}")
                if isinstance(item, Exception):
                    raise SolverError(f"读取求解器响应失败: {item}")
                try:
                    data = json.loads(str(item))
                except json.JSONDecodeError as error:
                    raise SolverError(f"求解器输出不是合法 JSON: {item!r}") from error
                if data.get("ok") is not True:
                    raise SolverError(f"求解器报错: {data.get('error') or data}")
                if data.get("request_id") not in (None, request_id):
                    raise SolverError(f"响应 request_id 不匹配: 期望 {request_id}, 实际 {data.get('request_id')}")
                response = DecisionResponse.from_wire(data)
                if operation == "decide":
                    if response.action not in ("draw", "stand"):
                        raise SolverError(f"求解器返回了非法动作: {response.action!r}")
                    for key in ("value_if_stand", "value_if_draw", "value"):
                        value = getattr(response, key)
                        if not isinstance(value, (int, float)):
                            raise SolverError(f"求解器响应缺少 {key}: {data}")
                return response

    def _stderr_tail(self) -> str:
        return " | ".join(list(self._stderr)[-8:]) or "(empty)"

    # ---- high-level helpers ----------------------------------------------
    def decide(
        self,
        view: RoundView,
        observer_pid: int = 0,
        *,
        mode: str = "equilibrium",
        utility: Utility | None = None,
        beliefs: dict[int, dict[str, float]] | None = None,
        courage: float = 0.4,
        patience: int | None = None,
        request_id: str | None = None,
    ) -> DecisionResponse:
        request = DecisionRequest(
            view=view,
            observer_pid=observer_pid,
            mode=mode,
            utility=utility,
            beliefs=beliefs,
            courage=courage,
            patience=patience,
            request_id=request_id or f"decide-{uuid.uuid4().hex[:12]}",
        )
        return self.call(request)

    def update_beliefs(
        self,
        view: RoundView,
        actions: dict[int, str],
        *,
        observer_pid: int = 0,
        beliefs: dict[int, dict[str, float]] | None = None,
        utility: Utility | None = None,
        patience: int | None = None,
        request_id: str | None = None,
    ) -> dict[int, dict[str, float]]:
        """Bayes-update opponent posteriors using the state *before* the actions."""
        if beliefs is None:
            beliefs = initial_beliefs(observer_pid)
        request = DecisionRequest(
            view=view,
            observer_pid=observer_pid,
            mode="mixture",
            utility=utility,
            beliefs=beliefs,
            actions={int(pid): str(action) for pid, action in actions.items()},
            patience=patience,
            request_id=request_id or f"belief-{uuid.uuid4().hex[:12]}",
            op="update_beliefs",
        )
        response = self.call(request)
        if response.beliefs is None:
            raise SolverError("update_beliefs 响应缺少 beliefs")
        return response.beliefs
