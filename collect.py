# -*- coding: utf-8 -*-
"""
비트코인 온체인/시장 데이터 수집기 (개인 참고용)

- 무료 API에서 일별 데이터를 받아 data/btc.db (SQLite)에 누적 저장
- 파생 지표를 계산해 data/data.js 로 내보냄 → dashboard.html 이 읽음
- 표준 라이브러리만 사용 (추가 설치 필요 없음)

사용법:  python collect.py            (증분 업데이트)
         python collect.py --export   (수집 없이 data.js 만 다시 생성)
"""
import json
import math
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
DB_PATH = os.path.join(DATA_DIR, "btc.db")
JS_PATH = os.path.join(DATA_DIR, "data.js")
UA = "btc-onchain-personal/1.0"

# 콘솔 한글 깨짐 방지
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def today_utc():
    return datetime.now(timezone.utc).date()


def ds(d):
    return d.strftime("%Y-%m-%d")


def http_json(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8")), dict(r.headers)


# ---------------------------------------------------------------- DB
def db():
    os.makedirs(DATA_DIR, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.execute("CREATE TABLE IF NOT EXISTS obs (metric TEXT, date TEXT, value REAL, PRIMARY KEY(metric, date))")
    con.execute("CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT)")
    return con


def last_date(con, metric):
    r = con.execute("SELECT MAX(date) FROM obs WHERE metric=?", (metric,)).fetchone()
    return r[0]


def put(con, metric, rows):
    """rows: iterable of (date_str, value)"""
    rows = [(metric, d, float(v)) for d, v in rows if v is not None and not (isinstance(v, float) and math.isnan(v))]
    con.executemany("INSERT OR REPLACE INTO obs VALUES (?,?,?)", rows)
    return len(rows)


def get_state(con, k):
    r = con.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
    return r[0] if r else None


def set_state(con, k, v):
    con.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (k, v))


# ---------------------------------------------------------------- 수집: Coin Metrics 커뮤니티 API
CM_METRICS = {
    "PriceUSD": "price",
    "CapMrktCurUSD": "mcap",
    "CapMVRVCur": "mvrv",
    "SplyCur": "supply",
    "AdrActCnt": "active_addr",
    "HashRate": "hashrate",
    "TxCnt": "tx_count",
    "FlowInExNtv": "exch_in",
    "FlowOutExNtv": "exch_out",
    "SplyExNtv": "exch_supply",
    "IssTotUSD": "issuance_usd",
    "volume_reported_spot_usd_1d": "volume_usd",   # 거래소 현물 거래량(USD, 2010-07~) — 2026-12-10 추가 (기술적 종합 지수의 거래량 재료)
    "FeeTotNtv": "fee_btc",   # 하루 수수료 합계(BTC) — 2026-12-07 추가 (종합 리스크의 '수수료'·서모캡 재료. FeeTotUSD는 유료라 BTC × 가격으로 계산)
}


def fetch_coinmetrics(con):
    lasts = [last_date(con, m) for m in CM_METRICS.values()]
    if all(lasts):
        start = ds(datetime.strptime(min(lasts), "%Y-%m-%d").date() - timedelta(days=7))
    else:
        start = "2010-07-01"
    url = ("https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=btc"
           f"&metrics={','.join(CM_METRICS)}&frequency=1d&page_size=10000&start_time={start}")
    buckets = {k: [] for k in CM_METRICS}
    pages = 0
    while url:
        data, _ = http_json(url)
        for r in data.get("data", []):
            d = r["time"][:10]
            for k in CM_METRICS:
                if r.get(k) not in (None, ""):
                    buckets[k].append((d, float(r[k])))
        url = data.get("next_page_url")
        pages += 1
        if url:
            time.sleep(0.7)
    n = sum(put(con, CM_METRICS[k], v) for k, v in buckets.items())
    return f"{n}개 값 ({start}~, {pages}페이지)"


# ---------------------------------------------------------------- 수집: 이더리움 가격 (Coin Metrics, 2015-08~) — 2026-11-29 추가 (roi.html 자산 선택용)
def fetch_eth(con):
    last = last_date(con, "eth")
    start = ds(datetime.strptime(last, "%Y-%m-%d").date() - timedelta(days=7)) if last else "2015-08-01"
    url = ("https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=eth"
           f"&metrics=PriceUSD&frequency=1d&page_size=10000&start_time={start}")
    rows = []
    while url:
        data, _ = http_json(url)
        rows += [(r["time"][:10], float(r["PriceUSD"])) for r in data.get("data", []) if r.get("PriceUSD") not in (None, "")]
        url = data.get("next_page_url")
        if url:
            time.sleep(0.7)
    put(con, "eth", rows)
    return f"{len(rows)}일 ({start}~{rows[-1][0] if rows else '-'})"


# ---------------------------------------------------------------- 수집: 테더 도미넌스 재료 — 2026-11-30 추가
# 분자: USDT 시가총액 (Coin Metrics 무료 API, 2014-10~)
# 분모: 전체 암호화폐 시가총액 (CoinMarketCap 웹사이트용 비공식 API, 2013-04~, 한 번에 2,200일까지라 나눠 받음)
USDT_DOM_START = "2017-01-01"  # 그 전엔 USDT 시총이 너무 작아(수십만~수백만 달러) 도미넌스가 잡음뿐이라 뺌


def fetch_usdt_dom(con):
    msgs = []
    last = last_date(con, "usdt_mcap")
    start = ds(datetime.strptime(last, "%Y-%m-%d").date() - timedelta(days=7)) if last else "2014-10-01"
    # USDT·ETH 시가총액 (이더리움 도미넌스도 ETH 시총 ÷ 전체 시총으로 직접 계산 — CMC 값은 2020-10부터라)
    url = ("https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=usdt,eth"
           f"&metrics=CapMrktCurUSD&frequency=1d&page_size=10000&start_time={start}")
    got = {"usdt": [], "eth": []}
    while url:
        data, _ = http_json(url)
        for r in data.get("data", []):
            if r.get("CapMrktCurUSD") not in (None, ""):
                got[r["asset"]].append((r["time"][:10], float(r["CapMrktCurUSD"])))
        url = data.get("next_page_url")
        if url:
            time.sleep(0.7)
    put(con, "usdt_mcap", got["usdt"])
    put(con, "eth_mcap", got["eth"])
    msgs.append(f"USDT 시총 {len(got['usdt'])}일, ETH 시총 {len(got['eth'])}일")
    last = last_date(con, "total_mcap")
    t = datetime.strptime(last, "%Y-%m-%d").date() - timedelta(days=7) if last else datetime(2014, 1, 1).date()
    end = datetime.now(timezone.utc).date()
    rows, bdom = [], []
    while t <= end:
        t2 = min(end, t + timedelta(days=2000))
        a = int(datetime(t.year, t.month, t.day, tzinfo=timezone.utc).timestamp())
        b = int(datetime(t2.year, t2.month, t2.day, 23, 59, tzinfo=timezone.utc).timestamp())
        data, _ = http_json("https://api.coinmarketcap.com/data-api/v3/global-metrics/quotes/historical"
                            f"?format=chart&interval=1d&timeStart={a}&timeEnd={b}")
        for q in data.get("data", {}).get("quotes", []):
            v = q["quote"][0].get("totalMarketCap")
            if v:
                rows.append((q["timestamp"][:10], float(v)))
            if q.get("btcDominance"):
                bdom.append((q["timestamp"][:10], float(q["btcDominance"])))
        t = t2 + timedelta(days=1)
        time.sleep(0.7)
    put(con, "total_mcap", rows)
    put(con, "btc_dom", bdom)
    msgs.append(f"전체 시총 {len(rows)}일 (~{rows[-1][0] if rows else '-'})")
    return ", ".join(msgs)


# ---------------------------------------------------------------- 수집: 스테이블코인 전체 시가총액 (DefiLlama, 키 없음) — 2026-12-08 추가
# 스테이블코인 비율 채널(BTC 시총 ÷ 스테이블코인 시총)용. 전체 이력을 한 번에 주므로 매번 통째로 덮어씀(가벼움, 약 3,300일)
def fetch_stablecoins(con):
    data, _ = http_json("https://stablecoins.llama.fi/stablecoincharts/all")
    rows = []
    for r in data:
        tot = sum(v for v in (r.get("totalCirculatingUSD") or {}).values() if isinstance(v, (int, float)))
        if tot > 0:
            rows.append((ds(datetime.fromtimestamp(int(r["date"]), timezone.utc).date()), tot))
    put(con, "stable_mcap", rows)
    return f"{len(rows)}일 (~{rows[-1][0] if rows else '-'}, 최신 ${rows[-1][1] / 1e9:,.1f}B)" if rows else "0일"


# ---------------------------------------------------------------- 수집: 공포탐욕지수
def fetch_fng(con):
    data, _ = http_json("https://api.alternative.me/fng/?limit=0&format=json")
    rows = [(ds(datetime.fromtimestamp(int(r["timestamp"]), timezone.utc).date()), int(r["value"]))
            for r in data["data"]]
    return f"{put(con, 'fng', rows)}개 값"


# ---------------------------------------------------------------- 수집: 바이낸스 선물 (BTCUSDT)
FAPI = "https://fapi.binance.com"


def fetch_binance(con):
    msgs = []
    # 1) 펀딩비 (2019-09~ 전체 이력, 8시간마다 → 일합계 %)
    last = last_date(con, "funding")
    start = (datetime.strptime(last, "%Y-%m-%d").date() - timedelta(days=3)) if last else datetime(2019, 9, 1).date()
    start_ms = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp() * 1000)
    daily = {}
    while True:
        data, _ = http_json(f"{FAPI}/fapi/v1/fundingRate?symbol=BTCUSDT&startTime={start_ms}&limit=1000")
        if not data:
            break
        for r in data:
            d = ds(datetime.fromtimestamp(r["fundingTime"] / 1000, timezone.utc).date())
            daily[d] = daily.get(d, 0.0) + float(r["fundingRate"]) * 100
        if len(data) < 1000:
            break
        start_ms = data[-1]["fundingTime"] + 1
        time.sleep(0.3)
    daily.pop(ds(today_utc()), None)  # 오늘은 아직 덜 끝난 날이라 제외
    msgs.append(f"펀딩비 {put(con, 'funding', daily.items())}일")

    # 2) 미결제약정 / 롱숏비율 : 바이낸스가 최근 30일만 제공 → 매일 돌리면 이력이 쌓임
    def last30(path, field, metric, scale=1.0):
        data, _ = http_json(f"{FAPI}{path}?symbol=BTCUSDT&period=1d&limit=30")
        rows = [(ds(datetime.fromtimestamp(int(r["timestamp"]) / 1000, timezone.utc).date()), float(r[field]) * scale)
                for r in data]
        return put(con, metric, rows)

    msgs.append(f"OI {last30('/futures/data/openInterestHist', 'sumOpenInterestValue', 'oi_usd')}일")
    msgs.append(f"롱숏 {last30('/futures/data/globalLongShortAccountRatio', 'longShortRatio', 'ls_global')}일")
    msgs.append(f"탑트레이더 {last30('/futures/data/topLongShortPositionRatio', 'longShortRatio', 'ls_top')}일")
    return ", ".join(msgs)


# ---------------------------------------------------------------- 수집: OKX (바이낸스가 막힌 곳의 대체, 2026-12-04)
# 바이낸스 선물 API는 미국 IP(GitHub Actions 서버)에서 HTTP 451로 막힘 → OKX 공개 API로 같은 4개 지표를 받는다.
# - 펀딩비: OKX BTC-USDT-SWAP 펀딩비 하루 합계(%) — 바이낸스와 같은 단위라 그대로 씀
# - OI·롱숏 계정 비율·탑트레이더 롱숏: 거래소마다 수준이 달라서, 바이낸스 값과 겹치는 날들의
#   (바이낸스 ÷ OKX) 중앙값을 처음 한 번 구해 state에 저장하고 OKX 값에 곱해 바이낸스 수준으로 이어 붙인다.
# - 바이낸스 값이 있던 날은 덮어쓰지 않는다(전환 시점 이후 날짜만 OKX).
OKX = "https://www.okx.com/api/v5"


