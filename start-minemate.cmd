@echo off
setlocal
set "MINEMATE_LAUNCHER_ROOT=%~dp0"
set "MINEMATE_PY=%MINEMATE_LAUNCHER_ROOT%agent\.venv\Scripts\pythonw.exe"
if not exist "%MINEMATE_PY%" set "MINEMATE_PY=%MINEMATE_LAUNCHER_ROOT%.venv\Scripts\pythonw.exe"
if not exist "%MINEMATE_PY%" (
    echo Missing pythonw.exe in agent\.venv or .venv.
    echo Create a Python 3.12 environment and install agent\requirements.txt first. See README.md.
    pause
    exit /b 1
)
start "" "%MINEMATE_PY%" "%MINEMATE_LAUNCHER_ROOT%launcher.py"
endlocal
