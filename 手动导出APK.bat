@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"
title 手动导出 APK（复用进行中的构建）

echo ============================================
echo  手动导出 APK
echo  正在构建则直接复用，不再停掉重来
echo ============================================
echo.

set "PY=%~dp0runtime_portable\Python\python.exe"
if not exist "%PY%" set "PY=python"

echo [1/3] 准备 release APK（复用或构建）...
"%PY%" "%~dp0.workbuddy\apk_build_step.py"
if errorlevel 1 goto build_fail

set "SRC=android\app\build\outputs\apk\release\app-release.apk"
if not exist "%SRC%" goto no_apk

echo [2/3] 导出到 dist/android...
if not exist "%~dp0dist\android" mkdir "%~dp0dist\android"
copy /Y "%SRC%" "%~dp0android\app.apk" >nul
copy /Y "%SRC%" "%~dp0dist\android\Reader.apk" >nul
if errorlevel 1 goto copy_fail

echo [3/3] 写入版本信息...
cd /d "%~dp0"
"%PY%" "%~dp0.workbuddy\write_apk_version.py"
if errorlevel 1 goto ver_fail

echo.
echo 完成：%~dp0dist\android\Reader.apk
echo 手机「检查更新 - 电脑」现在报的是这次导出的版本。
echo 本次不会上传 GitHub。
set RC=0
goto end

:build_fail
echo.
echo [失败] APK 构建失败。
set RC=1
goto end

:no_apk
echo.
echo [失败] 没找到构建产物：%SRC%
set RC=1
goto end

:copy_fail
echo.
echo [失败] 复制 APK 失败。
set RC=1
goto end

:ver_fail
echo.
echo [警告] 版本信息写入失败，手机仍可能显示旧版本。
set RC=1
goto end

:end
echo.
if /i not "%~1"=="--no-pause" pause
exit /b %RC%
