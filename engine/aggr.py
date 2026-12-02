# -*- coding: utf-8 -*-
"""
공격형 전략 연구 (MDD −20% 한도 안에서 수익 최대)
  python engine/aggr.py
결과: docs/data/aggr.json
 - 모든 수익률은 원화 기준 (미국 자산은 환율 반영)
 - 판단은 종가, 체결은 다음날 (예약 주문 가정)
 - 학습(~2017) / 검증(2018~) 분리. 국내 개별주는 데이터가 6년뿐이라 2023년까지 학습 / 2024~ 검증
"""
import os, sys, json, time, math, urllib.request
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine as E

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
CASH_Y = 0.02           # 현금(파킹) 연 2%
US_COST = 0.0025        # 미국 한 번 매매 비용 (수수료+환전)
KR_COST = 0.0015        # 국내 한 번 매매 비용 (매도세 포함 왕복 0.3%의 절반)
LEV_FEE = 0.01 + 0.02   # 레버리지 ETF 보수+차입비용 (연)

US_STOCKS = ("AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO COST NFLX AMD ADBE PEP CSCO TMUS INTC QCOM TXN AMGN INTU "
             "HON AMAT SBUX ISRG BKNG MDLZ ADI GILD ADP VRTX REGN LRCX MU PANW SNPS KLAC CDNS MAR ORLY CTAS ASML "
             "MNST FTNT CSX PCAR ROST PAYX ODFL KDP FAST EA DXCM IDXX CTSH EXC XEL BIIB ON CPRT WDAY VRSK "
             "ANSS TTWO MCHP NXPI MRVL CRWD DDOG ZS TEAM PLTR ABNB MELI LULU "
             "JPM V MA UNH LLY JNJ XOM WMT PG HD KO MRK ABBV CVX BAC ORCL CRM TMO ACN MCD LIN DHR WFC "
             "DIS ABT NKE CAT GE IBM GS NOW UBER SPGI BLK AXP NEE RTX UNP LOW DE SYK PGR ETN").split()
US_ETF = "QQQ SPY IEF SHY TLT GLD EFA".split()


# ─────────────── 데이터 ───────────────
def yahoo(sym):
    url = (f"https://query{1 + hash(sym) % 2}.finance.yahoo.com/v8/finance/chart/{sym}"
           f"?period1=1072915200&period2={int(time.time())}&interval=1d&events=split,div")
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
                j = json.loads(r.read().decode())
            res = j["chart"]["result"][0]
            ts = res["timestamp"]
            adj = res["indicators"].get("adjclose", [{}])[0].get("adjclose") or res["indicators"]["quote"][0]["close"]
            s = pd.Series(adj, index=pd.to_datetime(ts, unit="s").normalize(), dtype=float)
            s = s[~s.index.duplicated(keep="last")].dropna()
            s = s[s > 0]
            gap = pd.Series(s.index).diff().dt.days.median()
            if gap > 4:
                raise ValueError(f"일봉 아님 (간격 {gap}일, {len(s)}개)")
            return s
        except Exception as e:
            last = e
            time.sleep(2 * (i + 1))
    print("[야후 실패]", sym, last)
    return None


def naver(code, count=1600):
    try:
        cs = E.get_candles(code, count)
    except Exception:
        return None
    if len(cs) < 300:
        return None
    s = pd.Series([x["c"] for x in cs], index=pd.to_datetime([x["d"] for x in cs]), dtype=float)
    a = pd.Series([x["c"] * x["v"] / 1e8 for x in cs], index=s.index)
    return s, a


def load_us():
    syms = US_STOCKS + US_ETF + ["KRW=X"]
    with ThreadPoolExecutor(4) as ex:
        got = dict(zip(syms, ex.map(yahoo, syms)))
    got = {k: v for k, v in got.items() if v is not None and len(v) > 300}
    fx = got.pop("KRW=X")
    px = pd.DataFrame(got).sort_index()
    px = px[px.index >= "2003-12-01"]
    # 환율: 야후 KRW=X 는 2003년부터. 빈칸은 앞값으로
    fx = fx.reindex(px.index).ffill().bfill()
    print(f"[미국] {px.shape[1]}종목, {px.index[0].date()}~{px.index[-1].date()}")
    return px, fx


