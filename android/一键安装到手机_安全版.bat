@echo off
chcp 936 >nul
cd /d "%~dp0"
setlocal EnableExtensions
title 本地阅读器 - 安全安装（仅 USB，不开无线端口）

echo ==================================================
echo   本地阅读器 - 安全安装（USB 直连）
echo ==================================================
echo.
echo [安全说明]
echo   1. 全程只用数据线，不开启 5555 无线端口，同一 Wi-Fi 下的设备连不上你的手机。
echo   2. 不把手机地址写进电脑，磁盘上不留任何连接信息。
echo   3. 装完请拔线；要彻底锁死用： "%~nx0" lock
echo      锁死会关闭手机 USB 调试，下次更新需先在手机「开发者选项」里手动打开。
echo   4. 实话：adb 是全权限的，改不成「只能安装」。电脑中招且正插着线时，
echo      别的程序仍可能操作手机。本脚本把风险窗口压到最小，但不能归零。
echo.

call :findadb
if not defined ADB goto noadb
echo ADB: %ADB%

echo.
echo 正在检测 USB 设备...
set "USBDEV="
for /f "skip=1 tokens=1,2" %%a in ('"%ADB%" devices') do (
  if "%%b"=="device" (
    echo %%a | findstr /C:":" >nul
    if errorlevel 1 if not defined USBDEV set "USBDEV=%%a"
  )
)
if not defined USBDEV goto no_usb_device
echo 已连接: %USBDEV%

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
"%ADB%" -s %USBDEV% install -r -d "%APK%"
if errorlevel 1 goto fail
echo [完成] 安装成功。请拔掉数据线。

if /i "%~1"=="lock" goto lock_device
goto end

:lock_device
echo.
echo 正在关闭手机 USB 调试（彻底锁死）...
"%ADB%" -s %USBDEV% shell settings put global adb_enabled 0
if errorlevel 1 (
  echo [提示] 关闭失败，部分机型不允许 adb 自行关闭调试开关。
) else (
  echo [已锁死] 手机 USB 调试已关闭，现在没人能通过 adb 连接这台手机。
  echo 下次更新前，需在手机「开发者选项」里手动重新打开 USB 调试。
)
echo 现在可以拔线了。
goto end

:findadb
set "ADB="
if exist "%~dp0adb.exe" set "ADB=%~dp0adb.exe"
if not defined ADB if exist "%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe" set "ADB=%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"
if not defined ADB if defined ANDROID_HOME if exist "%ANDROID_HOME%\platform-tools\adb.exe" set "ADB=%ANDROID_HOME%\platform-tools\adb.exe"
if not defined ADB for /f "delims=" %%i in ('where adb 2^>nul') do if not defined ADB set "ADB=%%i"
exit /b

:noadb
echo [未找到 adb] 请把 adb.exe 放到 android 目录，或安装 Android Platform Tools。
goto end

:no_usb_device
echo [未检测到 USB 设备]
echo 请插上数据线：手机开「开发者选项 - USB 调试」，弹窗点「允许」。
echo 本脚本刻意不走无线，所以必须插线。
goto end

:noapk
echo [未找到 APK] 请把 APK 放到 android 目录（建议改名 app.apk）。
goto end

:fail
echo [安装失败] 若提示签名冲突，需先卸载旧版（应用内数据会丢失）。
goto end

:end
echo.
pause
