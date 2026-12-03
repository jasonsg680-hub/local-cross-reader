@echo off
chcp 936 >nul
cd /d "%~dp0"
title 本地阅读器 - AI 语音模型部署

echo ============================================
echo   本地阅读器 - AI 语音模型一键部署
echo ============================================
echo.

set "PYEXE=%~dp0runtime_portable\Python\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"
"%PYEXE%" deploy_model.py
echo.
pause
