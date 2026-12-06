@echo off
rem ===========================================================
rem  chess-assist: one-time setup
rem  Creates .venv, installs dependencies, downloads Stockfish
rem  and lets you choose the game window.
rem ===========================================================
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title chess-assist setup

set "PY="
call :try_python py -3
if defined PY goto :make
call :try_python python
if defined PY goto :make
call :try_python python3
if defined PY goto :make

echo [!] Python 3 not found. Install it from python.org
echo     (tick "Add python.exe to PATH") and run again.
pause
exit /b 1

:make
if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    %PY% -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
    echo [!] Could not create .venv
    pause
    exit /b 1
)

echo Installing dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [!] pip install failed. Check internet and retry.
    pause
    exit /b 1
)

if exist "bin\stockfish.exe" goto :attach
echo Downloading Stockfish...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='SilentlyContinue'; New-Item -ItemType Directory -Force -Path 'bin' | Out-Null; $url='https://github.com/official-stockfish/Stockfish/releases/download/sf_17.1/stockfish-windows-x86-64-avx2.zip'; Invoke-WebRequest -Uri $url -OutFile 'bin\sf.zip' -UseBasicParsing; Expand-Archive -Path 'bin\sf.zip' -DestinationPath 'bin\tmp' -Force; $exe = Get-ChildItem -Path 'bin\tmp' -Recurse -Filter 'stockfish*.exe' | Select-Object -First 1; if ($exe) { Copy-Item $exe.FullName -Destination 'bin\stockfish.exe' -Force }; Remove-Item -Recurse -Force 'bin\tmp','bin\sf.zip'"
if exist "bin\stockfish.exe" (echo Stockfish ready.) else (echo [!] Stockfish not downloaded - built-in engine will be used.)

:attach
echo.
echo Now choose the window with the chess board.
echo.
".venv\Scripts\python.exe" -m chess_assist attach
echo.
echo Done. From now on just run start.bat
pause
exit /b 0

:try_python
if defined PY exit /b 0
"%~1" %2 -c "import sys, venv" >nul 2>&1
if errorlevel 1 exit /b 0
set "PY=%~1 %2"
exit /b 0
