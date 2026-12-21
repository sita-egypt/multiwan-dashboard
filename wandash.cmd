@echo off
rem Multi-WAN dashboard command. Works from any folder once a small shim
rem (see README) is on PATH.
rem   wandash          start the dashboard (or just open it if it is already running)
rem   wandash stop     stop it
rem   wandash console  run it in this window and show the log (Ctrl+C stops it)
if /i "%~1"=="stop" (
  powershell -NoProfile -Command "try { Invoke-RestMethod -Method Post http://127.0.0.1:8088/api/stop -TimeoutSec 3 | Out-Null; 'Multi-WAN dashboard stopped' } catch { 'Multi-WAN dashboard is not running' }"
  exit /b
)
if /i "%~1"=="console" (
  cd /d "%~dp0"
  python collector.py
  exit /b
)
start "" pythonw "%~dp0dashboard.pyw"
echo Multi-WAN dashboard starting - it opens in your browser at http://127.0.0.1:8088
