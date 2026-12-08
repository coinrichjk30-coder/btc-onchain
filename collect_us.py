"""미국 시장 상관 지표 수집기 (2026-12-08)

FRED·야후 파이낸스·쉴러 데이터(깃허브 사본)를 받아 data/us.js 를 만든다. us.html 이 읽는다.
추가 패키지 없음. 실행: python collect_us.py

- 일간 시리즈: {"start": 첫날, "v": [그날부터 하루 간격 값, 없는 날은 null]}
- 월간·분기 시리즈: {"pts": [[날짜, 값], ...]}
  날짜는 '발표되어 실제로 알 수 있게 된 날'로 늦춰 둔다(lag) → 백테스트에 미래 데이터가 안 섞임.
"""
import csv
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

UA = "us-market-notes/1.0"  # FRED는 'Mozilla'로 시작하는 UA 요청에 응답 없이 멈춤(2026-12-08 확인)
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "us.js")
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

# key: (야후 심볼, 이름)  — 수익률 계산용이라 분배금 반영 가격(adjclose) 사용
YAHOO = {
    "spx": ("^GSPC", "S&P 500"),
    "ixic": ("^IXIC", "나스닥 종합"),
    "soxx": ("SOXX", "반도체 ETF(SOXX)"),
    "qqq": ("QQQ", "나스닥100 ETF(QQQ)"),
    "spy": ("SPY", "S&P 500 ETF(SPY)"),
    "rsp": ("RSP", "S&P 500 동일가중(RSP)"),
    "iwm": ("IWM", "러셀2000(IWM)"),
    "xly": ("XLY", "경기소비재(XLY)"),
    "xlp": ("XLP", "필수소비재(XLP)"),
    "kre": ("KRE", "지역은행(KRE)"),
    "hyg": ("HYG", "하이일드 채권(HYG)"),
    "tlt": ("TLT", "미국채 20년+(TLT)"),
    "gold": ("GC=F", "금 선물"),
    "copper": ("HG=F", "구리 선물"),
    "dxy": ("DX-Y.NYB", "달러지수(DXY)"),
    "vix": ("^VIX", "VIX"),
    "vix3m": ("^VIX3M", "VIX 3개월"),
    "move": ("^MOVE", "MOVE(채권 변동성)"),
    "kospi": ("^KS11", "코스피"),  # Bravos 근거 추가 (2026-12-09)
}

