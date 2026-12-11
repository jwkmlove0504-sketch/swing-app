# -*- coding: utf-8 -*-
"""
📊 오늘의 시장 분석 (장 마감 후 하루 1번) → docs/data/market.json
 - 지수 추세(신호등), 시장 폭(20·60일선 위 종목 비율), ADR(20일 등락비율), 업종·테마 흐름, 외국인·기관
 - 시장 판단: 공격 / 보통 / 방어 (쉬운 말 설명 포함)
"""
import os
from concurrent.futures import ThreadPoolExecutor
import engine as E


def _load(code):
    try:
        return code, E.Ind(E.get_candles(code, 90))
    except Exception:
        return code, None


def market_run(force=False):
    path = os.path.join(E.DOCS_DATA, "market.json")
    M = E.jload(path, {})
    now = E.now_kst()
    today = now.strftime("%Y%m%d")
    hm = now.hour * 100 + now.minute
    if not force and (hm < 1535 or M.get("date") == today):
        return
    uni = E.get_universe(8)       # 시장별 약 400 → 800종목
    with ThreadPoolExecutor(8) as ex:
        res = [r for r in ex.map(lambda u: _load(u[0]), uni) if r[1] and len(r[1].c) >= 61]
    inds = {c: ind for c, ind in res}
    if len(inds) < 200:
        E.health_alert("market", f"시장 분석 데이터 부족 ({len(inds)}종목)")
        return
    # 최근 60거래일 시장 폭·ADR 시계열
    days = sorted({d for ind in inds.values() for d in ind.d[-60:]})[-40:]
    hist = []
    for d in days:
        a20 = a60 = n = up = dn = 0
        for ind in inds.values():
            i = ind.pos.get(d)
            if i is None or i < 60:
                continue
            n += 1
            a20 += ind.c[i] > ind.ma20[i]
            a60 += ind.c[i] > ind.ma60[i]
            if ind.c[i] > ind.c[i - 1]:
                up += 1
            elif ind.c[i] < ind.c[i - 1]:
                dn += 1
        if n:
            hist.append({"d": d, "b20": round(a20 / n * 100, 1), "b60": round(a60 / n * 100, 1), "up": up, "dn": dn})
    for k in range(len(hist)):
        w = hist[max(0, k - 19):k + 1]
        u, dn = sum(x["up"] for x in w), sum(x["dn"] for x in w)
        hist[k]["adr"] = round(u / dn * 100, 1) if dn else None
    last = hist[-1]
    # 지수 신호등
    idx = {}
    for sym in ("KOSPI", "KOSDAQ"):
        try:
            ind = E.Ind(E.get_candles(sym, 300))
            i = len(ind.c) - 1
            idx[sym] = {"light": E.light_of(ind, i), "chg": round((ind.c[i] / ind.c[i - 1] - 1) * 100, 2),
                        "r20": round((ind.c[i] / ind.c[i - 20] - 1) * 100, 1),
                        "dd": round((ind.c[i] / max(ind.h[-250:]) - 1) * 100, 1), "close": ind.c[i]}
        except Exception as e:
            print("[시장 지수 오류]", sym, e)
    # 업종·테마
    sectors, themes = [], []
    try:
        g = E.jget("https://m.stock.naver.com/api/stocks/industry?page=1&pageSize=100")["groups"]
        sectors = [{"name": x["name"], "chg": E.fnum(x["changeRate"]), "up": x.get("riseCount"), "dn": x.get("fallCount")} for x in g]
    except Exception as e:
        print("[업종 오류]", e)
    try:
        t = E.jget("https://m.stock.naver.com/api/stocks/theme?page=1&pageSize=8")["groups"]
        themes = [{"name": x["name"], "chg": E.fnum(x["changeRate"])} for x in t]
    except Exception as e:
        print("[테마 오류]", e)
    # 업종 20일 흐름 (구성 종목 평균)
    s20 = []
    try:
        import factors
        mp = factors.industries()
        grp = {}
        for c, ind in inds.items():
            if c in mp and len(ind.c) > 21:
                grp.setdefault(mp[c][1], []).append(ind.c[-1] / ind.c[-21] - 1)
        s20 = sorted([{"name": k, "r": round(sum(v) / len(v) * 100, 1), "n": len(v)} for k, v in grp.items() if len(v) >= 3],
                     key=lambda x: -x["r"])
    except Exception as e:
        print("[업종 20일 오류]", e)
    # 외국인·기관 (브리핑에서)
    flows = {}
    try:
        b = E.jload(os.path.join(E.DOCS_DATA, "brief.json"), {})
        for x in (b.get("close") or {}).get("domestic", []):
            flows[x["name"]] = {"foreign": x.get("foreign"), "inst": x.get("inst")}
    except Exception:
        pass
    # 판단
    lights = [v["light"] for v in idx.values()]
    reasons = []
    shock = any((v.get("chg") or 0) <= -3 for v in idx.values())
    bmin, bmax = E.cfg().get("breadth60_min", 40), E.cfg().get("breadth60_max", 101)
    if "red" in lights or last["b60"] < bmin:
        level, label = "defend", "방어 — 새로 사지 않고 쉬어 가는 날"
    elif last["b60"] >= bmax:
        level, label = "defend", "과열 — 너무 뜨거워 스윙은 새로 사지 않는 날"
        reasons.append(f"60일선 위 종목 {last['b60']:.0f}% — 과열장(70%↑)에서 산 스윙 종목은 과거 성적이 나빴어요")
    elif not shock and all(l == "green" for l in lights) and last["b20"] >= 50 and last["b60"] >= 50 and (last.get("adr") or 0) >= 100:
        level, label = "attack", "공격 — 매수 신호가 오면 적극적으로"
    else:
        level, label = "normal", "보통 — 신호가 와도 신중하게"
    if shock:
        reasons.append("오늘 지수가 3% 넘게 급락 — 하루 이틀은 추격 매수보다 지켜보기")
    nm = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}
    LT = {"green": "상승 추세", "yellow": "방향 불분명", "red": "하락 추세"}
    for k, v in idx.items():
        reasons.append(f"{nm[k]} {LT[v['light']]} (오늘 {v['chg']:+.1f}%, 1년 고점 대비 {v['dd']:.0f}%)")
    reasons.append(f"60일선 위 종목 {last['b60']:.0f}% " + (f"— {bmin}% 미만이라 매수 쉼 (대부분 종목이 약함)" if last["b60"] < bmin else f"— {bmin}% 이상이라 매수 가능")
                   + f" · 20일선 위 {last['b20']:.0f}%")
    if last.get("adr"):
        a = last["adr"]
        reasons.append(f"ADR(20일 오른 종목÷내린 종목) {a:.0f}% " +
                       ("— 과매도권, 바닥이 가까울 수 있어요" if a < 75 else "— 과열권, 추격 매수 조심" if a > 120 else "— 보통"))
    fk = flows.get("코스피")
    if fk and fk.get("foreign") is not None:
        reasons.append(f"코스피 외국인 {fk['foreign']:+,.0f}억 · 기관 {fk['inst']:+,.0f}억")
    M.update({"date": today, "updated": now.strftime("%Y-%m-%d %H:%M"), "level": level, "label": label, "reasons": reasons,
              "idx": idx, "breadth": last, "hist": hist, "sectors_today": sorted(sectors, key=lambda x: -(x["chg"] or 0)),
              "sectors_20d": s20, "themes": themes, "flows": flows, "n": len(inds)})
    E.jsave(path, M)
    print("[시장]", label, reasons)
