@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -B -m grade_watch %*
  if errorlevel 1 pause
  exit /b
)
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -B -m grade_watch %*
  if errorlevel 1 pause
  exit /b
)
python -B -m grade_watch %*
if errorlevel 1 pause
