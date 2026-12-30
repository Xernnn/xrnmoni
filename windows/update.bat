@echo off
REM Double-click to install the newest xrnmoni on the hub's Get page, if it is newer than this one.
REM (One line, so cmd doesn't read on from this file once the update has replaced it.)
cd /d "%TEMP%" & "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0update.ps1" & pause & exit /b
