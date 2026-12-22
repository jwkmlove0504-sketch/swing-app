"""개장 10분 단타 검증 (2026-12-17 사용자 아이디어)
- 후보: 전날 +8% 이상 오른 종목(상한가만 아님), 거래대금 50억↑, 고가 근처 마감
- 전날 종가 매수 → 다음날 개장 초반 대응
A) 6년 일봉: 시초가 방향과 그날 흐름의 관계, 시초가 매도 / 손절 −2·−3% + 익절 +10% 근사
B) 최근 분봉(약 7거래일): 실제 '개장 10분 보고 판단' 규칙 시뮬레이션
"""
import os, json, math
from concurrent.futures import ThreadPoolExecutor
import engine as E
import factors as F

COST = 0.003
BK = [("+8~12%", 0.08, 0.12), ("+12~18%", 0.12, 0.18), ("+18~29%", 0.18, 0.295), ("상한가", 0.295, 9)]


def bucket(ch):
    for b, a, z in BK:
        if a <= ch < z:
            return b


def st(v):
    n = len(v)
    if not n:
        return "0회"
    return f"{n}회 승률 {sum(1 for x in v if x > 0) / n * 100:.1f}% 평균 {sum(v) / n * 100:+.2f}% 최악 {min(v) * 100:.1f}%"


def load_events():
    uni = E.get_universe(40)
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda u: F.load(u[0]), uni))
    ev, today = [], E.now_kst().strftime("%Y%m%d")
    for u, r in zip(uni, res):
        if not r or len(r[0]) < 260:
            continue
        cs = r[0]
        for i in range(250, len(cs) - 1):
            p, x = cs[i - 1]["c"], cs[i]
            if p <= 0 or x["h"] <= 0:
                continue
            ch = x["c"] / p - 1
            amt = x["c"] * x["v"] / 1e8
            if ch < 0.08 or amt < 50 or x["c"] < x["h"] * 0.97 or cs[i + 1]["d"] >= today:
                continue
            hi = max(y["h"] for y in cs[i - 250:i])
            ev.append({"code": u[0], "name": u[1] if len(u) > 1 else "", "d": x["d"], "e": x["c"], "ch": ch, "amt": amt,
                       "newhi": x["c"] > hi, "n": cs[i + 1], "n2": cs[i + 2] if i + 2 < len(cs) and cs[i + 2]["d"] < today else None, "b": bucket(ch)})
    return ev


def daily_rule(e, stop, tg):
    E0, n = e["e"], e["n"]
    dn, up = E0 * (1 - stop), E0 * (1 + tg)
    if n["o"] <= dn or n["o"] >= up:
        return n["o"] / E0 - 1
    if n["l"] <= dn:
        return -stop
    if n["h"] >= up:
        return tg
    return n["c"] / E0 - 1


