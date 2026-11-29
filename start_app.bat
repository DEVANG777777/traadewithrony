@echo off
cd /d "%~dp0"
echo Starting TradeWithRony Angel One SmartAPI Terminal on http://localhost:8000 ...
start "" http://localhost:8000
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
pause
