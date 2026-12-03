# -*- coding: utf-8 -*-
"""
패턴 연구: 6년치 데이터로 매수 패턴 × 매도 규칙을 찾고, 안 본 기간(2024~)에서 검증
  python engine/research.py
결과: docs/data/research.json
"""
import json
import os, sys, json, math, time
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine as E

COST = 0.003
MAPS = {}
SPLIT = "20240101"          # 이전 = 학습(고르는 기간), 이후 = 검증(안 본 기간)
HOLD_MAX = 40


def load(code):
    try:
        cs = E.get_candles(code, 1550)
    except Exception:
        return None
    if len(cs) < 400:
        return None
    df = pd.DataFrame(cs)
    return df


def indicators(df):
    c, h, l, o, v = df.c, df.h, df.l, df.o, df.v
    for n in (5, 20, 60, 120, 200):
        df[f"ma{n}"] = c.rolling(n).mean()
    df["vma20"] = v.shift(1).rolling(20).mean()
    df["amt20"] = (c * v).rolling(20).mean() / 1e8
    df["hi120"] = h.rolling(120).max()
    df["lo60"] = l.rolling(60).min()
    df["hi250p"] = h.shift(1).rolling(250).max()
    d = c.diff()
    up, dn = d.clip(lower=0), (-d).clip(lower=0)
    rs = up.ewm(alpha=0.5, adjust=False).mean() / dn.ewm(alpha=0.5, adjust=False).mean().replace(0, np.nan)
    df["rsi2"] = 100 - 100 / (1 + rs)
    return df


def patterns(df):
    c, o, h, l, v = df.c, df.o, df.h, df.l, df.v
    m5, m20, m60, m120, m200 = df.ma5, df.ma20, df.ma60, df.ma120, df.ma200
    liquid = (df.amt20 >= 20) & (c >= 1000)
    cross560 = (m5 > m60) & (m5.shift(1) <= m60.shift(1))
    gc_recent = cross560 | cross560.shift(1, fill_value=False) | cross560.shift(2, fill_value=False) | cross560.shift(3, fill_value=False)
    P = {}
    P["리치맘 저점 골든크로스"] = liquid & gc_recent & (m5 > m20) & (m20 > m60) & (c / df.hi120 - 1 <= -0.20) & (c / df.lo60 - 1 <= 0.25)
    P["상승 중 눌림목"] = liquid & (m20 > m60) & (m60 > m60.shift(20)) & (c > m60) & (l <= m20 * 1.01) & (c > m20) & (c > o)
    P["52주 신고가 돌파"] = liquid & (c > df.hi250p) & (v >= 2 * df.vma20) & (c > o)
    P["바닥권 거래량 폭발"] = liquid & (v >= 3 * df.vma20) & (c / o - 1 >= 0.05) & (c < m120)
    P["상승장 과매도 반등"] = liquid & (c > m200) & (df.rsi2 < 10)
    cross2060 = (m20 > m60) & (m20.shift(1) <= m60.shift(1))
    P["20·60일선 골든크로스"] = liquid & cross2060 & (c > m20)
    return P


RULES = []
for st in (3, 5, 7, 10):
    for tg in (10, 15, 20, 30, None):
        RULES.append({"stop": st, "target": tg, "trail": None, "hold": HOLD_MAX})
for st in (5, 7):
    for tr in (5, 8, 12):
        RULES.append({"stop": st, "target": None, "trail": tr, "hold": HOLD_MAX})
for st in (5, 7):
    for hd in (5, 10, 20):
        RULES.append({"stop": st, "target": None, "trail": None, "hold": hd})
RULES.append({"stop": 5, "target": None, "trail": None, "hold": 10, "ma5exit": True})


def rule_name(r):
    if r.get("ma5exit"):
        return f"손절 −{r['stop']}% / 5일선 위로 오르면 매도 (최대 {r['hold']}일)"
    s = f"손절 −{r['stop']}%"
    if r["target"]:
        s += f" / 목표 +{r['target']}%"
    if r["trail"]:
        s += f" / 최고가 대비 −{r['trail']}% 추적매도"
    if not r["target"] and not r["trail"]:
        s += f" / {r['hold']}일 보유 후 매도"
    elif r["hold"] != HOLD_MAX:
        s += f" / 최대 {r['hold']}일"
    return s


