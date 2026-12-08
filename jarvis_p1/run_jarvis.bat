@echo off
cd /d "%~dp0"
python -m jarvis
if errorlevel 1 (
  echo.
  echo JARVIS завершился с ошибкой. Смотрите текст выше и файл
  echo %%APPDATA%%\Jarvis\jarvis.log
  pause
)
