import urllib.request, json
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
urls=["https://query1.finance.yahoo.com/v8/finance/chart/AAPL?range=5d&interval=1d",
"https://query2.finance.yahoo.com/v8/finance/chart/AAPL?range=5d&interval=1d",
"https://api.stock.naver.com/chart/foreign/item/AAPL.O?periodType=dayCandle",
"https://api.stock.naver.com/chart/foreign/item/AAPL.O/day?startDateTime=200401010000&endDateTime=202612020000",
"https://fchart.stock.naver.com/sise.nhn?timeframe=day&requestType=0&count=5&symbol=AAPL.O",
"https://stooq.com/q/d/l/?s=aapl.us&i=d",
"https://api.stock.naver.com/chart/foreign/item/QQQ.O/day?startDateTime=200401010000&endDateTime=202612020000",
"https://api.stock.naver.com/marketindex/exchange/FX_USDKRW/prices?page=1&pageSize=5",
"https://api.stock.naver.com/chart/foreign/index/.INX/day?startDateTime=200401010000&endDateTime=202612020000",
]
for u in urls:
    try:
        with urllib.request.urlopen(urllib.request.Request(u,headers=UA),timeout=20) as r:
            b=r.read().decode(errors="replace"); print("OK",r.status,u,len(b),b[:300].replace("\n"," "),flush=True)
    except Exception as e: print("ERR",u,e,flush=True)
