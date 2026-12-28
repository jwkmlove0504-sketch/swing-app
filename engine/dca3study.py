"""매달 50만 원 · 국내 3종목 적립 — 종목 고르는 법 비교 (2026-12-29)
후보: 현재 시가총액 상위 약 200종목(코스피 150 + 코스닥 50) — 지금 살아남은 큰 회사라 성적이 실제보다 좋게 나옴(모든 전략에 같게 작용)
→ 전략끼리 '상대 비교'와 기준(같은 후보 전체 고르게, KODEX 200)과의 차이로 판단
매달 첫 거래일: 그달 규칙으로 3종목을 골라 50만 원을 1/3씩 매수, 산 주식은 계속 보유(팔지 않음)
1년 단위로 끊어서(2021~2025 시작) 각 해 12번 적립 후 연말 평가 + 5년 연속 적립
"""
import json
from concurrent.futures import ThreadPoolExecutor
import engine as E
import factors as F

COST = 0.0003   # 매수 수수료 (매도 없음)


def main():
    import os
    if os.environ.get("DCA_START"):
        F.START = os.environ["DCA_START"] + "01010000"
    Y0 = os.environ.get("DCA_Y0", "2021")
    uni = []
    for mkt, n in (("KOSPI", 150), ("KOSDAQ", 50)):
        j = json.loads(E.http_get(f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}?page=1&pageSize=100"))["stocks"]
        if n > 100:
            j += json.loads(E.http_get(f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}?page=2&pageSize=100"))["stocks"]
        for x in j[:n]:
            nm = x["stockName"]
            if E.excluded(nm) or "우" == nm[-1:] or "ETN" in nm.upper():
                continue
            uni.append((x["itemCode"], nm))
    uni.append(("069500", "KODEX 200"))
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda u: F.load(u[0]), uni))
    P = {}
    for (c, nm), r in zip(uni, res):
        if r and len(r[0]) > 300:
            P[c] = {"nm": nm, "d": [x["d"] for x in r[0]], "c": [x["c"] for x in r[0]]}
    days = P["069500"]["d"]
    idx = {c: {d: i for i, d in enumerate(v["d"])} for c, v in P.items()}
    firsts = []
    for i, d in enumerate(days):
        if i == 0 or d[:6] != days[i - 1][:6]:
            firsts.append(d)
    firsts = [d for d in firsts if d >= Y0 + "0101"]
    print("[D] 후보", len(P) - 1, "종목 · 첫 적립", firsts[0], "· 마지막", days[-1])

    def px(c, d):
        i = idx[c].get(d)
        return P[c]["c"][i] if i is not None else None

    def feat(c, d):
        i = idx[c].get(d)
        if i is None or i < 260:
            return None
        cs = P[c]["c"]
        # 전날 종가 기준(그날 아침에 알 수 있는 정보만)
        i -= 1
        last = cs[i]
        m12 = last / cs[i - 250] - 1
        m1 = last / cs[i - 21] - 1
        ma200 = sum(cs[i - 199:i + 1]) / 200
        ma60 = sum(cs[i - 59:i + 1]) / 60
        hi = max(cs[i - 249:i + 1])
        rets = [cs[k] / cs[k - 1] - 1 for k in range(i - 119, i + 1)]
        vol = (sum(r * r for r in rets) / len(rets)) ** 0.5
        return {"m12": m12, "m121": m12 - m1, "m1": m1, "a200": last > ma200, "a60": last > ma60, "dd": last / hi - 1, "vol": vol}

    def pick(rule, d, N=3):
        F_ = {c: feat(c, d) for c in P if c != "069500"}
        F_ = {c: f for c, f in F_.items() if f}
        if rule == "모멘텀(12개월 상위 3)":
            L = sorted(F_, key=lambda c: -F_[c]["m121"])
        elif rule == "모멘텀 + 200일선 위 + 최근 한 달 과열 제외":
            L = sorted([c for c in F_ if F_[c]["a200"] and F_[c]["m1"] < 0.15], key=lambda c: -F_[c]["m121"])
        elif rule == "상승 추세 속 눌림 (200일선 위 · 고점 −10~−25%)":
            L = sorted([c for c in F_ if F_[c]["a200"] and -0.25 <= F_[c]["dd"] <= -0.10], key=lambda c: -F_[c]["m121"])
        elif rule == "저변동 (흔들림 적은 3종목 · 1년 수익 플러스)":
            L = sorted([c for c in F_ if F_[c]["m12"] > 0], key=lambda c: F_[c]["vol"])
        elif rule == "저변동 + 모멘텀 (흔들림 하위 절반 중 12개월 상위 3)":
            half = sorted(F_, key=lambda c: F_[c]["vol"])[:len(F_) // 2]
            L = sorted([c for c in half if F_[c]["a200"]], key=lambda c: -F_[c]["m121"])
        elif rule == "역발상 (1년간 가장 많이 내린 3종목)":
            L = sorted(F_, key=lambda c: F_[c]["m12"])
        else:
            return []
        return L[:N]

    def fixed_pick(rule):
        """1년에 한 번(1월) 고르고 1년 내내 같은 3종목 적립"""
        cache = {}
        def f(d):
            y = d[:4]
            if y not in cache:
                fd = next(x for x in firsts if x[:4] == y)
                cache[y] = pick(rule, fd)
            return cache[y]
        return f

    rules = ["모멘텀(12개월 상위 3)", "모멘텀 + 200일선 위 + 최근 한 달 과열 제외", "상승 추세 속 눌림 (200일선 위 · 고점 −10~−25%)",
             "저변동 (흔들림 적은 3종목 · 1년 수익 플러스)", "저변동 + 모멘텀 (흔들림 하위 절반 중 12개월 상위 3)", "역발상 (1년간 가장 많이 내린 3종목)"]
    S = {"기준① KODEX 200 적립": lambda d: ["069500"],
         "기준② 같은 후보 200종목 전부 고르게": lambda d: [c for c in P if c != "069500" and px(c, d)]}
    for r in rules:
        S["매달 새로 고름: " + r] = (lambda rr: (lambda d: pick(rr, d)))(r)
        S["1월에 고정: " + r] = fixed_pick(r)

    def run(sel, months, end_d):
        hold, paid = {}, 0.0
        for d in months:
            cs = [c for c in sel(d) if px(c, d)]
            if not cs:
                continue
            amt = 50.0 / len(cs)
            for c in cs:
                hold[c] = hold.get(c, 0) + amt * (1 - COST) / px(c, d)
            paid += 50
        val = sum(q * (px(c, end_d) or P[c]["c"][-1]) for c, q in hold.items())
        return val, paid

    if os.environ.get("DCA_ALT"):   # 2026-12-29: 연구 근거 기반 대안 비교 (팔지 않음, 매달 50만)
        alts = {
            "기준 KODEX 200": lambda d: ["069500"],
            "현재 규칙: 눌림 3종목": lambda d: pick("상승 추세 속 눌림 (200일선 위 · 고점 −10~−25%)", d),
            "현재 규칙: 눌림 5종목": lambda d: pick("상승 추세 속 눌림 (200일선 위 · 고점 −10~−25%)", d, 5),
            "52주 고가 근접 3종목 (George-Hwang)": None,
            "52주 고가 근접 + 200일선 3종목": None,
            "모멘텀 12-1 + 200일선 3종목": lambda d: pick("모멘텀 + 200일선 위 + 최근 한 달 과열 제외", d),
            "코어-위성: KODEX200 절반 + 눌림 3종목 절반": "cs",
        }
        def near_hi(d, need200):
            F_ = {c: feat(c, d) for c in P if c != "069500"}
            F_ = {c: f for c, f in F_.items() if f and (f["a200"] or not need200)}
            return sorted(F_, key=lambda c: -F_[c]["dd"])[:3]
        alts["52주 고가 근접 3종목 (George-Hwang)"] = lambda d: near_hi(d, False)
        alts["52주 고가 근접 + 200일선 3종목"] = lambda d: near_hi(d, True)
        mends = [max(x for x in days if x[:6] == f[:6]) for f in firsts]
        def sim(name, ms):
            hold, paid, pk, mdd = {}, 0.0, 0.0, 0.0
            for d, me in zip(ms, [max(x for x in days if x[:6] == m[:6]) for m in ms]):
                if alts[name] == "cs":
                    legs = [(["069500"], 25.0), ([c for c in pick("상승 추세 속 눌림 (200일선 위 · 고점 −10~−25%)", d) if px(c, d)], 25.0)]
                else:
                    legs = [([c for c in alts[name](d) if px(c, d)], 50.0)]
                for cs, amt in legs:
                    if not cs:
                        cs = ["069500"]
                    for c in cs:
                        hold[c] = hold.get(c, 0) + amt / len(cs) * (1 - COST) / px(c, d)
                paid += 50
                val = sum(q * (px(c, me) or 0) for c, q in hold.items())
                r = val / paid
                pk = max(pk, r); mdd = min(mdd, r / pk - 1)
            return val, paid, mdd
        for name in alts:
            v, p_, mdd = sim(name, firsts)
            w3 = []
            for y0 in range(int(Y0), 2024):
                ms = [d for d in firsts if str(y0) <= d[:4] <= str(y0 + 2)]
                a, b, _ = sim(name, ms); w3.append(a / b - 1)
            w5 = []
            for y0 in range(int(Y0), 2022):
                ms = [d for d in firsts if str(y0) <= d[:4] <= str(y0 + 4)]
                a, b, _ = sim(name, ms); w5.append(a / b - 1)
            w3s, w5s = sorted(w3), sorted(w5)
            print(f"[ALT] {name}: 전체 {firsts[0][:6]}~ 원금 대비 {(v / p_ - 1) * 100:+.0f}% · 최대 하락 {mdd * 100:.0f}% | "
                  f"3년 {len(w3)}번 손실 {sum(1 for x in w3 if x < 0)} 가운데 {w3s[len(w3s) // 2] * 100:+.0f}% 최악 {w3s[0] * 100:+.0f}% | "
                  f"5년 {len(w5)}번 손실 {sum(1 for x in w5 if x < 0)} 가운데 {w5s[len(w5s) // 2] * 100:+.0f}% 최악 {w5s[0] * 100:+.0f}%")
        return

    years = [str(y) for y in range(int(Y0), 2026)]
    print("[D] 1년 적립(1~12월 매달 50만 = 600만) 연말 평가금액 (만 원) · 5년 연속 적립(2021.1~2025.12, 3,000만)")
    for name, sel in S.items():
        out, tot = [], []
        for y in years:
            ms = [d for d in firsts if d[:4] == y]
            end = max(d for d in days if d[:4] == y)
            v, p = run(sel, ms, end)
            out.append(round(v))
        ms5 = [d for d in firsts if Y0 <= d[:4] <= "2025"]
        v5, p5 = run(sel, ms5, max(d for d in days if d[:4] == "2025"))
        msl = [d for d in firsts if d >= "20251201"]
        print(f"[D] {name}\n[D]   해마다 600만→ {dict(zip(years, out))} · 손실 해 {sum(1 for x in out if x < 600)} · 평균 {sum(out) / len(out):.0f} | 5년 3,000만→ {v5:.0f}")
    # ===== 매도 규칙 비교: '상승 추세 속 눌림' 매달 3종목, 2021.1~지금 매달 50만, 판 돈은 다음 달 적립에 보탬 =====
    sel = lambda d: pick("상승 추세 속 눌림 (200일선 위 · 고점 −10~−25%)", d)
    ma200 = lambda c, i: sum(P[c]["c"][i - 199:i + 1]) / 200 if i >= 199 else None

    def run_sell(rule):
        lots, cash, paid, trades, wins = [], 0.0, 0.0, 0, 0
        ye, mdd, pk = {}, 0.0, 0.0
        allm = [d for d in firsts]
        for k, d in enumerate(allm):
            # 1) 매도 점검 (매달 첫 거래일, 전날 종가 기준)
            cur_pick = set(pick("상승 추세 속 눌림 (200일선 위 · 고점 −10~−25%)", d)[:10]) if rule.startswith("J") else set()
            keep = []
            for L in lots:
                c = L["c"]; i = idx[c].get(d)
                if i is None:
                    keep.append(L); continue
                cur = P[c]["c"][i - 1]; L["pk"] = max(L["pk"], cur)
                r = cur / L["px"] - 1
                ma = ma200(c, i - 1)
                sell = False
                if rule == "A 팔지 않음": sell = False
                elif rule == "B +30% 익절": sell = r >= 0.30
                elif rule == "C −20% 손절": sell = r <= -0.20
                elif rule == "D +30% 익절 · −20% 손절": sell = r >= 0.30 or r <= -0.20
                elif rule == "E 200일선 아래로 내려가면 매도": sell = ma is not None and cur < ma
                elif rule == "F 산 뒤 최고가보다 −20%면 매도": sell = cur <= L["pk"] * 0.80
                elif rule == "G 12개월 보유 후 매도": sell = k - L["k"] >= 12
                elif rule == "J 12개월 지나도 이번 달 후보면 계속 보유, 아니면 매도": sell = k - L["k"] >= 12 and c not in cur_pick
                elif rule == "K 12개월 후 매도 + 그 전에 +30%면 익절": sell = k - L["k"] >= 12 or r >= 0.30
                elif rule == "H −25% 이면서 200일선 아래 (장기 원칙)": sell = r <= -0.25 and ma is not None and cur < ma
                elif rule == "I +50% 절반 익절 · −25%+200일선 아래 전량": 
                    if r >= 0.50 and not L.get("half"):
                        cash += L["q"] / 2 * P[c]["o"][i] if "o" in P[c] else L["q"] / 2 * P[c]["c"][i]
                        L["q"] /= 2; L["half"] = 1; trades += 1; wins += 1
                    sell = r <= -0.25 and ma is not None and cur < ma
                if sell:
                    sp = P[c]["c"][i]
                    cash += L["q"] * sp * (1 - 0.0023); trades += 1; wins += sp > L["px"]
                else:
                    keep.append(L)
            lots = keep
            # 2) 매수
            budget = 50.0 + cash; cash = 0.0; paid += 50
            cs = [c for c in sel(d) if px(c, d)]
            if cs:
                for c in cs:
                    lots.append({"c": c, "q": budget / len(cs) * (1 - COST) / px(c, d), "px": px(c, d), "pk": px(c, d), "k": k})
            else:
                cash = budget
            val = cash + sum(L["q"] * px(L["c"], d) for L in lots if px(L["c"], d))
            pk = max(pk, val / paid); mdd = min(mdd, val / paid / pk - 1)
            ye[d[:4]] = (val, paid)
        endd = days[-1]
        val = cash + sum(L["q"] * (px(L["c"], endd) or 0) for L in lots)
        ye[endd[:4]] = (val, paid)
        return ye, mdd, trades, wins, len(lots)
    for rule in ("A 팔지 않음", "B +30% 익절", "C −20% 손절", "D +30% 익절 · −20% 손절", "E 200일선 아래로 내려가면 매도",
                 "F 산 뒤 최고가보다 −20%면 매도", "G 12개월 보유 후 매도", "J 12개월 지나도 이번 달 후보면 계속 보유, 아니면 매도", "K 12개월 후 매도 + 그 전에 +30%면 익절", "H −25% 이면서 200일선 아래 (장기 원칙)"):
        ye, mdd, tr, w, nl = run_sell(rule)
        path = " · ".join(f"{y}말 {v:,.0f}/{p:,.0f}({(v / p - 1) * 100:+.0f}%)" for y, (v, p) in sorted(ye.items()))
        print(f"[S] {rule}: 매도 {tr}회(이익 {w}) · 원금 대비 최대 하락 {mdd * 100:.1f}%\n[S]   {path}")
    # 같은 기간 기준
    for name, sl in (("기준 KODEX 200", lambda d: ["069500"]), ("기준 후보 전체 고르게", lambda d: [c for c in P if c != "069500" and px(c, d)])):
        ye = {}
        hold, paid = {}, 0.0
        for d in firsts:
            cs = [c for c in sl(d) if px(c, d)]
            for c in cs: hold[c] = hold.get(c, 0) + 50 / len(cs) / px(c, d)
            paid += 50
            ye[d[:4]] = (sum(q * px(c, d) for c, q in hold.items() if px(c, d)), paid)
        ye[days[-1][:4]] = (sum(q * (px(c, days[-1]) or 0) for c, q in hold.items()), paid)
        print(f"[S] {name}\n[S]   " + " · ".join(f"{y}말 {v:,.0f}/{p:,.0f}({(v / p - 1) * 100:+.0f}%)" for y, (v, p) in sorted(ye.items())))
    # ===== 종목 수 비교 (매달 N종목, 매도 규칙 J: 12개월 지나 후보 상위 10 밖이면 매도) =====
    RN = "상승 추세 속 눌림 (200일선 위 · 고점 −10~−25%)"
    def run_n(N, sell_j=True):
        lots, cash, paid, mdd, pk, ye, nh = [], 0.0, 0.0, 0.0, 0.0, {}, 0
        for k, d in enumerate(firsts):
            if sell_j:
                cur = set(pick(RN, d, 10)); keep = []
                for L in lots:
                    i = idx[L["c"]].get(d)
                    if i is not None and k - L["k"] >= 12 and L["c"] not in cur:
                        cash += L["q"] * P[L["c"]]["c"][i] * (1 - 0.0023)
                    else:
                        keep.append(L)
                lots = keep
            budget = 50.0 + cash; cash = 0.0; paid += 50
            cs = [c for c in pick(RN, d, N) if px(c, d)]
            if cs:
                for c in cs:
                    lots.append({"c": c, "q": budget / len(cs) * (1 - COST) / px(c, d), "k": k})
            else:
                cash = budget
            val = cash + sum(L["q"] * px(L["c"], d) for L in lots if px(L["c"], d))
            pk = max(pk, val / paid); mdd = min(mdd, val / paid / pk - 1)
            ye[d[:4]] = val / paid - 1
            nh = max(nh, len({L["c"] for L in lots}))
        val = cash + sum(L["q"] * (px(L["c"], days[-1]) or 0) for L in lots)
        return val / paid - 1, mdd, ye, nh
    for N in (1, 2, 3, 5, 10):
        for sj in (True, False):
            r, mdd, ye, nh = run_n(N, sj)
            yy = " · ".join(f"{y} {v * 100:+.0f}%" for y, v in sorted(ye.items()) if y in ("2012", "2015", "2018", "2020", "2022", "2024"))
            print(f"[N] 매달 {N}종목 · {'12개월 점검' if sj else '팔지 않음'}: 최종 원금 대비 {r * 100:+.0f}% · 최대 하락 {mdd * 100:.1f}% · 최대 보유 {nh}종목 | {yy}")
    # 3년 적립 구간별 승패 (종목 수별, 팔지 않음)
    for N in (1, 2, 3, 5, 10):
        res = []
        for y0 in range(int(Y0), 2024):
            ms = [d for d in firsts if str(y0) <= d[:4] <= str(y0 + 2)]
            end = max(d for d in days if d[:4] == str(y0 + 2))
            v, p_ = run(lambda d, NN=N: pick(RN, d, NN), ms, end)
            res.append(v / p_ - 1)
        res.sort()
        print(f"[N3] 3년 적립 {len(res)}번 · 매달 {N}종목: 손실 {sum(1 for x in res if x < 0)}번 · 최악 {res[0] * 100:+.0f}% · 가운데 {res[len(res) // 2] * 100:+.0f}% · 최고 {res[-1] * 100:+.0f}%")
    # 시작 시기별: 해마다 1월에 시작해 3년·5년 적립했을 때 (팔지 않음 기준, 연말 평가)
    for span in (3, 5):
        out = []
        for y0 in range(int(Y0), 2027 - span):
            ms = [d for d in firsts if str(y0) <= d[:4] <= str(y0 + span - 1)]
            end = max(d for d in days if d[:4] == str(y0 + span - 1))
            v, p = run(S["매달 새로 고름: 상승 추세 속 눌림 (200일선 위 · 고점 −10~−25%)"], ms, end)
            vb, pb = run(S["기준① KODEX 200 적립"], ms, end)
            out.append(f"{y0}~{y0 + span - 1}: {(v / p - 1) * 100:+.0f}% (KODEX200 {(vb / pb - 1) * 100:+.0f}%)")
        print(f"[R] {span}년 적립 결과 — " + " · ".join(out))
    # 2026 현재 추천(참고)
    dlast = firsts[-1]
    for r in rules[:5]:
        print("[D] 지금 고르면", r, [P[c]["nm"] for c in pick(r, dlast)])


if __name__ == "__main__":
    main()
