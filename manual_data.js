// 손으로 넣는 데이터 (API로 못 받는 것). 메모장으로 고치고 dashboard.html 새로고침.
// 출처: Bravos Research 유튜브 "This Time Is NOT Different…" (2026-11-08, https://www.youtube.com/watch?v=f1mBSTzVKmM)
// 영상에서 말로 언급한 숫자만 넣음. 연도별 전체 값은 영상에 안 나와서 비어 있음 — 찾으면 줄 추가.
window.MANUAL_DATA = {
  bigtech_issuance: {
    title: "빅테크 5개사 회사채 발행액 (연간)",
    sub: "알파벳·아마존·메타·마이크로소프트·오라클이 회사채 시장에서 1년에 빌린 돈 (십억 달러)",
    source: "Bravos Research 영상(2026-11-08) 언급 수치. 2027년은 골드만삭스 전망",
    unit: "십억 달러",
    points: [
      { year: 2010, value: 10, label: "100억 달러 미만", approx: true },
      { year: 2024, value: 17, label: "약 170억 달러", approx: true },
      { year: 2025, value: 100, label: "약 1,000억 달러", approx: true },
      { year: 2026, value: 250, label: "약 2,500억 달러", approx: true },
      { year: 2027, value: 420, label: "최대 4,200억 달러 (전망)", forecast: true },
    ],
    note: "영상: 2010~2024년 거의 10년 동안 한 해 500억 달러를 넘은 적이 없었는데, AI 인프라 투자로 2025년 1,000억, 2026년 약 2,500억 달러로 급증.",
  },
  spx_net_debt: {
    title: "S&P 500 기업 순부채",
    source: "Bravos Research 영상(2026-11-08) 언급 수치",
    unit: "조 달러",
    points: [
      { year: 2016, value: 3.0, label: "약 3조 달러 (10년 전)", approx: true },
      { year: 2026, value: 6.7, label: "약 6.7조 달러 (지금)", approx: true },
    ],
  },
};
