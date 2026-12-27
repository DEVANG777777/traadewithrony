@echo off
cd /d "%~dp0"
echo Starting TradeWithRony Angel One SmartAPI Terminal on http://127.0.0.1:8001 ...
start "" http://127.0.0.1:8001
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8001
) else (
    python -m uvicorn app.main:app --host 127.0.0.1 --port 8001
)
pause
