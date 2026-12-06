@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo =====================================================
echo  Mobile Automation Portal - Windows First-time Setup
echo =====================================================
echo.

where py >nul 2>nul
if %ERRORLEVEL%==0 (
  set "PY=py -3.11"
) else (
  where python >nul 2>nul || (
    echo [FAIL] Python not found. Install Python 3.11+ and re-run.
    exit /b 1
  )
  set "PY=python"
)

echo [1/7] Creating Python virtual environment (.venv)...
if not exist ".venv\Scripts\python.exe" (
  %PY% -m venv .venv
  if errorlevel 1 (
    echo Trying default python...
    python -m venv .venv
  )
)
if not exist ".venv\Scripts\python.exe" (
  echo [FAIL] Could not create .venv
  exit /b 1
)

echo [2/7] Installing pinned Python dependencies into .venv...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\pip.exe" install -r backend\requirements.txt
if errorlevel 1 (
  echo [FAIL] pip install failed
  exit /b 1
)

echo [3/7] Checking Node.js...
where node >nul 2>nul || (
  echo [FAIL] Node.js not found. Install Node.js 20+ LTS and re-run.
  exit /b 1
)
for /f "tokens=*" %%i in ('node --version') do echo   Node %%i

echo [4/7] Installing frontend dependencies...
pushd frontend
call npm install
if errorlevel 1 (
  popd
  echo [FAIL] npm install failed
  exit /b 1
)
popd

echo [5/7] Detecting Android / Appium tooling (reuse existing installs)...
where adb >nul 2>nul && (adb version | findstr /i "Android") || echo   [WARN] adb not on PATH. Install Android platform-tools.
where java >nul 2>nul && (java -version 2>&1 | findstr /i "version") || echo   [WARN] JDK not on PATH.
where appium >nul 2>nul && (
  for /f "tokens=*" %%i in ('appium --version') do echo   Appium %%i
) || (
  echo   Appium not found. Installing appium@2.11.5 locally for this user...
  call npm install -g appium@2.11.5
)
where appium >nul 2>nul && (
  appium driver list --installed 2>nul | findstr /i "uiautomator2" >nul
  if errorlevel 1 (
    echo   Installing UiAutomator2 driver...
    call appium driver install uiautomator2
  ) else (
    echo   UiAutomator2 driver already present.
  )
)

echo [6/7] Creating local data folders...
if not exist "data\artifacts" mkdir "data\artifacts"
if not exist "data\scripts" mkdir "data\scripts"
if not exist "data\reports" mkdir "data\reports"
if not exist "data\apps" mkdir "data\apps"
if not exist "data\imports" mkdir "data\imports"
if not exist "data\config" mkdir "data\config"
if not exist "data\config\.env" (
  copy "data\config\.env.example" "data\config\.env" >nul
)

echo [7/7] Building frontend...
pushd frontend
call npm run build
set BUILD_ERR=%ERRORLEVEL%
popd
if not "%BUILD_ERR%"=="0" (
  echo [WARN] Frontend build failed. You can still use npm run dev via Start_Portal.bat
)

echo.
echo Setup complete.
echo Next: place APK/IPA under data\apps if needed, then run Start_Portal.bat
echo.
pause
endlocal
