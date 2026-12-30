"""떡상 종목의 '오르기 직전' 특징 분석 (2026-12-30)
후보: 지금 상장된 코스피·코스닥 전 종목 (상장폐지 종목은 데이터가 없어 빠짐 → 폭락 비율은 실제보다 낮게 나옴)
매달 첫 거래일(전날 종가 기준)에 각 종목의 특징을 재고, 그 뒤에 어떻게 됐는지 셈
 - 떡상A: 12개월 뒤 종가가 2배 이상
 - 떡상B: 3개월 안에 고점이 +50% 이상
 - 폭락: 12개월 뒤 종가가 절반 이하
특징별로 '떡상 확률 ÷ 전체 평균 확률(배수)'을 보고, 같은 그룹의 폭락 확률도 함께 봄
"""
import json
import math
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import engine as E

Y0, Y1 = "20160101", "20251231"   # 시작 달 범위 (12개월 뒤 결과가 있어야 함)


def load(u):
    code, name, mkt = u
    try:
        c = E.get_candles(code, 2900)
        return code, name, mkt, c if len(c) > 300 else None
    except Exception:
        return code, name, mkt, None


def main():
    uni = E.get_universe(40)    # 시장별 최대 2000종목 → 사실상 전 종목
    print("[S] 종목 목록", len(uni))
    with ThreadPoolExecutor(10) as ex:
        R = list(ex.map(load, uni))
    data = {code: (name, mkt, c) for code, name, mkt, c in R if c}
    print("[S] 가격 받은 종목", len(data))
    k = E.get_candles("069500", 2900)
    kd = [x["d"] for x in k]
    kc = [x["c"] for x in k]
    kidx = {d: i for i, d in enumerate(kd)}
    firsts = [d for i, d in enumerate(kd) if (i == 0 or d[:6] != kd[i - 1][:6]) and Y0 <= d <= Y1]

    def kodex_up(d):
        i = kidx[d] - 1
        return kc[i] > sum(kc[i - 199:i + 1]) / 200

    rows = []
    tops = defaultdict(list)
    for code, (name, mkt, C) in data.items():
        d_ = [x["d"] for x in C]
        c_ = [x["c"] for x in C]
        h_ = [x["h"] for x in C]
        v_ = [x["c"] * x["v"] for x in C]
        idx = {d: i for i, d in enumerate(d_)}
        shares = (E.CAP.get(code) or 0) * 1e8 / c_[-1] if c_[-1] else 0
        for d in firsts:
            i = idx.get(d)
            if i is None or i < 260 or i + 250 >= len(c_):
                continue
            j = i - 1                     # 전날 종가까지의 정보
            last = c_[j]
            if last <= 0 or c_[j - 250] <= 0:
                continue
            cap = last * shares / 1e8     # 그때 시가총액(억, 지금 주식 수로 근사)
            hi = max(c_[j - 249:j + 1])
            ma200 = sum(c_[j - 199:j + 1]) / 200
            v20 = sum(v_[j - 19:j + 1]) / 20
            v120 = sum(v_[j - 119:j + 1]) / 120 or 1
            rets = [c_[t] / c_[t - 1] - 1 for t in range(j - 59, j + 1) if c_[t - 1] > 0]
            vol = (sum(r * r for r in rets) / len(rets)) ** 0.5 * math.sqrt(250) * 100 if rets else 0
            lim = sum(1 for t in range(j - 59, j + 1) if c_[t - 1] > 0 and c_[t] / c_[t - 1] - 1 >= 0.29)
            if v20 < 1e8:                 # 하루 거래대금 1억 미만은 제외 (사고팔기 어려움)
                continue
            buy = c_[i]                   # 그날 종가에 샀다고 가정
            f12 = c_[i + 250] / buy - 1
            pk3 = max(h_[i + 1:i + 64]) / buy - 1
            r = dict(cap=cap, dd=(last / hi - 1) * 100, m12=(last / c_[j - 250] - 1) * 100,
                     m3=(last / c_[j - 63] - 1) * 100, a200=last > ma200, vr=v20 / v120,
                     vol=vol, lim=lim, px=last, kosdaq=mkt == "KOSDAQ", mk=kodex_up(d),
                     A=f12 >= 1.0, B=pk3 >= 0.5, X=f12 <= -0.5, f12=f12)
            rows.append(r)
            if r["A"]:
                tops[d[:4]].append((f12, name))
    n = len(rows)
    bA = sum(r["A"] for r in rows) / n
    bB = sum(r["B"] for r in rows) / n
    bX = sum(r["X"] for r in rows) / n
    avg = sum(r["f12"] for r in rows) / n
    print(f"[S] 표본 {n:,}건 (종목×달) · 12개월 2배↑ {bA*100:.1f}% · 3개월 안 +50%↑ {bB*100:.1f}% · 12개월 반토막 {bX*100:.1f}% · 12개월 평균 {avg*100:+.1f}%")

    def rep(title, groups):
        print(f"\n[S] ■ {title}")
        for lab, fn in groups:
            g = [r for r in rows if fn(r)]
            if len(g) < 300:
                print(f"[S]   {lab}: 표본 {len(g)} (부족)")
                continue
            a = sum(r["A"] for r in g) / len(g)
            b = sum(r["B"] for r in g) / len(g)
            x = sum(r["X"] for r in g) / len(g)
            m = sorted(r["f12"] for r in g)[len(g) // 2]
            print(f"[S]   {lab}: 표본 {len(g):,} · 2배↑ {a*100:.1f}% ({a/bA:.2f}배) · 3개월+50% {b*100:.1f}% ({b/bB:.2f}배) · 반토막 {x*100:.1f}% ({x/bX:.2f}배) · 12개월 가운데값 {m*100:+.0f}%")

    rep("회사 크기(그때 시가총액)", [("1천억 미만", lambda r: r["cap"] < 1000), ("1천억~3천억", lambda r: 1000 <= r["cap"] < 3000),
                             ("3천억~1조", lambda r: 3000 <= r["cap"] < 10000), ("1조~5조", lambda r: 10000 <= r["cap"] < 50000), ("5조 이상", lambda r: r["cap"] >= 50000)])
    rep("1년 고점과의 거리", [("고점 근처(−5% 이내)", lambda r: r["dd"] >= -5), ("−5~−15%", lambda r: -15 <= r["dd"] < -5), ("−15~−30%", lambda r: -30 <= r["dd"] < -15),
                         ("−30~−50%", lambda r: -50 <= r["dd"] < -30), ("−50% 아래", lambda r: r["dd"] < -50)])
    rep("지난 1년 상승률", [("−30% 아래", lambda r: r["m12"] < -30), ("−30~0%", lambda r: -30 <= r["m12"] < 0), ("0~+30%", lambda r: 0 <= r["m12"] < 30),
                       ("+30~+100%", lambda r: 30 <= r["m12"] < 100), ("+100% 이상", lambda r: r["m12"] >= 100)])
    rep("지난 3개월 상승률", [("−20% 아래", lambda r: r["m3"] < -20), ("−20~0%", lambda r: -20 <= r["m3"] < 0), ("0~+20%", lambda r: 0 <= r["m3"] < 20),
                        ("+20~+50%", lambda r: 20 <= r["m3"] < 50), ("+50% 이상", lambda r: r["m3"] >= 50)])
    rep("큰 흐름 (200일선)", [("200일선 위", lambda r: r["a200"]), ("200일선 아래", lambda r: not r["a200"])])
    rep("거래대금 변화 (최근 20일 ÷ 120일)", [("줄어듦 (0.7배 미만)", lambda r: r["vr"] < 0.7), ("비슷 (0.7~1.5배)", lambda r: 0.7 <= r["vr"] < 1.5),
                                       ("늘어남 (1.5~3배)", lambda r: 1.5 <= r["vr"] < 3), ("급증 (3배 이상)", lambda r: r["vr"] >= 3)])
    rep("최근 3개월 상한가 횟수", [("없음", lambda r: r["lim"] == 0), ("1번", lambda r: r["lim"] == 1), ("2번 이상", lambda r: r["lim"] >= 2)])
    rep("변동성 (연환산)", [("30% 미만", lambda r: r["vol"] < 30), ("30~50%", lambda r: 30 <= r["vol"] < 50), ("50~80%", lambda r: 50 <= r["vol"] < 80), ("80% 이상", lambda r: r["vol"] >= 80)])
    rep("주가 수준", [("2천원 미만", lambda r: r["px"] < 2000), ("2천~1만원", lambda r: 2000 <= r["px"] < 10000), ("1만~5만원", lambda r: 10000 <= r["px"] < 50000), ("5만원 이상", lambda r: r["px"] >= 50000)])
    rep("시장", [("코스피", lambda r: not r["kosdaq"]), ("코스닥", lambda r: r["kosdaq"])])
    rep("시장 분위기 (KODEX 200이 200일선 위?)", [("상승장", lambda r: r["mk"]), ("하락장", lambda r: not r["mk"])])
    rep("조합", [
        ("고점 근처 + 거래대금 늘어남(1.5배↑) + 200일선 위", lambda r: r["dd"] >= -5 and r["vr"] >= 1.5 and r["a200"]),
        ("고점 근처 + 거래대금 늘어남 + 시총 3천억~5조", lambda r: r["dd"] >= -5 and r["vr"] >= 1.5 and 3000 <= r["cap"] < 50000),
        ("200일선 위 + 1년 +30~100% + 시총 1천억~1조", lambda r: r["a200"] and 30 <= r["m12"] < 100 and 1000 <= r["cap"] < 10000),
        ("적립 규칙과 비슷: 200일선 위 + 고점 −10~−25% + 1년 플러스", lambda r: r["a200"] and -25 <= r["dd"] <= -10 and r["m12"] > 0),
        ("반토막 뒤 반등 노리기: 고점 −50% 아래 + 3개월 +20%↑", lambda r: r["dd"] < -50 and r["m3"] >= 20),
        ("작고 싸고 조용함: 1천억 미만 + 2천원 미만 + 거래 줄어듦", lambda r: r["cap"] < 1000 and r["px"] < 2000 and r["vr"] < 0.7),
        ("상한가 2번↑ + 3개월 +50%↑ (이미 떡상 중)", lambda r: r["lim"] >= 2 and r["m3"] >= 50),
    ])
    print("\n[S] ■ 해마다 12개월 2배 이상 오른 종목 (시작 연도별 상위 8, 같은 종목은 한 번만)")
    for y in sorted(tops):
        seen, out = set(), []
        for f, nm in sorted(tops[y], reverse=True):
            if nm in seen:
                continue
            seen.add(nm)
            out.append(f"{nm} {f*100:+.0f}%")
            if len(out) >= 8:
                break
        print(f"[S]   {y} 시작 ({len(set(nm for _, nm in tops[y]))}종목): " + " · ".join(out))


if __name__ == "__main__":
    main()
