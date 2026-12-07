@echo off
title JARVIS // Brain & PWA Server
call venv\Scripts\activate.bat
echo Starting Jarvis Personal AI Agent on http://localhost:8000 ...
uvicorn server:app --host 0.0.0.0 --port 8000
pause
