# -*- coding: utf-8 -*-
"""
리치맘 스윙 엔진 — GitHub Actions에서 실행
  python engine/engine.py tick       # 평일 장중 10분마다: 보유 감시 + 14:20 이후 하루 1번 스캔/매수추천
  python engine/engine.py backtest   # 손절·목표 조합별 300만원 포트폴리오 검증

규칙 (리치맘 "무릎에서 사서 어깨에서 판다")
  매수: 저점권 + 5일선이 60일선 상향돌파(골든크로스) + 정배열(5>20>60) + 시장 신호등이 빨강이 아님
  매도: 손절가 이탈 / 목표가 도달 / 데드크로스(5·20일선이 60일선 아래)
"""
import json, os, re, sys, time, math, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS_DATA = os.path.join(ROOT, "docs", "data")
os.makedirs(DOCS_DATA, exist_ok=True)
CONFIG = os.path.join(ROOT, "engine", "config.json")
KST = timezone(timedelta(hours=9))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"}
ETF_WORDS = ("KODEX", "TIGER", "KBSTAR", "RISE ", "ACE ", "SOL ", "HANARO", "ARIRANG", "KOSEF",
             "PLUS ", "1Q ", "TIMEFOLIO", "KIWOOM", "WON ", "BNK ", "마이다스", "히어로즈",
             "에셋플러스", "파워 ", "TREX", "FOCUS", "UNICORN", "VITA", "ETN", "스팩", "리츠")
COST = 0.003  # 수수료+거래세 대략 (모델·검증용)
SELL_TAX = 0.002  # 2026 매도 증권거래세 (코스피 0.05%+농특세 0.15%, 코스닥 0.20%)


def net_pnl(buy, sell, q, fee_pct=None):
    """실제 손익: 가격 차이 − 산 때 수수료 − 판 때 수수료 − 거래세 (원 미만 버림)"""
    try:
        f = float(fee_pct) / 100 if fee_pct is not None else 0.00015
    except Exception:
        f = 0.00015
    return (sell - buy) * q - math.floor(buy * q * f) - math.floor(sell * q * f) - math.floor(sell * q * SELL_TAX)


def cfg():
    c = {"capital": 3000000, "slots": 3, "stop_pct": 7, "target_pct": 20,
         "min_amount_eok": 20, "min_price": 1000, "universe_pages": 10, "gc_days": 3,
         "drawdown_pct": 20, "max_rebound_pct": 25, "vol_ratio": 1.5, "scan_hm": 1420,
         "app_url": "", "filters": ["earn", "debt", "disc", "value"],
         "max_debt": 200, "max_per": 30, "max_pbr": 5, "disc_days": 90}
    try:
        c.update(json.load(open(CONFIG, encoding="utf-8")))
    except Exception:
        pass
    return c


def now_kst():
    return datetime.now(KST)


# 한국거래소 휴장일 (주말 제외) — 앱(index.html KRX_HOL)과 같게 유지
KRX_HOL = {"20261225", "20261231", "20270101", "20270208", "20270209", "20270301", "20270505", "20270513",
           "20270816", "20270914", "20270915", "20270916", "20271004", "20271011", "20271227", "20271231"}


def is_krx_day(d=None):
    d = d or now_kst()
    return d.weekday() < 5 and d.strftime("%Y%m%d") not in KRX_HOL


def next_krx_label(d=None):
    """다음 거래일을 '월요일(12/21)'처럼 (내일이면 '내일')"""
    d = d or now_kst()
    n = d + timedelta(days=1)
    while not is_krx_day(n):
        n += timedelta(days=1)
    if (n.date() - d.date()).days == 1:
        return "내일"
    return f"{'월화수목금토일'[n.weekday()]}요일({n.month}/{n.day})"


