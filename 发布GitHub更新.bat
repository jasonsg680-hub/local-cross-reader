@echo off
setlocal
cd /d "%~dp0"

echo ============================================
echo  Publish APK to GitHub Releases
echo ============================================
echo.

set "PY=%~dp0runtime_portable\Python\python.exe"
if not exist "%PY%" set "PY=python"

echo [1/2] 先构建最新 APK...
call "手动导出APK.bat" --no-pause
if errorlevel 1 (
  echo APK build failed.
  pause
  exit /b 1
)

echo.
echo [2/2] 上传 APK 到 GitHub Release...
"%PY%" "%~dp0.workbuddy\publish_github_release.py" %*
if errorlevel 1 (
  echo.
  echo Publish failed. 若提示缺 token：
  echo   方式一：set GITHUB_TOKEN=你的token
  echo   方式二：把 token 写入项目根目录 .github_token（已在 .gitignore 排除）
  pause
  exit /b 1
)

echo.
echo Done. 手机端「检查更新 - GitHub」即可查到新版本。
pause