def load_kr(n=220):
    uni = E.get_universe(3)          # 시장별 150 → 약 300종목
    codes = [u[0] for u in uni]
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(naver, codes))
    px, amt = {}, {}
    for code, r in zip(codes, res):
        if r:
            px[code], amt[code] = r
    names = {u[0]: u[1] for u in uni}
    etf = {}
    for code in ("069500", "229200"):   # KODEX200, 코스닥150 (레버리지 제외)
        r = naver(code)
        if r:
            etf[code] = r[0]
    idx = {}
    for sym in ("KOSPI", "KOSDAQ"):
        r = naver(sym)
        if r:
            idx[sym] = r[0]
    P = pd.DataFrame(px).sort_index()
    A = pd.DataFrame(amt).reindex(P.index)
    print(f"[국내] {P.shape[1]}종목, {P.index[0].date()}~{P.index[-1].date()}")
    return P, A, pd.DataFrame(etf).reindex(P.index), pd.DataFrame(idx).reindex(P.index).ffill(), names


# ─────────────── 공통 ───────────────
def metrics(eq):
    eq = eq.dropna()
    if len(eq) < 50:
        return None
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1 / yrs) - 1
    mdd = (eq / eq.cummax() - 1).min()
    yearly = eq.groupby(eq.index.year).last()
    first = eq.groupby(eq.index.year).first()
    prev = yearly.shift(1)
    prev.iloc[0] = first.iloc[0]
    yr = (yearly / prev - 1)
    return {"cagr": round(cagr * 100, 1), "mdd": round(mdd * 100, 1),
            "total": round((eq.iloc[-1] / eq.iloc[0] - 1) * 100, 1),
            "worst_year": round(yr.min() * 100, 1),
            "years": {int(k): round(v * 100, 1) for k, v in yr.items()}}


def run_weights(rets, W, cost):
    """rets: 일별 수익률(DataFrame, 원화), W: 같은 모양의 '그날 종가에 정한' 목표 비중. 다음날부터 적용."""
    W = W.fillna(0.0)
    held = W.shift(1).fillna(0.0)
    cash = (1 - held.sum(axis=1)).clip(lower=0)
    r = (held * rets.fillna(0)).sum(axis=1) + cash * (CASH_Y / 252)
    turn = (W - W.shift(1).fillna(0)).abs().sum(axis=1).shift(1).fillna(0)
    r = r - turn * cost
    return (1 + r).cumprod()


def rebal_days(idx, freq):
    s = pd.Series(idx, index=idx)
    if freq == "M":
        return set(s.groupby([idx.year, idx.month]).last())
    if freq == "W2":
        wk = s.groupby([idx.isocalendar().year.values, idx.isocalendar().week.values]).last()
        return set(list(wk)[::2])
    return set(idx)


def split_eval(eq, split):
    return {"full": metrics(eq), "learn": metrics(eq[eq.index < split]), "test": metrics(eq[eq.index >= split])}


# ─────────────── 미국: 지수 추세 (+레버리지) ───────────────
def us_index(px, fx):
    fxr = fx.pct_change().fillna(0)
    q = px["QQQ"].pct_change()
    s = px["SPY"].pct_change()
    assets = {
        "QQQ": q, "SPY": s,
    }
    out = []
    for an, r_usd in assets.items():
        base = px["QQQ"] if "QQQ" in an else px["SPY"]
        r = (1 + r_usd) * (1 + fxr) - 1
        for fname, ma, band in (("항상 보유", None, 0), ("200일선 위", 200, 0), ("200일선 ±3%", 200, 0.03), ("100일선 위", 100, 0)):
            if ma:
                m = base.rolling(ma).mean()
                on = pd.Series(np.nan, index=base.index)
                on[base > m * (1 + band)] = 1
                on[base < m * (1 - band)] = 0
                on = on.ffill().fillna(0)
            else:
                on = pd.Series(1.0, index=base.index)
            for frac in (1.0, 0.7, 0.5):
                W = pd.DataFrame({"a": on * frac})
                eq = run_weights(pd.DataFrame({"a": r}), W, US_COST)
                eq = eq[eq.index >= "2005-01-01"]
                out.append({"name": f"{an} · {fname} · 투자비중 {int(frac*100)}%", "group": "미국 지수",
                            "_eq": eq, **split_eval(eq, "2018-01-01")})
    return out


