@echo off
chcp 65001 > nul
cd /d "%~dp0"
rem 이 PC 대시보드만 갱신. 온라인판(GitHub Pages)은 AWS가 매일 09:05에 시작시킴 (2026-12-07, tools/aws_trigger)
python collect.py
rem 미국 증시 체크리스트(us.html) 데이터 (2026-12-09)
python collect_us.py
rem 현물 BTC ETF 종목별 유입(etf.html) (2026-12-10)
python collect_etf.py
if "%1"=="--quiet" goto :eof
start "" "%~dp0dashboard.html"
