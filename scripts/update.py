"""시세를 받아 온도·과거 통계를 계산하고 site/data 에 저장한다. 외부 패키지 없음.

python scripts/update.py            실제 자료 받기
python scripts/update.py --sample   화면 확인용 가짜 자료 만들기 (실제 시세 아님)
"""
import bisect, datetime as dt, json, math, os, random, shutil, statistics as st, sys, time
import urllib.error, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = os.path.join(ROOT, "site")
OUT = os.path.join(SITE, "data")
SAMPLE = "--sample" in sys.argv
PREV = os.environ.get("PREV_URL", "").rstrip("/")   # 받기에 실패하면 이전에 올린 자료를 재사용
# 브라우저인 척하면 야후가 거절한다. 프로그램임을 그대로 밝힌다.
UA = {"User-Agent": "asset-monitor/1.0 (+https://github.com/kuddi99/asset-monitor)"}
YEAR = 52
HORIZONS = {"6m": 26, "1y": 52, "3y": 156}
BAND = 10          # 온도 차이가 이 안이면 '비슷한 때'
PACE = 4           # 시세 요청 사이 간격(초)
MIN_CASES = 5      # 서로 겹치지 않는 사례가 이보다 적으면 판단하지 않음


def get_json(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=40) as r:
                return json.load(r)
        except Exception as e:
            err = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"{url[:90]} -> {err}")


# ---------------------------------------------------------------- 시세
def yahoo(symbol):
    now = int(time.time())
    q = f"?period1={now - 26 * 31557600}&period2={now}&interval=1d"
    err = None
    for host in ("query1", "query2"):
        try:
            j = get_json(f"https://{host}.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}{q}", 2)
            r = j["chart"]["result"][0]
            break
        except Exception as e:
            err = e
    else:
        raise RuntimeError(err)
    off = r["meta"].get("gmtoffset", 0)
    close = r["indicators"]["quote"][0]["close"]
    adj = (r["indicators"].get("adjclose") or [{}])[0].get("adjclose") or close
    out = {}
    for t, a, c in zip(r["timestamp"], adj, close):
        v = a if a is not None else c
        if v and v > 0:
            out[(dt.datetime(1970, 1, 1) + dt.timedelta(seconds=t + off)).date()] = v
    if len(out) < 60:
        raise RuntimeError("기록 부족")
    return sorted(out.items()), r["meta"].get("currency") or ""


def splice(main, old):
    """상장 전 기간을 같은 지수를 따르는 오래된 상품으로 잇는다."""
    d0, p0 = main[0]
    od = dict(old)
    if d0 not in od:
        return main
    k = p0 / od[d0]
    return [(d, p * k) for d, p in old if d < d0] + main


def sample_series(seed, years, mu, vol, last):
    rnd = random.Random(seed)
    d, end = dt.date.today() - dt.timedelta(days=int(years * 365.25)), dt.date.today()
    p, reg, out = 100.0, 1, []
    while d <= end:
        if d.weekday() < 5:
            if rnd.random() < (0.0012 if reg > 0 else 0.005):
                reg = -reg
            p *= math.exp((mu * 1.5 if reg > 0 else -vol * 1.1) / 252 + vol / math.sqrt(252) * rnd.gauss(0, 1))
            out.append((d, p))
        d += dt.timedelta(days=1)
    k = last / out[-1][1]
    return [(d, p * k) for d, p in out]


# ---------------------------------------------------------------- 계산
def weekly(daily):
    out = []
    for d, p in daily:
        key = d.isocalendar()[:2]
        if out and out[-1][2] == key:
            out[-1] = (d, p, key)
        else:
            out.append((d, p, key))
    return [(d, p) for d, p, _ in out]


