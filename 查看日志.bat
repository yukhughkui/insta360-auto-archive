@echo off
if not exist "%~dp0run.log" type nul > "%~dp0run.log"
start notepad "%~dp0run.log"
