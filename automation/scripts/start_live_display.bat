@echo off
cd /d "%~dp0.."
".venv\Scripts\pythonw.exe" "scripts\live_display_gui.py" %*