def jload(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def jsave(path, obj):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(path + ".tmp", path)


# ─────────────── 데이터 ───────────────
def http_get(url, enc="utf-8", timeout=12, tries=3):
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read().decode(enc, errors="replace")
        except Exception as e:
            last = e
            time.sleep(1.0 * (i + 1))
    raise last


def get_candles(symbol, count=500):
    txt = http_get("https://fchart.stock.naver.com/sise.nhn?timeframe=day&requestType=0"
                   f"&count={count}&symbol={symbol}", enc="euc-kr")
    out = []
    for row in re.findall(r'<item data="(.*?)"\s*/>', txt):
        p = row.split("|")
        try:
            d, o, h, l, c, v = p[0], float(p[1]), float(p[2]), float(p[3]), float(p[4]), float(p[5])
        except (ValueError, IndexError):
            continue
        if c > 0:
            out.append({"d": d, "o": o or c, "h": h or c, "l": l or c, "c": c, "v": v})
    out.sort(key=lambda x: x["d"])
    return out


CAP = {}   # 종목코드 → 시가총액(억원)


def get_universe(pages):
    """시가총액 상위 종목 (네이버 모바일 증권 API). pages = 시장별 50종목 단위"""
    res, seen = [], set()
    want = pages * 50
    for mkt in ("KOSPI", "KOSDAQ"):
        got = 0
        for page in range(1, 20):
            try:
                j = json.loads(http_get(f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}?page={page}&pageSize=100"))
            except Exception as e:
                print("[목록 오류]", mkt, page, e)
                break
            stocks = j.get("stocks") or []
            if not stocks:
                break
            for x in stocks:
                code, name = x.get("itemCode", ""), (x.get("stockName") or "").strip()
                if x.get("stockEndType", "stock") != "stock" or not re.fullmatch(r"\d{6}", code):
                    continue
                if (x.get("tradeStopType") or {}).get("name", "TRADING") != "TRADING" or \
                        x.get("tradableStatus", "tradable") != "tradable":
                    continue
                if code in seen or excluded(name):
                    continue
                seen.add(code)
                CAP[code] = fnum(x.get("marketValue"))
                res.append((code, name, mkt))
                got += 1
            if got >= want:
                break
    return res


def excluded(name):
    n = name.upper()
    return any(w in n for w in ETF_WORDS) or bool(re.search(r"(우|우B|우C|\(전환\))$", name))


# ─────────────── 재무·공시 필터 ───────────────
BAD_WORDS = ("유상증자", "전환사채", "신주인수권부사채", "교환사채", "감자", "관리종목", "투자주의환기",
             "불성실공시", "횡령", "배임", "감사의견", "상장적격성", "회생", "파산", "상장폐지", "매매거래정지")
FILTER_NAMES = {"earn": "흑자(실적)", "debt": "부채비율", "disc": "악재 공시", "value": "PER·PBR"}


def fnum(v):
    try:
        v = str(v).replace(",", "").strip()
        return None if v in ("", "-", "N/A") else float(v)
    except ValueError:
        return None


def get_fin(code, period):
    """반환: (실적 확정 기간 키 목록[오름차순], {항목: {키: 값}})"""
    j = json.loads(http_get(f"https://m.stock.naver.com/api/stock/{code}/finance/{period}"))
    fi = j.get("financeInfo") or {}
    keys = sorted(t["key"] for t in fi.get("trTitleList", []) if t.get("isConsensus") != "Y")
    rows = {r["title"]: {k: fnum(v.get("value")) for k, v in r["columns"].items()} for r in fi.get("rowList", [])}
    return keys, rows


def get_disc(code, since="00000000", max_pages=1):
    out = []
    for page in range(1, max_pages + 1):
        try:
            d = json.loads(http_get(f"https://m.stock.naver.com/api/stock/{code}/disclosure?pageSize=100&page={page}"))
        except Exception:
            break
        if not d:
            break
        for x in d:
            out.append((x.get("datetime", "")[:10].replace("-", ""), x.get("title", "")))
        if out[-1][0] < since:
            break
    return out


def bad_disc(disc, end_day, days):
    start = (datetime.strptime(end_day, "%Y%m%d") - timedelta(days=days)).strftime("%Y%m%d")
    hits = []
    for d, t in disc:
        if start <= d <= end_day and any(w in t for w in BAD_WORDS) and "무상" not in t:
            hits.append(re.sub(r"^\S+\(주\)\s*", "", t))
    return hits


def judge(s, op, ni, debt, per, pbr, bad):
    """필터별 탈락 사유 목록"""
    f = set(s.get("filters", []))
    why = []
    if "earn" in f and (op is None or ni is None or op <= 0 or ni <= 0):
        why.append("적자 또는 실적 없음")
    if "debt" in f and debt is not None and debt > s["max_debt"]:
        why.append(f"부채비율 {debt:.0f}%")
    if "value" in f:
        if per is None or per <= 0 or per > s["max_per"]:
            why.append("PER 높음" if per and per > 0 else "PER 계산 불가(적자)")
        if pbr is not None and pbr > s["max_pbr"]:
            why.append(f"PBR {pbr:.1f}배")
    if "disc" in f and bad:
        why.append("악재 공시: " + bad[0][:30])
    return why


def fund_live(code, price, s):
    keys, rows = get_fin(code, "quarter")
    last = keys[-4:]
    def tsum(t):
        vals = [rows.get(t, {}).get(k) for k in last]
        return sum(vals) if last and None not in vals else None
    op, ni, eps4 = tsum("영업이익"), tsum("당기순이익"), tsum("EPS")
    debt = rows.get("부채비율", {}).get(keys[-1]) if keys else None
    bps = rows.get("BPS", {}).get(keys[-1]) if keys else None
    per = price / eps4 if eps4 and eps4 > 0 else None
    pbr = price / bps if bps and bps > 0 else None
    today = now_kst().strftime("%Y%m%d")
    bad = bad_disc(get_disc(code), today, s["disc_days"])
    info = {"per": round(per, 1) if per else None, "pbr": round(pbr, 2) if pbr else None,
            "debt": round(debt) if debt is not None else None, "op4q": op, "bad": bad[:2]}
    return judge(s, op, ni, debt, per, pbr, bad), info


def fund_hist(ann, disc, day, price, s):
    keys, rows = ann
    y, m = int(day[:4]), int(day[4:6])
    fy = f"{y - 1 if m >= 4 else y - 2}12"
    ks = [k for k in keys if k <= fy]
    if not ks:
        return judge(s, None, None, None, None, None, [])
    k = ks[-1]
    g = lambda t: rows.get(t, {}).get(k)
    eps, bps = g("EPS"), g("BPS")
    per = price / eps if eps and eps > 0 else None
    pbr = price / bps if bps and bps > 0 else None
    return judge(s, g("영업이익"), g("당기순이익"), g("부채비율"), per, pbr, bad_disc(disc, day, s["disc_days"]))


# ─────────────── 지표 ───────────────
class Ind:
    """일봉 배열 + 이동평균 미리 계산"""
    def __init__(self, cs):
        self.cs = cs
        self.d = [x["d"] for x in cs]
        self.o = [x["o"] for x in cs]
        self.c = [x["c"] for x in cs]
        self.h = [x["h"] for x in cs]
        self.l = [x["l"] for x in cs]
        self.v = [x["v"] for x in cs]
        self.ma5, self.ma20, self.ma60 = self._ma(5), self._ma(20), self._ma(60)
        self.vma20 = self._ma(20, self.v, shift=1)
        amt = [c * v for c, v in zip(self.c, self.v)]
        self.amt20 = self._ma(20, amt)
        self.pos = {d: i for i, d in enumerate(self.d)}

    def _ma(self, n, arr=None, shift=0):
        arr = self.c if arr is None else arr
        out = [None] * len(arr)
        s = 0.0
        for i, x in enumerate(arr):
            s += x
            if i >= n:
                s -= arr[i - n]
            if i >= n - 1:
                out[i] = s / n
        if shift:
            out = [None] * shift + out[:-shift]
        return out

    def dead(self, i):
        a, b, c = self.ma5[i], self.ma20[i], self.ma60[i]
        return None not in (a, b, c) and a < c and b < c


def light_of(ind, i):
    """시장 신호등: green / yellow / red (리치맘: 이평선이 꺾여 내려갈 땐 쉰다)"""
    if ind is None or i is None or i < 60:
        return "yellow"
    c, m5, m20, m60 = ind.c[i], ind.ma5[i], ind.ma20[i], ind.ma60[i]
    if c > m20 and m5 > m20:
        return "green"
    if c < m60 and m5 < m20:
        return "red"
    return "yellow"


def signal(ind, i, s):
    if i < 125:
        return None, None
    c, m5, m20, m60 = ind.c[i], ind.ma5[i], ind.ma20[i], ind.ma60[i]
    if None in (m5, m20, m60) or c < s["min_price"]:
        return None, None
    amount = (ind.amt20[i] or 0) / 1e8
    if amount < s["min_amount_eok"]:
        return None, None
    gc = None
    for k in range(s["gc_days"] + 1):
        j = i - k
        if ind.ma5[j - 1] is None or ind.ma60[j - 1] is None:
            break
        if ind.ma5[j] > ind.ma60[j] and ind.ma5[j - 1] <= ind.ma60[j - 1]:
            gc = k
            break
    if gc is None:
        return None, None
    hi120 = max(ind.h[i - 119:i + 1])
    lo60 = min(ind.l[i - 59:i + 1])
    drop = (c / hi120 - 1) * 100
    rebound = (c / lo60 - 1) * 100
    if drop > -s["drawdown_pct"] or rebound > s["max_rebound_pct"]:
        return None, None
    aligned = m5 > m20 > m60
    if not aligned and not m5 > m20:
        return None, None
    vr = ind.v[i] / ind.vma20[i] if ind.vma20[i] else 0
    m20_up = ind.ma20[i - 5] is not None and m20 > ind.ma20[i - 5]
    score = (40 if aligned else 20) + min(20, max(0, -drop - s["drawdown_pct"])) \
        + (20 if vr >= s["vol_ratio"] else 10 * min(1, vr / s["vol_ratio"])) \
        + (10 if m20_up else 0) + (10 if gc <= 1 else 5)
    return ("strong" if aligned else "watch"), {
        "price": c, "drop": round(drop, 1), "rebound": round(rebound, 1), "vr": round(vr, 2),
        "amount": round(amount), "gc": gc, "score": round(score),
        "ma5": round(m5), "ma20": round(m20), "ma60": round(m60), "upside": round((hi120 / c - 1) * 100, 1),
    }


# ─────────────── 알림 (ntfy) ───────────────
# 2026-12-29 사용자: 스윙·단타 알림 없애기 → '적립 모드'에서는 적립·앱 점검 알림만 보냄 (데이터 계산은 그대로)
PUSH_ALLOW_DCA = ("📅", "🌱", "⚠️ 앱 점검", "✅ 딱알림")


def push(title, msg, priority=4, tags=None):
    if cfg().get("alert_mode") == "dca" and not str(title).startswith(PUSH_ALLOW_DCA):
        print(f"[알림 끔 · 적립 모드] {title} | {msg[:80]}")
        return
    topic = (os.environ.get("NTFY_TOPIC", "") or cfg().get("ntfy_topic", "")).strip()
    print(f"[PUSH] {title} | {msg}")
    if not topic:
        return
    body = {"topic": topic, "title": title, "message": msg, "priority": priority, "tags": tags or []}
    url = cfg().get("app_url")
    if url:
        body["click"] = url
    try:
        req = urllib.request.Request("https://ntfy.sh/", data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:
        print("[PUSH 실패]", e)


def won(x):
    return f"{int(round(x)):,}원"


# ─────────────── 실시간 틱 ───────────────
def exit_rule_txt(s, start=None):
    tr, ts = s.get("trail"), s.get("tstop")
    parts = []
    if s.get("target_pct"):
        parts.append(f"목표 +{s['target_pct']}%")
    if tr:
        parts.append(f"+{tr[0]}%" + (f"({won(start)})" if start else "") + f" 넘으면 고점 −{tr[1]}% 추적 매도")
    if ts:
        parts.append(f"{ts[0]}거래일 안에 +{ts[1]}% 못 가면 정리")
    return " · ".join(parts)


def trail_raise(p, high, s, key="entry"):
    """추적 손절선 갱신. 처음 발동하면 안내 문구 반환"""
    tr = s.get("trail")
    if not tr or high < p[key] * (1 + tr[0] / 100):
        return None
    new = round(high * (1 - tr[1] / 100))
    if new <= p["stop"]:
        return None
    first = not p.get("trail_on")
    old = p["stop"]
    p["stop"], p["trail_on"] = new, True
    if first:
        return f"+{tr[0]}% 돌파! 카카오 손절가를 {new:,}원으로 올리세요 (이제부터 고점 −{tr[1]}% 추적)"
    if new >= old * 1.03:
        return f"고점 갱신 → 카카오 손절가를 {new:,}원으로 올리세요"
    return None


def swing_ctx(code):
    """매수 신호 시점의 참고 요소 (기록용 — 나중에 성적 비교): 업종 내 순위, 외국인·기관 5일, 최근 뉴스"""
    ctx = {}
    try:
        j = json.loads(http_get(f"https://m.stock.naver.com/api/stock/{code}/integration"))
        dt = j.get("dealTrendInfos") or []
        ctx["frg5"] = sum(fnum(str(x.get("foreignerPureBuyQuant", "0")).replace("+", "")) or 0 for x in dt[:5])
        ctx["org5"] = sum(fnum(str(x.get("organPureBuyQuant", "0")).replace("+", "")) or 0 for x in dt[:5])
        peers = [p.get("itemCode") for p in (j.get("industryCompareInfo") or []) if p.get("itemCode")]
        group = list(dict.fromkeys(peers + [code]))
        caps = sorted([(CAP.get(c) or 0, c) for c in group], reverse=True)
        if CAP.get(code):
            ctx["ind_rank"] = [c for _, c in caps].index(code) + 1
            ctx["ind_n"] = len(group)
    except Exception as e:
        print("[스윙 참고요소 오류]", code, e)
    try:
        lim = (now_kst() - timedelta(days=3)).strftime("%Y%m%d")
        j = jget(f"https://m.stock.naver.com/api/news/stock/{code}?pageSize=8")
        items = [it for grp in j for it in grp.get("items", [])[:1] if (it.get("datetime") or "")[:8] >= lim]
        ctx["news3"] = len(items)
        if items:
            ctx["news_t"] = (items[0].get("titleFull") or items[0].get("title") or "")[:60]
    except Exception:
        pass
    return ctx


def tick(force_scan=False, preview=False):
    s = cfg()
    now = now_kst()
    today = now.strftime("%Y%m%d")
    hm = now.hour * 100 + now.minute
    path = os.path.join(DOCS_DATA, "state.json")
    st = jload(path, {})
    st.setdefault("positions", [])
    st.setdefault("history", [])
    st.setdefault("alerts", [])
    st.setdefault("realized", 0)
    st.setdefault("picks", [])
    st.setdefault("watch", [])
    st.setdefault("flags", {})

    def alert(kind, text):
        st["alerts"].insert(0, {"t": now.strftime("%m-%d %H:%M"), "k": kind, "m": text})
        st["alerts"] = st["alerts"][:60]

    # 시장 상태 (개장일 판별 겸용)
    market = {}
    idx = {}
    for sym, key in (("KOSPI", "kospi"), ("KOSDAQ", "kosdaq")):
        try:
            ind = Ind(get_candles(sym, 130))
            i = len(ind.c) - 1
            idx[key] = ind
            market[key] = {"light": light_of(ind, i), "close": ind.c[i],
                           "chg": round((ind.c[i] / ind.c[i - 1] - 1) * 100, 2), "date": ind.d[i]}
        except Exception as e:
            market[key] = {"light": "yellow", "error": str(e)}
    if all("error" in m for m in market.values()) and now.weekday() < 5:
        health_alert("market", "지수 시세를 받지 못했습니다 (네이버 데이터 오류 가능)")
    trading_day = any(m.get("date") == today for m in market.values())
    st["market"] = market
    st["trading_day"] = trading_day
    in_session = trading_day and 900 <= hm <= 1540

    # 보유 감시
    if in_session or force_scan:
        keep = []
        for p in st["positions"]:
            try:
                ind = Ind(get_candles(p["code"], 130))
            except Exception as e:
                p["status"], p["level"] = f"시세 오류 {e}", "warn"
                keep.append(p)
                continue
            i = len(ind.c) - 1
            price = ind.c[i]
            if "ctx" not in p:
                p["ctx"] = swing_ctx(p["code"])
            same_day = ind.d[i] == p["date"]
            lo = price if same_day else ind.l[i]
            hi = price if same_day else ind.h[i]
            # 어제까지의 최고가로 추적 손절선 갱신 (오늘 고가/저가 순서는 알 수 없으므로)
            prev_hi = max([p.get("high", p["entry"])] + [ind.h[k] for k in range(len(ind.d)) if p["date"] < ind.d[k] < ind.d[i]])
            raise_msg = trail_raise(p, prev_hi, s)
            if raise_msg:
                push(f"🟢 손절선 올리기: {p['name']}", raise_msg, 4, ["arrow_up"])
                alert("info", f"🟢 {p['name']} — {raise_msg}")
            held_days = sum(1 for d in ind.d if d > p["date"])
            p["held"] = held_days
            p.update(price=price, pct=round((price / p["entry"] - 1) * 100, 2),
                     ma5=round(ind.ma5[i]), ma20=round(ind.ma20[i]), ma60=round(ind.ma60[i]))
            reason, exit_p = None, None
            ts = s.get("tstop")
            if lo <= p["stop"]:
                exit_p = min(p["stop"], price) if same_day else min(p["stop"], ind.o[i])
                reason = "추적 익절" if exit_p > p["entry"] else "손절"
            elif s.get("target_pct") and hi >= p["entry"] * (1 + s["target_pct"] / 100):
                reason, exit_p = "익절", p["entry"] * (1 + s["target_pct"] / 100)
            elif hm >= 1510 and ind.dead(i):
                reason, exit_p = "데드크로스", price
            elif hm >= 1510 and ts and held_days >= ts[0] and price < p["entry"] * (1 + ts[1] / 100):
                reason, exit_p = "시간 정리", price
            p["high"] = max(prev_hi, hi)
            if reason:
                pnl = (exit_p - p["entry"]) * p["qty"] - exit_p * p["qty"] * COST
                ret = (exit_p / p["entry"] - 1 - COST) * 100
                st["realized"] += round(pnl)
                st["history"].insert(0, {**{k: p[k] for k in ("code", "name", "entry", "qty", "date")}, "ctx": p.get("ctx", {}),
                                         "exit": round(exit_p), "out": today, "reason": reason,
                                         "ret": round(ret, 2), "pnl": round(pnl)})
                emoji = {"손절": "🔴", "익절": "🟢", "추적 익절": "🟢", "데드크로스": "🟠", "시간 정리": "⏱"}[reason]
                title = f"{emoji} {reason} 매도: {p['name']}"
                msg = f"{won(exit_p)} 부근 · 수익률 {ret:+.1f}% · 전량 매도하세요"
                if reason == "시간 정리":
                    msg += f" ({ts[0]}거래일 동안 +{ts[1]}%를 못 넘어 돈을 풀어줍니다)"
                push(title, msg, 5, ["warning"] if reason == "손절" else ["moneybag"])
                alert("sell", f"{title} — {msg}")
                continue
            level, status = "ok", "보유 유지"
            if ind.ma5[i] < ind.ma20[i]:
                level, status = "warn", "주의: 5일선 < 20일선"
            p["status"], p["level"] = status, level
            keep.append(p)
        st["positions"] = keep

    # 하루 1번 스캔 + 매수 추천
    if force_scan or (trading_day and hm >= s["scan_hm"] and st["flags"].get("scan") != today):
        st["flags"]["scan"] = today
        picks, watch, rejected = scan(s)
        if SCAN_N.get("n", 1) == 0:
            health_alert("universe", "종목 목록을 받지 못해 오늘 스캔이 비었습니다 (네이버 데이터 주소 변경 가능)")
        st["picks"], st["watch"], st["rejected"] = picks, watch, rejected
        st["last_scan"] = now.strftime("%Y-%m-%d %H:%M")
        for c in picks:
            c["grade"] = "매수 신호"
        for c in watch:
            c["grade"] = "관심 (정배열 대기)"
        try:
            st["reports"] = reports_for(picks[:12] + watch[:8], s)
        except Exception as e:
            print("[리포트 오류]", e)
        lights = [market.get("kospi", {}).get("light"), market.get("kosdaq", {}).get("light")]
        b60, bmin = SCAN_N.get("b60"), s.get("breadth60_min", 40)
        st["breadth60"] = b60
        bmax = s.get("breadth60_max", 101)
        hot = b60 is not None and b60 >= bmax      # 2026-12-11 채택: 60일선 위 종목 70%↑ 과열장은 스윙 매수 쉼 (6년 +60%→+110%, 최근 낙폭 −8.6→−6.8%)
        weak = b60 is not None and b60 < bmin
        held = {p["code"] for p in st["positions"]}
        sold_today = {h["code"] for h in st["history"] if h["out"] == today}
        free = s["slots"] - len(st["positions"])
        equity = s["capital"] + st["realized"]
        per = equity / s["slots"]
        added = []
        br = s.get("brake")
        paused = False
        if br:
            streak = 0
            for h in st["history"]:
                if h["reason"] == "손절":
                    streak += 1
                else:
                    break
            if streak >= br[0]:
                pu = st["flags"].get("pause_until")
                if not pu:
                    d0 = datetime.strptime(st["history"][0]["out"], "%Y%m%d")
                    pu = (d0 + timedelta(days=int(br[1] * 7 / 5) + 1)).strftime("%Y%m%d")
                    st["flags"]["pause_until"] = pu
                    push("⏸ 연속 손절 브레이크", f"{streak}번 연속 손절 → {pu[4:6]}/{pu[6:]}까지 새 매수를 쉽니다 (검증 결과 반영)", 4, ["pause_button"])
                paused = today <= pu
            else:
                st["flags"].pop("pause_until", None)
        st["paused"] = paused
        swoff = bool(s.get("swing_off"))   # 2026-12-17 사용자: 당분간 스윙 새 매수 중지(단타만). 보유 종목 매도 알림은 계속
        if hot and picks and not preview and not paused and not swoff and st["flags"].get("hot") != today:
            st["flags"]["hot"] = today
            alert("info", f"⏸ 시장 과열: 60일선 위 종목 {b60:.0f}% (기준 {bmax}% 미만) — 오늘 매수 신호 {len(picks)}개는 쉬어 갑니다")
            push("⏸ 오늘은 매수 쉬기 (과열)", f"60일선 위 종목이 {b60:.0f}%로 시장이 너무 뜨거워요. 이럴 때 산 종목은 과거 성적이 나빴어요. 매수 신호 {len(picks)}개는 건너뜁니다.", 3, ["pause_button"])
        if weak and picks and not preview and not paused and not swoff:
            alert("info", f"⏸ 시장 폭 약함: 60일선 위 종목 {b60:.0f}% (기준 {bmin}%) — 오늘 매수 신호 {len(picks)}개는 쉬어 갑니다")
            push("⏸ 오늘은 매수 쉬기", f"60일선 위 종목이 {b60:.0f}%뿐이라(기준 {bmin}%) 대부분 종목이 약한 장이에요. 매수 신호 {len(picks)}개는 건너뜁니다.", 3, ["pause_button"])
        # 2026-12-11 채택(공격형): 매수 신호를 먼저 채우고, 빈 칸이 남으면 관심 종목(정배열 직전)도 매수 — 두 기간 모두 수익↑
        cand = picks + ([dict(w, _w=1) for w in watch] if s.get("watch_buy") else [])
        for c in ([] if (preview or paused or weak or hot) else cand):
            if free <= 0:
                break
            mkt_light = market.get(c["market"].lower(), {}).get("light", "yellow")
            if mkt_light == "red" or c["code"] in held or c["code"] in sold_today:
                continue
            qty = int(per // c["price"])
            if qty < 1:
                continue
            pos = {"code": c["code"], "name": c["name"], "market": c["market"], "entry": c["price"],
                   "qty": qty, "date": today, "stop": round(c["price"] * (1 - s["stop_pct"] / 100)),
                   "target": round(c["price"] * (1 + (s["target_pct"] or (s.get("trail") or [20])[0]) / 100)), "price": c["price"],
                   "pct": 0.0, "high": c["price"], "status": "신규 매수", "level": "new", "score": c["score"],
                   "ctx": swing_ctx(c["code"])}
            st["positions"].append(pos)
            held.add(c["code"])
            free -= 1
            added.append(pos)
            title = f"{'🟡 관심 매수' if c.get('_w') else '🔵 매수 추천'}: {c['name']}"
            msg = f"{won(c['price'])} 근처 · 투자금의 1/{s['slots']} · 손절 {won(pos['stop'])}(−{s['stop_pct']}%) · " + exit_rule_txt(s, pos["target"])
            if not swoff:
                push(title, msg, 5, ["chart_with_upwards_trend"])   # 스윙 쉬는 중이면 매수 알림만 끔 (스윙 탭 기록은 그대로)
            alert("buy", f"{title} — {msg}")
        if not added and not preview:
            why = "시장 신호등 빨강 — 쉬어갑니다" if "red" in lights and picks else \
                  (f"빈 자리 없음 ({s['slots']}종목 보유 중)" if free <= 0 else "조건 맞는 종목 없음")
            alert("info", f"오늘 매수 추천 없음 · {why}")

    # 내 계좌: 수신함 처리 + 보유 감시 (우량주 매도 판단은 하루 1번) — 장 마감 뒤 16:00까지 종가 반영
    if trading_day and 900 <= hm <= 1600:
        try:
            full = st["flags"].get("myfull") != today and hm >= 1040
            if full:
                st["flags"]["myfull"] = today
            my_run(full=full, hm=hm)
        except Exception as e:
            print("[내 계좌 오류]", e)

    # 장기투자: 거래일 10시 이후 하루 1번 (매달 첫 실행 때 적립)
    if trading_day and hm >= 1000 and not force_scan:
        try:
            long_tick()
        except Exception as e:
            print("[장기 오류]", e)
        if st["flags"].get("quality") != today and hm >= 1030:
            st["flags"]["quality"] = today
            try:
                quality_run()
            except Exception as e:
                print("[우량주 오류]", e)

    # 장 마감 시장 브리핑 (15:45 이후 1회)
    if trading_day and hm >= 1545 and st["flags"].get("closebrief") != today:
        st["flags"]["closebrief"] = today
        jsave(path, st)
        try:
            market_brief("close")
        except Exception as e:
            print("[마감 브리핑 오류]", e)

    # 장 마감 요약 1회
    if trading_day and hm >= 1535 and st["flags"].get("close") != today:
        st["flags"]["close"] = today
        if st["positions"]:
            lines = [f"{p['name']} {p.get('pct', 0):+.1f}% (손절선 {p['stop']:,})" for p in st["positions"]]
            push("📋 오늘 마감 요약", " · ".join(lines) + f" | 누적 실현 {st['realized']:+,}원", 3, ["clipboard"])

    st["settings"] = {k: s.get(k) for k in ("capital", "slots", "stop_pct", "target_pct", "filters", "trail", "tstop",
                                             "max_debt", "max_per", "max_pbr", "disc_days", "breadth60_min", "breadth60_max", "swing_off", "alert_mode")}
    st["updated"] = now.strftime("%Y-%m-%d %H:%M")
    jsave(path, st)
    print("[완료]", st["updated"], "보유", len(st["positions"]), "추천", len(st["picks"]))


SCAN_N = {}


def scan(s):
    uni = get_universe(s["universe_pages"])
    SCAN_N["n"] = len(uni)
    print(f"[스캔] {len(uni)}종목")
    picks, watch = [], []

    def work(u):
        code, name, mkt = u
        try:
            ind = Ind(get_candles(code, 200))
        except Exception:
            return None
        if len(ind.c) < 130:
            return None
        i = len(ind.c) - 1
        above = ind.c[i] > ind.ma60[i]
        g, d = signal(ind, i, s)
        return (g, {"code": code, "name": name, "market": mkt, **d}, above) if g else (None, None, above)

    a60 = n60 = 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        for r in ex.map(work, uni):
            if not r:
                continue
            n60 += 1
            a60 += 1 if r[2] else 0
            if r[0]:
                (picks if r[0] == "strong" else watch).append(r[1])
    SCAN_N["b60"] = round(a60 / n60 * 100, 1) if n60 else None
    print(f"[시장 폭] 60일선 위 종목 {SCAN_N['b60']}%")
    picks.sort(key=lambda x: -x["score"])
    watch.sort(key=lambda x: -x["score"])
    picks, watch = picks[:30], watch[:20]
    rejected = []
    if s.get("filters"):
        def fcheck(c):
            try:
                why, info = fund_live(c["code"], c["price"], s)
            except Exception as e:
                why, info = ["재무 정보 조회 실패"], {}
            c.update(info)
            return c, why
        with ThreadPoolExecutor(max_workers=6) as ex:
            res_p = list(ex.map(fcheck, picks))
            res_w = list(ex.map(fcheck, watch))
        picks = [c for c, w in res_p if not w]
        watch = [c for c, w in res_w if not w]
        rejected = [{"code": c["code"], "name": c["name"], "price": c["price"], "why": w, "kind": k}
                    for k, lst in (("매수신호", res_p), ("관심", res_w)) for c, w in lst if w]
        print(f"[재무 필터] 통과 {len(picks)}+{len(watch)}, 탈락 {len(rejected)}")
    return picks[:15], watch[:15], rejected[:30]


# ─────────────── 확률 순위 연구 ───────────────
def rank_study(data, strong, watch, days, s, okf, B60, runp):
    """후보(매수 신호+관심)를 '과거 비슷한 신호의 평균 결과(EV)'로 순위 → 기존 순위(신호 우선·점수)와 비교. 앞 기간 학습→뒤 기간 검증, 반대도"""
    order = {c: k for k, c in enumerate(data)}

    def feats(code, i, typ):
        ind = data[code][1]
        c = ind.c[i]
        drop = (c / max(ind.h[i - 119:i + 1]) - 1) * 100
        reb = (c / min(ind.l[i - 59:i + 1]) - 1) * 100
        vr = ind.v[i] / ind.vma20[i] if ind.vma20[i] else 0
        b = B60.get(ind.d[i], 0.5) * 100
        rk = order.get(code, 9999)
        return {"type": typ, "drop": "-40↓" if drop <= -40 else "-30~-40" if drop <= -30 else "-20~-30",
                "reb": "0~10" if reb < 10 else "10~18" if reb < 18 else "18↑",
                "vr": "<1" if vr < 1 else "1~1.5" if vr < 1.5 else "1.5~3" if vr < 3 else "3↑",
                "mkt": "40~50" if b < 50 else "50~60" if b < 60 else "60~70" if b < 70 else "70↑",
                "size": "대형" if rk < 300 else "중형" if rk < 800 else "소형",
                "m20": "상승" if ind.ma20[i - 5] and ind.ma20[i] > ind.ma20[i - 5] else "하락"}

    def sim(code, i):
        ind = data[code][1]
        e = ind.c[i]
        for k in range(i + 1, min(len(ind.c), i + 121)):
            o, h, l, c = ind.o[k], ind.h[k], ind.l[k], ind.c[k]
            if o <= e * 0.95:
                return o / e - 1
            if l <= e * 0.95:
                return -0.05
            if h >= e * 1.2:
                return max(o / e - 1, 0.2)
            if ind.dead(k):
                return c / e - 1
        return None
    rows = []
    for typ, src in (("매수신호", strong), ("관심", watch)):
        for day, lst in src.items():
            for sc, code, i in lst:
                r = sim(code, i)
                if r is not None:
                    rows.append({"d": day, "code": code, "i": i, "sc": sc, "typ": typ, "f": feats(code, i, typ), "r": r})
    print(f"[순위] 후보 {len(rows)}건")
    mid = days[len(days) // 2]

    def train(rs):
        base = sum(x["r"] for x in rs) / len(rs)
        M = {}
        for x in rs:
            for k, v in x["f"].items():
                a = M.setdefault((k, v), [0, 0.0])
                a[0] += 1
                a[1] += x["r"]
        return base, {kv: (n, t / n) for kv, (n, t) in M.items()}

    def ev(model, f):
        base, M = model
        e = base
        for kv in f.items():
            if kv in M:
                n, m = M[kv]
                e += (m - base) * n / (n + 80)
        return e
    out = []
    for lab, tr, te in (("앞 학습→뒤 검증", lambda d: d < mid, lambda d: d >= mid), ("뒤 학습→앞 검증", lambda d: d >= mid, lambda d: d < mid)):
        model = train([x for x in rows if tr(x["d"])])
        tdays = [d for d in days if te(d)]
        base_, M = model
        print(f"[순위] {lab} 학습 평균 {base_*100:.2f}% · 요소별:", {f"{k}={v}": f"{m*100:+.1f}%({n})" for (k, v), (n, m) in sorted(M.items())})
        cur, evo, evp = {}, {}, {}
        for x in rows:
            if not te(x["d"]):
                continue
            e = ev(model, x["f"])
            cur.setdefault(x["d"], []).append((x["sc"] + (1000 if x["typ"] == "매수신호" else 0), x["code"], x["i"]))
            evo.setdefault(x["d"], []).append((e, x["code"], x["i"]))
            if e > base_:
                evp.setdefault(x["d"], []).append((e, x["code"], x["i"]))
        for vlab, sg in (("현재 순위(신호 우선·점수)", cur), ("확률 순위(EV 높은 순)", evo), ("확률 순위 + 평균 이상만", evp)):
            a = runp(data, sg, tdays, s, s["stop_pct"], s["target_pct"], ok=okf)
            print(f"[순위] {lab} · {vlab:<22} 전체 {a['total']:>6}% 낙폭 {a['mdd']:>6}% 거래 {a['n']:>3} 승률 {a['win']:>5}% 평균 {a['avg']:>5}% {a['yearly']}")
            out.append({"split": lab, "rule": vlab, **{k: a[k] for k in ("total", "mdd", "n", "win", "avg", "yearly")}})
    model = train(rows)
    jsave(os.path.join(DOCS_DATA, "rankmodel.json"), {"updated": now_kst().strftime("%Y-%m-%d %H:%M"), "n": len(rows), "base": model[0],
          "levels": {f"{k}|{v}": [n, m] for (k, v), (n, m) in model[1].items()}, "test": out})


# ─────────────── 백테스트 ───────────────
def backtest():
    s = cfg()
    if os.environ.get("BT_PAGES"):
        s["universe_pages"] = int(os.environ["BT_PAGES"])
    t0 = time.time()
    uni = get_universe(s["universe_pages"])
    print(f"[백테스트] {len(uni)}종목 시세 수집")
    data = {}

    def load(u):
        try:
            cs = get_candles(u[0], int(os.environ.get("BT_COUNT", "560")))
            return u, (Ind(cs) if len(cs) >= 200 else None)
        except Exception:
            return u, None

    with ThreadPoolExecutor(max_workers=8) as ex:
        for u, ind in ex.map(load, uni):
            if ind:
                data[u[0]] = (u, ind)
    idx = {}
    for sym, mkt in (("KOSPI", "KOSPI"), ("KOSDAQ", "KOSDAQ")):
        try:
            idx[mkt] = Ind(get_candles(sym, int(os.environ.get("BT_COUNT", "560")) + 40))
        except Exception:
            idx[mkt] = None

    # 날짜별 신호 (청산 규칙과 무관하므로 한 번만 계산)
    sig_by_day = {}
    for code, (u, ind) in data.items():
        ix = idx.get(u[2])
        for i in range(125, len(ind.c) - 1):
            g, d = signal(ind, i, s)
            if g != "strong":
                continue
            day = ind.d[i]
            li = ix.pos.get(day) if ix else None
            lt = light_of(ix, li)
            if lt == "red" or (os.environ.get("BT_STRICT") and lt != "green"):
                continue
            sig_by_day.setdefault(day, []).append((d["score"], code, i))
    ref = idx.get("KOSPI")
    if not data:
        raise RuntimeError("시세 데이터를 받지 못했습니다")
    if ref and len(ref.d) > 200:
        first = sorted(ind.d[125] for _, ind in data.values() if len(ind.d) > 125)[len(data) // 2]
        days = [d for d in ref.d if d >= first]
    else:
        days = sorted({d for _, ind in data.values() for d in ind.d[125:]})
    print(f"[백테스트] 신호 {sum(len(v) for v in sig_by_day.values())}개, {len(days)}거래일")
    ALT = {}
    if os.environ.get("ALTSIG"):
        ALT = {"R15": {}, "R10": {}, "BRK": {}, "PB": {}, "W": {}, "W2": {}}
        for code, (u, ind) in data.items():
            ix = idx.get(u[2])
            for i in range(250, len(ind.c) - 1):
                day = ind.d[i]
                li = ix.pos.get(day) if ix else None
                if light_of(ix, li) == "red":
                    continue
                gw, dw = signal(ind, i, s)
                if gw == "watch":
                    ALT["W"].setdefault(day, []).append((dw["score"], code, i))
                    if ind.ma20[i] > ind.ma20[i - 5]:
                        ALT["W2"].setdefault(day, []).append((dw["score"], code, i))
                for key, dd in (("R15", 15), ("R10", 10)):
                    g, d = signal(ind, i, {**s, "drawdown_pct": dd})
                    if g == "strong":
                        ALT[key].setdefault(day, []).append((d["score"], code, i))
                c, m5, m20, m60 = ind.c[i], ind.ma5[i], ind.ma20[i], ind.ma60[i]
                if None in (m5, m20, m60) or c < s["min_price"] or (ind.amt20[i] or 0) / 1e8 < s["min_amount_eok"]:
                    continue
                al = m5 > m20 > m60
                vr = ind.v[i] / ind.vma20[i] if ind.vma20[i] else 0
                if al and c > max(ind.h[i - 250:i]) and vr >= 1.5:
                    ALT["BRK"].setdefault(day, []).append((50 + min(30, vr * 5), code, i))
                if al and ind.l[i] <= m20 * 1.01 and c > m20 and c > ind.c[i - 1] and ind.ma20[i - 5] and m20 > ind.ma20[i - 5] \
                        and max(ind.h[i - 20:i]) >= c * 1.05:
                    ALT["PB"].setdefault(day, []).append((40 + min(30, vr * 10), code, i))
        print("[대안 신호]", {k: sum(len(v) for v in d.values()) for k, d in ALT.items()})

    # 재무·공시 필터 (당시 기준 데이터로 판정)
    sig_codes = sorted({c for v in list(sig_by_day.values()) + [x for d in ALT.values() for x in d.values()] for _, c, _ in v})
    first_day = days[0] if days else "00000000"
    since = (datetime.strptime(first_day, "%Y%m%d") - timedelta(days=s["disc_days"] + 5)).strftime("%Y%m%d")
    fund = {}

    def fload(code):
        try:
            return code, get_fin(code, "annual"), get_disc(code, since, 8)
        except Exception:
            return code, None, []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for code, ann, disc in ex.map(fload, sig_codes):
            fund[code] = (ann, disc)
    print(f"[백테스트] 재무·공시 {len(fund)}종목 수집")
    reasons = {}
    for day, lst in [*sig_by_day.items(), *[kv for d in ALT.values() for kv in d.items()]]:
        for _, code, i in lst:
            ann, disc = fund.get(code, (None, []))
            price = data[code][1].c[i]
            reasons[(day, code)] = fund_hist(ann, disc, day, price, {**s, "filters": list(FILTER_NAMES)}) if ann else ["재무 정보 없음"]

    def filtered(fset, src=None):
        src = sig_by_day if src is None else src
        if not fset:
            return src
        tags = {"earn": "적자", "debt": "부채", "value": "PER", "disc": "악재"}
        want = [tags[f] for f in fset]
        out = {}
        for day, lst in src.items():
            keep = []
            for x in lst:
                why = reasons.get((day, x[1]), [])
                if any(w.startswith(t) or (t == "PER" and w.startswith("PBR")) or (t == "적자" and w == "재무 정보 없음") for w in why for t in want):
                    continue
                keep.append(x)
            if keep:
                out[day] = keep
        return out

    half = len(days) // 2
    variants = [("차트만 (재무 필터 없음)", []), ("+ 흑자 기업만", ["earn"]), ("+ 흑자 + 부채비율", ["earn", "debt"]),
                ("+ 흑자 + 부채 + 악재공시 제외", ["earn", "debt", "disc"]), ("+ 전부 (PER·PBR 포함)", ["earn", "debt", "disc", "value"]),
                ("악재공시 제외만", ["disc"])]
    fres = []
    for label, fset in variants:
        sg = filtered(fset)
        a = run_portfolio(data, sg, days, s, s["stop_pct"], s["target_pct"])
        h1 = run_portfolio(data, sg, days[:half], s, s["stop_pct"], s["target_pct"])
        h2 = run_portfolio(data, sg, days[half:], s, s["stop_pct"], s["target_pct"])
        a.update(label=label, fset=fset, h1=h1["total"], h2=h2["total"], signals=sum(len(v) for v in sg.values()))
        fres.append(a)
        print(f"[필터] {label:<26} 전체 {a['total']:>6}% 앞 {a['h1']:>6}% 뒤 {a['h2']:>6}% 낙폭 {a['mdd']:>6}% 거래 {a['n']:>3} 승률 {a['win']:>5}% 신호 {a['signals']}")
    if MODE == "longrun":
        for fl, fset in (("필터없음", []), ("현재필터", s.get("filters", []))):
            for br in (None, s.get("brake")):
                a = run_portfolio(data, filtered(fset), days, s, s["stop_pct"], s["target_pct"], brake=br)
                print(f"[6Y] {fl} 브레이크{'O' if br else 'X'} 총 {a['total']}% 연 {a['yearly'] and ''} 낙폭 {a['mdd']}% 거래 {a['n']} 승률 {a['win']}% 연도별 {a['yearly']}")
        return
    if MODE == "brakegrid":
        sg = filtered(s.get("filters", []))
        for br in (None, (2, 5), (3, 5), (3, 10), (4, 5), (4, 10), (5, 10)):
            a = run_portfolio(data, sg, days, s, s["stop_pct"], s["target_pct"], brake=br)
            h1 = run_portfolio(data, sg, days[:half], s, s["stop_pct"], s["target_pct"], brake=br)
            h2 = run_portfolio(data, sg, days[half:], s, s["stop_pct"], s["target_pct"], brake=br)
            lab = "브레이크 없음" if not br else f"{br[0]}연속 손절 → {br[1]}거래일 쉬기"
            print(f"[BRAKE] {lab:<22} 전체 {a['total']:>6}% 앞 {h1['total']:>6}% 뒤 {h2['total']:>6}% 낙폭 {a['mdd']:>6}% 거래 {a['n']}")
        return
    if MODE == "sysgrid":
        sg = filtered(s.get("filters", [])) if not os.environ.get("BT_NOFILTER") else sig_by_day
        # 시장 폭: 그날 유니버스 중 20일선·60일선 위 종목 비율
        br20, br60 = {}, {}
        for code, (u, ind) in data.items():
            for k in range(60, len(ind.c)):
                d = ind.d[k]
                br20.setdefault(d, [0, 0]); br60.setdefault(d, [0, 0])
                br20[d][0] += ind.c[k] > ind.ma20[k]; br20[d][1] += 1
                br60[d][0] += ind.c[k] > ind.ma60[k]; br60[d][1] += 1
        B20 = {d: a / b for d, (a, b) in br20.items() if b}
        B60 = {d: a / b for d, (a, b) in br60.items() if b}
        try:
            import factors
            INDS = factors.industries()
        except Exception as e:
            print("[업종 실패]", e)
            INDS = {}

        def atrp(code, i):
            ind_ = data[code][1]
            return sum(max(ind_.h[k], ind_.c[k - 1]) - min(ind_.l[k], ind_.c[k - 1]) for k in range(i - 19, i + 1)) / 20 / ind_.c[i]
        scores = {(d, c): sc for d, lst in sg.items() for sc, c, _ in lst}

        def mk(*fs):
            return lambda day, code, i, pos: all(f(day, code, i, pos) for f in fs)
        F = {
            "폭20≥40%": lambda d, c, i, p: B20.get(d, 1) >= 0.4,
            "폭20≥50%": lambda d, c, i, p: B20.get(d, 1) >= 0.5,
            "폭60≥40%": lambda d, c, i, p: B60.get(d, 1) >= 0.4,
            "폭60≥50%": lambda d, c, i, p: B60.get(d, 1) >= 0.5,
            "폭20 개선(5일 전보다↑)": lambda d, c, i, p: True,
            "업종당 1종목": lambda d, c, i, p: c not in INDS or all(INDS.get(x, (None,))[0] != INDS[c][0] for x in p),
            "변동성 ≤5%": lambda d, c, i, p: atrp(c, i) <= 0.05,
            "변동성 ≤4%": lambda d, c, i, p: atrp(c, i) <= 0.04,
            "점수 ≥80": lambda d, c, i, p: scores.get((d, c), 0) >= 80,
            "거래량 1.5배↑": lambda d, c, i, p: data[c][1].v[i] >= 1.5 * (data[c][1].vma20[i] or 1e18),
            "120일선 위": lambda d, c, i, p: i >= 120 and data[c][1].c[i] > sum(data[c][1].c[i - 119:i + 1]) / 120,
        }
        dl = sorted(B20)
        prevb = {dl[k]: B20[dl[k - 5]] for k in range(5, len(dl))}
        F["폭20 개선(5일 전보다↑)"] = lambda d, c, i, p: B20.get(d, 0) > prevb.get(d, 1)
        prev60 = {dl[k]: B60.get(dl[k - 5], 0) for k in range(5, len(dl))}
        F["폭60 40~70%"] = lambda d, c, i, p: 0.4 <= B60.get(d, 1) < 0.7
        F["폭60≥40% + 과열(≥70%·상승) 제외"] = lambda d, c, i, p: B60.get(d, 1) >= 0.4 and not (B60.get(d, 0) >= 0.7 and B60.get(d, 0) - prev60.get(d, 1) >= 0.03)
        F["폭60≥40% + 과열(≥75%) 제외"] = lambda d, c, i, p: 0.4 <= B60.get(d, 1) < 0.75
        V = [("현재 규칙", {})] + [(k, {"ok": f}) for k, f in F.items()] + [("변동성 맞춤 비중", {"vol_size": True})]
        V += [("폭60≥40% + 업종당 1종목", {"ok": mk(F["폭60≥40%"], F["업종당 1종목"])}),
              ("폭20≥40% + 변동성 ≤5%", {"ok": mk(F["폭20≥40%"], F["변동성 ≤5%"])}),
              ("업종당 1종목 + 변동성 ≤5%", {"ok": mk(F["업종당 1종목"], F["변동성 ≤5%"])}),
              ("폭60≥40% + 업종당 1 + 변동성 ≤5%", {"ok": mk(F["폭60≥40%"], F["업종당 1종목"], F["변동성 ≤5%"])})]
        if ALT:
            fs = [] if os.environ.get("BT_NOFILTER") else s.get("filters", [])
            base = filtered(fs)
            A = {k: filtered(fs, v) for k, v in ALT.items()}

            def union(*ds, boost=None):
                out = {}
                for n, d in enumerate(ds):
                    for day, lst in d.items():
                        have = {c for _, c, _ in out.get(day, [])}
                        out.setdefault(day, []).extend((sc + (1000 if n == 0 else 0), c, i) for sc, c, i in lst if c not in have)
                return out
            if os.environ.get("ALTSIG") == "rank":
                return rank_study(data, base, A["W"], days, s, F["폭60≥40%"], B60, run_portfolio)
            if os.environ.get("ALTSIG") == "watch":
                Vs = [("현재: 매수 신호만", base), ("관심도 매수 (현재 우선)", union(base, A["W"])), ("관심만", A["W"]),
                      ("관심 중 20일선 상승만 추가", union(base, A["W2"]))]
            else:
                Vs = None
            Vs = Vs or [("현재: 저점 −20% 골든크로스", base), ("저점 기준 완화 −15%", A["R15"]), ("저점 기준 완화 −10%", A["R10"]),
                  ("52주 신고가 돌파만", A["BRK"]), ("상승 중 눌림목만", A["PB"]),
                  ("현재 + 신고가 돌파", union(base, A["BRK"])), ("현재 + 눌림목", union(base, A["PB"])),
                  ("현재 + 신고가 + 눌림목", union(base, A["BRK"], A["PB"])), ("완화 −15% + 신고가 돌파", union(A["R15"], A["BRK"]))]
            rows = []
            for lab, sgx in Vs:
                kw = {"ok": F["폭60≥40%"]}
                a = run_portfolio(data, sgx, days, s, s["stop_pct"], s["target_pct"], **kw)
                h1 = run_portfolio(data, sgx, days[:half], s, s["stop_pct"], s["target_pct"], **kw)
                h2 = run_portfolio(data, sgx, days[half:], s, s["stop_pct"], s["target_pct"], **kw)
                yrs = max(1e-9, len(days) / 245)
                r = {"label": lab, "total": a["total"], "h1": h1["total"], "h2": h2["total"], "mdd": a["mdd"], "n": a["n"], "per_yr": round(a["n"] / yrs, 1),
                     "win": a["win"], "avg": a["avg"], "yearly": a["yearly"]}
                rows.append(r)
                print(f"[ALT] {lab:<22} 전체 {r['total']:>6}% 앞 {r['h1']:>6}% 뒤 {r['h2']:>6}% 낙폭 {r['mdd']:>6}% 거래 {r['n']:>3} (연 {r['per_yr']}) 승률 {r['win']:>5}% 평균 {r['avg']:>5}% {r['yearly']}")
            jsave(os.path.join(DOCS_DATA, ("watchgrid" if os.environ.get("ALTSIG") == "watch" else "altgrid") + ("_6y" if os.environ.get("BT_NOFILTER") else "") + ".json"), rows)
            return
        if os.environ.get("EXIT2"):
            rows = []
            okf = F["폭60 40~70%"]
            for st_ in (4, 5, 6, 7, 8):
                for tg in (15, 20, 25, 30):
                    for dead in (True, False):
                        a = run_portfolio(data, sg, days, s, st_, tg, ok=okf, dead=dead)
                        h1 = run_portfolio(data, sg, days[:half], s, st_, tg, ok=okf, dead=dead)
                        h2 = run_portfolio(data, sg, days[half:], s, st_, tg, ok=okf, dead=dead)
                        r = {"label": f"손절{st_} 익절{tg}{'' if dead else ' 데드X'}", "total": a["total"], "h1": h1["total"], "h2": h2["total"], "mdd": a["mdd"], "n": a["n"], "win": a["win"], "avg": a["avg"]}
                        rows.append(r)
                        print(f"[EX2] {r['label']:<16} 전체 {r['total']:>6}% 앞 {r['h1']:>6}% 뒤 {r['h2']:>6}% 낙폭 {r['mdd']:>6}% 거래 {r['n']:>3} 승률 {r['win']:>5}% 평균 {r['avg']:>5}%")
            jsave(os.path.join(DOCS_DATA, "exit2" + ("_6y" if os.environ.get("BT_NOFILTER") else "") + ".json"), rows)
            return
        if os.environ.get("SLOTGRID"):
            rows = []
            for sl in (2, 3, 4, 5):
                for tg in (20, 15):
                    ss = {**s, "slots": sl}
                    kw = {"ok": F["폭60≥40%"]}
                    a = run_portfolio(data, sg, days, ss, s["stop_pct"], tg, **kw)
                    h1 = run_portfolio(data, sg, days[:half], ss, s["stop_pct"], tg, **kw)
                    h2 = run_portfolio(data, sg, days[half:], ss, s["stop_pct"], tg, **kw)
                    rows.append({"label": f"{sl}칸 익절{tg}", "total": a["total"], "h1": h1["total"], "h2": h2["total"], "mdd": a["mdd"],
                                 "n": a["n"], "win": a["win"], "avg": a["avg"], "yearly": a["yearly"]})
                    r = rows[-1]
                    print(f"[SLOT] {r['label']:<10} 전체 {r['total']:>6}% 앞 {r['h1']:>6}% 뒤 {r['h2']:>6}% 낙폭 {r['mdd']:>6}% 거래 {r['n']:>3} 승률 {r['win']:>5}% 평균 {r['avg']:>5}% {r['yearly']}")
            jsave(os.path.join(DOCS_DATA, "slotgrid" + ("_6y" if os.environ.get("BT_NOFILTER") else "") + ".json"), rows)
            return
        rows = []
        for lab, kw in V:
            a = run_portfolio(data, sg, days, s, s["stop_pct"], s["target_pct"], **kw)
            h1 = run_portfolio(data, sg, days[:half], s, s["stop_pct"], s["target_pct"], **kw)
            h2 = run_portfolio(data, sg, days[half:], s, s["stop_pct"], s["target_pct"], **kw)
            rows.append({"label": lab, "total": a["total"], "h1": h1["total"], "h2": h2["total"], "mdd": a["mdd"], "n": a["n"],
                         "win": a["win"], "avg": a["avg"], "yearly": a["yearly"]})
        print(f"[SYS] 기간 {days[0]}~{days[-1]}, 반 {days[half]} {'(차트만)' if os.environ.get('BT_NOFILTER') else '(재무·공시 필터)'}")
        for r in rows:
            print(f"[SYS] {r['label']:<30} 전체 {r['total']:>6}% 앞 {r['h1']:>6}% 뒤 {r['h2']:>6}% 낙폭 {r['mdd']:>6}% 거래 {r['n']:>3} 승률 {r['win']:>5}% 평균 {r['avg']:>5}% {r['yearly']}")
        jsave(os.path.join(DOCS_DATA, "sysgrid" + ("_6y" if os.environ.get("BT_NOFILTER") else "") + ".json"), rows)
        return
    if MODE == "exitgrid":
        sg = filtered(s.get("filters", [])) if not os.environ.get("BT_NOFILTER") else sig_by_day
        V = [("이전: 손절−5 / 목표+20 / 데드크로스", dict(stop=5, target=20))]
        for st in (5, 7):
            for td, tg in ((10, 3), (15, 5), (20, 5), (10, 0)):
                V.append((f"손절−{st} / 목표+20 / {td}일 안에 +{tg}% 못가면 매도", dict(stop=st, target=20, tstop=(td, tg))))
            for act, tr in ((8, 5), (10, 7), (15, 8), (10, 10), (5, 5)):
                V.append((f"손절−{st} / +{act}% 넘으면 고점−{tr}% 추적 매도(목표 없음)", dict(stop=st, target=None, trail=(act, tr))))
                V.append((f"손절−{st} / +{act}% 넘으면 고점−{tr}% 추적 + 15일 +5% 시간손절", dict(stop=st, target=None, trail=(act, tr), tstop=(15, 5))))
            V.append((f"손절−{st} / 목표+10 / 데드크로스", dict(stop=st, target=10)))
            V.append((f"손절−{st} / 목표+15 / 10일 +3% 시간손절", dict(stop=st, target=15, tstop=(10, 3))))
        rows = []
        for lab, kw in V:
            kw = {"trail": None, "tstop": None, **kw}
            a = run_portfolio(data, sg, days, s, **kw)
            h1 = run_portfolio(data, sg, days[:half], s, **kw)
            h2 = run_portfolio(data, sg, days[half:], s, **kw)
            rows.append((a["total"], lab, h1["total"], h2["total"], a["mdd"], a["n"], a["win"], a["days"], a["yearly"], a["why"]))
        rows.sort(reverse=True)
        print(f"[EXIT] 기간 {days[0]}~{days[-1]}, 반 {days[half]}")
        for r in rows:
            print(f"[EXIT] {r[1]:<44} 전체 {r[0]:>6}% 앞 {r[2]:>6}% 뒤 {r[3]:>6}% 낙폭 {r[4]:>6}% 거래 {r[5]:>3} 승률 {r[6]}% 보유 {r[7]}일 {r[8]} {r[9]}")
        return
    if MODE == "maxgrid":
        rows = []
        for fl, fset in (("필터없음", []), ("악재공시만", ["disc"]), ("흑자+부채+공시", ["earn", "debt", "disc"])):
            sg = filtered(fset)
            for slots in (1, 2, 3, 4, 5):
                for stop in (4, 5):
                    ss = {**s, "slots": slots}
                    a = run_portfolio(data, sg, days, ss, stop, 20)
                    h1 = run_portfolio(data, sg, days[:half], ss, stop, 20)
                    h2 = run_portfolio(data, sg, days[half:], ss, stop, 20)
                    rows.append((a["total"], fl, slots, stop, h1["total"], h2["total"], a["mdd"], a["n"], a["win"]))
        rows.sort(reverse=True)
        for r in rows:
            print(f"[MAX] {r[1]:<10} {r[2]}종목 손절-{r[3]}% 전체 {r[0]:>6}% 앞 {r[4]:>6}% 뒤 {r[5]:>6}% 낙폭 {r[6]:>6}% 거래 {r[7]:>3} 승률 {r[8]}%")
        return
    sig_by_day = filtered(s.get("filters", []))

    if MODE == "stopgrid":
        return stopgrid(data, sig_by_day, days, s)
    combos = []
    for stop in (5, 7, 10, None):
        for target in (10, 15, 20, 25):
            combos.append(run_portfolio(data, sig_by_day, days, s, stop, target, trail=None, tstop=None))
    if s.get("trail") or s.get("tstop"):
        cur_r = run_portfolio(data, sig_by_day, days, s, s["stop_pct"], s["target_pct"])
        cur_r["label"] = "현재 규칙 (추적 익절 + 시간 정리)"
        combos.append(cur_r)
    combos.sort(key=lambda r: -r["total"])
    res = {"time": now_kst().strftime("%Y-%m-%d %H:%M"), "stocks": len(data),
           "period": f"{days[0][:4]}.{days[0][4:6]} ~ {days[-1][:4]}.{days[-1][4:6]}" if days else "",
           "current": {"stop": s["stop_pct"], "target": s["target_pct"], "filters": s.get("filters", [])},
           "combos": combos, "filters": fres,
           "secs": round(time.time() - t0)}
    jsave(os.path.join(DOCS_DATA, "backtest.json"), res)
    for r in combos[:6]:
        print(r["label"], r["total"], r["mdd"], r["n"], r["win"])


def run_portfolio(data, sig_by_day, days, s, stop, target, be_at=None, brake="cfg", tstop="cfg", trail="cfg", dead=True,
                  ok=None, vol_size=False):
    """tstop=(거래일, 최소수익%): 그 기간 안에 최소수익을 못 넘으면 종가 매도
       trail=(발동%, 고점대비하락%): 발동 수익 이후 최고가 대비 하락하면 매도. target=None이면 목표 없음"""
    if brake == "cfg":
        brake = s.get("brake")
    if tstop == "cfg":
        tstop = s.get("tstop")
    if trail == "cfg":
        trail = s.get("trail")
    streak, pause_until = 0, -1
    yearly, yr_key = {}, ("", 0)
    cash = float(s["capital"])
    slots = s["slots"]
    pos = {}
    trades = []
    peak, mdd = cash, 0.0
    curve = []
    for day in days:
        # 청산
        for code in list(pos):
            p = pos[code]
            ind = data[code][1]
            i = ind.pos.get(day)
            if i is None or i <= p["i"]:
                continue
            ex, why = None, None
            sp = p["e"] * (1 - stop / 100) if stop is not None else None
            if p.get("be"):
                sp = max(sp or 0, p["e"])
            if sp is not None and ind.l[i] <= sp:
                ex, why = min(ind.o[i], sp), ("손절" if sp < p["e"] else "본전")
            elif target and ind.h[i] >= p["e"] * (1 + target / 100):
                ex, why = p["e"] * (1 + target / 100), "익절"
            elif trail and p.get("hi", 0) >= p["e"] * (1 + trail[0] / 100) and ind.l[i] <= p["hi"] * (1 - trail[1] / 100):
                ex, why = min(ind.o[i], p["hi"] * (1 - trail[1] / 100)), "익절"
            elif dead and ind.dead(i):
                ex, why = ind.c[i], "데드크로스"
            elif tstop and i - p["i"] >= tstop[0] and ind.c[i] < p["e"] * (1 + tstop[1] / 100):
                ex, why = ind.c[i], "시간"
            p["hi"] = max(p.get("hi", p["e"]), ind.h[i])
            if not ex and be_at and ind.h[i] >= p["e"] * (1 + be_at / 100):
                p["be"] = True
            if ex:
                cash += ex * p["q"] * (1 - COST)
                trades.append({"ret": (ex / p["e"] - 1 - COST) * 100, "days": i - p["i"], "why": why})
                del pos[code]
                streak = streak + 1 if why == "손절" else 0
                if brake and streak >= brake[0]:
                    pause_until = days.index(day) + brake[1]
                    streak = 0
        # 평가
        mv = 0.0
        for code, p in pos.items():
            ind = data[code][1]
            i = ind.pos.get(day)
            p["last"] = ind.c[i] if i is not None else p.get("last", p["e"])
            mv += p["last"] * p["q"]
        eq = cash + mv
        if day[:4] != yr_key[0]:
            if yr_key[0]:
                yearly[yr_key[0]] = round((eq / yr_key[1] - 1) * 100, 1)
            yr_key = (day[:4], eq)
        peak = max(peak, eq)
        mdd = min(mdd, (eq / peak - 1) * 100)
        curve.append(round(eq))
        # 진입 (신호 당일 종가)
        free = slots - len(pos)
        if brake and days.index(day) <= pause_until:
            free = 0
        if free > 0 and day in sig_by_day:
            for score, code, i in sorted(sig_by_day[day], reverse=True):
                if free <= 0:
                    break
                if code in pos:
                    continue
                if ok and not ok(day, code, i, pos):
                    continue
                price = data[code][1].c[i]
                budget = eq / slots
                if vol_size:
                    ind_ = data[code][1]
                    atr = sum(max(ind_.h[k], ind_.c[k - 1]) - min(ind_.l[k], ind_.c[k - 1]) for k in range(i - 19, i + 1)) / 20 / price
                    budget *= max(0.5, min(1.5, 0.035 / max(atr, 0.005)))
                q = int(min(cash, budget) // price)
                if q < 1:
                    continue
                cash -= price * q
                pos[code] = {"e": price, "q": q, "i": i, "last": price}
                free -= 1
    final = curve[-1] if curve else s["capital"]
    if yr_key[0] and curve:
        yearly[yr_key[0]] = round((curve[-1] / yr_key[1] - 1) * 100, 1)
    rets = [t["ret"] for t in trades]
    years = max(0.5, len(days) / 250)
    label = f"손절 {'-' + str(stop) + '%' if stop else '없음'} / " + (f"목표 +{target}%" if target else "목표 없음") + \
        (f" / +{be_at}%부터 본전보호" if be_at else "") + (f" / +{trail[0]}% 후 고점−{trail[1]}% 추적" if trail else "") + \
        (f" / {tstop[0]}일 +{tstop[1]}% 시간정리" if tstop else "")
    step = max(1, len(curve) // 60)
    return {"label": label, "stop": stop, "target": target,
            "total": round((final / s["capital"] - 1) * 100, 1),
            "yearly": round(((final / s["capital"]) ** (1 / years) - 1) * 100, 1),
            "mdd": round(mdd, 1), "n": len(trades),
            "win": round(sum(r > 0 for r in rets) / len(rets) * 100, 1) if rets else 0,
            "avg": round(sum(rets) / len(rets), 2) if rets else 0,
            "days": round(sum(t["days"] for t in trades) / len(trades), 1) if trades else 0,
            "why": {w: sum(t["why"] == w for t in trades) for w in ("익절", "손절", "데드크로스", "본전", "시간")}, "be_at": be_at, "yearly": yearly,
            "curve": curve[::step]}


def stopgrid(data, sig_by_day, days, s):
    half = len(days) // 2
    rows = []
    variants = [(st, tg, None) for st in (3, 4, 5, 6, 7, 8, 10, None) for tg in (15, 20, 25)]
    variants += [(5, 20, 10), (5, 25, 10), (7, 20, 10), (5, 20, 7), (4, 20, 10), (6, 20, 10)]
    for st, tg, be in variants:
        a = run_portfolio(data, sig_by_day, days, s, st, tg, be)
        h1 = run_portfolio(data, sig_by_day, days[:half], s, st, tg, be)
        h2 = run_portfolio(data, sig_by_day, days[half:], s, st, tg, be)
        a.pop("curve", None)
        a["h1"], a["h2"] = h1["total"], h2["total"]
        rows.append(a)
        print(f"{a['label']:<32} 전체 {a['total']:>6}% 앞 {a['h1']:>6}% 뒤 {a['h2']:>6}% 낙폭 {a['mdd']:>6}% 거래 {a['n']:>3} 승률 {a['win']:>5}% 평균 {a['avg']:>5}% {a['why']}")
    rows.sort(key=lambda r: -r["total"])
    jsave(os.path.join(DOCS_DATA, "stopgrid.json"), {"time": now_kst().strftime("%Y-%m-%d %H:%M"),
          "period": f"{days[0]} ~ {days[-1]}", "half": days[half], "rows": rows})



# ═══════════════ 장기투자 (리치맘 코어 ETF 적립 + 트렌드 테마 추적) ═══════════════
LONG_DEFAULT = {
    "monthly": 250000, "core_pct": 70, "trend_n": 2, "min_cap_eok": 1000, "dip_levels": [10, 20, 30],
    "core": [{"code": "133690", "name": "TIGER 미국나스닥100", "w": 35},
             {"code": "360750", "name": "TIGER 미국S&P500", "w": 35},
             {"code": "458730", "name": "TIGER 미국배당다우존스", "w": 30}],
}
TREND_EXCLUDE = ("레버리지", "인버스", "2X", "커버드콜", "채권", "선물", "합성", "S&P500", "나스닥100", "다우존스",
                 "KODEX 200", "TIGER 200", "코스피", "코스닥150", "MSCI", "배당", "TOP10", "TDF", "머니마켓", "금리", "CD",
                 "타겟", "혼합", "밸런스", "2차전지산업레버", "VIX", "고배당", "월배당", "+")


def lcfg():
    c = dict(LONG_DEFAULT)
    c.update(cfg().get("long", {}))
    return c


def etf_universe(min_cap):
    j = json.loads(http_get("https://finance.naver.com/api/sise/etfItemList.nhn", enc="cp949"))
    out = []
    for x in j["result"]["etfItemList"]:
        name = x.get("itemname", "")
        if x.get("etfTabCode") not in (2, 4) or (x.get("marketSum") or 0) < min_cap:
            continue
        if any(w in name for w in TREND_EXCLUDE):
            continue
        out.append((x["itemcode"], name.replace("&amp;", "&"), x.get("marketSum")))
    return out


def momentum(ind, i):
    """3·6·12개월 평균 수익률(%), 200일선 위 여부"""
    if i < 252:
        return None
    c = ind.c
    r3, r6, r12 = (c[i] / c[i - 63] - 1) * 100, (c[i] / c[i - 126] - 1) * 100, (c[i] / c[i - 252] - 1) * 100
    ma200 = sum(c[i - 199:i + 1]) / 200
    return {"r3": round(r3, 1), "r6": round(r6, 1), "r12": round(r12, 1),
            "score": round((r3 + r6 + r12) / 3, 1), "above": c[i] > ma200, "ma200": round(ma200)}


def daily_ret(ind, i, n=120):
    return [ind.c[k] / ind.c[k - 1] - 1 for k in range(i - n + 1, i + 1)]


def corr(a, b):
    n = min(len(a), len(b))
    a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a) ** .5
    vb = sum((x - mb) ** 2 for x in b) ** .5
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (va * vb) if va and vb else 0


def rank_trends(inds, names, day, n, at=None):
    """day 기준 모멘텀 순위. 서로 비슷한 테마(상관 0.85 초과)는 하나만"""
    rows = []
    for code, ind in inds.items():
        i = ind.pos.get(day) if at is None else at.get(code)
        if i is None:
            continue
        m = momentum(ind, i)
        if m:
            rows.append((m["score"], code, i, m))
    rows.sort(reverse=True)
    picked, table = [], []
    for score, code, i, m in rows:
        dup = None
        for pc, pi in picked:
            if corr(daily_ret(inds[pc], pi), daily_ret(inds[code], i)) > 0.85:
                dup = pc
                break
        sel = m["above"] and score > 0 and dup is None and len(picked) < n
        if sel:
            picked.append((code, i))
        if len(table) < 12:
            table.append({"code": code, "name": names.get(code, code), "price": inds[code].c[i], **m,
                          "selected": sel, "dup": names.get(dup) if dup else None})
    return [c for c, _ in picked], table


def core_status(ind, levels):
    i = len(ind.c) - 1
    hi = max(ind.h[max(0, i - 251):i + 1])
    dd = (ind.c[i] / hi - 1) * 100
    lvl = max([l for l in levels if dd <= -l], default=0)
    return {"price": ind.c[i], "hi52": hi, "dd": round(dd, 1), "level": lvl}


def long_plan(lc, core_px, trend_pick, trend_px):
    amt = lc["monthly"]
    trend_amt = amt * (100 - lc["core_pct"]) / 100 if trend_pick else 0
    core_amt = amt - trend_amt
    tw = sum(c["w"] for c in lc["core"])
    plan = []
    for c in lc["core"]:
        a = core_amt * c["w"] / tw
        px = core_px.get(c["code"])
        plan.append({"code": c["code"], "name": c["name"], "kind": "코어", "amount": round(a),
                     "price": px, "qty": round(a / px, 3) if px else None})
    for code, name in trend_pick:
        a = trend_amt / len(trend_pick)
        px = trend_px.get(code)
        plan.append({"code": code, "name": name, "kind": "트렌드", "amount": round(a),
                     "price": px, "qty": round(a / px, 3) if px else None})
    return plan


def long_tick(force=False):
    lc = cfg_long = lcfg()
    now = now_kst()
    today, month = now.strftime("%Y%m%d"), now.strftime("%Y%m")
    path = os.path.join(DOCS_DATA, "long.json")
    L = jload(path, {})
    L.setdefault("account", {"lots": {}, "principal": 0, "months": []})
    L.setdefault("flags", {})
    L.setdefault("alerts", [])
    if not force and L["flags"].get("day") == today:
        return
    L["flags"]["day"] = today

    def alert(kind, title, msg, pri=4, tags=None):
        push(title, msg, pri, tags)
        L["alerts"].insert(0, {"t": now.strftime("%m-%d %H:%M"), "k": kind, "m": f"{title} — {msg}"})
        L["alerts"] = L["alerts"][:40]

    # 코어
    core = []
    core_px = {}
    for c in lc["core"]:
        try:
            ind = Ind(get_candles(c["code"], 300))
        except Exception:
            continue
        st = core_status(ind, lc["dip_levels"])
        core_px[c["code"]] = st["price"]
        prev = L["flags"].get("dip_" + c["code"], 0)
        if st["level"] > prev:
            alert("dip", f"📉 추가 매수 기회: {c['name']}",
                  f"52주 고점 대비 {st['dd']:.1f}% · 리치맘: 하락장은 점프 기회 — 비상금 일부로 추가 매수 검토", 4, ["chart_with_downwards_trend"])
        if st["dd"] > -5:
            st_level_reset = 0
        else:
            st_level_reset = max(prev, st["level"])
        L["flags"]["dip_" + c["code"]] = st_level_reset
        core.append({**c, **st})
    L["core"] = core

    # 트렌드 랭킹
    try:
        uni = etf_universe(lc["min_cap_eok"])
        inds, names = {}, {}

        def ld(u):
            try:
                return u, Ind(get_candles(u[0], 300))
            except Exception:
                return u, None
        with ThreadPoolExecutor(max_workers=8) as ex:
            for u, ind in ex.map(ld, uni):
                if ind and len(ind.c) >= 253:
                    inds[u[0]], names[u[0]] = ind, u[1]
        at = {k: len(v.c) - 1 for k, v in inds.items()}
        pick, table = rank_trends(inds, names, None, lc["trend_n"], at)
        L["trends"] = table
        L["trend_universe"] = len(inds)
        trend_px = {k: inds[k].c[-1] for k in inds}
    except Exception as e:
        print("[장기 트렌드 오류]", e)
        pick, trend_px, inds = [], {}, {}
    names_all = {t["code"]: t["name"] for t in L.get("trends", [])}

    # 보유 트렌드 ETF 이탈 체크 (200일선 아래로)
    acct = L["account"]
    for code, lot in list(acct["lots"].items()):
        if lot.get("kind") != "트렌드":
            continue
        ind = inds.get(code)
        if ind is None:
            try:
                ind = Ind(get_candles(code, 300))
            except Exception:
                continue
        m = momentum(ind, len(ind.c) - 1)
        lot["price"] = ind.c[-1]
        if m and not m["above"]:
            val = lot["qty"] * ind.c[-1]
            alert("exit", f"🟠 트렌드 이탈: {lot['name']}",
                  f"200일선 아래로 내려옴 → 전량 매도 후 코어 ETF로 옮기세요 (모델 기준 {val:,.0f}원)", 4, ["warning"])
            acct.setdefault("cash", 0)
            acct["cash"] = acct.get("cash", 0) + val
            del acct["lots"][code]

    # 월 적립 (매달 첫 실행일)
    plan = long_plan(lc, core_px, [(c, names_all.get(c, c)) for c in pick], trend_px)
    L["plan"] = plan
    if L["flags"].get("month") != month:
        L["flags"]["month"] = month
        extra = acct.pop("cash", 0)
        for p_ in plan:
            if not p_["price"]:
                continue
            a = p_["amount"] + (extra * p_["amount"] / lc["monthly"] if p_["kind"] == "코어" and extra else 0)
            lot = acct["lots"].setdefault(p_["code"], {"name": p_["name"], "kind": p_["kind"], "qty": 0.0, "cost": 0.0})
            lot["qty"] += a / p_["price"]
            lot["cost"] += a
        acct["principal"] += lc["monthly"]
        acct["months"].append(month)
        lines = " · ".join(f"{p_['name'].replace('TIGER ', '')} {p_['amount']:,}원" for p_ in plan)
        alert("plan", f"📅 {now.month}월 장기 적립", lines, 4, ["calendar"])

    # 평가
    tot = 0.0
    for code, lot in acct["lots"].items():
        px = core_px.get(code) or trend_px.get(code) or lot.get("price")
        if px:
            lot["price"] = px
            tot += lot["qty"] * px
    acct["value"] = round(tot + acct.get("cash", 0))
    L["settings"] = {k: lc[k] for k in ("monthly", "core_pct", "trend_n", "dip_levels")}
    L["updated"] = now.strftime("%Y-%m-%d %H:%M")
    jsave(path, L)
    print("[장기] 완료", L["updated"], "계획", [(p_["name"], p_["amount"]) for p_ in plan])


def xirr(flows):
    """flows: [(연 단위 시점, 금액)] (투자=음수, 평가=양수)"""
    lo, hi = -0.9, 2.0
    for _ in range(80):
        mid = (lo + hi) / 2
        v = sum(a / (1 + mid) ** t for t, a in flows)
        lo, hi = (mid, hi) if v > 0 else (lo, mid)
    return (lo + hi) / 2


PICKLOG = []


def long_backtest():
    lc = lcfg()
    print("[장기 검증] 시세 수집")
    uni = etf_universe(lc["min_cap_eok"])
    inds, names = {}, {}

    def ld(u):
        try:
            return u, Ind(get_candles(u[0], 1800))
        except Exception:
            return u, None
    with ThreadPoolExecutor(max_workers=8) as ex:
        for u, ind in ex.map(ld, uni):
            if ind and len(ind.c) >= 300:
                inds[u[0]], names[u[0]] = ind, u[1]
    core = {}
    for c in lc["core"]:
        core[c["code"]] = Ind(get_candles(c["code"], 1800))
    ref = core["133690"]
    start = "20210201"
    days = [d for d in ref.d if d >= start]
    months, seen = [], set()
    for d in days:
        if d[:6] not in seen:
            seen.add(d[:6])
            months.append(d)
    print(f"[장기 검증] 트렌드 후보 {len(inds)}개, {len(months)}개월")

    def px(ind, day):
        i = ind.pos.get(day)
        return ind.c[i] if i is not None else None

    def run(mode):
        lots, cash, flows, peak, mdd, principal = {}, 0.0, [], 0, 0, 0
        t0 = datetime.strptime(months[0], "%Y%m%d")
        for day in days:
            if day in months:
                amt = lc["monthly"]
                principal += amt
                flows.append(((datetime.strptime(day, "%Y%m%d") - t0).days / 365, -amt))
                # 트렌드 이탈 매도
                if mode == "trend":
                    for code in [k for k, v in lots.items() if v[1] == "t"]:
                        ind = inds[code]
                        i = ind.pos.get(day)
                        if i is not None and i >= 252 and not momentum(ind, i)["above"]:
                            cash += lots[code][0] * ind.c[i]
                            del lots[code]
                avail = [c for c in lc["core"] if px(core[c["code"]], day)]
                if mode == "nasdaq":
                    avail = [c for c in lc["core"] if c["code"] == "133690"]
                pick = []
                if mode == "trend":
                    at = {k: v.pos.get(day) for k, v in inds.items() if v.pos.get(day) is not None}
                    pick, _ = rank_trends({k: inds[k] for k in at}, names, None, lc["trend_n"], at)
                if mode == "trend":
                    PICKLOG.append((day, [names.get(c, c) for c in pick]))
                t_amt = amt * (100 - lc["core_pct"]) / 100 if pick else 0
                c_amt = amt - t_amt + cash
                cash = 0
                tw = sum(c["w"] for c in avail)
                for c in avail:
                    p_ = px(core[c["code"]], day)
                    q = lots.get(c["code"], [0, "c"])
                    lots[c["code"]] = [q[0] + c_amt * c["w"] / tw / p_, "c"]
                for code in pick:
                    p_ = px(inds[code], day)
                    q = lots.get(code, [0, "t"])
                    lots[code] = [q[0] + t_amt / len(pick) / p_, "t"]
            val = cash
            for code, (q, k) in lots.items():
                ind = core.get(code) or inds.get(code)
                i = ind.pos.get(day)
                if i is None:
                    i = max(j for j, d in enumerate(ind.d) if d <= day)
                val += q * ind.c[i]
            gain = val - principal
            peak = max(peak, val)
            mdd = min(mdd, (val / peak - 1) * 100) if peak else 0
        T = (datetime.strptime(days[-1], "%Y%m%d") - t0).days / 365
        flows.append((T, val))
        return {"principal": principal, "value": round(val), "ret": round((val / principal - 1) * 100, 1),
                "irr": round(xirr(flows) * 100, 1), "mdd": round(mdd, 1)}

    if MODE == "longgrid":
        base = dict(lc)
        for cp in (50, 70, 85):
            for tn in (1, 2, 3):
                lc.clear(); lc.update(base, core_pct=cp, trend_n=tn)
                r = run("trend")
                print(f"[GRID] 코어 {cp}% 트렌드 {tn}개: 원금 {r['principal']:,} → {r['value']:,} ({r['ret']}%) 연 {r['irr']}% 낙폭 {r['mdd']}%")
        lc.clear(); lc.update(base)
        seen_m = {}
        for d, pk in PICKLOG:
            seen_m[d] = pk
        print("[PICKS] 트렌드 선택된 달", sum(1 for v in seen_m.values() if v), "/", len(seen_m))
        for d in sorted(seen_m)[::6]:
            print("[PICKS]", d, seen_m[d])
        return
    res = {"time": now_kst().strftime("%Y-%m-%d %H:%M"), "period": f"{months[0][:4]}.{months[0][4:6]} ~ {days[-1][:4]}.{days[-1][4:6]}",
           "monthly": lc["monthly"], "rows": []}
    for mode, label in (("nasdaq", "나스닥100만 적립"), ("core", "리치맘 코어 3종 적립"),
                        ("trend", f"코어 {lc['core_pct']}% + 트렌드 {100 - lc['core_pct']}% (적용)")):
        r = run(mode)
        r["label"] = label
        res["rows"].append(r)
        print(f"[장기 검증] {label:<28} 원금 {r['principal']:,} → {r['value']:,} ({r['ret']}%) 연 {r['irr']}% 낙폭 {r['mdd']}%")
    L = jload(os.path.join(DOCS_DATA, "long.json"), {})
    L["backtest"] = res
    jsave(os.path.join(DOCS_DATA, "long.json"), L)



# ═══════════════ 국내 장기 우량주 추천 ═══════════════
def info_val(infos, code):
    for x in infos or []:
        if x.get("code") == code:
            return fnum(re.sub(r"[^\d.\-]", "", str(x.get("value", ""))))
    return None


def pct_rank(vals, higher=True):
    """값 목록 → 0~100 백분위 (None은 50점)"""
    clean = sorted(v for v in vals if v is not None)
    out = []
    for v in vals:
        if v is None or not clean:
            out.append(50.0)
            continue
        below = sum(1 for x in clean if x < v)
        r = below / max(1, len(clean) - 1) * 100
        out.append(r if higher else 100 - r)
    return out


def q_fetch(code, name, mkt, asof=None):
    """종목 데이터 수집 (asof=YYYYMMDD면 그 시점 데이터만 사용: 검증용)"""
    ann = get_fin(code, "annual")
    cs = get_candles(code, 600 if asof else 300)
    if asof:
        cs = [x for x in cs if x["d"] <= asof]
    if len(cs) < 210:
        return None
    ind = Ind(cs)
    i = len(cs) - 1
    keys, rows = ann
    if asof:
        y, m = int(asof[:4]), int(asof[4:6])
        lim = f"{y - 1 if m >= 4 else y - 2}12"
        keys = [k for k in keys if k <= lim]
    if len(keys) < (2 if asof else 3):
        return None
    k3 = keys[-3:]
    g = lambda t, k: rows.get(t, {}).get(k)
    d = {"code": code, "name": name, "market": mkt, "price": ind.c[i], "years": k3}
    d["sales"] = [g("매출액", k) for k in k3]
    d["op"] = [g("영업이익", k) for k in k3]
    d["ni"] = [g("당기순이익", k) for k in k3]
    last = k3[-1]
    d["roe"], d["opm"], d["debt"] = g("ROE", last), g("영업이익률", last), g("부채비율", last)
    eps, bps, dps = g("EPS", last), g("BPS", last), g("주당배당금", last)
    d["per"] = round(ind.c[i] / eps, 1) if eps and eps > 0 else None
    d["pbr"] = round(ind.c[i] / bps, 2) if bps and bps > 0 else None
    d["div"] = round(dps / ind.c[i] * 100, 2) if dps else 0.0
    # 내년 예상(컨센서스)
    est = [t["key"] for t in []]
    d["est_key"] = None
    if not asof:
        allk = sorted(rows.get("영업이익", {}).keys())
        fut = [k for k in allk if k > last]
        if fut:
            d["est_key"] = fut[0]
            d["sales_e"], d["op_e"], d["ni_e"] = g("매출액", fut[0]), g("영업이익", fut[0]), g("당기순이익", fut[0])
    ma200 = sum(ind.c[i - 199:i + 1]) / 200
    hi = max(ind.h[max(0, i - 251):i + 1])
    lo = min(ind.l[max(0, i - 251):i + 1])
    d.update(ma200=round(ma200), above200=ind.c[i] > ma200, hi52=hi, lo52=lo,
             dd=round((ind.c[i] / hi - 1) * 100, 1), r12=round((ind.c[i] / ind.c[max(0, i - 250)] - 1) * 100, 1))
    # 2026-12-29: 매달 적립용 (검증과 같은 기준: 종가 고점, 12개월−1개월 상승률)
    d["m1"] = round((ind.c[i] / ind.c[max(0, i - 21)] - 1) * 100, 1)
    d["m121"] = round(d["r12"] - d["m1"], 1)
    d["dd_c"] = round((ind.c[i] / max(ind.c[max(0, i - 249):i + 1]) - 1) * 100, 1)
    d["weekly"] = [round(ind.c[j]) for j in range(max(0, i - 255), i + 1, 5)]
    d["wdates"] = [ind.d[j] for j in range(max(0, i - 255), i + 1, 5)]
    return d


def q_score(cands, use_analyst=True):
    def cagr(a, b, n):
        return ((b / a) ** (1 / n) - 1) * 100 if a and b and a > 0 and b > 0 and n > 0 else None
    for d in cands:
        n = len(d["sales"]) - 1
        d["g_sales"] = cagr(d["sales"][0], d["sales"][-1], n)
        d["g_op"] = cagr(d["op"][0], d["op"][-1], n)
        d["g_next"] = ((d["op_e"] / d["op"][-1] - 1) * 100) if d.get("op_e") and d["op"][-1] and d["op"][-1] > 0 else None
        d["peg"] = d["per"] / d["roe"] if d.get("per") and d.get("roe") and d["roe"] > 0 else None
    F = {
        "growth": [("g_sales", True), ("g_op", True), ("g_next", True)],
        "profit": [("roe", True), ("opm", True)],
        "value": [("per", False), ("peg", False), ("pbr", False)],
        "dividend": [("div", True)],
        "trend": [("dd", True), ("frg5", True)],
        "analyst": [("upside", True), ("opinion", True)],
    }
    W = {"growth": 25, "profit": 25, "value": 20, "dividend": 10, "trend": 10, "analyst": 10}
    if not use_analyst:
        W["analyst"] = 0
    for fac, items in F.items():
        acc = [0.0] * len(cands)
        for key, hi in items:
            r = pct_rank([d.get(key) for d in cands], hi)
            acc = [a + x / len(items) for a, x in zip(acc, r)]
        for d, a in zip(cands, acc):
            d.setdefault("scores", {})[fac] = round(a)
    tw = sum(W.values())
    for d in cands:
        d["total"] = round(sum(d["scores"][f] * W[f] for f in W) / tw)
    cands.sort(key=lambda d: -d["total"])
    return cands


def q_passes(d, max_debt=150):
    ops = d["op"] + d["ni"]
    if any(v is None or v <= 0 for v in ops):
        return False
    if d["debt"] is not None and d["debt"] > max_debt:
        return False
    if not d["above200"] and d["dd"] < -35:   # 추세 붕괴 + 고점 대비 큰 폭 하락은 제외 (떨어지는 칼날)
        return False
    return True


def q_enrich(d):
    j = json.loads(http_get(f"https://m.stock.naver.com/api/stock/{d['code']}/integration"))
    ti = j.get("totalInfos")
    d["cns_per"] = info_val(ti, "cnsPer")
    d["frate"] = info_val(ti, "foreignRate")
    ci = j.get("consensusInfo") or {}
    tgt, op_ = fnum(ci.get("priceTargetMean")), fnum(ci.get("recommMean"))
    d["target"] = tgt
    d["opinion"] = op_
    d["upside"] = round((tgt / d["price"] - 1) * 100, 1) if tgt else None
    dt = j.get("dealTrendInfos") or []
    d["frg5"] = sum(fnum(str(x.get("foreignerPureBuyQuant", "0")).replace("+", "")) or 0 for x in dt[:5])
    d["org5"] = sum(fnum(str(x.get("organPureBuyQuant", "0")).replace("+", "")) or 0 for x in dt[:5])
    d["deals"] = [{"d": x.get("bizdate"), "f": x.get("foreignerPureBuyQuant"), "o": x.get("organPureBuyQuant"),
                   "p": x.get("individualPureBuyQuant")} for x in dt[:5]]
    d["research"] = [{"id": r.get("id"), "b": r.get("bnm"), "t": r.get("tit"), "d": r.get("wdt")} for r in (j.get("researches") or [])[:6]]
    d["peers"] = [{"code": p.get("itemCode"), "name": p.get("stockName"), "price": p.get("closePrice"),
                   "chg": p.get("fluctuationsRatio")} for p in (j.get("industryCompareInfo") or [])[:6] if p.get("itemCode") != d["code"]][:5]
    return d


def q_story(d):
    """투자 포인트 / 리스크 / 매수 전략 문장 (데이터 기반 규칙)"""
    pts, risks = [], []
    if d.get("g_sales") and d["g_sales"] > 10:
        pts.append(f"최근 몇 년 매출이 연평균 {d['g_sales']:.0f}% 성장")
    if d.get("g_op") and d["g_op"] > 15:
        pts.append(f"영업이익 연평균 {d['g_op']:.0f}% 증가 — 이익 체력 강화")
    if d.get("g_next") and d["g_next"] > 10:
        pts.append(f"내년 예상 영업이익이 올해보다 {d['g_next']:.0f}% 많음 (증권사 컨센서스)")
    if d.get("roe") and d["roe"] >= 15:
        pts.append(f"ROE {d['roe']:.1f}% — 자본 대비 돈을 잘 버는 회사")
    if d.get("debt") is not None and d["debt"] < 50:
        pts.append(f"부채비율 {d['debt']:.0f}%로 재무가 매우 튼튼")
    if d.get("div") and d["div"] >= 3:
        pts.append(f"배당수익률 {d['div']:.1f}% — 기다리는 동안 배당")
    if d.get("upside") and d["upside"] > 20:
        pts.append(f"증권사 평균 목표주가까지 +{d['upside']:.0f}% 여력")
    if d.get("frg5", 0) > 0:
        pts.append("최근 5일 외국인 순매수")
    if d.get("per") and d["per"] > 30:
        risks.append(f"PER {d['per']}배로 이익 대비 주가가 높은 편 — 실적이 꺾이면 하락 폭 클 수 있음")
    if d.get("g_next") is not None and d["g_next"] < 0:
        risks.append(f"내년 예상 영업이익이 {d['g_next']:.0f}% 감소")
    if d["dd"] < -20:
        risks.append(f"52주 고점 대비 {d['dd']:.0f}% — 하락 추세가 이어질 수 있음")
    if not d["above200"]:
        risks.append("주가가 200일선 아래 — 장기 추세가 아직 약함")
    if d.get("r12") and d["r12"] > 100:
        risks.append(f"1년간 {d['r12']:.0f}% 급등 — 단기 과열 가능")
    if d.get("frg5", 0) < 0:
        risks.append("최근 5일 외국인 순매도")
    if d.get("div", 0) < 1:
        risks.append("배당이 적어 주가 상승에 수익이 거의 달려 있음")
    if not risks:
        risks.append("특이 위험 신호는 없지만, 업황 변화·환율·금리에 따라 주가는 크게 흔들릴 수 있음")
    plan = [f"한 번에 사지 말고 3~6개월에 나눠 매달 적립 (리치맘: 분할 매수)",
            f"고점 대비 −20%({round(d['hi52'] * 0.8):,}원) 아래로 내려오면 추가 매수",
            "매도 기준은 가격이 아니라 실적: 영업이익이 적자로 돌아서거나 2분기 연속 크게 줄면 재검토",
            "한 종목 비중은 장기 자산의 20%를 넘기지 않기"]
    d["points"], d["risks"], d["plan"] = pts[:6], risks[:5], plan
    return d


QBAD = {}


def fail_reason(d):
    if any(v is None or v <= 0 for v in d["op"][-1:] + d["ni"][-1:]):
        return "최근 결산 적자 전환"
    if any(v is None or v <= 0 for v in d["op"] + d["ni"]):
        return "최근 3년 중 적자 발생"
    if d["debt"] is not None and d["debt"] > 150:
        return f"부채비율 {d['debt']:.0f}%로 상승"
    if not d["above200"] and d["dd"] < -35:
        return f"추세 붕괴 (200일선 아래, 고점 대비 {d['dd']:.0f}%)"
    return None


def quality_scan(asof=None):
    s = cfg()
    uni = get_universe(4)   # 시장별 시총 상위 약 200종목
    print(f"[우량주] {len(uni)}종목 {'(' + asof + ' 기준 검증)' if asof else ''}")

    def f(u):
        try:
            return q_fetch(u[0], u[1], u[2], asof)
        except Exception:
            return None
    uni = [u for u in uni if (CAP.get(u[0]) or 0) >= 5000]   # 시총 5,000억 이상
    with ThreadPoolExecutor(max_workers=8) as ex:
        data = [d for d in ex.map(f, uni) if d]
    for d in data:
        d["cap"] = CAP.get(d["code"])
    cands = [d for d in data if q_passes(d)]
    print(f"[우량주] 데이터 {len(data)} → 기본조건 통과 {len(cands)}")
    if asof:
        for d in cands:
            d["frg5"], d["upside"], d["opinion"] = None, None, None
        return q_score(cands, use_analyst=False), data
    # 상위 60개만 상세 수집 후 재점수
    q_score(cands, use_analyst=False)
    top = cands[:60]

    def e(d):
        try:
            q_enrich(d)
            today = now_kst().strftime("%Y%m%d")
            disc = get_disc(d["code"])
            d["disc"] = [{"d": x[0], "t": re.sub(r"^\S+\(주\)\s*", "", x[1])} for x in disc[:6]]
            d["bad"] = bad_disc(disc, today, 180)
        except Exception as ex:
            d.setdefault("research", []); d["bad"] = []
        return d
    with ThreadPoolExecutor(max_workers=6) as ex:
        top = list(ex.map(e, top))
    for d in top:
        if d.get("bad"):
            QBAD[d["code"]] = d["bad"][0]
    top = [d for d in top if not d.get("bad")]
    q_score(top, use_analyst=True)
    for d in top:
        q_story(d)
    return top, data


def quality_run():
    top, data = quality_scan()
    path = os.path.join(DOCS_DATA, "quality.json")
    old = jload(path, {})
    prev = [p["code"] for p in old.get("picks", [])]
    prev_name = {p["code"]: p["name"] for p in old.get("picks", [])}
    rank = {d["code"]: i + 1 for i, d in enumerate(top)}
    byc = {d["code"]: d for d in top}
    dall = {d["code"]: d for d in data}
    keep, out = [], []
    for c in prev:                      # 기존 추천은 상위 20위 안이면 유지 (잦은 교체 방지)
        if c in rank and rank[c] <= 20:
            keep.append(c)
            continue
        if c in QBAD:
            why = "악재 공시: " + QBAD[c][:28]
        elif c in rank:
            why = f"점수 순위 하락 ({rank[c]}위)"
        elif c in dall:
            why = fail_reason(dall[c]) or "점수 순위 하락 (상위 60 밖)"
        else:
            why = "데이터 확인 불가 (시총 5,000억 미만 등)"
        out.append({"code": c, "name": prev_name.get(c, c), "why": why})
    added = []
    for d in top:
        if len(keep) >= 10:
            break
        if d["code"] not in keep:
            keep.append(d["code"])
            added.append(d["name"])
    picks = sorted([byc[c] for c in keep if c in byc], key=lambda d: -d["total"])
    for r, d in enumerate(picks, 1):
        d["rank"] = r
        d["since"] = (old.get("since", {}) or {}).get(d["code"], now_kst().strftime("%Y%m%d"))
    res = {"updated": now_kst().strftime("%Y-%m-%d %H:%M"), "universe": len(data), "picks": picks,
           "more": [{k: d.get(k) for k in ("code", "name", "price", "total", "market")} for d in top if d["code"] not in keep][:20],
           "since": {d["code"]: d["since"] for d in picks}, "check": old.get("check"),
           "changes": old.get("changes", [])}
    if prev and (out or added):
        res["changes"].insert(0, {"d": now_kst().strftime("%Y-%m-%d"), "in": added, "out": out})
        res["changes"] = res["changes"][:30]
        msg = []
        if added:
            msg.append("편입: " + ", ".join(added))
        if out:
            msg.append("제외: " + ", ".join(f"{o['name']}({o['why']})" for o in out))
        push("🔄 우량주 추천 변경", " · ".join(msg), 4, ["arrows_counterclockwise"])
    # 매도 점검 (매수가와 무관한 신호) — TOP10 + 최근 1년 안에 빠진 종목
    try:
        q_sell_checks(res, old, dall)
    except Exception as e:
        print("[우량주 매도 점검 오류]", e)
    jsave(path, res)
    print("[우량주] TOP10:", [(d["name"], d["total"]) for d in picks], "편입", added, "제외", out)
    try:
        dca_build(data)
    except Exception as e:
        print("[적립 오류]", e)


def dca_build(data):
    """2026-12-29 매달 적립: '상승 추세 속 눌림' 순위 + 이번 달 고정 종목 → docs/data/dca.json
    조건: 200일선 위 · 1년 종가 고점 −10~−25% · 3년 흑자 · 부채 150%↓ · 6개월 악재 공시 없음 → 12개월−1개월 상승률 순"""
    path = os.path.join(DOCS_DATA, "dca.json")
    old = jload(path, {})
    today = now_kst().strftime("%Y%m%d")
    ym = today[:6]
    cands = [d for d in data if d.get("above200") and d.get("dd_c") is not None and -25 <= d["dd_c"] <= -10 and q_passes(d)]
    cands.sort(key=lambda d: -(d.get("m121") if d.get("m121") is not None else -999))
    rank = []
    for d in cands:
        if len(rank) >= 10:
            break
        try:
            bad = bad_disc(get_disc(d["code"]), today, 180)
        except Exception:
            bad = []
        if bad:
            continue
        rank.append({"code": d["code"], "name": d["name"], "price": d["price"], "dd": d["dd_c"], "r12": d["r12"],
                     "m121": d["m121"], "market": d.get("market")})
    months = old.get("months", {})
    if ym not in months and ym >= "202701" and len(rank) >= 5:   # 실제 적립은 2027년 1월부터
        months[ym] = {"d": today, "picks": rank}
        push(f"📅 {int(ym[4:])}월 적립 종목",
             "오늘 10시 이후 매수 · 월 80만 원 이상이면 위 5종목, 미만이면 위 3종목\n" +
             "\n".join(f"{k}. {r['name']} {won(r['price'])}" for k, r in enumerate(rank[:5], 1)), 4, ["calendar"])
    new_month = ym not in old.get("months", {}) and ym in months
    if new_month:
        top10 = {r["code"] for r in rank}
        prev = months.get(str(int(ym) - 100))   # 1년 전 같은 달
        if prev:
            out_ = [r["name"] for r in prev["picks"][:5] if r["code"] not in top10]
            in_ = [r["name"] for r in prev["picks"][:5] if r["code"] in top10]
            push(f"🌱 1년 점검: 작년 {int(ym[4:])}월에 산 종목",
                 (f"후보에서 빠짐 → 그 묶음 판매: {', '.join(out_)}\n" if out_ else "") +
                 (f"아직 후보 상위 10 → 계속 보유: {', '.join(in_)}\n" if in_ else "") +
                 "샀던 종목만 해당 · 판 돈은 이번 달 적립에 보태세요", 4, ["seedling"])
        if ym.endswith("12"):
            push("🌱 연말 점검: KODEX 200과 비교", "앱 적립 탭에서 'KODEX 200이었다면'과 내 수익률을 비교해 보세요. 3년 누적으로 계속 뒤지면 지수 적립으로 바꾸는 게 원칙이에요.", 3, ["seedling"])
    months = dict(sorted(months.items())[-36:])
    # 산 적이 있을 수 있는 종목(지난 적립 종목 전부): 회사 문제 점검
    seen = {r["code"]: r["name"] for m in months.values() for r in m["picks"]}
    dall = {d["code"]: d for d in data}
    flags = {}
    for c, nm in seen.items():
        why = []
        d = dall.get(c)
        if d:
            if any(v is not None and v <= 0 for v in (d["op"][-1:] + d["ni"][-1:])):
                why.append("최근 연간 적자")
        try:
            bad = bad_disc(get_disc(c), today, 180)
            if bad:
                why.append("악재 공시: " + bad[0][:30])
        except Exception:
            pass
        if why:
            flags[c] = " · ".join(why)
    for c, w in flags.items():
        if c not in (old.get("flags") or {}):
            push(f"🌱 적립 점검: {seen.get(c, c)}", f"{w}\n적립으로 보유 중이면 원칙대로 전량 판매하세요 (보유하지 않았다면 무시)", 5, ["warning"])
    px = {d["code"]: d["price"] for d in data}
    for c in seen:
        if c not in px:
            try:
                px[c] = get_candles(c, 5)[-1]["c"]
            except Exception:
                pass
    try:
        kc = get_candles("069500", 800)
        kodex = {"d": [x["d"] for x in kc], "c": [x["c"] for x in kc]}
    except Exception:
        kodex = old.get("kodex")
    res = {"updated": now_kst().strftime("%Y-%m-%d %H:%M"), "rank": rank, "months": months, "flags": flags,
           "px": px, "nm": {**{d["code"]: d["name"] for d in data}, **seen}, "kodex": kodex, "cands": len(cands)}
    jsave(path, res)
    print("[적립] 후보", len(cands), "· 순위", [r["name"] for r in rank], "· 점검 표시", flags)


def dca_px():
    """2026-12-29 적립 종목 현재가 (장중 약 10분마다) → docs/data/dcapx.json"""
    D = jload(os.path.join(DOCS_DATA, "dca.json"), {})
    codes = {r["code"] for r in D.get("rank", [])} | {r["code"] for m in (D.get("months") or {}).values() for r in m["picks"]}
    codes |= set(cfg().get("dca_extra") or [])
    if not codes:
        return

    def one(c):
        try:
            j = json.loads(http_get(f"https://m.stock.naver.com/api/stock/{c}/basic", timeout=8, tries=2))
            return c, fnum(j.get("closePrice")), fnum(j.get("fluctuationsRatio"))
        except Exception:
            return c, None, None
    with ThreadPoolExecutor(max_workers=8) as ex:
        R = list(ex.map(one, sorted(codes)))
    px = {c: v for c, v, _ in R if v}
    chg = {c: r for c, v, r in R if v and r is not None}
    jsave(os.path.join(DOCS_DATA, "dcapx.json"), {"updated": now_kst().strftime("%Y-%m-%d %H:%M"), "px": px, "chg": chg})
    print("[적립 현재가]", len(px), "종목")


def q_sig(d, qrows):
    """우량주 매도 점검: 매수가와 무관한 신호 [(등급, 문장)]"""
    out = []
    keys, rows = qrows if qrows else ([], {})
    op = rows.get("영업이익", {}) if rows else {}
    if keys:
        a = op.get(keys[-1])
        if a is not None and a < 0:
            out.append(("sell", f"최근 분기({keys[-1][:4]}.{keys[-1][4:]}) 영업적자 → 매도"))
        elif len(keys) >= 5:
            b = op.get(keys[-5])
            if a is not None and b and b > 0 and a / b - 1 <= -0.3:
                out.append(("warn", f"분기 영업이익 1년 전보다 {(a / b - 1) * 100:.0f}% → 다음 분기도 줄면 절반 매도"))
    if d.get("bad"):
        b0 = d["bad"][0]
        out.append(("sell", "악재 공시: " + (b0 if isinstance(b0, str) else str(b0.get("t", b0)))[:30] + " → 매도"))
    if d.get("above200") is False and (d.get("dd") or 0) < -35:
        out.append(("warn", f"추세 붕괴 (200일선 아래, 고점 대비 {d['dd']:.0f}%)"))
    if d.get("target") and d.get("price") and d["price"] >= d["target"]:
        out.append(("take", "증권사 목표주가 도달"))
    return out


def q_sell_checks(res, old, dall):
    today = now_kst().strftime("%Y%m%d")
    cutoff = (now_kst() - timedelta(days=365)).strftime("%Y-%m-%d")
    dropped = {}
    for ch in res.get("changes", []):
        if ch["d"] < cutoff:
            continue
        for o in ch.get("out", []):
            if o["code"] not in dropped and o["code"] not in {d["code"] for d in res["picks"]}:
                dropped[o["code"]] = {"code": o["code"], "name": o["name"], "why": o["why"], "out": ch["d"]}
    flags = old.get("sell_flags", {})
    newflags = {}
    rows = []
    for d in res["picks"]:
        rows.append(d)
    for c, x in dropped.items():
        d = dall.get(c)
        if d:
            x.update({k: d.get(k) for k in ("price", "above200", "dd", "target", "bad", "ma200", "market")})
        else:
            try:
                ind = Ind(get_candles(c, 260))
                i = len(ind.c) - 1
                ma200 = sum(ind.c[-200:]) / 200
                x.update(price=ind.c[i], above200=ind.c[i] > ma200, dd=round((ind.c[i] / max(ind.h[-250:]) - 1) * 100, 1))
            except Exception:
                pass
        rows.append(x)
    for d in rows:
        try:
            qr = get_fin(d["code"], "quarter")
        except Exception:
            qr = None
        d["checks"] = [list(t) for t in q_sig(d, qr)]
        for g, t in d["checks"]:
            k = f"{d['code']}:{t[:14]}"
            newflags[k] = flags.get(k, today)
            if g == "sell" and k not in flags:
                push(f"🔴 우량주 점검: {d['name']}", f"{t} — 이 종목을 갖고 있다면 매도하세요", 5, ["warning"])
    res["dropped"] = list(dropped.values())
    res["sell_flags"] = newflags


def quality_check():
    """1년 전 시점 데이터로 골랐다면 지금까지 수익은? (검증)"""
    now = now_kst()
    asof_dt = now - timedelta(days=365)
    while asof_dt.weekday() >= 5:
        asof_dt -= timedelta(days=1)
    asof = asof_dt.strftime("%Y%m%d")
    ranked, data = quality_scan(asof)
    def ret(code):
        cs = get_candles(code, 300)
        past = [x for x in cs if x["d"] <= asof]
        return (cs[-1]["c"] / past[-1]["c"] - 1) * 100 if past else None
    top = [(d["name"], ret(d["code"])) for d in ranked[:10]]
    allr = [r for r in (ret(d["code"]) for d in data) if r is not None]
    kospi = get_candles("KOSPI", 300)
    kp = [x for x in kospi if x["d"] <= asof]
    res = {"asof": asof, "top": [{"name": n, "ret": round(r, 1) if r is not None else None} for n, r in top],
           "top_avg": round(sum(r for _, r in top if r is not None) / max(1, sum(1 for _, r in top if r is not None)), 1),
           "all_avg": round(sum(allr) / len(allr), 1) if allr else None,
           "kospi": round((kospi[-1]["c"] / kp[-1]["c"] - 1) * 100, 1) if kp else None,
           "time": now.strftime("%Y-%m-%d")}
    q = jload(os.path.join(DOCS_DATA, "quality.json"), {})
    q["check"] = res
    jsave(os.path.join(DOCS_DATA, "quality.json"), q)
    print("[우량주 검증]", res)



# ═══════════════ 공용 종목 리포트 ═══════════════
def build_report(code, name, mkt, kind="swing", extra=None):
    """스윙/보유 종목용 상세 리포트 (우량주 리포트와 같은 형식)"""
    d = q_fetch(code, name, mkt)
    if not d:
        return None
    try:
        q_enrich(d)
    except Exception:
        d.setdefault("research", [])
    disc = get_disc(code)
    d["disc"] = [{"d": x[0], "t": re.sub(r"^\S+\(주\)\s*", "", x[1])} for x in disc[:6]]
    d["bad"] = bad_disc(disc, now_kst().strftime("%Y%m%d"), 180)
    d["cap"] = CAP.get(code)
    def cagr(a, b, n):
        return ((b / a) ** (1 / n) - 1) * 100 if a and b and a > 0 and b > 0 and n > 0 else None
    n = len(d["sales"]) - 1
    d["g_sales"], d["g_op"] = cagr(d["sales"][0], d["sales"][-1], n), cagr(d["op"][0], d["op"][-1], n)
    d["g_next"] = ((d["op_e"] / d["op"][-1] - 1) * 100) if d.get("op_e") and d["op"][-1] and d["op"][-1] > 0 else None
    q_story(d)
    if d.get("bad"):
        d["risks"].insert(0, "최근 6개월 공시 주의: " + d["bad"][0][:30])
    if kind == "swing" and extra:
        stop_pct, tgt_pct = extra.get("stop_pct", 5), extra.get("target_pct") or ((cfg().get("trail") or [20])[0])
        px = extra.get("price", d["price"])
        d["swing"] = {k: extra.get(k) for k in ("score", "drop", "rebound", "vr", "gc", "upside", "ma5", "ma20", "ma60", "amount")}
        d["swing"].update(entry=px, stop=round(px * (1 - stop_pct / 100)), target=round(px * (1 + tgt_pct / 100)),
                          stop_pct=stop_pct, target_pct=tgt_pct, grade=extra.get("grade"))
        d["plan"] = [f"매수: {px:,.0f}원 근처, 장 마감 전(14:20~15:20) 신호 확인 후",
                     f"손절: {d['swing']['stop']:,}원 (−{stop_pct}%) — 카카오 자동 주문에 미리 걸기",
                     (f"익절: {d['swing']['target']:,}원(+{tgt_pct}%)을 넘으면 앱이 '손절가 올리기' 알림 → 이후 고점 −{(cfg().get('trail') or [0, 10])[1]}%에서 매도 (수익을 길게 가져가기)"
                      if cfg().get("trail") and not cfg().get("target_pct") else f"익절: {d['swing']['target']:,}원 (+{tgt_pct}%) — 카카오 '수익률 팔기' 설정"),
                     (f"시간 정리: {(cfg().get('tstop') or [15, 5])[0]}거래일 안에 +{(cfg().get('tstop') or [15, 5])[1]}%를 못 넘으면 매도 알림 (돈이 오래 묶이지 않게)" if cfg().get("tstop") else "보유 기간 제한 없음"),
                     "데드크로스(5·20일선이 60일선 아래) 알림이 오면 남은 수량 매도",
                     "한 종목에 투자금의 1/3 이상 넣지 않기 (스윙 최대 2종목)"]
    d["kind"] = kind
    for k in ("weekly", "wdates"):
        d[k] = d.get(k, [])[-52:]
    return d


def reports_for(items, s, kind="swing"):
    out = {}

    def f(c):
        try:
            return c["code"], build_report(c["code"], c["name"], c.get("market", ""), kind,
                                           {**c, "stop_pct": s["stop_pct"], "target_pct": s["target_pct"]})
        except Exception as e:
            print("[리포트 오류]", c.get("name"), e)
            return c["code"], None
    with ThreadPoolExecutor(max_workers=6) as ex:
        for code, r in ex.map(f, items):
            if r:
                out[code] = r
    return out



# ═══════════════ 내 계좌 (앱에서 입력한 실제 매매) ═══════════════
MY_PATH = None


def my_path():
    return os.path.join(DOCS_DATA, "my.json")


def stock_name(code):
    try:
        txt = http_get(f"https://fchart.stock.naver.com/sise.nhn?timeframe=day&requestType=0&count=1&symbol={code}", enc="euc-kr")
        m = re.search(r'name="([^"]*)"', txt)
        return m.group(1).replace("&amp;", "&") if m else code
    except Exception:
        return code


def process_inbox(M):
    # 2026-12-17: 예전 판매 기록 손익을 실제 수수료·세금 기준으로 한 번 다시 계산
    for t in M.get("trades") or []:
        if not t.get("net") and t.get("buy") and t.get("sell") and t.get("qty"):
            new = round(net_pnl(t["buy"], t["sell"], t["qty"]))
            M["realized"] = M.get("realized", 0) + new - t.get("pnl", 0)
            t["pnl"], t["net"] = new, 1
            t["ret"] = round(new / (t["buy"] * t["qty"]) * 100, 2)
    msgs = []
    cf = (cfg().get("inbox_url") or "").rstrip("/")
    if cf:   # 2026-12-29: 내 Cloudflare 수신함 (ntfy는 12-16부터 앱 주소 차단)
        try:
            d = json.loads(http_get(cf + "/ops"))
            msgs += [(o["k"], o["m"]) for o in d.get("ops", [])]
            M["inbox_ok"] = now_kst().strftime("%Y-%m-%d %H:%M")
        except Exception as e:
            print("[수신함 오류 CF]", e)
    topic = cfg().get("inbox_topic")
    if topic:
        try:
            for line in http_get(f"https://ntfy.sh/{topic}/json?poll=1&since=all").splitlines():
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("event") == "message":
                    msgs.append((ev.get("id"), ev.get("message", "{}")))
        except Exception as e:
            print("[수신함 오류]", e)
    return apply_ops(M, msgs)


def apply_ops(M, msgs):
    # 2026-12-18: ntfy는 메시지를 12시간만 보관 → 마지막 id가 지워지면 since=id로는 새 메시지를 못 받음(12-16 이후 수신 멈춤).
    #             항상 보관 중인 전부를 받고, 이미 처리한 기록(seen)은 건너뜀
    n = 0
    seen = set(M.setdefault("seen", []))
    for mid, body in msgs:
        try:
            a = json.loads(body)
        except ValueError:
            continue
        if not isinstance(a, dict):
            continue
        cid = str(a.get("id", mid))
        if cid in seen:
            continue
        seen.add(cid)
        M["seen"].append(cid)
        act = a.get("act")
        try:
            if act == "buy":
                code = re.sub(r"\D", "", str(a["code"]))[:6].zfill(6)
                if not any(p["id"] == cid for p in M["positions"]):
                    M["positions"].append({"id": cid, "code": code, "name": a.get("name") or stock_name(code),
                                           "kind": a.get("kind", "swing"), "price": float(a["price"]), "qty": float(a["qty"]),
                                           "date": a.get("date") or now_kst().strftime("%Y-%m-%d")})
            elif act == "edit":
                pos = next((p for p in M["positions"] if p["id"] == a.get("pid")), None)
                if pos:
                    pos["price"], pos["qty"] = float(a["price"]), float(a["qty"])
                    if a.get("date"):
                        pos["date"] = a["date"]
                    for k in ("stop", "target", "trail_on"):
                        pos.pop(k, None)
                    M["flags"] = {k: v for k, v in M.get("flags", {}).items() if not k.startswith(pos["id"] + "-")}
            elif act == "sell":
                pos = next((p for p in M["positions"] if p["id"] == a.get("pid")), None)
                if pos:
                    q = min(float(a.get("qty") or pos["qty"]), pos["qty"])
                    sp = float(a["price"])
                    pnl = net_pnl(pos["price"], sp, q, a.get("fee"))
                    M["trades"].insert(0, {"id": cid, "code": pos["code"], "name": pos["name"], "kind": pos["kind"],
                                           "buy": pos["price"], "sell": sp, "qty": q, "in": pos["date"],
                                           "out": a.get("date") or now_kst().strftime("%Y-%m-%d"), "net": 1,
                                           "pnl": round(pnl), "ret": round(pnl / (pos["price"] * q) * 100, 2)})
                    M["realized"] = M.get("realized", 0) + round(pnl)
                    pos["qty"] -= q
                    if pos["qty"] <= 1e-9:
                        M["positions"] = [p for p in M["positions"] if p["id"] != pos["id"]]
            elif act == "del":
                tid = a.get("target")
                t = next((x for x in M["trades"] if x["id"] == tid), None)
                if t:
                    M["realized"] = M.get("realized", 0) - t["pnl"]
                M["positions"] = [p for p in M["positions"] if p["id"] != tid]
                M["trades"] = [x for x in M["trades"] if x["id"] != tid]
            elif act == "miss":     # 2026-12-17: 단타 후보를 시간외에 못 산 기록 (체결률·성적 비교용)
                ms = M.setdefault("misses", [])
                if not any(x["code"] == a.get("code") and x["date"] == a.get("date") for x in ms):
                    ms.append({"code": a.get("code"), "name": a.get("name"), "price": a.get("price"), "date": a.get("date")})
                M["misses"] = ms[-300:]
            elif act == "ping":
                M["last_ping"] = {"t": now_kst().strftime("%Y-%m-%d %H:%M"), "ua": a.get("ua")}
            elif act == "unmiss":
                M["misses"] = [x for x in M.get("misses", []) if not (x["code"] == a.get("code") and x["date"] == a.get("date"))]
            elif act == "setting":
                M.setdefault("settings", {}).update({k: v for k, v in a.items() if k in ("monthly", "goal")})
            n += 1
        except Exception as e:
            print("[수신함 처리 오류]", a, e)
    M["seen"] = M["seen"][-3000:]
    return n


def long_sell_check(pos, rep, qrows):
    """보유 우량주 매도 판단: [(등급, 문장)]"""
    out = []
    keys, rows = qrows
    if keys:
        op_last = rows.get("영업이익", {}).get(keys[-1])
        if op_last is not None and op_last < 0:
            out.append(("sell", f"최근 분기({keys[-1][:4]}.{keys[-1][4:]}) 영업적자 전환 → 매도 검토"))
        if len(keys) >= 5:
            a, b = rows.get("영업이익", {}).get(keys[-1]), rows.get("영업이익", {}).get(keys[-5])
            if a is not None and b and b > 0 and a / b - 1 <= -0.3:
                out.append(("warn", f"분기 영업이익이 1년 전보다 {(a / b - 1) * 100:.0f}% 감소 → 다음 분기도 줄면 비중 축소"))
    if rep.get("bad"):
        out.append(("sell", "악재 공시: " + rep["bad"][0][:30] + " → 내용 확인 후 매도 검토"))
    if not rep["above200"] and rep["dd"] < -35:
        out.append(("warn", f"추세 붕괴 (200일선 아래, 고점 대비 {rep['dd']:.0f}%) → 비중 축소 검토"))
    gain = (rep["price"] / pos["price"] - 1) * 100
    if rep.get("target") and rep["price"] >= rep["target"] and gain > 30:
        out.append(("take", f"증권사 평균 목표주가 도달 (+{gain:.0f}%) → 1/3 차익실현 고려"))
    if gain >= 100:
        out.append(("take", f"수익 +{gain:.0f}% → 절반 매도로 원금 회수 고려"))
    return out


def update_my(M, s, full=False, hm=0):
    """보유 시세 갱신 + 매도 알림. full=True면 우량주 매도 판단까지(하루 1번)"""
    today = now_kst().strftime("%Y%m%d")
    flags = M.setdefault("flags", {})
    for p in M["positions"]:
        if not p.get("name") or str(p["name"]).isdigit():
            p["name"] = stock_name(p["code"])
        try:
            ind = Ind(get_candles(p["code"], 130))
        except Exception:
            continue
        i = len(ind.c) - 1
        px = ind.c[i]
        p["cur"], p["pct"] = px, round((px / p["price"] - 1) * 100, 2)
        p.pop("cur_src", None)
        # 2026-12-18: 시간외 시세는 카카오(SOR 통합 시세)와 달라 오히려 헷갈려서 쓰지 않음 → 정규장 종가 기준
        p["value"] = round(p["cur"] * p["qty"])
        prev = (p.get("status"), p.get("level"))
        p["status"], p["level"] = "보유", "ok"
        key = lambda t: f"{p['id']}-{t}"
        if p["kind"] == "swing":
            bd = str(p.get("date", "")).replace("-", "")
            since = [k for k in range(len(ind.d)) if ind.d[k] >= bd] or [i]
            p.setdefault("stop", round(p["price"] * (1 - s["stop_pct"] / 100)))
            p["stop"] = max(p["stop"], round(p["price"] * (1 - s["stop_pct"] / 100))) if not p.get("trail_on") else p["stop"]
            prev_hi = max([p["price"]] + [ind.h[k] for k in since if k < i])
            raise_msg = trail_raise(p, prev_hi, s, "price")
            if raise_msg and not flags.get(key("tr%d" % p["stop"])):
                flags[key("tr%d" % p["stop"])] = today
                push(f"🟢 내 종목 손절선 올리기: {p['name']}", raise_msg, 4, ["arrow_up"])
            tgt_pct = s.get("target_pct") or (s.get("trail") or [20])[0]
            p["target"] = round(p["price"] * (1 + tgt_pct / 100))
            stop = p["stop"]
            held = sum(1 for d in ind.d if d > bd)
            ts = s.get("tstop")
            if px <= stop:
                gain = stop > p["price"]
                p["status"], p["level"] = ("추적 손절선 도달 (수익 확정)", "take") if gain else ("손절가 도달", "sell")
                if not flags.get(key("stop%d" % stop)):
                    flags[key("stop%d" % stop)] = today
                    push(f"{'🟢 내 종목 추적 익절' if gain else '🔴 내 종목 손절'}: {p['name']}",
                         f"현재 {px:,.0f}원 ({p['pct']:+.1f}%) · 손절선 {stop:,.0f}원 이탈 → 매도하세요", 5, ["moneybag" if gain else "warning"])
            elif s.get("target_pct") and px >= p["target"]:
                p["status"], p["level"] = "목표가 도달", "take"
                if not flags.get(key("tgt")):
                    flags[key("tgt")] = today
                    push(f"🟢 내 종목 익절: {p['name']}", f"현재 {px:,.0f}원 ({p['pct']:+.1f}%) · 목표가 도달 → 매도하세요", 5, ["moneybag"])
            elif ts and held >= ts[0] and px < p["price"] * (1 + ts[1] / 100):
                p["status"], p["level"] = f"{ts[0]}거래일 지나도 +{ts[1]}% 미만 → 정리", "sell"
                if hm >= 1510 and not flags.get(key("time")):
                    flags[key("time")] = today
                    push(f"⏱ 내 종목 시간 정리: {p['name']}", f"{held}거래일 보유, {p['pct']:+.1f}% · 오래 묶인 돈을 풀어 다음 신호에 쓰세요 → 매도", 5, ["hourglass"])
            elif ind.dead(i):
                p["status"], p["level"] = "데드크로스", "sell"
                if hm >= 1510 and not flags.get(key("dead")):
                    flags[key("dead")] = today
                    push(f"🟠 내 종목 데드크로스: {p['name']}", f"{p['pct']:+.1f}% · 추세가 꺾였어요 → 매도하세요", 5, ["warning"])
            elif ind.ma5[i] < ind.ma20[i]:
                p["status"], p["level"] = "주의: 5일선 < 20일선", "warn"
        elif p["kind"] == "lu":
            p["stop"] = int(p["price"] * 0.93)
            p["target"] = int(p["price"] * 1.15)
            bd = str(p.get("date", "")).replace("-", "")
            held = sum(1 for d in ind.d if d > bd)
            o_today = ind.o[i] if ind.d[i] > bd else None
            if o_today and o_today > p["price"] and held >= 1:      # 2026-12-17: 시초가 플러스면 전량
                p["status"], p["level"] = f"시초가 +{(o_today / p['price'] - 1) * 100:.1f}% — 전량 판매", "take"
                if hm <= 930 and not flags.get(key("gap")):
                    flags[key("gap")] = today
                    push(f"🟢 내 단타 시초가 플러스: {p['name']}", f"시초가 {o_today:,.0f}원 → 규칙대로 지금 전량 매도하세요", 5, ["moneybag"])
            elif px <= p["stop"]:
                p["status"], p["level"] = "손절가(−7%) 도달", "sell"
                if not flags.get(key("stop")):
                    flags[key("stop")] = today
                    push(f"🔴 내 단타 손절: {p['name']}", f"현재 {px:,.0f}원 ({p['pct']:+.1f}%) · 손절가 {p['stop']:,}원 → 매도하세요", 5, ["warning"])
            elif px >= p["target"]:
                p["status"], p["level"] = "+15% 도달 — 전량 판매", "take"
                if not flags.get(key("tgt")):
                    flags[key("tgt")] = today
                    push(f"🟢 내 단타 +15%: {p['name']}", f"현재 {px:,.0f}원 ({p['pct']:+.1f}%) → 전량 매도하세요", 5, ["moneybag"])
            elif held >= 1:
                p["status"], p["level"] = "오늘 15:20 전 전량 정리", "sell"
                if hm >= 1500 and not flags.get(key("time")):
                    flags[key("time")] = today
                    push(f"⏱ 내 단타 정리: {p['name']}", f"{p['pct']:+.1f}% · 15:20 전에 전량 매도하세요", 5, ["hourglass"])
            else:
                p["status"], p["level"] = "다음 거래일: +15% 알림이면 전량 · 아니면 15:20 전 정리", "ok"
        elif p["kind"] == "quality" and full:
            try:
                rep = build_report(p["code"], p["name"], "", "quality")
                qr = get_fin(p["code"], "quarter")
            except Exception as e:
                print("[우량주 점검 오류]", p["name"], e)
                continue
            if not rep:
                continue
            sig = long_sell_check(p, rep, qr)
            p["checks"] = [t for _, t in sig]
            p["status"], p["level"] = ("매도 검토", "sell") if any(g == "sell" for g, _ in sig) else \
                (("일부 차익실현", "take") if any(g == "take" for g, _ in sig) else
                 (("주의", "warn") if sig else ("보유 유지 (실적·추세 이상 없음)", "ok")))
            M.setdefault("reports", {})[p["code"]] = rep
            for g, t in sig:
                k = key(t[:12])
                if not flags.get(k):
                    flags[k] = today
                    em = {"sell": "🔴", "warn": "🟠", "take": "🟢"}[g]
                    push(f"{em} 보유 우량주 점검: {p['name']}", t, 4 if g != "sell" else 5, ["mag"])
            last_q = qr[0][-1] if qr[0] else None
            if last_q and p.get("last_q") and last_q != p["last_q"]:
                a = qr[1].get("영업이익", {}).get(last_q)
                b = qr[1].get("영업이익", {}).get(qr[0][-5]) if len(qr[0]) >= 5 else None
                yoy = f"{(a / b - 1) * 100:+.0f}%" if a is not None and b and b > 0 else "-"
                push(f"📢 실적 발표: {p['name']}", f"{last_q[:4]}.{last_q[4:]} 분기 영업이익 {a:,.0f}억 (1년 전 대비 {yoy})", 4, ["loudspeaker"])
            p["last_q"] = last_q
        elif p["kind"] == "quality":
            if prev[0]:
                p["status"], p["level"] = prev
            else:
                p["status"], p["level"] = "점검 대기 (매일 10:40 실적·추세 점검)", "ok"
    # 요약
    cost = sum(p["price"] * p["qty"] for p in M["positions"])
    val = sum(p.get("value", p["price"] * p["qty"]) for p in M["positions"])
    M["summary"] = {"cost": round(cost), "value": round(val), "unreal": round(val - cost), "realized": M.get("realized", 0),
                    "by_kind": {k: round(sum(p.get("value", 0) for p in M["positions"] if p["kind"] == k)) for k in ("swing", "lu", "quality", "etf")}}
    # 월별 실현손익
    mon = {}
    for t in M["trades"]:
        m = t["out"][:7]
        mon[m] = mon.get(m, 0) + t["pnl"]
    M["monthly_pnl"] = dict(sorted(mon.items())[-12:])


def my_run(full=False, hm=0):
    s = cfg()
    M = jload(my_path(), {})
    for k, v in (("positions", []), ("trades", []), ("realized", 0)):
        M.setdefault(k, v)
    n = process_inbox(M)
    update_my(M, s, full, hm)
    M["updated"] = now_kst().strftime("%Y-%m-%d %H:%M")
    jsave(my_path(), M)
    print(f"[내 계좌] 입력 {n}건 처리, 보유 {len(M['positions'])}")
    return M


# ═══════════════ 점검 · 브리핑 ═══════════════
def health_alert(key, msg):
    hp = os.path.join(DOCS_DATA, "health.json")
    H = jload(hp, {})
    today = now_kst().strftime("%Y%m%d")
    if H.get(key) == today:
        return
    H[key] = today
    H.setdefault("log", []).insert(0, {"t": now_kst().strftime("%m-%d %H:%M"), "m": msg})
    H["log"] = H["log"][:30]
    jsave(hp, H)
    push("⚠️ 앱 점검 필요", msg, 5, ["rotating_light"])


def light_txt(l):
    return {"green": "🟢매수가능", "yellow": "🟡신중", "red": "🔴쉬기"}.get(l, "🟡신중")


def inbox_run():
    now = now_kst()
    hm = now.hour * 100 + now.minute
    if MODE == "inbox" and now.weekday() < 5 and 900 <= hm < 1530:
        st = jload(os.path.join(DOCS_DATA, "state.json"), {})
        if st.get("updated"):
            last = datetime.strptime(st["updated"], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
            if (now - last).total_seconds() > 40 * 60:
                health_alert("stale", f"장중 감시가 {int((now - last).total_seconds() // 60)}분째 멈춰 있어요. 자동 복구를 기다리는 중입니다.")
        return
    M = my_run(full=False, hm=hm)
    st = jload(os.path.join(DOCS_DATA, "state.json"), {})
    # 감시 멈춤 점검 (평일 장중인데 1시간 10분 넘게 갱신 없음)
    if now.weekday() < 5 and 1010 <= hm <= 1530 and st.get("updated"):
        last = datetime.strptime(st["updated"], "%Y-%m-%d %H:%M").replace(tzinfo=KST)
        if (now - last).total_seconds() > 70 * 60:
            health_alert("stale", f"장중 감시가 {int((now - last).total_seconds() // 60)}분째 멈춰 있어요. GitHub 실행이 지연되거나 오류일 수 있습니다.")
    # 아침 브리핑 (평일 08:30~09:20, 하루 1번)
    flags = st.setdefault("flags", {})
    today = now.strftime("%Y%m%d")
    if now.weekday() < 5 and 800 <= hm <= 1200 and flags.get("brief") != today:
        flags["brief"] = today
        mk = st.get("market", {})
        P = st.get("positions", [])
        pos_txt = " · ".join(f"{p['name']} {p.get('pct', 0):+.1f}%" for p in P) or "없음"
        mine = M.get("positions", [])
        todo = ["14:20 이후 매수 신호 확인"]
        if now.day <= 7 and jload(os.path.join(DOCS_DATA, "long.json"), {}).get("flags", {}).get("month") != now.strftime("%Y%m"):
            todo.append("이번 달 장기 적립")
        msg = (f"시장(어제 종가): 코스피 {light_txt(mk.get('kospi', {}).get('light'))} · 코스닥 {light_txt(mk.get('kosdaq', {}).get('light'))}\n"
               f"스윙 모델 {len(P)}/{cfg()['slots']}: {pos_txt}\n"
               f"내 계좌 보유 {len(mine)}종목 · 평가손익 {M.get('summary', {}).get('unreal', 0):+,}원\n"
               f"오늘 할 일: " + ", ".join(todo))
        jsave(os.path.join(DOCS_DATA, "state.json"), st)
        try:
            market_brief("morning")
        except Exception as e:
            print("[아침 브리핑 오류]", e)
        push("📋 오늘 할 일", msg, 3, ["sunrise"])


def pattern_watch():
    """기록이 쌓인 요소 중 성적 차이가 뚜렷한 것을 찾아 알림 (같은 발견은 1번만). docs/data/patterns.json"""
    path = os.path.join(DOCS_DATA, "patterns.json")
    P = jload(path, {"sent": {}, "found": []})
    st = jload(os.path.join(DOCS_DATA, "state.json"), {})
    lu = jload(os.path.join(DOCS_DATA, "lu.json"), {})
    groups = {}

    def add(fac, k, r):
        groups.setdefault(fac, {}).setdefault(k, []).append(r)
    for h in st.get("history", []):
        c, r = h.get("ctx") or {}, h.get("ret")
        if r is None:
            continue
        if c.get("ind_rank"):
            add("스윙 · 업종 대장주", "대장주(1~2위)" if c["ind_rank"] <= 2 else "대장주 아님", r)
        if c.get("frg5") is not None:
            add("스윙 · 외국인 5일", "외국인 순매수" if c["frg5"] > 0 else "외국인 순매도", r)
        if c.get("org5") is not None:
            add("스윙 · 기관 5일", "기관 순매수" if c["org5"] > 0 else "기관 순매도", r)
        if c.get("news3") is not None:
            add("스윙 · 최근 뉴스", "뉴스 있음" if c["news3"] else "뉴스 없음", r)
    for h in lu.get("cand_hist", []):
        if h.get("ret_close") is not None:
            add("단타 · 재료", h.get("cat", "재료 불명"), h["ret_close"] - 0.3)
    found = []
    for fac, g in groups.items():
        ks = [(k, v) for k, v in g.items() if len(v) >= 10]
        if len(ks) < 2:
            continue
        ks.sort(key=lambda kv: -sum(kv[1]) / len(kv[1]))
        (kb, vb), (kw, vw) = ks[0], ks[-1]
        ab, aw = sum(vb) / len(vb), sum(vw) / len(vw)
        wb, ww = sum(1 for x in vb if x > 0) / len(vb) * 100, sum(1 for x in vw if x > 0) / len(vw) * 100
        if ab - aw >= 3 and wb - ww >= 10:
            msg = f"{fac}: '{kb}' 평균 {ab:+.1f}%(승률 {wb:.0f}%, {len(vb)}회) vs '{kw}' 평균 {aw:+.1f}%(승률 {ww:.0f}%, {len(vw)}회)"
            found.append(msg)
            key = f"{fac}|{kb}|{len(vb) // 10}"
            if key not in P["sent"]:
                P["sent"][key] = now_kst().strftime("%Y-%m-%d")
                push("🔎 패턴 후보 발견", msg + " → Claude에게 '패턴 검토해 줘'라고 말씀하세요", 4, ["mag"])
    P["found"] = found
    P["groups"] = {fac: {k: {"n": len(v), "avg": round(sum(v) / len(v), 2)} for k, v in g.items()} for fac, g in groups.items()}
    P["updated"] = now_kst().strftime("%Y-%m-%d %H:%M")
    jsave(path, P)
    print("[패턴]", found or "아직 뚜렷한 차이 없음 (각 그룹 10회 이상 필요)")


def weekly_report():
    now = now_kst()
    wk = (now - timedelta(days=7)).strftime("%Y%m%d")
    st = jload(os.path.join(DOCS_DATA, "state.json"), {})
    H = [h for h in st.get("history", []) if h.get("out", "") >= wk]
    wins = sum(1 for h in H if h["pnl"] > 0)
    M = jload(my_path(), {})
    T = [t for t in M.get("trades", []) if t["out"].replace("-", "") >= wk]
    bt = jload(os.path.join(DOCS_DATA, "backtest.json"), {})
    cur = next((c for c in bt.get("combos", []) if c.get("stop") == cfg()["stop_pct"] and c.get("target") == cfg()["target_pct"]), {})
    q = jload(os.path.join(DOCS_DATA, "quality.json"), {})
    ch = [c for c in q.get("changes", []) if c["d"].replace("-", "") >= wk]
    msg = (f"스윙 모델: 매도 {len(H)}회 (수익 {wins}회) · 실현 {sum(h['pnl'] for h in H):+,}원 · 누적 {st.get('realized', 0):+,}원\n"
           f"내 계좌: 매도 {len(T)}회 · 실현 {sum(t['pnl'] for t in T):+,}원 · 누적 {M.get('realized', 0):+,}원\n"
           f"우량주 추천 변경 {len(ch)}회\n"
           f"전략 재검증: 현재 규칙 총 {cur.get('total', '-')}% · 최대낙폭 {cur.get('mdd', '-')}%")
    push("📊 주간 리포트", msg, 3, ["bar_chart"])
    print("[주간 리포트]", msg)



# ═══════════════ 시장 브리핑 (아침·장 마감) ═══════════════
def jget(url):
    return json.loads(http_get(url))


def pct_s(v):
    try:
        return f"{float(v):+.2f}%"
    except (TypeError, ValueError):
        return "-"


def market_brief(kind="close"):
    now = now_kst()
    B = {"kind": kind, "time": now.strftime("%Y-%m-%d %H:%M")}
    # 국내 지수 + 투자자별 매매
    dom = []
    for code, nm in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
        try:
            b = jget(f"https://m.stock.naver.com/api/index/{code}/basic")
            it = jget(f"https://m.stock.naver.com/api/index/{code}/integration")
            hi = info_val(it.get("totalInfos"), "highPriceOf52Weeks")
            c = fnum(b.get("closePrice"))
            tr = jget(f"https://m.stock.naver.com/api/index/{code}/trend")
            dom.append({"name": nm, "close": c, "chg": fnum(b.get("fluctuationsRatio")),
                        "hi52": hi, "dd": round((c / hi - 1) * 100, 1) if c and hi else None,
                        "foreign": fnum(str(tr.get("foreignValue", "")).replace("+", "")),
                        "inst": fnum(str(tr.get("institutionalValue", "")).replace("+", "")),
                        "indiv": fnum(str(tr.get("personalValue", "")).replace("+", ""))})
        except Exception as e:
            print("[브리핑 지수 오류]", code, e)
    B["domestic"] = dom
    # 미국 지수
    us = []
    for code, nm in ((".INX", "S&P500"), (".IXIC", "나스닥"), (".DJI", "다우")):
        try:
            b = jget(f"https://api.stock.naver.com/index/{code}/basic")
            us.append({"name": nm, "close": fnum(b.get("closePrice")), "chg": fnum(b.get("fluctuationsRatio"))})
        except Exception as e:
            print("[브리핑 미국 오류]", code, e)
    B["us"] = us
    # 환율
    try:
        r = jget("https://m.stock.naver.com/front-api/marketIndex/productDetail?category=exchange&reutersCode=FX_USDKRW")["result"]
        B["fx"] = {"usd": fnum(r.get("closePrice")), "chg": fnum(r.get("fluctuationsRatio"))}
    except Exception as e:
        print("[브리핑 환율 오류]", e)
    # 업종·테마
    try:
        g = jget("https://m.stock.naver.com/api/stocks/industry?page=1&pageSize=100")["groups"]
        g = sorted(g, key=lambda x: -(fnum(x.get("changeRate")) or 0))
        B["ind_up"] = [{"name": x["name"], "chg": fnum(x["changeRate"]), "up": x.get("riseCount"), "n": x.get("totalCount")} for x in g[:5]]
        B["ind_dn"] = [{"name": x["name"], "chg": fnum(x["changeRate"]), "up": x.get("riseCount"), "n": x.get("totalCount")} for x in g[-5:][::-1]]
        B["breadth"] = {"up": sum(x.get("riseCount", 0) for x in g), "down": sum(x.get("fallCount", 0) for x in g)}
    except Exception as e:
        print("[브리핑 업종 오류]", e)
    try:
        t = jget("https://m.stock.naver.com/api/stocks/theme?page=1&pageSize=6")["groups"]
        B["themes"] = [{"name": x["name"], "chg": fnum(x["changeRate"])} for x in t[:6]]
    except Exception as e:
        print("[브리핑 테마 오류]", e)
    # 급등 종목
    tops = []
    for mk in ("KOSPI", "KOSDAQ"):
        try:
            for x in jget(f"https://m.stock.naver.com/api/stocks/up/{mk}?page=1&pageSize=4")["stocks"]:
                tops.append({"name": x["stockName"], "code": x["itemCode"], "chg": fnum(x["fluctuationsRatio"]),
                             "amt": x.get("accumulatedTradingValueKrwHangeul")})
        except Exception:
            pass
    B["top_up"] = tops
    # 주요 뉴스
    try:
        n = jget("https://m.stock.naver.com/front-api/news/category?category=mainnews&page=1&pageSize=8")["result"]
        B["news"] = [{"t": x.get("titleFull") or x.get("title"), "o": x.get("officeName"), "d": x.get("datetime", "")[:12],
                      "b": (x.get("body") or "")[:90], "u": f"https://n.news.naver.com/mnews/article/{x.get('officeId')}/{x.get('articleId')}"} for x in n]
    except Exception as e:
        print("[브리핑 뉴스 오류]", e)
        B["news"] = []
    # 내 관심 종목 뉴스 (모델 보유 + 내 보유 + 오늘 추천)
    st = jload(os.path.join(DOCS_DATA, "state.json"), {})
    M = jload(my_path(), {})
    watch = {}
    for x in st.get("positions", []) + M.get("positions", []) + st.get("picks", [])[:3]:
        watch.setdefault(x["code"], x["name"])
    sn = []
    for code, nm in list(watch.items())[:10]:
        try:
            j = jget(f"https://m.stock.naver.com/api/news/stock/{code}?pageSize=2")
            for grp in j[:2]:
                for it in grp.get("items", [])[:1]:
                    sn.append({"name": nm, "code": code, "t": it.get("titleFull") or it.get("title"), "o": it.get("officeName"),
                               "d": it.get("datetime", "")[:12], "u": it.get("mobileNewsUrl")})
        except Exception:
            pass
    B["stock_news"] = sn
    # 요약 문장 (데이터 기반 규칙)
    S = []
    ks = next((d for d in dom if d["name"] == "코스피"), None)
    if ks:
        mood = "강한 상승" if ks["chg"] >= 1.5 else "상승" if ks["chg"] > 0.3 else "보합" if ks["chg"] > -0.3 else "하락" if ks["chg"] > -1.5 else "급락"
        S.append(f"코스피 {ks['close']:,.2f} ({pct_s(ks['chg'])}) {mood}." + (f" 1년 최고점보다 {ks['dd']}% 낮은 하락장 구간." if ks.get("dd") is not None and ks["dd"] <= -20 else ""))
        if ks.get("foreign") is not None:
            f = ks["foreign"]
            S.append(f"외국인 {'순매수' if f > 0 else '순매도'} {abs(f):,.0f}억, 기관 {ks['inst']:+,.0f}억, 개인 {ks['indiv']:+,.0f}억.")
    if us:
        S.append("미국 증시(최근 거래일): " + ", ".join(f"{u['name']} {pct_s(u['chg'])}" for u in us) + ".")
    if B.get("fx"):
        S.append(f"원·달러 환율 {B['fx']['usd']:,.1f}원 ({pct_s(B['fx']['chg'])}).")
    if B.get("ind_up"):
        S.append("강한 업종: " + ", ".join(f"{x['name']}({pct_s(x['chg'])})" for x in B["ind_up"][:3]) +
                 " / 약한 업종: " + ", ".join(f"{x['name']}({pct_s(x['chg'])})" for x in B.get("ind_dn", [])[:3]) + ".")
    lights = {k: v.get("light") for k, v in (st.get("market") or {}).items()}
    act = []
    b60 = st.get("breadth60")
    if b60 is not None and b60 < cfg().get("breadth60_min", 40):
        act.append(f"시장 폭 약함(60일선 위 종목 {b60:.0f}%) → 스윙 신규 매수는 쉬고, 보유 종목 손절 규칙만 지키기")
    elif "red" in lights.values():
        act.append("시장 신호등 빨강 → 스윙 신규 매수는 쉬고, 보유 종목 손절 규칙만 지키기")
    elif "green" in lights.values():
        act.append("시장 신호등 초록 → 14:20 이후 매수 신호 확인")
    else:
        act.append("시장 신호등 노랑 → 신호가 나와도 비중을 줄여 신중하게")
    L = jload(os.path.join(DOCS_DATA, "long.json"), {})
    dips = [c["name"].replace("TIGER ", "") for c in L.get("core", []) if c.get("level", 0) >= 20]
    if dips:
        act.append("코어 ETF 추가 매수 기회: " + ", ".join(dips) + " (고점 대비 −20% 이상)")
    if st.get("paused"):
        act.append("연속 손절 브레이크 작동 중 → 새 매수 쉬기")
    B["summary"], B["actions"] = S, act
    path = os.path.join(DOCS_DATA, "brief.json")
    old = jload(path, {})
    old[kind] = B
    old["latest"] = kind
    jsave(path, old)
    title = "🌅 아침 시장 브리핑" if kind == "morning" else "📰 장 마감 브리핑"
    push(title, " ".join(S[:3]) + "\n👉 " + " / ".join(act), 3, ["newspaper"])
    print("[브리핑]", kind, S, act)


MODE = sys.argv[1] if len(sys.argv) > 1 else "tick"
def _run_mode(mode):
    if False:
        pass
    elif mode in ("backtest", "stopgrid", "maxgrid", "brakegrid", "longrun", "exitgrid", "sysgrid"):
        backtest()
    elif mode == "diag":
        for u in ["https://finance.naver.com/sise/sise_market_sum.nhn?sosok=0&page=1",
                  "https://finance.naver.com/sise/sise_market_sum.naver?sosok=0&page=1",
                  "https://fchart.stock.naver.com/sise.nhn?timeframe=day&requestType=0&count=3&symbol=005930",
                  "https://m.stock.naver.com/api/stocks/marketValue/KOSPI?page=1&pageSize=5"]:
            try:
                req = urllib.request.Request(u, headers=UA)
                with urllib.request.urlopen(req, timeout=15) as r:
                    b = r.read()
                    print("OK", r.status, u, len(b))
                    t = b.decode("cp949", errors="replace")
                    i = t.find("code=")
                    print("  sample:", re.sub(r"\s+", " ", t[max(0, i - 200):i + 300] if i >= 0 else t[:400]))
            except Exception as e:
                print("FAIL", u, repr(e))
    elif mode == "diag2":
        urls = ["https://m.stock.naver.com/api/stock/005930/integration",
                "https://m.stock.naver.com/api/stock/005930/finance/annual",
                "https://m.stock.naver.com/api/stock/005930/finance/quarter",
                "https://m.stock.naver.com/api/stock/005930/basic",
                "https://m.stock.naver.com/api/stock/005930/disclosure?pageSize=5&page=1",
                "https://m.stock.naver.com/api/stock/005930/disclosures?pageSize=5&page=1",
                "https://api.stock.naver.com/stock/005930/disclosure?pageSize=5",
                "https://finance.naver.com/item/news_notice.naver?code=005930",
                "https://m.stock.naver.com/api/stocks/marketValue/KOSDAQ?page=1&pageSize=1",
                "https://kind.krx.co.kr/disclosure/searchtotalinfo.do",
                "https://opendart.fss.or.kr/api/list.json"]
        for u in urls:
            try:
                req = urllib.request.Request(u, headers=UA)
                with urllib.request.urlopen(req, timeout=15) as r:
                    b = r.read()
                    ct = r.headers.get("Content-Type", "")
                    enc = "cp949" if ("euc-kr" in ct.lower() or "finance.naver.com" in u) else "utf-8"
                    t = re.sub(r"\s+", " ", b.decode(enc, errors="replace"))
                    i = t.find("공시")
                    print("=== OK", r.status, u, len(b), ct)
                    print(t[:1800])
                    if i > 1800: print("  ...공시 근처:", t[i-300:i+600])
            except Exception as e:
                print("=== FAIL", u, repr(e))
    elif mode == "diag3":
        for code in ("005930", "196170"):
            for per in ("annual", "quarter"):
                j = json.loads(http_get(f"https://m.stock.naver.com/api/stock/{code}/finance/{per}"))
                fi = j.get("financeInfo") or {}
                print("===", code, per, [t["key"] + ("E" if t.get("isConsensus") == "Y" else "") for t in fi.get("trTitleList", [])])
                for row in fi.get("rowList", []):
                    print("   ", row["title"], {k: v.get("value") for k, v in row["columns"].items()})
        for ps, pg in ((100, 1), (100, 3), (50, 10)):
            try:
                d = json.loads(http_get(f"https://m.stock.naver.com/api/stock/005930/disclosure?pageSize={ps}&page={pg}"))
                print("=== disclosure", ps, pg, len(d), d[0]["datetime"] if d else "", d[-1]["datetime"] if d else "")
            except Exception as e:
                print("=== disclosure FAIL", ps, pg, e)
    elif mode == "diag4":
        for u in ["https://finance.naver.com/api/sise/etfItemList.nhn",
                  "https://m.stock.naver.com/api/stocks/etf?page=1&pageSize=5",
                  "https://m.stock.naver.com/api/stocks/marketValue/ETF?page=1&pageSize=3"]:
            try:
                t = http_get(u, enc="cp949" if "finance.naver.com" in u else "utf-8")
                print("=== OK", u, len(t)); print(re.sub(r"\s+", " ", t[:1500]))
            except Exception as e:
                print("=== FAIL", u, e)
        for code in ("133690", "360750", "458730", "379800", "381170", "091160"):
            cs = get_candles(code, 3000)
            txt = http_get(f"https://fchart.stock.naver.com/sise.nhn?timeframe=day&requestType=0&count=1&symbol={code}", enc="euc-kr")
            nm = re.search(r'name="([^"]*)"', txt)
            print("=== ETF", code, nm.group(1) if nm else "", len(cs), cs[0]["d"] if cs else "", cs[-1]["c"] if cs else "")
    elif mode == "long":
        long_tick(force=True)
    elif mode in ("longtest", "longgrid"):
        long_backtest()
    elif mode == "diag5":
        for u in ["https://m.stock.naver.com/api/stock/005930/basic",
                  "https://m.stock.naver.com/api/stock/005930/overview",
                  "https://m.stock.naver.com/api/stock/005930/companyInfo",
                  "https://m.stock.naver.com/api/stock/005930/industry",
                  "https://m.stock.naver.com/api/stock/005930/integration"]:
            try:
                t = http_get(u)
                j = json.loads(t)
                print("=== OK", u, len(t))
                if isinstance(j, dict):
                    for k, v in j.items():
                        print("   ", k, ":", re.sub(r"\s+", " ", json.dumps(v, ensure_ascii=False))[:400])
            except Exception as e:
                print("=== FAIL", u, e)
    elif mode == "dcapx":
        dca_px()
    elif mode == "quality":
        quality_run()
    elif mode == "qcheck":
        quality_check()
    elif mode == "inbox":
        inbox_run()
    elif mode == "market":
        import market
        market.market_run(force=True)
    elif mode == "lu":
        import lu
        lu.lu_run(force=True)
    elif mode == "us":
        import us
        us.us_run(force=True)
    elif mode == "diag_inbox":
        topic = cfg().get("inbox_topic")
        try:
            req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=json.dumps({"act": "ping", "id": "srvtest", "ua": "server"}).encode(), method="POST",
                                         headers={"User-Agent": "Mozilla/5.0", "Origin": "https://jwkmlove0504-sketch.github.io"})
            with urllib.request.urlopen(req, timeout=20) as r:
                print("[수신함] 서버에서 보내기 시험:", r.status, r.read()[:300].decode(errors="replace"))
                print("  응답 헤더 CORS:", r.headers.get("Access-Control-Allow-Origin"))
        except Exception as e:
            print("[수신함] 서버에서 보내기 실패:", e, getattr(e, "read", lambda: b"")()[:300])
        import urllib.parse as _up
        msg = _up.quote('{"act":"ping","id":"srvtest3","ua":"img-get"}')
        for lab, url, hd in (("GET publish 헤더 없음(Referer 없음)", f"https://ntfy.sh/{topic}/publish?message={msg}", {"User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/131 Mobile"}),
                             ("GET publish + Referer(github.io)", f"https://ntfy.sh/{topic}/publish?message={msg}", {"Referer": "https://jwkmlove0504-sketch.github.io/swing-app/", "User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/131 Mobile"}),
                             ("POST Origin example.com", f"https://ntfy.sh/{topic}", {"Origin": "https://example.com"}),
                             ("POST Origin github.io (다른 주제)", f"https://ntfy.sh/swing-test-{int(time.time())}", {"Origin": "https://jwkmlove0504-sketch.github.io"})):
            try:
                req = urllib.request.Request(url, data=None if "GET" in lab else b'{"act":"ping","id":"t4"}', method="GET" if "GET" in lab else "POST", headers=hd)
                with urllib.request.urlopen(req, timeout=20) as r:
                    print("[수신함] 시험", lab, r.status)
            except Exception as e:
                print("[수신함] 시험 실패", lab, e, getattr(e, "read", lambda: b"")()[:150])
        time.sleep(3)
        for hd in ({}, {"User-Agent": "curl/8.5.0"}, {"User-Agent": "Mozilla/5.0 (Linux; Android 14) Chrome/131 Mobile"}):
            try:
                req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=b'{"act":"ping","id":"srvtest2","ua":"server"}', method="POST", headers=hd)
                with urllib.request.urlopen(req, timeout=20) as r:
                    print("[수신함] 보내기", hd, r.status)
            except Exception as e:
                print("[수신함] 보내기 실패", hd, e, getattr(e, "read", lambda: b"")()[:200])
        try:
            print("[수신함] 받기(푸시 주제)", http_get(f"https://ntfy.sh/{cfg().get('ntfy_topic')}/json?poll=1&since=12h").count("\n"), "개")
        except Exception as e:
            print("[수신함] 받기 실패", e)
        try:
            txt = http_get(f"https://ntfy.sh/{topic}/json?poll=1&since=all")
            L = [l for l in txt.splitlines() if l.strip()]
            print("[수신함] 메시지", len(L))
            for l in L[-15:]:
                ev = json.loads(l); m = ev.get("message", "")
                print("  ", datetime.fromtimestamp(ev.get("time", 0), KST).strftime("%m-%d %H:%M"), m[:160])
        except Exception as e:
            print("[수신함 오류]", e)
    elif mode == "diag_code":
        c = os.environ.get("DIAG_CODE", "259960")
        for u in [f"https://m.stock.naver.com/api/stock/{c}/basic", f"https://polling.finance.naver.com/api/realtime/domestic/stock/{c}"]:
            try:
                t = http_get(u); print("===", u)
                j = json.loads(t); d = (j.get("datas") or [j])[0]
                for k, v in d.items():
                    if isinstance(v, (dict, list)) or "rice" in k or "Price" in k or "nxt" in k.lower() or "over" in k.lower():
                        print("  ", k, json.dumps(v, ensure_ascii=False)[:600])
            except Exception as e:
                print("FAIL", e)
        try:
            print("=== candles", get_candles(c, 3))
        except Exception as e:
            print("FAIL candles", e)
    elif mode == "luprecheck":
        import lu
        lu.pre_run(dry=True)
    elif mode == "lufast":
        # 15:12~15:35 1분마다: 15:15 예비 후보 → 15:31 확정 후보 (시간외 종가는 먼저 주문한 순서라 빨리 알려야 함)
        import lu
        lu.pre_run()
        lu.lu_run()
    elif mode == "session":
        hm = now_kst().hour * 100 + now_kst().minute
        if not is_krx_day():
            print("[휴장일] 오늘은 거래소 휴장 — 감시·알림 쉼")
            return
        try:
            import us
            us.us_run()          # 하루 1번 (미국 종가 기준, 아침에 알림 → 밤에 예약 주문)
        except Exception as e:
            print("[미국 오류]", e)
        if hm < 900:
            inbox_run()
        else:
            tick()
            try:
                import lu
                lu.pre_run()      # 15:12~15:30 예비 후보
                lu.lu_run()       # 15:31 이후 1번: 익일 상한가 후보 / 다음날 15:05 정리 알림
                lu.retry_run()    # 16:00 이후 1번: 못 샀으면 시간외 단일가로 다시 주문
            except Exception as e:
                print("[단타 오류]", e)
            try:
                dca_px()              # 적립 종목 현재가
            except Exception as e:
                print("[적립 현재가 오류]", e)
            try:
                import market
                market.market_run()   # 15:35 이후 1번: 시장 분석
            except Exception as e:
                print("[시장 분석 오류]", e)
            try:
                import corp
                corp.corp_run()       # 추천·보유 종목 기업정보·뉴스 (30분마다)
            except Exception as e:
                print("[기업정보 오류]", e)
            try:
                import pmlog
                pmlog.run()       # 🧪 14:00 급등주 실험 기록 · 장 마감 뒤 채점
            except Exception as e:
                print("[2시 실험 오류]", e)
            if hm >= 1540:
                try:
                    import minlog
                    minlog.run()      # 단타 후보 다음날 분봉 기록 (하루 1번)
                except Exception as e:
                    print("[분봉 기록 오류]", e)
            if hm <= 1200:      # 아침 브리핑이 아직이면 (예약 지연 대비)
                inbox_run()
    elif mode == "pm":
        import pmlog
        pmlog.run()
    elif mode == "corp":
        import corp
        corp.corp_run(force=True)
    elif mode == "my":
        my_run(full=True, hm=1100)
    elif mode == "weekly":
        weekly_report()
        try:
            pattern_watch()
        except Exception as e:
            print("[패턴 오류]", e)
    elif mode == "patterns":
        pattern_watch()
    elif mode == "diag6":
        urls = ["https://m.stock.naver.com/api/index/KOSPI/basic",
                "https://m.stock.naver.com/api/index/KOSPI/integration",
                "https://m.stock.naver.com/api/index/KOSPI/trend",
                "https://api.stock.naver.com/index/.INX/basic",
                "https://api.stock.naver.com/index/.IXIC/basic",
                "https://m.stock.naver.com/front-api/marketIndex/productDetail?category=exchange&reutersCode=FX_USDKRW",
                "https://m.stock.naver.com/api/news/mainnews?page=1&pageSize=5",
                "https://m.stock.naver.com/api/news/list?category=mainnews&page=1&pageSize=5",
                "https://m.stock.naver.com/front-api/news/category?category=mainnews&page=1&pageSize=5",
                "https://m.stock.naver.com/api/news/stock/005930?pageSize=3",
                "https://m.stock.naver.com/api/stocks/up/KOSPI?page=1&pageSize=3",
                "https://m.stock.naver.com/api/stocks/industry?page=1&pageSize=3",
                "https://m.stock.naver.com/api/stocks/theme?page=1&pageSize=3",
                "https://finance.naver.com/sise/sise_group.naver?type=upjong",
                "https://m.stock.naver.com/front-api/news/list?category=flashnews&page=1&pageSize=5"]
        for u in urls:
            try:
                t = http_get(u, enc="cp949" if "finance.naver.com" in u else "utf-8")
                print("=== OK", u, len(t)); print(re.sub(r"\s+", " ", t[:900]))
            except Exception as e:
                print("=== FAIL", u, e)
    elif mode == "diag_data":
        urls = ["https://m.stock.naver.com/api/stock/005930/trend?pageSize=60",
                "https://m.stock.naver.com/api/stock/005930/trend?pageSize=200&bizdate=20220103",
                "https://m.stock.naver.com/api/stocks/industry?page=1&pageSize=5",
                "https://m.stock.naver.com/api/stocks/industry/278?page=1&pageSize=5",
                "https://finance.naver.com/item/frgn.naver?code=005930&page=60",
                "https://m.stock.naver.com/api/stock/005930/disclosure?pageSize=100&page=20",
                "https://m.stock.naver.com/api/stock/005930/basic",
                "https://api.stock.naver.com/chart/domestic/item/005930/day?startDateTime=202001010000&endDateTime=202001310000"]
        for u in urls:
            try:
                t = http_get(u, enc="cp949" if "finance.naver.com" in u else "utf-8")
                print("=== OK", u, len(t)); print(re.sub(r"\s+", " ", t[:700]))
            except Exception as e:
                print("=== FAIL", u, e)
    elif mode == "diag_min":
        c = "294570"
        for u in [f"https://fchart.stock.naver.com/sise.nhn?symbol={c}&timeframe=minute&count=3000&requestType=0",
                  f"https://api.stock.naver.com/chart/domestic/item/{c}/minute?startDateTime=202512010900&endDateTime=202512011530",
                  f"https://api.stock.naver.com/chart/domestic/item/{c}/minute?startDateTime=202611020900&endDateTime=202611021530",
                  f"https://api.stock.naver.com/chart/domestic/item/{c}/minute?startDateTime=202612150900&endDateTime=202612151530",
                  f"https://api.stock.naver.com/chart/domestic/item/{c}/minute5?startDateTime=202606010900&endDateTime=202606011530",
                  f"https://m.stock.naver.com/front-api/external/chart/domestic/info?symbol={c}&requestType=1&startTime=20251201&endTime=20251202&timeframe=minute"]:
            try:
                t = http_get(u)
                print("=== OK", u, len(t)); print(t[:300].replace("\n", " ")); print("...", t[-300:].replace("\n", " "))
            except Exception as e:
                print("=== FAIL", u, e)
    elif mode == "diag_corp":
        c = "294570"
        try:
            j = json.loads(http_get(f"https://m.stock.naver.com/api/stock/{c}/integration"))
            print("=== integration keys", list(j.keys()))
            for k, v in j.items():
                print("  ", k, re.sub(r"\s+", " ", json.dumps(v, ensure_ascii=False))[:300])
        except Exception as e:
            print("FAIL integ", e)
        for u in [f"https://m.stock.naver.com/api/stock/{c}/overview", f"https://m.stock.naver.com/api/stock/{c}/basic",
                  f"https://m.stock.naver.com/api/stock/{c}/companyInfo", f"https://m.stock.naver.com/api/stock/{c}/corporation",
                  f"https://navercomp.wisereport.co.kr/v2/company/c1010001.aspx?cmp_cd={c}",
                  f"https://comp.fnguide.com/SVO2/ASP/SVD_Main.asp?pGB=1&gicode=A{c}"]:
            try:
                t = http_get(u)
                i = max(t.find("bizSummary"), t.find("cmp_comment"), t.find("corpSummary"), t.find("summary"))
                print("=== OK", u, len(t)); print(re.sub(r"\s+", " ", t[max(0, i - 100):i + 900] if i >= 0 else t[:900]))
            except Exception as e:
                print("=== FAIL", u, e)
    elif mode.startswith("ctx_"):
        get_universe(10)
        print("[CTX]", swing_ctx(mode[4:]))
    elif mode.startswith("px_"):
        cs = get_candles(mode[3:], 5)
        for x in cs[-3:]:
            print("[PX]", x)
    elif mode == "lutoday":
        rows = []
        for mk in ("KOSPI", "KOSDAQ"):
            for pg in (1, 2):
                try:
                    for x in jget(f"https://m.stock.naver.com/api/stocks/up/{mk}?page={pg}&pageSize=50")["stocks"]:
                        if fnum(x["fluctuationsRatio"]) >= 29:
                            rows.append((x["itemCode"], x["stockName"], mk, fnum(x["fluctuationsRatio"]), x.get("accumulatedTradingValueKrwHangeul")))
                except Exception as e:
                    print("[상한가 목록 오류]", e)
        print("[LU] 오늘 상한가", len(rows))
        for code, name, mk, chg, amt in rows:
            try:
                ind = Ind(get_candles(code, 260))
                i = len(ind.c) - 1
                hi52 = max(ind.h[-251:-1]) if len(ind.h) > 30 else 0
                vr = ind.v[i] / (sum(ind.v[-21:-1]) / 20 or 1)
                closed_at_limit = ind.c[i] >= ind.h[i] * 0.999
                ex = excluded(name) if "excluded" in globals() else False
                try:
                    bad = bad_disc(get_disc(code), now_kst().strftime("%Y%m%d"), 90)
                except Exception:
                    bad = []
                print(f"[LU] {name}({code},{mk}) {chg:+.1f}% 거래대금 {amt} 52주신고가 {'O' if ind.c[i] > hi52 else 'X'} "
                      f"거래량 {vr:.1f}배 종가=고가 {'O' if closed_at_limit else 'X'} 악재공시 {bad[:1]} 제외종목 {ex}")
            except Exception as e:
                print("[LU 오류]", name, e)
    elif mode in ("brief", "brief_morning"):
        market_brief("morning" if mode == "brief_morning" else "close")
    elif mode == "ping":
        push("✅ 딱알림 연결 완료", "이 알림이 보이면 설정 끝! 평일 장중에 매수·매도 신호를 보내드립니다.", 4, ["white_check_mark"])
        t = cfg().get("ntfy_topic", "")
        try:
            r = http_get(f"https://ntfy.sh/{t}/json?poll=1&since=2h")
            print("[ntfy 서버에 저장된 메시지]", t, r.count("\n"), "건")
            print(r[-600:])
        except Exception as e:
            print("[ntfy 확인 실패]", e)
    elif mode == "preview":
        tick(force_scan=True, preview=True)
    else:
        tick(force_scan=(mode == "scan"))



if __name__ == "__main__":
    import traceback
    mode = MODE
    try:
        _run_mode(mode)
    except Exception as e:
        traceback.print_exc()
        health_alert("crash-" + mode, f"'{mode}' 실행 중 오류: {str(e)[:120]}")


