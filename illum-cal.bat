@echo off
rem Start the illum-cal page without clabe (same as "illum-cal serve").
rem Double-click it, or pass serve options: illum-cal.bat --images examples --no-canopy
setlocal
set "EXE=%~dp0.venv\Scripts\illum-cal.exe"
if not exist "%EXE%" (
    echo illum-cal is not installed: "%EXE%" is missing.
    echo See README.md, "Install".
    pause
    exit /b 1
)
"%EXE%" serve %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" pause
exit /b %CODE%
