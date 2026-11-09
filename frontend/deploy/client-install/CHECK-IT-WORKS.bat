@echo off
REM ===========================================================================
REM  CHECK-IT-WORKS.bat  --  "did the ALIS install actually work?"
REM
REM  Run this AFTER installing ALIS on a client workstation, before
REM  you leave the desk. Just double-click it. It checks THREE things and tells
REM  you in plain language:
REM     1. Is the ALIS app installed on this PC?
REM     2. Does the app have its office address?
REM     3. Can this PC reach the office front-end server over the office network?
REM
REM  It does NOT change anything. It only looks and reports. Safe to run twice.
REM
REM  The office address is NOT guessed here -- it is read from the app's own
REM  config file (alis-shell.conf.json, the "target_url" = the front-end PC's
REM  office LAN address). If that file isn't found, the script asks you to type it.
REM ===========================================================================

setlocal enableextensions
title ALIS -- Did It Work?
color 0f
echo.
echo   ============================================================
echo      ALIS  --  checking this PC
echo   ============================================================
echo.

REM ---------------------------------------------------------------------------
REM  CHECK 1 of 3 -- is the ALIS app installed?
REM  The .msi installs "Program Files\ALIS\alis-shell.exe".
REM  We check the usual spots plus a Start-menu shortcut, to be safe.
REM ---------------------------------------------------------------------------
set "APP_FOUND="
for %%P in (
  "%ProgramFiles%\ALIS\alis-shell.exe"
  "%ProgramFiles(x86)%\ALIS\alis-shell.exe"
  "%LOCALAPPDATA%\Programs\ALIS\alis-shell.exe"
  "%LOCALAPPDATA%\ALIS\alis-shell.exe"
  "%ProgramFiles%\ALIS\ALIS.exe"
  "%ProgramFiles(x86)%\ALIS\ALIS.exe"
  "%LOCALAPPDATA%\Programs\ALIS\ALIS.exe"
  "%LOCALAPPDATA%\ALIS\ALIS.exe"
) do (
  if exist "%%~P" set "APP_FOUND=%%~P"
)
if not defined APP_FOUND (
  if exist "%ProgramData%\Microsoft\Windows\Start Menu\Programs\ALIS.lnk" set "APP_FOUND=Start-menu shortcut"
  if exist "%APPDATA%\Microsoft\Windows\Start Menu\Programs\ALIS.lnk" set "APP_FOUND=Start-menu shortcut"
)

if defined APP_FOUND (
  echo   [ OK ]  The ALIS app IS installed.
) else (
  echo   [ X  ]  The ALIS app was NOT found on this PC.
)
set "APP_CONF="
if exist "%ProgramFiles%\ALIS\alis-shell.conf.json" set "APP_CONF=1"
if exist "%LOCALAPPDATA%\Programs\ALIS\alis-shell.conf.json" set "APP_CONF=1"
if exist "%LOCALAPPDATA%\ALIS\alis-shell.conf.json" set "APP_CONF=1"
if defined APP_CONF (
  echo   [ OK ]  The app has its office address.
) else (
  echo   [ X  ]  The app has NO office address, so it would open this PC and find nothing.
)
echo.

REM ---------------------------------------------------------------------------
REM  Find the office address from the app's config (alis-shell.conf.json).
REM  This is the front-end PC's office LAN address. We look next to
REM  this script, then next to the installed app. If we can't find it, we ASK --
REM  we never invent an address.
REM ---------------------------------------------------------------------------
set "CONF="
for %%C in (
  "%ProgramFiles%\ALIS\alis-shell.conf.json"
  "%ProgramFiles(x86)%\ALIS\alis-shell.conf.json"
  "%LOCALAPPDATA%\Programs\ALIS\alis-shell.conf.json"
  "%LOCALAPPDATA%\ALIS\alis-shell.conf.json"
  "%~dp0alis-shell.conf.json"
) do (
  if exist "%%~C" if not defined CONF set "CONF=%%~C"
)

