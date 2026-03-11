@echo off
setlocal

set LINDA_DIR=C:\Users\Mrher\code\Linda-Financial-Advisor
set NGROK_EXE=C:\Users\Mrher\code\ngrok-v3-stable-windows-amd64\ngrok.exe
set PYTHON_EXE=%LINDA_DIR%\venv\Scripts\python.exe

cd /d "%LINDA_DIR%"

REM Start ngrok only if not already running
 tasklist | find /i "ngrok.exe" >nul
if errorlevel 1 (
    start "Linda - ngrok" "%NGROK_EXE%" http 5000 --log stdout
)

REM Give ngrok time to start
 timeout /t 8 /nobreak >nul

REM Start Flask only if port 5000 is not already listening
 netstat -ano | find ":5000" | find "LISTENING" >nul
if errorlevel 1 (
    start "Linda - Flask" "%PYTHON_EXE%" "%LINDA_DIR%\app.py"
)

endlocal
exit /b 0
