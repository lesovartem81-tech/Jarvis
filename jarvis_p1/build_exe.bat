@echo off
setlocal
cd /d "%~dp0"
echo ========================================
echo JARVIS - сборка .exe (PyInstaller)
echo ========================================
echo.
echo Python нужен ТОЛЬКО на этом компьютере, чтобы собрать .exe.
echo Готовую папку dist\Jarvis потом можно скопировать на любой другой
echo компьютер с Windows — там Python уже не нужен.
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo Python не найден в PATH. Установите Python 3.10+ с python.org и повторите.
  pause
  exit /b 1
)

echo Устанавливаю зависимости (включая PyInstaller)...
python -m pip install --upgrade pip >nul
python -m pip install -r requirements.txt
python -m pip install pyinstaller
if errorlevel 1 (
  echo Не удалось поставить зависимости. Смотрите ошибку выше.
  pause
  exit /b 1
)

echo.
echo Рисую иконку...
python make_icon.py
if errorlevel 1 (
  echo Не получилось собрать иконку — продолжаю без неё.
  set ICON_ARG=
) else (
  set ICON_ARG=--icon jarvis.ico
)

echo.
echo Собираю Jarvis.exe (это может занять несколько минут)...
rmdir /s /q build 2>nul
rmdir /s /q dist 2>nul
python -m PyInstaller ^
  --name Jarvis ^
  --noconsole ^
  --onedir ^
  --noconfirm ^
  %ICON_ARG% ^
  --collect-all vosk ^
  --collect-all sounddevice ^
  --collect-all pyaudio ^
  --collect-all pycaw ^
  --collect-all comtypes ^
  --collect-all pystray ^
  --collect-all PIL ^
  --collect-all screen_brightness_control ^
  --hidden-import edge_tts ^
  --hidden-import pygame ^
  --hidden-import pyttsx3 ^
  --hidden-import psutil ^
  --hidden-import win32com.client ^
  jarvis_app.py

if errorlevel 1 (
  echo.
  echo Сборка не удалась. Частая причина — не хватает какого-то пакета из
  echo requirements.txt. Смотрите ошибку выше.
  pause
  exit /b 1
)

echo.
echo ========================================
echo Готово: dist\Jarvis\Jarvis.exe
echo ========================================
echo.
echo Дальше:
echo   1. Скопируйте всю папку dist\Jarvis на нужный компьютер.
echo   2. Там запустите Jarvis.exe --download-model (один раз, скачает
echo      голосовую модель — Python для этого не нужен).
echo   3. Отдельно поставьте и запустите Ollama (ollama.com) — это
echo      отдельная программа, не Python, ставится один раз.
echo   4. Запускайте Jarvis.exe.
echo.
pause
