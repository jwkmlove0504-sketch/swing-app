# -*- coding: utf-8 -*-
"""
⚡ 익일 상한가 후보 (최단기 단타) — 하루 1종목
 조건 (6년 연구에서 가장 나았던 조합): 오늘 상한가 마감 + 52주 신고가 + 최근 90일 악재 공시 없음
          + ETF·ETN·우선주·스팩 제외 + 거래대금 50억 이상 → 거래대금 1위
 과거 통계(1,480회, 오늘 종가 매수): 다음날 상한가 15.7% · 평균 +4.4% · 중간값 +1.4% · 하위10% −12% · 최악 −47%
 규칙: 시간외 종가(15:40~16:00) 매수 또는 다음날 시초가 0~+10%일 때만 / 손절 −5% / +15% 절반 / 다음날 15:20 전 정리
 결과: docs/data/lu.json (실제 성적 누적)
"""
import os
import engine as E


def _up_list():
    rows = []
    for mk in ("KOSPI", "KOSDAQ"):
        for pg in (1, 2):
            try:
                xs = E.jget(f"https://m.stock.naver.com/api/stocks/up/{mk}?page={pg}&pageSize=50")["stocks"]
            except Exception as e:
                print("[상한가 목록 오류]", e)
                break
            for x in xs:
                if E.fnum(x["fluctuationsRatio"]) >= 29:
                    rows.append({"code": x["itemCode"], "name": x["stockName"], "market": mk,
                                 "chg": E.fnum(x["fluctuationsRatio"])})
            if not xs or E.fnum(xs[-1]["fluctuationsRatio"]) < 29:
                break
    return rows