# ─────────────── 모멘텀 순환 (미국/국내 개별주 공용) ───────────────
def momentum(px, rets, market, look, n, freq, mfilter, trail, cost, amt=None, min_amt=None, frac=1.0, mma=200):
    idx = px.index
    mom = px.shift(21) / px.shift(21 + look) - 1          # 최근 1개월 제외 모멘텀
    ma200 = px.rolling(200).mean()
    mkt_on = market > market.rolling(mma).mean()
    rd = rebal_days(idx, freq)
    Wv = np.zeros(px.shape)
    cur = {}           # 종목 → (진입 후 최고가)
    w = frac / n
    pxv = px.values
    mkt_on = mkt_on.reindex(idx).fillna(False).values
    amt_m = amt.rolling(20).mean() if amt is not None else None
    cols = list(px.columns)
    col_i = {c: i for i, c in enumerate(cols)}
    for t, d in enumerate(idx):
        if t < 260:
            continue
        # 트레일링 손절 (매일)
        if trail and cur:
            for c in list(cur):
                p = pxv[t, col_i[c]]
                if np.isnan(p):
                    continue
                cur[c] = max(cur[c], p)
                if p <= cur[c] * (1 - trail):
                    del cur[c]
        if mfilter and not mkt_on[t]:
            cur = {}
        elif d in rd:
            m = mom.iloc[t]
            ok = (px.iloc[t] > ma200.iloc[t]) & m.notna() & (m > 0)
            if amt is not None:
                ok &= amt_m.iloc[t] >= min_amt
            pick = list(m[ok].sort_values(ascending=False).index[:n])
            cur = {c: cur.get(c, pxv[t, col_i[c]]) for c in pick}
        if cur:
            Wv[t, [col_i[c] for c in cur]] = w
    W = pd.DataFrame(Wv, index=idx, columns=px.columns)
    return run_weights(rets, W, cost), W


def us_momentum(px, fx):
    stocks = [c for c in US_STOCKS if c in px.columns]
    P = px[stocks]
    fxr = fx.pct_change().fillna(0)
    R = P.pct_change().mul(1 + fxr, axis=0).add(fxr, axis=0)
    out = []
    for look in (126, 231):
        for n in (3, 5, 8, 12):
            for mma in (0, 200, 100, 50):
                for tr in (None, 0.15, 0.25):
                    for frac in (1.0, 0.7):
                        eq, _ = momentum(P, R, px["SPY"], look, n, "M", mma > 0, tr, US_COST, frac=frac, mma=mma or 200)
                        eq = eq[eq.index >= "2005-01-01"]
                        nm = (f"미국 개별주 모멘텀 · {look//21}개월 상위 {n}종목 · 월 1회 교체 · "
                              f"{'S&P500 '+str(mma)+'일선 필터' if mma else '필터 없음'} · "
                              f"{'트레일링 −'+str(int(tr*100))+'%' if tr else '트레일링 없음'} · 투자비중 {int(frac*100)}%")
                        out.append({"name": nm, "group": "미국 개별주", "p": [look, n, mma, tr, frac], "_eq": eq,
                                    **split_eval(eq, "2018-01-01")})
    return out


