@echo off
chcp 936 >nul
cd /d "%~dp0"
setlocal EnableExtensions
title 本地阅读器 - 自动连接安装（零输入）

echo ==================================================
echo   本地阅读器 - 自动连接安装（零输入）
echo ==================================================
echo.
echo [说明] 电脑自动发现手机并连接，不用输 IP、端口、配对码。
echo 前提：手机和电脑在同一 Wi-Fi，且手机无线调试或 5555 端口开着。
echo 用完想锁死：去手机「开发者选项」关掉无线调试。
echo.

call :findadb
if not defined ADB goto noadb
echo ADB: %ADB%

set "TMPRAW=%TEMP%\localreader_mdns_raw.txt"
set "TMP=%TEMP%\localreader_mdns.txt"

echo.
echo 正在自动发现手机...
set "TRY=0"
:discover_loop
set /a TRY+=1
"%ADB%" mdns services > "%TMPRAW%" 2>nul
findstr /C:"_adb._tcp" /C:"_adb-tls-connect._tcp" "%TMPRAW%" > "%TMP%" 2>nul
set "ADDR="
for /f "usebackq tokens=1,2,3" %%a in ("%TMP%") do (
  if not defined ADDR if "%%c" NEQ "" set "ADDR=%%c"
)
if not defined ADDR if %TRY% LSS 6 (
  ping -n 2 127.0.0.1 >nul 2>nul
  goto discover_loop
)
if not defined ADDR goto no_device

echo 已自动发现: %ADDR%
echo 正在连接...
"%ADB%" connect %ADDR% >nul

"%ADB%" -s %ADDR% get-state >nul 2>nul
if errorlevel 1 goto connect_fail
echo [已连接] 开始安装...

set "APK="
if exist "%~dp0app.apk" set "APK=%~dp0app.apk"
if not defined APK if exist "%~dp0..\dist\android\Reader.apk" set "APK=%~dp0..\dist\android\Reader.apk"
if not defined APK (
  for /r "%~dp0" %%f in (*.apk) do if not defined APK set "APK=%%f"
)
if not defined APK goto noapk
echo APK: %APK%

echo.
echo 正在安装（覆盖更新，保留应用数据）...
"%ADB%" -s %ADDR% install -r -d "%APK%"
if errorlevel 1 goto fail
echo.
echo [完成] 安装成功，全程零输入。
goto end

:findadb
set "ADB="
if exist "%~dp0adb.exe" set "ADB=%~dp0adb.exe"
if not defined ADB if exist "%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe" set "ADB=%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"
if not defined ADB if defined ANDROID_HOME if exist "%ANDROID_HOME%\platform-tools\adb.exe" set "ADB=%ANDROID_HOME%\platform-tools\adb.exe"
if not defined ADB for /f "delims=" %%i in ('where adb 2^>nul') do if not defined ADB set "ADB=%%i"
exit /b

:noadb
echo [未找到 adb] 请把 adb.exe 放到 android 目录。
goto end

:no_device
echo [未发现手机]
echo 1. 确认手机和电脑在同一 Wi-Fi。
echo 2. 手机开「开发者选项 - 无线调试」，或插一次线执行 adb tcpip 5555。
goto end

:connect_fail
echo [连接失败] 手机可能不在同一网络，或端口没开。
echo 试试插一次线重新开无线调试，再运行本脚本。
goto end

:noapk
echo [未找到 APK] 请把 APK 放到 android 目录。
goto end

:fail
echo [安装失败] 若提示签名冲突，需先卸载旧版。
goto end

:end
if exist "%TMPRAW%" del "%TMPRAW%" >nul 2>nul
if exist "%TMP%" del "%TMP%" >nul 2>nul
echo.
pause
