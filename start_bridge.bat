@echo off
title JARVIS // Local Device Bridge
call venv\Scripts\activate.bat
echo Starting Jarvis Local Device Bridge...
python local_bridge.py
pause
