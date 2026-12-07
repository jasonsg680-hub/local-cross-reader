@echo off
chcp 936 >nul
cd /d "%~dp0"
setlocal EnableExtensions
title 本地阅读器 - 免配对码无线安装（插一次线，以后双击即装）

echo ==================================================
echo   本地阅读器 - 免配对码无线安装
echo ==================================================
echo.
echo [安全提醒] 本脚本会开启手机的 adb 无线端口（5555）。
echo 同一 Wi-Fi 下的其他设备可能通过 adb 访问你的手机，
echo 请只在自己家的可信网络使用；不用时运行：
echo   "%~nx0" close
echo 可关闭无线端口。
echo.

call :findadb
if not defined ADB goto noadb
echo ADB: %ADB%

set "SAVED=%APPDATA%\LocalReader\wireless_device.txt"

if /i "%~1"=="close" goto close_wireless

set "CONNECT="
if exist "%SAVED%" (
  for /f "usebackq delims=" %%i in ("%SAVED%") do set "CONNECT=%%i"
)

if defined CONNECT (
  echo 已保存的设备地址: %CONNECT%
  echo 正在尝试连接...
  "%ADB%" connect %CONNECT% >nul
  "%ADB%" -s %CONNECT% get-state >nul 2>nul
  if not errorlevel 1 goto connected
  echo [提示] 保存的地址连不上，可能是手机 IP 变了或无线已关闭。
)

echo.
echo 正在检测 USB 设备（只需这一次）...
set "USBDEV="
for /f "skip=1 tokens=1,2" %%a in ('"%ADB%" devices') do (
  if "%%b"=="device" (
    echo %%a | findstr /C:":" >nul
    if errorlevel 1 if not defined USBDEV set "USBDEV=%%a"
  )
)
if not defined USBDEV goto no_usb_device

echo 检测到 USB 设备: %USBDEV%
echo 正在开启无线端口 5555...
"%ADB%" -s %USBDEV% tcpip 5555
if errorlevel 1 goto tcpip_fail
echo [成功] 可以拔掉数据线了。
echo 正在读取手机 Wi-Fi 地址...
set "PHONE_IP="
set "TMPIP=%TEMP%\localreader_phone_ip.txt"
set "IPTRY=0"
:read_ip_loop
set /a IPTRY+=1
"%ADB%" -s %USBDEV% shell ip -f inet addr show wlan0 > "%TMPIP%" 2>nul
for /f "usebackq tokens=1,2" %%a in ("%TMPIP%") do (
  if not defined PHONE_IP if /i "%%a"=="inet" (
    for /f "tokens=1 delims=/" %%c in ("%%b") do set "PHONE_IP=%%c"
  )
)
if not defined PHONE_IP if %IPTRY% LSS 12 (
  ping -n 2 127.0.0.1 >nul 2>nul
  goto read_ip_loop
)
if not defined PHONE_IP (
  "%ADB%" -s %USBDEV% shell getprop dhcp.wlan0.ipaddress > "%TMPIP%" 2>nul
  for /f "usebackq delims=" %%a in ("%TMPIP%") do if not defined PHONE_IP set "PHONE_IP=%%a"
)
if not defined PHONE_IP (
  "%ADB%" -s %USBDEV% shell ifconfig wlan0 > "%TMPIP%" 2>nul
  for /f "usebackq tokens=1,2" %%a in ("%TMPIP%") do (
    if not defined PHONE_IP if /i "%%a"=="inet" (
      for /f "tokens=2 delims=:" %%c in ("%%b") do set "PHONE_IP=%%c"
    )
  )
)
if defined PHONE_IP for /f "tokens=1 delims= " %%a in ("%PHONE_IP%") do set "PHONE_IP=%%a"
if defined PHONE_IP del "%TMPIP%" >nul 2>nul
if not defined PHONE_IP goto no_ip
echo 手机 IP: %PHONE_IP%
set "CONNECT=%PHONE_IP%:5555"
echo 正在连接 %CONNECT% ...
"%ADB%" connect %CONNECT%
"%ADB%" -s %CONNECT% get-state >nul 2>nul
if errorlevel 1 goto connect_fail
if not exist "%APPDATA%\LocalReader" mkdir "%APPDATA%\LocalReader" >nul 2>nul
echo %CONNECT%>"%SAVED%"
echo [已记住] 以后双击本脚本即可直接安装，不用再插线、不用输码。
goto connected

:no_usb_device
echo.
echo [未检测到 USB 设备]
echo 首次使用需要插一次数据线：手机开「开发者选项 - USB 调试」，
echo 连上电脑并点「允许调试」，然后重新运行本脚本。
echo 如果手机已经配对过、只是 IP 变了，也可以直接输入地址。
set "CONNECT="
set /p "CONNECT=请输入手机无线地址（如 192.168.1.20:5555，直接回车退出）: "
if not defined CONNECT goto end
"%ADB%" connect %CONNECT%
"%ADB%" -s %CONNECT% get-state >nul 2>nul
if errorlevel 1 goto connect_fail
goto connected

:connected
echo.
echo 当前设备: %CONNECT%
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
"%ADB%" -s %CONNECT% install -r -d "%APK%"
if errorlevel 1 goto fail
echo.
echo [完成] 安装成功，全程没有输配对码。
goto end

:close_wireless
echo 正在关闭无线端口（切回 USB 模式）...
for /f "skip=1 tokens=1,2" %%a in ('"%ADB%" devices') do (
  if "%%b"=="device" (
    echo %%a | findstr /C:":" >nul
    if errorlevel 1 "%ADB%" -s %%a usb
  )
)
echo [完成] 已关闭无线端口；下次免码安装需要重新插一次线。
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

:tcpip_fail
echo [开启无线失败] 请确认 USB 调试已授权，重新插线后再试。
goto end

:no_ip
echo [未获取手机 IP] 请确认手机已连接 Wi-Fi（不是仅用流量）。
goto end

:connect_fail
echo [连接失败] 检查：同一 Wi-Fi、手机无线调试开着、IP 是否正确。
echo 可重新插一次线让脚本重新获取地址。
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
