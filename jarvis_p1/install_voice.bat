@echo off
setlocal
cd /d "%~dp0"
echo ========================================
echo JARVIS - установка голосового режима
echo ========================================
where python >nul 2>nul
if errorlevel 1 (
  echo Python не найден в PATH. Установите Python 3.10+ с python.org и повторите.
  pause
  exit /b 1
)
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 (
  echo.
  echo Не удалось установить зависимости. Смотрите ошибку выше.
  echo Если не ставится pyaudio - это не критично, используется sounddevice.
  pause
)
python download_vosk_model.py
if errorlevel 1 (
  echo.
  echo Модель Vosk не установлена. Голосовой режим работать не будет.
  echo Скачайте вручную: https://alphacephei.com/vosk/models
  pause
  exit /b 1
)
echo.
echo Проверка окружения...
python -m jarvis --check
echo.
echo Готово. Запустите run_jarvis.bat
pause