def simulate(o, h, l, c, m5, i, entry, r):
    """i일에 entry 가격으로 산 뒤 규칙대로 청산 → (수익률, 보유일, 사유)"""
    stop = entry * (1 - r["stop"] / 100)
    tgt = entry * (1 + r["target"] / 100) if r["target"] else None
    peak = entry
    n = len(c)
    for j in range(i + 1, min(n, i + 1 + r["hold"])):
        if r["trail"]:
            stop = max(stop, peak * (1 - r["trail"] / 100))
        if l[j] <= stop:
            px = min(o[j], stop)
            return px / entry - 1 - COST, j - i, "손절" if px < entry else "추적매도"
        if tgt and h[j] >= tgt:
            px = max(o[j], tgt)
            return px / entry - 1 - COST, j - i, "익절"
        if r.get("ma5exit") and c[j] > m5[j]:
            return c[j] / entry - 1 - COST, j - i, "반등매도"
        peak = max(peak, c[j])
    j = min(n - 1, i + r["hold"])
    if j <= i:
        return None
    return c[j] / entry - 1 - COST, j - i, "기간만료"


def stats(rets):
    if not rets:
        return {"n": 0}
    a = np.array(rets) * 100
    g, b = a[a > 0].sum(), -a[a <= 0].sum()
    return {"n": int(len(a)), "win": round(float((a > 0).mean() * 100), 1), "avg": round(float(a.mean()), 2),
            "med": round(float(np.median(a)), 2), "pf": round(float(g / b), 2) if b > 0 else 99.0,
            "worst": round(float(a.min()), 1)}


