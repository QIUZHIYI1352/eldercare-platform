@echo off
setlocal
cd /d "%~dp0"
if not exist "data\care_research\candidate.json" (
    echo Research model missing. See docs and run python -m scripts.train_care.
    pause
    exit /b 1
)
set "ELDERCARE_HOST=127.0.0.1"
set "CARE_RESEARCH_MODEL=1"
if exist "data\care_research\runtime\.venv\Scripts\python.exe" (
    "data\care_research\runtime\.venv\Scripts\python.exe" -B run.py
    if errorlevel 1 pause
) else (
    call "%~dp0start_server.bat"
)
