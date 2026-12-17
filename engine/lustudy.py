# -*- coding: utf-8 -*-
"""
⚡ 단타 극대화 연구 (2020~2026)
 상한가 마감 종목을 종가(시간외 종가)에 사서 다음날 규칙대로 파는 전략의 선정 조건 × 매도 규칙 × 종목 수 비교
 같은 날 고점·저점 순서는 알 수 없어서, 손절과 익절이 같은 날 둘 다 닿으면 '손절 먼저'로 보수적으로 계산
 결과: docs/data/lustudy.json
"""
import json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine as E
import factors as F

COST = 0.003


def exit_ret(e, n, n2, rule):
    """e: 매수가, n: 다음날 봉, n2: 그다음날 봉, rule: (익절%, 손절%, 상한가 홀딩)"""
    tg, st, hold = rule
    o, h, l, c = n["o"], n["h"], n["l"], n["c"]
    up, dn = e * (1 + tg / 100) if tg else None, e * (1 - st / 100)
    if o <= dn:
        return o / e - 1
    if up and o >= up:
        return o / e - 1
    hit_dn, hit_up = l <= dn, bool(up and h >= up)
    if hit_dn:
        return -st / 100
    if hold and c >= e * 1.295 and n2:        # 상한가 마감이면 다음날 시초가 매도
        return n2["o"] / e - 1
    if hit_up:
        return tg / 100
    return c / e - 1


def split_ret(e, n, n2, a, b, st, be=False):
    """절반은 a% 익절, 나머지 절반은 b% 익절(없으면 종가). 손절 st%는 공통.
    be=True: 첫 익절 뒤 나머지는 본전(매수가)에서 정리 — 같은 날 순서를 몰라 저가가 매수가 이하면 본전으로 계산"""
    o, h, l, c = n["o"], n["h"], n["l"], n["c"]
    dn = e * (1 - st / 100)
    if o <= dn:
        return o / e - 1
    if o >= e * (1 + a / 100):                    # 시초가부터 첫 익절선 위
        r1 = o / e - 1
        if b and h >= e * (1 + b / 100):
            r2 = max(o / e - 1, b / 100)
        elif be and l <= e:
            r2 = 0.0
        else:
            r2 = c / e - 1
        return (r1 + r2) / 2
    if l <= dn:                                    # 보수적: 손절 먼저
        return -st / 100
    if h < e * (1 + a / 100):
        return c / e - 1
    r1 = a / 100
    if b and h >= e * (1 + b / 100):
        r2 = b / 100
    elif be and l <= e:
        r2 = 0.0
    else:
        r2 = c / e - 1
    return (r1 + r2) / 2


def split_main():
    """LS_MODE=split: 분할 익절 비교 (현재 선정 조건, 손절 −7%)"""
    t0 = time.time()
    uni = E.get_universe(40)
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda u: F.load(u[0]), uni))
    ev = []
    for u, r in zip(uni, res):
        if not r or len(r[0]) < 60:
            continue
        cs = r[0]
        for i in range(250, len(cs) - 2):
            p, x = cs[i - 1]["c"], cs[i]
            if p <= 0 or x["c"] / p - 1 < 0.295 or x["c"] < x["h"] * 0.999:
                continue
            amt = x["c"] * x["v"] / 1e8
            hi = max(y["h"] for y in cs[i - 250:i])
            if amt < 50 or x["c"] <= hi:
                continue
            ev.append({"code": u[0], "d": x["d"], "e": x["c"], "amt": amt, "n": cs[i + 1], "n2": cs[i + 2]})
    need = sorted({e["code"] for e in ev})
    with ThreadPoolExecutor(6) as ex:
        D = dict(zip(need, ex.map(lambda c: E.get_disc(c, "20191001", max_pages=15), need)))
    from datetime import datetime, timedelta
    ev2 = []
    for e in ev:
        ds = D.get(e["code"])
        if ds is None:
            continue
        lim = (datetime.strptime(e["d"], "%Y%m%d") - timedelta(days=90)).strftime("%Y%m%d")
        if not any(any(w in t for w in E.BAD_WORDS) and "무상" not in t for d, t in ds if lim <= d <= e["d"]):
            ev2.append(e)
    print(f"[분할익절] 대상 {len(ev2)}건 · {time.time()-t0:.0f}초")
    if os.environ.get("LS_MODE") == "gap":
        return gap_eval(ev2)
    R = {
        "현재: 15% 전량": lambda e: exit_ret(e["e"], e["n"], e["n2"], (15, 7, False)),
        "15% 절반 + 29% 절반(못 가면 종가)": lambda e: split_ret(e["e"], e["n"], e["n2"], 15, 29, 7),
        "15% 절반 + 20% 절반": lambda e: split_ret(e["e"], e["n"], e["n2"], 15, 20, 7),
        "15% 절반 + 나머지 종가": lambda e: split_ret(e["e"], e["n"], e["n2"], 15, None, 7),
        "15% 절반 + 29% 절반(본전 보호)": lambda e: split_ret(e["e"], e["n"], e["n2"], 15, 29, 7, be=True),
        "10% 절반 + 20% 절반": lambda e: split_ret(e["e"], e["n"], e["n2"], 10, 20, 7),
        "29% 전량(상한가만)": lambda e: exit_ret(e["e"], e["n"], e["n2"], (29, 7, False)),
    }
    by_day = {}
    for e in ev2:
        by_day.setdefault(e["d"], []).append(e)
    days = sorted(by_day)
    out = []
    for rn, f in R.items():
        eq, peak, mdd, rets, yearly = 1.0, 1.0, 0.0, [], {}
        for d in days:
            c = sorted(by_day[d], key=lambda e: -e["amt"])[:2]
            rs = [f(e) - COST for e in c]
            rets += rs
            day_r = sum(rs) / 2
            eq *= 1 + day_r
            peak = max(peak, eq)
            mdd = min(mdd, eq / peak - 1)
            yearly[d[:4]] = yearly.get(d[:4], 1.0) * (1 + day_r)
        win = sum(1 for r in rets if r > 0) / len(rets)
        hit29 = sum(1 for e in ev2 if e["n"]["h"] >= e["e"] * 1.29)
        out.append({"rule": rn, "n": len(rets), "win": round(win * 100, 1), "avg": round(sum(rets) / len(rets) * 100, 2),
                    "mdd": round(mdd * 100, 1), "yearly": {k: round((v - 1) * 100, 1) for k, v in yearly.items()}})
        print(f"[SP] {rn:<26} {len(rets):>4}회 승률 {win*100:>5.1f}% 평균 {sum(rets)/len(rets)*100:>5.2f}% 낙폭 {mdd*100:>6.1f}% 연도별 {out[-1]['yearly']}")
    h15 = sum(1 for e in ev2 if e["n"]["h"] >= e["e"] * 1.15)
    print(f"[SP] 다음날 +15% 닿은 비율 {h15/len(ev2)*100:.1f}% · +29% 닿은 비율 {hit29/len(ev2)*100:.1f}% (전체 {len(ev2)}건)")
    E.jsave(os.path.join(E.DOCS_DATA, "lusplit.json"), {"rows": out, "hit15": round(h15/len(ev2)*100, 1), "hit29": round(hit29/len(ev2)*100, 1)})


