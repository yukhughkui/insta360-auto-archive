@echo off
rem 影石自动归档助手：插上 TF 卡后双击运行，跑完自动关闭窗口
title 影石自动归档助手
set "PY=python"
rem 统一中文输出编码，避免环境变量干扰
set "PYTHONIOENCODING=gbk"
set "PYTHONUTF8=0"
"%PY%" "%~dp0insta360_auto.py"
echo.
echo 流程已结束，按任意键关闭窗口...
pause >nul