def main():
    t0 = time.time()
    uni = E.get_universe(10)
    print(f"[연구] {len(uni)}종목 6년치 시세 수집")
    data = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for u, df in zip(uni, ex.map(lambda u: load(u[0]), uni)):
            if df is not None:
                data[u[0]] = (u, indicators(df))
    idx = {}
    for sym in ("KOSPI", "KOSDAQ"):
        ind = E.Ind(E.get_candles(sym, 1600))
        idx[sym] = {ind.d[i]: E.light_of(ind, i) for i in range(len(ind.d))}
    print(f"[연구] {len(data)}종목 · {time.time() - t0:.0f}초")

    # 신호 모으기
    sigs = {}
    for code, (u, df) in data.items():
        P = patterns(df)
        d = df.d.values
        for name, mask in P.items():
            last = -99
            for i in np.flatnonzero(mask.values):
                if i < 250 or i >= len(df) - 1 or i - last < 5:
                    continue
                last = i
                sigs.setdefault(name, []).append((code, i, d[i], idx[u[2]].get(d[i], "yellow")))
    for k, v in sigs.items():
        print(f"[연구] 패턴 {k}: 신호 {len(v)}개")

    # 빠른 계산용 리스트 캐시
    L = {code: (df.o.tolist(), df.h.tolist(), df.l.tolist(), df.c.tolist(), df.ma5.tolist()) for code, (u, df) in data.items()}
    for code, (u, df) in data.items():
        MAPS[code] = {d: k for k, d in enumerate(df.d.values)}
    # 패턴 × 규칙 × (시장필터 유무) × (종가매수 / 다음날 시가매수)
    rows = []
    for pname, S in sigs.items():
        for regime in (False, True):
            SS = [x for x in S if not regime or x[3] != "red"]
            for entry_mode in (("close", "nextopen") if pname == "리치맘 저점 골든크로스" else ("close",)):
                for r in RULES:
                    IS, OOS, years = [], [], {}
                    for code, i, day, lt in SS:
                        o, h, l, c, m5 = L[code]
                        if entry_mode == "close":
                            ent, ii = c[i], i
                        else:
                            if i + 1 >= len(c):
                                continue
                            ent, ii = o[i + 1], i + 1
                            # 다음날 시가로 산 날의 장중 움직임도 반영: 하루 앞당겨 시뮬
                            ii = i
                        res = simulate(o, h, l, c, m5, ii, ent, r)
                        if not res:
                            continue
                        (IS if day < SPLIT else OOS).append(res[0])
                        years.setdefault(day[:4], []).append(res[0])
                    rows.append({"pattern": pname, "regime": regime, "entry": entry_mode, "rule": rule_name(r), "r": r,
                                 "is": stats(IS), "oos": stats(OOS),
                                 "years": {y: round(float(np.mean(v) * 100), 2) for y, v in sorted(years.items())},
                                 "yn": {y: len(v) for y, v in sorted(years.items())}})
        print(f"[연구] {pname} 완료 · {time.time() - t0:.0f}초")

    # 학습 기간 기대수익(평균) 기준으로 패턴별 최고 규칙 선택 → 검증 기간 성적
    best = []
    for pname in sigs:
        cand = [x for x in rows if x["pattern"] == pname and x["is"].get("n", 0) >= 60]
        if not cand:
            continue
        b = max(cand, key=lambda x: x["is"]["avg"] * min(1, x["is"]["n"] / 200))
        best.append(b)
    best.sort(key=lambda x: -x["oos"].get("avg", -99))

    # 상위 패턴: 300만 원 · 5종목 포트폴리오, 연도별 수익
    port = []
    for b in best[:4]:
        port.append(portfolio(b, sigs[b["pattern"]], data))
    out = {"time": E.now_kst().strftime("%Y-%m-%d %H:%M"), "stocks": len(data), "split": SPLIT,
           "best": best, "portfolio": port,
           "entry_compare": [x for x in rows if x["pattern"] == "리치맘 저점 골든크로스" and x["regime"] and
                             x["r"] == {"stop": 5, "target": 20, "trail": None, "hold": HOLD_MAX}],
           "secs": round(time.time() - t0)}
    E.jsave(os.path.join(E.DOCS_DATA, "research.json"), out)
    for b in best:
        print(f"[BEST] {b['pattern']:<14} | {b['rule']:<36} | 시장필터 {'O' if b['regime'] else 'X'} | {'종가' if b['entry'] == 'close' else '다음날시가'}"
              f" | 학습 n{b['is']['n']} 승률{b['is']['win']}% 평균{b['is']['avg']}% PF{b['is']['pf']}"
              f" | 검증 n{b['oos'].get('n')} 승률{b['oos'].get('win')}% 평균{b['oos'].get('avg')}% PF{b['oos'].get('pf')}")
    for p in port:
        print(f"[PORT] {p['label']} | 학습기간 {p['is_total']}% 낙폭 {p['is_mdd']}% | 검증기간 {p['oos_total']}% 낙폭 {p['oos_mdd']}% | 연도별 {p['years']}")
    for x in out["entry_compare"]:
        print(f"[ENTRY] {x['entry']} 학습 평균 {x['is'].get('avg')}% 검증 평균 {x['oos'].get('avg')}%")


