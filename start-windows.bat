@echo off
setlocal
cd /d "%~dp0"
set "CAMERA_PORTABLE_DIR=%CD%\.camera-runtime"
if not exist "%CAMERA_PORTABLE_DIR%\node.exe" goto unpack
if not exist "%CAMERA_PORTABLE_DIR%\ffmpeg.exe" goto unpack
if not exist "%CAMERA_PORTABLE_DIR%\ffprobe.exe" goto unpack
if not exist "%CAMERA_PORTABLE_DIR%\node_modules\express\package.json" goto unpack
if not exist "%CAMERA_PORTABLE_DIR%\node_modules\onvif\package.json" goto unpack
if not exist "%CAMERA_PORTABLE_DIR%\bundle-version.txt" goto unpack
findstr /x /c:"2" "%CAMERA_PORTABLE_DIR%\bundle-version.txt" >nul || goto unpack
goto run

:unpack
echo Preparing the included offline runtime. This may take a few minutes.
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\unpack-windows.ps1"
if errorlevel 1 (
  echo Could not unpack the runtime. Make sure the repository folder is writable and has enough free space.
  pause
  exit /b 1
)

:run
set "FFMPEG_PATH=%CAMERA_PORTABLE_DIR%\ffmpeg.exe"
set "FFPROBE_PATH=%CAMERA_PORTABLE_DIR%\ffprobe.exe"
set "HOST=127.0.0.1"
echo Starting the camera viewer. Keep this window open.
echo Open http://localhost:8080 in your browser.
start "" "http://localhost:8080"
"%CAMERA_PORTABLE_DIR%\node.exe" --no-warnings server\index.js
if errorlevel 1 (
  echo The application stopped with an error. Check the message above.
  pause
)
