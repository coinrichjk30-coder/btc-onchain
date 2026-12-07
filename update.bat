@echo off
chcp 65001 > nul
cd /d "%~dp0"
rem 이 PC 대시보드만 갱신. 온라인판(GitHub Pages)은 AWS가 매일 09:05에 시작시킴 (2026-12-07, tools/aws_trigger)
python collect.py
if "%1"=="--quiet" goto :eof
start "" "%~dp0dashboard.html"
