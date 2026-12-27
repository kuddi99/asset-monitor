import urllib.request,time
UA="asset-monitor/1.0 (+https://github.com/kuddi99/asset-monitor)"
for n,u in [("yahoo QLD","https://query1.finance.yahoo.com/v8/finance/chart/QLD?range=5d&interval=1d"),
 ("yahoo KS11","https://query2.finance.yahoo.com/v8/finance/chart/%5EKS11?range=5d&interval=1d"),
 ("naver KOSPI","https://api.finance.naver.com/siseJson.naver?symbol=KOSPI&requestType=1&startTime=20001201&endTime=20261227&timeframe=day"),
 ("naver 069500","https://api.finance.naver.com/siseJson.naver?symbol=069500&requestType=1&startTime=20001201&endTime=20261227&timeframe=day"),
 ("fred FX","https://fred.stlouisfed.org/graph/fredgraph.csv?id=DEXKOUS"),
 ("fred NDX","https://fred.stlouisfed.org/graph/fredgraph.csv?id=NASDAQ100"),
 ("stooq QLD","https://stooq.com/q/d/l/?s=qld.us&i=d"),
 ("nasdaq QLD","https://api.nasdaq.com/api/quote/QLD/historical?assetclass=etf&fromdate=2006-01-01&limit=9999&todate=2026-12-27"),
 ("upbit BTC","https://api.upbit.com/v1/candles/weeks?market=KRW-BTC&count=200"),
 ("coinbase","https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=86400")]:
    t=time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(u,headers={"User-Agent":UA}),timeout=25) as r:
            b=r.read(); print("RES",n,r.status,len(b),f"{time.time()-t:.1f}s",b[:110],b[-110:])
    except Exception as e:
        body=getattr(e,'read',lambda:b'')()[:120]; print("RES",n,"FAIL",repr(e)[:120],body)
    time.sleep(1)
