# -*- coding: utf-8 -*-
"""미국 현물 비트코인 ETF 종목별 일별 순유입 수집기 (2026-12-10)

- 자료: research.smashfi.me/etf (btcetffundflow.com) — 운용사 공시(보유 BTC·순자산)를 모아 둔 무료 페이지.
  페이지 HTML 안에 2024-01-11부터의 종목별 '보유 BTC'와 '순자산(USD)' 전체 이력이 들어 있다.
  (Farside는 자동 접속 403, SoSoValue는 키 필요 → 안 씀)
- 순유입(BTC) = 오늘 보유 BTC − 전 거래일 보유 BTC
- 순유입(US$m) = 순유입(BTC) × 그날 기준가. 기준가 = 각 종목 '순자산 ÷ 보유 BTC'의 중앙값
  (= 운용사가 NAV 계산에 쓴 비트코인 가격. 설정·환매가 이 가격으로 이뤄짐)
- 받은 값은 data/btc.db(obs 표)에 쌓아 둔다 → 출처가 하루 막혀도 마지막 값으로 페이지를 만든다.
- 결과: data/etf.js → etf.html 이 읽는다. 표준 라이브러리만 사용.

실행: python collect_etf.py            (받기 + 내보내기)
      python collect_etf.py --export   (받지 않고 DB로 내보내기만)
"""
import json
import os
import re
import sqlite3
import statistics
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "data", "btc.db")
OUT = os.path.join(HERE, "data", "etf.js")
SRC_URL = "https://research.smashfi.me/etf"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
START = "2024-01-11"

# 표에 놓을 순서 (key: 출처 키, 티커, 운용사)
FUNDS = [
    ("ibit", "IBIT", "BlackRock"),
    ("fbtc", "FBTC", "Fidelity"),
    ("bitb", "BITB", "Bitwise"),
    ("arkb", "ARKB", "Ark 21Shares"),
    ("btco", "BTCO", "Invesco"),
    ("ezbc", "EZBC", "Franklin"),
    ("brrr", "BRRR", "CoinShares"),
    ("hodl", "HODL", "VanEck"),
    ("btcw", "BTCW", "WisdomTree"),
    ("msbt", "MSBT", "Morgan Stanley"),
    ("defi", "DEFI", "Hashdex"),
    ("gbtc", "GBTC", "Grayscale"),
    ("btc", "BTC", "Grayscale Mini"),
]
KEYS = [f[0] for f in FUNDS]

# 뉴욕증시 휴장일(주말 제외) — 이 날이 아닌 평일이 비어 있으면 '자료 빠짐(다음 날에 합산)'으로 표시
NYSE_HOLIDAYS = set("""
2024-01-01 2024-01-15 2024-02-19 2024-03-29 2024-05-27 2024-06-19 2024-07-04 2024-09-02 2024-11-28 2024-12-25
2025-01-01 2025-01-09 2025-01-20 2025-02-17 2025-04-18 2025-05-26 2025-06-19 2025-07-04 2025-09-01 2025-11-27 2025-12-25
2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25
2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24
""".split())


SPLIT_GBTC_DAY, SPLIT_MINI_DAY = "2024-07-30", "2024-07-31"  # 공시상 GBTC는 30일에 줄고 미니는 31일에 생김


def missing_days(d0, d1):
    """d0 다음 날부터 d1 전날까지 비어 있는 거래일(평일·휴장일 아님) 목록"""
    a, b = datetime.strptime(d0, "%Y-%m-%d"), datetime.strptime(d1, "%Y-%m-%d")
    out, t = [], a + timedelta(days=1)
    while t < b:
        s = t.strftime("%Y-%m-%d")
        if t.weekday() < 5 and s not in NYSE_HOLIDAYS:
            out.append(s)
        t += timedelta(days=1)
    return out


def db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.execute("CREATE TABLE IF NOT EXISTS obs (metric TEXT, date TEXT, value REAL, PRIMARY KEY(metric, date))")
    return con


def fetch():
    req = urllib.request.Request(SRC_URL, headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=60) as r:
        html = r.read().decode("utf-8", "replace")
    # Next.js RSC 조각(self.__next_f.push([1,"..."]))을 이어 붙인 뒤 initialData 객체를 꺼낸다
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', html, re.S)
    s = "".join(json.loads('"' + c + '"') for c in chunks)
    i = s.find('{"initialData"')
    if i < 0:
        raise RuntimeError("페이지에서 initialData를 못 찾음(사이트 구조 바뀜?)")
    d = json.JSONDecoder().raw_decode(s, i)[0]["initialData"]
    return d["series"]