def part_a(ev):
    print("[A] ===== 6년 일봉: 전날 +8%↑ · 50억↑ · 고가 근처 마감, 전날 종가 매수 =====")
    groups = [("전체", ev)] + [(b, [e for e in ev if e["b"] == b]) for b, _, _ in BK] + [("+8~29% (상한가 제외)", [e for e in ev if e["b"] != "상한가"])]
    for g, L in groups:
        if len(L) < 30:
            continue
        neg = [e for e in L if e["n"]["o"] < e["e"]]
        pos = [e for e in L if e["n"]["o"] >= e["e"] * 1.02]
        print(f"[A] ■ {g}: {len(L)}회 · 시초가 마이너스 {len(neg) / len(L) * 100:.0f}% · 평균 시초가 {sum(e['n']['o'] / e['e'] - 1 for e in L) / len(L) * 100:+.2f}%")
        if neg:
            k1 = sum(1 for e in neg if e["n"]["c"] < e["e"]) / len(neg) * 100
            k2 = sum(1 for e in neg if e["n"]["h"] >= e["e"] * 1.02) / len(neg) * 100
            print(f"[A]   시초가 마이너스로 시작 → 종가도 매수가 아래 {k1:.0f}% · 장중 +2% 이상 회복 {k2:.0f}%")
        if pos:
            k3 = sum(1 for e in pos if e["n"]["c"] < e["n"]["o"]) / len(pos) * 100
            k4 = sum(1 for e in pos if e["n"]["h"] >= e["n"]["o"] * 1.05) / len(pos) * 100
            print(f"[A]   시초가 +2% 이상 시작 → 종가가 시초가보다 낮음 {k3:.0f}% · 시초가보다 +5% 더 오름 {k4:.0f}%")
        print("[A]   시초가 전량 매도:", st([e["n"]["o"] / e["e"] - 1 - COST for e in L]))
        for s_, t_ in ((0.02, 0.10), (0.03, 0.10), (0.03, 0.07), (0.03, 0.05), (0.07, 0.15)):
            print(f"[A]   손절 −{s_ * 100:.0f}% · 익절 +{t_ * 100:.0f}% · 못 가면 종가:", st([daily_rule(e, s_, t_) - COST for e in L]))
    # 3종목 분산 (거래대금 상위 3, 상한가 제외 / 포함)
    for lab, pool in (("상한가 포함", ev), ("상한가 제외(+8~29%)", [e for e in ev if e["b"] != "상한가"])):
        byd = {}
        for e in pool:
            byd.setdefault(e["d"], []).append(e)
        for rl, fn in (("시초가 매도", lambda e: e["n"]["o"] / e["e"] - 1), ("손절3·익절10", lambda e: daily_rule(e, 0.03, 0.10))):
            days, yr = [], {}
            for d in sorted(byd):
                c = sorted(byd[d], key=lambda e: -e["amt"])[:3]
                r = sum(fn(e) - COST for e in c) / len(c)
                days.append(r); yr.setdefault(d[:4], []).append(r)
            print(f"[A] 3종목 분산 · {lab} · {rl}: {st(days)} | 연도별 평균 {{{', '.join(f'{y}: {sum(a) / len(a) * 100:+.2f}' for y, a in sorted(yr.items()))}}}")


