"""Știri pentru Radar: titluri recente despre fiecare simbol și despre piață, traduse în română.

Surse (gratuite, fără cheie):
  - Yahoo Finance RSS pentru acțiunile SUA și cripto (engleză)
  - Google News RSS în română pentru companiile BVB și economia României
  - Google News RSS în engleză pentru Fed, geopolitică/petrol
  - CoinDesk RSS pentru cripto general
Traducere: MyMemory (gratuit, anonim, aproximativ 5.000 de caractere pe zi). Se traduc doar
titlurile noi; traducerile se păstrează în radar/news_cache.json. Când cota zilei se termină,
titlurile rămân în engleză și se traduc la rularea următoare.
"""
import hashlib
import html
import json
import os
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_P = os.path.join(ROOT, "radar", "news_cache.json")
OUT_P = os.path.join(ROOT, "docs", "news.json")
UA = {"User-Agent": "Mozilla/5.0 (Radar personal news reader)"}
EVERY = 30 * 60          # știrile se reîmprospătează cel mult o dată la 30 de minute
DAY_CHARS = 4800         # sub limita anonimă MyMemory
PER_SYM, PER_SEC = 6, 12

# nume scurte pentru căutare (Google News caută după denumirea uzuală)
RO_NAMES = {"TLV": "Banca Transilvania", "SNP": "OMV Petrom", "H2O": "Hidroelectrica", "SNG": "Romgaz",
            "BRD": "BRD Groupe Societe Generale", "FP": "Fondul Proprietatea", "TGN": "Transgaz",
            "EL": "Electrica", "TEL": "Transelectrica", "DIGI": "Digi Communications", "M": "MedLife",
            "ONE": "One United Properties", "AQ": "Aquila", "TRP": "Teraplast", "WINE": "Purcari",
            "SFG": "Sphera Franchise", "BVB": "Bursa de Valori Bucuresti", "TTS": "TTS Transport"}
CR_NAMES = {"BTC": "Bitcoin", "ETH": "Ethereum", "BNB": "BNB", "XRP": "XRP", "SOL": "Solana",
            "ADA": "Cardano", "DOGE": "Dogecoin", "TRX": "Tron", "AVAX": "Avalanche", "LINK": "Chainlink"}


def gnews(q, lang):
    hl, gl, ceid = ("ro", "RO", "RO:ro") if lang == "ro" else ("en-US", "US", "US:en")
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(dict(q=q, hl=hl, gl=gl, ceid=ceid))


def yahoo(sym):
    return "https://feeds.finance.yahoo.com/rss/2.0/headline?" + urllib.parse.urlencode(dict(s=sym, region="US", lang="en-US"))


SECTIONS = [
    dict(id="fed", title="Fed, dobânzi și inflație SUA", lang="en",
         urls=[gnews("Federal Reserve OR Fed rate OR US inflation OR CPI OR jobs report when:2d", "en")]),
    dict(id="ro", title="BNR și economia României", lang="ro",
         urls=[gnews("BNR dobanda OR curs leu OR deficit Romania OR rating Romania OR inflatia Romania when:3d", "ro"),
               gnews("Bursa de Valori Bucuresti OR BET when:3d", "ro")]),
    dict(id="crypto", title="Cripto general", lang="en",
         urls=["https://www.coindesk.com/arc/outboundfeeds/rss/",
               gnews("crypto regulation OR bitcoin ETF OR SEC crypto when:2d", "en")]),
    dict(id="geo", title="Geopolitică și petrol", lang="en",
         urls=[gnews("oil prices OR OPEC OR sanctions OR geopolitical markets when:2d", "en")]),
]


def sym_feed(mk, tk, name):
    if mk == "ro":
        n = RO_NAMES.get(tk) or re.sub(r"\b(S\.?A\.?|SA|S\.P\.E\.E\.H\.|SNGN)\b", "", name or tk).strip(" .-")
        return "ro", [gnews(f'"{n}" when:7d', "ro")]
    if mk == "cr":
        return "en", [yahoo(f"{tk}-USD"), gnews(f'{CR_NAMES.get(tk, tk)} crypto when:3d', "en")]
    return "en", [yahoo(tk)]


# ---------------------------------------------------------------- citire RSS
def fetch(url):
    import requests
    r = requests.get(url, headers=UA, timeout=12)
    r.raise_for_status()
    return r.content


