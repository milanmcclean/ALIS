@echo off
REM ===========================================================================
REM  SET-OFFICE-ADDRESS.bat -- tells the installed ALIS app where the office is.
REM
REM  The .msi installs only the program. Without this step the app opens
REM  127.0.0.1 (this PC) and finds nothing. Run it AFTER installing ALIS.
REM
REM  It copies alis-shell.conf.json from this folder to the install folder.
REM  Program Files needs administrator rights, so Windows may ask for permission.
REM ===========================================================================
setlocal enableextensions
title ALIS -- Set the office address
set "SELF=%~f0"

net session >nul 2>&1
if errorlevel 1 (
  echo   Asking Windows for administrator permission...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath $env:SELF -Verb RunAs"
  if errorlevel 1 (
    echo   [ X  ]  Windows permission was refused, so nothing was changed. Run this again and click Yes.
    pause
  )
  exit /b
)

set "SRC=%~dp0alis-shell.conf.json"
if not exist "%SRC%" (
  echo   [ X  ]  alis-shell.conf.json was not found next to this script.
  goto :end
)

findstr /c:"FRONTEND-PC-" "%SRC%" >nul
if not errorlevel 1 (
  echo   [ X  ]  The office address has not been filled in yet.
  echo          Administrator: edit target_url in alis-shell.conf.json on the USB, then run this again.
  goto :end
)

set "DEST="
if exist "%ProgramFiles%\ALIS\alis-shell.exe" set "DEST=%ProgramFiles%\ALIS"
if not defined DEST if exist "%LOCALAPPDATA%\Programs\ALIS\alis-shell.exe" set "DEST=%LOCALAPPDATA%\Programs\ALIS"
if not defined DEST if exist "%LOCALAPPDATA%\ALIS\alis-shell.exe" set "DEST=%LOCALAPPDATA%\ALIS"
if not defined DEST (
  echo   [ X  ]  ALIS is not installed yet. Install the .msi first, then run this again.
  goto :end
)

copy /y "%SRC%" "%DEST%\alis-shell.conf.json" >nul
if errorlevel 1 (
  echo   [ X  ]  Could not copy the file to "%DEST%".
  goto :end
)
echo   [ OK ]  Office address set in "%DEST%".
echo          Close ALIS if it is open, then open it again.

:end
echo.
echo   (Press a key to close this window.)
pause >nul
endlocal
