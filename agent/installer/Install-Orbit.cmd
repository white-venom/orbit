@echo off
rem Install-Orbit.cmd - double-click / GPO wrapper for Install-Orbit.ps1.
rem Double-click: asks for elevation, reads Install-Orbit.settings.psd1 next to this file.
rem GPO computer startup script / command line: extra arguments are passed through, e.g.
rem   Install-Orbit.cmd -Role rdp_server
rem   Install-Orbit.cmd -Uninstall
setlocal
net session >nul 2>&1
if errorlevel 1 (
    echo Asking for administrator rights...
    if "%~1"=="" (
        powershell.exe -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    ) else (
        powershell.exe -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
    )
    exit /b
)
rem Full path: this line runs elevated (or as SYSTEM from a GPO), so no PATH lookup.
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0Install-Orbit.ps1" %*
set RC=%ERRORLEVEL%
rem Keep the window open only when started interactively (double-click, no arguments).
if "%~1"=="" if /i not "%USERNAME%"=="%COMPUTERNAME%$" pause
exit /b %RC%
