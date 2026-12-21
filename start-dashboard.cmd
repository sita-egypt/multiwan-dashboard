@echo off
rem Starts the Multi-WAN dashboard and opens it in the browser.
rem The first start asks for the router passwords and saves them encrypted (Windows DPAPI).
cd /d "%~dp0"
start "" cmd /c "timeout /t 5 >nul & start http://127.0.0.1:8088"
python collector.py
pause
