@echo off
cd /d "%~dp0"
echo Диагностика микрофона и Vosk (консольная версия).
echo Говорите: "Джарвис, открой калькулятор"
echo.
python -m jarvis --diag
echo.
pause