def _tick_down(p):
    """호가 단위로 내림"""
    t = 1 if p < 2000 else 5 if p < 5000 else 10 if p < 20000 else 50 if p < 50000 else 100 if p < 200000 else 500 if p < 500000 else 1000
    return int(p // t * t)


def _grade(prev, cs):
    """전날 후보의 다음날 성적"""
    after = [x for x in cs if x["d"] > prev["date"]]
    if not after:
        return False
    n = after[0]
    e = prev["price"]
    prev["next"] = {"d": n["d"], "o": n["o"], "h": n["h"], "l": n["l"], "c": n["c"]}
    prev["ret_close"] = round((n["c"] / e - 1) * 100, 1)
    prev["ret_open"] = round((n["o"] / e - 1) * 100, 1)
    prev["max"] = round((n["h"] / e - 1) * 100, 1)
    prev["limit"] = n["c"] >= e * 1.29
    # 규칙대로 했을 때 (종가 매수 → 손절 −5% / +15% 절반 / 종가 정리) 대략 수익
    lo, hi = n["l"] / e - 1, n["h"] / e - 1
    if n["o"] / e - 1 <= -0.05:
        r = n["o"] / e - 1
    elif lo <= -0.05 and hi < 0.15:
        r = -0.05
    elif hi >= 0.15:
        rest = max(0.0, n["c"] / e - 1) if not (lo <= 0 and n["c"] < e) else 0.0
        r = 0.5 * 0.15 + 0.5 * rest
    else:
        r = n["c"] / e - 1
    prev["ret_rule"] = round(r * 100 - 0.3, 1)
    return True


GOOD = ("공급계약", "수주", "영업실적", "잠정", "실적", "무상증자", "자기주식", "자사주", "특허", "품목허가", "허가", "승인",
        "임상", "인수", "합병", "신규시설", "투자판단", "기술이전", "라이선스", "MOU", "협약")


def catalyst(code, today):
    """오늘 재료: 공시 재료 / 뉴스만 / 재료 불명"""
    disc, news, themes = [], [], []
    try:
        disc = [t for d, t in E.get_disc(code) if d == today][:4]
    except Exception:
        pass
    try:
        j = E.jget(f"https://m.stock.naver.com/api/news/stock/{code}?pageSize=5")
        for grp in j[:5]:
            for it in grp.get("items", [])[:1]:
                if (it.get("datetime") or "")[:8] == today:
                    news.append({"t": it.get("titleFull") or it.get("title"), "o": it.get("officeName"), "u": it.get("mobileNewsUrl")})
    except Exception:
        pass
    try:
        j = E.jget(f"https://m.stock.naver.com/api/stock/{code}/integration")
        for k, v in j.items():
            if "theme" in k.lower() and isinstance(v, list):
                themes = [x.get("themeName") or x.get("name") for x in v if isinstance(x, dict)][:3]
    except Exception:
        pass
    good = [t for t in disc if any(w in t for w in GOOD)]
    cat = "공시 재료" if good else "뉴스·테마" if (news or themes) else "재료 불명"
    return {"cat": cat, "disc": disc[:3], "news": news[:3], "themes": [t for t in themes if t]}


def cat_stats(rows):
    out = {}
    for h in rows:
        if not h.get("next"):
            continue
        k = ("✅ " if h.get("ok") else "") + h.get("cat", "재료 불명")
        g = out.setdefault(k, {"n": 0, "limit": 0, "sum": 0.0, "win": 0})
        g["n"] += 1
        g["limit"] += 1 if h["limit"] else 0
        g["sum"] += h["ret_close"]
        g["win"] += 1 if h["ret_close"] > 0.3 else 0
    return [{"k": k, "n": g["n"], "limit": g["limit"], "avg": round(g["sum"] / g["n"] - 0.3, 1), "win": g["win"]}
            for k, g in sorted(out.items(), key=lambda x: -x[1]["n"])]


def lu_run(force=False):
    path = os.path.join(E.DOCS_DATA, "lu.json")
    S = E.jload(path, {})
    S.setdefault("history", [])
    now = E.now_kst()
    today = now.strftime("%Y%m%d")
    hm = now.hour * 100 + now.minute
    # 다음날 정리 알림 (15:05 이후 1번)
    last = S.get("pick")
    if last and last.get("date") != today and hm >= 1505 and S.get("reminded") != today and not force:
        S["reminded"] = today
        E.push(f"⚡ 단타 정리: {last['name']}", "상한가가 아니면 15:20 전에 전량 매도하세요 (어제 상한가 후보)", 4, ["zap"])
        E.jsave(path, S)
    # 다음날 장중: 어제 후보 현재가 갱신 + 손절·절반 익절 도달 알림 (샀다면)
    if last and last.get("date") != today and 900 <= hm <= 1535:
        try:
            cs = E.get_candles(last["code"], 3)
            x = cs[-1]
            if x["d"] == today:
                last["now"] = {"p": x["c"], "h": x["h"], "l": x["l"], "o": x["o"], "t": now.strftime("%H:%M")}
                fl = last.setdefault("flags", {})
                if x["l"] <= last["stop"] and not fl.get("stop"):
                    fl["stop"] = 1
                    E.push(f"🔴 단타 손절선: {last['name']}", f"{last['stop']:,}원(−5%) 도달 — 샀다면 카카오 자동 손절을 확인하세요", 5, ["warning"])
                if x["h"] >= last["half"] and not fl.get("half"):
                    fl["half"] = 1
                    E.push(f"🟢 단타 +15%: {last['name']}", f"{last['half']:,}원 도달 — 샀다면 절반 팔고 나머지 손절을 산 가격으로 올리세요", 5, ["moneybag"])
                if x["h"] >= last["lu_next"] * 0.999 and not fl.get("lu"):
                    fl["lu"] = 1
                    E.push(f"🔥 단타 상한가: {last['name']}", "상한가 도달 — 상한가로 마감하면 들고 갔다가 다음날 시초가에 정리", 4, ["fire"])
                S["pick"] = last
                E.jsave(path, S)
        except Exception as e:
            print("[단타 장중 오류]", e)
    if (hm < 1532 or S.get("date") == today) and not force:
        return
    # 1) 지난 후보 성적 채우기
    for h in S["history"][:5]:
        if "next" not in h and h.get("code") and h.get("date") != today:
            try:
                _grade(h, E.get_candles(h["code"], 10))
            except Exception as e:
                print("[단타 성적 오류]", h["name"], e)
    S.setdefault("cand_hist", [])
    for h in S["cand_hist"][:80]:
        if "next" not in h and h.get("date") != today:
            try:
                _grade(h, E.get_candles(h["code"], 10))
            except Exception:
                pass
    # 2) 오늘 후보
    cands = []
    for r in _up_list():
        if E.excluded(r["name"]) or "ETN" in r["name"].upper():
            continue
        try:
            cs = E.get_candles(r["code"], 260)
            ind = E.Ind(cs)
        except Exception:
            continue
        i = len(ind.c) - 1
        if cs[-1]["d"] != today:
            continue
        hi52 = max(ind.h[-251:-1]) if len(ind.h) > 21 else 1e18
        amt = ind.c[i] * ind.v[i] / 1e8
        r.update(price=ind.c[i], amt=round(amt), vr=round(ind.v[i] / ((sum(ind.v[-21:-1]) / 20) or 1), 1),
                 new_high=ind.c[i] > hi52, at_close=ind.c[i] >= ind.h[i] * 0.999, days=len(cs))
        try:
            r["bad"] = E.bad_disc(E.get_disc(r["code"]), today, 90)[:1]
        except Exception:
            r["bad"] = []
        r["ok"] = r["new_high"] and r["at_close"] and not r["bad"] and amt >= 50
        cands.append(r)
    cands.sort(key=lambda r: (not r["ok"], -r["amt"]))
    for r in cands[:15]:
        try:
            r.update(catalyst(r["code"], today))
        except Exception as e:
            print("[재료 오류]", r["name"], e)
    S["cand_hist"] = [h for h in S["cand_hist"] if h.get("date") != today]
    S["cand_hist"] = [{"date": today, "code": r["code"], "name": r["name"], "price": r["price"], "ok": r["ok"],
                       "cat": r.get("cat", "재료 불명")} for r in cands[:15] if r.get("price")] + S["cand_hist"]
    S["cand_hist"] = S["cand_hist"][:600]
    S["cat_stats"] = cat_stats(S["cand_hist"])
    S["history"] = [h for h in S["history"] if h.get("date") != today]
    S["date"] = today
    S["cands"] = cands[:12]
    S["updated"] = now.strftime("%Y-%m-%d %H:%M")
    ok = [r for r in cands if r["ok"]]
    if ok:
        p = ok[0]
        e = p["price"]
        pick = {"date": today, "code": p["code"], "name": p["name"], "market": p["market"], "price": e,
                "amt": p["amt"], "vr": p["vr"], "young": p["days"] < 250,
                "stop": _tick_down(e * 0.95), "half": _tick_down(e * 1.15), "lu_next": _tick_down(e * 1.3),
                "open_max": _tick_down(e * 1.10), "cat": p.get("cat"), "disc": p.get("disc", []),
                "news": p.get("news", []), "themes": p.get("themes", [])}
        S["pick"] = pick
        S["history"].insert(0, dict(pick))
        S["history"] = S["history"][:60]
        E.push(f"⚡ 내일 상한가 후보: {p['name']}",
               f"종가 {e:,.0f}원 · 지금~16:00 시간외 종가로 사거나, 내일 시초가가 {e:,.0f}~{pick['open_max']:,.0f}원일 때만 · "
               f"손절 {pick['stop']:,}원 · +15% {pick['half']:,}원에서 절반 · 내일 15:20 전 정리 (확률 약 16%, 고위험)", 3, ["zap"])
    else:
        S["pick"] = None
        S["history"].insert(0, {"date": today, "none": True})
        S["history"] = S["history"][:60]
    # 3) 누적 성적
    done = [h for h in S["history"] if h.get("next")]
    if done:
        S["stats"] = {"n": len(done), "limit": sum(1 for h in done if h["limit"]),
                      "avg_close": round(sum(h["ret_close"] for h in done) / len(done), 1),
                      "avg_rule": round(sum(h["ret_rule"] for h in done) / len(done), 1),
                      "win": sum(1 for h in done if h["ret_rule"] > 0)}
    E.jsave(path, S)
    print("[단타]", S["pick"]["name"] if S.get("pick") else "후보 없음", f"상한가 {len(cands)}개")
