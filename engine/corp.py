"""추천·보유 종목 기업 정보 (docs/data/corp.json)
- 어떤 회사: 와이즈리포트 기업개요 (주 1회 갱신)
- 최신 뉴스: 네이버 종목 뉴스 (30분마다)
- 흐름: 5·20·60일 수익률, 52주 고점 대비, 이동평균, 외국인·기관 5일, 증권사 리포트·목표가
"""
import os, re, json, html
from datetime import datetime, timedelta
import engine as E

PATH = os.path.join(E.DOCS_DATA, "corp.json")


def _codes():
    out = {}
    st = E.jload(os.path.join(E.DOCS_DATA, "state.json"), {})
    for k in ("picks", "watch"):
        for p in st.get(k) or []:
            out[p["code"]] = p.get("name")
    lu = E.jload(os.path.join(E.DOCS_DATA, "lu.json"), {})
    for p in (lu.get("picks") or []):
        out[p["code"]] = p.get("name")
    dc = E.jload(os.path.join(E.DOCS_DATA, "dca.json"), {})   # 2026-12-29 적립 후보·적립 종목
    for p in (dc.get("rank") or []):
        out[p["code"]] = p.get("name")
    for m in (dc.get("months") or {}).values():
        for p in m.get("picks", [])[:5]:
            out[p["code"]] = p.get("name")
    my = E.jload(os.path.join(E.DOCS_DATA, "my.json"), {})
    for p in my.get("positions") or []:
        out[p["code"]] = p.get("name")
    return out


def _summary(code):
    t = E.http_get(f"https://navercomp.wisereport.co.kr/v2/company/c1010001.aspx?cmp_cd={code}")
    lis = re.findall(r'<li class="dot_cmp"[^>]*>(.*?)</li>', t, re.S)
    sm = [html.unescape(re.sub(r"<[^>]+>", "", x)).strip() for x in lis]
    sm = [re.sub(r"^동사는\s*", "", x) for x in sm if x][:4]
    wics = None
    m = re.search(r"WICS\s*:\s*([^<\n]+)", t)
    if m:
        wics = html.unescape(m.group(1)).strip()
    return {"sum": sm, "wics": wics}


def _news(code, name=None):
    j = E.jget(f"https://m.stock.naver.com/api/news/stock/{code}?pageSize=12")
    out, seen = [], set()
    for grp in j:
        for it in grp.get("items", [])[:1]:
            tt = html.unescape(it.get("titleFull") or it.get("title") or "").strip()
            if not tt or tt[:18] in seen:
                continue
            seen.add(tt[:18])
            out.append({"t": tt, "o": it.get("officeName"), "d": (it.get("datetime") or "")[:12],
                        "u": it.get("mobileNewsUrl") or "", "b": html.unescape(re.sub(r"<[^>]+>", "", it.get("body") or ""))[:90]})
    if name:
        out.sort(key=lambda x: name not in x["t"])   # 종목 이름이 제목에 있는 기사 먼저
    return out[:6]


def _trend(code):
    cs = E.get_candles(code, 260)
    if not cs or len(cs) < 61:
        return {}
    c = [x["c"] for x in cs]
    last = c[-1]
    r = lambda n: round((last / c[-1 - n] - 1) * 100, 1)
    ma = lambda n: sum(c[-n:]) / n
    hi = max(x["h"] for x in cs[-250:])
    lo = min(x["l"] for x in cs[-250:])
    return {"r5": r(5), "r20": r(20), "r60": r(60), "hi": hi, "lo": lo, "fromhi": round((last / hi - 1) * 100, 1),
            "ma20": last > ma(20), "ma60": last > ma(60), "ma120": last > ma(120) if len(c) >= 120 else None,
            "spark": [round(x) for x in c[-60:]], "last": last}


