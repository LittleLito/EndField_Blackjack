@echo off
chcp 65001 >nul
setlocal EnableExtensions

set "VENV_PY=%~dp0automation\.venv\Scripts\python.exe"
set "REQ=%~dp0automation\requirements.txt"
set "SOLVER_EXE=%~dp0csharp\EndField.Blackjack\bin\Release\net10.0\EndField.Blackjack.exe"
set "CHECK_ONLY="
if /I "%~1"=="--check-only" set "CHECK_ONLY=1"

cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"

echo ============================================================
echo   Endfield Blackjack - 启动前依赖检查
echo ============================================================

rem ---------- 1. .NET 10 SDK ----------
where dotnet >nul 2>nul
if errorlevel 1 goto :missing_dotnet
set "DOTNET10_OK="
for /f "tokens=1 delims=." %%V in ('dotnet --list-sdks 2^>nul') do (
    if "%%V"=="10" set "DOTNET10_OK=1"
)
if not defined DOTNET10_OK goto :missing_dotnet
echo [OK] .NET 10 SDK

rem ---------- 2. Python ----------
set "SYS_PY="
py -3.13 -c "import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 9) else 3)" >nul 2>nul
if not errorlevel 1 set "SYS_PY=py -3.13"
if defined SYS_PY goto :python_found
python -c "import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 9) else 3)" >nul 2>nul
if not errorlevel 1 set "SYS_PY=python"
if defined SYS_PY goto :python_found
py -3 -c "import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 9) else 3)" >nul 2>nul
if not errorlevel 1 set "SYS_PY=py -3"
if not defined SYS_PY goto :missing_python
:python_found
set "PY_VERSION="
for /f "delims=" %%V in ('%SYS_PY% -c "import platform; print(platform.python_version())" 2^>nul') do set "PY_VERSION=%%V"
echo [OK] Python %PY_VERSION% (%SYS_PY%)

rem ---------- 3. automation\.venv ----------
if exist "%VENV_PY%" goto :venv_ready
echo [..] 未找到 automation\.venv，正在创建虚拟环境...
%SYS_PY% -m venv "%~dp0automation\.venv"
if errorlevel 1 goto :venv_failed
if not exist "%VENV_PY%" goto :venv_failed
:venv_ready
"%VENV_PY%" -c "import sys" >nul 2>nul
if errorlevel 1 goto :venv_failed

rem ---------- 4. Python packages ----------
"%VENV_PY%" -c "import maa, PIL, numpy, pytest" >nul 2>nul
if not errorlevel 1 goto :packages_ready
echo [..] 检测到 Python 依赖包缺失，正在通过清华 TUNA 镜像安装...
"%VENV_PY%" -m pip --version >nul 2>nul
if errorlevel 1 "%VENV_PY%" -m ensurepip --upgrade >nul 2>nul
if not exist "%REQ%" goto :missing_files
"%VENV_PY%" -m pip install --disable-pip-version-check --no-input --prefer-binary --timeout 60 --retries 2 -i https://pypi.tuna.tsinghua.edu.cn/simple --trusted-host pypi.tuna.tsinghua.edu.cn -r "%REQ%"
if errorlevel 1 (
    echo.
    echo [..] 清华镜像失败，改用阿里云 PyPI 镜像重试...
    "%VENV_PY%" -m pip install --disable-pip-version-check --no-input --prefer-binary --timeout 60 --retries 2 -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com -r "%REQ%"
    if errorlevel 1 goto :pip_failed
)
"%VENV_PY%" -c "import maa, PIL, numpy, pytest" >nul 2>nul
if errorlevel 1 goto :pip_failed
:packages_ready
echo [OK] Python 依赖包

rem ---------- 5. C# solver ----------
if exist "%SOLVER_EXE%" goto :solver_ready
echo [..] 未找到已编译的 C# 求解器，正在用 .NET 10 构建...
dotnet build "%~dp0csharp\EndField.Blackjack\EndField.Blackjack.csproj" -c Release --nologo
if errorlevel 1 goto :build_failed
if not exist "%SOLVER_EXE%" goto :build_failed
:solver_ready
echo [OK] C# 求解器

if defined CHECK_ONLY (
    echo.
    echo [OK] 依赖检查通过。
    exit /b 0
)

if not exist "%~dp0automation\start_all.bat" goto :missing_files
echo.
echo ============================================================
echo   依赖检查通过，正在启动整套软件...
echo ============================================================
call "%~dp0automation\start_all.bat"
if errorlevel 1 goto :start_failed
echo 已启动。请查看实时监视 GUI；关闭 GUI 会停止后台进程。
exit /b 0

:missing_dotnet
echo.
echo [错误] 未检测到 .NET 10 SDK。
echo 请先安装 .NET 10 SDK，安装完成后重新双击本文件。
echo 下载地址: https://dotnet.microsoft.com/zh-cn/download/dotnet/10.0
goto :fail_pause

:missing_python
echo.
echo [错误] 未检测到可用的 Python（需要 3.9 及以上，推荐 Python 3.13）。
echo 请先安装 Python 3.13，安装时勾选 Add Python to PATH，安装完成后重新双击本文件。
echo 下载地址: https://www.python.org/downloads/windows/
goto :fail_pause

:venv_failed
echo.
echo [错误] automation\.venv 虚拟环境缺失或不可用，自动创建也失败了。
echo 请确认 Python 安装完整，或删除 automation\.venv 后重新双击本文件。
goto :fail_pause

:pip_failed
echo.
echo [错误] Python 依赖包安装失败，已尝试清华 TUNA 与阿里云镜像。
echo 请检查网络连接后重新双击本文件。
goto :fail_pause

:build_failed
echo.
echo [错误] 未找到已编译的 C# 求解器，且使用 .NET 10 构建失败。
echo 请确认 .NET 10 SDK 安装完整并查看上方的构建错误。
goto :fail_pause

:missing_files
echo.
echo [错误] 项目文件不完整：找不到 automation\start_all.bat 或 automation\requirements.txt。
echo 请确认 start.bat 位于项目根目录，并保留了完整的 automation 文件夹。
goto :fail_pause

:start_failed
echo.
echo [错误] 启动 automation\start_all.bat 失败。
goto :fail_pause

:fail_pause
echo.
echo 按任意键退出...
pause >nul
exit /b 1
