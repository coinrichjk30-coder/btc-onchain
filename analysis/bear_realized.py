"""하락장별 실현 가격(Realized Price = 가격 / MVRV) 아래로 얼마나 내려갔나 → 현재 하락장 저점 추정.
실행: python analysis/bear_realized.py  (data/btc.db 사용)"""
import sqlite3, statistics as st
from datetime import date, timedelta
con = sqlite3.connect("data/btc.db")
def ser(m): return dict(con.execute("select date,value from obs where metric=?", (m,)))
P, MV = ser("price"), ser("mvrv")
D = sorted(d for d in P if d in MV and MV[d])
RP = {d: P[d] / MV[d] for d in D}
PEAKS = ["2011-06-08", "2013-12-04", "2017-12-17", "2021-11-08"]
def dd(a, b): return (date.fromisoformat(b) - date.fromisoformat(a)).days
# 고점은 힌트 ±60일 안 최고가, 마지막(현재) 하락장은 2024~ 최고가
def peak_near(h):
    w = [d for d in D if abs(dd(h, d)) <= 60]; return max(w, key=lambda d: P[d])
peaks = [peak_near(h) for h in PEAKS] + [max((d for d in D if d >= "2024-01-01"), key=lambda d: P[d])]
rows = []
for k, pk in enumerate(peaks):
    end = peaks[k + 1] if k + 1 < len(peaks) else D[-1]
    seg = [d for d in D if pk <= d <= end]
    # 바닥: 고점 뒤 다음 고점 전까지 최저가 (현재 하락장은 지금까지 최저)
    bt = min(seg, key=lambda d: P[d])
    seg2 = [d for d in seg if d <= bt] if k + 1 < len(peaks) else seg
    # 실현가 아래 머문 날(고점~다음 고점 사이 전체)
    below = [d for d in seg if MV[d] < 1]
    first_below = below[0] if below else None
    minmv = min(seg, key=lambda d: MV[d])
    rows.append(dict(peak=pk, ppk=P[pk], rp_pk=RP[pk], bottom=bt, pbt=P[bt], rp_bt=RP[bt],
        ratio=P[bt] / RP[bt], minmv_d=minmv, minmv=MV[minmv], dd=P[bt] / P[pk] - 1,
        rp_drop=RP[bt] / max(RP[d] for d in seg2) - 1, days_pk_bt=dd(pk, bt),
        first_below=first_below, days_pk_below=dd(pk, first_below) if first_below else None,
        n_below=len(below), current=k + 1 == len(peaks)))
print(f"{'고점':10} {'고점가':>9} {'바닥':10} {'바닥가':>9} {'바닥 실현가':>10} {'바닥/실현가':>9} {'MVRV최저':>8} {'고점대비':>7} {'고점→바닥':>8} {'고점→실현가 하회':>12} {'실현가 아래 일수':>10}")
for r in rows:
    print(f"{r['peak']:10} {r['ppk']:9,.0f} {r['bottom']:10} {r['pbt']:9,.0f} {r['rp_bt']:10,.0f} {r['ratio']:9.3f} {r['minmv']:8.3f} {r['dd']*100:6.1f}% {r['days_pk_bt']:7}일 {str(r['days_pk_below'])+'일' if r['days_pk_below'] is not None else '-':>12} {r['n_below']:9}일" + ("  ← 현재(진행 중)" if r["current"] else ""))
past = [r for r in rows if not r["current"] and r["peak"] > "2012"]   # 2011은 실현가 데이터 초기라 따로
cur = rows[-1]
print("\n과거 하락장(2013·2017·2021) 바닥/실현가 비율:", [round(r['ratio'], 3) for r in past], "평균", round(st.mean(r['ratio'] for r in past), 3))
print("고점→바닥 일수:", [r['days_pk_bt'] for r in past], "고점 대비 하락:", [round(r['dd']*100,1) for r in past])
rp_now = RP[D[-1]]
print(f"\n현재 {D[-1]} 가격 {P[D[-1]]:,.0f} · 실현가 {rp_now:,.0f} · MVRV {MV[D[-1]]:.3f}")
# 실현가 추세(최근 90일 변화율)
d90 = D[-91]; print(f"실현가 90일 변화 {RP[D[-1]]/RP[d90]-1:+.1%} (90일 전 {RP[d90]:,.0f})")
for r in past + [rows[0]]:
    print(f"  {r['peak'][:4]} 비율 {r['ratio']:.3f} 적용 → 지금 실현가 기준 저점 {rp_now*r['ratio']:,.0f}  · 고점대비 {r['dd']*100:.0f}% 적용 → {cur['ppk']*(1+r['dd']):,.0f}")
print("  예상 바닥 시점(고점+일수):", [ (date.fromisoformat(cur['peak'])+timedelta(days=r['days_pk_bt'])).isoformat() for r in past])

# ---- 규칙 찾기: 바닥이 실현가 아래로 내려간 폭(1 - 비율)이 사이클마다 줄어드는가
gaps = [1 - r["ratio"] for r in rows[:-1]]
shr = [gaps[i + 1] / gaps[i] for i in range(len(gaps) - 1)]
print("\n실현가 아래 폭(1-비율):", [round(g, 3) for g in gaps], "· 직전 대비 배율:", [round(s, 3) for s in shr])
g_next = gaps[-1] * st.mean(shr); n = len(gaps); xs = range(1, n + 1); ys = [r["ratio"] for r in rows[:-1]]
mx, my = st.mean(xs), st.mean(ys); b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
lin = my + b * (n + 1 - mx)
print(f"규칙A(폭이 평균 {st.mean(shr):.3f}배씩 줄어듦) → 다음 비율 {1-g_next:.3f} → 저점 {rp_now*(1-g_next):,.0f}")
print(f"규칙B(비율 직선 추세, 사이클당 +{b:.3f}) → 다음 비율 {lin:.3f} → 저점 {rp_now*lin:,.0f}")
print("바닥까지 실현가 자체 하락(사이클 내 실현가 최고 → 바닥일):", [f"{r['peak'][:4]} {r['rp_drop']*100:.0f}%" for r in rows[:-1]])
for r in rows[:-1]:
    print(f"  {r['peak'][:4]} 실현가 아래 첫날 {r['first_below']} → 바닥 {r['bottom']} ({dd(r['first_below'], r['bottom'])}일), 그 사이 실현가 {RP[r['first_below']]:,.0f} → {r['rp_bt']:,.0f} ({r['rp_bt']/RP[r['first_below']]-1:+.0%})")
cmax = max(RP[d] for d in D if d >= cur["peak"]); print(f"현재 하락장 실현가 최고 {cmax:,.0f} → 지금 {rp_now:,.0f} ({rp_now/cmax-1:+.1%})")
