@echo off
cd /d "%~dp0"
title JARVIS // Local Device Bridge
echo Starting Jarvis Local Device Bridge...
echo Please check the JARVIS PC CONNECTOR window that opens.
".\venv\Scripts\python.exe" local_bridge.py
pause
