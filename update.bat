@echo off
chcp 65001 > nul
cd /d "%~dp0"
python collect.py
if "%1"=="--quiet" goto :eof
start "" "%~dp0dashboard.html"
