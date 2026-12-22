@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
echo ============================================================
echo   跨轮自动决策 - 自动抽/停；轮末商店由你手动处理
echo ============================================================
echo   * 决策界面出现：自动采集信息 → C# 判断 → 点击抽牌/停牌
echo   * 点数小结 / 商店：脚本只等待，不点击；请手动继续并选购
echo   * 退出商店后：自动接管下一轮，无需重新开启
echo   * 终局结算：自动停止；也可运行 stop_cross_round_auto.bat 中途停止
echo   * 请保持游戏窗口在前台；关闭本窗口或 Ctrl+C 也可停止任务
echo   * 仅用于训练模式；不会自动购买商品、点“再来一局”或开始匹配
echo   * 管理员桥若未运行，会自动请求以管理员身份启动（UAC 请点“是”）
echo.
".venv\Scripts\python.exe" "scripts\ensure_bridge.py"
if errorlevel 1 (
  echo [错误] 管理员桥未就绪，无法开始。
  echo 请确认 UAC 提示已允许，或手动运行 scripts\start_elevated_bridge.bat 后再重试。
  pause
  exit /b 1
)
echo.
echo 正在启动跨轮自动决策...
echo 实时状态请查看“巫数乱斗·实机采集监视器”窗口；没有打开可运行 scripts\start_live_display.bat。
echo.
".venv\Scripts\python.exe" "scripts\cross_round_runner.py"
set "RC=%ERRORLEVEL%"
echo.
echo 跨轮自动决策已结束（退出码 %RC%）。
pause
