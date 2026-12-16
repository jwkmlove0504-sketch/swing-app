"""단타 후보 다음날 분봉 기록 (docs/data/minute/YYYYMMDD.json)
네이버 분봉은 최근 약 7거래일만 제공 → 매일 장 마감 뒤 쌓아서 '최고가 시각' 검증에 씀"""
import os, json
import engine as E

DIR = os.path.join(E.DOCS_DATA, "minute")


def run():
    today = E.now_kst().strftime("%Y%m%d")
    path = os.path.join(DIR, today + ".json")
    if os.path.exists(path):
        return
    L = E.jload(os.path.join(E.DOCS_DATA, "lu.json"), {})
    ch = [c for c in (L.get("cand_hist") or []) if c.get("code") and c.get("date", "") < today]
    if not ch:
        return
    prev = max(c["date"] for c in ch)
    out = {}
    for c in [c for c in ch if c["date"] == prev]:
        try:
            M = json.loads(E.http_get(f"https://api.stock.naver.com/chart/domestic/item/{c['code']}/minute?startDateTime={today}0900&endDateTime={today}1530"))
            M = [[m["localDateTime"][8:12], m["openPrice"], m["highPrice"], m["lowPrice"], m["currentPrice"]] for m in M if m["localDateTime"][:8] == today]
            if M:
                out[c["code"]] = {"name": c.get("name"), "buy_date": prev, "buy": c.get("price"), "ok": c.get("ok"), "m": M}
        except Exception as e:
            print("[분봉 기록 오류]", c.get("code"), e)
    if out:
        os.makedirs(DIR, exist_ok=True)
        with open(path, "w") as f:
            json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        print("[분봉 기록]", today, len(out), "종목")
