@echo off
setlocal
cd /d "%~dp0"

set "PORT=%~1"
if "%PORT%"=="" set "PORT=8765"
set "INPUT=%~2"
if "%INPUT%"=="" set "INPUT=mic"

if not exist ".venv\Scripts\python.exe" (
    echo [start_live] Virtual env not found. Run install.ps1 first.
    pause
    exit /b 1
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LLM_DISABLED=1"

echo [start_live] Starting live transcription (input=%INPUT%, no AI) on port %PORT%
".venv\Scripts\python.exe" -u live.py --port %PORT% --rulebook coc7 --module module_tinda --input %INPUT%
if errorlevel 1 pause
