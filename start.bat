@echo off
rem ===========================================================
rem  chess-assist - chess move hints for the window you pick
rem  First run: creates venv, installs deps, asks for the game
rem  window. Later runs: just works.
rem ===========================================================
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title chess-assist

set "PYEXE=%~dp0.venv\Scripts\python.exe"

if exist "%PYEXE%" goto :have_venv

rem ---------- find a working Python and create the venv ----------
set "PY="
call :try_python py -3
if defined PY goto :make_venv
call :try_python python
if defined PY goto :make_venv
call :try_python python3
if defined PY goto :make_venv

echo.
echo [!] Python 3 not found.
echo     Install Python 3.9+ from https://www.python.org/downloads/windows/
echo     IMPORTANT: tick "Add python.exe to PATH" during setup, then run
echo     this file again.
echo.
pause
exit /b 1

:make_venv
echo.
echo First run: creating virtual environment (1-3 minutes, only once)...
echo.
%PY% -m venv .venv
if not exist "%PYEXE%" (
    echo [!] Could not create the environment. Please reinstall Python 3.9+.
    pause
    exit /b 1
)
echo Installing dependencies...
"%PYEXE%" -m pip install --upgrade pip --quiet
"%PYEXE%" -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo [!] Failed to install dependencies. Check internet and retry.
    pause
    exit /b 1
)
echo Dependencies installed.

:have_venv
rem ---------- Stockfish (optional, but much stronger) ----------
if exist "bin\stockfish.exe" goto :menu
echo.
echo Downloading Stockfish engine (about 40 MB, only once)...
rem Three builds are downloaded: avx2 is fastest, but it crashes on CPUs
rem without AVX2. The program then picks the next build automatically.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='SilentlyContinue'; New-Item -ItemType Directory -Force -Path 'bin' | Out-Null; foreach ($v in @('avx2','sse41-popcnt','x86-64')) { $url='https://github.com/official-stockfish/Stockfish/releases/download/sf_17.1/stockfish-windows-x86-64-'+$v+'.zip'; Invoke-WebRequest -Uri $url -OutFile ('bin\sf-'+$v+'.zip') -UseBasicParsing; Expand-Archive -Path ('bin\sf-'+$v+'.zip') -DestinationPath ('bin\tmp-'+$v) -Force; $exe = Get-ChildItem -Path ('bin\tmp-'+$v) -Recurse -Filter 'stockfish*.exe' | Select-Object -First 1; if ($exe) { Copy-Item $exe.FullName -Destination ('bin\stockfish-'+$v+'.exe') -Force }; Remove-Item -Recurse -Force ('bin\tmp-'+$v),('bin\sf-'+$v+'.zip') }; if (Test-Path 'bin\stockfish-avx2.exe') { Copy-Item 'bin\stockfish-avx2.exe' -Destination 'bin\stockfish.exe' -Force }"
if exist "bin\stockfish.exe" echo Stockfish ready.

:menu
echo.
echo ============================================================
echo   CHESS-ASSIST - move hints for a chess window
echo ============================================================
echo   1. I play white   (normal board)
echo   2. I play black   (board flipped)
echo   3. I play white   - win as fast as possible
echo   4. I play black   - win as fast as possible
echo   5. Choose game window / remember it
echo   6. Exit
echo ============================================================
set "CHOICE="
set /p "CHOICE=Number [1]: "
if "%CHOICE%"=="" set "CHOICE=1"

if "%CHOICE%"=="6" exit /b 0
if "%CHOICE%"=="5" goto :attach

set "SIDE=white"
set "FAST="
if "%CHOICE%"=="2" set "SIDE=black"
if "%CHOICE%"=="3" set "FAST=--win-fast"
if "%CHOICE%"=="4" (set "SIDE=black" & set "FAST=--win-fast")

echo.
echo A hint window will open. In it:
echo    q - quit   f - freeze frame   s - save snapshot   r - reset history
echo If the board is not found, pick menu item 3 and choose the game window.
echo.
"%PYEXE%" -m chess_assist watch --source window --player %SIDE% %FAST%
if errorlevel 1 (
    echo.
    echo [!] The program stopped with an error. If no window was chosen,
    echo     run menu item 5 and pick the chess window.
    pause
)
endlocal
exit /b 0

:attach
echo.
"%PYEXE%" -m chess_assist attach
echo.
pause
exit /b 0

:try_python
rem %1 = command, %2 = extra arg (optional)
if defined PY exit /b 0
"%~1" %2 -c "import sys, venv" >nul 2>&1
if errorlevel 1 exit /b 0
set "PY=%~1 %2"
exit /b 0
