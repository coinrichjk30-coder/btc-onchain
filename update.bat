@echo off
chcp 65001 > nul
cd /d "%~dp0"
python collect.py
if "%1"=="--quiet" goto :cloud
start "" "%~dp0dashboard.html"
goto :eof

:cloud
rem 매일 09:00 예약 작업(--quiet)일 때: 온라인판(GitHub Pages) 수집도 바로 시작 (2026-12-07)
rem GitHub 자체 예약은 몇 시간씩 늦을 수 있어서 이 PC에서 직접 시작시킴. gh가 없거나 로그인 안 돼 있으면 건너뜀
set "GH=gh"
where gh > nul 2>&1 || set "GH=C:\Program Files\GitHub CLI\gh.exe"
"%GH%" workflow run collect.yml -R coinrichjk30-coder/btc-onchain > nul 2>&1
