@echo off
setlocal

:: ── Estate Sale Scanner launcher ───────────────────────────────────────────────
:: Run this via Windows Task Scheduler (see README for full setup steps).
::
:: Task Scheduler settings that MUST be correct for Playwright to work:
::   - "Run only when user is logged on"  (NOT "run whether logged on or not")
::   - Uncheck "Run with highest privileges" unless you specifically need it
::   - Set "Configure for: Windows 10" (or your Windows version)
:: ─────────────────────────────────────────────────────────────────────────────

:: ── Edit these two paths before use ──────────────────────────────────────────
set SCANNER_DIR=C:\PATH\TO\estate-sale-scanner
set PYTHON_EXE=C:\PATH\TO\python.exe
:: ─────────────────────────────────────────────────────────────────────────────

set LOG_DIR=%USERPROFILE%\scanner-logs

if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"

for /f "tokens=1-4 delims=/ " %%a in ('date /t') do set DATE_STR=%%c-%%a-%%b
for /f "tokens=1-2 delims=: " %%a in ('time /t') do set TIME_STR=%%a-%%b
set RUN_LOG=%LOG_DIR%\run_%DATE_STR%_%TIME_STR%.log

echo ============================================================ >> "%RUN_LOG%"
echo Run started: %DATE% %TIME% >> "%RUN_LOG%"
echo ============================================================ >> "%RUN_LOG%"

cd /d "%SCANNER_DIR%"

"%PYTHON_EXE%" scanner.py >> "%RUN_LOG%" 2>&1
set EXIT_CODE=%ERRORLEVEL%

echo ============================================================ >> "%RUN_LOG%"
echo Run finished: %DATE% %TIME% -- Exit code: %EXIT_CODE% >> "%RUN_LOG%"
echo ============================================================ >> "%RUN_LOG%"

:: Keep only the last 14 days of logs to avoid disk clutter
forfiles /p "%LOG_DIR%" /s /m *.log /d -14 /c "cmd /c del @path" 2>nul

endlocal
exit /b %EXIT_CODE%