set "TARGET="
REM  Read the "target_url" value out of the JSON using PowerShell (reliable).
if defined CONF (
  for /f "usebackq delims=" %%T in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "try{ (Get-Content -Raw -LiteralPath $env:CONF | ConvertFrom-Json).target_url } catch { '' }"`) do set "TARGET=%%T"
)

if defined TARGET echo %TARGET%| findstr /i "FRONTEND-PC" >nul && set "TARGET="
if defined TARGET (
  echo   Office address ^(from the app config^):  %TARGET%
) else (
  echo   Could not find the saved office address in the app config.
  echo   Type the office front-end PC's LAN address and press Enter.
  echo   Example:  http://FRONTEND-PC-LAN-IP:5174   ^(or just the address^)
  set /p "TARGET=Office address: "
)
echo.

REM ---------------------------------------------------------------------------
REM  CHECK 3 of 3 -- can this PC actually reach that office server?
REM  We hand the address to PowerShell, which:
REM    - adds http:// if you typed a bare address,
REM    - uses port 5174 if none was given (that's ALIS's fixed port),
REM    - does a real TCP connection test to that host:port.
REM  It prints one of:  OK <host> <port>  /  FAIL <host> <port>  /  BADURL
REM ---------------------------------------------------------------------------
set "REACH="
set "RHOST="
set "RPORT="
if defined TARGET (
  set "MC_TARGET=%TARGET%"
  for /f "usebackq tokens=1,2,3 delims= " %%A in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "$t=$env:MC_TARGET; if([string]::IsNullOrWhiteSpace($t)){'BADURL';exit}; if($t -notlike '*://*'){$t='http://'+$t}; try{$u=[uri]$t}catch{'BADURL';exit}; if($t -match '://[^/:]+:(\d+)'){$p=[int]$matches[1]}else{$p=5174}; $r=Test-NetConnection -ComputerName $u.Host -Port $p -WarningAction SilentlyContinue; if($r.TcpTestSucceeded){'OK '+$u.Host+' '+$p}else{'FAIL '+$u.Host+' '+$p}"`) do (
    set "REACH=%%A"
    set "RHOST=%%B"
    set "RPORT=%%C"
  )
)

if /i "%REACH%"=="OK" (
  echo   [ OK ]  This PC CAN reach the office ^(%RHOST% port %RPORT%^).
) else if /i "%REACH%"=="FAIL" (
  echo   [ X  ]  This PC could NOT reach the office ^(%RHOST% port %RPORT%^).
) else (
  echo   [ X  ]  Could not test the office connection ^(no valid address given^).
)
echo.

REM ---------------------------------------------------------------------------
REM  THE VERDICT -- green ONLY if all three passed; red with next steps if not.
REM ---------------------------------------------------------------------------
echo   ============================================================
if defined APP_FOUND if defined APP_CONF if /i "%REACH%"=="OK" (
  color 2f
  echo      ALL GOOD  --  app installed and addressed, office reachable.
  echo      You're done at this desk.
  echo   ============================================================
  goto :end
)

color 4f
echo      NOT READY YET  --  here's what to fix:
echo   ------------------------------------------------------------
if not defined APP_FOUND (
  echo      * App not installed: open the  installer  folder on the USB and
  echo        double-click the ALIS  .msi  ^(see INSTALL-ON-THIS-PC step 1^).
)
if not defined APP_CONF (
  echo      * No office address: right-click SET-OFFICE-ADDRESS.bat and run it
  echo        ^(INSTALL-ON-THIS-PC step 2^).
)
if /i not "%REACH%"=="OK" (
  echo      * Can't reach the office: make sure this PC is on the office network,
  echo        the office front-end PC is ON, and the address above is its LAN
  echo        address. If all that is right, its Windows Firewall may be blocking
  echo        port 5174 -^> tell the administrator. Fix the address in the app's
  echo        alis-shell.conf.json ^(target_url^), then run this again.
)
echo   ============================================================

:end
echo.
echo   ^(Press a key to close this window.^)
pause >nul
endlocal