def part_b(ev):
    today = E.now_kst().strftime("%Y%m%d")
    L = [e for e in ev if "20261204" <= e["d"] and e["n"]["d"] < today]
    print(f"[B] ===== 최근 분봉: 후보 {len(L)}회 =====")

    def mins(e):
        d1 = e["n"]["d"]
        try:
            M = json.loads(E.http_get(f"https://api.stock.naver.com/chart/domestic/item/{e['code']}/minute?startDateTime={d1}0900&endDateTime={d1}1530"))
            return [m for m in M if m["localDateTime"][:8] == d1]
        except Exception:
            return []
    with ThreadPoolExecutor(6) as ex:
        MS = list(ex.map(mins, L))
    rows = []
    for e, M in zip(L, MS):
        if len(M) < 300:
            continue
        E0 = e["e"]
        T = lambda m: m["localDateTime"][8:12]
        o = M[0]["openPrice"]
        p910 = [m for m in M if T(m) <= "0910"][-1]["currentPrice"]
        p1520 = [m for m in M if T(m) <= "1520"][-1]["currentPrice"]
        hi = max(M, key=lambda m: m["highPrice"])

        def sim(stop, trend, tg=None, trail=None, exit_t="0910"):
            dn = E0 * (1 - stop)
            if o <= dn:
                return o / E0 - 1
            hold, peak = False, 0
            for m in M:
                t = T(m)
                if t > "1520":
                    break
                if m["lowPrice"] <= dn:
                    return -stop
                if hold:
                    peak = max(peak, m["highPrice"])
                    if tg and m["highPrice"] >= E0 * (1 + tg):
                        return tg
                    if trail and m["lowPrice"] <= peak * (1 - trail):
                        return peak * (1 - trail) / E0 - 1
                if t >= exit_t and not hold:
                    px = m["currentPrice"]
                    if trend and px >= o and px > E0:     # 10분 동안 오름세 + 수익 중 → 계속 보유
                        hold, peak = True, m["highPrice"]
                        continue
                    return px / E0 - 1
            return p1520 / E0 - 1

        cur = (o / E0 - 1) if o >= E0 * 1.05 else sim(0.07, True, tg=0.15, exit_t="9999")
        rows.append({"e": e, "o": o / E0 - 1, "p910": p910 / E0 - 1, "p1520": p1520 / E0 - 1, "hit": T(hi), "hi": hi["highPrice"] / E0 - 1,
                     "R": {"시초가 매도": o / E0 - 1, "09:10 매도": p910 / E0 - 1,
                           "손절 −2% · 09:10 매도": sim(0.02, False), "손절 −3% · 09:10 매도": sim(0.03, False),
                           "손절 −3% · 10분 오름세면 보유(+10% 익절, 못 가면 15:20)": sim(0.03, True, tg=0.10),
                           "손절 −3% · 10분 오름세면 보유(고점 −3% 따라가기)": sim(0.03, True, trail=0.03),
                           "손절 −2% · 10분 오름세면 보유(+10% 익절)": sim(0.02, True, tg=0.10),
                           "손절 −3% · 10분 오름세면 보유(+5% 익절)": sim(0.03, True, tg=0.05),
                           "15:20 매도": p1520 / E0 - 1, "현재 단타 규칙(시초+5/+15/−7)": cur}})
    n = len(rows)
    print("[B] 분봉 있는 사례", n, "· 날짜", sorted({r['e']['n']['d'] for r in rows}))
    if not n:
        return
    neg = [r for r in rows if r["o"] < 0]
    pos = [r for r in rows if r["o"] >= 0.02]
    if neg:
        print(f"[B] 시초가 마이너스 {len(neg)}회 → 09:10에도 시초가 아래 {sum(1 for r in neg if r['p910'] < r['o']) / len(neg) * 100:.0f}% · 15:20에 매수가 아래 {sum(1 for r in neg if r['p1520'] < 0) / len(neg) * 100:.0f}%")
    if pos:
        print(f"[B] 시초가 +2%↑ {len(pos)}회 → 최고가가 09:10 이전 {sum(1 for r in pos if r['hit'] <= '0910') / len(pos) * 100:.0f}% · 15:20이 09:10보다 낮음 {sum(1 for r in pos if r['p1520'] < r['p910']) / len(pos) * 100:.0f}%")
    print(f"[B] 전체 최고가 시각 09:10 이전 {sum(1 for r in rows if r['hit'] <= '0910') / n * 100:.0f}% · 09:11~10:00 {sum(1 for r in rows if '0911' <= r['hit'] <= '1000') / n * 100:.0f}% · 오후 {sum(1 for r in rows if r['hit'] >= '1300') / n * 100:.0f}%")
    keys = list(rows[0]["R"].keys())
    for gl, G in (("전체", rows), ("상한가 제외", [r for r in rows if r["e"]["b"] != "상한가"]), ("상한가만", [r for r in rows if r["e"]["b"] == "상한가"])):
        if len(G) < 8:
            continue
        print(f"[B] ■ {gl} ({len(G)}회)")
        for k in keys:
            print(f"[B]   {k}: {st([r['R'][k] - COST for r in G])}")
    # 3종목 분산 (날마다 거래대금 상위 3)
    byd = {}
    for r in rows:
        byd.setdefault(r["e"]["d"], []).append(r)
    print("[B] ■ 3종목 분산(거래대금 상위 3), 하루 평균 수익")
    for k in keys:
        v = []
        for d, G in sorted(byd.items()):
            c = sorted(G, key=lambda r: -r["e"]["amt"])[:3]
            v.append(sum(r["R"][k] - COST for r in c) / len(c))
        print(f"[B]   {k}: {len(v)}일 · 이긴 날 {sum(1 for x in v if x > 0)}일 · 하루 평균 {sum(v) / len(v) * 100:+.2f}% · 누적 {(math.prod(1 + x for x in v) - 1) * 100:+.1f}%")