# key: (FRED id, 이름, 발표 지연 일수, 배수)  — 지연은 날짜를 그만큼 늦춰 저장
FRED = {
    "t10y2y": ("T10Y2Y", "장단기 금리차 10년-2년", 0, 1),
    "t10y3m": ("T10Y3M", "장단기 금리차 10년-3개월", 0, 1),
    "dgs2": ("DGS2", "2년물 국채금리", 0, 1),
    "dgs10": ("DGS10", "10년물 국채금리", 0, 1),
    "fed_u": ("DFEDTARU", "기준금리 상단", 0, 1),
    "fed_t": ("DFEDTAR", "기준금리(2008 이전)", 0, 1),
    "baa10y": ("BAA10Y", "회사채 스프레드 Baa-10년", 0, 1),
    "hy": ("BAMLH0A0HYM2", "하이일드 스프레드", 0, 1),
    "dfii10": ("DFII10", "10년 실질금리(TIPS)", 0, 1),
    "walcl": ("WALCL", "연준 총자산", 1, 1),
    "tga": ("WTREGEN", "재무부 계좌(TGA)", 1, 1),
    "rrp": ("RRPONTSYD", "역레포", 0, 1000),  # 십억 → 백만 달러
    "wti": ("DCOILWTICO", "WTI 유가", 0, 1),
    "umcsent": ("UMCSENT", "미시간대 소비자심리", 28, 1),
    "sahm": ("SAHMREALTIME", "삼의 법칙 지표", 35, 1),
    "ic4wsa": ("IC4WSA", "신규 실업수당 청구(4주 평균)", 5, 1),
    "usrec": ("USREC", "경기침체(NBER)", 0, 1),  # 결과 확인·음영용이라 지연 없음
    "margin": ("BOGZ1FL663067003Q", "신용잔고(증권사 마진 대출)", 166, 1),
    "nfc_eq": ("NCBEILQ027S", "비금융기업 주식 시가총액", 166, 1),
    "gdp": ("GDP", "명목 GDP", 166, 1),
    # ── Bravos Research 근거에서 추가 (2026-12-09). 지연 = 그달·그 분기 첫날부터 발표일까지 대략 일수
    "cpi": ("CPIAUCSL", "소비자물가지수(CPI)", 45, 1),
    "m2": ("M2SL", "통화량 M2", 55, 1),
    "tb3": ("DTB3", "3개월 국채금리", 0, 1),
    "dgs30": ("DGS30", "30년물 국채금리", 0, 1),
    "cp": ("CP", "기업 세후 이익", 150, 1),
    "trucks": ("HTRUCKSSAAR", "대형 트럭 판매(연율)", 35, 1),
    "realinc": ("W875RX1", "실질 개인소득(이전소득 제외)", 60, 1),
    "gdpr": ("GDPC1", "실질 GDP", 120, 1),
    "houst": ("HOUST", "주택 착공", 48, 1),
    "sloos": ("DRTSCILM", "은행 대출기준 강화 비율(대기업 C&I)", 40, 1),
    "epu": ("USEPUINDXD", "경제정책 불확실성 지수(일간)", 0, 1),
    "jpy": ("DEXJPUS", "엔/달러 환율", 0, 1),
}


def get(url, timeout=60, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8")
        except Exception as e:  # 잠깐 막히면 다시
            last = e
            time.sleep(2 + 3 * i)
    raise last


def rnd(v):
    if v is None:
        return None
    a = abs(v)
    return round(v, 2 if a >= 100 else 4 if a >= 1 else 6)


def daily_series(pairs):
    """[(date, v)] → {start, v(하루 간격, 빈 날 null)}"""
    pairs = sorted((d, v) for d, v in pairs if v is not None)
    if not pairs:
        return None
    d0 = pairs[0][0]
    n = (pairs[-1][0] - d0).days + 1
    arr = [None] * n
    for d, v in pairs:
        arr[(d - d0).days] = rnd(v)
    return {"start": d0.isoformat(), "v": arr}


def pts_series(pairs, lag=0):
    # 늦춘 날짜가 오늘보다 뒤면 아직 알 수 없는 값 → 뺌
    today = date.today()
    return {"pts": [[(d + timedelta(days=lag)).isoformat(), rnd(v)] for d, v in sorted(pairs)
                    if v is not None and d + timedelta(days=lag) <= today]}


def fetch_yahoo(sym):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}"
           f"?period1=-1500000000&period2={int(time.time())}&interval=1d")
    r = json.loads(get(url))["chart"]["result"][0]
    ts = r.get("timestamp") or []
    close = r["indicators"]["quote"][0]["close"]
    adj = (r["indicators"].get("adjclose") or [{}])[0].get("adjclose") or close
    out = []
    for t, c, a in zip(ts, close, adj):
        v = a if a is not None else c
        if v is not None:
            out.append(((EPOCH + timedelta(seconds=t)).date(), float(v)))
    return out


def fetch_fred(sid, mult=1):
    rows = []
    for line in get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}").strip().splitlines()[1:]:
        d, _, v = line.partition(",")
        try:
            rows.append((date.fromisoformat(d), float(v) * mult))
        except ValueError:
            pass
    return rows