def clean(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    return re.sub(r"\s+", " ", s).strip()


def parse(xml_bytes, google):
    out = []
    root = ET.fromstring(xml_bytes)
    for it in root.iter("item"):
        t = clean(it.findtext("title"))
        link = (it.findtext("link") or "").strip()
        src_el = it.find("source")
        src = clean(src_el.text) if src_el is not None and src_el.text else ""
        if google and src and t.endswith(" - " + src):
            t = t[: -len(src) - 3].strip()
        try:
            ts = parsedate_to_datetime(it.findtext("pubDate")).timestamp()
        except Exception:
            ts = None
        if not src:
            src = urllib.parse.urlparse(link).netloc.replace("www.", "")
        if t and link.startswith("http"):
            out.append(dict(t=t, url=link, src=src, ts=ts))
    return out


def gather(urls, max_age_h, limit):
    seen, items = set(), []
    for u in urls:
        try:
            got = parse(fetch(u), "news.google.com" in u)
        except Exception as e:
            print(f"  știri: {urllib.parse.urlparse(u).netloc} indisponibil ({str(e)[:80]})")
            continue
        for x in got:
            k = re.sub(r"\W+", "", x["t"].lower())[:80]
            if k in seen:
                continue
            seen.add(k)
            items.append(x)
    now = time.time()
    items = [x for x in items if x["ts"] is None or now - x["ts"] < max_age_h * 3600]
    items.sort(key=lambda x: x["ts"] or 0, reverse=True)
    return items[:limit]


# ---------------------------------------------------------------- traducere
def h(s):
    return hashlib.sha1(s.encode()).hexdigest()[:16]


def translate_all(texts, cache):
    """Traduce titlurile noi, în limita cotei zilnice. Întoarce dict text -> traducere."""
    import requests
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    q = cache.setdefault("quota", {})
    if q.get("d") != today:
        q.update(d=today, used=0, stop=False)
    tr = cache.setdefault("tr", {})
    for t in texts:
        if h(t) in tr or q["stop"]:
            continue
        if q["used"] + len(t) > DAY_CHARS:
            q["stop"] = True
            break
        try:
            r = requests.get("https://api.mymemory.translated.net/get",
                             params={"q": t[:480], "langpair": "en|ro"}, headers=UA, timeout=12)
            j = r.json()
            q["used"] += len(t)
            if j.get("quotaFinished") or r.status_code == 429 or str(j.get("responseStatus")) == "429":
                q["stop"] = True
                break
            ro = clean((j.get("responseData") or {}).get("translatedText") or "")
            if ro and str(j.get("responseStatus")) == "200" and "MYMEMORY WARNING" not in ro.upper():
                tr[h(t)] = ro
        except Exception as e:
            print(f"  traducere indisponibilă: {str(e)[:80]}")
            break
        time.sleep(0.3)
    # păstrăm cache-ul mic: ultimele 3000 de traduceri
    if len(tr) > 3000:
        for k in list(tr)[: len(tr) - 3000]:
            tr.pop(k, None)
    return tr


# ---------------------------------------------------------------- program
def run(items, names, force=False):
    """items: listă de (mk, tk); names: dict cheie -> nume. Scrie docs/news.json."""
    try:
        cache = json.load(open(CACHE_P, encoding="utf-8"))
    except Exception:
        cache = {}
    if not force and time.time() - cache.get("last", 0) < EVERY and os.path.exists(OUT_P):
        print("Știri: prea devreme, rămân cele de acum mai puțin de 30 de minute.")
        return
    jobs = [("sec", s["id"], s["lang"], s["urls"], 72, PER_SEC) for s in SECTIONS]
    for mk, tk in items:
        lang, urls = sym_feed(mk, tk, names.get(f"{mk}-{tk}", tk))
        jobs.append(("sym", f"{mk}-{tk}", lang, urls, 7 * 24, PER_SYM))
    with ThreadPoolExecutor(6) as ex:
        res = list(ex.map(lambda j: gather(j[3], j[4], j[5]), jobs))

    # traducem întâi știrile generale, apoi pe cele mai noi ale simbolurilor
    en = []
    for j, got in zip(jobs, res):
        if j[2] == "en":
            en += [x["t"] for x in got[:2 if j[0] == "sym" else 8]]
    for j, got in zip(jobs, res):
        if j[2] == "en":
            en += [x["t"] for x in got]
    tr = translate_all(list(dict.fromkeys(en)), cache)

    def fmt(x, lang):
        ro = x["t"] if lang == "ro" else tr.get(h(x["t"]))
        return dict(t=ro or x["t"], o=None if lang == "ro" or not ro else x["t"], tr=lang == "ro" or bool(ro),
                    url=x["url"], src=x["src"], ts=int(x["ts"]) if x["ts"] else None)

    out = dict(generated=datetime.now(timezone.utc).isoformat(timespec="minutes"), sections=[], symbols={})
    for j, got in zip(jobs, res):
        rows = [fmt(x, j[2]) for x in got]
        if j[0] == "sec":
            s = next(s for s in SECTIONS if s["id"] == j[1])
            out["sections"].append(dict(id=s["id"], title=s["title"], items=rows))
        else:
            out["symbols"][j[1]] = rows
    q = cache.get("quota", {})
    out["quota"] = dict(used=q.get("used", 0), limit=DAY_CHARS, stop=bool(q.get("stop")))
    cache["last"] = time.time()
    with open(OUT_P, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    with open(CACHE_P, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, separators=(",", ":"))
    n = sum(len(s["items"]) for s in out["sections"]) + sum(len(v) for v in out["symbols"].values())
    print(f"Știri: {n} titluri, traducere folosită azi {q.get('used', 0)}/{DAY_CHARS} caractere.")