def gap_ret(e, n, n2, st=7, tg=15, up_open=None, dn_open=None):
    """다음날 시초가 대응: up_open% 이상 갭상승이면 시초가 전량, dn_open% 이하 갭하락이면 시초가 전량"""
    o = n["o"]
    if up_open is not None and o >= e * (1 + up_open / 100):
        return o / e - 1
    if dn_open is not None and o <= e * (1 + dn_open / 100):
        return o / e - 1
    return exit_ret(e, n, n2, (tg, st, False))


def gap_eval(ev2):
    from datetime import datetime
    R = {"현재: 15% 전량 · 손절 7 · 종가 정리": {},
         "시초가 +10%↑면 시초가에 전량": {"up_open": 10},
         "시초가 +7%↑면 시초가에 전량": {"up_open": 7},
         "시초가 +5%↑면 시초가에 전량": {"up_open": 5},
         "시초가 −3%↓면 시초가에 정리": {"dn_open": -3},
         "시초가 −5%↓면 시초가에 정리": {"dn_open": -5},
         "시초가 +10%↑ 전량 / −5%↓ 정리": {"up_open": 10, "dn_open": -5}}
    by_day = {}
    for e in ev2:
        by_day.setdefault(e["d"], []).append(e)
    days = sorted(by_day)
    out = []
    for rn, kw in R.items():
        for wk in (None, "금요일 매수 제외"):
            eq, peak, mdd, rets, yearly = 1.0, 1.0, 0.0, [], {}
            for d in days:
                if wk and datetime.strptime(d, "%Y%m%d").weekday() == 4:
                    continue
                c = sorted(by_day[d], key=lambda e: -e["amt"])[:2]
                rs = [gap_ret(e["e"], e["n"], e["n2"], **kw) - COST for e in c]
                rets += rs
                day_r = sum(rs) / 2
                eq *= 1 + day_r
                peak = max(peak, eq)
                mdd = min(mdd, eq / peak - 1)
                yearly[d[:4]] = yearly.get(d[:4], 1.0) * (1 + day_r)
            if not rets:
                continue
            win = sum(1 for r in rets if r > 0) / len(rets)
            yy = {k: round((v - 1) * 100) for k, v in yearly.items()}
            lab = rn + (" · " + wk if wk else "")
            out.append({"rule": lab, "n": len(rets), "win": round(win * 100, 1), "avg": round(sum(rets) / len(rets) * 100, 2), "mdd": round(mdd * 100, 1), "yearly": yy})
            print(f"[GAP] {lab:<36} {len(rets):>4}회 승률 {win*100:>5.1f}% 평균 {sum(rets)/len(rets)*100:>5.2f}% 낙폭 {mdd*100:>6.1f}% {yy}")
    fri = [e for e in ev2 if datetime.strptime(e["d"], "%Y%m%d").weekday() == 4]
    if fri:
        fr = [gap_ret(e["e"], e["n"], e["n2"]) - COST for e in fri]
        print(f"[GAP] 금요일 매수만: {len(fr)}회 평균 {sum(fr)/len(fr)*100:.2f}% 승률 {sum(1 for r in fr if r>0)/len(fr)*100:.1f}%")
    E.jsave(os.path.join(E.DOCS_DATA, "lugap.json"), out)


