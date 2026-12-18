# -*- coding: utf-8 -*-
"""
⚡ 익일 상한가 후보 (최단기 단타) — 하루 1종목
 조건 (6년 연구에서 가장 나았던 조합): 오늘 상한가 마감 + 52주 신고가 + 최근 90일 악재 공시 없음
          + ETF·ETN·우선주·스팩 제외 + 거래대금 50억 이상 → 거래대금 1위
 과거 통계(1,480회, 오늘 종가 매수): 다음날 상한가 15.7% · 평균 +4.4% · 중간값 +1.4% · 하위10% −12% · 최악 −47%
 규칙: 시간외 종가(15:40~16:00) 매수 또는 다음날 시초가 0~+10%일 때만 / 손절 −7% / 다음날 시초가 플러스면 시초가 전량 / +15% 전량 매도 / 다음날 15:20 전 정리 / 최대 3종목
 결과: docs/data/lu.json (실제 성적 누적)
"""
import os
import engine as E


N_PICK, STOP = 3, 7      # 2026-12-17 검증: 최대 3종목(이긴 날 80.9→83.1%, 함께 손실 날 5.1→3.6%), 손절 −7%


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
    # 규칙대로 했을 때 (종가 매수 → 손절 −5% / +15% 전량 / 종가 정리) 대략 수익
    lo, hi = n["l"] / e - 1, n["h"] / e - 1
    st = STOP / 100
    if n["o"] > e * (1 + GAP / 100):                # 2026-12-17 채택: 시초가가 매수가보다 높으면(플러스) 시초가 전량
        r = n["o"] / e - 1
    elif n["o"] / e - 1 <= -st:
        r = n["o"] / e - 1
    elif lo <= -st:
        r = -st
    elif hi >= 0.15:
        r = max(n["o"] / e - 1, 0.15)
    else:
        r = n["c"] / e - 1
    prev["ret_rule"] = round(r * 100 - 0.3, 1)
    return True


GAP = 0  # 다음날 시초가가 매수가보다 높으면(플러스면) 시초가(동시호가)에 전량 매도 — 2026-12-17 검증 3,200회: 승률 67→79%, 평균 +5.27→+5.40% (이전 +5% 기준)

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


def pre_run(dry=False):
    """15:12~15:30 예비 후보: 지금 상한가이고 조건에 맞는 종목 (15:30 마감 확인 후 바로 시간외 종가 주문하도록)"""
    path = os.path.join(E.DOCS_DATA, "lu.json")
    S = E.jload(path, {})
    now = E.now_kst()
    today = now.strftime("%Y%m%d")
    hm = now.hour * 100 + now.minute
    if not dry and (not (1512 <= hm < 1530) or S.get("pre_date") == today or now.weekday() >= 5):
        return
    rows = []
    for r in _up_list():
        if E.excluded(r["name"]) or "ETN" in r["name"].upper():
            continue
        try:
            cs = E.get_candles(r["code"], 260)
            if cs[-1]["d"] != today and not dry:
                continue
            ind = E.Ind(cs)
            i = len(ind.c) - 1
            hi52 = max(ind.h[-251:-1]) if len(ind.h) > 21 else 1e18
            amt = ind.c[i] * ind.v[i] / 1e8
            at_hi = ind.c[i] >= ind.h[i] * 0.999
            newhi = ind.c[i] > hi52
            bad = E.bad_disc(E.get_disc(r["code"]), today, 90)[:1]
        except Exception as e:
            print("[예비 후보 오류]", r.get("name"), e)
            continue
        # 마감까지 15분 남아 거래대금은 조금 낮춰서 봄 (확정은 15:31에 원래 기준으로)
        ok1 = at_hi and newhi and not bad and amt >= 40
        ok2 = at_hi and not bad and len(cs) >= 250 and (amt >= 40 or (newhi and amt >= 15))
        if ok1 or ok2:
            rows.append({"code": r["code"], "name": r["name"], "price": ind.c[i], "amt": round(amt), "tier": "1순위" if ok1 else "2순위"})
    rows.sort(key=lambda r: (r["tier"] != "1순위", -r["amt"]))
    if dry:
        print("[예비 후보 시험]", rows[:5]); return
    S["pre_date"] = today
    S["pre"] = {"date": today, "t": now.strftime("%H:%M"), "list": rows[:5]}
    E.jsave(path, S)
    if rows:
        E.push(f"⏳ 단타 예비 후보 {min(len(rows), 5)}종목 ({now.strftime('%H:%M')})",
               " / ".join(f"{r['name']} {r['price']:,.0f}원" + ("(2순위)" if r["tier"] == "2순위" else "") for r in rows[:5])
               + " · 카카오에 미리 띄워 두고, 15:30에 상한가로 마감했으면 바로 '시간외 종가' 매수 주문 (위에서부터 1종목, 투자금의 3분의 1 · 못 사면 다음 종목). 확정 후보 알림은 15:31쯤 와요",
               4, ["hourglass"])
    else:
        print("[예비 후보] 없음")


