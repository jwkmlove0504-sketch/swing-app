"""🧪 오후 2시 급등주 실험 (2026-12-22 사용자 아이디어)
- 매 거래일 14:00~14:20: 그 시각 +10~28% 오른 종목(거래대금 30억↑)을 기록 (실제 추천 아님)
- 다음 거래일 장 마감 뒤: 14:00 가격에 샀다면 결과를 채점
  · 그날 종가 매도 / 다음날 시초가 매도 / 단타 규칙(시초가 플러스면 전량, 아니면 −7% · +15% · 종가)
- 최근 5거래일 분봉 검증(103회): 단타 규칙 승률 71% · 평균 +1.3%, 52주 신고가만 17회 88% · +3.2%
  하지만 6년 일봉 근사(종가 매수)는 손해 → 한 달 이상 실제 기록으로 판단
"""
import os
import engine as E

PATH = os.path.join(E.DOCS_DATA, "pm.json")


def _risers():
    rows = []
    for mk in ("KOSPI", "KOSDAQ"):
        for pg in (1, 2, 3):
            try:
                xs = E.jget(f"https://m.stock.naver.com/api/stocks/up/{mk}?page={pg}&pageSize=100")["stocks"]
            except Exception as e:
                print("[2시 실험 목록 오류]", e)
                break
            for x in xs:
                ch = E.fnum(x["fluctuationsRatio"])
                if 10 <= ch < 28:
                    rows.append({"code": x["itemCode"], "name": x["stockName"], "chg": ch})
            if not xs or E.fnum(xs[-1]["fluctuationsRatio"]) < 10:
                break
    return rows


def _grade(S):
    today = E.now_kst().strftime("%Y%m%d")
    for day in S.get("days", []):
        for r in day["list"]:
            if r.get("rule") is not None:
                continue
            try:
                cs = E.get_candles(r["code"], 10)
            except Exception:
                continue
            idx = next((i for i, c in enumerate(cs) if c["d"] == day["date"]), None)
            if idx is None or idx + 1 >= len(cs) or cs[idx + 1]["d"] >= today:
                continue
            x, n, p = cs[idx], cs[idx + 1], r["price"]
            r["close"] = round((x["c"] / p - 1) * 100, 2)
            r["nopen"] = round((n["o"] / p - 1) * 100, 2)
            if n["o"] > p:
                rule = n["o"] / p - 1
            elif n["l"] <= p * 0.93:
                rule = -0.07
            elif n["h"] >= p * 1.15:
                rule = 0.15
            else:
                rule = n["c"] / p - 1
            r["rule"] = round((rule - 0.0023) * 100, 2)       # 수수료·거래세 차감
            r["lu"] = x["c"] / cs[idx - 1]["c"] - 1 >= 0.295 if idx >= 1 else None


def _stats(S):
    allr = [r for d in S.get("days", []) for r in d["list"] if r.get("rule") is not None]
    def st(v):
        return {"n": len(v), "win": round(sum(1 for x in v if x > 0) / len(v) * 100, 1), "avg": round(sum(v) / len(v), 2)} if v else {"n": 0}
    S["stats"] = {"all": st([r["rule"] for r in allr]),
                  "newhi": st([r["rule"] for r in allr if r.get("newhi")]),
                  "top3": st([r["rule"] for d in S.get("days", []) for r in d["list"][:3] if r.get("rule") is not None])}


def run():
    now = E.now_kst()
    today = now.strftime("%Y%m%d")
    hm = now.hour * 100 + now.minute
    S = E.jload(PATH, {"days": []})
    if E.is_krx_day() and 1400 <= hm < 1420 and not any(d["date"] == today for d in S["days"]):
        out = []
        for r in _risers():
            if E.excluded(r["name"]) or "ETN" in r["name"].upper() or "스팩" in r["name"]:
                continue
            try:
                cs = E.get_candles(r["code"], 260)
                if cs[-1]["d"] != today or len(cs) < 120:
                    continue
                x = cs[-1]
                amt = x["c"] * x["v"] / 1e8
                if amt < 30:
                    continue
                hi = max(c["h"] for c in cs[-251:-1])
                bad = E.bad_disc(E.get_disc(r["code"]), today, 90)[:1]
                out.append({"code": r["code"], "name": r["name"], "price": x["c"], "chg": round(r["chg"], 1),
                            "amt": round(amt), "newhi": x["c"] > hi, "bad": bool(bad)})
            except Exception as e:
                print("[2시 실험 오류]", r.get("name"), e)
        out = [r for r in out if not r["bad"]]
        out.sort(key=lambda r: (not r["newhi"], -r["amt"]))
        S["days"].insert(0, {"date": today, "t": now.strftime("%H:%M"), "list": out[:15]})
        S["days"] = S["days"][:60]
        print("[2시 실험] 기록", len(out))
    if hm >= 1540 or hm < 900:
        _grade(S)
    _stats(S)
    S["updated"] = now.strftime("%Y-%m-%d %H:%M")
    E.jsave(PATH, S)


if __name__ == "__main__":
    run()