def temps(wk):
    """매주의 온도. 그 시점까지의 자료만 쓴다(나중 자료를 섞지 않음)."""
    lp = [math.log(p) for _, p in wk]
    peak, mdd, n, s, s2, res = -1e9, 0.0, 0, 0.0, 0.0, []
    for i, x in enumerate(lp):
        peak = max(peak, x)
        dd = 1 - math.exp(x - peak)
        mdd = max(mdd, dd)
        if i:
            r = x - lp[i - 1]
            n += 1; s += r; s2 += r * r
        if i < 3 * YEAR:
            res.append(None)
            continue
        vol = math.sqrt(max(s2 / n - (s / n) ** 2, 1e-12) * YEAR)
        mu = s / n * YEAR
        z = [((x - lp[i - h * YEAR]) / h - mu) / (vol / math.sqrt(h)) for h in (1, 3, 5) if i >= h * YEAR]
        t = 50 + 25 * sum(z) / len(z) - 30 * (dd / mdd if mdd > 0.02 else 0)
        res.append(100 / (1 + math.exp(-(t - 50) / 22)))   # 0과 100에 눌러붙지 않게 완만하게 줄임
    return res


def trends(daily, wk):
    """50일·200일 평균으로 본 흐름(매주 마지막 날 기준): 1 상승, 0 정체, -1 하락."""
    p, at, s50, s200 = [x for _, x in daily], {}, 0.0, 0.0
    for i, (d, x) in enumerate(daily):
        s50 += x - (p[i - 50] if i >= 50 else 0)
        s200 += x - (p[i - 200] if i >= 200 else 0)
        if i < 199:
            at[d] = 0
        else:
            m, l = s50 / 50, s200 / 200
            at[d] = 1 if x > m > l else -1 if x < m < l else 0
    return [at[d] for d, _ in wk]