def retry_run():
    """16:00 이후 1번: 오늘 후보를 못 샀으면 애프터마켓(16:00~20:00, 2026-09-14부터 시간외 단일가 대체)으로 다시 주문 안내"""
    path = os.path.join(E.DOCS_DATA, "lu.json")
    S = E.jload(path, {})
    now = E.now_kst()
    today = now.strftime("%Y%m%d")
    hm = now.hour * 100 + now.minute
    if not (1600 <= hm < 1750) or S.get("retry_date") == today or S.get("date") != today:
        return
    picks = [p for p in (S.get("picks") or []) if p.get("date") == today]
    S["retry_date"] = today
    E.jsave(path, S)
    if not picks:
        return
    try:
        my = E.jload(os.path.join(E.DOCS_DATA, "my.json"), {})
        have = {p["code"] for p in my.get("positions") or [] if p.get("kind") == "lu"}
    except Exception:
        have = set()
    left = [p for p in picks if p["code"] not in have]
    if not left:
        return
    E.push("🔁 단타 못 샀다면: 애프터마켓으로 한 번 더",
           " / ".join(f"{p['name']} {p['price']:,.0f}원" for p in left)
           + " · 먼저 카카오 미체결 내역 확인: 15:30 주문이 아직 살아 있으면(넥스트레이드 종목) 그대로 두기, 없어졌으면 같은 가격(오늘 종가)으로 지정가 매수 주문 → 16:00~20:00 애프터마켓에서 실시간으로 체결돼요. 종가보다 비싸게는 사지 않기. 20:00까지 안 사지면 오늘은 쉬기 (" + E.next_krx_label() + " 9시 이후 쫓아 사지 않기)",
           4, ["repeat"])