def tier_main():
    """LS_MODE=tier: 단타 1순위(현재 조건)가 없을 때 쓸 2순위 후보의 실제 성적 (시초가+5% / +15% / −7% / 종가 정리)"""
    from datetime import datetime, timedelta
    uni = E.get_universe(40)
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda u: F.load(u[0]), uni))
    ev = []
    for u, r in zip(uni, res):
        if not r or len(r[0]) < 60:
            continue
        cs = r[0]
        for i in range(250, len(cs) - 2):
            p, x = cs[i - 1]["c"], cs[i]
            if p <= 0:
                continue
            ch = x["c"] / p - 1
            amt = x["c"] * x["v"] / 1e8
            hi = max(y["h"] for y in cs[i - 250:i])
            newhi = x["c"] > hi
            lu = ch >= 0.295 and x["c"] >= x["h"] * 0.999
            if lu and newhi and amt >= 50:
                t = "1순위: 상한가+신고가+50억"
            elif lu and newhi and amt >= 20:
                t = "2순위A: 상한가+신고가+20~50억"
            elif lu and amt >= 50:
                t = "2순위B: 상한가(신고가 아님)+50억"
            elif 0.20 <= ch < 0.295 and newhi and x["c"] >= x["h"] * 0.97 and amt >= 50:
                t = "2순위C: +20~29% 고가 마감+신고가+50억"
            else:
                continue
            ev.append({"t": t, "code": u[0], "d": x["d"], "e": x["c"], "amt": amt, "n": cs[i + 1], "n2": cs[i + 2],
                       "fw": cs[i + 1:i + 21], "r20": x["c"] / cs[i - 20]["c"] - 1,
                       "rs": [cs[k]["c"] / cs[k - 1]["c"] - 1 for k in range(i - 60, i)]})
    need = sorted({e["code"] for e in ev})
    with ThreadPoolExecutor(6) as ex:
        D = dict(zip(need, ex.map(lambda c: E.get_disc(c, "20191001", max_pages=15), need)))
    G = {}
    for e in ev:
        ds = D.get(e["code"])
        if ds is None:
            continue
        lim = (datetime.strptime(e["d"], "%Y%m%d") - timedelta(days=90)).strftime("%Y%m%d")
        if any(any(w in t for w in E.BAD_WORDS) and "무상" not in t for d, t in ds if lim <= d <= e["d"]):
            continue
        r = gap_ret(e["e"], e["n"], e["n2"], up_open=5) - COST
        G.setdefault(e["t"], []).append((e["d"], r, e["n"]["o"] / e["e"] - 1 >= 0.05, e["n"]["h"] / e["e"] - 1 >= 0.15, e["n"]["l"] / e["e"] - 1 <= -0.07))
        e["ok"] = True
    if os.environ.get("LS_DIV"):
        rr = lambda e: (e["n"]["o"] / e["e"] - 1) if e["n"]["o"] > e["e"] else gap_ret(e["e"], e["n"], e["n2"])
        try:
            INDS = F.industries()
        except Exception as ex:
            print("[DIV] 업종 실패", ex); INDS = {}
        def corr(a, b):
            n = len(a); ma, mb = sum(a) / n, sum(b) / n
            va = sum((x - ma) ** 2 for x in a); vb = sum((x - mb) ** 2 for x in b)
            return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / ((va * vb) ** 0.5 or 1)
        ind = lambda e: (INDS.get(e["code"]) or (None,))[0]
        okv = [e for e in ev if e.get("ok") and e["t"].startswith(("1순위", "2순위A", "2순위B"))]
        byd = {}
        for e in okv: byd.setdefault(e["d"], []).append(e)
        print("[DIV] 업종 정보 있는 후보", sum(1 for e in okv if ind(e)), "/", len(okv))
        same_ind = sum(1 for d, L in byd.items() if len(L) >= 2 and len({ind(e) for e in L if ind(e)}) < len([e for e in L if ind(e)]))
        print("[DIV] 후보 2개 이상인 날", sum(1 for L in byd.values() if len(L) >= 2), "· 그중 같은 업종 겹치는 날", same_ind)
        def pick(L, N, mode):
            L = sorted(L, key=lambda e: (not e["t"].startswith("1순위"), not e["t"].startswith("2순위A"), -e["amt"]))
            out = []
            for e in L:
                if len(out) >= N: break
                if mode in ("업종", "둘다") and ind(e) and any(ind(x) == ind(e) for x in out): continue
                if mode in ("상관", "둘다") and any(corr(e["rs"], x["rs"]) >= 0.4 for x in out): continue
                out.append(e)
            for e in L:                      # 못 채우면 그냥 채우지 않음(현금) — 비교용으로 '채움' 버전도
                pass
            return out
        for N in (2, 3):
            for mode in ("기본(거래대금 순)", "업종", "상관", "둘다"):
                days, yr, allneg, crash = [], {}, 0, 0
                for d in sorted(byd):
                    c = pick(byd[d], N, mode)
                    rs = [rr(e) - COST for e in c]
                    r = sum(rs) / len(rs)
                    days.append(r); yr.setdefault(d[:4], []).append(r)
                    if len(c) >= 2 and all(x < 0 for x in rs): allneg += 1
                    if r <= -0.05: crash += 1
                multi = sum(1 for L in byd.values() if len(pick(L, N, mode)) >= 2)
                print(f"[DIV] 최대 {N}종목 · {mode}: 이긴 날 {sum(1 for x in days if x > 0) / len(days) * 100:.1f}% · 하루 평균 {sum(days) / len(days) * 100:+.2f}% · 최악 {min(days) * 100:.1f}% · 함께 손실 {allneg}일/{multi}일({allneg / max(1, multi) * 100:.1f}%) · 하루 −5%↓ {crash}일 | 연도별 {{{', '.join(f'{y}: {sum(a) / len(a) * 100:+.2f}' for y, a in sorted(yr.items()))}}}")
        return
    if os.environ.get("LS_THREE"):
        rr = lambda e: (e["n"]["o"] / e["e"] - 1) if e["n"]["o"] > e["e"] else gap_ret(e["e"], e["n"], e["n2"])
        okv = [e for e in ev if e.get("ok")]
        for t0 in ("1순위", "2순위A", "2순위B", "2순위C"):
            L = [e for e in okv if e["t"].startswith(t0)]
            if not L: continue
            v = [rr(e) - COST for e in L]; yr = {}
            for e, r in zip(L, v): yr.setdefault(e["d"][:4], []).append(r)
            neg = [e for e in L if e["n"]["o"] <= e["e"]]
            plus = (len(L) - len(neg)) / len(L) * 100
            h15 = sum(1 for e in neg if e["n"]["h"] >= e["e"] * 1.15 and e["n"]["l"] > e["e"] * 0.93) / len(L) * 100
            stp = sum(1 for e in neg if e["n"]["l"] <= e["e"] * 0.93) / len(L) * 100
            print(f"[THREE] {L[0]['t']}: {len(L)}회 승률 {sum(1 for x in v if x > 0) / len(v) * 100:.1f}% 평균 {sum(v) / len(v) * 100:+.2f}% | 시초가 플러스 {plus:.1f}% · +15% {h15:.1f}% · 손절 {stp:.1f}% | 연도별 {{{', '.join(f'{y}: {sum(a) / len(a) * 100:+.1f}' for y, a in sorted(yr.items()))}}}")
        pools = {"상한가만(1순위+2순위B)": lambda e: e["t"].startswith(("1순위", "2순위B")),
                 "상한가 + 2순위A(20~50억)": lambda e: e["t"].startswith(("1순위", "2순위B", "2순위A")),
                 "상한가 + 2순위C(+20~29% 신고가)": lambda e: e["t"].startswith(("1순위", "2순위B", "2순위C")),
                 "전부(A·B·C)": lambda e: True}
        ndays = len({e["d"] for e in ev})
        for pn, pf in pools.items():
            byd = {}
            for e in okv:
                if pf(e): byd.setdefault(e["d"], []).append(e)
            for N in (2, 3):
                days, yr, k3 = [], {}, 0
                for d in sorted(byd):
                    c = sorted(byd[d], key=lambda e: (not e["t"].startswith("1순위"), not e["t"].startswith("2순위B"), -e["amt"]))[:N]
                    k3 += len(c) >= N
                    r = sum(rr(e) - COST for e in c) / len(c)
                    days.append(r); yr.setdefault(d[:4], []).append(r)
                print(f"[THREE] {pn} · 최대 {N}종목 똑같이: 후보 있는 날 {len(days)}일 ({N}종목 꽉 찬 날 {k3}일) · 이긴 날 {sum(1 for x in days if x > 0) / len(days) * 100:.1f}% · 하루 평균 {sum(days) / len(days) * 100:+.2f}% · 최악 {min(days) * 100:.1f}% | 연도별 {{{', '.join(f'{y}: {sum(a) / len(a) * 100:+.2f}' for y, a in sorted(yr.items()))}}}")
        return
    if os.environ.get("LS_OPEN"):
        ev3 = [e for e in ev if e.get("ok") and (e["t"].startswith("1순위") or e["t"].startswith("2순위B"))]
        R = {"현재 규칙(시초+5%면 시초가, 아니면 −7/+15/15:20)": lambda e: gap_ret(e["e"], e["n"], e["n2"], up_open=5),
             "무조건 시초가 전량": lambda e: e["n"]["o"] / e["e"] - 1,
             "시초가 플러스면 시초가, 마이너스면 −7/+15/15:20": lambda e: gap_ret(e["e"], e["n"], e["n2"], up_open=0),
             "시초가 마이너스면 시초가 정리, 아니면 현재 규칙": lambda e: gap_ret(e["e"], e["n"], e["n2"], up_open=5, dn_open=-0.01)}
        for t0 in ("1순위", "2순위B", ""):
            L = [e for e in ev3 if e["t"].startswith(t0)]
            print(f"[OPEN] ■ {t0 or '1+2순위'} {len(L)}회")
            for k, f in R.items():
                v = [f(e) - COST for e in L]; yr = {}
                for e, r in zip(L, v):
                    yr.setdefault(e["d"][:4], []).append(r)
                print(f"[OPEN]   {k}: 승률 {sum(1 for x in v if x > 0) / len(v) * 100:.1f}% 평균 {sum(v) / len(v) * 100:+.2f}% 최악 {min(v) * 100:.1f}% | 연도별 {{{', '.join(f'{y}: {sum(a) / len(a) * 100:+.1f}' for y, a in sorted(yr.items()))}}}")
        return
    if os.environ.get("LS_MIN"):
        # 다음날 분봉으로 '최고가 시각'과 시각별 매도 성적 (분봉은 최근 약 7거래일만 제공)
        import json as _j
        lim = os.environ.get("LS_MIN_FROM", "20261204")
        evm = [e for e in ev if e["d"] >= lim and e["t"].startswith(("1순위", "2순위B", "2순위A"))]
        print("[MIN] 사례", len(evm))
        T = ["0900", "0905", "0910", "0915", "0920", "0930", "1000", "1100", "1300", "1520"]
        rows = []
        for e in evm:
            d1 = e["n"]["d"]
            try:
                M = _j.loads(E.http_get(f"https://api.stock.naver.com/chart/domestic/item/{e['code']}/minute?startDateTime={d1}0900&endDateTime={d1}1530"))
            except Exception as ex:
                print("[MIN] 실패", e["code"], ex); continue
            M = [m for m in M if m["localDateTime"][:8] == d1]
            if len(M) < 300:
                continue
            hi = max(M, key=lambda m: m["highPrice"]); lo = min(M, key=lambda m: m["lowPrice"])
            px = {}
            for t in T:
                c = [m for m in M if m["localDateTime"][8:12] <= t]
                px[t] = (c[-1]["currentPrice"] if t != "0900" else M[0]["openPrice"])
            E0 = e["e"]
            # 현재 규칙
            o = M[0]["openPrice"]; rule = None
            if o >= E0 * 1.05: rule = o / E0 - 1
            else:
                for m in M:
                    if m["lowPrice"] <= E0 * 0.93: rule = -0.07; break
                    if m["highPrice"] >= E0 * 1.15: rule = 0.15; break
                if rule is None: rule = px["1520"] / E0 - 1
            rows.append({"code": e["code"], "d": d1, "t": e["t"][:3], "hit": hi["localDateTime"][8:12], "lot": lo["localDateTime"][8:12],
                         "hi": hi["highPrice"] / E0 - 1, "gap": o / E0 - 1, "px": {t: px[t] / E0 - 1 for t in T}, "rule": rule})
        n = len(rows)
        print("[MIN] 분봉 있는 사례", n)
        if not n: return
        bk = [("09:00~09:05", "0900", "0905"), ("09:06~09:15", "0906", "0915"), ("09:16~09:30", "0916", "0930"), ("09:31~10:30", "0931", "1030"),
              ("10:31~13:00", "1031", "1300"), ("13:01~15:30", "1301", "1530")]
        for lab, a, b in bk:
            k = sum(1 for r in rows if a <= r["hit"] <= b)
            print(f"[MIN] 최고가 시각 {lab}: {k}회 ({k / n * 100:.0f}%)")
        print(f"[MIN] 최고가 평균 {sum(r['hi'] for r in rows) / n * 100:+.1f}%")
        for t in T:
            v = [r["px"][t] - COST for r in rows]
            print(f"[MIN] {t[:2]}:{t[2:]}에 전량 매도: 승률 {sum(1 for x in v if x > 0) / n * 100:.0f}% 평균 {sum(v) / n * 100:+.2f}% 최악 {min(v) * 100:.1f}%")
        v = [r["rule"] - COST for r in rows]
        print(f"[MIN] 현재 규칙: 승률 {sum(1 for x in v if x > 0) / n * 100:.0f}% 평균 {sum(v) / n * 100:+.2f}% 최악 {min(v) * 100:.1f}%")
        g = [r for r in rows if r["gap"] < 0.05]
        if g:
            print("[MIN] -- 시초가 +5% 미만이었던 날만", len(g))
            for t in ("0905", "0910", "0915", "0930", "1000", "1520"):
                v = [r["px"][t] - COST for r in g]
                print(f"[MIN]   {t[:2]}:{t[2:]} 매도: 승률 {sum(1 for x in v if x > 0) / len(g) * 100:.0f}% 평균 {sum(v) / len(g) * 100:+.2f}%")
            v = [r["rule"] - COST for r in g]
            print(f"[MIN]   현재 규칙: 승률 {sum(1 for x in v if x > 0) / len(g) * 100:.0f}% 평균 {sum(v) / len(g) * 100:+.2f}%")
        for r in sorted(rows, key=lambda r: r["d"]):
            print(f"[MIN] {r['d']} {r['code']} {r['t']} 시초 {r['gap'] * 100:+.1f}% 최고 {r['hi'] * 100:+.1f}%@{r['hit']} 09:10 {r['px']['0910'] * 100:+.1f}% 15:20 {r['px']['1520'] * 100:+.1f}% 규칙 {r['rule'] * 100:+.1f}%")
        return
    if os.environ.get("LS_HOLD"):
        # 결정 시점: 다음날(1일차) 시초가 +5% 미만, 장중 −7%·+15% 둘 다 안 닿음 → 15:20 정리 vs 계속 보유
        ev3 = [e for e in ev if e.get("ok") and (e["t"].startswith("1순위") or e["t"].startswith("2순위B")) and len(e["fw"]) >= 21 - 1]
        def hold_ret(e, N, tg=15, st=7):
            E0, up, dn = e["e"], e["e"] * (1 + tg / 100), e["e"] * (1 - st / 100)
            for k, b in enumerate(e["fw"][1:N]):
                if b["o"] <= dn or b["o"] >= up:
                    return b["o"] / E0 - 1
                if b["l"] <= dn:
                    return -st / 100
                if b["h"] >= up:
                    return tg / 100
            return e["fw"][N - 1]["c"] / E0 - 1
        D = []
        for e in ev3:
            n = e["fw"][0]
            if n["o"] >= e["e"] * 1.05 or n["l"] <= e["e"] * 0.93 or n["h"] >= e["e"] * 1.15:
                continue
            D.append(e)
        print("[HOLD] 결정 시점 사례", len(D), "/", len(ev3))
        def st_(v):
            k = len(v); return f"{k}회 승률 {sum(1 for x in v if x > 0) / k * 100:.1f}% 평균 {sum(v) / k * 100:+.2f}% 최악 {min(v) * 100:.1f}%"
        groups = {"전체": D, "1일차 종가 수익 중": [e for e in D if e["fw"][0]["c"] > e["e"]],
                  "1일차 종가 손실 중": [e for e in D if e["fw"][0]["c"] <= e["e"]],
                  "사기 전 20일 +50%↑(흐름 강함)": [e for e in D if e["r20"] >= 0.5],
                  "흐름 강함 + 1일차 수익 중": [e for e in D if e["r20"] >= 0.5 and e["fw"][0]["c"] > e["e"]]}
        for g, L in groups.items():
            if len(L) < 15:
                print("[HOLD]", g, "표본 부족", len(L)); continue
            print(f"[HOLD] ■ {g}")
            print("[HOLD]   1일차 15:20 정리(현재 규칙):", st_([e["fw"][0]["c"] / e["e"] - 1 - COST for e in L]))
            for N in (2, 3, 5, 10, 20):
                v = [hold_ret(e, N) - COST for e in L]
                yr = {}
                for e, r in zip(L, v):
                    yr.setdefault(e["d"][:4], []).append(r - (e["fw"][0]["c"] / e["e"] - 1 - COST))
                print(f"[HOLD]   +15%/−7% 닿을 때까지 최대 {N}일:", st_(v), "| 연도별 차이(보유−정리) %p", {y: round(sum(a) / len(a) * 100, 1) for y, a in sorted(yr.items())})
        return
    if os.environ.get("LS_PAIR"):
        ev3 = [e for e in ev if e.get("ok") and (e["t"].startswith("1순위") or e["t"].startswith("2순위B"))]
        by_day = {}
        for e in ev3:
            e["r"] = gap_ret(e["e"], e["n"], e["n2"], up_open=5) - COST
            by_day.setdefault(e["d"], []).append(e)
        rank = {1: [], 2: []}
        S = {"A 1종목 몰빵(1등만 100%)": [], "B 2종목 반반(1종목뿐이면 그 1종목 100%)": [], "C 지금 규칙(종목당 절반, 1종목이면 절반은 현금)": []}
        both = {"1등": [], "2등": [], "반반": []}
        for d in sorted(by_day):
            c = sorted(by_day[d], key=lambda e: (not e["t"].startswith("1순위"), -e["amt"]))[:2]
            rank[1].append(c[0]["r"])
            S["A 1종목 몰빵(1등만 100%)"].append((d, c[0]["r"]))
            if len(c) == 2:
                rank[2].append(c[1]["r"])
                m = (c[0]["r"] + c[1]["r"]) / 2
                both["1등"].append(c[0]["r"]); both["2등"].append(c[1]["r"]); both["반반"].append(m)
                S["B 2종목 반반(1종목뿐이면 그 1종목 100%)"].append((d, m)); S["C 지금 규칙(종목당 절반, 1종목이면 절반은 현금)"].append((d, m))
            else:
                S["B 2종목 반반(1종목뿐이면 그 1종목 100%)"].append((d, c[0]["r"])); S["C 지금 규칙(종목당 절반, 1종목이면 절반은 현금)"].append((d, c[0]["r"] / 2))
        def st(v):
            n = len(v); return f"{n}회 승률 {sum(1 for x in v if x > 0) / n * 100:.1f}% 평균 {sum(v) / n * 100:.2f}% 최악 {min(v) * 100:.1f}% 10%손실이하 {sum(1 for x in v if x <= -0.10) / n * 100:.1f}%"
        print("[PAIR] 2종목 나온 날 수", len(both["반반"]), "/ 전체 후보일", len(by_day))
        for k, v in both.items():
            print("[PAIR] 2종목 나온 날의", k, st(v))
        for k, L in S.items():
            eq, pk, mdd, yr = 1.0, 1.0, 0.0, {}
            for d, r in L:
                eq *= 1 + r; pk = max(pk, eq); mdd = min(mdd, eq / pk - 1)
                yr.setdefault(d[:4], []).append(r)
            v = [r for _, r in L]
            yy = {y: round((__import__("math").prod(1 + x for x in a) - 1) * 100) for y, a in sorted(yr.items())}
            print(f"[PAIR] {k}: {st(v)} | 복리 {(eq - 1) * 100:,.0f}% MDD {mdd * 100:.1f}% 연도별 {yy}")
        return
    if os.environ.get("LS_GRID"):
        ev3 = [e for e in ev if e.get("ok") and e["t"][:3] in ("1순위", "2순위B"[:3]) and not e["t"].startswith("2순위A") and not e["t"].startswith("2순위C")]
        by_day = {}
        for e in ev3:
            by_day.setdefault(e["d"], []).append(e)
        for st in (5, 6, 7, 8, 10):
            for tg in (10, 12, 15, 20):
                for gp in (5, 7, None):
                    rets, yr = [], {}
                    for d, L in by_day.items():
                        c = sorted(L, key=lambda e: (not e["t"].startswith("1순위"), -e["amt"]))[:2]
                        for e in c:
                            r = gap_ret(e["e"], e["n"], e["n2"], st=st, tg=tg, up_open=gp) - COST
                            rets.append(r)
                            yr.setdefault(d[:4], []).append(r)
                    if not rets:
                        continue
                    yy = {k: round(sum(v) / len(v) * 100, 1) for k, v in sorted(yr.items())}
                    print(f"[LG] 손절{st} 익절{tg} 시초가{gp or '-'}  {len(rets)}회 승률 {sum(1 for x in rets if x > 0) / len(rets) * 100:.1f}% 평균 {sum(rets) / len(rets) * 100:.2f}% 최저해 {min(yy.values())} {yy}")
        return
    out = []
    for t, L in sorted(G.items()):
        n = len(L)
        yr = {}
        for d, r, *_ in L:
            yr.setdefault(d[:4], []).append(r)
        row = {"tier": t, "n": n, "win": round(sum(1 for x in L if x[1] > 0) / n * 100, 1), "avg": round(sum(x[1] for x in L) / n * 100, 2),
               "gap5": round(sum(1 for x in L if x[2]) / n * 100, 1), "hit15": round(sum(1 for x in L if x[3]) / n * 100, 1),
               "stop": round(sum(1 for x in L if x[4]) / n * 100, 1), "yearly": {k: round(sum(v) / len(v) * 100, 1) for k, v in sorted(yr.items())},
               "per_yr": round(n / max(1, len(yr)), 0)}
        out.append(row)
        print("[TIER]", row)
    days = {}
    for t, L in G.items():
        for d, *_ in L:
            days.setdefault(d, set()).add(t[:3])
    tot = len({d for L in G.values() for d, *_ in L})
    print(f"[TIER] 후보가 있었던 날: 1순위 {sum(1 for v in days.values() if '1순위'[:3] in v)}일 / 1·2순위 합계 {tot}일")
    E.jsave(os.path.join(E.DOCS_DATA, "lutier.json"), {"rows": out})


