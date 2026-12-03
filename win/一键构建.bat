@echo off
cd /d "%~dp0"
set http_proxy=
set https_proxy=
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
if errorlevel 1 (
  echo VS2022 C++ Build Tools not found.
  exit /b 1
)
msbuild LocalReader.vcxproj /p:Configuration=Release /p:Platform=x64 /m
if errorlevel 1 exit /b 1
echo.
echo Build OK: %~dp0bin\Release\LocalReader.exe

set "DST=%~dp0..\dist\windows"
if not exist "%DST%" mkdir "%DST%"
copy /Y "%~dp0bin\Release\LocalReader.exe" "%DST%\" >nul
copy /Y "%~dp0bin\Release\WebView2Loader.dll" "%DST%\" >nul
xcopy /E /Y /Q "%~dp0..\reader\*" "%DST%\reader\" >nul
rem 真实书库在 dist\windows\library，不能用根目录的测试库覆盖，否则会清掉用户的书单。
echo Synced runnable folder: %DST%
rem 复制启动脚本模板（含 Python 路径自动探测），别人构建后也能正常拉起语音服务
copy /Y "%~dp0..\启动模板\启动服务.vbs" "%DST%\" >nul
copy /Y "%~dp0..\启动模板\启动阅读器.bat" "%DST%\" >nul
echo Synced launcher scripts from 启动模板\



