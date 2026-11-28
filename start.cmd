@echo off
if /i "%~1"=="-NoBrowser" goto console
if /i "%~1"=="-Foreground" goto console
set "LITVAULT_PROJECT=%~dp0"
powershell.exe -NoProfile -WindowStyle Hidden -Command "$script = Join-Path $env:LITVAULT_PROJECT 'scripts\start.ps1'; $arguments = '-NoProfile -ExecutionPolicy Bypass -File ' + [char]34 + $script + [char]34 + ' -Hidden'; Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -ArgumentList $arguments -WindowStyle Hidden"
exit /b %errorlevel%

:console
if /i "%~1"=="-NoBrowser" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1" -NoBrowser
) else (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1"
)
if not errorlevel 1 exit /b 0
exit /b 1