def lu_run(force=False):
    path = os.path.join(E.DOCS_DATA, "lu.json")
    S = E.jload(path, {})
    S.setdefault("history", [])
    now = E.now_kst()
    today = now.strftime("%Y%m%d")
    hm = now.hour * 100 + now.minute
    lasts = [x for x in (S.get("picks") or ([S["pick"]] if S.get("pick") else [])) if x.get("date") != today]
    # 아침 알림 (08:30~09:00 1번): 동시호가 예상 체결가가 매수가보다 높으면 시장가 전량 매도 주문
    if lasts and 830 <= hm < 900 and S.get("am") != today and not force:
        S["am"] = today
        E.push("⚡ 단타 아침 확인: " + ", ".join(x["name"] for x in lasts),
               "08:55쯤 카카오 예상 체결가 확인 → " + " · ".join(f"{x['name']} 매수가 {x['price']:,.0f}원보다 높으면 시장가 전량 판매" for x in lasts)
               + " (시초가에 체결돼요). 낮으면 그대로 두고 +15% 알림·15:20 정리 (−7% 손절은 카카오)", 4, ["sunrise"])
        E.jsave(path, S)
    # 다음날 정리 알림 (15:05 이후 1번)
    if lasts and hm >= 1505 and S.get("reminded") != today and not force:
        S["reminded"] = today
        E.push("⚡ 단타 정리: " + ", ".join(x["name"] for x in lasts), "샀다면: +15% 알림이 없었으면 15:20 전에 전량 매도하세요", 4, ["zap"])
        E.jsave(path, S)
    # 다음날 장중: 어제 후보 현재가 갱신 + 손절·익절·상한가 도달 알림 (샀다면)
    if lasts and 900 <= hm <= 1535:
        changed = False
        for last in lasts:
            try:
                cs = E.get_candles(last["code"], 3)
                x = cs[-1]
                if x["d"] != today:
                    continue
                last["now"] = {"p": x["c"], "h": x["h"], "l": x["l"], "o": x["o"], "t": now.strftime("%H:%M")}
                fl = last.setdefault("flags", {})
                if x["o"] > last["price"] * (1 + GAP / 100) and not fl.get("gap") and hm <= 930:
                    fl["gap"] = 1
                    E.push(f"🟢 단타 시초가 +{(x['o'] / last['price'] - 1) * 100:.1f}%: {last['name']}",
                           f"시초가 {x['o']:,}원 — 규칙: 시초가가 플러스면 전량 매도. 아직 안 팔았다면 지금 판매하세요", 5, ["moneybag"])
                if x["l"] <= last["stop"] and not fl.get("stop"):
                    fl["stop"] = 1
                    E.push(f"🔴 단타 손절선: {last['name']}", f"{last['stop']:,}원(−{STOP}%) 도달 — 샀다면 카카오 자동 손절을 확인하세요", 5, ["warning"])
                if x["h"] >= last["half"] and not fl.get("half"):
                    fl["half"] = 1
                    E.push(f"🟢 단타 +15%: {last['name']}", f"{last['half']:,}원 도달 — 샀다면 지금 전량 매도하세요 (규칙: +15% 전량)", 5, ["moneybag"])
                if x["h"] >= last["lu_next"] * 0.999 and not fl.get("lu"):
                    fl["lu"] = 1
                    E.push(f"🔥 단타 상한가: {last['name']}", "상한가 도달 — 아직 안 팔았다면 지금 전량 매도하세요", 4, ["fire"])
                changed = True
            except Exception as e:
                print("[단타 장중 오류]", e)
        if changed:
            E.jsave(path, S)
    # 2026-12-17: 15:20~15:30 종가 동시호가에 상한가가 된 종목은 15:3x 목록에 늦게 올라옴(윈스테크넷) → 15:40·15:50에 다시 확인해 추가
    re_ = False
    if S.get("date") == today and not force:
        rn = (S.get("re") or {}).get(today, 0)
        if (hm >= 1540 and rn < 1) or (hm >= 1550 and rn < 2):
            S["re"] = {today: rn + 1}
            re_ = True
        else:
            return
    elif hm < 1531 and not force:
        return
    old_today = [x for x in (S.get("picks") or []) if x.get("date") == today] if re_ else []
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
        # 2순위 (2026-12-11 검증): 상한가 마감 + 거래대금 50억↑ + 악재 없음 + 상장 1년↑, 신고가는 아님 → 6년 2,011회 승률 66.6% · 평균 +4.8% (매년 +3.6~5.9%)
        # 2026-12-17: 상한가+신고가+거래대금 20~50억도 2순위 (6년 45회 승률 87% · 평균 +13%)
        r["ok2"] = (not r["ok"]) and r["at_close"] and not r["bad"] and len(cs) >= 250 and (amt >= 50 or (r["new_high"] and amt >= 20))
        cands.append(r)
    cands.sort(key=lambda r: (not r["ok"], not r.get("ok2"), -r["amt"]))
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
    ok = [dict(r, tier="1순위") for r in cands if r["ok"]][:N_PICK]
    ok += [dict(r, tier="2순위") for r in cands if r.get("ok2")][:N_PICK - len(ok)]
    S["prev"] = [x for x in (S.get("picks") or []) if x.get("date") != today]
    picks = []
    for p in ok:
        e = p["price"]
        picks.append({"date": today, "code": p["code"], "name": p["name"], "market": p["market"], "price": e,
                      "amt": p["amt"], "vr": p["vr"], "young": p["days"] < 250,
                      "stop": _tick_down(e * (1 - STOP / 100)), "half": _tick_down(e * 1.15), "gap": _tick_down(e * (1 + GAP / 100)), "lu_next": _tick_down(e * 1.3),
                      "open_max": _tick_down(e * 1.10), "cat": p.get("cat"), "disc": p.get("disc", []),
                      "news": p.get("news", []), "themes": p.get("themes", []), "tier": p["tier"]})
    added = picks
    if re_:
        oc = {x["code"] for x in old_today}
        added = [x for x in picks if x["code"] not in oc][:max(0, N_PICK - len(old_today))]
        picks = old_today + added
    S["picks"] = picks
    # 2026-12-17 규칙(시초가 플러스면 시초가 전량 / 마이너스면 −7·+15·15:20) 기준 6년 성적. gap5 = 시초가 플러스 비율
    S["tiers"] = {"1순위": {"win": 80.5, "avg": 5.97, "n": 1189, "gap5": 75.4, "hit15": 3.4, "stop": 15.6, "desc": "상한가 + 52주 신고가 + 거래대금 50억↑ + 악재 없음"},
                  "2순위": {"win": 79.6, "avg": 5.04, "n": 2017, "gap5": 75.6, "hit15": 2.5, "stop": 15.5, "desc": "상한가 + 거래대금 50억↑(신고가면 20억↑) + 악재 없음"}}
    S["pick"] = picks[0] if picks else None
    if picks:
        for pk in picks:
            S["history"].insert(0, dict(pk))
        S["history"] = S["history"][:80]
    if re_ and added:
        E.push(f"⚡ 단타 추가 후보 {len(added)}종목: " + ", ".join(x["name"] + ("(2순위)" if x["tier"] == "2순위" else "") for x in added),
               " / ".join(f"{x['name']} 종가 {x['price']:,.0f}원·손절 {x['stop']:,}원" for x in added) +
               " · 장 마감 직전에 상한가가 돼서 늦게 잡혔어요. 지금 바로 '시간외 종가'(16:00까지) 또는 16:00~20:00 애프터마켓에서 종가 지정가로 · 1종목만, 투자금의 3분의 1", 4, ["zap"])
    if picks and not re_:
        E.push(f"⚡ 단타 후보 {len(picks)}종목: " + ", ".join(x["name"] + ("(2순위)" if x["tier"] == "2순위" else "") for x in picks),
               " / ".join(f"{x['name']} 종가 {x['price']:,.0f}원·손절 {x['stop']:,}원" for x in picks) +
               f" · 지금 바로 '시간외 종가'로 매수 주문(먼저 넣은 순서로 체결, 16:00까지 기다리기) → 못 사면 16:00~20:00 애프터마켓에서 같은 가격(종가) 지정가로 한 번 더 · 위에서부터 1종목만(투자금의 3분의 1), 못 사면 다음 후보 · " + E.next_krx_label() + " 시초가 플러스면 장 시작 때 전량, 마이너스면 +15% 알림 때 전량 · 15:20 전 정리 (고위험)", 3, ["zap"])
    if not picks:
        S["history"].insert(0, {"date": today, "none": True})
        S["history"] = S["history"][:80]
    # 3) 누적 성적
    done = [h for h in S["history"] if h.get("next")]
    if done:
        S["stats"] = {"n": len(done), "limit": sum(1 for h in done if h["limit"]),
                      "avg_close": round(sum(h["ret_close"] for h in done) / len(done), 1),
                      "avg_rule": round(sum(h["ret_rule"] for h in done) / len(done), 1),
                      "win": sum(1 for h in done if h["ret_rule"] > 0)}
    E.jsave(path, S)
    print("[단타]", [x["name"] for x in S.get("picks", [])] or "후보 없음", f"상한가 {len(cands)}개")
