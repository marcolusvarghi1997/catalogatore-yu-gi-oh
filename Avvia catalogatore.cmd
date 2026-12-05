@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Ambiente Python del catalogatore mancante. Consulta README.md.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -B -X utf8 -m telegram.finestra
