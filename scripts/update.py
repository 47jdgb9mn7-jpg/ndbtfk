#!/usr/bin/env python3
"""Morgenlauf für News - Dashboard FK.

Was das Skript macht (nur Python-Standardbibliothek, keine Installation nötig):
  1. Diesel: bundesweiter Durchschnitt aus der API von benzinpreis-aktuell.de
  2. Rapsöl (und optional weitere Preise): Werte aus data/manual.json
  3. Überschriften mit Link: Google-News-Suchen je Themenbereich, danach streng geprüft:
       - Die Webseite der Meldung muss in sources.json stehen (Zulassungsliste).
       - Die Überschrift muss zum Thema der Suche passen (Schlüsselwörter).
  4. Schreibt data/JJJJ-MM-TT.json, pflegt data/series.json (Preisverlauf),
     löscht Tagesdateien, die älter als die letzten 4 Tage sind,
     und schreibt data/quellenpruefung.txt (was angenommen und abgelehnt wurde).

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
MAX_AGE_DAYS = 6     # nur Meldungen der letzten 6 Tage
MAX_AGE_LEH = 6      # gilt auch für Ketchup, Mayo und Saucen
MAX_AGE_EU = 6       # Europa ebenfalls 6 Tage
PER_QUERY = 4        # Treffer pro Suche (nach der Prüfung)
CAP_LEH = 15         # je Kategorie im LEH-Bereich
CAP_RAW = 15
CAP_BRAN = 10
CAP_EU_PER_COUNTRY = 3
HIST_MAX = 400       # so viele Preispunkte bleiben im Verlauf
REVIEW_REJECT_LINES = 150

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

# --- Themenprüfung: Eine Überschrift muss mindestens eines dieser Wörter enthalten ---
SAUCE = (r"ketchup|kétchup|mayo|majonäse|mayonnaise|sauce|soße|sosse|senf|dressing|dip\b|dips\b|feinkost|"
         r"grillsauce|würzsauce|remoulade|curry|pesto|pasta|tomatensauce|tomatenmark|passata|sugo|bolognese|"
         r"hot sauce|chili|chilisauce|sriracha|tabasco|sambal|salsa|barbecue|bbq|aioli|hummus|"
         r"sojasauce|worcester|essig|marinade|fertigsauce|würzmittel|gewürz|condiment")
RAPS = r"raps"
EIER = r"\bei(er|erpreis)|flüssigei|eiprodukt|legehenn|geflügelpest|vogelgrippe"
DIESEL = r"diesel|kraftstoff|spritpreis|tankstelle|benzin"
BRANCHE = (r"lebensmittel|einzelhandel|supermarkt|discounter|handel|verpackung|ppwr|inflation|"
           r"verbraucherpreis|edeka|rewe|aldi|lidl|kaufland|schwarz-gruppe|nahrungsmittel")
EU_PRODUKT = (r"ketchup|kétchup|mayo|maionese|mayonesa|majonez|mayonaise|sauce|saus|salsa|\bsos\b|"
              r"condiment|dressing|pesto|pasta|hot sauce|sriracha|chili|sosy|salse|salsas|sauces|salad")

# --- Suchen: (Tag, Suchbegriff, Pflichtwörter) ---
# Überschriften mit diesen Wörtern werden bei Diesel aussortiert (Regionales, Ausland)
DIESEL_SKIP = (r"landkreis|in unserer region|in ihrer region|live-übersicht|slowenien|österreich|polen|"
               r"vietnam|schweiz|luxemburg|tschechien|ungarn|kroatien|nordmazedonien")
RAW_QUERIES = [
    ("Rapsöl", "Rapsöl Preis", RAPS, None),
    ("Rapsöl", "Rapsölpreis Raps Matif Ernte", RAPS, None),
    ("Rapsöl", "Speiseöl Rapsöl Preise Handel", RAPS, None),
    ("Eier", "Eierpreise", EIER, None),
    ("Eier", "Eier Vogelgrippe Preise", EIER, None),
    ("Eier", "Eiermarkt Eier Erzeuger Preise", EIER, None),
    ("Diesel", "Dieselpreis", DIESEL, DIESEL_SKIP),
    ("Diesel", "Dieselpreis Deutschland ADAC", DIESEL, DIESEL_SKIP),
]

# Gezielte Suchen direkt auf zugelassenen Fachmedien (Google-News-Operator "site:")
SITE_TRADE = ["lebensmittelzeitung.net", "lebensmittelpraxis.de", "supermarktinside.de",
              "horizont.net", "absatzwirtschaft.de"]
SITE_TERMS = "Ketchup OR Mayonnaise OR Mayo OR Saucen OR Pastasauce OR \"Hot Sauce\" OR Feinkost OR Dressing OR Dip"
BRANDS = ["Kraft Heinz", "Heinz", "Hellmann", "Develey", "Thomy", "Zeisner", "Unilever", "Estrella",
          "Knorr", "Kühne", "Oetker", "Barilla", "Maggi", "Tabasco", "Sriracha", "Mutti", "Bertolli"]
NEW_RE = r"\bneu(e|er|es|heit|heiten)?\b|launch|lanciert|vorgestellt|neue sorte|erweitert sortiment"
DEAL_RE = r"angebot|aktion|prospekt|rabatt|sonderpreis|günstig"
# (Kategorie, Suchbegriff, Wettbewerber-Marke oder None, Pflichtwörter; None = Marke muss vorkommen)
LEH_QUERIES = [
    ("Handel", "Ketchup Mayonnaise Saucen Lebensmittelhandel", None, SAUCE),
    ("Handel", "Handel Auslistung Listung Saucen Feinkost", None, SAUCE),
    ("Handel", "Eigenmarke Ketchup Mayonnaise Discounter", None, SAUCE),
    ("Handel", "Pastasauce Tomatensauce Handel Preise", None, SAUCE),
    ("Handel", "Hot Sauce Chilisauce Sriracha Handel", None, SAUCE),
    ("Handel", "Lebensmittelhandel Saucen Preise Hersteller", None, SAUCE),
    ("Innovation", "Ketchup Neuheit", None, SAUCE),
    ("Innovation", "Mayonnaise Neuheit", None, SAUCE),
    ("Innovation", "Grillsauce Neuheit", None, SAUCE),
    ("Innovation", "Pastasauce Pesto Neuheit", None, SAUCE),
    ("Innovation", "Hot Sauce Chili Sauce Neuheit", None, SAUCE),
    ("Innovation", "neue Sauce Dip Dressing Launch Handel", None, SAUCE),
    ("Wettbewerber", "Heinz Ketchup", "Heinz", None),
    ("Wettbewerber", "Hellmann's Mayonnaise", "Hellmann's", None),
    ("Wettbewerber", "Develey Ketchup Senf", "Develey", None),
    ("Wettbewerber", "Thomy Mayonnaise", "Thomy", None),
    ("Wettbewerber", "Zeisner Ketchup", "Zeisner", None),
    ("Wettbewerber", "Barilla Pastasauce", "Barilla", None),
    ("Wettbewerber", "Maggi Fix Knorr Sauce", "Maggi|Knorr", None),
    ("Wettbewerber", "Tabasco Sriracha Hot Sauce", "Tabasco|Sriracha", None),
    ("Wettbewerber", "Kraft Heinz Deutschland", "Heinz", None),
    ("Wettbewerber", "Unilever Knorr Hellmann's Deutschland", "Hellmann|Knorr", None),
    ("Aktionen", "Ketchup Angebot Prospekt", None, SAUCE),
    ("Aktionen", "Mayonnaise Angebot Prospekt", None, SAUCE),
    ("Aktionen", "Grillsauce Angebot Prospekt", None, SAUCE),
    ("Aktionen", "Pastasauce Angebot Prospekt", None, SAUCE),
    ("Aktionen", "Hot Sauce Angebot Prospekt", None, SAUCE),
]
BRAN_QUERIES = [
    ("Lebensmitteleinzelhandel Branche Handel", BRANCHE),
    ("Lebensmittelpreise Inflation Verbraucherpreise", BRANCHE),
    ("Verpackung PPWR Lebensmittel Hersteller", BRANCHE),
]
# (Land, hl, gl, ceid, Suchbegriff in Landessprache)
EU_QUERIES = [
    # Frankreich
    ("Frankreich", "fr", "FR", "FR:fr", "ketchup OR mayonnaise OR sauce grande distribution"),
    ("Frankreich", "fr", "FR", "FR:fr", "ketchup OR mayonnaise"),
    ("Frankreich", "fr", "FR", "FR:fr", "site:lsa-conso.fr ketchup OR mayonnaise OR sauce"),
    # Niederlande
    ("Niederlande", "nl", "NL", "NL:nl", "ketchup OR mayonaise OR saus supermarkt"),
    ("Niederlande", "nl", "NL", "NL:nl", "ketchup OR mayonaise"),
    ("Niederlande", "nl", "NL", "NL:nl", "site:distrifood.nl ketchup OR mayonaise OR saus"),
    # Italien
    ("Italien", "it", "IT", "IT:it", "ketchup OR maionese OR salsa supermercati"),
    ("Italien", "it", "IT", "IT:it", "ketchup OR maionese"),
    ("Italien", "it", "IT", "IT:it", "site:ilfattoalimentare.it ketchup OR maionese OR salse"),
    # Spanien
    ("Spanien", "es", "ES", "ES:es", "kétchup OR mayonesa OR salsa supermercados"),
    ("Spanien", "es", "ES", "ES:es", "kétchup OR mayonesa"),
    ("Spanien", "es", "ES", "ES:es", "site:alimarket.es kétchup OR mayonesa OR salsas"),
    # Polen
    ("Polen", "pl", "PL", "PL:pl", "ketchup OR majonez OR sos sieci handlowe"),
    ("Polen", "pl", "PL", "PL:pl", "ketchup OR majonez"),
    ("Polen", "pl", "PL", "PL:pl", "site:portalspozywczy.pl ketchup OR majonez OR sosy"),
    # Großbritannien
    ("Großbritannien", "en-GB", "GB", "GB:en", "ketchup OR mayonnaise OR sauce supermarket"),
    ("Großbritannien", "en-GB", "GB", "GB:en", "ketchup OR mayonnaise"),
    ("Großbritannien", "en-GB", "GB", "GB:en", "site:thegrocer.co.uk ketchup OR mayonnaise OR sauce"),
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


# --- Quellenprüfung -------------------------------------------------------
def host_of(url):
    try:
        h = (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        h = ""
    return h[4:] if h.startswith("www.") else h


def domain_ok(host, allowed):
    return bool(host) and any(host == d or host.endswith("." + d) for d in allowed)


def load_sources(root):
    cfg = read_json(Path(root) / "sources.json", None)
    if not isinstance(cfg, dict) or not cfg.get("de"):
        return None
    cfg["de"] = [str(d).lower().strip() for d in cfg["de"]]
    cfg["eu"] = {k: [str(d).lower().strip() for d in v] for k, v in (cfg.get("eu") or {}).items()}
    return cfg


class Review:
    """Sammelt, was angenommen und abgelehnt wurde (für data/quellenpruefung.txt)."""

    def __init__(self):
        self.accepted = {}
        self.rejected = []

    def ok(self, host):
        self.accepted[host] = self.accepted.get(host, 0) + 1

    def no(self, reason, host, title, query):
        self.rejected.append((reason, host or "unbekannt", title, query))

    def text(self, now):
        lines = [f"Quellenprüfung vom {now:%d.%m.%Y %H:%M} Uhr", ""]
        lines.append(f"Angenommen: {sum(self.accepted.values())} Meldungen von {len(self.accepted)} Quellen")
        for h, n in sorted(self.accepted.items(), key=lambda x: -x[1]):
            lines.append(f"  {h}: {n}")
        lines += ["", f"Abgelehnt: {len(self.rejected)} Meldungen"]
        by_host = {}
        for reason, host, _, _ in self.rejected:
            by_host.setdefault((reason, host), 0)
            by_host[(reason, host)] += 1
        lines.append("Nach Grund und Quelle:")
        for (reason, host), n in sorted(by_host.items(), key=lambda x: -x[1])[:40]:
            lines.append(f"  [{reason}] {host}: {n}")
        lines += ["", "Beispiele (Grund | Quelle | Überschrift | Suche):"]
        for reason, host, title, query in self.rejected[:REVIEW_REJECT_LINES]:
            lines.append(f"  {reason} | {host} | {title[:90]} | {query}")
        lines += ["", "Gute Quelle abgelehnt? Dann ihre Domain in sources.json eintragen."]
        return "\n".join(lines) + "\n"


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
        src_url = (src_el.get("url") or "").strip() if src_el is not None else ""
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
        items.append({"h": title, "u": link, "s": src or "Google News", "host": host_of(src_url), "dt": dt})
    items.sort(key=lambda x: x["dt"], reverse=True)
    return items


def base_item(it):
    return {
        "h": it["h"],
        "u": it["u"],
        "s": it["s"],
        "d": it["dt"].strftime("%d.%m."),
        "z": it["dt"].strftime("%H:%M"),
        "ts": it["dt"].isoformat(timespec="minutes"),
    }


def collect_news(fetch, now, cfg, review):
    seen = set()
    errors = 0
    allow_de = cfg["de"]
    any_de = bool(cfg.get("erlaube_alle_de_domains"))

    def run_query(query, allowed, must, hl="de", gl="DE", ceid="DE:de", max_age=MAX_AGE_DAYS, de_section=True, skip=None):
        """Sucht, prüft Quelle und Thema, liefert höchstens PER_QUERY geprüfte Treffer."""
        nonlocal errors
        try:
            q = urllib.parse.quote_plus(f"{query} when:{max_age}d")
            items = parse_rss(fetch(NEWS_URL.format(q=q, hl=hl, gl=gl, ceid=ceid)), now, max_age)
        except Exception as e:  # Netzwerk, XML ... : weiter mit der nächsten Suche
            errors += 1
            log(f"  Warnung: Suche '{query}' fehlgeschlagen: {e}")
            return []
        good = []
        must_re = re.compile(must, re.I) if must else None
        skip_re = re.compile(skip, re.I) if skip else None
        for it in items:
            host = it["host"]
            allowed_host = domain_ok(host, allowed) or (de_section and any_de and host.endswith(".de"))
            if not allowed_host:
                review.no("Quelle nicht zugelassen", host, it["h"], query)
                continue
            if must_re and not must_re.search(it["h"]):
                review.no("Thema passt nicht", host, it["h"], query)
                continue
            if skip_re and skip_re.search(it["h"]):
                review.no("Thema ausgeschlossen", host, it["h"], query)
                continue
            review.ok(host)
            good.append(it)
            if len(good) >= PER_QUERY:
                break
        return good

    def fresh(it):
        key = norm_title(it["h"])
        if key in seen:
            return False
        seen.add(key)
        return True

    raw, leh, bran, eu = [], [], [], []

    for tag, query, must, skip in RAW_QUERIES:
        for it in run_query(query, allow_de, must, skip=skip):
            if fresh(it):
                o = base_item(it)
                o["t"] = tag
                raw.append(o)
    raw.sort(key=lambda x: x["ts"], reverse=True)
    raw = raw[:CAP_RAW]

    for kat, query, brand, must in LEH_QUERIES:
        if brand:
            must = "|".join(re.escape(b.split("'")[0]) for b in brand.split("|"))
        for it in run_query(query, allow_de, must, max_age=MAX_AGE_LEH):
            if fresh(it):
                o = base_item(it)
                o["k"] = kat
                o["r"] = detect_shop(it["h"])
                o["t"] = detect_product(it["h"])
                if brand:
                    hit = next((b for b in brand.split("|") if b.split("'")[0].lower() in it["h"].lower()), brand)
                    o["w"] = hit
                if kat == "Aktionen":
                    m = PRICE_RE.search(it["h"])
                    if m:
                        o["x"] = m.group(1).replace(".", ",") + " €"
                leh.append(o)
    # Gezielte Suche auf den Fachmedien: Einordnung der Meldung nach Schlüsselwörtern
    for dom in SITE_TRADE:
        for it in run_query(f"site:{dom} {SITE_TERMS}", [dom], SAUCE, max_age=MAX_AGE_LEH):
            if fresh(it):
                o = base_item(it)
                brand = next((b for b in BRANDS if b.lower() in it["h"].lower()), None)
                if brand:
                    o["k"], o["w"] = "Wettbewerber", brand
                elif re.search(NEW_RE, it["h"], re.I):
                    o["k"] = "Innovation"
                elif re.search(DEAL_RE, it["h"], re.I):
                    o["k"] = "Aktionen"
                else:
                    o["k"] = "Handel"
                o["r"] = detect_shop(it["h"])
                o["t"] = detect_product(it["h"])
                leh.append(o)
    # Händler-Meldungen: gezielt auf den Fachmedien nach jedem Händler suchen
    sites = " OR ".join(f"site:{d}" for d in SITE_TRADE)
    for shop, _pat in SHOPS:
        word = shop.split()[0]
        for it in run_query(f"({sites}) {shop}", SITE_TRADE, r"\b" + re.escape(word) + r"\b", max_age=MAX_AGE_LEH):
            if fresh(it):
                o = base_item(it)
                o["k"] = "Handel"
                o["r"] = shop if shop in ("Aldi Süd", "Aldi Nord") and detect_shop(it["h"]) == shop else detect_shop(it["h"])
                if o["r"] == "LEH allgemein":
                    o["r"] = shop if not shop.startswith("Aldi") else "LEH allgemein"
                o["t"] = detect_product(it["h"], default="")
                leh.append(o)
    leh.sort(key=lambda x: x["ts"], reverse=True)
    counts = {}
    capped = []
    for o in leh:
        counts[o["k"]] = counts.get(o["k"], 0) + 1
        if counts[o["k"]] <= CAP_LEH:
            capped.append(o)
    leh = capped

    for query, must in BRAN_QUERIES:
        for it in run_query(query, allow_de, must):
            if fresh(it):
                bran.append(base_item(it))
    bran.sort(key=lambda x: x["ts"], reverse=True)
    bran = bran[:CAP_BRAN]

    eu_count = {}
    for land, hl, gl, ceid, query in EU_QUERIES:
        allowed = cfg["eu"].get(land, [])
        for it in run_query(query, allowed, EU_PRODUKT, hl, gl, ceid, MAX_AGE_EU, de_section=False):
            if eu_count.get(land, 0) >= CAP_EU_PER_COUNTRY:
                break
            if fresh(it):
                eu.append({
                    "l": land,
                    "p": detect_product(it["h"]),
                    "o": f"{it['h']} ({it['s']})",
                    "u": it["u"],
                    "t": "–",
                })
                eu_count[land] = eu_count.get(land, 0) + 1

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

    cfg = load_sources(root)
    if cfg is None:
        log("Fehler: sources.json fehlt oder enthält keine Liste \"de\". Es wird nichts geschrieben.")
        return 1

    series = read_json(data / "series.json", {})
    manual = read_json(data / "manual.json", {})
    got_price = False

    # Handgepflegte Preise (Rapsöl, optional weitere)
    for name, mcfg in manual.items():
        if not isinstance(mcfg, dict) or mcfg.get("value") in (None, ""):
            continue
        x = to_float(mcfg.get("value"))
        d = mcfg.get("date") or today
        if x is None or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(d)):
            log(f"Warnung: manual.json, Eintrag '{name}' ist ungültig und wird übersprungen.")
            continue
        add_point(series, name, mcfg.get("unit", ""), int(mcfg.get("dec", 2)), str(d), x)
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
    log("Meldungen werden gesucht und geprüft ...")
    review = Review()
    raw, leh, bran, eu, total, errors = collect_news(fetch, now, cfg, review)
    log(f"Übernommen: {len(raw)} Rohstoff-, {len(leh)} LEH-, {len(bran)} Branchen-, {len(eu)} Europa-Meldungen "
        f"({len(review.rejected)} abgelehnt, {errors} Suchen mit Fehler).")
    (data / "quellenpruefung.txt").write_text(review.text(now), encoding="utf-8")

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