def main():
    if os.environ.get("LS_MODE") == "tier":
        return tier_main()
    if os.environ.get("LS_MODE") in ("split", "gap"):
        return split_main()
    t0 = time.time()
    uni = E.get_universe(40)
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda u: F.load(u[0]), uni))
    ev = []
    for u, r in zip(uni, res):
        if not r or len(r[0]) < 60:
            continue
        cs = r[0]
        for i in range(21, len(cs) - 2):
            p, x = cs[i - 1]["c"], cs[i]
            if p <= 0 or x["c"] / p - 1 < 0.295 or x["c"] < x["h"] * 0.999:
                continue
            amt = x["c"] * x["v"] / 1e8
            hi = max(y["h"] for y in cs[max(0, i - 250):i])
            vma = sum(y["v"] for y in cs[i - 20:i]) / 20 or 1
            prev_lu = cs[i - 1]["c"] / cs[i - 2]["c"] - 1 >= 0.295 if i >= 2 else False
            ev.append({"code": u[0], "name": u[1], "d": x["d"], "e": x["c"], "amt": amt, "days": i,
                       "nh": x["c"] > hi and i >= 250, "nh_any": x["c"] > hi, "vr": x["v"] / vma, "prev_lu": prev_lu,
                       "n": cs[i + 1], "n2": cs[i + 2] if i + 2 < len(cs) else None})
    print(f"[단타연구] 상한가 마감 {len(ev)}건 · {time.time()-t0:.0f}초")
    # 악재 공시 (신고가 후보 위주로만 조회)
    need = sorted({e["code"] for e in ev if e["nh_any"] and e["amt"] >= 30})
    with ThreadPoolExecutor(6) as ex:
        D = dict(zip(need, ex.map(lambda c: E.get_disc(c, "20191001", max_pages=15), need)))
    for e in ev:
        ds = D.get(e["code"])
        if ds is None:
            e["bad"] = None
            continue
        from datetime import datetime, timedelta
        lim = (datetime.strptime(e["d"], "%Y%m%d") - timedelta(days=90)).strftime("%Y%m%d")
        e["bad"] = any(any(w in t for w in E.BAD_WORDS) and "무상" not in t for d, t in ds if lim <= d <= e["d"])
    print(f"[단타연구] 공시 조회 {len(need)}종목 · {time.time()-t0:.0f}초")

    MODE2 = os.environ.get("LS_MODE") == "combo"
    SEL = {
        "현재: 신고가(1년↑)+50억+악재X": lambda e: e["nh"] and e["amt"] >= 50 and e["bad"] is False,
        "신고가(새내기 포함)+50억+악재X": lambda e: e["nh_any"] and e["amt"] >= 50 and e["bad"] is False,
    } if MODE2 else {
        "현재: 신고가(1년↑)+50억+악재X": lambda e: e["nh"] and e["amt"] >= 50 and e["bad"] is False,
        "신고가+100억+악재X": lambda e: e["nh"] and e["amt"] >= 100 and e["bad"] is False,
        "신고가+300억+악재X": lambda e: e["nh"] and e["amt"] >= 300 and e["bad"] is False,
        "신고가(새내기 포함)+50억+악재X": lambda e: e["nh_any"] and e["amt"] >= 50 and e["bad"] is False,
        "신고가+50억 (공시 무시)": lambda e: e["nh"] and e["amt"] >= 50,
        "신고가+50억+악재X+첫 상한가": lambda e: e["nh"] and e["amt"] >= 50 and e["bad"] is False and not e["prev_lu"],
        "신고가+50억+악재X+거래량10배↑": lambda e: e["nh"] and e["amt"] >= 50 and e["bad"] is False and e["vr"] >= 10,
        "모든 상한가 50억↑": lambda e: e["amt"] >= 50,
    }
    RULES = {"익절15 손절5": (15, 5, False), "익절15 손절7": (15, 7, False), "익절15 손절8": (15, 8, False),
             "익절20 손절7": (20, 7, False)} if MODE2 else {
        "익절15 손절5": (15, 5, False), "익절10 손절5": (10, 5, False), "익절20 손절5": (20, 5, False),
        "익절15 손절7": (15, 7, False), "익절15 손절3": (15, 3, False),
        "익절 없음·종가 정리 손절5": (None, 5, False), "익절15 손절5 +상한가면 하루 더": (15, 5, True),
        "익절 없음 손절5 +상한가면 하루 더": (None, 5, True),
    }
    days = sorted({e["d"] for e in ev})
    by_day = {}
    for e in ev:
        by_day.setdefault(e["d"], []).append(e)
    out = []
    for sn, sf in SEL.items():
        for rn, rule in RULES.items():
            for N in (1, 2, 3):
                eq, peak, mdd, rets, yearly = 1.0, 1.0, 0.0, [], {}
                for d in days:
                    c = sorted([e for e in by_day[d] if sf(e)], key=lambda e: -e["amt"])[:N]
                    if not c:
                        continue
                    rs = [exit_ret(e["e"], e["n"], e["n2"], rule) - COST for e in c]
                    rets += rs
                    day_r = sum(rs) / N           # 단타 금액을 N등분 (못 채운 칸은 현금)
                    eq *= 1 + day_r
                    peak = max(peak, eq)
                    mdd = min(mdd, eq / peak - 1)
                    yearly[d[:4]] = yearly.get(d[:4], 1.0) * (1 + day_r)
                if not rets:
                    continue
                win = sum(1 for r in rets if r > 0) / len(rets)
                out.append({"sel": sn, "rule": rn, "N": N, "n": len(rets), "win": round(win * 100, 1),
                            "avg": round(sum(rets) / len(rets) * 100, 2), "total": round((eq - 1) * 100, 1), "mdd": round(mdd * 100, 1),
                            "yearly": {k: round((v - 1) * 100, 1) for k, v in yearly.items()}})
    out.sort(key=lambda r: -r["total"])
    if MODE2:
        print("\n=== 조합 비교 (평균은 1회 거래, 총은 복리라 과장됨 → 평균·승률·낙폭·연도별로 판단)")
        for r in sorted(out, key=lambda r: (r["sel"], r["N"], r["rule"])):
            print(f"[LC] {r['sel']:<24} | {r['rule']:<12} | {r['N']}종목 | {r['n']:>4}회 승률 {r['win']:>5}% 평균 {r['avg']:>5}% 낙폭 {r['mdd']:>6}% 연도별 {r['yearly']}")
        E.jsave(os.path.join(E.DOCS_DATA, "lustudy_combo.json"), out)
        return
    base = [r for r in out if r["sel"].startswith("현재") and r["rule"] == "익절15 손절5" and r["N"] == 1]
    print("[기준]", base)
    print("\n=== 총수익 상위 25 (단타 금액 전체 기준, 복리)")
    for r in out[:25]:
        print(f"[LS] {r['sel']:<26} | {r['rule']:<22} | {r['N']}종목 | {r['n']:>4}회 승률 {r['win']:>5}% 평균 {r['avg']:>5}% 총 {r['total']:>9}% 낙폭 {r['mdd']:>6}% {r['yearly']}")
    print("\n=== 현재 선정 조건: 규칙별 (1종목)")
    for r in [r for r in out if r["sel"].startswith("현재") and r["N"] == 1]:
        print(f"[LS1] {r['rule']:<22} {r['n']:>4}회 승률 {r['win']:>5}% 평균 {r['avg']:>5}% 총 {r['total']:>9}% 낙폭 {r['mdd']:>6}% {r['yearly']}")
    print("\n=== 선정 조건별 (익절15 손절5, 1종목)")
    for r in [r for r in out if r["rule"] == "익절15 손절5" and r["N"] == 1]:
        print(f"[LS2] {r['sel']:<26} {r['n']:>4}회 승률 {r['win']:>5}% 평균 {r['avg']:>5}% 총 {r['total']:>9}% 낙폭 {r['mdd']:>6}% {r['yearly']}")
    print("\n=== 종목 수 (현재 조건, 익절15 손절5)")
    for r in [r for r in out if r["sel"].startswith("현재") and r["rule"] == "익절15 손절5"]:
        print(f"[LS3] {r['N']}종목 {r['n']:>4}회 승률 {r['win']:>5}% 평균 {r['avg']:>5}% 총 {r['total']:>9}% 낙폭 {r['mdd']:>6}% {r['yearly']}")
    E.jsave(os.path.join(E.DOCS_DATA, "lustudy.json"), {"made": E.now_kst().strftime("%Y-%m-%d %H:%M"), "rows": out[:300]})
    print(f"끝 {time.time()-t0:.0f}초")


if __name__ == "__main__":
    main()
