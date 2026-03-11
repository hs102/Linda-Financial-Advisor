@echo off
REM Check if ngrok is already running by looking for the process
tasklist | find /i "ngrok.exe" >nul
if "%errorlevel%"=="0" (
    echo ngrok is already running. Exiting.
    exit /b 0
)

title Linda - ngrok Tunnel
echo Starting ngrok tunnel on port 5000...
echo.
echo Keep this window open. Your URL will appear below:
echo ============================================
C:\Users\Mrher\code\ngrok-v3-stable-windows-amd64\ngrok.exe http 5000 --log stdout
