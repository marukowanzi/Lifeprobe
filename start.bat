@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

rem ---- check venv ----
if not exist ".venv\Scripts\python.exe" (
  echo [X] Virtualenv not found. Run these first in this folder:
  echo       python -m venv .venv
  echo       .venv\Scripts\pip install numpy pillow requests
  echo     Then double-click this file again.
  pause
  exit /b 1
)

set MODE=live
if not "%LIFE_MODE%"=="" set MODE=%LIFE_MODE%

rem ---- load .env.local (accepts both "export KEY=VALUE" and "KEY=VALUE") ----
if exist .env.local (
  for /f "usebackq delims=" %%L in (".env.local") do (
    set "ln=%%L"
    if "!ln:~0,7!"=="export " set "ln=!ln:~7!"
    if not "!ln!"=="" if not "!ln:~0,1!"=="#" (
      for /f "tokens=1,* delims==" %%A in ("!ln!") do set "%%A=%%B"
    )
  )
)

rem ---- credential check ----
if defined TENCENTCLOUD_SECRET_ID (
  echo [OK] Credentials found - real generation enabled.
) else if defined COS_SECRET_ID (
  echo [OK] COS credentials found - will be reused.
) else (
  echo [WARN] No credentials - real generation disabled.
  echo        Put these in .env.local:
  echo          TENCENTCLOUD_SECRET_ID=yourSecretId
  echo          TENCENTCLOUD_SECRET_KEY=yourSecretKey
  echo        For demo only: set LIFE_MODE=replay then run again.
)

echo.
echo Generator: http://127.0.0.1:8848/
echo Gallery:   http://127.0.0.1:8848/gallery.html
echo Close this window to stop the service.
echo.

.venv\Scripts\python.exe tools\bridge.py --port 8848 --host 127.0.0.1 --mode %MODE% --open

pause
