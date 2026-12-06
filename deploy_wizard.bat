@echo off
setlocal
cd /d "%~dp0"

set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if "%PY%"=="" if exist "..\GivEnergy Local Control\.venv\Scripts\python.exe" set "PY=..\GivEnergy Local Control\.venv\Scripts\python.exe"
if "%PY%"=="" set "PY=python"

"%PY%" wizard.py
if errorlevel 1 pause
