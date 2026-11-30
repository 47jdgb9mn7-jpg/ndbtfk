#!/usr/bin/env python3
"""Morgenlauf für NDBTFK.de (News - Dashboard FK).

Was das Skript macht (nur Python-Standardbibliothek, keine Installation nötig):
  1. Diesel: bundesweiter Durchschnitt aus der API von benzinpreis-aktuell.de
  2. Rapsöl (und optional weitere Preise): Werte aus data/manual.json
  3. Überschriften mit Link: Google-News-Suchen je Themenbereich
  4. Schreibt data/JJJJ-MM-TT.json, pflegt data/series.json (Preisverlauf)
     und löscht Tagesdateien, die älter als die letzten 4 Tage sind.

Aufruf:  python3 scripts/update.py            (läuft nur ab 6 Uhr Berliner Zeit)
         python3 scripts/update.py --force    (läuft sofort)
"""
import argparse
import html
import json
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
ROOT = Path(__file__).resolve().parent.parent

KEEP_DAYS = 4        # so viele Tagesstände bleiben gespeichert
MAX_AGE_DAYS = 3     # nur Meldungen der letzten 3 Tage
MAX_AGE_EU = 7       # Auslandsmeldungen sind seltener: 7 Tage
PER_QUERY = 4        # Treffer pro Suche
CAP_LEH = 10         # je Kategorie im LEH-Bereich
CAP_RAW = 15
CAP_BRAN = 10
CAP_EU_PER_COUNTRY = 2
HIST_MAX = 400       # so viele Preispunkte bleiben im Verlauf

UA = "Mozilla/5.0 (compatible; NDBTFK-Dashboard/1.0)"
DIESEL_URL = "https://www.benzinpreis-aktuell.de/api.v2.php?data=nationwide"
NEWS_URL = "https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={ceid}"

# Händler: Anzeigename -> Suchmuster (Reihenfolge wichtig: Aldi Süd/Nord vor Aldi)
SHOPS = [
    ("Aldi Süd", r"aldi[\s-]+(süd|sued)"),
    ("Aldi Nord", r"aldi[\s-]+nord"),
    ("Lidl", r"\blidl\b"),
    ("Kaufland", r"\bkaufland\b"),
    ("Edeka", r"\bedeka\b"),
    ("Rewe", r"\brewe\b"),
    ("Penny", r"\bpenny\b"),
    ("Netto", r"\bnetto\b"),
    ("Norma", r"\bnorma\b"),
    ("Globus", r"\bglobus\b"),
    ("Metro", r"\bmetro\b"),
]

# --- Suchen -------------------------------------------------------------
RAW_QUERIES = [
    ("Rapsöl", "Rapsöl Preis"),
    ("Rapsöl", "Raps Markt Preise"),
    ("Eier", "Eierpreise"),
    ("Eier", "Eier Vogelgrippe Preise"),
    ("Diesel", "Dieselpreis"),
]
# (Kategorie, Suchbegriff, Wettbewerber-Marke oder None)
LEH_QUERIES = [
    ("Handel", "Ketchup Mayonnaise Saucen Lebensmittelhandel", None),
    ("Handel", "Handel Auslistung Listung Saucen Feinkost", None),
    ("Innovation", "Ketchup Neuheit", None),
    ("Innovation", "Mayonnaise Neuheit", None),
    ("Innovation", "Grillsauce Neuheit", None),
    ("Wettbewerber", "Heinz Ketchup", "Heinz"),
    ("Wettbewerber", "Hellmann's Mayonnaise", "Hellmann's"),
    ("Wettbewerber", "Develey Ketchup Senf", "Develey"),
    ("Wettbewerber", "Thomy Mayonnaise", "Thomy"),
    ("Wettbewerber", "Zeisner Ketchup", "Zeisner"),
    ("Aktionen", "Ketchup Angebot Prospekt", None),
    ("Aktionen", "Mayonnaise Angebot Prospekt", None),
    ("Aktionen", "Grillsauce Angebot Prospekt", None),
]
BRAN_QUERIES = [
    "Lebensmitteleinzelhandel Branche Handel",
    "Lebensmittelpreise Inflation Verbraucherpreise",
    "Verpackung PPWR Lebensmittel Hersteller",
]
# (Land, hl, gl, ceid, Suchbegriff in Landessprache)
EU_QUERIES = [
    ("Frankreich", "fr", "FR", "FR:fr", "ketchup mayonnaise grande distribution"),
    ("Niederlande", "nl", "NL", "NL:nl", "ketchup mayonaise supermarkt"),
    ("Italien", "it", "IT", "IT:it", "ketchup maionese supermercati"),
    ("Spanien", "es", "ES", "ES:es", "kétchup mayonesa supermercados"),
    ("Polen", "pl", "PL", "PL:pl", "ketchup majonez sieci handlowe"),
    ("Großbritannien", "en-GB", "GB", "GB:en", "ketchup mayonnaise supermarket"),
]