def fetch_okx(con):
    msgs = []
    today = ds(today_utc())

    def boundary(metric):  # 바이낸스 마지막 날 (처음 전환할 때 고정)
        k = f"binance_last_{metric}"
        b = get_state(con, k)
        if b is None:
            b = last_date(con, metric) or "0000-00-00"
            set_state(con, k, b)
        return b

    # 1) 펀딩비 (8시간마다 → UTC 날짜별 합계 %)
    data, _ = http_json(f"{OKX}/public/funding-rate-history?instId=BTC-USDT-SWAP&limit=100")
    daily = {}
    for r in data.get("data", []):
        d = ds(datetime.fromtimestamp(int(r["fundingTime"]) / 1000, timezone.utc).date())
        daily[d] = daily.get(d, 0.0) + float(r.get("realizedRate") or r["fundingRate"]) * 100
    b = boundary("funding")
    rows = [(d, v) for d, v in daily.items() if b < d < today]
    msgs.append(f"펀딩비 {put(con, 'funding', rows)}일")

    # 2) OI·롱숏 (OKX 일봉 시각은 홍콩 자정 기간 시작 → 바이낸스는 기간 끝 날짜로 적음: 값 비교로 확인, +8시간 +1일)
    def rubik(path, col):
        data, _ = http_json(f"{OKX}/rubik/stat/contracts/{path}")
        out = {}
        for r in data.get("data", []):
            d = ds(datetime.fromtimestamp(int(r[0]) / 1000 + 8 * 3600, timezone.utc).date() + timedelta(days=1))
            if d <= today:
                out[d] = float(r[col])
        return out

    def scaled(metric, vals, label):
        b = boundary(metric)
        sk = f"okx_scale_{metric}"
        sc = get_state(con, sk)
        if sc is None:
            have = dict(con.execute("SELECT date, value FROM obs WHERE metric=? AND date<=?", (metric, b)))
            ratios = sorted(have[d] / v for d, v in vals.items() if d in have and v)
            sc = ratios[len(ratios) // 2] if ratios else 1.0
            set_state(con, sk, str(sc))
        sc = float(sc)
        n = put(con, metric, [(d, v * sc) for d, v in vals.items() if d > b])
        msgs.append(f"{label} {n}일(×{sc:.3g})")

    scaled("oi_usd", rubik("open-interest-volume?ccy=BTC&period=1D", 1), "OI")
    scaled("ls_global", rubik("long-short-account-ratio?ccy=BTC&period=1D", 1), "롱숏")
    scaled("ls_top", rubik("long-short-position-ratio-contract-top-trader?instId=BTC-USDT-SWAP&period=1D", 1), "탑트레이더")
    return ", ".join(msgs)


def fetch_derivs(con):
    """바이낸스 선물 → 막히면(451·403 등) OKX로 대체"""
    try:
        return "바이낸스 " + fetch_binance(con)
    except Exception as e:
        con.rollback()
        return f"바이낸스 막힘({type(e).__name__}: {e}) → OKX " + fetch_okx(con)


# ---------------------------------------------------------------- 수집: bitcoin-data.com (BGeometrics)
# 무료: 시간당 10회 / 하루 15회, 최근 약 4년치, 최신 7일은 유료(1주 지연)
# → 하루 1번만 각 지표를 호출하고, 받은 건 DB에 쌓아서 4년보다 긴 이력을 직접 만든다.
BGD = {
    "sopr": "sopr",
    "sth_mvrv": "sth-mvrv",
    "lth_mvrv": "lth-mvrv",
    "etf_flow": "etf-flow-btc",
    "supply_loss": "supply-loss",                # 손실 중인 공급량(BTC) — 2026-11-25 추가
    "supply_profit_pct": "supply-in-profit-pct",  # 이익 중인 공급 비율(%) → 손실 비율 = 100 - 이 값
    "whale_1k": "balance-addr-10K-1K-BTC",       # 1,000~10,000 BTC 보유 주소 수 — 2026-12-06 추가 (무료는 최근 4년치)
    "whale_10k": "balance-addr-10K-BTC",         # 10,000 BTC 이상 보유 주소 수
    # 고래 활동 점수 재료 — 2026-12-06 추가
    "cdd": "cdd",                                 # 코인 데이 소멸(오래된 코인이 움직인 양), /csv로 전체 이력
    "vdd_mult": "vdd-multiple",                   # VDD 배수(가치 가중 코인 데이 소멸 ÷ 1년 평균), /csv로 전체 이력
    "whale_sply_1k": "coins-addr-10K-1K-BTC",     # 1,000~10,000 BTC 주소들이 가진 BTC (최근 4년치부터 쌓임)
    "whale_sply_10k": "coins-addr-10K-BTC",       # 10,000 BTC 이상 주소들이 가진 BTC
    # 거래소별 선물 미결제약정(USD, 2022-12-10~) — 2026-12-10 추가. 한 번 부르면 거래소 여러 개가 같이 와서 아래 _put_oi_futures로 따로 저장
    "oi_fut": "open-interest-futures",
}

# 거래소별 선물 미결제약정: 응답 필드 이름 → DB 지표 이름(oi_fut_<거래소>), 원천 합계는 oi_fut_total
# (원천 합계는 거래소가 빠진 날 크게 줄어듦 → 대시보드용 oi_all_usd는 export에서 거래소별 값을 짧은 공백만 채워 다시 더함)
OI_FUT_TOTAL = "openInterestFutures"


def _put_oi_futures(con, data):
    n = 0
    for r in data:
        d = r.get("d")
        if not d:
            continue
        for k, v in r.items():
            if k in ("d", "unixTs", "delayed", "message") or v in (None, ""):
                continue
            try:
                v = float(v)
            except (TypeError, ValueError):
                continue
            put(con, "oi_fut_total" if k == OI_FUT_TOTAL else "oi_fut_" + k, [(d, v)])
        n += 1
    return n


def _pick_value(rec, endpoint):
    want = "".join(p.capitalize() if i else p for i, p in enumerate(endpoint.split("-"))).lower()
    nums = {}
    for k, v in rec.items():
        if k in ("d", "unixTs", "delayed", "message") or isinstance(v, bool):
            continue
        if isinstance(v, str):  # 주소 수 같은 지표는 숫자를 문자열로 줌
            try:
                v = float(v)
            except ValueError:
                continue
        if isinstance(v, (int, float)):
            nums[k] = v
    for k, v in nums.items():
        if k.lower() == want:
            return v
    return next(iter(nums.values()), None)


BGD_CSV_BACKFILL = ["supply_loss", "supply_profit_pct", "cdd", "vdd_mult"]  # /csv는 2009년부터 전체 이력을 줌 → 처음 한 번만 받음


def backfill_bgd_csv(con):
    msgs = []
    for metric in BGD_CSV_BACKFILL:
        if get_state(con, f"bgd_csv_backfill:{metric}"):
            continue
        req = urllib.request.Request(f"https://bitcoin-data.com/v1/{BGD[metric]}/csv", headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                lines = r.read().decode("utf-8").strip().splitlines()
        except urllib.error.HTTPError as e:
            msgs.append(f"{metric} 전체 이력: HTTP {e.code} → 다음 실행 때 다시")
            continue
        # 값 열 고르기: 엔드포인트 이름과 같은 헤더(예: vddMultiple), 없으면 마지막 열
        head = [h.strip().strip('"').lower() for h in lines[0].split(",")] if lines else []
        want = "".join(p.capitalize() if i else p for i, p in enumerate(BGD[metric].split("-"))).lower()
        vi = head.index(want) if want in head else -1
        rows = []
        for line in lines[1:]:
            p = line.split(",")
            try:
                rows.append((p[0].strip().strip('"')[:10], float(p[vi])))
            except (ValueError, IndexError):
                pass
        msgs.append(f"{metric} 전체 이력 {put(con, metric, rows)}일")
        set_state(con, f"bgd_csv_backfill:{metric}", ds(today_utc()))
        con.commit()
        time.sleep(1)
    return msgs


# HODL 웨이브(보유 기간별 공급량, 2011~ 전체 이력)를 /csv로 3일마다 한 번 다시 받음 → RHODL 근사 재료 (2026-12-07 추가)
# rhodl-ratio 엔드포인트는 무료가 최근 4년치뿐이고 /csv가 없어서, 보유 기간별 공급으로 직접 근사한다.
HW_EVERY_DAYS = 3


def fetch_hodl_waves(con):
    got = get_state(con, "bgd_hodl_waves")
    if got and (today_utc() - datetime.strptime(got, "%Y-%m-%d").date()).days < HW_EVERY_DAYS:
        return None
    req = urllib.request.Request("https://bitcoin-data.com/v1/hodl-waves-supply/csv", headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            lines = r.read().decode("utf-8").strip().splitlines()
    except urllib.error.HTTPError as e:
        return f"HODL 웨이브: HTTP {e.code} → 다음 실행 때 다시"
    head = [h.strip().strip('"') for h in lines[0].split(",")]
    ix = {h: i for i, h in enumerate(head)}
    w1, w12 = [], []
    for line in lines[1:]:
        p = line.split(",")
        try:
            d = p[0].strip().strip('"')[:10]
            w1.append((d, float(p[ix["age_0d_1d"]]) + float(p[ix["age_1d_1w"]])))   # 1주 미만 보유 공급
            w12.append((d, float(p[ix["age_1y_2y"]])))                               # 1~2년 보유 공급
        except (ValueError, IndexError, KeyError):
            pass
    n = put(con, "hw_1w", w1)
    put(con, "hw_1y2y", w12)
    set_state(con, "bgd_hodl_waves", ds(today_utc()))
    con.commit()
    return f"HODL 웨이브 {n}일"


def fetch_bgd(con):
    msgs = backfill_bgd_csv(con)
    hw = fetch_hodl_waves(con)
    if hw:
        msgs.append(hw)
    today = ds(today_utc())
    # 시간당 10회 한도라 다 못 받는 날이 있음 → 가장 오래전에 받은 지표부터 (돌아가며 갱신)
    for metric, ep in sorted(BGD.items(), key=lambda kv: get_state(con, f"bgd_fetched:{kv[0]}") or ""):
        if get_state(con, f"bgd_fetched:{metric}") == today:
            msgs.append(f"{metric} 오늘 이미 받음")
            continue
        last = last_date(con, "oi_fut_total" if metric == "oi_fut" else metric)
        url = f"https://bitcoin-data.com/v1/{ep}"
        if last:
            url += "?startday=" + ds(datetime.strptime(last, "%Y-%m-%d").date() - timedelta(days=3))
        try:
            data, hdr = http_json(url)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                msgs.append(f"{metric}: 호출 한도 초과 → 다음 실행 때 다시 시도")
                break
            raise
        if isinstance(data, dict):
            data = data.get("content") or data.get("data") or []
        if metric == "oi_fut":
            n = _put_oi_futures(con, data)
        else:
            rows = [(r["d"], _pick_value(r, ep)) for r in data if "d" in r]
            n = put(con, metric, rows)
        set_state(con, f"bgd_fetched:{metric}", today)
        con.commit()
        msgs.append(f"{metric} {n}일")
        rem = {k.lower(): v for k, v in hdr.items()}.get("x-ratelimit-remaining-hour")
        if rem is not None and int(rem) <= 0:
            msgs.append("시간당 한도 소진 → 나머지는 다음 실행 때")
            break
        time.sleep(1)
    return ", ".join(msgs)


# ---------------------------------------------------------------- 수집: blockchain.com 차트 API (고래 거래 재료)
# 키 없이 전체 이력(2010~) 일별. 2026-12-06 추가
BC = {
    "bc_txvol_usd": "estimated-transaction-volume-usd",  # 추정 온체인 거래액(USD, 잔돈 출력 제외 추정)
    "bc_ntx": "n-transactions",                          # 하루 트랜잭션 수
}


def fetch_blockchain(con):
    msgs = []
    for metric, chart in BC.items():
        span = "90days" if last_date(con, metric) else "all"
        data, _ = http_json(f"https://api.blockchain.info/charts/{chart}?timespan={span}&format=json&sampled=false", timeout=120)
        rows = [(ds(datetime.fromtimestamp(v["x"], timezone.utc).date()), v["y"]) for v in data.get("values", [])]
        msgs.append(f"{metric} {put(con, metric, rows)}일")
    return ", ".join(msgs)


# ---------------------------------------------------------------- 수집: Deribit 옵션 (키 없음) — 2026-12-06 추가
# 풋/콜 미결제약정은 '지금 값'만 주므로 매일 그날 값으로 저장해 쌓고, 만기·행사가별 분포는 data/options.js에 스냅샷으로 저장.
# DVOL(옵션 내재 변동성 지수)은 2021-03부터 일별 이력이 있음.
OPTIONS_PATH = os.path.join(DATA_DIR, "options.js")
MON = {m: i + 1 for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}


def _ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _smile(ivs, F, T):
    """한 만기의 행사가별 내재변동성 → ATM 변동성, 25델타 콜·풋 변동성, 25델타 스큐(풋 - 콜, %p).
    델타는 Black-76(금리 0, 선물가격 F)으로 직접 계산. 외가격 옵션(콜은 K>F, 풋은 K<F)만 사용."""
    res = {"atm_iv": None, "call25": None, "put25": None, "rr25": None}
    if not F or T <= 1 / 365 / 2 or not ivs:
        return res
    calls, puts = [], []
    for K, t, s in ivs:
        if s <= 0:
            continue
        d1 = (math.log(F / K) + 0.5 * s * s * T) / (s * math.sqrt(T))
        if t == "C" and K >= F:
            calls.append((_ncdf(d1), s, K))
        elif t == "P" and K <= F:
            puts.append((_ncdf(d1) - 1, s, K))

    def interp(pts, target):   # 델타 기준 선형 보간
        pts = sorted(pts)
        for (x0, y0, _), (x1, y1, _) in zip(pts, pts[1:]):
            if x0 <= target <= x1 and x1 > x0:
                return y0 + (y1 - y0) * (target - x0) / (x1 - x0)
        return None

    c25, p25 = interp(calls, 0.25), interp(puts, -0.25)
    # ATM: 선물가격 바로 위 콜·바로 아래 풋의 변동성을 행사가로 보간
    up = min(calls, key=lambda z: z[2], default=None)
    dn = max(puts, key=lambda z: z[2], default=None)
    if up and dn and up[2] > dn[2]:
        atm = dn[1] + (up[1] - dn[1]) * (F - dn[2]) / (up[2] - dn[2])
    else:
        atm = (up or dn)[1] if (up or dn) else None
    pct = lambda v: None if v is None else round(v * 100, 2)
    res.update(atm_iv=pct(atm), call25=pct(c25), put25=pct(p25), rr25=pct(p25 - c25) if c25 is not None and p25 is not None else None)
    return res


def fetch_options(con):
    data, _ = http_json("https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=BTC&kind=option", timeout=90)
    rows, under = data["result"], None
    exp = {}
    for r in rows:
        try:
            _, e, k, t = r["instrument_name"].split("-")
            d = datetime(2000 + int(e[-2:]), MON[e[-5:-2]], int(e[:-5])).date()
        except (ValueError, KeyError):
            continue
        under = under or r.get("underlying_price")
        x = exp.setdefault(ds(d), {"call": 0.0, "put": 0.0, "cv": 0.0, "pv": 0.0, "k": {}, "iv": [], "fwd": None})
        if r.get("underlying_price"):
            x["fwd"] = r["underlying_price"]   # 그 만기의 선물 가격(=선도가격)
        if r.get("mark_iv"):
            x["iv"].append((float(k), t, r["mark_iv"] / 100))
        oi, vol = r.get("open_interest") or 0, r.get("volume") or 0
        kk = x["k"].setdefault(float(k), [0.0, 0.0])
        if t == "C":
            x["call"] += oi; x["cv"] += vol; kk[0] += oi
        else:
            x["put"] += oi; x["pv"] += vol; kk[1] += oi
    co, po = sum(v["call"] for v in exp.values()), sum(v["put"] for v in exp.values())
    cv, pv = sum(v["cv"] for v in exp.values()), sum(v["pv"] for v in exp.values())
    today = ds(today_utc())
    put(con, "opt_call_oi", [(today, co)]); put(con, "opt_put_oi", [(today, po)])
    if co: put(con, "opt_pc_oi", [(today, po / co)])
    if cv: put(con, "opt_pc_vol", [(today, pv / cv)])
    # 만기별 스냅샷 + 맥스 페인(그 가격에서 끝나면 옵션 매수자가 받는 돈이 가장 적은 행사가)
    out = []
    now = datetime.now(timezone.utc)
    for e in sorted(exp):
        x = exp[e]
        ks = sorted(x["k"])
        mp = min(ks, key=lambda S: sum(c * max(0, S - K) + q * max(0, K - S) for K, (c, q) in x["k"].items())) if ks and x["call"] + x["put"] > 0 else None
        T = (datetime.strptime(e, "%Y-%m-%d").replace(hour=8, tzinfo=timezone.utc) - now).total_seconds() / (365 * 86400)
        sm = _smile(x["iv"], x["fwd"], T)
        out.append({"exp": e, "call": round(x["call"], 1), "put": round(x["put"], 1), "cvol": round(x["cv"], 1), "pvol": round(x["pv"], 1),
                    "maxpain": mp, "dte": round(T * 365, 2), "fwd": x["fwd"], **sm,
                    "strikes": [[K, round(x["k"][K][0], 1), round(x["k"][K][1], 1)] for K in ks]})
    # 만기를 일정하게 맞춘 값(7일·30일): 앞뒤 만기 사이를 남은 일수로 선형 보간
    def cm(field, days):
        pts = [(o["dte"], o[field]) for o in out if o.get(field) is not None and o["dte"] > 0.5]
        for (d0, v0), (d1, v1) in zip(pts, pts[1:]):
            if d0 <= days <= d1:
                return v0 + (v1 - v0) * (days - d0) / (d1 - d0)
        return None
    cmv = {f"{f}_{d}d": cm(f, d) for f in ("atm_iv", "rr25", "put25", "call25") for d in (7, 30)}
    near = next((o for o in out if o["dte"] > 0.5 and o["call"] + o["put"] > 0), None)   # 오늘 끝나는 만기는 건너뜀
    for key, v in [("opt_skew25_7d", cmv["rr25_7d"]), ("opt_skew25_30d", cmv["rr25_30d"]), ("opt_atm_iv_7d", cmv["atm_iv_7d"]), ("opt_atm_iv_30d", cmv["atm_iv_30d"]),
                   ("opt_maxpain_near", near and near["maxpain"]), ("opt_maxpain_gap", near and near["maxpain"] and under and (near["maxpain"] / under - 1) * 100),
                   ("opt_pc_near", near and near["call"] and near["put"] / near["call"]), ("opt_oi_usd", under and (co + po) * under)]:
        if v is not None:
            put(con, key, [(today, v)])
    snap = {"time": datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M (KST)"), "underlying": under, "expiries": out,
            "cm": {k: (round(v, 2) if v is not None else None) for k, v in cmv.items()}, "near": near and near["exp"]}
    with open(OPTIONS_PATH, "w", encoding="utf-8") as f:
        f.write("window.OPTIONS_DATA = "); json.dump(snap, f, ensure_ascii=False, separators=(",", ":")); f.write(";\n")
    # DVOL 일별: 1000개씩 과거로 넘겨 받음
    last = last_date(con, "dvol")
    start = int(datetime.strptime(last, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000) - 3 * 86400000 if last else 1609459200000
    end, got = int(time.time() * 1000), []
    while True:
        r, _ = http_json(f"https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC&start_timestamp={start}&end_timestamp={end}&resolution=1D", timeout=60)
        pts = r["result"]["data"]
        got += [(ds(datetime.fromtimestamp(p[0] / 1000, timezone.utc).date()), p[4]) for p in pts]
        cont = r["result"].get("continuation")
        if not pts or not cont or cont <= start:
            break
        end = cont
        time.sleep(0.3)
    n = put(con, "dvol", got)
    sk = cmv["rr25_30d"]
    return (f"만기 {len(out)}개, 콜 OI {co:,.0f} BTC, 풋 OI {po:,.0f} BTC (풋/콜 {po / co:.2f}), "
            f"25델타 스큐(30일) {'-' if sk is None else f'{sk:+.1f}'}%p, 가까운 만기 맥스페인 {near and near['maxpain']}, DVOL {n}일")


# 옵션 '체결 기준' 과거치(2024-11-22~, tools/backfill_deribit_options.py로 한 번 만든 CSV) → DB 병합 (2026-12-07 추가)
# 이미 있는 날짜(매일 수집한 값)는 건드리지 않음(INSERT OR IGNORE). CSV가 저장소에 있어 PC·온라인판 DB 모두 같은 과거치를 갖게 됨.
OPT_BACKFILL = os.path.join(BASE, "backfill", "deribit_options_daily.csv")
OPT_BACKFILL_KEYS = ["opt_pc_vol", "opt_skew25_7d", "opt_skew25_30d", "opt_atm_iv_7d", "opt_atm_iv_30d"]


def merge_options_backfill(con):
    if not os.path.exists(OPT_BACKFILL):
        return 0
    import csv
    rows = []
    with open(OPT_BACKFILL, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            for k in OPT_BACKFILL_KEYS:
                if r.get(k) not in (None, ""):
                    rows.append((k, r["date"], float(r[k])))
    before = con.total_changes
    con.executemany("INSERT OR IGNORE INTO obs VALUES (?,?,?)", rows)
    con.commit()
    return con.total_changes - before


# ---------------------------------------------------------------- 수집: 미국 연준 FRED (순유동성 재료)
# 키 없이 CSV로 전체 이력을 받는다(각 1MB 안팎). 날짜는 FRED 관측일 기준.
FRED = {
    "fed_assets": "WALCL",     # 연준 총자산, 백만 달러, 주간(수요일)
    "rrp": "RRPONTSYD",        # 역레포 잔고, 십억 달러, 일간(영업일)
    "tga": "WTREGEN",          # 재무부 일반계정(TGA), 백만 달러, 주간(수요일)
    "fed_tar_u": "DFEDTARU",   # 연준 기준금리 목표 범위 상단, %, 일간 (2008-12-16~)
    "fed_tar_l": "DFEDTARL",   # 목표 범위 하단 (2008-12-16~)
    "fed_tar_old": "DFEDTAR",  # 단일 목표금리 (~2008-12-15)
    # 채권 — 2026-11-23 추가
    "us10y": "DGS10",          # 미국 10년물 국채 금리, %, 일간 (1962~)
    "us2y": "DGS2",            # 미국 2년물 국채 금리, %, 일간 (1976~)
    "aaa_yield": "DAAA",       # 무디스 Aaa 회사채 금리, %, 일간 (1983~)
    "baa_spread": "BAA10Y",    # 무디스 Baa 회사채 - 10년물 금리 차(신용 스프레드), %p, 일간 (1986~)
    # 회사채·기업이익 (Bravos Research 영상 "This Time Is NOT Different…" 지표) — 2026-11-23 추가
    "aaa_m": "AAA",            # 무디스 Aaa 회사채 금리, %, 월평균 (1919~) — 장기 차트용
    "hqm_10y": "HQMCB10YR",    # 미 재무부 HQM 우량 회사채 금리곡선 10년, %, 월간 (1984~)
    "hqm_2y": "HQMCB2YR",      # HQM 우량 회사채 금리곡선 2년, %, 월간 (1984~)
    "corp_profit": "CP",       # 미국 기업이익(세후, IVA·CCAdj 반영), 십억 달러 연율, 분기 (1947~)
    "debt_mcap": "NCBCMDPMVCE",  # 비금융기업 부채 ÷ 주식 시가총액, %, 분기 (1945~)
}


def fetch_fred(con):
    msgs = []
    for metric, sid in FRED.items():
        req = urllib.request.Request(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}",
                                     headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            lines = r.read().decode("utf-8").strip().splitlines()
        rows = []
        for line in lines[1:]:
            d, _, v = line.partition(",")
            try:
                rows.append((d, float(v)))
            except ValueError:  # 휴일 등 빈 값은 "." 또는 빈칸
                pass
        msgs.append(f"{sid} {put(con, metric, rows)}개 (~{rows[-1][0] if rows else '-'})")
        time.sleep(0.5)
    return ", ".join(msgs)


# ---------------------------------------------------------------- 수집: 채권 ETF 가격 (야후 파이낸스, 키 없음·비공식)
# close = 화면에 보이는 가격(분배금 미반영), adjclose = 분배금 재투자 기준(수익률·상관계수 계산용)
YAHOO = {
    "tlt": "TLT",     # iShares 20년+ 미국 국채 ETF (2002-07~)
    "qlta": "QLTA",   # iShares Aaa-A 등급 회사채 ETF (2012-02~), 참고 차트에 나온 ETF
    "spx": "^GSPC",   # S&P 500 지수 (1927~) — 2026-11-23 추가
    "ixic": "^IXIC",  # 나스닥 종합지수 (1971~) — 2026-11-27 추가 (roi.html 자산 선택용)
    "soxx": "SOXX",   # iShares 반도체 ETF (2001-07~) — 2026-11-27 추가
}


def fetch_yahoo(con):
    msgs = []
    for metric, sym in YAHOO.items():
        data, _ = http_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?period1=-1500000000&period2={int(time.time())}&interval=1d")
        r = data["chart"]["result"][0]
        ts = r.get("timestamp") or []
        close = r["indicators"]["quote"][0]["close"]
        adj = r["indicators"].get("adjclose", [{}])[0].get("adjclose") or close
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)  # 윈도우는 1970년 이전 fromtimestamp 불가
        days = [ds((epoch + timedelta(seconds=t)).date()) for t in ts]
        n = put(con, metric, zip(days, close))
        put(con, metric + "_adj", zip(days, adj))
        msgs.append(f"{sym} {n}일 (~{days[-1] if days else '-'})")
        time.sleep(0.5)
    return ", ".join(msgs)


# ---------------------------------------------------------------- 파생 지표 + 내보내기
META = {
    # key: (이름, 단위, 그룹, 설명, 소수자릿수)
    "price": ("비트코인 가격", "USD", "가격", "Coin Metrics 일별 종가(UTC 기준)", 0),
    "drawdown": ("고점 대비 하락률", "%", "가격", "그때까지의 최고가 대비 몇 % 빠져 있는지. 0이면 신고가", 1),
    "ret_30d": ("최근 30일 수익률", "%", "가격", "30일 전 대비 가격 변화", 1),
    "mayer": ("메이어 배수", "배", "가격", "가격 ÷ 200일 이동평균. 0.8 아래는 역사적 저평가, 2.4 위는 과열로 봄", 2),
    "mvrv": ("MVRV", "배", "온체인 밸류에이션", "시가총액 ÷ 실현시가총액. 1 미만이면 평균 보유자가 손실 중(역사적 바닥권)", 3),
    "mvrv_z": ("MVRV Z-Score", "", "온체인 밸류에이션", "(시총-실현시총) ÷ 시총 표준편차. 그날까지의 데이터로만 계산(미래 데이터 미사용). 0 근처 바닥, 7 이상 과열", 2),
    "nupl": ("NUPL", "", "온체인 밸류에이션", "순 미실현 손익 = 1 - 1/MVRV. 0 미만 항복, 0.75 이상 광기", 3),
    "realized_price": ("실현가격", "USD", "온체인 밸류에이션", "모든 코인이 마지막으로 움직인 가격의 평균 = 시장 평균 매수단가", 0),
    "puell": ("퓨엘 배수", "배", "채굴자", "일 채굴수익(USD) ÷ 365일 평균. 0.5 아래 채굴자 압박(바닥권), 4 위 과열", 2),
    "hash_ribbon": ("해시 리본", "배", "채굴자", "해시레이트 30일 평균 ÷ 60일 평균. 1 미만이면 채굴자 항복 구간", 3),
    "hashrate": ("해시레이트", "TH/s", "채굴자", "네트워크 연산력", 0),
    "active_addr": ("활성 주소 수", "개", "네트워크", "하루 동안 거래에 참여한 주소 수", 0),
    "tx_count": ("트랜잭션 수", "건", "네트워크", "하루 거래 건수", 0),
    "exch_netflow": ("거래소 순유입", "BTC", "거래소", "거래소 입금 - 출금 (하루). 플러스면 팔려고 들어오는 물량", 0),
    "exch_netflow_7d": ("거래소 순유입 7일 합", "BTC", "거래소", "최근 7일 거래소 순유입 합계", 0),
    "exch_supply": ("거래소 보유량", "BTC", "거래소", "Coin Metrics가 추적하는 거래소 지갑 잔고", 0),
    "exch_supply_chg_30d": ("거래소 보유량 30일 변화", "%", "거래소", "30일 전 대비 거래소 잔고 변화율. 마이너스면 코인이 빠져나가는 중", 2),
    "fng": ("공포탐욕지수", "", "심리", "alternative.me. 0~24 극단적 공포, 75~100 극단적 탐욕 (2018-02~)", 0),
    "funding": ("펀딩비 (일 합계)", "%", "파생", "바이낸스 BTCUSDT 무기한 펀딩비 하루 합계. 마이너스면 숏이 롱에게 지불(숏 과열) (2019-09~). 바이낸스가 막힌 곳(온라인판 GitHub 서버)에선 OKX 펀딩비로 대체", 4),
    "funding_7d": ("펀딩비 7일 평균", "%/일", "파생", "펀딩비 일합계의 7일 평균", 4),
    "oi_usd": ("미결제약정", "USD", "파생", "바이낸스 BTCUSDT 미결제약정. 바이낸스가 30일치만 주므로 매일 수집하며 쌓임. 바이낸스가 막히면 OKX 값을 바이낸스 수준으로 환산해 이어 붙임", 0),
    "oi_chg_7d": ("미결제약정 7일 변화", "%", "파생", "7일 전 대비 OI 변화율", 1),
    "oi_all_usd": ("선물 미결제약정 (전체 거래소)", "USD", "파생", "바이낸스·바이비트·OKX·비트겟·Deribit·Gate 등 주요 거래소 BTC 선물 미결제약정 합계(달러). 2022-12부터만 있음. 원천 자료에서 거래소가 7일 이하로 빠진 날은 그 거래소의 직전 값으로 채워 더함(비트겟이 빠진 2025-11-29~2026-01-13은 채우지 않아 약 8% 작게 나옴) (bitcoin-data.com, 1~2일 지연)", 0),
    "elr": ("추정 레버리지 비율", "", "파생", "(전체 거래소 선물 미결제약정 ÷ 가격) ÷ 거래소 보유 BTC. 거래소에 맡긴 코인 대비 선물 포지션이 얼마나 큰지 = 레버리지가 얼마나 쌓였는지. CryptoQuant의 Estimated Leverage Ratio와 개념은 같지만 거래소 보유량 출처(Coin Metrics)가 달라 수치 크기가 다를 수 있음. 2022-12부터만 있음 (bitcoin-data.com 미결제약정 + Coin Metrics 거래소 보유량)", 3),
    "ls_global": ("롱숏 계정 비율", "배", "파생", "바이낸스 전체 계정 중 롱 계정 ÷ 숏 계정. 높을수록 개미가 롱에 쏠림 (매일 수집하며 쌓임, 바이낸스가 막히면 OKX 값 환산)", 2),
    "ls_top": ("탑트레이더 롱숏(포지션)", "배", "파생", "바이낸스 상위 트레이더 포지션 기준 롱 ÷ 숏 (매일 수집하며 쌓임, 바이낸스가 막히면 OKX 값 환산)", 2),
    "sopr": ("SOPR", "", "온체인 손익", "그날 움직인 코인의 매도가 ÷ 매수가. 1 미만이면 손절 물량 우세 (bitcoin-data.com, 1주 지연)", 4),
    "sth_mvrv": ("단기보유자 MVRV", "배", "온체인 손익", "155일 미만 보유자의 평균 수익 상태. 1 미만이면 최근 매수자가 물려 있음 (1주 지연)", 3),
    "lth_mvrv": ("장기보유자 MVRV", "배", "온체인 손익", "155일 이상 보유자의 평균 수익 상태 (1주 지연)", 3),
    "etf_flow": ("현물 ETF 순유입", "BTC", "거래소", "미국 현물 ETF 하루 순유입 (bitcoin-data.com, 1주 지연)", 0),
    "supply_loss_pct": ("손실 공급 비율", "%", "온체인 손익", "전체 비트코인 중 지금 가격이 마지막으로 움직였을 때 가격보다 낮은(손실 중인) 코인 비율 = 100 - 이익 공급 비율. 50% 넘으면 손실 공급이 이익 공급보다 많음(약세장 바닥권에서 나오던 신호) (bitcoin-data.com, 1주 지연)", 1),
    "dvol": ("옵션 내재 변동성 (DVOL)", "", "옵션", "Deribit 비트코인 옵션 가격에 담긴 앞으로 30일 예상 변동성(연율 %). 비트코인판 VIX. 급락·공포 때 치솟는 편 (2021-03~)", 1),
    "opt_pc_oi": ("풋/콜 비율 (미결제약정)", "배", "옵션", "Deribit 풋옵션 미결제약정 ÷ 콜옵션 미결제약정. 1보다 크면 하락 대비(풋)가 더 많음. Deribit이 현재 값만 줘서 2026-12-06부터 매일 쌓임", 3),
    "opt_pc_vol": ("풋/콜 비율 (거래량)", "배", "옵션", "Deribit 최근 24시간 풋 거래량 ÷ 콜 거래량. 그날 심리를 더 빨리 보여줌 (2026-12-06부터 매일 쌓임. 그 전(2024-11-22~)은 Deribit 체결 기록의 UTC 하루 풋·콜 거래량으로 다시 계산한 '체결 기준 근사')", 3),
    "opt_skew25_30d": ("25델타 스큐 (30일)", "%p", "옵션", "만기 30일로 맞춘 25델타 풋 변동성 - 25델타 콜 변동성. 플러스면 하락 대비(풋)가 더 비쌈 = 겁먹은 상태, 마이너스면 상승 베팅(콜)이 더 비쌈. Deribit 행사가별 변동성으로 자체 계산 (2026-12-07부터 매일 쌓임. 2026-12-07 이전(2024-11-22~)은 Deribit 체결 기록으로 다시 계산한 '체결 기준 근사'(그날 마지막 4시간 체결 IV, 선물 대신 지수가격)라 매일 값과 조금 다를 수 있음)", 2),
    "opt_skew25_7d": ("25델타 스큐 (7일)", "%p", "옵션", "만기 7일로 맞춘 25델타 풋 - 콜 변동성. 단기 심리라 더 크게 출렁임 (2026-12-07부터 매일 쌓임. 2026-12-07 이전(2024-11-22~)은 Deribit 체결 기록으로 다시 계산한 '체결 기준 근사'(그날 마지막 4시간 체결 IV, 선물 대신 지수가격)라 매일 값과 조금 다를 수 있음)", 2),
    "opt_atm_iv_30d": ("ATM 내재변동성 (30일)", "%", "옵션", "만기 30일로 맞춘 등가격(ATM) 옵션 내재변동성(연율). DVOL과 비슷한 값 (2026-12-07부터 매일 쌓임. 2026-12-07 이전(2024-11-22~)은 Deribit 체결 기록으로 다시 계산한 '체결 기준 근사'(그날 마지막 4시간 체결 IV, 선물 대신 지수가격)라 매일 값과 조금 다를 수 있음)", 1),
    "opt_atm_iv_7d": ("ATM 내재변동성 (7일)", "%", "옵션", "만기 7일로 맞춘 ATM 내재변동성. 30일보다 높으면 단기 불안(역전) (2026-12-07부터 매일 쌓임. 2026-12-07 이전(2024-11-22~)은 Deribit 체결 기록으로 다시 계산한 '체결 기준 근사'(그날 마지막 4시간 체결 IV, 선물 대신 지수가격)라 매일 값과 조금 다를 수 있음)", 1),
    "opt_maxpain_near": ("맥스 페인 (가까운 만기)", "USD", "옵션", "오늘 이후 가장 가까운 만기의 맥스 페인 행사가 (2026-12-07부터 쌓임)", 0),
    "opt_maxpain_gap": ("맥스 페인 괴리 (가까운 만기)", "%", "옵션", "가까운 만기 맥스 페인 ÷ 현재 가격 - 1. 플러스면 맥스 페인이 현재가보다 위 (2026-12-07부터 쌓임)", 1),
    "opt_pc_near": ("풋/콜 비율 (가까운 만기 OI)", "배", "옵션", "가장 가까운 만기의 풋 미결제약정 ÷ 콜 미결제약정 (2026-12-07부터 쌓임)", 3),
    "opt_oi_usd": ("옵션 미결제약정 (USD)", "USD", "옵션", "Deribit 비트코인 옵션 콜+풋 미결제약정 × 현재 가격 (2026-12-07부터 쌓임)", 0),
    "opt_call_oi": ("콜옵션 미결제약정", "BTC", "옵션", "Deribit 비트코인 콜옵션 미결제약정 합계 (2026-12-06부터 쌓임)", 0),
    "opt_put_oi": ("풋옵션 미결제약정", "BTC", "옵션", "Deribit 비트코인 풋옵션 미결제약정 합계 (2026-12-06부터 쌓임)", 0),
    "onchain_risk": ("온체인 리스크 지수 (자체)", "", "온체인 밸류에이션", "자체 계산 지표. MVRV Z-Score·메이어 배수·퓨엘 배수·이익 공급 비율이 각각 과거(그날까지의 데이터만 사용) 중 몇 % 위치인지 평균해 0~100으로 표시. 높을수록 과열(고점 위험), 낮을수록 바닥권. 유료 지표(BGeometrics 등)와는 다른 근사치", 0),
    "risk_composite": ("종합 온체인 리스크 (9개 지표, 0~1)", "", "온체인 밸류에이션", "자체 계산. 퓨엘 배수·MVRV·MVRV Z·수수료·터미널 가격·MCTC·mCTC(대체)·RHODL(근사)·이익/손실 공급 9개를 각각 최근 4년 안에서 몇 % 위치인지(그날까지의 값만 사용) 0~1로 바꿔 평균. 1에 가까울수록 과열(고점 위험), 0에 가까울수록 바닥권. 원본 그림과 숫자가 같지 않은 내 버전", 3),
    "terminal_price": ("터미널 가격", "USD", "온체인 밸류에이션", "21 × Σ(코인 데이 소멸 × 그날 가격) ÷ (유통량 × 제네시스 이후 일수). 과거 사이클 고점 근처 기준선으로 쓰는 지표. 자체 계산(bitcoin-data.com CDD + Coin Metrics 가격)이라 다른 사이트 값과 다를 수 있음", 0),
    "cvdd": ("CVDD", "USD", "온체인 밸류에이션", "Σ(코인 데이 소멸 × 그날 가격) ÷ (제네시스 이후 일수 × 6,000,000). 과거 사이클 바닥 근처 기준선으로 쓰는 지표. 터미널 가격과 같은 누적 합을 씀. 자체 계산(bitcoin-data.com CDD + Coin Metrics 가격)이라 다른 사이트 값과 다를 수 있음", 0),
    "cvdd_mult": ("가격 ÷ CVDD", "배", "온체인 밸류에이션", "가격이 CVDD의 몇 배인지. 1 근처면 과거 사이클 바닥권", 2),
    "tech_composite": ("기술적 종합 지수 (7개 보조지표, 0~1)", "", "가격", "자체 계산. 200일·50일 이동평균 이격도, RSI(14일), 볼린저 %B(20일), 주봉 RSI(14주), 200주 이동평균 이격도, 거래량(7일 평균 ÷ 30일 평균) 7개를 각각 비트코인 과거 전체(그날까지의 값만 사용) 중 몇 % 위치인지 0~1로 바꿔 평균. 0~0.2 과매도(극공포), 0.2~0.4 공포, 0.4~0.6 중립, 0.6~0.8 탐욕, 0.8~1 과매수(극탐욕). RSI 30/70 같은 고정 기준이 아니라 과거 대비 위치", 3),
    "thermocap": ("서모캡", "USD", "채굴자", "채굴자가 지금까지 받은 돈(블록 보상 + 수수료, USD) 누적. Coin Metrics IssTotUSD + FeeTotNtv × 가격으로 자체 계산", 0),
    "mctc": ("MCTC (시총 ÷ 서모캡)", "배", "온체인 밸류에이션", "시가총액 ÷ 서모캡. 높을수록 채굴에 들어간 돈 대비 시장이 비싸게 평가됨 (자체 계산)", 2),
    "rctc": ("실현시총 ÷ 서모캡 (mCTC 대체)", "배", "온체인 밸류에이션", "실현시총 ÷ 서모캡. 원래 mCTC(채굴자 보유 시총 ÷ 서모캡)는 채굴자 보유량이 유료 데이터라 이것으로 대체 (자체 계산)", 2),
    "rhodl_approx": ("RHODL 비율 (근사)", "", "온체인 밸류에이션", "(1주 미만 보유 공급 × 최근 7일 평균가) ÷ (1~2년 보유 공급 × 1~2년 전 평균가) × 제네시스 이후 일수. 원래는 구간별 실현가치를 쓰지만 무료가 없어 평균 가격으로 근사 (bitcoin-data.com HODL 웨이브, 2011~)", 0),
    "whale_addr": ("고래 주소 수 (1,000 BTC 이상)", "개", "고래", "1,000 BTC 이상 들고 있는 주소 수 (1천~1만 + 1만 이상). 거래소 지갑도 섞여 있음 (bitcoin-data.com, 2022-12~부터 쌓임)", 0),
    "whale_chg_30d": ("고래 주소 30일 변화", "%", "고래", "30일 전 대비 1,000 BTC 이상 주소 수 변화율. 플러스면 고래가 늘어나는 중(매집), 마이너스면 줄어드는 중(분산)", 2),
    "whale_score": ("고래 활동 점수 (자체)", "", "고래", "지금 고래 움직임이 과거에 비해 얼마나 이례적인지 0~1. 아래 4개 구성 점수의 평균(있는 것만). 0.7 이상이면 '매우 높음'. 방향(매수/매도)이 아니라 움직임의 크기를 봄. 그날까지의 데이터만 사용", 3),
    "whale_tx": ("고래 점수 ① 대형 거래", "", "고래", "온체인 거래액·평균 거래 크기가 1년 평균 대비 얼마나 큰지의 과거 백분위 (blockchain.com, 2011~). $100만 이상 거래 건수 같은 유료 데이터 대신 쓴 근사치", 3),
    "whale_exch": ("고래 점수 ② 거래소 활동", "", "고래", "거래소 입금·출금·순유입 크기가 1년 평균 대비 얼마나 큰지의 과거 백분위 (Coin Metrics)", 3),
    "whale_age": ("고래 점수 ③ 오래된 코인 이동", "", "고래", "코인 데이 소멸(CDD)·VDD 배수의 과거 백분위. 오래 묵은 코인(대개 고래·장기보유자)이 움직이면 높아짐. 원본의 '거래소 유입 구성(고래 비율·코인 나이)'을 무료 데이터로 대신한 근사치 (bitcoin-data.com)", 3),
    "whale_hold": ("고래 점수 ④ 고래 보유 변화", "", "고래", "1,000 BTC 이상 주소의 보유량·주소 수가 30일 동안 얼마나 크게 변했는지의 과거 백분위 (bitcoin-data.com, 2022-12~ 데이터라 2023-07부터)", 3),
    "supply_loss": ("손실 공급량", "BTC", "온체인 손익", "손실 중인 비트코인 개수 (bitcoin-data.com, 1주 지연)", 0),
    "fed_rate": ("연준 기준금리 (상단)", "%", "유동성(매크로)", "미국 연준 기준금리 목표 범위의 상단 (FRED DFEDTARU, 2008-12 이전은 단일 목표금리 DFEDTAR). 예: 3.75~4.00%면 4.00", 2),
    "fed_rate_chg_1y": ("기준금리 1년 변화", "%p", "유동성(매크로)", "1년 전 대비 기준금리 변화(%p). 플러스면 인상 사이클, 마이너스면 인하 사이클", 2),
    "net_liq": ("미국 순유동성 (조 달러)", "조 달러", "유동성(매크로)", "연준 총자산 - 역레포 - 재무부 계좌(TGA). 미국 연준 FRED 데이터(WALCL·RRPONTSYD·WTREGEN). 늘면 시장에 돈이 풀리는 중", 2),
    "net_liq_chg_1y": ("순유동성 1년 변화", "%", "유동성(매크로)", "1년 전 대비 순유동성 변화율. 마이너스면 돈이 빠지는 중(긴축)", 1),
    "us10y": ("미국 10년물 금리", "%", "채권", "미국 국채 10년물 수익률 (FRED DGS10). 금리가 오르면 채권 가격은 내림", 2),
    "us2y": ("미국 2년물 금리", "%", "채권", "미국 국채 2년물 수익률 (FRED DGS2). 기준금리 기대를 가장 빨리 반영", 2),
    "t10y2y": ("장단기 금리차 (10년-2년)", "%p", "채권", "10년물 - 2년물. 마이너스면 장단기 역전(경기침체 신호로 자주 언급됨)", 2),
    "aaa_yield": ("Aaa 회사채 금리", "%", "채권", "무디스 Aaa 등급 회사채 수익률 (FRED DAAA). 우량 회사채 금리", 2),
    "baa_spread": ("신용 스프레드 (Baa-10년물)", "%p", "채권", "무디스 Baa 회사채 금리 - 10년물 국채 금리 (FRED BAA10Y). 벌어지면 시장이 기업 부도 위험을 크게 봄(위험회피)", 2),
    "usdt_dom": ("테더 도미넌스 (USDT.D)", "%", "심리", "USDT 시가총액 ÷ 전체 암호화폐 시가총액. 오르면 돈이 코인에서 빠져 달러(테더)로 대피하는 중 = 위험회피, 내리면 위험선호. 비트코인과 반대로 움직이는 편 (Coin Metrics USDT 시총 ÷ CoinMarketCap 전체 시총, 2017~)", 2),
    "stable_ratio": ("스테이블코인 비율 (BTC 시총 ÷ 스테이블코인 시총)", "배", "심리", "비트코인 시가총액 ÷ 스테이블코인 전체 시가총액. 높을수록 대기 자금(스테이블코인)에 비해 비트코인이 비싼 상태, 낮을수록 살 돈이 많이 쌓인 상태. 스테이블코인 시총은 DefiLlama(달러 외 페그 포함 합계), 2020-04 이전엔 DefiLlama가 빠뜨린 몫이 커서 Coin Metrics USDT 시총과 비교해 큰 값을 씀 (2017~)", 2),
    "stable_ratio_rsi": ("스테이블코인 비율 RSI (14일)", "", "심리", "스테이블코인 비율의 14일 RSI(와일더 방식, 0~100). 70 위는 비트코인이 대기 자금 대비 빠르게 비싸진 과매수, 30 아래는 빠르게 싸진 과매도. 스테이블코인 비율 채널 카드의 점 색이 이 값", 1),
    "stable_ratio_rsi_ema": ("스테이블코인 비율 RSI EMA (14일)", "", "심리", "스테이블코인 비율 RSI의 14일 지수이동평균(추세선)", 1),
    "stable_ratio_rsi_sig": ("스테이블코인 비율 RSI 시그널 (9일)", "", "심리", "RSI EMA의 9일 지수이동평균. RSI EMA가 시그널을 위로 뚫으면 상승 전환, 아래로 뚫으면 하락 전환 신호로 봄", 1),
    "tlt": ("미국 장기국채 ETF (TLT)", "USD", "채권", "iShares 20년+ 미국 국채 ETF 종가 (야후 파이낸스). 금리와 반대로 움직임", 2),
    "qlta": ("Aaa-A 회사채 ETF (QLTA)", "USD", "채권", "iShares Aaa-A 등급 회사채 ETF 종가 (야후 파이낸스). 참고 차트(S&P 500 vs AAA 회사채)에 쓰인 ETF", 2),
    "corr_btc_tlt_3m": ("BTC-장기국채 상관계수 (3개월)", "", "채권", "비트코인과 TLT의 일간 수익률 상관계수, 최근 60거래일. +1이면 같이 움직임, -1이면 반대, 0 근처면 무관. 그날까지의 데이터만 사용", 2),
    "corr_btc_tlt_1y": ("BTC-장기국채 상관계수 (1년)", "", "채권", "비트코인과 TLT의 일간 수익률 상관계수, 최근 250거래일", 2),
    "corr_btc_qlta_3m": ("BTC-우량회사채 상관계수 (3개월)", "", "채권", "비트코인과 QLTA의 일간 수익률 상관계수, 최근 60거래일", 2),
    "spx": ("S&P 500", "pt", "주식·기업", "S&P 500 지수 종가 (야후 파이낸스). 주말·휴일은 직전 값", 0),
    "ixic": ("나스닥", "pt", "주식·기업", "나스닥 종합지수 종가 (야후 파이낸스, 1971~). 주말·휴일은 직전 값", 0),
    "soxx": ("SOXX", "$", "주식·기업", "iShares 반도체 ETF 종가 (야후 파이낸스, 2001~, 분배금 미반영). 주말·휴일은 직전 값", 2),
    "corp_curve": ("회사채 금리차 (10년-2년)", "%p", "주식·기업", "미 재무부 HQM 우량 회사채 금리곡선의 10년 - 2년 (월간). 오르면 기업 자금 사정이 풀리고, 내리면 빡빡해짐. 영상에선 약 1년 반 뒤 기업이익을 앞서 보여준다고 함. 발표 시차를 고려해 해당 월 다음 달 15일부터 반영", 2),
    "profit_yoy": ("미국 기업이익 증가율 (1년)", "%", "주식·기업", "미국 기업이익(세후, FRED CP) 1년 전 분기 대비 증가율. 발표가 늦어 분기 끝 + 60일부터 반영", 1),
    "debt_mcap": ("기업 부채 ÷ 시가총액", "%", "주식·기업", "미국 비금융기업 부채 ÷ 주식 시가총액 (연준 Z.1, FRED NCBCMDPMVCE, 분기). 2002·2009년엔 50% 안팎, 지금은 역사적으로 낮음. 분기 끝 + 70일부터 반영", 1),
    "corr_btc_10y_3m": ("BTC-10년물 금리 상관계수 (3개월)", "", "채권", "비트코인 일간 수익률과 10년물 금리 일간 변화의 상관계수, 최근 60거래일. 마이너스면 '금리 오르면 비트코인 약세'", 2),
    "liq_risk": ("유동성 리스크 (자체 근사치)", "", "유동성(매크로)", "코웬(ITC) 지표가 아닌 자체 근사치. 순유동성 1년 변화가 과거(그날까지의 데이터만 사용) 중 얼마나 나쁜 편인지를 0~1로 표시. 1에 가까울수록 유동성이 빡빡함", 2),
}


def sma(arr, n):
    out, s, q = [None] * len(arr), 0.0, []
    for i, v in enumerate(arr):
        if v is None:
            out[i] = None
            continue
        q.append(v)
        s += v
        if len(q) > n:
            s -= q.pop(0)
        if len(q) == n:
            out[i] = s / n
    return out


def ema(arr, n):
    """지수이동평균. None은 건너뛰고 직전 값 유지(그날은 None)"""
    out, k, e = [None] * len(arr), 2 / (n + 1), None
    for i, v in enumerate(arr):
        if v is None:
            continue
        e = v if e is None else e + k * (v - e)
        out[i] = e
    return out


def rsi_wilder(arr, n=14):
    """와일더 RSI(0~100). 값이 끊기면(None) 그 날은 None, 다음 값과 직전 값으로 이어서 계산"""
    out, prev, ag, al, cnt, gs, ls = [None] * len(arr), None, None, None, 0, 0.0, 0.0
    for i, v in enumerate(arr):
        if v is None:
            continue
        if prev is not None:
            ch = v - prev
            g, l = max(ch, 0.0), max(-ch, 0.0)
            if ag is None:
                cnt += 1
                gs += g
                ls += l
                if cnt == n:
                    ag, al = gs / n, ls / n
            else:
                ag, al = (ag * (n - 1) + g) / n, (al * (n - 1) + l) / n
            if ag is not None:
                out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
        prev = v
    return out


def pct_change(arr, n):
    return [((arr[i] / arr[i - n] - 1) * 100) if i >= n and arr[i] is not None and arr[i - n] not in (None, 0) else None
            for i in range(len(arr))]


def export(con):
    rows = con.execute("SELECT metric, date, value FROM obs").fetchall()
    raw = {}
    for m, d, v in rows:
        raw.setdefault(m, {})[d] = v
    if "price" not in raw:
        print("가격 데이터가 없어서 내보내기를 건너뜀")
        return
    start = min(raw["price"])
    end = max(max(v) for v in raw.values())
    dates, d = [], datetime.strptime(start, "%Y-%m-%d").date()
    endd = datetime.strptime(end, "%Y-%m-%d").date()
    while d <= endd:
        dates.append(ds(d))
        d += timedelta(days=1)
    col = lambda m: [raw.get(m, {}).get(x) for x in dates]

    S = {m: col(m) for m in ["price", "mvrv", "fng", "funding", "oi_usd", "ls_global", "ls_top", "active_addr",
                              "tx_count", "hashrate", "exch_supply", "sopr", "sth_mvrv", "lth_mvrv", "etf_flow",
                              "supply_loss", "dvol", "opt_pc_oi", "opt_pc_vol", "opt_call_oi", "opt_put_oi",
                              "opt_skew25_30d", "opt_skew25_7d", "opt_atm_iv_30d", "opt_atm_iv_7d", "opt_maxpain_near", "opt_maxpain_gap",
                              "opt_pc_near", "opt_oi_usd"]}
    S["supply_loss_pct"] = [100 - v if v is not None else None for v in col("supply_profit_pct")]
    price, mcap, mvrv, supply = S["price"], col("mcap"), S["mvrv"], col("supply")

    # 실현시총 = 시총 / MVRV  → 실현가격, NUPL, MVRV-Z (확장 표준편차 = 미래 데이터 미사용)
    rc = [mc / mv if mc and mv else None for mc, mv in zip(mcap, mvrv)]
    S["realized_price"] = [r / s if r and s else None for r, s in zip(rc, supply)]
    S["nupl"] = [1 - 1 / mv if mv else None for mv in mvrv]
    z, n, mean, m2 = [], 0, 0.0, 0.0
    for mc, r in zip(mcap, rc):
        if mc is None or r is None:
            z.append(None)
            continue
        n += 1
        delta = mc - mean
        mean += delta / n
        m2 += delta * (mc - mean)
        sd = math.sqrt(m2 / n) if n > 1 else 0
        z.append((mc - r) / sd if n >= 365 and sd > 0 else None)
    S["mvrv_z"] = z

    ma200 = sma(price, 200)
    S["mayer"] = [p / m if p and m else None for p, m in zip(price, ma200)]
    ath, dd = 0, []
    for p in price:
        if p is None:
            dd.append(None)
            continue
        ath = max(ath, p)
        dd.append((p / ath - 1) * 100)
    S["drawdown"] = dd
    S["ret_30d"] = pct_change(price, 30)

    iss = col("issuance_usd")
    iss365 = sma(iss, 365)
    S["puell"] = [a / b if a and b else None for a, b in zip(iss, iss365)]
    h30, h60 = sma(S["hashrate"], 30), sma(S["hashrate"], 60)
    S["hash_ribbon"] = [a / b if a and b else None for a, b in zip(h30, h60)]

    ein, eout = col("exch_in"), col("exch_out")
    S["exch_netflow"] = [a - b if a is not None and b is not None else None for a, b in zip(ein, eout)]
    nf7 = sma(S["exch_netflow"], 7)
    S["exch_netflow_7d"] = [v * 7 if v is not None else None for v in nf7]
    S["exch_supply_chg_30d"] = pct_change(S["exch_supply"], 30)

    f7 = sma(S["funding"], 7)
    S["funding_7d"] = f7
    S["oi_chg_7d"] = pct_change(S["oi_usd"], 7)
    # 전체 거래소 선물 미결제약정·추정 레버리지 비율 (2026-12-10)
    # bitcoin-data.com 원천 합계는 거래소 몇 곳이 빠진 날(예: 2026-09-18~19 바이낸스 없음) 반토막이 남
    # → 거래소별로 '앞뒤로 값이 있는 7일 이하 공백'만 직전 값으로 채운 뒤 다시 더함. 끝부분 공백·긴 공백은 채우지 않음
    def fill_gaps(arr, max_gap=7):
        out, i, n = list(arr), 0, len(arr)
        while i < n:
            if out[i] is None and i > 0 and out[i - 1] is not None:
                j = i
                while j < n and arr[j] is None:
                    j += 1
                if j < n and j - i <= max_gap:
                    for t in range(i, j):
                        out[t] = out[i - 1]
                i = j
            else:
                i += 1
        return out

    oi_keys = sorted({m[7:] for m in raw if m.startswith("oi_fut_") and m != "oi_fut_total"})
    oi_ex = {k: fill_gaps(col("oi_fut_" + k)) for k in oi_keys}
    oi_tot_raw = col("oi_fut_total")
    S["oi_all_usd"] = [sum(oi_ex[k][i] or 0 for k in oi_keys) if oi_tot_raw[i] is not None else None for i in range(len(dates))]
    # 거래소 보유량이 하루 늦게 오면 최대 3일만 직전 값으로 채움
    exs, last_ex, gap = [], None, 99
    for v in S["exch_supply"]:
        if v is not None:
            last_ex, gap = v, 0
        else:
            gap += 1
        exs.append(last_ex if gap <= 3 else None)
    S["elr"] = [o / p / e if o and p and e else None for o, p, e in zip(S["oi_all_usd"], price, exs)]
    # 거래소별 구성(쌓은 그래프용): 큰 6곳 + 나머지 '기타', 단위 십억 달러
    oi_mix = None
    oi_i0 = next((i for i, v in enumerate(S["oi_all_usd"]) if v is not None), None)
    if oi_i0 is not None:
        OI_MAIN = [("binance", "바이낸스"), ("bybit", "바이비트"), ("okx", "OKX"), ("bitget", "비트겟"), ("deribit", "Deribit"), ("gateIo", "Gate")]
        main = [(oi_ex.get(k) or col("oi_fut_" + k))[oi_i0:] for k, _ in OI_MAIN]
        tot = S["oi_all_usd"][oi_i0:]
        last_i = max(i for i, v in enumerate(tot) if v is not None)
        rows = [[None if a[i] is None else round(a[i] / 1e9, 3) for a in main] for i in range(last_i + 1)]
        other = [None if tot[i] is None else round(max(0.0, tot[i] - sum(a[i] or 0 for a in main)) / 1e9, 3) for i in range(last_i + 1)]
        oi_mix = {"start": dates[oi_i0], "names": [n for _, n in OI_MAIN] + ["기타"],
                  "v": [[r[j] for r in rows] for j in range(len(OI_MAIN))] + [other]}

    # 순유동성: 주간·일간 데이터를 날짜별로 마지막 값으로 채운 뒤 계산 (세 값이 모두 있는 날부터)
    def ffill(m):
        src, last, out = raw.get(m, {}), None, []
        for x in dates:
            last = src.get(x, last)
            out.append(last)
        return out

    fa, rrp, tga = ffill("fed_assets"), ffill("rrp"), ffill("tga")
    # 단위: WALCL·WTREGEN 백만 달러, RRPONTSYD 십억 달러 → 조 달러
    S["net_liq"] = [(a - r * 1000 - t) / 1e6 if None not in (a, r, t) else None for a, r, t in zip(fa, rrp, tga)]
    S["net_liq_chg_1y"] = pct_change(S["net_liq"], 365)
    # 유동성 리스크(자체): 1년 변화율의 확장 백분위를 뒤집음(그날까지 데이터만 → 백테스트에 미래 안 섞임)
    import bisect
    seen, risk = [], []
    for v in S["net_liq_chg_1y"]:
        if v is None:
            risk.append(None)
            continue
        bisect.insort(seen, v)
        risk.append(1 - bisect.bisect_left(seen, v) / (len(seen) - 1) if len(seen) >= 365 else None)
    S["liq_risk"] = risk

    # 확장 백분위(0~1): 그날까지 쌓인 값 중 몇 % 위치인지 (미래 데이터 미사용)
    def exp_pct(arr, min_n):
        seen, out = [], []
        for v in arr:
            if v is None:
                out.append(None)
                continue
            bisect.insort(seen, v)
            out.append(bisect.bisect_left(seen, v) / (len(seen) - 1) if len(seen) >= min_n else None)
        return out

    # 고래: 1,000 BTC 이상 주소 수 (bitcoin-data.com, 2022-12~ 이후 매일 쌓임)
    w1, w10 = col("whale_1k"), col("whale_10k")
    S["whale_addr"] = [a + b if a is not None and b is not None else None for a, b in zip(w1, w10)]
    S["whale_chg_30d"] = pct_change(S["whale_addr"], 30)

    # 고래 활동 점수(자체, 0~1): '지금 고래 움직임이 과거에 비해 얼마나 이례적인가'
    # 입력마다 최근 7일 평균 ÷ 1년 평균(또는 30일 변화 크기)를 구하고, 그 값이 과거(그날까지) 중 몇 % 위치인지 → 0~1
    # 구성 점수 = 입력 점수 평균, 종합 점수 = 있는 구성 점수 평균(2개 이상일 때)
    def vs_avg(arr, n=365):   # 최근 7일 평균 ÷ 1년 평균 (주말마다 거래가 줄어드는 요일 효과 제거)
        w, m = sma(arr, 7), sma(arr, n)
        return [a / b if a is not None and b else None for a, b in zip(w, m)]

    def absv(arr):
        return [abs(v) if v is not None else None for v in arr]

    txv, ntx = col("bc_txvol_usd"), col("bc_ntx")
    avg_tx = [a / b if a is not None and b else None for a, b in zip(txv, ntx)]
    netabs = absv(S["exch_netflow"])
    s1k, s10k = col("whale_sply_1k"), col("whale_sply_10k")
    wsply = [a + b if a is not None and b is not None else None for a, b in zip(s1k, s10k)]
    W_IN = {   # 구성 → [(입력 이름, 점수 배열)]
        "whale_tx": [("온체인 거래액 (7일 평균 ÷ 1년 평균)", exp_pct(vs_avg(txv), 365)),
                     ("평균 거래 크기 (7일 평균 ÷ 1년 평균)", exp_pct(vs_avg(avg_tx), 365))],
        "whale_exch": [("거래소 입금량 (7일 평균 ÷ 1년 평균)", exp_pct(vs_avg(ein), 365)),
                       ("거래소 출금량 (7일 평균 ÷ 1년 평균)", exp_pct(vs_avg(eout), 365)),
                       ("거래소 순유입 크기 (7일 평균 ÷ 1년 평균)", exp_pct(vs_avg(netabs), 365))],
        "whale_age": [("코인 데이 소멸 CDD (7일 평균 ÷ 1년 평균)", exp_pct(vs_avg(col("cdd")), 365)),
                      ("VDD 배수", exp_pct(col("vdd_mult"), 365))],
        "whale_hold": [("1,000 BTC+ 보유량 30일 변화 크기", exp_pct(absv(pct_change(wsply, 30)), 180)),
                       ("1,000 BTC+ 주소 수 30일 변화 크기", exp_pct(absv(S["whale_chg_30d"]), 180))],
    }
    for comp, ins in W_IN.items():
        out_c = []
        for vals in zip(*[a for _, a in ins]):
            got = [v for v in vals if v is not None]
            out_c.append(sum(got) / len(got) if got else None)
        S[comp] = out_c
    ws = []
    for vals in zip(*[S[c] for c in W_IN]):
        got = [v for v in vals if v is not None]
        ws.append(sum(got) / len(got) if len(got) >= 2 else None)
    S["whale_score"] = ws
    whale_inputs = {c: [[name, [None if v is None else round(v, 3) for v in arr]] for name, arr in ins]
                    for c, ins in W_IN.items()}

    # 온체인 리스크 지수(자체): MVRV Z·메이어·퓨엘·이익 공급 비율의 확장 백분위 평균 × 100
    parts = [exp_pct(S["mvrv_z"], 365), exp_pct(S["mayer"], 365), exp_pct(S["puell"], 365),
             exp_pct(col("supply_profit_pct"), 365)]
    ori = []
    for vals in zip(*parts):
        got = [v for v in vals if v is not None]
        ori.append(sum(got) / len(got) * 100 if len(got) >= 3 else None)
    S["onchain_risk"] = ori

    # ── 종합 온체인 리스크(자체, 0~1) — 2026-12-07 추가 ('On-Chain Metrics Historical Risk' 방식의 내 버전)
    # 지표 9개를 각각 '최근 4년(1,460일) 안에서 몇 % 위치인지'(그날까지의 값만 사용)로 0~1 위험도로 바꾸고 평균.
    # 4년 창을 쓰는 이유: 서모캡·RHODL처럼 시간이 갈수록 수준이 변하는 지표도 한 사이클 안에서 비교되게.
    from collections import deque

    def roll_pct(arr, win=1460, min_n=365):
        seen, q, out = [], deque(), []
        for v in arr:
            if v is None:
                out.append(None)
                continue
            q.append(v)
            bisect.insort(seen, v)
            if len(q) > win:
                seen.pop(bisect.bisect_left(seen, q.popleft()))
            out.append(bisect.bisect_left(seen, v) / (len(seen) - 1) if len(seen) >= min_n else None)
        return out

    def ffill_n(arr, n=10):   # 1주 지연 지표가 마지막 며칠 비어도 종합 값이 끊기지 않게, 최대 n일만 직전 값으로 채움
        out, last, age = [], None, 0
        for v in arr:
            if v is not None:
                last, age = v, 0
            else:
                age += 1
            out.append(last if age <= n else None)
        return out

    fee_usd = [f * p if f is not None and p else None for f, p in zip(col("fee_btc"), price)]
    f7, f365 = sma(fee_usd, 7), sma(fee_usd, 365)
    # 터미널 가격 = 21 × Σ(CDD × 그날 가격) ÷ (유통량 × 제네시스 이후 일수)  (이전가격 Transferred Price × 2,100만/100만)
    genesis = datetime(2009, 1, 3).date()
    cdd_raw, cum, tp = raw.get("cdd", {}), 0.0, []
    for x, p, s_ in zip(dates, price, ffill_n(supply, 5)):
        cum += (cdd_raw.get(x) or 0) * (p or 0)
        age = (datetime.strptime(x, "%Y-%m-%d").date() - genesis).days
        tp.append(21 * cum / (s_ * age) if s_ and cum > 0 else None)
    S["terminal_price"] = tp
    # CVDD = Σ(CDD × 그날 가격) ÷ (제네시스 이후 일수 × 6,000,000) — 2026-12-10 추가. 위 터미널 가격과 같은 누적 합(cum)
    cum, cv = 0.0, []
    for x, p in zip(dates, price):
        cum += (cdd_raw.get(x) or 0) * (p or 0)
        age = (datetime.strptime(x, "%Y-%m-%d").date() - genesis).days
        cv.append(cum / (age * 6e6) if cum > 0 else None)
    S["cvdd"] = cv
    S["cvdd_mult"] = [p / c if p and c else None for p, c in zip(price, cv)]
    # 서모캡 = 채굴자가 지금까지 받은 돈 누적(블록 보상 + 수수료, USD)
    th, thc = 0.0, []
    for a, f in zip(iss, fee_usd):
        th += (a or 0) + (f or 0)
        thc.append(th if th > 0 else None)
    S["thermocap"] = thc
    S["mctc"] = [m / t if m and t else None for m, t in zip(mcap, thc)]
    S["rctc"] = [r / t if r and t else None for r, t in zip(rc, thc)]
    # RHODL 근사 = (1주 미만 공급 × 최근 7일 평균가) ÷ (1~2년 공급 × 1~2년 전 평균가) × 제네시스 이후 일수
    # 원래 RHODL은 구간별 '실현가치'를 쓰지만 무료로 없어서, 구간의 매수가를 그 기간 평균 가격으로 근사.
    hw1, hw12 = ffill_n(col("hw_1w"), 7), ffill_n(col("hw_1y2y"), 7)
    p7, p365 = sma(price, 7), sma(price, 365)
    rh = []
    for i, x in enumerate(dates):
        po = p365[i - 365] if i >= 365 else None
        if hw1[i] and hw12[i] and p7[i] and po:
            rh.append(hw1[i] * p7[i] / (hw12[i] * po) * (datetime.strptime(x, "%Y-%m-%d").date() - genesis).days)
        else:
            rh.append(None)
    S["rhodl_approx"] = rh
    RISK = [   # (key, 이름, 원값 배열, 원값 설명)
        ("puell", "퓨엘 배수", S["puell"], "일 채굴수익 ÷ 365일 평균"),
        ("mvrv", "MVRV", mvrv, "시총 ÷ 실현시총"),
        ("mvrv_z", "MVRV Z-Score", S["mvrv_z"], "(시총-실현시총) ÷ 시총 표준편차"),
        ("fee_mult", "수수료", [a / b if a and b else None for a, b in zip(f7, f365)], "수수료(USD) 7일 평균 ÷ 1년 평균"),
        ("tp_ratio", "터미널 가격", [p / t if p and t else None for p, t in zip(price, tp)], "가격 ÷ 터미널 가격"),
        ("mctc", "MCTC", S["mctc"], "시총 ÷ 서모캡"),
        ("rctc", "mCTC (대체: 실현시총 ÷ 서모캡)", S["rctc"], "실현시총 ÷ 서모캡 (채굴자 보유 시총은 무료 데이터가 없어 대체)"),
        ("rhodl_approx", "RHODL (근사)", rh, "1주 미만 보유 가치 ÷ 1~2년 보유 가치 × 시장 나이"),
        ("spl", "이익/손실 공급", col("supply_profit_pct"), "이익 중인 공급 비율(%)"),
    ]
    risk_scores = {}
    for k, _, arr, _ in RISK:
        risk_scores[k] = roll_pct(ffill_n(arr, 10))
    cr = []
    for vals in zip(*risk_scores.values()):
        got = [v for v in vals if v is not None]
        cr.append(sum(got) / len(got) if len(got) >= 5 else None)
    S["risk_composite"] = cr
    # 원값: 이미 series에 있는 지표는 그 키 이름만, 없는 것(수수료 배수·가격÷터미널·이익 공급 %)만 배열로 (data.js 크기 줄이기)
    risk_inputs = [[k, nm, desc, [None if v is None else round(v, 3) for v in risk_scores[k]],
                    k if k in META else [None if v is None else float(f"{v:.4g}") for v in ffill_n(arr, 10)]] for k, nm, arr, desc in RISK]

    # ── 기술적 종합 지수(자체, 0~1) — 2026-12-10 추가 (docs/intent/261210_기술적_종합지수.md)
    # 가격 보조지표 7개를 각각 '비트코인 과거 전체(그날까지의 값만) 중 몇 % 위치인지'(확장 백분위)로 0~1로 바꾸고 평균.
    # 0 = 과매도·공포, 1 = 과매수·탐욕. 고정 기준선(RSI 30/70)은 쓰지 않음.
    ma50 = sma(price, 50)
    sma20 = sma(price, 20)
    pb = []   # 볼린저 %B(20일, 2σ)
    for i, p in enumerate(price):
        m = sma20[i]
        if m is None or p is None:
            pb.append(None)
            continue
        win = [v for v in price[i - 19:i + 1] if v is not None]
        sd = math.sqrt(sum((v - m) ** 2 for v in win) / len(win))
        pb.append((p - (m - 2 * sd)) / (4 * sd) if sd > 0 else None)
    # 주봉(월~일, UTC): 지난 주들의 마감 가격 + 이번 주는 오늘 가격을 마감으로 보고 계산(그날까지 값만)
    wk_rsi, wk_ma = [], []
    wcl, ag, al, gs, ls_, cnt, cur_wk, last_p = [], None, None, 0.0, 0.0, 0, None, None
    for x, p in zip(dates, price):
        wk = datetime.strptime(x, "%Y-%m-%d").date().isocalendar()[:2]
        if cur_wk is not None and wk != cur_wk and last_p is not None:   # 지난 주 마감 확정 → RSI 상태 갱신
            if wcl:
                ch = last_p - wcl[-1]
                g, l = max(ch, 0.0), max(-ch, 0.0)
                if ag is None:
                    cnt += 1; gs += g; ls_ += l
                    if cnt == 14:
                        ag, al = gs / 14, ls_ / 14
                else:
                    ag, al = (ag * 13 + g) / 14, (al * 13 + l) / 14
            wcl.append(last_p)
        cur_wk = wk
        if p is None:
            wk_rsi.append(None); wk_ma.append(None)
            continue
        last_p = p
        r = None
        if ag is not None and wcl:   # 이번 주 진행 중 값으로 한 걸음 더
            ch = p - wcl[-1]
            g, l = max(ch, 0.0), max(-ch, 0.0)
            a2, l2 = (ag * 13 + g) / 14, (al * 13 + l) / 14
            r = 100.0 if l2 == 0 else 100 - 100 / (1 + a2 / l2)
        wk_rsi.append(r)
        wk_ma.append((p / ((sum(wcl[-199:]) + p) / 200) - 1) * 100 if len(wcl) >= 199 else None)
    vol = col("volume_usd")
    v7, v30 = sma(vol, 7), sma(vol, 30)
    gap = lambda m: [(p / a - 1) * 100 if p and a else None for p, a in zip(price, m)]
    TECH = [   # (key, 이름, 원값 배열, 원값 설명)
        ("ma200_gap", "200일 이동평균 이격도", gap(ma200), "가격 ÷ 200일 이동평균 - 1 (%)"),
        ("ma50_gap", "50일 이동평균 이격도", gap(ma50), "가격 ÷ 50일 이동평균 - 1 (%)"),
        ("rsi14", "RSI (14일)", rsi_wilder(price, 14), "와일더 RSI, 0~100"),
        ("bb_pctb", "볼린저 %B (20일)", pb, "(가격 - 하단) ÷ (상단 - 하단). 밴드 = 20일 평균 ± 2 표준편차"),
        ("rsi14w", "주봉 RSI (14주)", wk_rsi, "주봉 마감 가격의 와일더 RSI(이번 주는 오늘 가격으로)"),
        ("ma200w_gap", "200주 이동평균 이격도", wk_ma, "가격 ÷ 200주 이동평균 - 1 (%)"),
        ("vol_ratio", "거래량 (7일 평균 ÷ 30일 평균)", [a / b if a is not None and b else None for a, b in zip(v7, v30)], "거래소 현물 거래량(USD) 7일 평균 ÷ 30일 평균. 1보다 크면 평소보다 거래가 많음 (Coin Metrics, 2010-07~)"),
    ]
    tech_scores = {k: exp_pct(arr, 365) for k, _, arr, _ in TECH}
    tc = []
    for vals in zip(*tech_scores.values()):
        got = [v for v in vals if v is not None]
        tc.append(sum(got) / len(got) if len(got) >= 5 else None)
    S["tech_composite"] = tc
    tech_inputs = [[k, nm, desc, [None if v is None else round(v, 3) for v in tech_scores[k]],
                    [None if v is None else float(f"{v:.4g}") for v in arr]] for k, nm, arr, desc in TECH]

    # 연준 기준금리: 범위 상단(2008-12-16~), 그 전은 단일 목표금리
    tu, told = ffill("fed_tar_u"), ffill("fed_tar_old")
    S["fed_rate"] = [u if u is not None else o for u, o in zip(tu, told)]
    fr = S["fed_rate"]
    S["fed_rate_chg_1y"] = [fr[i] - fr[i - 365] if i >= 365 and fr[i] is not None and fr[i - 365] is not None else None
                            for i in range(len(fr))]

    # 채권: 거래일 값은 주말·휴일에 직전 값으로 채움(차트·조건 분석용)
    for m in ["us10y", "us2y", "aaa_yield", "baa_spread", "tlt", "qlta"]:
        S[m] = ffill(m)
    S["t10y2y"] = [a - b if a is not None and b is not None else None for a, b in zip(S["us10y"], S["us2y"])]
    # 테더 도미넌스(%) = USDT 시총 ÷ 전체 암호화폐 시총 (둘 다 그날 값이 있을 때만)
    um, tm = raw.get("usdt_mcap", {}), raw.get("total_mcap", {})
    S["usdt_dom"] = [um[x] / tm[x] * 100 if x >= USDT_DOM_START and x in um and x in tm and tm[x] else None for x in dates]
    # 스테이블코인 비율 = BTC 시총 ÷ 스테이블코인 시총 (2026-12-08). DefiLlama 초기값은 USDT도 덜 잡혀 있어 USDT 시총과 비교해 큰 값 사용
    sm = raw.get("stable_mcap", {})
    stab = [max(sm.get(x) or 0, um.get(x) or 0) if x >= USDT_DOM_START else 0 for x in dates]
    S["stable_ratio"] = [mc / st if mc and st else None for mc, st in zip(mcap, stab)]
    S["stable_ratio_rsi"] = rsi_wilder(S["stable_ratio"], 14)
    S["stable_ratio_rsi_ema"] = ema(S["stable_ratio_rsi"], 14)
    S["stable_ratio_rsi_sig"] = ema(S["stable_ratio_rsi_ema"], 9)

    # 롤링 상관계수: 채권 거래일끼리 수익률을 맞춰 계산(비트코인도 같은 두 날짜 사이 수익률).
    # 그 거래일에 값을 적고 다음 거래일 전까지 그대로 채움. 그날까지의 데이터만 사용.
    def rolling_corr(other, window, kind="ret"):
        src = raw.get(other, {})
        out, last, prev, xs, ys = [None] * len(dates), None, None, [], []
        for i, x in enumerate(dates):
            b, p = src.get(x), price[i]
            if b is not None and p and (kind != "ret" or b > 0):
                if prev is not None:
                    pb, pp = prev
                    xs.append(math.log(p / pp))
                    ys.append(math.log(b / pb) if kind == "ret" else b - pb)
                    if len(xs) > window:
                        xs.pop(0); ys.pop(0)
                    if len(xs) == window:
                        mx, my = sum(xs) / window, sum(ys) / window
                        sxy = sum((a - mx) * (c - my) for a, c in zip(xs, ys))
                        sxx = sum((a - mx) ** 2 for a in xs)
                        syy = sum((c - my) ** 2 for c in ys)
                        last = sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None
                prev = (b, p)
            out[i] = last
        return out

    S["corr_btc_tlt_3m"] = rolling_corr("tlt_adj", 60)
    S["corr_btc_tlt_1y"] = rolling_corr("tlt_adj", 250)
    S["corr_btc_qlta_3m"] = rolling_corr("qlta_adj", 60)
    S["corr_btc_10y_3m"] = rolling_corr("us10y", 60, kind="diff")

    # 주식·기업 (영상 지표) — 월간·분기 값은 '발표된 뒤'부터 쓰도록 날짜를 미뤄서 채움(백테스트에 미래 안 섞이게)
    S["spx"] = ffill("spx")
    S["ixic"] = ffill("ixic")   # 2026-11-27 추가 (조건 분석 수익률 대상·채권 카드)
    S["soxx"] = ffill("soxx")

    def shift_month(d, months, days=0):
        y, m = int(d[:4]), int(d[5:7]) + months
        y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
        return ds(datetime(y, m, 1).date() + timedelta(days=days))

    def lagged(src, months, days):
        moved = {shift_month(d, months, days): v for d, v in src.items()}
        last, out = None, []
        for x in dates:
            last = moved.get(x, last)
            out.append(last)
        return out

    h10, h2 = raw.get("hqm_10y", {}), raw.get("hqm_2y", {})
    S["corp_curve"] = lagged({d: h10[d] - h2[d] for d in h10 if d in h2}, 1, 14)
    cp = raw.get("corp_profit", {})
    cp_yoy = {}
    for d, v in cp.items():
        prev = cp.get(f"{int(d[:4]) - 1}{d[4:]}")
        if prev:
            cp_yoy[d] = (v / prev - 1) * 100
    S["profit_yoy"] = lagged(cp_yoy, 3, 60)
    S["debt_mcap"] = lagged(raw.get("debt_mcap", {}), 3, 70)
    export_macro(raw, cp_yoy)

    def rnd(v, k):
        if v is None:
            return None
        if abs(v) >= 1000:
            return round(v)
        return float(f"{v:.6g}")

    series = {k: [rnd(v, k) for v in S[k]] for k in META if k in S and any(v is not None for v in S[k])}
    out = {
        "updated": datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M (KST)"),
        "dates": dates,
        "meta": {k: dict(zip(["label", "unit", "group", "desc", "dp"], META[k])) for k in series},
        "series": series,
        # 실제 마지막 관측일 (주식은 ffill로 끝까지 채워져 있어서, 수익률 계산은 이 날까지만)
        "whale_inputs": whale_inputs,   # 고래 활동 점수 입력별 점수(카드 표용)
        "risk_inputs": risk_inputs,     # 종합 온체인 리스크 구성 지표: [key, 이름, 설명, 0~1 점수 배열, 원값 배열]
        "tech_inputs": tech_inputs,     # 기술적 종합 지수 구성 지표: 같은 형식
        "oi_mix": oi_mix,               # 거래소별 선물 미결제약정 구성 {start, names, v: [거래소별 일간 배열(십억 달러)]}
        "lastobs": {k: max(raw[k]) for k in ("price", "spx", "ixic", "soxx") if raw.get(k)},
    }
    with open(JS_PATH, "w", encoding="utf-8") as f:
        f.write("window.BTC_DATA = ")
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    print(f"내보내기 완료: {JS_PATH}  ({len(dates)}일 × {len(series)}개 지표, {os.path.getsize(JS_PATH)//1024}KB)")


MACRO_PATH = os.path.join(DATA_DIR, "macro.js")


def export_macro(raw, cp_yoy):
    """장기 월간 데이터(1945~) → data/macro.js. 영상처럼 수십 년 차트를 그리기 위한 것.
    날짜는 관측 월 기준(발표 시차 미반영 — 그림 보기용)."""
    def monthly_last(src):   # 일간 → 월말 값
        out = {}
        for d in sorted(src):
            out[d[:7]] = src[d]
        return out

    def monthly_mean(src):   # 일간 → 월평균
        acc = {}
        for d, v in src.items():
            acc.setdefault(d[:7], []).append(v)
        return {m: sum(a) / len(a) for m, a in acc.items()}

    def quarterly(src):      # 분기 첫 달 값 → 그 분기 3개월에 채움
        out = {}
        for d, v in src.items():
            y, m = int(d[:4]), int(d[5:7])
            for k in range(3):
                out[f"{y}-{m + k:02d}"] = v
        return out

    def first_of_month(src):
        return {d[:7]: v for d, v in src.items()}

    h10, h2 = first_of_month(raw.get("hqm_10y", {})), first_of_month(raw.get("hqm_2y", {}))
    M = {
        "spx": monthly_last(raw.get("spx", {})),
        "btc": monthly_last(raw.get("price", {})),
        "qlta": monthly_last(raw.get("qlta", {})),
        "tlt": monthly_last(raw.get("tlt", {})),
        "aaa": first_of_month(raw.get("aaa_m", {})),
        "us10y": monthly_mean(raw.get("us10y", {})),
        "hqm_10y": h10,
        "hqm_2y": h2,
        "corp_curve": {m: h10[m] - h2[m] for m in h10 if m in h2},
        "profit_yoy": quarterly(cp_yoy),
        "debt_mcap": quarterly(raw.get("debt_mcap", {})),
    }
    start = "1945-01"
    end = max(max(v) for v in M.values() if v)
    months, y, m = [], 1945, 1
    while f"{y}-{m:02d}" <= end:
        months.append(f"{y}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    rnd = lambda v: None if v is None else (round(v, 2) if abs(v) >= 100 else float(f"{v:.5g}"))
    out = {"months": months, "series": {k: [rnd(v.get(x)) for x in months] for k, v in M.items()}}
    with open(MACRO_PATH, "w", encoding="utf-8") as f:
        f.write("window.MACRO_DATA = ")
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    print(f"장기 월간 데이터: {MACRO_PATH} ({len(months)}개월, {os.path.getsize(MACRO_PATH)//1024}KB)")


STOCKS_PATH = os.path.join(DATA_DIR, "stocks.js")
STOCKS = {  # roi.html 자산 선택용 (key: DB metric) — 2026-11-27 추가
    "ixic": {"name": "나스닥", "full": "나스닥 종합지수", "unit": "pt"},
    "spx": {"name": "S&P 500", "full": "S&P 500 지수", "unit": "pt"},
    "soxx": {"name": "SOXX", "full": "iShares 반도체 ETF (SOXX)", "unit": "$"},
    "eth": {"name": "이더리움", "full": "이더리움", "unit": "$", "crypto": True},  # 2026-11-29 추가 (Coin Metrics, 24시간 거래)
    # 도미넌스(%) — 2026-11-30 추가. th = 사이클 고점·바닥 자동 판정 기준(고점에서 몇 % 빠지면 하락장)
    "usdt_dom": {"name": "테더 도미넌스", "full": "테더 도미넌스 (USDT 시총 ÷ 전체 암호화폐 시총, Coin Metrics·CoinMarketCap)", "unit": "%", "crypto": True, "th": 0.3},
    "btc_dom": {"name": "비트코인 도미넌스", "full": "비트코인 도미넌스 (CoinMarketCap)", "unit": "%", "crypto": True, "th": 0.15},
    "eth_dom": {"name": "이더리움 도미넌스", "full": "이더리움 도미넌스 (ETH 시총 ÷ 전체 암호화폐 시총, Coin Metrics·CoinMarketCap)", "unit": "%", "crypto": True, "th": 0.3},
}


def export_stocks(con):
    """주식 지수·ETF 종가 → data/stocks.js. 날짜는 첫 거래일부터 하루 단위, 거래 없는 날은 null.
    (분배금 미반영 종가. 지수는 원래 배당 미포함)"""
    out = {"updated": datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M (KST)"), "assets": {}}
    for m, info in STOCKS.items():
        if m in ("usdt_dom", "eth_dom"):  # 저장된 값이 아니라 (USDT/ETH 시총 ÷ 전체 시총)으로 계산
            tm = dict(con.execute("SELECT date, value FROM obs WHERE metric='total_mcap'").fetchall())
            rows = [(d, v / tm[d] * 100) for d, v in con.execute("SELECT date, value FROM obs WHERE metric=? ORDER BY date", (m.replace("_dom", "_mcap"),)) if tm.get(d) and (m != "usdt_dom" or d >= USDT_DOM_START)]
        else:
            rows = con.execute("SELECT date, value FROM obs WHERE metric=? ORDER BY date", (m,)).fetchall()
        if not rows:
            continue
        d0 = datetime.strptime(rows[0][0], "%Y-%m-%d").date()
        n = (datetime.strptime(rows[-1][0], "%Y-%m-%d").date() - d0).days + 1
        arr = [None] * n
        for d, v in rows:
            arr[(datetime.strptime(d, "%Y-%m-%d").date() - d0).days] = round(v, 2)
        out["assets"][m] = dict(info, start=ds(d0), p=arr)
    # 연준 기준금리(상단, %) 전체 이력 — roi.html 기준점 차트 아래 금리 차트용 (2026-11-27 추가)
    # 2008-12-16부터 목표 범위 상단(DFEDTARU), 그 전은 단일 목표금리(DFEDTAR, 1982-09~). 하루 단위로 직전 값 채움
    fr = dict(con.execute("SELECT date, value FROM obs WHERE metric='fed_tar_old'").fetchall())
    fr.update(con.execute("SELECT date, value FROM obs WHERE metric='fed_tar_u'").fetchall())
    if fr:
        d0 = datetime.strptime(min(fr), "%Y-%m-%d").date()
        d1 = datetime.strptime(max(fr), "%Y-%m-%d").date()
        arr, last = [], None
        for k in range((d1 - d0).days + 1):
            last = fr.get(ds(d0 + timedelta(days=k)), last)
            arr.append(last)
        out["fed"] = {"name": "연준 기준금리 (상단)", "start": ds(d0), "p": arr}
    with open(STOCKS_PATH, "w", encoding="utf-8") as f:
        f.write("window.STOCK_DATA = ")
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    print(f"주식 가격(ROI용): {STOCKS_PATH} ({', '.join(out['assets'])}, {os.path.getsize(STOCKS_PATH)//1024}KB)")


# ---------------------------------------------------------------- main
def main():
    con = db()
    n = merge_options_backfill(con)
    if n:
        print(f"[OK]   옵션 과거치(체결 기준) 병합: {n}개 값")
    if "--export" not in sys.argv:
        for name, fn in [("Coin Metrics", fetch_coinmetrics), ("이더리움", fetch_eth), ("테더 도미넌스", fetch_usdt_dom), ("스테이블코인(DefiLlama)", fetch_stablecoins), ("공포탐욕", fetch_fng),
                         ("선물(바이낸스→OKX)", fetch_derivs), ("bitcoin-data.com", fetch_bgd), ("blockchain.com", fetch_blockchain), ("옵션(Deribit)", fetch_options),
                         ("연준 FRED", fetch_fred), ("야후 채권·주식", fetch_yahoo)]:
            try:
                msg = fn(con)
                con.commit()
                print(f"[OK]   {name}: {msg}")
            except Exception as e:  # 한 소스가 실패해도 나머지는 계속
                con.rollback()
                print(f"[실패] {name}: {type(e).__name__}: {e}")
        set_state(con, "last_run", datetime.now(timezone.utc).isoformat())
        con.commit()
    export(con)
    export_stocks(con)
    con.close()


if __name__ == "__main__":
    main()
