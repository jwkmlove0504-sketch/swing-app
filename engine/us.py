# -*- coding: utf-8 -*-
"""
미국 모멘텀 TOP5 (검증: 2005~2026, 원화 기준 연 28%, 최대낙폭 −35% / 생존편향 있음)
 - 매달 첫 거래일: 대형주 중 '최근 6개월(최근 1개월 제외)' 수익률 상위 5종목 (200일선 위, 수익 +)
 - 매일: 보유 종목이 산 뒤 최고 종가 대비 −15%면 매도 (빈자리는 다음 달까지 현금)
 - 판단은 미국 종가(한국 아침), 주문은 그날 밤 예약 주문
결과: docs/data/us.json
"""
import json, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

import engine as E

UNIVERSE = ("AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO COST NFLX AMD ADBE PEP CSCO TMUS INTC QCOM TXN AMGN INTU "
            "HON AMAT SBUX ISRG BKNG MDLZ ADI GILD ADP VRTX REGN LRCX MU PANW SNPS KLAC CDNS MAR ORLY CTAS ASML "
            "MNST FTNT CSX PCAR ROST PAYX ODFL KDP FAST EA DXCM IDXX CTSH EXC XEL BIIB ON CPRT WDAY VRSK "
            "TTWO MCHP NXPI MRVL CRWD DDOG ZS TEAM PLTR ABNB MELI LULU APP "
            "JPM V MA UNH LLY JNJ XOM WMT PG HD KO MRK ABBV CVX BAC ORCL CRM TMO ACN MCD LIN DHR WFC "
            "DIS ABT NKE CAT GE IBM GS NOW UBER SPGI BLK AXP NEE RTX UNP LOW DE SYK PGR ETN").split()
KO = {"AAPL": "애플", "MSFT": "마이크로소프트", "NVDA": "엔비디아", "AMZN": "아마존", "GOOGL": "알파벳(구글)",
      "META": "메타", "TSLA": "테슬라", "AVGO": "브로드컴", "COST": "코스트코", "NFLX": "넷플릭스", "AMD": "AMD",
      "PLTR": "팔란티어", "MU": "마이크론", "LLY": "일라이릴리", "JPM": "JP모건", "WMT": "월마트", "ORCL": "오라클",
      "GE": "GE에어로스페이스", "GS": "골드만삭스", "UBER": "우버", "CRWD": "크라우드스트라이크", "APP": "앱러빈",
      "NOW": "서비스나우", "IBM": "IBM", "CAT": "캐터필러", "LRCX": "램리서치", "AMAT": "어플라이드머티리얼즈",
      "KLAC": "KLA", "ASML": "ASML", "PANW": "팔로알토", "NFLX ": "넷플릭스", "V": "비자", "MA": "마스터카드",
      "BKNG": "부킹홀딩스", "ISRG": "인튜이티브서지컬", "MELI": "메르카도리브레", "DDOG": "데이터독",
      "ANET": "아리스타", "TEAM": "아틀라시안", "ZS": "지스케일러", "FTNT": "포티넷", "WDAY": "워크데이",
      "TMO": "써모피셔", "CDNS": "케이던스", "SNPS": "시놉시스", "ADBE": "어도비", "CRM": "세일즈포스", "INTU": "인튜이트",
      "QCOM": "퀄컴", "INTC": "인텔", "TXN": "텍사스인스트루먼트", "MRVL": "마벨", "ABNB": "에어비앤비", "UNH": "유나이티드헬스",
      "XOM": "엑슨모빌", "HD": "홈디포", "KO": "코카콜라", "PEP": "펩시코", "MCD": "맥도날드", "DIS": "디즈니", "NKE": "나이키",
      "SBUX": "스타벅스", "PG": "P&G", "JNJ": "존슨앤드존슨", "ABBV": "애브비", "MRK": "머크", "CVX": "셰브론", "WFC": "웰스파고",
      "BLK": "블랙록", "SPGI": "S&P글로벌", "NEE": "넥스트에라", "DE": "디어", "LOW": "로우스", "UNP": "유니온퍼시픽", "RTX": "RTX", "ETN": "이튼", "AXP": "아메리칸익스프레스", "BAC": "뱅크오브아메리카"}
N, LOOK, SKIP, TRAIL = 5, 126, 21, 15
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}


def yahoo(sym, days=420):
    url = (f"https://query{1 + sum(map(ord, sym)) % 2}.finance.yahoo.com/v8/finance/chart/{sym}"
           f"?period1={int(time.time()) - days * 86400}&period2={int(time.time())}&interval=1d&events=split,div")
    last = None
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                j = json.loads(r.read().decode())
            res = j["chart"]["result"][0]
            q = res["indicators"]["quote"][0]
            adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or q["close"]
            out = []
            for t, a, c in zip(res["timestamp"], adj, q["close"]):
                if a and c:
                    out.append((time.strftime("%Y%m%d", time.gmtime(t - 5 * 3600)), float(a), float(c)))
            meta = res.get("meta", {})
            return {"d": [x[0] for x in out], "adj": [x[1] for x in out], "c": [x[2] for x in out],
                    "name": meta.get("shortName") or meta.get("longName") or sym}
        except Exception as e:
            last = e
            time.sleep(2 * (i + 1))
    print("[미국 시세 실패]", sym, last)
    return None


