@echo off
setlocal
REM Double-click to turn private browsing off in Chrome, Edge, Brave and Firefox for every account
REM on this PC. Do it signed in to your own administrator account, from the package downloaded
REM there: the child could have changed a copy in the child's account. Windows asks for permission
REM (these are machine policies), then private-windows.ps1 from this folder runs as administrator.
REM Afterwards this window shows how each browser is set.
REM   private-windows.bat -Undo     allows private windows again
REM   private-windows.bat -Status   only shows how they are set
set "XRN_PS1=%~dp0private-windows.ps1"
set "XRN_ARGS=%*"
echo Windows asks for permission next: these are machine policies.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$q = [char]34; try { $p = Start-Process -FilePath powershell.exe -Verb RunAs -Wait -PassThru -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -File ' + $q + $env:XRN_PS1 + $q + ' ' + $env:XRN_ARGS); exit $p.ExitCode } catch { Write-Host 'Nothing changed: Windows gave no administrator rights.' -ForegroundColor Red; exit 1 }"
powershell -NoProfile -ExecutionPolicy Bypass -File "%XRN_PS1%" -Status
pause
