"""Root start.bat: dependency gates, China mirror install, then suite start."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

START = Path(__file__).resolve().parents[2] / "start.bat"


def _run_check_only(env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    command_line = subprocess.list2cmdline([str(START), "--check-only"])
    return subprocess.run(
        ["cmd.exe", "/d", "/c", command_line],
        input=b"\n" if env is not None else None,
        capture_output=True,
        timeout=180,
        env=env,
    )


def test_root_start_bat_checks_deps_uses_china_mirrors_and_calls_start_all() -> None:
    raw = START.read_bytes()
    assert raw.startswith(b"@echo off\r\n")
    assert not raw.startswith(b"\xef\xbb\xbf")
    text = raw.decode("utf-8")
    assert "\n" not in text.replace("\r\n", "")
    for needle in (
        "dotnet --list-sdks",
        "py -3.13",
        "python -c",
        "pip install",
        "pypi.tuna.tsinghua.edu.cn/simple",
        "mirrors.aliyun.com/pypi/simple/",
        'call "%~dp0automation\\start_all.bat"',
        "未检测到 .NET 10 SDK",
        "未检测到可用的 Python",
    ):
        assert needle in text, needle


def test_root_start_bat_check_only_passes_in_prepared_env() -> None:
    result = _run_check_only()
    output = (result.stdout + result.stderr).decode("utf-8", "replace")
    assert result.returncode == 0, output
    assert "[OK] .NET 10 SDK" in output
    assert "[OK] Python " in output
    assert "[OK] Python 依赖包" in output
    assert "[OK] C# 求解器" in output
    assert "[OK] 依赖检查通过" in output


def test_root_start_bat_prompts_for_missing_dotnet_and_python() -> None:
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    only_windows = os.pathsep.join(
        [os.path.join(system_root, "System32"), system_root]
    )
    dotnet = shutil.which("dotnet")
    if not dotnet:
        raise AssertionError("this test needs a .NET 10 SDK installation")

    no_dotnet = os.environ.copy()
    no_dotnet["PATH"] = only_windows
    result = _run_check_only(no_dotnet)
    output = (result.stdout + result.stderr).decode("utf-8", "replace")
    assert result.returncode == 1
    assert "未检测到 .NET 10 SDK" in output
    assert "重新双击本文件" in output

    no_python = os.environ.copy()
    no_python["PATH"] = os.pathsep.join([only_windows, str(Path(dotnet).parent)])
    result = _run_check_only(no_python)
    output = (result.stdout + result.stderr).decode("utf-8", "replace")
    assert result.returncode == 1
    assert "未检测到可用的 Python" in output
    assert "重新双击本文件" in output
