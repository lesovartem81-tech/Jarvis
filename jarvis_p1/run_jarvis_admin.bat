@echo off
setlocal
cd /d "%~dp0"
echo Запускаю JARVIS с правами администратора...
echo Windows спросит подтверждение — это нормально.
powershell -NoProfile -Command "Start-Process -FilePath 'python' -ArgumentList '-m jarvis' -WorkingDirectory '%~dp0' -Verb RunAs"