def kr_momentum(P, A, idx):
    R = P.pct_change()
    out = []
    mkt = idx["KOSPI"]
    for look in (63, 126):
        for n in (3, 5, 8):
            for freq in ("M", "W2"):
                for mma in (0, 200, 60, 20):
                    for tr in (None, 0.12, 0.2):
                        eq, _ = momentum(P, R, mkt, look, n, freq, mma > 0, tr, KR_COST, A, 30, mma=mma or 200)
                        nm = (f"국내 개별주 모멘텀 · {look//21}개월 상위 {n}종목 · "
                              f"{'월 1회' if freq=='M' else '2주 1회'} 교체 · "
                              f"{'코스피 '+str(mma)+'일선 필터' if mma else '필터 없음'} · "
                              f"{'트레일링 −'+str(int(tr*100))+'%' if tr else '트레일링 없음'}")
                        out.append({"name": nm, "group": "국내 개별주", "p": [look, n, freq, mma, tr], "_eq": eq,
                                    **split_eval(eq, "2024-01-01")})
    return out


def kr_index(etf, idx):
    out = []
    names = {"069500": "KODEX 200", "229200": "KODEX 코스닥150"}
    for code, nm in names.items():
        if code not in etf:
            continue
        base = idx["KOSDAQ"] if code == "229200" else idx["KOSPI"]
        r = etf[code].pct_change()
        for fname, ma in (("항상 보유", None), ("200일선 위", 200), ("60일선 위", 60), ("20일선 위", 20)):
            on = (base > base.rolling(ma).mean()).astype(float) if ma else pd.Series(1.0, index=base.index)
            eq = run_weights(pd.DataFrame({"a": r}), pd.DataFrame({"a": on}), KR_COST)
            out.append({"name": f"{nm} · {fname}", "group": "국내 지수", "_eq": eq, **split_eval(eq, "2024-01-01")})
    return out


# ─────────────── 선택 ───────────────
def best(rows, limit=-20, key="learn"):
    ok = [r for r in rows if r[key] and r["full"] and r[key]["mdd"] >= limit]
    return sorted(ok, key=lambda r: r[key]["cagr"], reverse=True)


def combo(eq_a, eq_b, wa):
    """두 전략에 wa : 1−wa 로 나누고 매년 초 비율 재조정"""
    d = pd.concat([eq_a, eq_b], axis=1, join="inner").dropna()
    d.columns = ["a", "b"]
    r = d.pct_change().fillna(0)
    v, out, cur = 1.0, [], None
    wa_, wb_ = wa, 1 - wa
    for t, day in enumerate(d.index):
        if cur is not None and day.year != cur:
            tot = wa_ + wb_
            wa_, wb_ = wa * tot, (1 - wa) * tot
        cur = day.year
        wa_ *= 1 + r["a"].iloc[t]
        wb_ *= 1 + r["b"].iloc[t]
        out.append(wa_ + wb_)
    return pd.Series(out, index=d.index)


