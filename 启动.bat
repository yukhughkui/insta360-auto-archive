@echo off
chcp 65001 >nul
rem 影石自动归档助手：插上 TF 卡后双击运行，跑完自动关闭窗口
title 影石自动归档助手
set "PY=python"
"%PY%" "%~dp0insta360_auto.py"
echo.
echo 流程已结束，按任意键关闭窗口...
pause >nul