PRICE_RE = re.compile(r"(\d{1,2}[,.]\d{2})\s?(?:€|Euro)")


def log(msg):
    print(msg, flush=True)


def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# --- Hilfen ---------------------------------------------------------------
def fmt_de(v, dec):
    s = f"{v:,.{dec}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def pct_text(p):
    return f"{p:+.1f}".replace(".", ",") + " %"


def to_float(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        t = v.strip().replace(",", ".")
        try:
            return float(t)
        except ValueError:
            return None
    return None


def plausible_diesel(x):
    """Dieselpreis in Euro je Liter; Werte in Cent werden umgerechnet."""
    if x is None:
        return None
    if 80 < x < 400:
        x = x / 100.0
    return x if 0.8 < x < 4.0 else None


def find_diesel(obj):
    """Sucht im JSON der API rekursiv einen Dieselpreis (Aufbau der API ist nicht fest verdrahtet)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if "diesel" in str(k).lower():
                x = plausible_diesel(to_float(v))
                if x is not None:
                    return x
                found = find_any_price(v)
                if found is not None:
                    return found
        for v in obj.values():
            found = find_diesel(v)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_diesel(v)
            if found is not None:
                return found
    return None


def find_any_price(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            x = plausible_diesel(to_float(v)) if not isinstance(v, (dict, list)) else find_any_price(v)
            if x is not None:
                return x
    elif isinstance(obj, list):
        for v in obj:
            x = find_any_price(v)
            if x is not None:
                return x
    return None


def norm_title(t):
    return re.sub(r"[^a-z0-9äöüß]", "", t.lower())[:60]


def detect_product(title, default="Saucen"):
    low = title.lower()
    if "ketchup" in low or "kétchup" in low or "catsup" in low:
        return "Ketchup"
    if any(w in low for w in ("mayo", "majonez", "maionese", "mayonesa")):
        return "Mayo"
    return default


def detect_shop(title):
    low = title.lower()
    for name, pat in SHOPS:
        if re.search(pat, low):
            return name
    return "LEH allgemein"


# --- RSS ------------------------------------------------------------------
def parse_rss(data, now, max_age_days):
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("Unerwartete XML-Struktur (DOCTYPE/ENTITY)")
    root = ET.fromstring(data)
    items = []
    for it in root.iter("item"):
        title = html.unescape((it.findtext("title") or "").strip())
        link = (it.findtext("link") or "").strip()
        pub = it.findtext("pubDate")
        src_el = it.find("source")
        src = (src_el.text or "").strip() if src_el is not None else ""
        if src and title.endswith(" - " + src):
            title = title[: -(len(src) + 3)].strip()
        elif not src and " - " in title:
            title, src = [x.strip() for x in title.rsplit(" - ", 1)]
        if not title or not link.startswith("https://") or not pub:
            continue
        try:
            dt = parsedate_to_datetime(pub).astimezone(BERLIN)
        except (TypeError, ValueError):
            continue
        if dt > now + timedelta(hours=1) or now - dt > timedelta(days=max_age_days):
            continue
        items.append({"h": title, "u": link, "s": src or "Google News", "dt": dt})
    items.sort(key=lambda x: x["dt"], reverse=True)
    return items


def search(fetch, query, hl, gl, ceid, now, max_age):
    q = urllib.parse.quote_plus(f"{query} when:{max_age}d")
    url = NEWS_URL.format(q=q, hl=hl, gl=gl, ceid=ceid)
    return parse_rss(fetch(url), now, max_age)[:PER_QUERY]


def base_item(it):
    return {
        "h": it["h"],
        "u": it["u"],
        "s": it["s"],
        "d": it["dt"].strftime("%d.%m."),
        "z": it["dt"].strftime("%H:%M"),
        "ts": it["dt"].isoformat(timespec="minutes"),
    }


def collect_news(fetch, now):
    seen = set()
    errors = 0
    total = 0

    def run_query(query, hl="de", gl="DE", ceid="DE:de", max_age=MAX_AGE_DAYS):
        nonlocal errors
        try:
            return search(fetch, query, hl, gl, ceid, now, max_age)
        except Exception as e:  # Netzwerk, XML ... : weiter mit der nächsten Suche
            errors += 1
            log(f"  Warnung: Suche '{query}' fehlgeschlagen: {e}")
            return []

    def fresh(it):
        key = norm_title(it["h"])
        if key in seen:
            return False
        seen.add(key)
        return True

    raw, leh, bran, eu = [], [], [], []

    for tag, query in RAW_QUERIES:
        for it in run_query(query):
            if fresh(it):
                o = base_item(it)
                o["t"] = tag
                raw.append(o)
    raw.sort(key=lambda x: x["ts"], reverse=True)
    raw = raw[:CAP_RAW]

    for kat, query, brand in LEH_QUERIES:
        for it in run_query(query):
            if fresh(it):
                o = base_item(it)
                o["k"] = kat
                o["r"] = detect_shop(it["h"])
                o["t"] = detect_product(it["h"])
                if brand:
                    o["w"] = brand
                if kat == "Aktionen":
                    m = PRICE_RE.search(it["h"])
                    if m:
                        o["x"] = m.group(1).replace(".", ",") + " €"
                leh.append(o)
    leh.sort(key=lambda x: x["ts"], reverse=True)
    counts = {}
    capped = []
    for o in leh:
        counts[o["k"]] = counts.get(o["k"], 0) + 1
        if counts[o["k"]] <= CAP_LEH:
            capped.append(o)
    leh = capped

    for query in BRAN_QUERIES:
        for it in run_query(query):
            if fresh(it):
                bran.append(base_item(it))
    bran.sort(key=lambda x: x["ts"], reverse=True)
    bran = bran[:CAP_BRAN]

    for land, hl, gl, ceid, query in EU_QUERIES:
        n = 0
        for it in run_query(query, hl, gl, ceid, MAX_AGE_EU):
            if n >= CAP_EU_PER_COUNTRY:
                break
            if fresh(it):
                eu.append({
                    "l": land,
                    "p": detect_product(it["h"]),
                    "o": f"{it['h']} ({it['s']})",
                    "u": it["u"],
                    "t": "–",
                })
                n += 1

    total = len(raw) + len(leh) + len(bran) + len(eu)
    return raw, leh, bran, eu, total, errors


# --- Preise ---------------------------------------------------------------
def add_point(series, name, unit, dec, day_iso, value):
    ser = series.setdefault(name, {"unit": unit, "dec": dec, "points": []})
    ser["unit"], ser["dec"] = unit, dec
    pts = [p for p in ser["points"] if p[0] != day_iso]
    pts.append([day_iso, round(float(value), 4)])
    pts.sort(key=lambda p: p[0])
    ser["points"] = pts[-HIST_MAX:]


def build_kpi(name, ser, day_iso):
    pts = [(date.fromisoformat(d), v) for d, v in ser.get("points", []) if d <= day_iso]
    if not pts:
        return None
    last_d, last_v = pts[-1]
    dec = ser.get("dec", 2)

    def change(lo, hi):
        """Veränderung gegenüber einem Punkt, der zwischen lo und hi Tage zurückliegt."""
        cand = [v for d, v in pts if last_d - timedelta(days=hi) <= d <= last_d - timedelta(days=lo)]
        if not cand or not cand[-1]:
            return "–", False
        p = (last_v - cand[-1]) / cand[-1] * 100
        return pct_text(p), p >= 0

    w, wu = change(7, 14)
    m, mu = change(30, 45)
    vals = [v for _, v in pts]
    if len(vals) > 12:
        vals = [vals[round(i * (len(vals) - 1) / 11)] for i in range(12)]
    elif len(vals) == 1:
        vals = [vals[0], vals[0]]
    return {
        "name": name,
        "unit": ser.get("unit", ""),
        "val": fmt_de(last_v, dec),
        "w": w, "m": m, "wu": wu, "mu": mu,
        "s": vals,
    }


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


# --- Hauptlauf ------------------------------------------------------------
def run(now=None, force=False, root=ROOT, fetch=http_get):
    now = (now or datetime.now(BERLIN)).astimezone(BERLIN)
    today = now.date().isoformat()
    data = Path(root) / "data"
    data.mkdir(parents=True, exist_ok=True)
    day_file = data / f"{today}.json"

    if not force and now.hour < 6:
        log(f"Übersprungen: es ist erst {now:%H:%M} Uhr Berliner Zeit (Start ab 6 Uhr).")
        return 0
    if not force and day_file.exists():
        log(f"Übersprungen: Tagesstand {today} liegt schon vor.")
        return 0

    series = read_json(data / "series.json", {})
    manual = read_json(data / "manual.json", {})
    got_price = False

    # Handgepflegte Preise (Rapsöl, optional weitere)
    for name, cfg in manual.items():
        if not isinstance(cfg, dict) or cfg.get("value") in (None, ""):
            continue
        x = to_float(cfg.get("value"))
        d = cfg.get("date") or today
        if x is None or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(d)):
            log(f"Warnung: manual.json, Eintrag '{name}' ist ungültig und wird übersprungen.")
            continue
        add_point(series, name, cfg.get("unit", ""), int(cfg.get("dec", 2)), str(d), x)
        got_price = True
        log(f"Manuell: {name} = {x} am {d}")

    # Diesel aus der API
    try:
        payload = json.loads(fetch(DIESEL_URL).decode("utf-8"))
        diesel = find_diesel(payload)
        if diesel is None:
            log("Warnung: In der Diesel-API wurde kein Dieselpreis gefunden.")
        else:
            add_point(series, "Diesel", "€/l", 2, today, diesel)
            got_price = True
            log(f"Diesel: {diesel:.3f} €/l")
    except Exception as e:
        log(f"Warnung: Dieselpreis konnte nicht abgerufen werden: {e}")

    # Meldungen
    log("Meldungen werden gesucht ...")
    raw, leh, bran, eu, total, errors = collect_news(fetch, now)
    log(f"Gefunden: {len(raw)} Rohstoff-, {len(leh)} LEH-, {len(bran)} Branchen-, {len(eu)} Europa-Meldungen ({errors} Suchen mit Fehler).")

    if total == 0 and not got_price:
        log("Fehler: weder Meldungen noch Preise erhalten. Es wird nichts geschrieben.")
        return 1

    write_json(data / "series.json", series)
    kpis = []
    for name in ("Rapsöl", "Diesel"):
        if name in series:
            k = build_kpi(name, series[name], today)
            if k:
                kpis.append(k)
    for name in series:
        if name not in ("Rapsöl", "Diesel"):
            k = build_kpi(name, series[name], today)
            if k:
                kpis.append(k)

    write_json(day_file, {
        "generated": now.isoformat(timespec="minutes"),
        "kpis": kpis, "raw": raw, "leh": leh, "bran": bran, "eu": eu, "fazit": None,
    })
    log(f"Geschrieben: {day_file.name}")

    # Nur die letzten KEEP_DAYS Tage behalten
    days = sorted(
        (p.stem for p in data.glob("*.json") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)),
        reverse=True,
    )
    for old in days[KEEP_DAYS:]:
        (data / f"{old}.json").unlink()
        log(f"Gelöscht: {old}.json")
    write_json(data / "index.json", {"days": days[:KEEP_DAYS], "updated": now.isoformat(timespec="minutes")})
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true", help="sofort laufen, auch vor 6 Uhr oder wenn der Tag schon existiert")
    args = ap.parse_args()
    sys.exit(run(force=args.force))


if __name__ == "__main__":
    main()
