@echo off
rem Double-click me to open the CV Radar index-builder popup window.
rem The build runs in its own background process, so you can close the
rem window and it keeps going. Reopen this file anytime to watch progress.
cd /d "%~dp0"
start "" ".venv\Scripts\pythonw.exe" scripts\build_gui.py
