@echo off
setlocal EnableExtensions
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Virtual environment missing. Run Setup_Windows.bat first.
  exit /b 1
)

if not exist "logs" mkdir "logs"
if not exist "data\config\.env" if exist "data\config\.env.example" copy "data\config\.env.example" "data\config\.env" >nul

echo Starting Mobile Automation Portal...
echo Backend : http://127.0.0.1:8000
echo Frontend: http://127.0.0.1:5173

where appium >nul 2>nul
if %ERRORLEVEL%==0 (
  powershell -NoProfile -Command "try { (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:4723/status -TimeoutSec 2).StatusCode } catch { 0 }" | findstr 200 >nul
  if errorlevel 1 (
    echo Starting local Appium on 4723...
    start "MAP-Appium" cmd /c "appium --address 127.0.0.1 --port 4723 > logs\appium.log 2>&1"
  ) else (
    echo Reusing existing Appium on 4723
  )
) else (
  echo [WARN] Appium not found on PATH. Execution will fail preflight until Appium is available.
)

start "MAP-Backend" cmd /c "cd /d \"%~dp0\" && .venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 > logs\backend.log 2>&1"

pushd frontend
start "MAP-Frontend" cmd /c "npm run dev > ..\logs\frontend.log 2>&1"
popd

timeout /t 4 >nul
start "" http://127.0.0.1:5173
echo Portal launch requested. Use Stop_Portal.bat to stop services.
endlocal
