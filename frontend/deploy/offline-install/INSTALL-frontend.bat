@echo off
REM ===========================================================================
REM  INSTALL-frontend.bat  --  double-click launcher (Windows) for the OFFLINE
REM  ALIS front-end install. Runs install-frontend.sh inside WSL and tees a log.
REM
REM  Default trigger = this double-click .bat. A zero-click HID/BadUSB auto-run is
REM  a DOCUMENTED FUTURE OPTION ONLY (see README.txt) and is NOT built.
REM
REM  Uses WSL's default distro. To name another: INSTALL-frontend.bat <distro>
REM ===========================================================================
setlocal
set "DISTRO_ARG="
if not "%~1"=="" set "DISTRO_ARG=-d %~1"
set "USBDIR=%~dp0"
REM strip trailing backslash
if "%USBDIR:~-1%"=="\" set "USBDIR=%USBDIR:~0,-1%"

REM Translate the Windows USB path to a WSL path (e.g. E:\ -> /mnt/e/...).
set "WSLDIR="
for /f "usebackq delims=" %%p in (`wsl %DISTRO_ARG% wslpath "%USBDIR%"`) do set "WSLDIR=%%p"
if not defined WSLDIR (
  echo INSTALL FAILED. WSL could not translate the USB path. Check: wsl -l -v
  pause
  exit /b 1
)

echo ============================================================
echo   ALIS front-end OFFLINE install (via WSL)
echo   USB (win) : %USBDIR%
echo   USB (wsl) : %WSLDIR%
echo ============================================================
echo.

wsl %DISTRO_ARG% -u root -e sh -c "d=$(echo '%WSLDIR%' | cut -d/ -f1-3); mountpoint -q $d || { mkdir -p $d; mount -t drvfs %~d0 $d; }"
wsl %DISTRO_ARG% -e bash -lc "set -o pipefail; cd '%WSLDIR%' && bash install-frontend.sh 2>&1 | tee ~/alis-frontend-install.log"
if errorlevel 1 (
  echo.
  echo INSTALL FAILED. Read the messages above.
  pause
  exit /b 1
)

echo.
echo Install finished. Log, inside WSL: ~/alis-frontend-install.log
echo Open http://127.0.0.1:5174/ in your browser.
pause
endlocal