def fetch_shiller():
    """datasets/s-and-p-500 (쉴러 교수 데이터 사본, 월간 1871~): CAPE, 실적 기준 PER, 이익수익률."""
    txt = get("https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv")
    cape, pe, ey, px = [], [], [], []
    for r in csv.DictReader(io.StringIO(txt)):
        d = date.fromisoformat(r["Date"])
        try:
            if r["SP500"]:
                px.append((d, float(r["SP500"])))
            if r["PE10"]:
                cape.append((d, float(r["PE10"])))
            if r["Earnings"] and r["SP500"]:
                p = float(r["SP500"]) / float(r["Earnings"])
                pe.append((d, p))
                ey.append((d, 100 / p))
        except ValueError:
            pass
    return cape, pe, ey, px


def main():
    t0 = time.time()
    series, fails = {}, []
    for key, (sym, name) in YAHOO.items():
        try:
            s = daily_series(fetch_yahoo(sym))
            s.update(name=name, src=f"야후 파이낸스 {sym}")
            series[key] = s
            print(f"  {sym:10} {s['start']} ~ {len(s['v'])}일")
        except Exception as e:
            fails.append(f"{sym}: {e}")
            print(f"  {sym} 실패: {e}")
        time.sleep(0.4)

    raw = {}
    for key, (sid, name, lag, mult) in FRED.items():
        try:
            rows = fetch_fred(sid, mult)
            raw[key] = rows
            daily = len(rows) > 2 and (rows[-1][0] - rows[-2][0]).days <= 4 and lag == 0
            s = daily_series(rows) if daily else pts_series(rows, lag)
            s.update(name=name, src=f"FRED {sid}" + (f" (발표 지연 {lag}일 반영)" if lag else ""))
            series[key] = s
            print(f"  {sid:18} {rows[0][0]} ~ {rows[-1][0]}")
        except Exception as e:
            fails.append(f"{sid}: {e}")
            print(f"  {sid} 실패: {e}")
        time.sleep(0.4)

    # 버핏 지표 = 비금융기업 주식 시가총액(백만$) ÷ 명목 GDP(십억$) — 분기
    if "nfc_eq" in raw and "gdp" in raw:
        g = dict(raw["gdp"])
        bf = [(d, v / 1000 / g[d] * 100) for d, v in raw["nfc_eq"] if d in g]
        series["buffett"] = pts_series(bf, 166)
        series["buffett"].update(name="버핏 지표(시가총액÷GDP)", src="FRED NCBEILQ027S ÷ GDP (발표 지연 166일 반영)")

    try:
        cape, pe, ey, px = fetch_shiller()
        # 월평균 주가(1871~) — ROI 비교의 1920년대 등 오래된 사례용 (2026-12-09). 그달 평균이라 그달 1일 날짜로 둠
        series["spxm"] = pts_series(px, 0)
        series["spxm"].update(name="S&P 500 월평균(쉴러, 1871~)", src="쉴러 교수 데이터 SP500(월평균 주가)")
        series["cape"] = pts_series(cape, 30)
        series["cape"].update(name="쉴러 PER(CAPE)", src="쉴러 교수 데이터(datasets/s-and-p-500 사본, 발표 지연 30일 반영)")
        series["pe"] = pts_series(pe, 90)
        series["pe"].update(name="S&P 500 PER(실적 기준)", src="쉴러 교수 데이터, 주가÷12개월 이익 (이익 발표 지연 90일 반영)")
        series["ey"] = pts_series(ey, 90)
        series["ey"].update(name="S&P 500 이익수익률", src="쉴러 교수 데이터, 이익÷주가 (발표 지연 90일 반영)")
        print(f"  쉴러 CAPE ~ {cape[-1][0]}, PER ~ {pe[-1][0]}")
    except Exception as e:
        fails.append(f"shiller: {e}")
        print(f"  쉴러 데이터 실패: {e}")

    kst = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M (KST)")
    data = {"updated": kst, "fails": fails, "series": series}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("window.US_DATA = ")
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    print(f"완료: {OUT} ({os.path.getsize(OUT) / 1e6:.1f}MB, {time.time() - t0:.0f}초, 실패 {len(fails)}개)")


if __name__ == "__main__":
    main()