def main():
    t0 = time.time()
    px, fx = load_us()
    rows = us_index(px, fx) + us_momentum(px, fx)
    print(f"미국 완료 {time.time()-t0:.0f}s")
    try:
        P, A, etf, idx, names = load_kr()
        rows += kr_index(etf, idx) + kr_momentum(P, A, idx)
    except Exception as e:
        print("[국내 실패]", e)
        P = None
    print(f"국내 완료 {time.time()-t0:.0f}s")

    def show(title, rs, k=12):
        print("\n=== " + title)
        for r in rs[:k]:
            L, T, F = r["learn"], r["test"], r["full"]
            print(f"{r['name']}\n   학습 {L['cagr']}%/{L['mdd']}% | 검증 {T['cagr']}%/{T['mdd']}% | 전체 {F['cagr']}%/{F['mdd']}% "
                  f"최악해 {F['worst_year']}%  {F['years']}")

    groups = {}
    for r in rows:
        groups.setdefault(r["group"], []).append(r)
    summary = {}
    for g, rs in groups.items():
        show(f"{g} 기준선(MDD 제한 없음, 학습 CAGR 순)", best(rs, -100), 3)
        b = best(rs, -25)
        show(f"{g} — 학습기간 MDD −25% 이내 상위", b, 6)
        summary[g] = [{k: v for k, v in r.items() if k != "_eq"} for r in b[:10]]

    # 조합: 국내 2 : 미국 1 (같은 기간 2020-06~). 각 그룹 학습 CAGR 상위 + 학습 MDD 상위 후보끼리 모두 조합
    combos = []
    def cands(gs, k=12):
        rs = [r for g in gs for r in groups.get(g, []) if r["learn"]]
        a = sorted(rs, key=lambda r: r["learn"]["cagr"], reverse=True)[:k]
        b = sorted([r for r in rs if r["learn"]["mdd"] >= -25], key=lambda r: r["learn"]["cagr"], reverse=True)[:k]
        seen, out_ = set(), []
        for r in a + b:
            if r["name"] not in seen:
                seen.add(r["name"]); out_.append(r)
        return out_
    KR = cands(["국내 개별주", "국내 지수"])
    US = cands(["미국 개별주", "미국 지수"])
    for k in KR:
        for u in US:
            eq = combo(u["_eq"], k["_eq"], 1 / 3)
            eq = eq[eq.index >= "2021-01-01"]
            combos.append({"kr": k["name"], "us": u["name"], "full": metrics(eq),
                           "learn": metrics(eq[eq.index < "2024-01-01"]), "test": metrics(eq[eq.index >= "2024-01-01"])})
    print("\n=== 국내2:미국1 조합 (2021~2026) — 학습(21~23) MDD −20% 이내, 학습 CAGR 순")
    ok = sorted([c for c in combos if c["learn"]["mdd"] >= -20], key=lambda c: c["learn"]["cagr"], reverse=True)
    for c in ok[:15]:
        print(f"국내: {c['kr']}\n미국: {c['us']}\n   학습 {c['learn']['cagr']}%/{c['learn']['mdd']}% | 검증 {c['test']['cagr']}%/{c['test']['mdd']}% | 전체 {c['full']['cagr']}%/{c['full']['mdd']}% {c['full']['years']}")
    print("\n=== 국내2:미국1 조합 — 전체기간 MDD −20% 이내, 전체 CAGR 순 (참고: 사후 선택이라 낙관적)")
    ok2 = sorted([c for c in combos if c["full"]["mdd"] >= -20], key=lambda c: c["full"]["cagr"], reverse=True)
    for c in ok2[:10]:
        print(f"국내: {c['kr']}\n미국: {c['us']}\n   학습 {c['learn']['cagr']}%/{c['learn']['mdd']}% | 검증 {c['test']['cagr']}%/{c['test']['mdd']}% | 전체 {c['full']['cagr']}%/{c['full']['mdd']}% {c['full']['years']}")
    for r in rows:
        r.pop("_eq", None)
    combos = ok[:30]

    out = {"made": time.strftime("%Y-%m-%d %H:%M"), "summary": summary, "combos": combos,
           "all": [{k: v for k, v in r.items()} for r in rows]}
    os.makedirs("docs/data", exist_ok=True)
    with open("docs/data/aggr.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, default=lambda o: o.item() if hasattr(o, "item") else str(o))
    print(f"끝 {time.time()-t0:.0f}s")


def rebuild(r, px, fx, P=None, A=None, etf=None, idx=None):
    g = r["group"]
    if g == "미국 개별주":
        look, n, freq, mf, tr = r["p"]
        stocks = [c for c in US_STOCKS if c in px.columns]
        fxr = fx.pct_change().fillna(0)
        R = px[stocks].pct_change().mul(1 + fxr, axis=0).add(fxr, axis=0)
        return momentum(px[stocks], R, px["SPY"], look, n, freq, mf, tr, US_COST)[0]
    if g == "국내 개별주":
        look, n, freq, mf, tr = r["p"]
        return momentum(P, P.pct_change(), idx["KOSPI"], look, n, freq, mf, tr, KR_COST, A, 30)[0]
    raise ValueError("조합은 개별주 전략만: " + r["name"])


if __name__ == "__main__":
    main()
