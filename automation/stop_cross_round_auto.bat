@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "runs\live-display" mkdir "runs\live-display"
echo stop> "runs\live-display\cross-round.stop"
echo 已发送停止请求：
echo   * 正在等待/商店：约 1 秒内退出
echo   * 正在采集/点击：完成当前本次决策后退出
echo   * 若当前没有任务运行，残留标记会在下次启动时自动清除
ping -n 4 127.0.0.1 >nul