def part_open(ev):
    """시간외로 못 산 경우: 다음날 시초가에 사서 대응 (일봉 근사, 장중 손절·익절은 손절 먼저 가정)"""
    print("[O] ===== 다음날 시초가 매수 (전날 후보 종목) =====")
    GB = [("시초가 −3% 미만", -9, -0.03), ("시초가 −3~0%", -0.03, 0), ("시초가 0~+3%", 0, 0.03), ("시초가 +3~+10%", 0.03, 0.10), ("시초가 +10% 이상", 0.10, 9)]
    def intraday(n, stop, tg):
        o = n["o"]
        if n["l"] <= o * (1 - stop): return -stop
        if tg and n["h"] >= o * (1 + tg): return tg
        return n["c"] / o - 1
    def overnight(e, stop):     # 시초가 매수 → 다음다음날 시초가 매도 (손절만)
        n, n2 = e["n"], e["n2"]; o = n["o"]
        if n["l"] <= o * (1 - stop): return -stop
        if not n2: return None
        if n2["o"] <= o * (1 - stop): return n2["o"] / o - 1
        return n2["o"] / o - 1
    pools = [("상한가+신고가(1순위급)", [e for e in ev if e["b"] == "상한가" and e["newhi"]]),
             ("상한가 전체", [e for e in ev if e["b"] == "상한가"]),
             ("+18~29%", [e for e in ev if e["b"] == "+18~29%"])]
    for pn, P in pools:
        print(f"[O] ■ {pn} {len(P)}회")
        for gl, a, z in GB:
            L = [e for e in P if a <= e["n"]["o"] / e["e"] - 1 < z]
            if len(L) < 30: continue
            out = [f"[O]   {gl} ({len(L)}회, {len(L) / len(P) * 100:.0f}%)"]
            for lab, f in (("종가 매도", lambda e: e["n"]["c"] / e["n"]["o"] - 1),
                           ("손절3·익절5", lambda e: intraday(e["n"], 0.03, 0.05)),
                           ("손절3·익절10", lambda e: intraday(e["n"], 0.03, 0.10)),
                           ("손절5·다음날 시초가", lambda e: overnight(e, 0.05))):
                v = [x - COST for x in (f(e) for e in L) if x is not None]
                out.append(f"{lab}: 승률 {sum(1 for x in v if x > 0) / len(v) * 100:.0f}% 평균 {sum(v) / len(v) * 100:+.2f}%")
            print(" | ".join(out))
    # 다음날 상한가 근접 종목을 다음날 시초가에? → 이미 전날 정보만으로 고를 수 있는 것만. 연도별 일관성: 상한가+신고가, 시초가 −3~+3%, 종가 매도
    L = [e for e in ev if e["b"] == "상한가" and e["newhi"] and -0.03 <= e["n"]["o"] / e["e"] - 1 < 0.03]
    yr = {}
    for e in L: yr.setdefault(e["d"][:4], []).append(e["n"]["c"] / e["n"]["o"] - 1 - COST)
    print("[O] 상한가+신고가 · 시초가 −3~+3% · 종가 매도 연도별", {y: round(sum(a) / len(a) * 100, 2) for y, a in sorted(yr.items())})


