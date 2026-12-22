@echo off
rem Adds the small language model that explains suggestions in plain English (optional, needed once).
cd /d "%~dp0"
if not exist .venv (
  echo Start LinkGuard once with start.bat first, then run this file again.
  pause
  exit /b 1
)
call .venv\Scripts\activate
echo Step 1 of 2: installing the library that runs the model...
pip install -q -r requirements-llm.txt || goto failed
echo Step 2 of 2: getting the model (2.6 GB)...
python -m pipeline.get_explainer || goto failed
echo Done. Every suggestion now comes with an explanation.
pause
exit /b 0
:failed
echo That did not work, the message above says why. LinkGuard runs without it: its rules write the explanations.
pause
exit /b 1
