# -*- coding: utf-8 -*-
"""
참고 요소 과거 검증 (2020~2026)
  python engine/factors.py
 스윙 신호(앱과 같은 규칙, 시장 신호등 빨강 제외)를 손절 −5 / 목표 +20 / 데드크로스 / 최대 60일로 하나씩 계산하고
 신호 시점의 요소별로 성적을 나눠 비교
  - 외국인: 보유비율 5일·20일 변화 (네이버 일봉의 외국인 보유율 → 순매수 근사)
  - 업종 대장주: 같은 업종 시가총액 순위 (현재 상장주식수 × 그날 종가로 과거 시총 근사)
  - 업종 강세: 업종 평균 20일 수익률 순위 (테마·섹터 분위기 근사)
 단타(상한가 + 52주 신고가): 그날·전날 '좋은 공시' 유무별 다음날 성적
결과: docs/data/factors.json
"""
import json, os, sys, time
from concurrent.futures import ThreadPoolExecutor
try:
    import numpy as np
except ImportError:      # 장중 작업(시장 분석)은 업종 목록만 필요
    np = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine as E
from lu import GOOD

START = "202001010000"


def load(code):
    end = E.now_kst().strftime("%Y%m%d") + "2359"
    for k in range(3):
        try:
            j = json.loads(E.http_get(f"https://api.stock.naver.com/chart/domestic/item/{code}/day?startDateTime={START}&endDateTime={end}"))
            cs, fr = [], []
            for x in j:
                if not x.get("closePrice"):
                    continue
                cs.append({"d": x["localDate"], "o": x["openPrice"] or x["closePrice"], "h": x["highPrice"] or x["closePrice"],
                           "l": x["lowPrice"] or x["closePrice"], "c": x["closePrice"], "v": x.get("accumulatedTradingVolume") or 0})
                fr.append(x.get("foreignRetentionRate"))
            return cs, fr
        except Exception:
            time.sleep(1 + k)
    return None


def industries():
    """종목 → (업종번호, 업종명, 상장주식수)"""
    out = {}
    groups = []
    for pg in range(1, 4):
        try:
            j = E.jget(f"https://m.stock.naver.com/api/stocks/industry?page={pg}&pageSize=50")
            groups += j.get("groups", [])
            if len(j.get("groups", [])) < 50:
                break
        except Exception as e:
            print("[업종 목록 오류]", e)
            break
    for g in groups:
        for pg in range(1, 10):
            try:
                j = E.jget(f"https://m.stock.naver.com/api/stocks/industry/{g['no']}?page={pg}&pageSize=100")
            except Exception:
                break
            st = j.get("stocks") or []
            for x in st:
                cp, mv = E.fnum(x.get("closePrice")), E.fnum(x.get("marketValue"))
                if cp and mv:
                    out[x["itemCode"]] = (g["no"], g["name"], mv * 1e8 / cp)
            if len(st) < 100:
                break
    print(f"[업종] {len(groups)}개 업종, {len(out)}종목")
    return out


def stat(rs):
    if not rs:
        return None
    a = np.array(rs)
    return {"n": len(a), "win": round(float((a > 0).mean() * 100), 1), "avg": round(float(a.mean()), 2),
            "med": round(float(np.median(a)), 2)}


def table(trades, key, title):
    rows = []
    groups = {}
    for t in trades:
        k = key(t)
        if k is None:
            continue
        groups.setdefault(k, []).append(t)
    print(f"\n=== {title}")
    for k, ts in sorted(groups.items(), key=lambda x: str(x[0])):
        full = stat([t["r"] for t in ts])
        ins = stat([t["r"] for t in ts if t["d"] < "20240101"])
        oos = stat([t["r"] for t in ts if t["d"] >= "20240101"])
        rows.append({"k": str(k), "full": full, "learn": ins, "test": oos})
        f = lambda m: f"{m['n']:>4}회 승률 {m['win']:>5}% 평균 {m['avg']:>6}%" if m else "  -"
        print(f"[F] {str(k):<26} 전체 {f(full)} | 2020~23 {f(ins)} | 2024~ {f(oos)}")
    return {"title": title, "rows": rows}


