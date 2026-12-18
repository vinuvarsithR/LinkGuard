@echo off
cd /d "%~dp0"
if not exist .venv (
  echo Creating virtual environment...
  python -m venv .venv
)
call .venv\Scripts\activate
echo Installing requirements (first run takes a minute)...
pip install -q -r requirements.txt
echo Starting LinkGuard at http://localhost:8000
python server.py
pause