def pick(data):
    rows = []
    for sym, d in data.items():
        a = d["adj"]
        if len(a) < 200 + 1 or len(a) < LOOK + SKIP + 1:
            continue
        ma200 = sum(a[-200:]) / 200
        mom = a[-1 - SKIP] / a[-1 - SKIP - LOOK] - 1
        r1 = a[-1] / a[-22] - 1
        rows.append({"sym": sym, "name": KO.get(sym, d["name"]), "price": round(d["c"][-1], 2), "mom": round(mom * 100, 1),
                     "r1": round(r1 * 100, 1), "above": a[-1] > ma200, "ok": a[-1] > ma200 and mom > 0})
    rows.sort(key=lambda r: -r["mom"])
    return rows


def us_run(force=False):
    s = E.cfg()
    u = s.get("us") or {}
    if not u.get("on", True):
        return
    cap = u.get("capital", 1000000)
    path = E.os.path.join(E.DOCS_DATA, "us.json")
    S = E.jload(path, {})
    S.setdefault("positions", [])
    S.setdefault("history", [])
    S.setdefault("alerts", [])
    now = E.now_kst()
    today = now.strftime("%Y%m%d")
    if S.get("checked") == today and not force:
        return
    syms = UNIVERSE + ["SPY", "KRW=X"]
    with ThreadPoolExecutor(6) as ex:
        got = dict(zip(syms, ex.map(yahoo, syms)))
    data = {k: v for k, v in got.items() if v and k not in ("SPY", "KRW=X")}
    if len(data) < 60:
        E.health_alert("us", f"미국 시세를 {len(data)}종목만 받았습니다 (야후 데이터 오류 가능)")
        return
    fx = got.get("KRW=X")
    fxv = fx["c"][-1] if fx else S.get("fx", 1350)
    spy = got.get("SPY")
    last_day = max(d["d"][-1] for d in data.values())
    S["fx"] = round(fxv, 1)
    S["data_date"] = last_day
    S["checked"] = today
    per_krw = cap / N

    def alert(t):
        S["alerts"].insert(0, {"t": now.strftime("%m-%d %H:%M"), "m": t})
        S["alerts"] = S["alerts"][:40]

    # 1) 보유 감시: 산 뒤 최고 종가 대비 −15%
    keep, sells = [], []
    for p in S["positions"]:
        d = data.get(p["sym"])
        if not d:
            keep.append(p)
            continue
        closes = [c for dd, c in zip(d["d"], d["c"]) if dd >= p["date"]]
        px = d["c"][-1]
        p["high"] = round(max([p.get("high", p["entry"])] + closes), 2)
        p["stop"] = round(p["high"] * (1 - TRAIL / 100), 2)
        p["price"], p["pct"] = round(px, 2), round((px / p["entry"] - 1) * 100, 1)
        if px <= p["stop"] and p.get("last_seen") != last_day:
            S["history"].insert(0, {**p, "exit": round(px, 2), "out": last_day, "why": f"고점 대비 −{TRAIL}%"})
            sells.append(f"{p['name']}({p['sym']}) {p['pct']:+.1f}%")
            continue
        p["last_seen"] = last_day
        keep.append(p)
    S["positions"] = keep
    if sells:
        msg = " · ".join(sells) + " → 오늘 밤 전량 매도 예약 (빈자리는 다음 달 교체 때 채웁니다)"
        E.push("🔴 미국 종목 매도", msg, 5, ["warning"])
        alert("🔴 매도: " + msg)

    # 2) 매달 첫 거래일: 교체
    ranks = pick(data)
    S["ranks"] = ranks[:15]
    month = last_day[:6]
    spy_on = None
    if spy and len(spy["adj"]) >= 200:
        spy_on = spy["adj"][-1] > sum(spy["adj"][-200:]) / 200
    S["spy_above"] = spy_on
    if S.get("rebal") != month:
        S["rebal"] = month
        top = [r for r in ranks if r["ok"]][:N]
        top_syms = {r["sym"] for r in top}
        held = {p["sym"]: p for p in S["positions"]}
        out_ = [p for p in S["positions"] if p["sym"] not in top_syms]
        for p in out_:
            S["history"].insert(0, {**p, "exit": p.get("price", p["entry"]), "out": last_day, "why": "월간 교체"})
        S["positions"] = [p for p in S["positions"] if p["sym"] in top_syms]
        new = []
        for r in top:
            if r["sym"] in held:
                continue
            S["positions"].append({"sym": r["sym"], "name": r["name"], "entry": r["price"], "date": last_day,
                                   "high": r["price"], "stop": round(r["price"] * (1 - TRAIL / 100), 2),
                                   "price": r["price"], "pct": 0.0, "mom": r["mom"], "last_seen": last_day})
            new.append(r)
        lines = []
        if out_:
            lines.append("팔기: " + ", ".join(f"{p['name']}({p['sym']})" for p in out_))
        if new:
            lines.append("사기: " + ", ".join(f"{r['name']}({r['sym']})" for r in new) + f" — 종목당 약 {per_krw/10000:.0f}만 원")
        if lines:
            msg = " / ".join(lines) + " · 오늘 밤 예약 주문(카카오 소수점 금액 주문)"
            E.push(f"🇺🇸 {int(month[4:])}월 미국 TOP{N} 교체", msg, 5, ["us"])
            alert(f"🇺🇸 {int(month[4:])}월 교체 — {msg}")
        else:
            alert(f"🇺🇸 {int(month[4:])}월 점검 — 바꿀 종목 없음")
    S["settings"] = {"capital": cap, "n": N, "look_m": LOOK // 21, "trail": TRAIL, "per_krw": round(per_krw)}
    S["updated"] = now.strftime("%Y-%m-%d %H:%M")
    E.jsave(path, S)
    print(f"[미국] {last_day} 보유 {len(S['positions'])} 매도 {len(sells)}")
