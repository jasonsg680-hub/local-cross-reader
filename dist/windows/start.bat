@echo off
chcp 936 >nul
cd /d "%~dp0"
set "TTS_LOG=%~dp0tts\server.log"
echo [%DATE% %TIME%] Starting reader and local speech service (8766; GPT models load on first use) >> "%TTS_LOG%" 2>nul

REM Start speech services hidden via VBS; they run as normal processes and survive after this window closes.
wscript //nologo "%~dp0service.vbs"

REM Wait for 8766 to be ready (first Kokoro model load takes about 3-5 seconds).
set /a TRY=0
:wait
set /a TRY+=1
netstat -ano | findstr /R /C:":8766 .*LISTENING" >nul
if not errorlevel 1 goto ready
if %TRY% GEQ 30 goto ready
timeout /t 1 /nobreak >nul
goto wait
:ready
REM If the previous update left exe locked, a new one is staged here; replace it now.
if exist "%~dp0LocalReader.new.exe" (
  copy /Y "%~dp0LocalReader.new.exe" "%~dp0LocalReader.exe" >nul 2>nul
  if errorlevel 1 (
    echo Please close the running reader first, then run this script again to finish the update.
    pause
    exit /b 1
  )
  del /Q "%~dp0LocalReader.new.exe" >nul 2>nul
)
start "" "%~dp0LocalReader.exe"
exit /b
