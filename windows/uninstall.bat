@echo off
REM Double-click to remove xrnmoni for the user signed in now (no administrator needed). Settings,
REM logs and unsent events stay unless you run:
REM   powershell -ExecutionPolicy Bypass -File uninstall.ps1 -RemoveData
REM (One line, so cmd doesn't read on from a file the uninstaller may have deleted.)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1" %* & pause & exit /b
