# -*- coding: utf-8 -*-
"""
Deribit 옵션 '체결 기준' 과거치 백필 (일회성, 2026-12-07)

- 키 없는 history.deribit.com 체결 기록(2024-11-21부터 보관)을 하루씩 받아서
  풋/콜 비율(거래량), 25델타 스큐(7일·30일), ATM 내재변동성(7일·30일)을 계산.
- 결과는 backfill/deribit_options_daily.csv (저장소에 올림) → collect.py가 매번 DB에 병합(이미 있는 날짜는 그대로 = 매일 수집 값 우선).
  그래서 PC DB와 온라인판(GitHub db 브랜치) DB 모두 같은 과거치를 갖게 됨.
- 날짜 맞추기: 매일 수집은 09:00~09:05 KST(= 00:0x UTC)에 '그때의 값'을 그날 날짜로 저장한다.
  → UTC 날짜 X의 체결로 계산한 값을 X+1 날짜로 저장(그 시점 직전 하루치와 비슷하게).
- 계산(체결 기준 근사): 체결마다 그 체결의 IV·지수가격(index_price)·남은 기간으로 Black-76 델타를 계산하고,
  만기별로 델타 0.15~0.35 콜 / -0.35~-0.15 풋 / |델타| 0.4~0.6을 거래량 가중 평균해 25델타 콜·풋 IV, ATM IV로 씀.
  만기별 값을 남은 일수로 7일·30일에 선형 보간(매일 수집과 같은 방식). 선물 프리미엄은 무시(지수가격 사용).
  스큐·ATM은 그날 마지막 4시간 체결(없으면 8시간 → 하루 전체), 풋/콜 거래량은 24시간 합.
- 중간 저장·재개: CSV에 하루씩 붙여 쓰고, 다시 돌리면 이미 있는 날짜는 건너뜀.

사용법:  python tools/backfill_deribit_options.py            (2024-11-21 ~ 어제까지)
         python tools/backfill_deribit_options.py 2026-12-06 (그 하루만, 검산용 — CSV에 쓰지 않음)
"""
import csv
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(BASE, "backfill", "deribit_options_daily.csv")
FIELDS = ["date", "trade_day", "n_trades", "opt_pc_vol", "opt_skew25_7d", "opt_skew25_30d", "opt_atm_iv_7d", "opt_atm_iv_30d"]
FIRST_DAY = "2024-11-21"   # history.deribit.com 옵션 체결 보관 시작(2026-12-07 확인)
MON = {m: i + 1 for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}
URL = ("https://history.deribit.com/api/v2/public/get_last_trades_by_currency_and_time"
       "?currency=BTC&kind=option&start_timestamp={s}&end_timestamp={e}&count=1000&sorting=asc")
SLEEP = 0.25   # 요청 간격(초) — Deribit 공개 API 제한 존중
YEAR_MS = 365 * 86400 * 1000

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def get(url, tries=6):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "btc-onchain-personal/1.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))["result"]
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            wait = 5 * (k + 1) * (3 if getattr(e, "code", None) == 429 else 1)
            print(f"  재시도 {k + 1}: {e} → {wait}초 뒤")
            time.sleep(wait)
    raise RuntimeError("요청 실패: " + url)


def day_trades(day):
    s0 = int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    e = s0 + 86400000 - 1
    s, seen, out = s0, set(), []
    while True:
        r = get(URL.format(s=s, e=e))
        tr = r.get("trades") or []
        for t in tr:
            if t["trade_id"] not in seen:
                seen.add(t["trade_id"])
                out.append(t)
        if not r.get("has_more") or not tr:
            break
        nxt = tr[-1]["timestamp"]
        s = nxt if nxt > s else s + 1   # 같은 ms 체결이 페이지 경계에 걸려도 빠지지 않게(중복은 trade_id로 제거)
        time.sleep(SLEEP)
    return out


def ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def calc(trades, snap_ms):
    """하루 체결 → 지표. snap_ms = 값을 저장할 시점(다음날 00:00 UTC), 만기까지 남은 일수 기준."""
    cv = pv = 0.0
    exp = {}
    for t in trades:
        try:
            _, e, k, typ = t["instrument_name"].split("-")
            ed = datetime(2000 + int(e[-2:]), MON[e[-5:-2]], int(e[:-5]), 8, tzinfo=timezone.utc)
        except (ValueError, KeyError):
            continue
        amt = t.get("amount") or 0
        if typ == "C":
            cv += amt
        else:
            pv += amt
        iv, F, K = (t.get("iv") or 0) / 100, t.get("index_price"), float(k)
        T = (ed.timestamp() * 1000 - t["timestamp"]) / YEAR_MS
        if iv <= 0 or not F or T <= 0.5 / 365:
            continue
        d1 = (math.log(F / K) + 0.5 * iv * iv * T) / (iv * math.sqrt(T))
        delta = ncdf(d1) if typ == "C" else ncdf(d1) - 1
        x = exp.setdefault(ed, {"c25": [0, 0, 0], "p25": [0, 0, 0], "atm": [0, 0, 0]})
        b = None
        if typ == "C" and 0.15 <= delta <= 0.35:
            b = "c25"
        elif typ == "P" and -0.35 <= delta <= -0.15:
            b = "p25"
        elif 0.4 <= abs(delta) <= 0.6:
            b = "atm"
        if b:
            x[b][0] += iv * amt; x[b][1] += amt; x[b][2] += 1
    pts = []
    for ed, x in sorted(exp.items()):
        dte = (ed.timestamp() * 1000 - snap_ms) / 86400000
        if dte <= 0.5:
            continue
        val = lambda b: x[b][0] / x[b][1] * 100 if x[b][2] >= 3 and x[b][1] > 0 else None
        c25, p25, atm = val("c25"), val("p25"), val("atm")
        pts.append((dte, atm, (p25 - c25) if c25 is not None and p25 is not None else None))

    def cm(i, days):
        ps = [(q[0], q[i]) for q in pts if q[i] is not None]   # i=1: ATM, i=2: 스큐
        for (d0, v0), (d1_, v1) in zip(ps, ps[1:]):
            if d0 <= days <= d1_:
                return v0 + (v1 - v0) * (days - d0) / (d1_ - d0)
        return None

    r = lambda v, n=4: None if v is None else round(v, n)
    return {"n_trades": len(trades), "opt_pc_vol": r(pv / cv) if cv else None,
            "opt_skew25_7d": r(cm(2, 7)), "opt_skew25_30d": r(cm(2, 30)),
            "opt_atm_iv_7d": r(cm(1, 7)), "opt_atm_iv_30d": r(cm(1, 30))}


def run_day(day):
    tr = day_trades(day)
    snap = int((datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc) + timedelta(days=1)).timestamp() * 1000)
    if len(tr) < 200:   # 체결이 너무 적은 날은 비움
        res = {"n_trades": len(tr)}
    else:
        # 스큐·ATM: 그날 끝(=저장 시점) 값에 가깝게 마지막 4시간 체결 → 없으면 8시간 → 하루 전체
        # (검산 2026-12-07: 12개 날짜 ATM 30일 vs DVOL 평균 차이 4시간 1.9 / 8시간 2.9 / 하루 4.0)
        # 풋/콜 거래량: 매일 수집처럼 24시간 합
        full = calc(tr, snap)
        wins = [calc([t for t in tr if t["timestamp"] >= snap - h * 3600000], snap) for h in (4, 8)] + [full]
        res = {"n_trades": len(tr), "opt_pc_vol": full["opt_pc_vol"]}
        for k in ("opt_skew25_7d", "opt_skew25_30d", "opt_atm_iv_7d", "opt_atm_iv_30d"):
            res[k] = next((w[k] for w in wins if w[k] is not None), None)
    nd = (datetime.strptime(day, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    return dict({"date": nd, "trade_day": day}, **res)


def main():
    if len(sys.argv) > 1:
        print(run_day(sys.argv[1]))
        return
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    done = set()
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            done = {r["trade_day"] for r in csv.DictReader(f)}
    new = not os.path.exists(OUT)
    end = datetime.now(timezone.utc).date() - timedelta(days=1)
    d = datetime.strptime(FIRST_DAY, "%Y-%m-%d").date()
    days = []
    while d <= end:
        if d.strftime("%Y-%m-%d") not in done:
            days.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    print(f"남은 날 {len(days)}일 (이미 {len(done)}일)")
    t0 = time.time()
    with open(OUT, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        for n, day in enumerate(days, 1):
            row = run_day(day)
            w.writerow(row)
            f.flush()
            el = time.time() - t0
            print(f"{day} → {row['date']}: 체결 {row['n_trades']:,}건, 스큐30 {row.get('opt_skew25_30d')}, ATM30 {row.get('opt_atm_iv_30d')} "
                  f"({n}/{len(days)}, 남은 시간 약 {el / n * (len(days) - n) / 60:.0f}분)", flush=True)
    print("끝")


if __name__ == "__main__":
    main()
