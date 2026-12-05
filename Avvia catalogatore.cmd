@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
title Catalogatore Yu-Gi-Oh! - Telegram
color 0B
".venv\Scripts\python.exe" -u -B -X utf8 telegram_scanner.py
set "esito_catalogatore=%ERRORLEVEL%"
if not "%esito_catalogatore%"=="0" pause
exit /b %esito_catalogatore%