def band_name(t):
    return None if t is None else ["싸다", "약간 싸다", "보통", "약간 비싸다", "비싸다"][min(4, int(round(t) // 20))]


def odds(wk, tp, tr):
    p, last, res = [x for _, x in wk], len(wk) - 1, {}
    for name, h in HORIZONS.items():
        cand = [i for i in range(last - h + 1) if tp[i] is not None]
        fwd = {i: p[i + h] / p[i] - 1 for i in cand}
        if tp[last] is None or len(cand) < YEAR:
            res[name] = {"v": "none"}
            continue
        near = [i for i in cand if abs(tp[i] - tp[last]) <= BAND]
        same = [i for i in near if tr[i] == tr[last]]

        def separate(ix):
            c, prev = [], -10 ** 6
            for i in ix:
                if i - prev >= h:
                    c.append(i); prev = i
            return c
        use, trend_used = same, True
        if len(separate(same)) < MIN_CASES:
            use, trend_used = near, False
        a, b = summary([fwd[i] for i in use]), summary([fwd[i] for i in cand])
        cases = len(separate(use))
        r = {"n": cases, "w": len(use), "trend": trend_used, "base": b, "m": use, "from": str(wk[cand[0]][0])}
        if a:
            r.update(a)
        if cases < MIN_CASES:
            r["v"] = "few"
        else:
            dw, de = a["win"] - b["win"], a["ev"] - b["ev"]
            if a["ev"] <= 0 or (dw <= -.05 and de < 0):
                r["v"] = "bad"
            elif dw >= .05 and de > 0:
                r["v"] = "good"
            else:
                r["v"] = "mid"
        res[name] = r
    return res


def summary(f):
    if not f:
        return None
    up, dn = [x for x in f if x > 0], [x for x in f if x <= 0]
    g, l = (sum(up) / len(up) if up else 0), (-sum(dn) / len(dn) if dn else 0)
    return {"win": round(len(up) / len(f), 4), "gain": round(g, 4), "loss": round(l, 4),
            "ratio": round(g / l, 2) if l > 0 else None, "ev": round(sum(f) / len(f), 4),
            "med": round(st.median(f), 4), "worst": round(min(f), 4)}


def stats(daily):
    """화면 표시용 숫자(최근 20년, 일별)."""
    end = daily[-1][0]
    cut = [x for x in daily if x[0] >= shift(end, 20)] or daily
    ds, ps = [d for d, _ in daily], [p for _, p in daily]
    last = ps[-1]

    def ago(y):
        t = shift(end, y)
        i = bisect.bisect_right(ds, t) - 1
        return (last / ps[i]) ** (1 / y) - 1 if i >= 0 else None
    peak = mdd = 0
    years = {}
    ypeak = {}
    for d, p in cut:
        peak = max(peak, p); mdd = min(mdd, p / peak - 1)
        ypeak[d.year] = max(ypeak.get(d.year, 0), p)
        years[d.year] = min(years.get(d.year, 0), p / ypeak[d.year] - 1)
    full = [v for y, v in years.items() if cut[0][0].year < y < end.year]
    hi = max(cut, key=lambda x: x[1])
    span = (end - cut[0][0]).days / 365.25
    i = bisect.bisect_left(ds, dt.date(end.year, 1, 1)) - 1
    f = lambda v: None if v is None else round(v, 4)
    return {"d": str(end), "p": round(last, 4), "chg": f(last / ps[-2] - 1), "ytd": f(last / ps[i] - 1) if i >= 0 else None,
            "r1": f(ago(1)), "r3": f(ago(3)), "r5": f(ago(5)), "cagr": f((last / cut[0][1]) ** (1 / span) - 1),
            "yrs": round(span, 1), "mdd": f(mdd), "dd": f(last / hi[1] - 1), "hi": str(hi[0]),
            "ydd": f(st.median(full)) if full else None}


def shift(d, y):
    try:
        return d.replace(year=d.year - y)
    except ValueError:
        return d.replace(year=d.year - y, day=28)


def analyse(daily):
    wk = weekly(daily)
    tp, tr = temps(wk), trends(daily, wk)
    o = odds(wk, tp, tr)
    row = stats(daily)
    row.update(t=None if tp[-1] is None else round(tp[-1], 1), band=band_name(tp[-1]), tr=tr[-1],
               o={k: {a: b for a, b in v.items() if a != "m"} for k, v in o.items()})
    sig = lambda x: float(f"{x:.5g}")
    det = {"d": [str(d) for d, _ in wk], "p": [sig(p) for _, p in wk],
           "t": [None if x is None else round(x) for x in tp], "m": {k: v.get("m", []) for k, v in o.items()}}
    return row, det


def to_krw(daily, fx):
    fd, fp = [d for d, _ in fx], [p for _, p in fx]
    out = []
    for d, p in daily:
        i = bisect.bisect_right(fd, d) - 1
        if i >= 0:
            out.append((d, p * fp[i]))
    return out


# ---------------------------------------------------------------- 부동산
KB = "https://data-api.kbland.kr/bfmstat/weekMnthlyHuseTrnd/"
REGIONS = [("서울", "1100000000"), ("경기", "4100000000"), ("대구", "2700000000"), ("대전", "3000000000"), ("전주", "5211000000")]


def kb(path, code=None, **kw):
    q = {"매물종별구분": "01", "기간": "40", **kw}
    if code:
        q["지역코드"] = code
    b = get_json(KB + path + "?" + urllib.parse.urlencode(q))["dataBody"]
    if str(b.get("resultCode")) != "11000":
        raise RuntimeError(f"KB {path} 응답 {b.get('resultCode')}")
    dates = b["data"]["날짜리스트"]
    # dataList 끝에 증감률이 덧붙어 오므로 날짜 개수만큼만 쓴다
    return {r["지역코드"]: (r["지역명"], {d: float(v) for d, v in zip(dates, r["dataList"]) if v is not None})
            for r in b["data"]["데이터리스트"]}


def kb_all():
    sale = {"매매전세코드": "01"}
    got = {"ix": {}, "sq": {}, "js": {}}
    parent = {}
    for code in (None, "1100000000", "4100000000", "2700000000", "3000000000", "5200000000"):
        for key, path, kw in (("ix", "priceIndex", {"월간주간구분코드": "01", **sale}), ("sq", "avgPrcPerSqmt", sale), ("js", "dealCntstTnantRato", {})):
            r = kb(path, code, **kw)
            got[key].update(r)
            if code:
                for c in r:
                    parent[c] = code
            time.sleep(.5)
    return got, parent


def sample_kb():
    ms, y, m = [], 2003, 1
    t = dt.date.today()
    while (y, m) < (t.year, t.month):
        ms.append(f"{y}{m:02d}"); m += 1
        if m > 12: y, m = y + 1, 1
    subs = {"1100000000": ["예시구 1", "예시구 2", "예시구 3"], "4100000000": ["예시시 1", "예시시 2", "예시시 3"], "2700000000": ["예시구 A", "예시구 B"],
            "3000000000": ["예시구 C", "예시구 D"], "5211000000": ["전주시 완산구", "전주시 덕진구"]}
    got, parent = {"ix": {}, "sq": {}, "js": {}}, {}
    def add(code, name, seed, sq):
        rnd = random.Random(seed); v, g, ix = 100., 0, {}
        for d in ms:
            g = .93 * g + rnd.gauss(.018, .16); v *= 1 + g / 100; ix[d] = v
        got["ix"][code] = (name, ix)
        got["sq"][code] = (name, {d: sq * ix[d] / v for d in ms if d >= "201304"})
        got["js"][code] = (name, {d: max(38, min(82, 66 - (ix[d] / v - .8) * 55)) for d in ms if d >= "201112"})
    for k, (n, c) in enumerate(REGIONS):
        add(c, n, 50 + k, [1900, 800, 450, 470, 350][k])
        for q, s in enumerate(subs[c]):
            sc = c[:4] + f"{(q + 1) * 11}0000" if c != "5211000000" else ["5211100000", "5211300000"][q]
            add(sc, s, 100 + 10 * k + q, [1900, 800, 450, 470, 350][k] * (.7 + .3 * q)); parent[sc] = c
    return got, parent


def pct_rank(hist, v):
    return 100 * (sum(x < v for x in hist) + .5 * sum(x == v for x in hist)) / len(hist)


def re_row(code, got):
    name, ix = got["ix"][code]
    ds = sorted(ix)
    v = [ix[d] for d in ds]
    n = len(v)
    if n < 13:
        return None
    sq, js = got["sq"].get(code, ("", {}))[1], got["js"].get(code, ("", {}))[1]
    peak = mdd = 0
    for x in v:
        peak = max(peak, x); mdd = min(mdd, x / peak - 1)
    ly = [i for i, d in enumerate(ds) if d[:4] < ds[-1][:4]]
    g3 = [v[i] / v[i - 36] - 1 for i in range(36, n)]
    parts = []
    if len(g3) >= 60:
        parts.append(pct_rank(g3, g3[-1]))
    jv = [js[d] for d in sorted(js)]
    if len(jv) >= 60:
        parts.append(100 - pct_rank(jv, jv[-1]))
    t = sum(parts) / 2 if len(parts) == 2 else None
    ann = lambda m: round((v[-1] / v[-1 - m]) ** (12 / m) - 1, 4) if n > m else None
    lsq = sq[max(sq)] if sq else None
    return {"c": code, "n": name, "m": ds[-1], "mom": round(v[-1] / v[-2] - 1, 4), "ytd": round(v[-1] / v[ly[-1]] - 1, 4) if ly else None,
            "r1": ann(12), "r3": ann(36), "r5": ann(60), "r10": ann(120), "mdd": round(mdd, 4), "dd": round(v[-1] / max(v) - 1, 4),
            "hi": ds[v.index(max(v))], "sq": round(lsq, 1) if lsq else None, "p84": round(lsq * 84 / 10000, 2) if lsq else None,
            "js": round(jv[-1], 1) if jv else None, "t": None if t is None else round(t, 1), "band": band_name(t),
            "since": ds[0]}


def realestate():
    got, parent = sample_kb() if SAMPLE else kb_all()
    regs = []
    for name, code in REGIONS:
        row = re_row(code, got)
        if not row:
            raise RuntimeError(f"KB {name} 자료 없음")
        row["n"] = name
        if name == "전주":
            subs = [c for c in got["ix"] if c.startswith("5211") and c != code]
        else:
            subs = [c for c in got["ix"] if parent.get(c) == code]
        row["subs"] = [r for r in (re_row(c, got) for c in subs) if r]
        ix = got["ix"][code][1]
        ds = sorted(d for d in ix if d >= "200301")
        row["ser"] = {"d": ds, "ix": [round(ix[d], 2) for d in ds],
                      "js": [round(got["js"][code][1][d], 1) if d in got["js"][code][1] else None for d in ds]}
        regs.append(row)
    return {"m": regs[0]["m"], "regions": regs}


# ---------------------------------------------------------------- 실행
def previous(path):
    if not PREV or SAMPLE:
        return None
    try:
        return get_json(f"{PREV}/data/{path}", 1)
    except Exception:
        return None


def dump(path, obj):
    with open(os.path.join(OUT, path), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def main():
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(os.path.join(OUT, "p"))
    ticks = json.load(open(os.path.join(ROOT, "scripts", "tickers.json"), encoding="utf-8"))
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    raw, fails, ok, t0 = {}, [], 0, time.time()

    def fetch(sym):
        if sym not in raw:
            time.sleep(PACE)   # 몰아서 요청하면 야후가 몇 분간 거절한다
            raw[sym] = yahoo(sym)
        return raw[sym]

    prev = previous("index.json") or {}
    prev_rows = {r["id"]: r for r in prev.get("assets", [])}
    fx = None
    if SAMPLE:
        fx = sample_series(1, 25, .01, .09, 1300)
    else:
        try:
            fx = fetch("KRW=X")[0]
        except Exception as e:
            print("환율 실패", e)
    rows = []
    order = {t["id"]: k for k, t in enumerate(ticks)}
    todo, second = list(ticks), []
    while todo:
        t = todo.pop(0)
        k, again = order[t["id"]], t["id"] in second
        meta = {a: t[a] for a in ("id", "n", "k", "lev", "base", "px", "core") if a in t}
        try:
            if SAMPLE:
                vol = .55 if t["k"] == "가상자산" else .17 * t.get("lev", 1)
                usd = not (t["y"].endswith((".KS", "=X")) or t["k"] in ("한국 지수", "아시아 지수", "유럽 지수", "미주 지수"))
                daily, cur = sample_series(k + 7, 12 if t["id"] in ("BTC", "SCHD") else 4 if t["id"] == "JEPI" else 24, .13, vol, 100 + 7 * k), "USD" if usd else "KRW"
            else:
                daily, cur = fetch(t["y"])
                if t.get("splice"):
                    daily = splice(daily, fetch(t["splice"])[0])
            row, det = analyse(daily)
            out = {"l": det}
            row = {**meta, "cur": cur, "ok": now, "l": row}
            if cur == "USD" and fx and not t.get("px") and t["k"] != "환율":
                row["w"], out["w"] = analyse(to_krw(daily, fx))
            dump(f"p/{t['id']}.json", out)
            rows.append(row); ok += 1
        except Exception as e:
            print(f"실패 {time.time() - t0:.0f}초", t["id"], e)
            if not again:
                second.append(t["id"])
                if ok == 0 and len(second) >= 6:
                    fails = [x["id"] for x in ticks]
                    break   # 처음부터 계속 실패하면 접속 자체가 막힌 것
                todo.append(t)   # 맨 뒤에서 한 번 더 시도
                if len(todo) == len(second):
                    time.sleep(120)
                continue
            fails.append(t["id"])
            old, det = prev_rows.get(t["id"]), previous(f"p/{t['id']}.json")
            if old and det:
                dump(f"p/{t['id']}.json", det)
                rows.append(old)
    rows.sort(key=lambda r: order.get(r["id"], 999))
    try:
        re = realestate(); re["ok"] = now
        print(f"부동산 받음 {time.time() - t0:.0f}초")
    except Exception as e:
        print("부동산 실패", e); fails.append("부동산")
        re = previous("re.json") or {"regions": []}
    if ok < len(ticks) * .5:
        sys.exit(f"시세를 {ok}/{len(ticks)}개만 받아 갱신을 중단합니다. 기존 사이트는 그대로 유지됩니다.")
    dump("re.json", re)
    dump("index.json", {"at": now, "sample": SAMPLE, "fails": fails, "assets": rows})
    print(f"완료: 시세 {ok}/{len(ticks)}, 부동산 {len(re['regions'])}개 지역, 실패 {fails}")


if __name__ == "__main__":
    main()