def portfolio(b, S, data, capital=3_000_000, slots=5):
    r, regime, entry_mode = b["r"], b["regime"], b["entry"]
    by_day = {}
    for code, i, day, lt in S:
        if regime and lt == "red":
            continue
        by_day.setdefault(day, []).append((code, i))
    all_days = sorted({d for _, df in data.values() for d in df.d.values[250:]})

    def run(days):
        cash, pos, eq_hist = float(capital), {}, []
        peak, mdd, yearly, y0 = capital, 0.0, {}, None
        for day in days:
            for code in list(pos):
                p = pos[code]
                df = data[code][1]
                j = p["map"].get(day)
                if j is None or j <= p["i"]:
                    continue
                o, h, l, c = df.o.values[j], df.h.values[j], df.l.values[j], df.c.values[j]
                if r["trail"]:
                    p["stop"] = max(p["stop"], p["peak"] * (1 - r["trail"] / 100))
                ex = None
                if l <= p["stop"]:
                    ex = min(o, p["stop"])
                elif r["target"] and h >= p["e"] * (1 + r["target"] / 100):
                    ex = max(o, p["e"] * (1 + r["target"] / 100))
                elif r.get("ma5exit") and c > df.ma5.values[j]:
                    ex = c
                elif j - p["i"] >= r["hold"]:
                    ex = c
                p["peak"] = max(p["peak"], c)
                p["last"] = c
                if ex:
                    cash += ex * p["q"] * (1 - COST)
                    del pos[code]
            eq = cash + sum(p["q"] * p["last"] for p in pos.values())
            if y0 is None or day[:4] != y0[0]:
                if y0:
                    yearly[y0[0]] = round((eq / y0[1] - 1) * 100, 1)
                y0 = (day[:4], eq)
            peak = max(peak, eq)
            mdd = min(mdd, (eq / peak - 1) * 100)
            free = slots - len(pos)
            for code, i in sorted(by_day.get(day, []), key=lambda x: -data[x[0]][1].v.values[x[1]] / max(1, data[x[0]][1].vma20.values[x[1]] or 1)):
                if free <= 0:
                    break
                if code in pos:
                    continue
                df = data[code][1]
                px = df.c.values[i] if entry_mode == "close" else (df.o.values[i + 1] if i + 1 < len(df) else None)
                if not px:
                    continue
                q = int(min(cash, eq / slots) // px)
                if q < 1:
                    continue
                cash -= px * q
                pos[code] = {"e": px, "q": q, "i": i, "stop": px * (1 - r["stop"] / 100), "peak": px, "last": px,
                             "map": MAPS[code]}
                free -= 1
        if y0:
            yearly[y0[0]] = round((eq / y0[1] - 1) * 100, 1)
        return round((eq / capital - 1) * 100, 1), round(mdd, 1), yearly

    is_t, is_m, y1 = run([d for d in all_days if d < SPLIT])
    oos_t, oos_m, y2 = run([d for d in all_days if d >= SPLIT])
    return {"label": f"{b['pattern']} · {b['rule']}", "is_total": is_t, "is_mdd": is_m,
            "oos_total": oos_t, "oos_mdd": oos_m, "years": {**y1, **y2}}





# ═══════════════ 익일 상한가 연구 ═══════════════
def limitup():
    t0 = time.time()
    uni = E.get_universe(40)          # 시장별 최대 2,000종목 (소형주 포함)
    print(f"[상한가] {len(uni)}종목 수집")
    data = {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        for u, df in zip(uni, ex.map(lambda u: load(u[0]), uni)):
            if df is not None:
                data[u[0]] = (u, indicators(df))
    print(f"[상한가] {len(data)}종목 · {time.time() - t0:.0f}초")
    groups = {}
    total_days, total_lu = 0, 0
    for code, (u, df) in data.items():
        c, o, h, l, v = df.c.values, df.o.values, df.h.values, df.l.values, df.v.values
        vma, hi250, amt = df.vma20.values, df.hi250p.values, df.amt20.values
        for i in range(251, len(c) - 1):
            p = c[i - 1]
            if p <= 0 or c[i] < 500:
                continue
            r = c[i] / p - 1
            nxt_lu = c[i + 1] / c[i] - 1 >= 0.295
            total_days += 1
            total_lu += int(nxt_lu)
            vr = v[i] / vma[i] if vma[i] and vma[i] > 0 else 0
            tags = []
            if r >= 0.295:
                tags.append("오늘 상한가")
                if c[i] > hi250[i]:
                    tags.append("오늘 상한가 + 52주 신고가")
                if vr >= 10:
                    tags.append("오늘 상한가 + 거래량 10배↑")
            elif r >= 0.15:
                tags.append("오늘 +15~29%")
                if vr >= 5:
                    tags.append("오늘 +15~29% + 거래량 5배↑")
                if h[i] / p - 1 >= 0.295:
                    tags.append("장중 상한가 찍고 밀림")
            elif r >= 0.07 and vr >= 5 and c[i] > hi250[i]:
                tags.append("+7%↑ + 거래량 5배 + 52주 신고가")
            # ── 오늘 상한가가 아닌 종목 (확장 조건) ──
            if r < 0.295:
                at_hi = c[i] >= h[i] * 0.995
                pr = c[i - 1] / c[i - 2] - 1 if c[i - 2] > 0 else 0
                lo120 = min(l[i - 119:i + 1]); hi120 = max(h[i - 119:i + 1])
                if 0.20 <= r < 0.295 and at_hi:
                    tags.append("[비상한가] +20~29% 고가 마감")
                if 0.10 <= r < 0.20 and at_hi and vr >= 3:
                    tags.append("[비상한가] +10~20% 고가 마감 + 거래량 3배")
                if 0.05 <= r < 0.15 and at_hi and vr >= 3 and c[i] > hi250[i]:
                    tags.append("[비상한가] +5~15% 신고가 고가 마감 + 거래량 3배")
                if 0.03 <= r < 0.10 and c[i] > hi250[i] and vr >= 3:
                    tags.append("[비상한가] 52주 신고가 돌파 +3~10% + 거래량 3배")
                if r >= 0.10 and vr >= 5 and hi120 > 0 and c[i] < hi120 * 0.6:
                    tags.append("[비상한가] 바닥권(120일 고점 −40%↓) +10%↑ 거래량 5배")
                if r >= 0.10 and vr >= 5 and c[i] < 3000:
                    tags.append("[비상한가] 3천원 미만 저가주 +10%↑ 거래량 5배")
                if pr >= 0.295 and -0.05 <= r <= 0.05:
                    tags.append("[비상한가] 어제 상한가 → 오늘 ±5% 쉬어감")
                if pr >= 0.295 and -0.15 <= r < -0.05:
                    tags.append("[비상한가] 어제 상한가 → 오늘 −5~15% 눌림")
                if pr >= 0.295 and r >= 0.05:
                    tags.append("[비상한가] 어제 상한가 → 오늘 +5~29%")
                if i >= 3 and all(c[k] > c[k - 1] * 1.03 for k in (i - 2, i - 1, i)) and vr >= 2:
                    tags.append("[비상한가] 3일 연속 +3%↑ + 거래량 2배")
                vma5 = v[i - 5:i].mean() if i >= 5 else 0
                if r >= 0.08 and vma[i] and vma5 < vma[i] * 0.5 and vr >= 5:
                    tags.append("[비상한가] 거래 말라 있다가 +8%↑ 거래량 폭발")
            for t in tags:
                g = groups.setdefault(t, {"n": 0, "lu": 0, "gap": [], "cc": [], "best": []})
                g["n"] += 1
                g["lu"] += int(nxt_lu)
                g["gap"].append(o[i + 1] / c[i] - 1)      # 다음날 시가 (오늘 종가에 샀을 때)
                g["cc"].append(c[i + 1] / c[i] - 1)       # 다음날 종가
                g["best"].append(h[i + 1] / c[i] - 1)
    out = {"time": E.now_kst().strftime("%Y-%m-%d %H:%M"), "stocks": len(data),
           "base": {"days": total_days, "lu": total_lu, "rate": round(total_lu / max(1, total_days) * 100, 3)}, "groups": []}
    print(f"[상한가] 기본 확률: 아무 종목이나 다음날 상한가 {total_lu}/{total_days} = {out['base']['rate']}%")
    for t, g in groups.items():
        gap, cc = np.array(g["gap"]) * 100, np.array(g["cc"]) * 100
        row = {"tag": t, "n": g["n"], "lu_rate": round(g["lu"] / g["n"] * 100, 1),
               "gap_avg": round(float(gap.mean()), 2), "cc_avg": round(float(cc.mean() - COST * 100), 2),
               "cc_med": round(float(np.median(cc)), 2), "cc_win": round(float((cc > COST * 100).mean() * 100), 1),
               "cc_p10": round(float(np.percentile(cc, 10)), 1), "cc_worst": round(float(cc.min()), 1)}
        out["groups"].append(row)
        print(f"[LU] {t:<26} n{row['n']:>6} 다음날상한가 {row['lu_rate']:>5}% | 종가매수→다음날종가 평균 {row['cc_avg']:>6}% 중앙 {row['cc_med']:>6}% 수익확률 {row['cc_win']:>5}% 하위10% {row['cc_p10']:>6}% 최악 {row['cc_worst']}% | 시가갭 {row['gap_avg']}%")
    out["groups"].sort(key=lambda r: -r["lu_rate"])
    E.jsave(os.path.join(E.DOCS_DATA, "limitup.json"), json.loads(json.dumps(out, default=float)))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "limitup":
        limitup()
    else:
        main()
