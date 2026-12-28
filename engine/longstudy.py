"""장기투자 전략 비교 (2026-12-29) — 2003~2026, 원화 기준, 월말 데이터
매달 같은 금액 적립(DCA)과 처음에 한 번에 넣기(거치) 두 가지로 비교.
최대 낙폭·최악의 해·손실 연도 수·원금 회복 기간까지 본다.
"""
import time, json, math, urllib.request
from us import yahoo, UA

SYM = {"SPY": "S&P500", "QQQ": "나스닥100", "DVY": "미국배당", "SCHD": "미국배당다우존스", "IEF": "미국채 7~10년",
       "TLT": "미국채 20년+", "SHY": "미국 단기채", "GLD": "금", "KRW=X": "환율"}


def monthly(sym):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1=1041379200&period2={int(time.time())}&interval=1mo&events=split,div")
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                res = json.loads(r.read().decode())["chart"]["result"][0]
            adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or res["indicators"]["quote"][0]["close"]
            return {time.strftime("%Y%m", time.gmtime(t + 86400 * 3)): float(a) for t, a in zip(res["timestamp"], adj) if a}
        except Exception as e:
            last = e
            time.sleep(3)
    print("실패", sym, last)
    return {}


def main():
    D = {s: monthly(s) for s in SYM}
    fx = D["KRW=X"]
    # 데이터 오류 보정: 앞뒤 달과 30% 넘게 어긋나는 값은 앞뒤 평균으로
    for s_ in list(D):
        ks = sorted(D[s_])
        for j in range(1, len(ks) - 1):
            a0, a1, a2 = D[s_][ks[j - 1]], D[s_][ks[j]], D[s_][ks[j + 1]]
            if abs(a1 / a0 - 1) > 0.3 and abs(a1 / a2 - 1) > 0.3 and abs(a2 / a0 - 1) < 0.3:
                print("보정", s_, ks[j], a1, "→", (a0 + a2) / 2); D[s_][ks[j]] = (a0 + a2) / 2
    months = sorted(set.intersection(*(set(D[s]) for s in ("SPY", "QQQ", "DVY", "IEF", "TLT", "SHY", "GLD", "KRW=X"))))
    months = [m for m in months if m >= "200401"][:-1]       # 이번 달(미완성) 제외
    print("기간", months[0], "~", months[-1], len(months), "개월")
    px = {s: [D[s][m] * fx[m] for m in months] for s in SYM if s != "KRW=X" and all(m in D[s] for m in months)}
    # 배당: 2011-11 이전은 DVY, 이후 SCHD (실제 TIGER 미국배당다우존스 = SCHD 지수)
    div = []
    for i, m in enumerate(months):
        div.append(D["DVY"][m] * fx[m])
    ret = {s: [0] + [px[s][i] / px[s][i - 1] - 1 for i in range(1, len(months))] for s in px}
    rdiv = [0] + [div[i] / div[i - 1] - 1 for i in range(1, len(months))]
    if "SCHD" in D:
        for i in range(1, len(months)):
            m0, m1 = months[i - 1], months[i]
            if m0 in D["SCHD"] and m1 in D["SCHD"]:
                rdiv[i] = (D["SCHD"][m1] * fx[m1]) / (D["SCHD"][m0] * fx[m0]) - 1
    ret["DIV"] = rdiv
    n = len(months)

    def sma10(s, i):
        return sum(px[s][i - 9:i + 1]) / 10 if i >= 9 else None

    def mom12(s, i):
        return px[s][i] / px[s][i - 12] - 1 if i >= 12 else None

    def fixed(w):
        return lambda i: w

    def trend(w_on, w_off, sig="SPY"):          # 월말에 S&P500이 10개월 평균선 위면 주식, 아래면 채권
        def f(i):
            s = sma10(sig, i - 1)
            return w_on if (s is None or px[sig][i - 1] >= s) else w_off
        return f

    def dual(i):                               # 듀얼 모멘텀: 12개월 수익률 비교
        a, b, c = mom12("QQQ", i - 1), mom12("SPY", i - 1), mom12("SHY", i - 1)
        if a is None: return {"SPY": 1}
        best = "QQQ" if a >= b else "SPY"
        return {best: 1} if max(a, b) > c else {"IEF": 1}

    def core_trend(i):                         # 코어 3종, 그중 10개월선 아래인 것만 채권으로
        w = {}
        for s, k in (("QQQ", .35), ("SPY", .35)):
            m = sma10(s, i - 1)
            w[s if (m is None or px[s][i - 1] >= m) else "IEF"] = w.get(s if (m is None or px[s][i - 1] >= m) else "IEF", 0) + k
        w["DIV"] = w.get("DIV", 0) + .30
        return w

    S = {
        "① S&P500만": fixed({"SPY": 1}),
        "② 나스닥100만": fixed({"QQQ": 1}),
        "③ 리치맘 코어 3종 (나스닥35·S&P35·배당30) — 지금 앱": fixed({"QQQ": .35, "SPY": .35, "DIV": .30}),
        "④ 코어 80 + 미국채 20": fixed({"QQQ": .28, "SPY": .28, "DIV": .24, "IEF": .20}),
        "⑤ 코어 70 + 금 15 + 미국채 15": fixed({"QQQ": .25, "SPY": .25, "DIV": .20, "GLD": .15, "IEF": .15}),
        "⑥ 올웨더형 (S&P30·나스닥15·장기채30·금15·단기채10)": fixed({"SPY": .30, "QQQ": .15, "TLT": .30, "GLD": .15, "SHY": .10}),
        "⑦ 코어 3종 + 10개월선 아래면 그 종목만 채권으로": core_trend,
        "⑧ S&P500 추세 스위치 (10개월선 위 코어 3종, 아래 미국채)": trend({"QQQ": .35, "SPY": .35, "DIV": .30}, {"IEF": 1}),
        "⑨ 듀얼 모멘텀 (나스닥·S&P 중 강한 것, 약하면 미국채)": dual,
    }
    print("[L] 기간", months[0], "~", months[-1], "· 원화 기준(환율 반영) · 월 1회 리밸런싱 · 비용·세금 미반영")
    out = []
    for name, wf in S.items():
        # 거치식
        eq, pk, mdd, yr, curve = 1.0, 1.0, 0.0, {}, []
        for i in range(1, n):
            w = wf(i)
            r = sum(k * ret[s][i] for s, k in w.items())
            eq *= 1 + r; pk = max(pk, eq); mdd = min(mdd, eq / pk - 1); curve.append(eq)
            yr.setdefault(months[i][:4], 1.0); yr[months[i][:4]] *= 1 + r
        years = (n - 1) / 12
        cagr = eq ** (1 / years) - 1
        yv = {y: v - 1 for y, v in yr.items()}
        # 회복 기간(최대 낙폭 뒤 이전 고점 회복까지 개월)
        pk, uw, longest = 0, 0, 0
        for v in curve:
            if v >= pk: pk, uw = v, 0
            else: uw += 1; longest = max(longest, uw)
        # 적립식 (매달 1, 원금 대비)
        val, paid, dmdd, dpk = 0.0, 0, 0.0, 0.0
        for i in range(1, n):
            w = wf(i)
            r = sum(k * ret[s][i] for s, k in w.items())
            val = val * (1 + r) + 1; paid += 1
            rr = val / paid
            dpk = max(dpk, rr); dmdd = min(dmdd, rr / dpk - 1) if dpk else 0
        # 적립 IRR
        lo, hi = -0.5, 1.0
        for _ in range(80):
            mid = (lo + hi) / 2; m_ = (1 + mid) ** (1 / 12) - 1
            fv = sum((1 + m_) ** (n - 1 - k) for k in range(1, n))
            lo, hi = (mid, hi) if fv < val else (lo, mid)
        neg = sum(1 for v in yv.values() if v < 0)
        out.append((name, cagr, mdd, min(yv.values()), neg, len(yv), longest, lo, val / paid))
        print(f"[L] {name}\n[L]   거치 연 {cagr * 100:.1f}% · 최대낙폭 {mdd * 100:.1f}% · 최악의 해 {min(yv.values()) * 100:.1f}% · 손실 연도 {neg}/{len(yv)} · 최장 회복 {longest}개월 | 적립 연 {lo * 100:.1f}% · 원금의 {val / paid:.1f}배"
              f" | 2008 {yv.get('2008', 0) * 100:+.0f}% · 2022 {yv.get('2022', 0) * 100:+.0f}%")
    # 최근 10년·5년만
    for span in (120, 60):
        print(f"[L] --- 최근 {span // 12}년 거치 연수익 / 최대낙폭")
        for name, wf in S.items():
            eq, pk, mdd = 1.0, 1.0, 0.0
            for i in range(n - span, n):
                r = sum(k * ret[s][i] for s, k in wf(i).items())
                eq *= 1 + r; pk = max(pk, eq); mdd = min(mdd, eq / pk - 1)
            print(f"[L]   {name[:2]} 연 {(eq ** (12 / span) - 1) * 100:.1f}% · 낙폭 {mdd * 100:.1f}%")


if __name__ == "__main__":
    main()