def part_2pm():
    """오후 2시에 급등 중(+10~28%)인 종목을 사면? (분봉은 최근 약 7거래일만)"""
    import time
    today = E.now_kst().strftime("%Y%m%d")
    uni = E.get_universe(40)
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda u: F.load(u[0]), uni))
    C = []
    for u, r in zip(uni, res):
        if not r or len(r[0]) < 260: continue
        cs = r[0]
        for i in range(len(cs) - 12, len(cs) - 1):
            if i < 1: continue
            p, x, n = cs[i - 1]["c"], cs[i], cs[i + 1]
            if x["d"] < "20261210" or n["d"] >= today: continue
            if x["h"] / p - 1 >= 0.12 and x["c"] * x["v"] / 1e8 >= 30:
                hi = max(y["h"] for y in cs[max(0, i - 250):i])
                C.append({"code": u[0], "d": x["d"], "p": p, "x": x, "n": n, "newhi": x["h"] > hi})
    print("[P] 후보(그날 장중 +12% 이상 닿음)", len(C))
    def mins(c):
        try:
            M = json.loads(E.http_get(f"https://api.stock.naver.com/chart/domestic/item/{c['code']}/minute?startDateTime={c['d']}0900&endDateTime={c['d']}1530"))
            return [m for m in M if m["localDateTime"][:8] == c["d"]]
        except Exception:
            return []
    with ThreadPoolExecutor(6) as ex:
        MS = list(ex.map(mins, C))
    rows = []
    for c, M in zip(C, MS):
        if len(M) < 300: continue
        b = [m for m in M if m["localDateTime"][8:12] <= "1400"]
        if not b: continue
        px = b[-1]["currentPrice"]; g = px / c["p"] - 1
        if not (0.10 <= g < 0.28): continue
        amt14 = sum(m["currentPrice"] * (m.get("accumulatedTradingVolume") and 0 or 0) for m in b)
        x, n = c["x"], c["n"]
        lu_close = x["c"] / c["p"] - 1 >= 0.295
        rule = (n["o"] / px - 1) if n["o"] > px else (-0.07 if n["l"] <= px * 0.93 else (0.15 if n["h"] >= px * 1.15 else n["c"] / px - 1))
        rows.append({"d": c["d"], "code": c["code"], "g": g, "newhi": c["newhi"], "lu": lu_close,
                     "close": x["c"] / px - 1, "nopen": n["o"] / px - 1, "rule": rule})
    n = len(rows)
    print("[P] 14:00에 +10~28%였던 사례", n, sorted({r['d'] for r in rows}))
    if not n: return
    def st_(v):
        k = len(v); return f"{k}회 승률 {sum(1 for x in v if x > 0) / k * 100:.0f}% 평균 {sum(v) / k * 100:+.2f}% 최악 {min(v) * 100:.1f}%" if k else "0회"
    for lab, G in (("전체", rows), ("14시 +20~28%", [r for r in rows if r["g"] >= 0.20]), ("14시 +10~20%", [r for r in rows if r["g"] < 0.20]),
                   ("+ 52주 신고가", [r for r in rows if r["newhi"]]), ("결국 상한가 마감(사후)", [r for r in rows if r["lu"]]), ("상한가 못 감(사후)", [r for r in rows if not r["lu"]])):
        print(f"[P] ■ {lab}: 상한가 마감 비율 {sum(1 for r in G if r['lu']) / max(1, len(G)) * 100:.0f}%")
        print("[P]   그날 종가에 팔기:", st_([r["close"] - COST for r in G]))
        print("[P]   다음날 시초가에 팔기:", st_([r["nopen"] - COST for r in G]))
        print("[P]   단타 규칙(다음날 시초가 플러스 전량 / −7 / +15 / 종가):", st_([r["rule"] - COST for r in G]))