def _integ(code):
    j = json.loads(E.http_get(f"https://m.stock.naver.com/api/stock/{code}/integration"))
    num = lambda v: E.fnum(str(v or "0").replace("+", "").replace(",", "")) or 0
    dt = j.get("dealTrendInfos") or []
    ti = {x.get("code"): x.get("value") for x in (j.get("totalInfos") or [])}
    ci = j.get("consensusInfo") or {}
    return {"frg5": sum(num(x.get("foreignerPureBuyQuant")) for x in dt[:5]),
            "org5": sum(num(x.get("organPureBuyQuant")) for x in dt[:5]),
            "frate": ti.get("foreignRate"), "cap": ti.get("marketValue"), "per": ti.get("per"), "pbr": ti.get("pbr"),
            "target": E.fnum(ci.get("priceTargetMean")), "opinion": E.fnum(ci.get("recommMean")),
            "rep": [{"b": r.get("bnm"), "t": r.get("tit"), "d": r.get("wdt")} for r in (j.get("researches") or [])[:3]],
            "peers": [p.get("stockName") for p in (j.get("industryCompareInfo") or []) if p.get("itemCode") != code][:4]}


def _story(d):
    """흐름을 쉬운 문장으로"""
    s = []
    t = d.get("tr") or {}
    if t:
        if t["r20"] >= 15:
            s.append(f"최근 한 달 {t['r20']:+.0f}% — 강하게 오르는 중")
        elif t["r20"] >= 3:
            s.append(f"최근 한 달 {t['r20']:+.0f}% — 오름세")
        elif t["r20"] <= -10:
            s.append(f"최근 한 달 {t['r20']:+.0f}% — 많이 내린 상태")
        else:
            s.append(f"최근 한 달 {t['r20']:+.0f}% — 옆걸음")
        if t["fromhi"] >= -3:
            s.append("1년 최고가 근처")
        elif t["fromhi"] <= -30:
            s.append(f"1년 최고가보다 {abs(t['fromhi']):.0f}% 낮음")
        if t["ma20"] and t["ma60"]:
            s.append("20·60일 평균선 위 (추세 양호)")
        elif not t["ma20"] and not t["ma60"]:
            s.append("20·60일 평균선 아래 (추세 약함)")
    g = d.get("ig") or {}
    if g:
        f, o = g.get("frg5", 0), g.get("org5", 0)
        if f > 0 and o > 0:
            s.append("외국인·기관 5일 함께 순매수")
        elif f < 0 and o < 0:
            s.append("외국인·기관 5일 함께 순매도")
        elif f > 0:
            s.append("외국인 5일 순매수")
        elif o > 0:
            s.append("기관 5일 순매수")
    n = d.get("news") or []
    lim = (E.now_kst() - timedelta(days=3)).strftime("%Y%m%d")
    k = sum(1 for x in n if x["d"][:8] >= lim)
    if k >= 4:
        s.append(f"최근 3일 뉴스 {k}건 — 관심 집중")
    elif k == 0:
        s.append("최근 3일 뉴스 없음")
    return s


def corp_run(force=False):
    C = E.jload(PATH, {"items": {}})
    I = C.setdefault("items", {})
    codes = _codes()
    now = E.now_kst()
    ts = now.strftime("%Y%m%d%H%M")
    for code, nm in codes.items():
        d = I.setdefault(code, {})
        d["name"] = nm or d.get("name")
        try:
            if force or not d.get("sum_at") or d["sum_at"] < (now - timedelta(days=7)).strftime("%Y%m%d"):
                d.update(_summary(code))
                d["sum_at"] = now.strftime("%Y%m%d")
        except Exception as e:
            print("[기업개요 오류]", code, e)
        try:
            if force or not d.get("at") or d["at"] < (now - timedelta(minutes=30)).strftime("%Y%m%d%H%M"):
                d["news"] = _news(code, d.get("name"))
                d["tr"] = _trend(code)
                d["ig"] = _integ(code)
                d["story"] = _story(d)
                d["at"] = ts
        except Exception as e:
            print("[기업정보 오류]", code, e)
    # 오래된 종목 정리 (2주 지난 것)
    lim = (now - timedelta(days=14)).strftime("%Y%m%d")
    C["items"] = {k: v for k, v in I.items() if k in codes or (v.get("at") or "0") >= lim}
    C["updated"] = now.strftime("%Y-%m-%d %H:%M")
    E.jsave(PATH, C)
    print("[기업정보]", len(codes), "종목")


if __name__ == "__main__":
    corp_run(force=True)
