@echo off
REM Check if Flask (port 5000) is already listening
netstat -ano | find ":5000" >nul 2>&1
if "%errorlevel%"=="0" (
    echo Flask is already running on port 5000. Exiting.
    exit /b 0
)

REM Wait for ngrok to start before launching Flask
echo Waiting 8 seconds for ngrok to establish tunnel...
timeout /t 8 /nobreak

title Linda - Flask App
cd /d C:\Users\Mrher\code\Linda-Financial-Advisor
C:\Users\Mrher\code\Linda-Financial-Advisor\venv\Scripts\python.exe app.py