def num(x):
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def store(con, series):
    rows = []
    aum = {r["date"]: r for r in series["aumUsd"]}
    for r in series["holdingsBtc"]:
        dt = r["date"]
        if dt < START:
            continue
        a = aum.get(dt, {}).get("values", {})
        for k, v in r["values"].items():
            h = num(v)
            if h is not None:
                rows.append((f"etfh_{k}", dt, h))
            u = num(a.get(k))
            if u is not None:
                rows.append((f"etfaum_{k}", dt, u))
        p = num(r.get("btcPriceUsd"))
        if p:
            rows.append(("etf_btcpx", dt, p))
    con.executemany("INSERT OR REPLACE INTO obs(metric,date,value) VALUES(?,?,?)", rows)
    con.commit()
    return len(rows)


def load(con, metric):
    return dict(con.execute("SELECT date, value FROM obs WHERE metric=? AND date>=?", (metric, START)).fetchall())


def export(con):
    H = {k: load(con, f"etfh_{k}") for k in KEYS}
    A = {k: load(con, f"etfaum_{k}") for k in KEYS}
    spot = load(con, "etf_btcpx")
    dates = sorted(set().union(*[set(v) for v in H.values()]))
    if not dates:
        raise RuntimeError("DB에 ETF 자료가 없음")

    SPLIT_BTC = H["btc"].get(SPLIT_MINI_DAY) or 0  # 미니 첫날 보유량 = 옮겨 받은 양(26,936 BTC)
    px, flow_btc, flow_usd, hold = [], {k: [] for k in KEYS}, {k: [] for k in KEYS}, {k: [] for k in KEYS}
    prev = {k: None for k in KEYS}
    for i, dt in enumerate(dates):
        imp = [A[k][dt] / H[k][dt] for k in KEYS
               if H[k].get(dt) and A[k].get(dt) and H[k][dt] > 100]
        p = statistics.median(imp) if imp else spot.get(dt)
        px.append(round(p, 2) if p else None)
        for k in KEYS:
            h = H[k].get(dt)
            hold[k].append(round(h, 2) if h is not None else None)
            if h is None:
                f = None
            elif prev[k] is None:
                # 처음 나온 날: 상장일 보유량 전체를 그날 유입으로 봄(시드 포함). 단 GBTC는 전환 전부터 있던 보유분이라 비움
                f = None if k == "gbtc" else h
            else:
                f = h - prev[k]
            if h is not None:
                prev[k] = h
            # 2024-07 Grayscale 미니(BTC) 분할: GBTC 보유분 10%를 미니로 옮긴 것은 유입·유출이 아님 → 빼고 셈
            if f is not None and SPLIT_BTC:
                if k == "gbtc" and dt == SPLIT_GBTC_DAY:
                    f += SPLIT_BTC
                elif k == "btc" and dt == SPLIT_MINI_DAY:
                    f -= SPLIT_BTC
            flow_btc[k].append(round(f, 2) if f is not None else None)
            flow_usd[k].append(round(f * p / 1e6, 1) if (f is not None and p) else None)

    # 맨 끝 날의 보유량이 아직 하나도 안 바뀌었으면(운용사 공시 전) 그날은 뺀다
    while len(dates) > 1 and all((flow_btc[k][-1] or 0) == 0 for k in KEYS):
        dates.pop(); px.pop()
        for k in KEYS:
            flow_btc[k].pop(); flow_usd[k].pop(); hold[k].pop()

    gaps = {}
    for j in range(1, len(dates)):
        m = missing_days(dates[j - 1], dates[j])
        if m:
            gaps[dates[j]] = m

    out = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "source": SRC_URL,
        "funds": [{"k": k, "t": t, "issuer": iss} for k, t, iss in FUNDS],
        "dates": dates,
        "px": px,
        "btc": flow_btc,
        "usd": flow_usd,
        "hold": {k: hold[k][-1] for k in KEYS},
        "gaps": gaps,  # {날짜: [그 앞에 빠진 거래일들]} — 그 날 값에 빠진 날 몫이 합쳐져 있음
    }
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("// 자동 생성 — collect_etf.py (미국 현물 BTC ETF 종목별 일별 순유입)\n")
        f.write("window.ETF = " + json.dumps(out, ensure_ascii=False, separators=(",", ":")) + ";\n")
    tot = [sum(flow_usd[k][j] or 0 for k in KEYS) for j in range(len(dates))]
    print(f"내보내기 완료: {OUT} ({dates[0]} ~ {dates[-1]}, {len(dates)}거래일, {os.path.getsize(OUT)//1024}KB)")
    if gaps:
        print("자료 빠진 거래일(다음 날에 합산):", ", ".join(f"{k}←{'/'.join(v)}" for k, v in gaps.items()))
    print("최근 5거래일 합계(US$m):", ", ".join(f"{dates[-j]} {tot[-j]:+,.1f}" for j in range(5, 0, -1)))


def main():
    con = db()
    if "--export" not in sys.argv:
        try:
            n = store(con, fetch())
            print(f"[OK]   ETF 종목별(smashfi): {n}개 값")
        except Exception as e:
            print(f"[실패] ETF 종목별(smashfi): {type(e).__name__}: {e} → DB에 있던 값으로 내보냄")
    export(con)
    con.close()


if __name__ == "__main__":
    main()
