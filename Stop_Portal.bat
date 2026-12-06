@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo Stopping Mobile Automation Portal processes...

REM Stop only portal-owned windows / known ports. Do NOT kill unrelated Appium unless it was started as MAP-Appium.
for %%W in (MAP-Backend MAP-Frontend MAP-Appium) do (
  taskkill /FI "WINDOWTITLE eq %%W*" /T /F >nul 2>&1
)

powershell -NoProfile -Command ^
  "$ports=@(8000,5173); foreach($p in $ports){ Get-NetTCPConnection -LocalPort $p -ErrorAction SilentlyContinue | ForEach-Object { try{ Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue } catch{} } }"

echo Done. Note: system Appium servers not started by this portal were left running.
endlocal
