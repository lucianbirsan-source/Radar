#!/usr/bin/env python3
"""Radar — scanerul care rulează pe GitHub Actions.

Citește lista din config.json, descarcă lumânări reale (Yahoo Finance),
calculează EMA 50/100/200, RSI 14 și divergențele pe 1H, 4H, zi și lună,
plus un scor fundamental pentru acțiuni. Scrie docs/data.json pentru
aplicație și trimite email din Gmail doar când apare un semnal nou.
"""
import json
import math
import os
import smtplib
import ssl
import sys
import time
import traceback
from datetime import datetime, timezone
from email.mime.text import MIMEText
from email.utils import formataddr
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG_P = os.path.join(ROOT, "config.json")
STATE_P = os.path.join(ROOT, "radar", "state.json")
OUT_P = os.path.join(ROOT, "docs", "data.json")
TZ = ZoneInfo("Europe/Bucharest")

TFS = ["1H", "4H", "1D", "1M"]
TFN = {"1H": "1 oră", "4H": "4 ore", "1D": "zi", "1M": "lună"}
SIGN = {"buy": "CUMPĂRARE", "sell": "VÂNZARE", "neutral": "neutru"}
MK = {
    "ro": dict(label="BVB", cur="RON", r=12.0, gt=3.0, rf=7.0),
    "us": dict(label="SUA", cur="USD", r=9.0, gt=2.5, rf=4.5),
    "cr": dict(label="Cripto", cur="USD"),
}
# stablecoin-uri și tokenuri „împachetate” care dublează alte monede
SKIP = {"USDT", "USDC", "DAI", "USDE", "FDUSD", "TUSD", "USDD", "PYUSD", "USDS", "BUSD", "USD1",
        "RLUSD", "USDTB", "USDF", "GHO", "FRAX", "USDG", "XAUT", "PAXG", "WBTC", "STETH", "WSTETH",
        "WETH", "WEETH", "CBBTC", "WBETH", "BSC-USD", "SUSDS", "SUSDE", "BUIDL", "USDX", "EURC"}


# ---------------------------------------------------------------- utilitare
def num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else v


def rnd(x, d=4):
    v = num(x)
    return None if v is None else round(v, d)


def pct(x):
    v = num(x)
    return None if v is None else v * 100


def clamp(v, a, b):
    return max(a, min(b, v))


def fmt(v, d=2):
    if v is None:
        return "–"
    s = f"{v:,.{d}f}".replace(",", " ").replace(".", ",")
    return s.rstrip("0").rstrip(",") if "," in s else s


