@echo off
REM Double-click to install xrnmoni for the user signed in now (no administrator needed).
REM Opened from inside a zip, Windows unpacks this file alone, so the installer isn't beside it.
if not exist "%~dp0install.ps1" (echo Extract the zip first: right-click it, Extract All, then open windows\install.bat in the new folder.& echo.& pause& exit /b 1)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
pause
