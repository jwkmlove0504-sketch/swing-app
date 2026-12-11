"""확률 예보 — "과거 비슷한 상황 N번, 그 뒤 어떻게 됐나" (가격 예측이 아니라 과거 통계)

1) 스윙 신호: 시장 체력(60일선 위 종목 비율) 구간별 결과 (+20% 먼저 / 데드크로스 정리 / −5% 손절)
2) 보유 중 스윙: 지금 수익률 구간별로 그 뒤 최종 결과 확률 (보유 종목 '앞으로' 예보)
3) 시장: 시장 체력 구간 × 최근 5일 방향별 → 다음 20거래일 코스피·코스닥 상승 확률·평균, 그 시기 스윙 신호 성적
결과: docs/data/forecast.json  (매주 토요일 자동 갱신)
"""
import os
import time
from concurrent.futures import ThreadPoolExecutor

import engine as E

STOP, TGT, CAP = 0.05, 0.20, 120


def bucket_b(b):
    for lo, hi in ((0, 30), (30, 40), (40, 50), (50, 60), (60, 70), (70, 101)):
        if lo <= b < hi:
            return f"{lo}-{hi if hi <= 100 else 100}"
    return "?"


def bucket_r(r):
    for lo, hi, lab in ((-99, -2.5, "-5~-2.5"), (-2.5, 0, "-2.5~0"), (0, 5, "0~5"), (5, 10, "5~10"), (10, 15, "10~15"), (15, 99, "15~20")):
        if lo <= r < hi:
            return lab
    return None


def sim(ind, i):
    """종가 매수 → 다음날부터: 시가가 손절선 아래면 시가, 저가 ≤ −5% 손절, 고가 ≥ +20% 익절, 데드크로스면 종가 정리"""
    e = ind.c[i]
    path = []
    for k in range(i + 1, min(len(ind.c), i + 1 + CAP)):
        o, h, l, c = ind.o[k], ind.h[k], ind.l[k], ind.c[k]
        if o <= e * (1 - STOP):
            return "sl", o / e - 1, k - i, path
        if l <= e * (1 - STOP):
            return "sl", -STOP, k - i, path
        if h >= e * (1 + TGT):
            return "tp", max(o / e - 1, TGT), k - i, path
        if ind.dead(k):
            return "dc", c / e - 1, k - i, path
        path.append((c / e - 1) * 100)
    return None, None, None, path


def agg(rows):
    n = len(rows)
    if not n:
        return None
    f = lambda o: round(sum(1 for r in rows if r[0] == o) / n * 100, 1)
    return {"n": n, "tp": f("tp"), "dc": f("dc"), "sl": f("sl"), "avg": round(sum(r[1] for r in rows) / n * 100 - 0.3, 2),
            "days": round(sum(r[2] for r in rows) / n, 1), "win": round(sum(1 for r in rows if r[1] > 0.003) / n * 100, 1)}