def main():
    t0 = time.time()
    s = E.cfg()
    uni = E.get_universe(40)
    print(f"[요소] {len(uni)}종목")
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(lambda u: load(u[0]), uni))
    data = {}
    for u, r in zip(uni, res):
        if r and len(r[0]) > 300:
            data[u[0]] = (u, E.Ind(r[0]), r[1])
    print(f"[요소] 데이터 {len(data)}종목 · {time.time()-t0:.0f}초")
    idx = {}
    for m in ("KOSPI", "KOSDAQ"):
        ind = E.Ind(E.get_candles(m, 1800))
        idx[m] = ind
    inds = industries()

    # 날짜별 시총 순위·업종 20일 수익률
    by_ind = {}
    for code, (u, ind, fr) in data.items():
        if code in inds:
            by_ind.setdefault(inds[code][0], []).append(code)
    all_days = sorted({d for _, (u, ind, fr) in data.items() for d in ind.d})

    def rank_on(code, d):
        if code not in inds:
            return None, None
        g = by_ind.get(inds[code][0], [])
        caps = []
        for c in g:
            ind = data[c][1]
            i = ind.pos.get(d)
            if i is not None:
                caps.append((ind.c[i] * inds[c][2], c))
        caps.sort(reverse=True)
        order = [c for _, c in caps]
        return (order.index(code) + 1 if code in order else None), len(order)

    ind_ret_cache = {}

    def ind_strength(d):
        if d in ind_ret_cache:
            return ind_ret_cache[d]
        rets = {}
        for no, g in by_ind.items():
            rs = []
            for c in g:
                ind = data[c][1]
                i = ind.pos.get(d)
                if i is not None and i >= 20:
                    rs.append(ind.c[i] / ind.c[i - 20] - 1)
            if len(rs) >= 3:
                rets[no] = float(np.mean(rs))
        order = sorted(rets, key=lambda k: -rets[k])
        pct = {no: (k + 1) / len(order) for k, no in enumerate(order)}
        ind_ret_cache[d] = pct
        return pct

    # ── 스윙 신호 ──
    trades = []
    for code, (u, ind, fr) in data.items():
        mk = u[2]
        mi = idx[mk]
        i = 130
        n = len(ind.c)
        while i < n - 1:
            kind, info = E.signal(ind, i, s)
            if kind != "strong":
                i += 1
                continue
            d = ind.d[i]
            j = mi.pos.get(d)
            light = E.light_of(mi, j) if j is not None else "yellow"
            if light == "red":
                i += 1
                continue
            e = ind.c[i]
            stop, tgt = e * 0.95, e * 1.20
            r, k = None, i + 1
            while k < n and k <= i + 60:
                if ind.l[k] <= stop:
                    r = min(ind.o[k], stop) / e - 1
                    break
                if ind.h[k] >= tgt:
                    r = max(ind.o[k], tgt) / e - 1 if ind.o[k] > tgt else 0.20
                    break
                if ind.dead(k):
                    r = ind.c[k] / e - 1
                    break
                k += 1
            if r is None:
                if k >= n:
                    break
                r = ind.c[min(k, n - 1)] / e - 1
            t = {"code": code, "name": u[1], "d": d, "r": round(r * 100 - 0.3, 2), "light": light}
            if fr[i] is not None and i >= 20 and fr[i - 5] is not None and fr[i - 20] is not None:
                t["f5"] = fr[i] - fr[i - 5]
                t["f20"] = fr[i] - fr[i - 20]
            rk, nn = rank_on(code, d)
            t["rank"], t["rank_n"] = rk, nn
            st = ind_strength(d)
            if code in inds and inds[code][0] in st:
                t["ind_pct"] = st[inds[code][0]]
            trades.append(t)
            i = k + 1
    print(f"\n[스윙] 신호 {len(trades)}건 (빨강 제외), 전체 {stat([t['r'] for t in trades])} · {time.time()-t0:.0f}초")
    out = {"made": E.now_kst().strftime("%Y-%m-%d %H:%M"), "swing_n": len(trades), "swing_all": stat([t["r"] for t in trades]), "tables": []}
    T = out["tables"]
    T.append(table(trades, lambda t: None if "f5" not in t else ("외국인 5일 보유율↑" if t["f5"] > 0.05 else "외국인 5일 보유율↓" if t["f5"] < -0.05 else "외국인 5일 변화 없음"), "외국인 5일"))
    T.append(table(trades, lambda t: None if "f20" not in t else ("외국인 20일 ↑0.3%p 이상" if t["f20"] >= 0.3 else "외국인 20일 ↓0.3%p 이상" if t["f20"] <= -0.3 else "외국인 20일 보합"), "외국인 20일"))
    T.append(table(trades, lambda t: None if not t.get("rank") else ("업종 1~2위 (대장주)" if t["rank"] <= 2 else "업종 3~5위" if t["rank"] <= 5 else "업종 6위 이하"), "업종 대장주"))
    T.append(table(trades, lambda t: None if "ind_pct" not in t else ("업종 강세 상위 20%" if t["ind_pct"] <= 0.2 else "업종 중간" if t["ind_pct"] <= 0.8 else "업종 약세 하위 20%"), "업종 분위기 (20일)"))
    T.append(table(trades, lambda t: None if "f5" not in t or not t.get("rank") else
                   ("대장주 + 외국인↑" if t["rank"] <= 2 and t["f5"] > 0.05 else "그 외"), "대장주 + 외국인 매수"))

    # ── 단타: 상한가 + 52주 신고가 → 공시 재료 ──
    ev = []
    for code, (u, ind, fr) in data.items():
        for i in range(251, len(ind.c) - 1):
            p = ind.c[i - 1]
            if p <= 0 or ind.c[i] / p - 1 < 0.295 or ind.c[i] <= max(ind.h[i - 250:i]):
                continue
            if ind.c[i] * ind.v[i] / 1e8 < 50:
                continue
            ev.append({"code": code, "name": u[1], "d": ind.d[i], "prev": ind.d[i - 1], "r": round((ind.c[i + 1] / ind.c[i] - 1) * 100 - 0.3, 2),
                       "lu": ind.c[i + 1] / ind.c[i] - 1 >= 0.295})
    codes = sorted({e["code"] for e in ev})
    print(f"\n[단타] 상한가+신고가+거래대금50억 {len(ev)}건, {len(codes)}종목 공시 조회")

    def disc_all(code):
        try:
            return E.get_disc(code, "20200101", max_pages=15)
        except Exception:
            return []
    with ThreadPoolExecutor(6) as ex:
        D = dict(zip(codes, ex.map(disc_all, codes)))
    covered = []
    for e in ev:
        ds = D.get(e["code"]) or []
        if not ds or min(d for d, _ in ds) > e["d"]:
            continue
        titles = [t for d, t in ds if d in (e["d"], e["prev"])]
        e["good"] = any(any(w in t for w in GOOD) for t in titles)
        e["bad"] = any(any(w in t for w in E.BAD_WORDS) and "무상" not in t for t in titles)
        covered.append(e)
    print(f"[단타] 공시 기록이 닿는 사건 {len(covered)}건")
    T.append(table(covered, lambda e: "좋은 공시 있음" if e["good"] else ("나쁜 공시만" if e["bad"] else "공시 재료 없음"), "단타: 그날·전날 공시 재료"))
    for tb in T[-1:]:
        for row in tb["rows"]:
            ts = [e for e in covered if ("좋은 공시 있음" if e["good"] else ("나쁜 공시만" if e["bad"] else "공시 재료 없음")) == row["k"]]
            row["lu_rate"] = round(sum(e["lu"] for e in ts) / len(ts) * 100, 1) if ts else None
            print(f"    {row['k']}: 다음날 상한가 {row['lu_rate']}%")
    E.jsave(os.path.join(E.DOCS_DATA, "factors.json"), json.loads(json.dumps(out, default=float)))
    print(f"끝 {time.time()-t0:.0f}초")


if __name__ == "__main__":
    main()