def load_json(p, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------- surse de date
def ysym(mk, tk):
    if mk == "ro":
        return tk + ".RO"
    if mk == "cr":
        return tk + "-USD"
    return tk.replace(".", "-")


def clean_jumps(df, k=4.0):
    """Taie istoricul dinaintea ultimului salt absurd de preț (ex. denominarea leului
    din 2005 sau un split neajustat), ca EMA-urile lungi să nu fie stricate."""
    if df is None or len(df) < 3:
        return df
    c = df["Close"].values
    r = c[1:] / c[:-1]
    bad = np.where((r > k) | (r < 1 / k))[0]
    if len(bad):
        df = df.iloc[bad[-1] + 1:]
    return df


def yahoo_hist(sym, period, interval):
    import yfinance as yf
    for attempt in range(3):
        try:
            df = yf.Ticker(sym).history(period=period, interval=interval, auto_adjust=True)
            if df is not None and len(df):
                return df[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
        except Exception as e:  # rețea, limitare Yahoo
            print(f"  {sym} {interval}: {e}")
        time.sleep(2 + attempt * 4)
    return None


def binance_hist(tk, interval, limit=1000):
    """Lumânări de la Binance (perechea <TK>USDT), aceleași ca BINANCE:<TK>USDT din TradingView."""
    import requests
    for host in ("https://data-api.binance.vision", "https://api.binance.com"):
        try:
            r = requests.get(host + "/api/v3/klines", params=dict(symbol=tk + "USDT", interval=interval, limit=limit), timeout=20)
            if r.status_code != 200:
                continue
            k = r.json()
            if not k:
                return None
            df = pd.DataFrame(k, columns=list(range(len(k[0]))))
            out = pd.DataFrame({"Open": df[1].astype(float), "High": df[2].astype(float), "Low": df[3].astype(float),
                                "Close": df[4].astype(float), "Volume": df[5].astype(float)})
            out.index = pd.to_datetime(df[0], unit="ms", utc=True)
            return out
        except Exception as e:
            print(f"  Binance {tk} {interval} ({host}): {e}")
    return None


def yahoo_fund(sym):
    import yfinance as yf
    t = yf.Ticker(sym)
    info, div, inc = {}, None, None
    try:
        info = t.info or {}
    except Exception as e:
        print(f"  {sym} info: {e}")
    try:
        div = t.dividends
    except Exception:
        pass
    try:
        inc = t.income_stmt
    except Exception:
        pass
    return info, div, inc


def coingecko_top(n=5):
    import requests
    r = requests.get("https://api.coingecko.com/api/v3/coins/markets",
                     params=dict(vs_currency="usd", order="market_cap_desc", per_page=40, page=1),
                     headers={"accept": "application/json"}, timeout=25)
    r.raise_for_status()
    out = []
    for c in r.json():
        s = str(c.get("symbol", "")).upper()
        p = num(c.get("current_price"))
        if s in SKIP or (p and 0.97 < p < 1.03):
            continue
        out.append(dict(tk=s, name=c.get("name") or s))
        if len(out) == n:
            break
    return out


# testele înlocuiesc aceste trei funcții
FETCH, FUND, TOP, BINANCE = yahoo_hist, yahoo_fund, coingecko_top, binance_hist


# ---------------------------------------------------------------- indicatori
def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def rma(x, n):
    """Media Wilder (ca ta.rma din TradingView): pornește cu media simplă a primelor n valori."""
    x = np.asarray(x, dtype=float)
    out = np.full(len(x), np.nan)
    ok = np.where(~np.isnan(x))[0]
    if len(ok) == 0 or len(x) - ok[0] < n:
        return out
    s = ok[0]
    out[s + n - 1] = x[s:s + n].mean()
    for i in range(s + n, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def rsi(s, n=14):
    d = s.diff().values
    au = rma(np.where(np.isnan(d), np.nan, np.maximum(d, 0)), n)
    ad = rma(np.where(np.isnan(d), np.nan, np.maximum(-d, 0)), n)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(ad == 0, 100.0, 100 - 100 / (1 + au / ad))
    r[np.isnan(au)] = np.nan
    return pd.Series(r, index=s.index)


def resample(df, rule):
    if df is None or not len(df):
        return None
    return df.resample(rule, origin="start_day").agg(
        {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    ).dropna(subset=["Close"])


def divergence(df, r, lb=5, fresh=8):
    """Ultima divergență RSI regulată, confirmată de pivoți (ca indicatorul Pine).
    Raportată doar dacă pivotul a fost confirmat în ultimele `fresh` bare."""
    rv, lo, hi = r.values, df["Low"].values, df["High"].values
    n = len(rv)
    pl, ph = [], []
    for i in range(lb, n - lb):
        w = rv[i - lb:i + lb + 1]
        if np.isnan(w).any():
            continue
        if rv[i] == w.min():
            pl.append(i)
        if rv[i] == w.max():
            ph.append(i)
    bull = bear = None
    if len(pl) >= 2:
        a, b = pl[-2], pl[-1]
        if lo[b] < lo[a] and rv[b] > rv[a] and b + lb >= n - 1 - fresh:
            bull = b
    if len(ph) >= 2:
        a, b = ph[-2], ph[-1]
        if hi[b] > hi[a] and rv[b] < rv[a] and b + lb >= n - 1 - fresh:
            bear = b
    if bull is not None and (bear is None or bull > bear):
        return "bullish"
    if bear is not None:
        return "bearish"
    return "none"


def signal(d):
    c, e50, e200, r = d["close"], d["ema50"], d["ema200"], d["rsi"]
    tr = None if None in (c, e50, e200) else (1 if c > e200 and e50 > e200 else -1 if c < e200 and e50 < e200 else 0)
    rs = None if r is None else (1 if r < 30 or (r < 40 and tr == 1) else -1 if r > 70 or (r > 60 and tr == -1) else 0)
    dv = {"bullish": 1, "bearish": -1}.get(d["div"], 0)
    if tr is None and rs is None:
        return dict(tr=None, rs=None, dv=dv, score=None, sig=None)
    s = (tr or 0) + (rs or 0) + dv
    return dict(tr=tr, rs=rs, dv=dv, score=s, sig="buy" if s >= 2 else "sell" if s <= -2 else "neutral")


def adx_atr(df, n=14):
    """ADX, +DI, -DI și ATR, toate cu media Wilder (ca în TradingView)."""
    h, l, c = df["High"].values.astype(float), df["Low"].values.astype(float), df["Close"].values.astype(float)
    pc = np.r_[np.nan, c[:-1]]
    tr = np.nanmax(np.vstack([h - l, np.abs(h - pc), np.abs(l - pc)]), axis=0)
    tr[0] = np.nan
    up, dn = np.r_[np.nan, np.diff(h)], np.r_[np.nan, -np.diff(l)]
    pdm = np.where((up > dn) & (up > 0), up, 0.0)
    mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
    pdm[0] = mdm[0] = np.nan
    atr = rma(tr, n)
    with np.errstate(divide="ignore", invalid="ignore"):
        pdi = 100 * rma(pdm, n) / atr
        mdi = 100 * rma(mdm, n) / atr
        dx = 100 * np.abs(pdi - mdi) / (pdi + mdi)
    adx = rma(dx, n)
    last = lambda a: None if np.isnan(a[-1]) else float(a[-1])
    return last(adx), last(pdi), last(mdi), last(atr)


def vol_ratio(df, n=20):
    """Volumul ultimei lumânări ÎNCHISE față de media celor n dinainte (lumânarea curentă e incompletă)."""
    if "Volume" not in df or len(df) < n + 2:
        return None
    v = df["Volume"].values.astype(float)
    base = v[-n - 2:-2]
    m = np.nanmean(base) if len(base) else np.nan
    if not m or np.isnan(m) or np.isnan(v[-2]) or np.count_nonzero(base) < n // 2:
        return None
    return float(v[-2] / m)


def cmf(df, n=20):
    """Chaikin Money Flow pe ultimele n lumânări ÎNCHISE: peste 0 banii intră, sub 0 ies."""
    if "Volume" not in df or len(df) < n + 1:
        return None
    x = df.iloc[-n - 1:-1]
    h, l, c, v = (x[k].values.astype(float) for k in ("High", "Low", "Close", "Volume"))
    rng = h - l
    with np.errstate(divide="ignore", invalid="ignore"):
        mfm = np.where(rng > 0, ((c - l) - (h - c)) / rng, 0.0)
    vs = np.nansum(v)
    if not vs or np.count_nonzero(v) < n // 2:
        return None
    return float(np.nansum(mfm * v) / vs)


def analyze_tf(df):
    if df is None or len(df) < 30:
        return None
    c = df["Close"]
    r = rsi(c)
    adx, pdi, mdi, atr = adx_atr(df)
    d = dict(
        close=rnd(c.iloc[-1], 6),
        ema50=rnd(ema(c, 50).iloc[-1], 6) if len(c) >= 50 else None,
        ema100=rnd(ema(c, 100).iloc[-1], 6) if len(c) >= 100 else None,
        ema200=rnd(ema(c, 200).iloc[-1], 6) if len(c) >= 200 else None,
        rsi=rnd(r.iloc[-1], 2),
        div=divergence(df, r),
        adx=rnd(adx, 1), pdi=rnd(pdi, 1), mdi=rnd(mdi, 1), atr=rnd(atr, 6), vr=rnd(vol_ratio(df), 2), cmf=rnd(cmf(df), 3),
        bars=int(len(df)),
        t=df.index[-1].isoformat(),
    )
    d.update(signal(d))
    d["raw"] = d["sig"]
    return d


# ---------------------------------------------------------------- filtre ascunse
HIGHER = {"1H": ["4H", "1D"], "4H": ["1D"], "1D": ["1M"], "1M": []}
ADX_MIN, VOL_MIN, CMF_MIN, EXT_MAX = 25, 0.7, 0.05, 3.0
FILTER_V = 3  # crește la fiecare schimbare de reguli, ca statistica din Istoric să nu amestece semnalele


def apply_filters(tf, regime=0):
    """Semnalul brut trece doar dacă:
    1) niciun interval mai mare nu are trend contra (1H se uită la 4H și zi, 4H la zi, ziua la lună);
    2) nu există trend puternic contra (ADX >= 25 cu DI-ul opus);
    3) volumul lumânării închise nu e slab (sub 70% din medie), cu excepția semnalelor foarte puternice (scor 3);
    4) banii nu curg în sens opus (Chaikin Money Flow pe 20 de lumânări, prag ±0,05);
    5) prețul nu e deja prea departe de EMA 50 (peste 3 × ATR): intrare târzie, risc de revenire;
    6) la cumpărare, piața generală nu e în scădere (S&P 500 pentru SUA, Bitcoin pentru restul cripto).
       Vânzările nu se opresc aici: sunt avertismente de ieșire și contează și în piață bună."""
    for k in TFS:
        d = tf.get(k)
        if not d or "raw" not in d:
            continue
        d["sig"], d["blk"] = d["raw"], None
        if d["raw"] not in ("buy", "sell"):
            continue
        s = 1 if d["raw"] == "buy" else -1
        why = None
        for h in HIGHER[k]:
            if (tf.get(h) or {}).get("tr") == -s:
                why = f"contra trendului pe {TFN[h]}"
                break
        if not why and d.get("adx") is not None and d["adx"] >= ADX_MIN and d.get("pdi") is not None:
            if (s == 1 and d["mdi"] > d["pdi"]) or (s == -1 and d["pdi"] > d["mdi"]):
                why = f"trend puternic contra (ADX {fmt(d['adx'], 0)})"
        if not why and d.get("vr") is not None and d["vr"] < VOL_MIN and abs(d.get("score") or 0) < 3:
            why = f"volum slab ({fmt(d['vr'] * 100, 0)}% din medie)"
        if not why and d.get("cmf") is not None and s * d["cmf"] < -CMF_MIN:
            why = f"{'banii ies' if s == 1 else 'banii intră'} (CMF {fmt(d['cmf'], 2)})"
        if not why and d.get("atr") and d.get("ema50") is not None:
            ext = (d["close"] - d["ema50"]) / d["atr"]
            if s * ext > EXT_MAX:
                why = f"preț prea întins față de EMA 50 ({fmt(abs(ext), 1)} × ATR)"
        if not why and s == 1 and regime == -1:
            why = "piața generală e în scădere"
        if why:
            d["sig"], d["blk"] = "neutral", why
    return tf


def levels(d):
    """Stop și țintă din ATR: stop la 1,5 × ATR, țintă la 3 × ATR (risc/câștig 1:2)."""
    if not d or not d.get("atr") or d.get("close") is None:
        return None
    c, a = d["close"], d["atr"]
    if d["sig"] == "buy":
        return c - 1.5 * a, c + 3 * a
    if d["sig"] == "sell":
        return c + 1.5 * a, c - 3 * a
    return None


def reason(d):
    if not d:
        return ""
    p = []
    if d["tr"] == 1:
        p.append("preț și EMA 50 peste EMA 200")
    elif d["tr"] == -1:
        p.append("preț și EMA 50 sub EMA 200")
    if d["rsi"] is not None:
        p.append(f"RSI {fmt(d['rsi'], 1)}")
    if d["div"] in ("bullish", "bearish"):
        p.append(f"divergență {d['div']}")
    if d.get("adx") is not None:
        p.append(f"ADX {fmt(d['adx'], 0)}")
    if d.get("vr") is not None:
        p.append(f"volum {fmt(d['vr'] * 100, 0)}% din medie")
    if d.get("cmf") is not None:
        p.append(f"CMF {fmt(d['cmf'], 2)}")
    return ", ".join(p)


# ---------------------------------------------------------------- fundamental
def dcf(base, g1, r, gt):
    if not base or base <= 0 or r <= gt:
        return None
    r, gt, g1 = r / 100, gt / 100, g1 / 100
    v, c = 0.0, base
    for y in range(1, 11):
        g = g1 if y <= 5 else g1 + (gt - g1) * (y - 5) / 5
        c *= 1 + g
        v += c / (1 + r) ** y
    return v + c * (1 + gt) / (r - gt) / (1 + r) ** 10


def cagr(a, b, years):
    a, b = num(a), num(b)
    if not a or not b or a <= 0 or b <= 0 or years <= 0:
        return None
    return ((b / a) ** (1 / years) - 1) * 100


def fundamentals(mk, tk, price):
    info, div, inc = FUND(ysym(mk, tk))
    g = lambda k: num(info.get(k))
    d = dict(
        name=info.get("longName") or info.get("shortName"), sector=info.get("sector"),
        currency=info.get("currency"), pe=g("trailingPE"), pb=g("priceToBook"), target=g("targetMeanPrice"),
        eps=g("trailingEps"), roe=pct(g("returnOnEquity")), margin=pct(g("profitMargins")),
        revG=pct(g("revenueGrowth")), epsG=pct(g("earningsGrowth")), de=g("debtToEquity"),
        cr=g("currentRatio"), payout=pct(g("payoutRatio")),
        fin=(info.get("sector") == "Financial Services"),
    )
    fcf, sh, debt, cash, ebitda = g("freeCashflow"), g("sharesOutstanding"), g("totalDebt"), g("totalCash"), g("ebitda")
    d["fcfps"] = fcf / sh if fcf is not None and sh else None
    d["ndEbitda"] = (debt - (cash or 0)) / ebitda if debt is not None and ebitda and ebitda > 0 else None
    # dividende din istoricul plăților
    d["divY"], d["streak"], d["divG5"] = None, None, None
    try:
        if div is not None and len(div):
            div = div.copy()
            div.index = pd.to_datetime(div.index, utc=True)
            now = pd.Timestamp.now(tz="UTC")
            last12 = float(div[div.index > now - pd.Timedelta(days=365)].sum())
            d["divY"] = last12 / price * 100 if price else None
            years = div.groupby(div.index.year).sum()
            cy = now.year
            y = max(years.index)
            streak = 0
            if y >= cy - 1:
                while y in years.index and years[y] > 0:
                    streak += 1
                    y -= 1
            d["streak"] = streak
            full = years[years.index < cy]
            if len(full) and (cy - 1) in full.index and (cy - 6) in full.index:
                d["divG5"] = cagr(full[cy - 6], full[cy - 1], 5)
        elif div is not None:
            d["divY"], d["streak"] = 0.0, 0
    except Exception:
        pass
    # trecut, din situațiile anuale
    d["rev3"] = d["ni3"] = d["mPrev"] = d["cov"] = None
    try:
        if inc is not None and len(inc.columns):
            rev = inc.loc["Total Revenue"].dropna().sort_index() if "Total Revenue" in inc.index else None
            ni = inc.loc["Net Income"].dropna().sort_index() if "Net Income" in inc.index else None
            if rev is not None and len(rev) >= 3:
                d["rev3"] = cagr(rev.iloc[0], rev.iloc[-1], len(rev) - 1)
            if ni is not None and len(ni) >= 3:
                d["ni3"] = cagr(ni.iloc[0], ni.iloc[-1], len(ni) - 1)
            if rev is not None and ni is not None and len(rev) >= 2 and len(ni) >= 2:
                d["mPrev"] = float(ni.iloc[-2]) / float(rev.iloc[-2]) * 100 if rev.iloc[-2] else None
                d["mNow"] = float(ni.iloc[-1]) / float(rev.iloc[-1]) * 100 if rev.iloc[-1] else None
            if "EBIT" in inc.index and "Interest Expense" in inc.index:
                e, ie = num(inc.loc["EBIT"].iloc[0]), num(inc.loc["Interest Expense"].iloc[0])
                if e is not None and ie:
                    d["cov"] = e / abs(ie)
    except Exception:
        pass
    return d


def score(d, mk, price):
    m = MK[mk]
    gs = sorted(x for x in (d.get("ni3"), d.get("epsG"), d.get("revG")) if x is not None)
    growth = (gs[len(gs) // 2] if len(gs) % 2 else (gs[len(gs) // 2 - 1] + gs[len(gs) // 2]) / 2) if gs else None
    # mediana creșterilor, limitată: nimeni nu crește 20%+ pe an 5 ani la rând fără risc mare
    g1 = round(clamp(growth if growth is not None else 5, -5, 15) * 2) / 2
    eps, fcf = d["eps"], d["fcfps"]
    use_fcf = not d["fin"] and fcf is not None and fcf > 0 and (eps is None or eps <= 0 or fcf >= 0.5 * eps)
    base = fcf if use_fcf else eps
    fv = dcf(base, g1, m["r"], m["gt"])
    disc = (fv - price) / fv * 100 if fv and price else None
    # DCF-ul nu are sens când rezultatul e la ani-lumină de preț (IPO recent, companie ciclică,
    # profit de vârf): atunci nu-l punem la socoteală și îl marcăm „nesigur”.
    dcf_ok = bool(fv and price and 0.4 <= price / fv <= 2.5)
    disc_s = disc if dcf_ok else None
    peg = d["pe"] / growth if d["pe"] and d["pe"] > 0 and growth and growth > 0 else None
    up = (d["target"] / price - 1) * 100 if d["target"] and price else None
    margin_now = d.get("mNow") if d.get("mNow") is not None else d["margin"]

    def c(label, v, test, shown):
        return [label, shown, None if v is None else bool(test(v))]

    P = lambda v: "–" if v is None else fmt(v, 1) + "%"
    X = lambda v: "–" if v is None else fmt(v, 2) + "x"
    NA = lambda t: [t, "n/a la financiare", None]
    C = {
        "val": [c("Preț sub valoarea justă DCF", disc_s, lambda v: v > 0, P(disc) if dcf_ok else "nesigur"),
                c("Discount de peste 20%", disc_s, lambda v: v > 20, P(disc) if dcf_ok else "nesigur"),
                c("P/E sub 15", d["pe"], lambda v: 0 < v < 15, fmt(d["pe"], 1)),
                c("P/B sub 1,5", d["pb"], lambda v: 0 < v < 1.5, fmt(d["pb"], 2)),
                c("PEG sub 1", peg, lambda v: v < 1, fmt(peg, 2)),
                c("Potențial peste 10% la ținta analiștilor", up, lambda v: v > 10, P(up))],
        "fut": [c(f"Creștere profit peste dobânda fără risc ({fmt(m['rf'], 1)}%)", d["epsG"], lambda v: v > m["rf"], P(d["epsG"])),
                c("Creștere profit peste 10%", d["epsG"], lambda v: v > 10, P(d["epsG"])),
                c("Creștere profit peste 20%", d["epsG"], lambda v: v > 20, P(d["epsG"])),
                c("Creștere venituri peste 5%", d["revG"], lambda v: v > 5, P(d["revG"])),
                c("Creștere venituri peste 15%", d["revG"], lambda v: v > 15, P(d["revG"])),
                c("ROE peste 20%", d["roe"], lambda v: v > 20, P(d["roe"]))],
        "past": [c("Profit net în creștere (ani raportați)", d["ni3"], lambda v: v > 0, P(d["ni3"])),
                 c("Profit net peste 10%/an", d["ni3"], lambda v: v > 10, P(d["ni3"])),
                 c("Venituri peste 5%/an", d["rev3"], lambda v: v > 5, P(d["rev3"])),
                 c("Marjă netă în creștere", None if margin_now is None or d["mPrev"] is None else margin_now - d["mPrev"],
                   lambda v: v > 0, f"{P(margin_now)} vs {P(d['mPrev'])}"),
                 c("ROE peste 15%", d["roe"], lambda v: v > 15, P(d["roe"])),
                 c("Marjă netă peste 10%", margin_now, lambda v: v > 10, P(margin_now))],
        "hea": ([NA("Lichiditate curentă peste 1"), NA("Datorii/capitaluri sub 40%"), NA("Datorie netă/EBITDA sub 2"),
                 NA("Dobânzi acoperite de 3 ori"), c("ROE peste 10% (proxy)", d["roe"], lambda v: v > 10, P(d["roe"])),
                 c("Profit în creștere (proxy)", d["ni3"], lambda v: v > 0, P(d["ni3"]))] if d["fin"] else
                [c("Lichiditate curentă peste 1", d["cr"], lambda v: v > 1, X(d["cr"])),
                 c("Datorii/capitaluri sub 40%", d["de"], lambda v: 0 <= v < 40, P(d["de"])),
                 c("Datorii/capitaluri sub 100%", d["de"], lambda v: 0 <= v < 100, P(d["de"])),
                 c("Datorie netă/EBITDA sub 2", d["ndEbitda"], lambda v: v < 2, X(d["ndEbitda"])),
                 c("Dobânzi acoperite de peste 3 ori", d["cov"], lambda v: v > 3, X(d["cov"])),
                 c("Flux de numerar liber pozitiv", d["fcfps"], lambda v: v > 0, fmt(d["fcfps"], 2))]),
        "div": [c("Randament peste 2%", d["divY"], lambda v: v > 2, P(d["divY"])),
                c("Randament peste 4%", d["divY"], lambda v: v > 4, P(d["divY"])),
                c("Distribuire sub 75% din profit", d["payout"], lambda v: 0 < v < 75, P(d["payout"])),
                c("Dividend acoperit de profit", d["payout"], lambda v: 0 < v < 100, P(d["payout"])),
                c("Plătit cel puțin 10 ani la rând", d["streak"], lambda v: v >= 10, "–" if d["streak"] is None else f"{d['streak']} ani"),
                c("Dividend în creștere pe 5 ani", d["divG5"], lambda v: v > 0, P(d["divG5"]))],
    }
    sc, total = {}, 0.0
    for k, lst in C.items():
        known = [x for x in lst if x[2] is not None]
        passed = sum(1 for x in known if x[2])
        s = passed * 6 / len(known) if len(known) >= 3 else float(passed)
        sc[k] = dict(s=round(s, 2), known=len(known))
        total += s
    return dict(scores=sc, total=round(total, 1), checks=C, fv=rnd(fv, 4), disc=rnd(disc, 1), dcf_ok=dcf_ok, g1=g1,
                pe=rnd(d["pe"], 2), pb=rnd(d["pb"], 2), roe=rnd(d["roe"], 1), divY=rnd(d["divY"], 2),
                de=rnd(d["de"], 1), sector=d["sector"], fin=d["fin"], name=d["name"], currency=d["currency"])


# ---------------------------------------------------------------- un simbol
def market_regime():
    """Trendul pieței pe zi: 1 sus, -1 jos, 0 neclar. SUA = SPY (S&P 500), cripto = Bitcoin.
    BVB nu are indicele BET gratuit pe Yahoo, așa că acolo filtrul nu se aplică."""
    def tr_of(df):
        if df is None or len(df) < 200:
            return 0
        c = df["Close"]
        last, e50, e200 = float(c.iloc[-1]), float(ema(c, 50).iloc[-1]), float(ema(c, 200).iloc[-1])
        return 1 if last > e200 and e50 > e200 else -1 if last < e200 and e50 < e200 else 0
    out = {"us": 0, "cr": 0, "ro": 0}
    try:
        out["us"] = tr_of(clean_jumps(FETCH("SPY", "2y", "1d")))
    except Exception as e:
        print(f"SPY indisponibil: {e}")
    try:
        out["cr"] = tr_of(BINANCE("BTC", "1d"))
    except Exception as e:
        print(f"BTC zilnic indisponibil: {e}")
    return out


def scan_symbol(mk, tk, cfg, fund_cache, regime=None):
    ys = ysym(mk, tk)
    want = cfg.get("timeframes", TFS)
    src, source = None, "Yahoo"
    if mk == "cr":
        b = {k: BINANCE(tk, iv) for k, iv in (("1H", "1h"), ("4H", "4h"), ("1D", "1d"), ("1M", "1M"))}
        if b["1D"] is not None and b["1H"] is not None:
            src, source = b, "Binance"
            h1, d1 = b["1H"], b["1D"]
    if src is None:
        h1 = clean_jumps(FETCH(ys, "1y", "1h"))
        d1 = clean_jumps(FETCH(ys, "5y", "1d"))
        m1 = clean_jumps(FETCH(ys, "max", "1mo"))
        src = {"1H": h1, "4H": resample(h1, "4h"), "1D": d1, "1M": m1}
    rg = 0 if (mk == "cr" and tk == "BTC") else (regime or {}).get(mk, 0)
    tf = apply_filters({k: analyze_tf(src[k]) if k in want else None for k in TFS}, rg)
    if all(v is None for v in tf.values()):
        raise RuntimeError(f"Yahoo nu are date pentru {ys}")
    base = d1 if d1 is not None and len(d1) else h1
    price = num(base["Close"].iloc[-1])
    chg = None
    if d1 is not None and len(d1) >= 2:
        chg = (num(d1["Close"].iloc[-1]) / num(d1["Close"].iloc[-2]) - 1) * 100
    spark = [rnd(x, 4) for x in (d1["Close"].iloc[-90:] if d1 is not None else [])]
    fund = None
    if mk != "cr" and cfg.get("fundamentals", True):
        key = f"{mk}-{tk}"
        cached = fund_cache.get(key)
        fresh = cached and (time.time() - cached.get("ts", 0)) < 20 * 3600
        if fresh:
            raw = cached["raw"]
        else:
            raw = fundamentals(mk, tk, price)
            fund_cache[key] = dict(ts=time.time(), raw=raw)
        fund = score(raw, mk, price)
    hist = h1["Close"] if h1 is not None and len(h1) else (d1["Close"] if d1 is not None else None)
    return dict(tf=tf, price=rnd(price, 6), chg1d=rnd(chg, 2), spark=spark, fund=fund, source=source, hist=hist)


def price_hits(it, price, cur):
    hits = []
    b, a = num(it.get("below")), num(it.get("above"))
    if price is None:
        return hits
    if b is not None and price < b:
        hits.append(dict(id=f"below:{b}", text=f"Alertă cumpărare: preț {fmt(price)} {cur} sub pragul tău {fmt(b)}"))
    if a is not None and price > a:
        hits.append(dict(id=f"above:{a}", text=f"Alertă vânzare: preț {fmt(price)} {cur} peste pragul tău {fmt(a)}"))
    return hits


# ---------------------------------------------------------------- email
def send_mail(subject, body):
    user, pw = os.environ.get("GMAIL_USER"), os.environ.get("GMAIL_APP_PASSWORD")
    to = os.environ.get("ALERT_TO") or user
    if not (user and pw):
        print("Email neconfigurat (lipsesc GMAIL_USER / GMAIL_APP_PASSWORD). Mesajul ar fi fost:\n" + subject + "\n" + body)
        return False
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = subject, formataddr(("Radar", user)), to
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30) as s:
        s.login(user, pw)
        s.sendmail(user, [to], msg.as_string())
    print(f"Email trimis către {to}")
    return True


# ---------------------------------------------------------------- program
def items_from(cfg):
    out = []
    for mk, field in (("ro", "bvb"), ("us", "sua"), ("cr", "crypto")):
        for x in cfg.get(field, []) or []:
            it = {"tk": x} if isinstance(x, str) else dict(x)
            it["tk"] = str(it.get("tk", "")).strip().upper()
            if it["tk"]:
                out.append((mk, it))
    return out


def main():
    cfg = load_json(CFG_P, {})
    state = load_json(STATE_P, {})
    first = not state.get("init")
    sigs, hitst, fund_cache = state.setdefault("sig", {}), state.setdefault("hits", {}), state.setdefault("fund", {})
    log = state.setdefault("log", [])
    stamp = datetime.now(TZ)
    items = items_from(cfg)
    names = {}
    if cfg.get("crypto_top5", True):
        try:
            for c in TOP(5):
                names[f"cr-{c['tk']}"] = c["name"]
                if not any(mk == "cr" and it["tk"] == c["tk"] for mk, it in items):
                    items.append(("cr", {"tk": c["tk"], "top": True}))
        except Exception as e:
            print(f"CoinGecko indisponibil: {e}")
    on = set(cfg.get("email_on", ["buy", "sell"]))
    out, news, errors = [], [], []
    if state.get("fv") != FILTER_V:
        state["fv"], state["fv_since"] = FILTER_V, stamp.isoformat(timespec="minutes")
    regime = market_regime()
    print(f"Piața generală: {regime}")
    for mk, it in items:
        tk, key = it["tk"], f"{mk}-{it['tk']}"
        print(f"→ {key}")
        try:
            r = scan_symbol(mk, tk, cfg, fund_cache, regime)
        except Exception as e:
            traceback.print_exc()
            errors.append(dict(key=key, tk=tk, mk=mk, err=str(e)[:200]))
            continue
        fund = r["fund"] or {}
        cur = fund.get("currency") or MK[mk]["cur"]
        name = names.get(key) or fund.get("name") or tk
        hits = price_hits(it, r["price"], cur)
        prev, prevh = sigs.get(key, {}), set(hitst.get(key, []))
        entry_news = []
        for k in TFS:
            d = r["tf"].get(k)
            s = d and d["sig"]
            if s in on and prev.get(k) != s:
                lv = levels(d)
                entry_news.append(dict(kind="tf", tf=k, sig=s, why=reason(d), lv=lv))
        for h in hits:
            if h["id"] not in prevh:
                entry_news.append(dict(kind="price", text=h["text"]))
        sigs[key] = {k: (r["tf"][k] or {}).get("sig") for k in TFS}
        hitst[key] = [h["id"] for h in hits]
        big = [(r["tf"].get(k) or {}).get("tr") for k in ("1D", "1M")]
        big = [x for x in big if x is not None]
        big_tr = 1 if big and all(x == 1 for x in big) else -1 if big and all(x == -1 for x in big) else 0
        if entry_news:
            news.append(dict(key=key, tk=tk, mk=mk, name=name, price=r["price"], cur=cur, items=entry_news, big=big_tr))
            for n in entry_news:
                log.insert(0, dict(t=stamp.isoformat(timespec="minutes"), key=key, tk=tk, mk=mk,
                                   tf=n.get("tf"), sig=n.get("sig"), text=n.get("text") or n.get("why"),
                                   p=r["price"], lv=[rnd(x, 6) for x in n["lv"]] if n.get("lv") else None,
                                   fv=FILTER_V if n.get("tf") else None))
        # semnalele vechi, salvate înainte să reținem prețul: îl luăm din istoricul orar
        h = r.get("hist")
        if h is not None and len(h):
            for e in log:
                if e.get("key") == key and e.get("p") is None and e.get("sig"):
                    try:
                        ts = pd.Timestamp(e["t"])
                        idx = h.index.tz_convert(ts.tzinfo) if h.index.tz is not None else h.index
                        sub = h[idx <= ts]
                        if len(sub):
                            e["p"] = rnd(float(sub.iloc[-1]), 6)
                    except Exception:
                        pass
        out.append(dict(key=key, mk=mk, tk=tk, name=name, cur=cur, price=r["price"], chg1d=r["chg1d"],
                        spark=r["spark"], tf=r["tf"], fund=r["fund"], top=bool(it.get("top")), source=r["source"],
                        alerts={k: it[k] for k in ("below", "above") if k in it}, hits=[h["text"] for h in hits]))
    del log[300:]
    data = dict(generated=stamp.isoformat(timespec="minutes"), items=out, errors=errors, log=log[:150], regime=regime, filter_v=FILTER_V, filter_since=state.get("fv_since"),
                repo=os.environ.get("GITHUB_REPOSITORY"))
    save_json(OUT_P, data)

    app = os.environ.get("APP_URL", "")
    if first:
        lines = [f"Radar a pornit și urmărește {len(out)} simboluri. De acum primești email doar la semnale noi.", ""]
        for x in out:
            st = ", ".join(f"{TFN[k]}: {SIGN.get((x['tf'].get(k) or {}).get('sig'), '–')}" for k in TFS)
            lines.append(f"{x['tk']} ({MK[x['mk']]['label']}) {fmt(x['price'])} {x['cur']} — {st}")
        if errors:
            lines += ["", "Fără date pentru: " + ", ".join(e["tk"] for e in errors)]
        lines += ["", app]
        send_mail("Radar a pornit", "\n".join(lines))
    elif news and not cfg.get("email_alerts", True):
        print(f"Semnale noi: {len(news)} (email oprit din config.json, apar doar în aplicație)")
    elif news:
        lines = [f"Semnale noi, {stamp.strftime('%d.%m.%Y %H:%M')}", ""]
        for n in news:
            lines.append(f"{n['tk']} ({MK[n['mk']]['label']}) — {n['name']} · preț {fmt(n['price'])} {n['cur']}")
            for i in n["items"]:
                if i["kind"] == "tf":
                    lines.append(f"  {TFN[i['tf']]}: {SIGN[i['sig']]} — {i['why']}")
                    if i.get("lv"):
                        st, tg = i["lv"]
                        lines.append(f"    stop orientativ {fmt(st)} · țintă {fmt(tg)} (1,5 și 3 × ATR)")
                else:
                    lines.append(f"  {i['text']}")
            lines.append("")
        lines += ["Semnalele trec prin filtre: interval mai mare, ADX, volum, CMF, preț întins și piața generală.",
                  "Semnalele aplică regulile tale pe lumânări Yahoo Finance (acțiuni) și Binance (cripto). Nu sunt recomandări.", app]
        subj = "Radar: " + ", ".join(f"{n['tk']}" for n in news[:6]) + (" și altele" if len(news) > 6 else "")
        send_mail(subj, "\n".join(lines))
    else:
        print("Nimic nou.")
    # email doar când apar simboluri NOI fără date, nu la fiecare rulare
    bad = sorted(e["tk"] for e in errors)
    new_bad = sorted(set(bad) - set(state.get("err_keys", [])))
    if new_bad and not first:
        try:
            send_mail("Radar: probleme cu datele",
                      "Robotul nu a primit date pentru: " + ", ".join(new_bad) + ".\n\n"
                      + "\n".join(f"{e['tk']}: {e['err']}" for e in errors if e["tk"] in new_bad)
                      + "\n\nCelelalte simboluri merg normal. Dacă problema persistă o zi, simbolul poate fi greșit sau scos de pe bursă.\n" + app)
        except Exception:
            traceback.print_exc()
    state["err_keys"] = bad
    try:
        import news as news_feed
        news_feed.run([(x["mk"], x["tk"]) for x in out], {x["key"]: x["name"] for x in out})
    except Exception:
        print("Știrile nu s-au putut actualiza (semnalele nu sunt afectate):")
        traceback.print_exc()
    state["init"] = True
    state["last_run"] = stamp.isoformat(timespec="minutes")
    save_json(STATE_P, state)
    print(f"Gata: {len(out)} simboluri, {len(news)} cu semnale noi, {len(errors)} erori.")


if __name__ == "__main__":
    sys.exit(main())
