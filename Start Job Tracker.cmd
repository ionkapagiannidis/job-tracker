@echo off
setlocal
cd /d "%~dp0"
title Job Tracker
if not defined TRACKER_PORT set TRACKER_PORT=4321
rem Backups stay in this folder. To copy them elsewhere too, set this to a folder path.
if not defined VC_TRACKER_BACKUP_COPY set VC_TRACKER_BACKUP_COPY=off

set "PYEXE="
for %%C in ("py -3" "python" "python3") do if not defined PYEXE for /f "delims=" %%P in ('%%~C -c "import sys; sys.version_info >= (3,12) and print(sys.executable)" 2^>nul') do set "PYEXE=%%P"
if not defined PYEXE goto nopython

set "CLAUDE_OK="
where claude >nul 2>nul && set "CLAUDE_OK=1"
if exist "%USERPROFILE%\.local\bin\claude.exe" set "CLAUDE_OK=1"
if exist "%APPDATA%\npm\claude.cmd" set "CLAUDE_OK=1"
if not defined CLAUDE_OK goto noclaude

set "JOB_TRACKER_PYTHON=%PYEXE%"
echo Keep this window open while you use the app. Close it to stop.
if defined NO_BROWSER ("%PYEXE%" -m app.server --no-browser) else ("%PYEXE%" -m app.server)
pause
exit /b

:nopython
echo This app needs Python 3.12 or newer (free).
echo Install it from https://www.python.org/downloads/ and then start this file again.
pause
exit /b 1

:noclaude
echo This app needs Claude Code, which does the searching. It requires a Claude account with Claude Code access.
echo Install it from https://claude.com/claude-code, log in once, and then start this file again.
pause
exit /b 1