def part_easy():
    """체결 쉬운 단타 후보 비교 (6년 일봉, 거래대금 100억↑ 유동성 종목, 비용 0.23%)"""
    import math
    C2 = 0.0023
    today = E.now_kst().strftime("%Y%m%d")
    uni = E.get_universe(40)
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda u: F.load(u[0]), uni))
    T = {k: [] for k in ("A 급락 반등: −5%↓ 마감·200일선 위 → 종가 매수, 다음날 시초가 매도",
                         "A2 급락 반등: 위와 같고 다음날 종가 매도",
                         "B 갭하락 반등: 시초가 −3%↓·200일선 위 → 시초가 매수, 그날 종가 매도",
                         "B2 갭하락 −5%↓·200일선 위 → 시초가 매수, 종가 매도",
                         "C 강한 마감: +3~8%·고가 마감·신고가 → 종가 매수, 다음날 시초가 매도",
                         "C2 강한 마감 +3~8%·고가 마감(신고가 무관) → 종가 매수, 다음날 시초가 매도",
                         "D 3일 연속 하락·200일선 위 → 종가 매수, 다음날 종가 매도",
                         "E 눌림 반등: 20일선 위 상승추세에서 −3~−6% 하락 마감 → 종가 매수, 다음날 시초가 매도")}
    for u, r in zip(uni, res):
        if not r or len(r[0]) < 260:
            continue
        cs = r[0]
        c = [x["c"] for x in cs]
        for i in range(210, len(cs) - 1):
            x, p, n = cs[i], cs[i - 1], cs[i + 1]
            if n["d"] >= today or p["c"] <= 0:
                continue
            amt = x["c"] * x["v"] / 1e8
            if amt < 100:
                continue
            ma200 = sum(c[i - 199:i + 1]) / 200
            ma20 = sum(c[i - 19:i + 1]) / 20
            ch = x["c"] / p["c"] - 1
            gap = x["o"] / p["c"] - 1
            d = x["d"]
            if ch <= -0.05 and x["c"] > ma200:
                T["A 급락 반등: −5%↓ 마감·200일선 위 → 종가 매수, 다음날 시초가 매도"].append((d, n["o"] / x["c"] - 1 - C2, amt))
                T["A2 급락 반등: 위와 같고 다음날 종가 매도"].append((d, n["c"] / x["c"] - 1 - C2, amt))
            if gap <= -0.03 and p["c"] > sum(c[i - 200:i]) / 200:
                T["B 갭하락 반등: 시초가 −3%↓·200일선 위 → 시초가 매수, 그날 종가 매도"].append((d, x["c"] / x["o"] - 1 - C2, amt))
                if gap <= -0.05:
                    T["B2 갭하락 −5%↓·200일선 위 → 시초가 매수, 종가 매도"].append((d, x["c"] / x["o"] - 1 - C2, amt))
            if 0.03 <= ch < 0.08 and x["c"] >= x["h"] * 0.99:
                T["C2 강한 마감 +3~8%·고가 마감(신고가 무관) → 종가 매수, 다음날 시초가 매도"].append((d, n["o"] / x["c"] - 1 - C2, amt))
                if x["c"] > max(y["h"] for y in cs[i - 250:i]):
                    T["C 강한 마감: +3~8%·고가 마감·신고가 → 종가 매수, 다음날 시초가 매도"].append((d, n["o"] / x["c"] - 1 - C2, amt))
            if c[i] < c[i - 1] < c[i - 2] < c[i - 3] and x["c"] > ma200:
                T["D 3일 연속 하락·200일선 위 → 종가 매수, 다음날 종가 매도"].append((d, n["c"] / x["c"] - 1 - C2, amt))
            if -0.06 < ch <= -0.03 and x["c"] > ma20 > sum(c[i - 39:i - 19]) / 20:
                T["E 눌림 반등: 20일선 위 상승추세에서 −3~−6% 하락 마감 → 종가 매수, 다음날 시초가 매도"].append((d, n["o"] / x["c"] - 1 - C2, amt))
    for k, L in T.items():
        if not L:
            print("[EZ]", k, "0회"); continue
        v = [r for _, r, _ in L]
        yr = {}
        for d, r_, _ in L: yr.setdefault(d[:4], []).append(r_)
        byd = {}
        for d, r_, a in L: byd.setdefault(d, []).append((a, r_))
        top = [max(g)[1] for d, g in sorted(byd.items())]     # 하루 1종목(거래대금 1등)
        eq, pk, mdd = 1.0, 1.0, 0.0
        for r_ in top:
            eq *= 1 + r_ / 3; pk = max(pk, eq); mdd = min(mdd, eq / pk - 1)   # 투자금의 1/3만
        print(f"[EZ] ■ {k}")
        print(f"[EZ]   전체 {len(v)}회 승률 {sum(1 for x in v if x > 0) / len(v) * 100:.1f}% 평균 {sum(v) / len(v) * 100:+.2f}% 최악 {min(v) * 100:.1f}% | 연도별 {{{', '.join(f'{y}: {sum(a) / len(a) * 100:+.2f}' for y, a in sorted(yr.items()))}}}")
        print(f"[EZ]   하루 1종목(거래대금 1등): {len(top)}일 승률 {sum(1 for x in top if x > 0) / len(top) * 100:.1f}% 평균 {sum(top) / len(top) * 100:+.2f}% · 1/3 투자 시 6년 누적 {(eq - 1) * 100:+.0f}% · 최대낙폭 {mdd * 100:.1f}%")


if __name__ == "__main__":
    if os.environ.get("TEN_EASY"):
        part_easy(); raise SystemExit
    if os.environ.get("TEN_2PM"):
        part_2pm(); raise SystemExit
    if os.environ.get("TEN_OPEN"):
        ev = load_events(); print("후보", len(ev)); part_open(ev); raise SystemExit
    ev = load_events()
    print("후보", len(ev))
    part_a(ev)
    part_b(ev)