def run():
    t0 = time.time()
    s = E.cfg()
    cnt = int(os.environ.get("FC_COUNT", "1550"))
    uni = E.get_universe(s["universe_pages"])

    def load(u):
        try:
            cs = E.get_candles(u[0], cnt)
            return u, (E.Ind(cs) if len(cs) >= 200 else None)
        except Exception:
            return u, None
    data = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for u, ind in ex.map(load, uni):
            if ind:
                data[u[0]] = (u, ind)
    idx = {m: E.Ind(E.get_candles(m, cnt + 40)) for m in ("KOSPI", "KOSDAQ")}
    print(f"[예보] {len(data)}종목 · {time.time() - t0:.0f}초")

    # 시장 체력 (60일선 위 비율)
    br = {}
    for code, (u, ind) in data.items():
        for k in range(60, len(ind.c)):
            if ind.ma60[k]:
                a = br.setdefault(ind.d[k], [0, 0])
                a[0] += ind.c[k] > ind.ma60[k]
                a[1] += 1
    B = {d: a / b * 100 for d, (a, b) in br.items() if b >= 100}
    dl = sorted(B)
    B5 = {dl[k]: B[dl[k]] - B[dl[k - 5]] for k in range(5, len(dl))}

    # 1·2) 스윙 신호 결과
    sig, traj = [], {}
    for code, (u, ind) in data.items():
        ix = idx.get(u[2])
        last = {"strong": -99, "watch": -99}
        for i in range(125, len(ind.c) - 1):
            g, d = E.signal(ind, i, s)
            if g not in ("strong", "watch"):
                continue
            if i - last[g] <= 10:       # 같은 종목·같은 종류가 며칠 연속 → 첫날만 (중복 집계 방지)
                last[g] = i
                continue
            last[g] = i
            day = ind.d[i]
            if E.light_of(ix, ix.pos.get(day) if ix else None) == "red" or B.get(day, 100) < s.get("breadth60_min", 40):
                continue
            o, r, n, path = sim(ind, i)
            if o is None:
                continue
            sig.append({"d": day, "b": B.get(day), "sc": d["score"], "o": o, "r": r, "n": n, "g": g})
            if g != "strong":
                continue
            seen = set()
            for pr in path:           # 보유 중 어느 날이든 '지금 수익률' 구간 → 최종 결과 (종목당 구간별 1번)
                bk = bucket_r(pr)
                if bk and bk not in seen:
                    seen.add(bk)
                    traj.setdefault(bk, []).append((o, r, n))
    wsig = [x for x in sig if x["g"] == "watch"]
    sig = [x for x in sig if x["g"] == "strong"]
    rows = [(x["o"], x["r"], x["n"]) for x in sig]
    wby = {}
    for x in wsig:
        wby.setdefault(bucket_b(x["b"]), []).append((x["o"], x["r"], x["n"]))
    by_mkt = {}
    for x in sig:
        by_mkt.setdefault(bucket_b(x["b"]), []).append((x["o"], x["r"], x["n"]))
    by_sc = {}
    for x in sig:
        by_sc.setdefault("80+" if x["sc"] >= 80 else "-79", []).append((x["o"], x["r"], x["n"]))
    swing = {"base": agg(rows), "by_mkt": {k: agg(v) for k, v in sorted(by_mkt.items())},
             "by_score": {k: agg(v) for k, v in by_sc.items()},
             "traj": {k: agg(v) for k, v in traj.items()},
             "watch": {"base": agg([(x["o"], x["r"], x["n"]) for x in wsig]), "by_mkt": {k: agg(v) for k, v in sorted(wby.items())}}}
    print("[예보 스윙]", swing["base"], {k: (v["n"], v["tp"], v["sl"]) for k, v in swing["by_mkt"].items()})

    # 3) 시장 다음 20일
    ks, kq = idx["KOSPI"], idx["KOSDAQ"]
    mk = {}
    sig_by_day = {}
    for x in sig:
        sig_by_day.setdefault(x["d"], []).append(x)
    for d in dl:
        if d not in B5 or d not in ks.pos or d not in kq.pos:
            continue
        i1, i2 = ks.pos[d], kq.pos[d]
        if i1 + 20 >= len(ks.c) or i2 + 20 >= len(kq.c):
            continue
        key = (bucket_b(B[d]), "up" if B5[d] >= 3 else "dn" if B5[d] <= -3 else "flat")
        a = mk.setdefault(key, {"n": 0, "ks": [], "kq": [], "sw": []})
        a["n"] += 1
        a["ks"].append(ks.c[i1 + 20] / ks.c[i1] - 1)
        a["kq"].append(kq.c[i2 + 20] / kq.c[i2] - 1)
        a["sw"] += [x["r"] for x in sig_by_day.get(d, [])]
    market = []
    for (b, t), a in sorted(mk.items()):
        n = a["n"]
        market.append({"b": b, "t": t, "n": n,
                       "ks_up": round(sum(1 for r in a["ks"] if r > 0) / n * 100), "ks_avg": round(sum(a["ks"]) / n * 100, 1),
                       "kq_up": round(sum(1 for r in a["kq"] if r > 0) / n * 100), "kq_avg": round(sum(a["kq"]) / n * 100, 1),
                       "sw_n": len(a["sw"]), "sw_avg": round(sum(a["sw"]) / len(a["sw"]) * 100 - 0.3, 1) if a["sw"] else None,
                       "sw_win": round(sum(1 for r in a["sw"] if r > 0.003) / len(a["sw"]) * 100) if a["sw"] else None})
    for m in market:
        print("[예보 시장]", m)
    out = {"updated": E.now_kst().strftime("%Y-%m-%d %H:%M"), "period": f"{dl[0][:4]}~{dl[-1][:4]}" if dl else "",
           "rule": "손절 −5% · 목표 +20% · 데드크로스 · 시장 체력 40% 이상", "swing": swing, "market": market}
    E.jsave(os.path.join(E.DOCS_DATA, "forecast.json"), out)
    print(f"[예보] 저장 · 신호 {len(sig)}건 · {time.time() - t0:.0f}초")


if __name__ == "__main__":
    run()
