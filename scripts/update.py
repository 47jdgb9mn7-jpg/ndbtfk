#!/usr/bin/env python3
"""Morgenlauf für News - Dashboard FK  (Version 2).

Nur Python-Standardbibliothek, keine Installation nötig.

Ablauf
  1. Preise:   Diesel (API benzinpreis-aktuell.de), Rapsöl & Co. aus data/manual.json
  2. Meldungen: Google-News-RSS-Suchen (parallel, mit Wiederholung bei Fehlern)
  3. Prüfung jeder Meldung, in dieser Reihenfolge:
       a) Quelle:   Webseite muss in sources.json stehen (Zulassungsliste)
       b) Thema:    Überschrift muss zum Suchbereich passen (Schlüsselwörter)
       c) Störer:   Aktienkurse, Rezepte, Gewinnspiele u. Ä. werden aussortiert
       d) Dublette: gleiche oder fast gleiche Überschrift nur einmal
       e) Menge:    erst nach der Prüfung greift die Obergrenze je Suche
  4. Schreibt data/JJJJ-MM-TT.json, data/series.json (Preisverlauf), data/index.json,
     data/quellenpruefung.txt (Prüfbericht) und löscht Tagesstände nach KEEP_DAYS Tagen.

Aufruf
  python3 scripts/update.py             läuft nur ab 6 Uhr Berliner Zeit und nur einmal pro Tag
  python3 scripts/update.py --force     läuft sofort und überschreibt den heutigen Stand
  python3 scripts/update.py --dry-run   schreibt nichts, zeigt nur den Prüfbericht

Rückgabewert 0 = in Ordnung, 1 = Fehler (der letzte gute Stand bleibt dann unverändert).
"""
import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# ============================================================================
# 1. EINSTELLUNGEN  (hier kannst du Zahlen ändern)
# ============================================================================
BERLIN = ZoneInfo("Europe/Berlin")
ROOT = Path(__file__).resolve().parent.parent

KEEP_DAYS = 4              # so viele Tagesstände bleiben gespeichert
MAX_AGE_DAYS = 6           # nur Meldungen der letzten 6 Tage
PER_QUERY = 4              # höchstens so viele geprüfte Treffer je Suche
CAP_RAW = 15               # Rohstoffe gesamt
CAP_LEH = 15               # LEH je Kategorie (Handel, Innovation, Wettbewerber, Aktionen)
CAP_BRAN = 10              # Branche gesamt
CAP_EU_PER_COUNTRY = 3     # Europa je Land
HIST_MAX = 400             # so viele Preispunkte bleiben im Verlauf
STALE_AUTO_DAYS = 3        # automatische Preise älter als das: Hinweis "Stand ..."
STALE_MANUAL_DAYS = 10     # handgepflegte Preise (Rapsöl) älter als das: Hinweis "Stand ..."
SIMILAR = 0.75             # ab dieser Wortübereinstimmung gelten zwei Überschriften als Dublette
MAX_ERROR_SHARE = 0.5      # schlagen mehr als so viele Suchen fehl, wird der Tag nicht geschrieben
REVIEW_REJECT_LINES = 150  # so viele abgelehnte Beispiele stehen im Prüfbericht

WORKERS = 3                # gleichzeitige Abfragen (klein halten, sonst sperrt Google)
PAUSE = 0.25               # Pause vor jeder Abfrage in Sekunden
RETRIES = 3                # Versuche je Abfrage
TIMEOUT = 25               # Sekunden
MAX_BYTES = 3_000_000      # größere Antworten werden abgelehnt

UA = "Mozilla/5.0 (compatible; NDBTFK-Dashboard/2.0)"
DIESEL_URL = "https://www.benzinpreis-aktuell.de/api.v2.php?data=nationwide"
NEWS_URL = "https://news.google.com/rss/search?q={q}&hl={hl}&gl={gl}&ceid={ceid}"

# ============================================================================
# 2. THEMEN UND SUCHEN
# ============================================================================
# Händler: Anzeigename -> Muster (Aldi Süd/Nord vor Aldi)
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

# Themenwörter. "Stark" gilt überall in der Überschrift (auch in Zusammensetzungen wie
# "Tomatenketchup"), "Schwach" nur am Wortanfang. Allgemeine Wörter wie "Pasta", "Chili"
# oder "Essig" fehlen bewusst: Sie würden Nudel- und Gewürzmeldungen hereinholen.
_STRONG = (r"ketchup|kétchup|mayonnaise|majonäse|mayo\b|sauce|soße|sosse|feinkost|remoulade|pesto|"
           r"passata|bolognese|tomatenmark|hot sauce|chilisauce|chili-sauce|sriracha|sambal|tabasco|"
           r"aioli|marinade|sojasauce|worcester|bbq|barbecue|pastasauce|nudelsauce|currysauce|würzsauce|"
           r"fertigsauce|würzmittel|condiment")
_WEAK = r"senf|dressing|dip|dips|hummus|sugo|salsa|curry"
SAUCE = rf"(?:{_STRONG})|(?<!\w)(?:{_WEAK})(?!\w)"

RAPS = r"raps"
EIER = r"(?<!\w)ei(?:er|erpreis\w*)(?!\w)|flüssigei|eiprodukt|legehenn|geflügelpest|vogelgrippe|eiermarkt"
DIESEL = r"diesel|kraftstoff|spritpreis|tankstelle|benzin"
BRANCHE = (r"lebensmittel|einzelhandel|supermarkt|discounter|handel|verpackung|ppwr|inflation|"
           r"verbraucherpreis|edeka|rewe|aldi|lidl|kaufland|schwarz-gruppe|nahrungsmittel")
EU_PRODUKT = (r"ketchup|kétchup|mayo|maionese|mayonesa|majonez|mayonaise|sauce|saus|salsa|salse|"
              r"(?<!\w)sos(?:y|ów)?(?!\w)|condiment|dressing|pesto|hot sauce|sriracha|sauces")

# Störer: solche Überschriften sind für Marktnews unbrauchbar
NOISE = (r"aktie|aktien|kursziel|dividende|börse|analyst|\bkurs\b|rezept|kochen mit|nachkochen|backen|"
         r"gewinnspiel|horoskop|weltmeister|fußball|bundesliga|"
         r"recette|ricetta|receta|przepis|recept|recipe|share price|stock price|"
         r"azioni|\bcotation\b|\baandeel")

# Allgemeinmedien (Stern, Zeit, SZ ...) dürfen im LEH-Bereich nur Meldungen mit Marktbezug liefern
MARKT = (r"hersteller|handel|konzern|sortiment|preis|auslist|listung|eigenmarke|discounter|supermarkt|"
         r"marktanteil|umsatz|produktion|lieferant|jahresgespräch|regal|rückruf|werk\b")
# Lifestyle, Kultur und Ratgeber sind im LEH-Bereich kein Marktgeschehen
LEH_NOISE = (r"kochbuch|buch über|tasting|plädoyer|kolumne|\bkultur\b|ranked|ranking|abnehmen|kalorien|"
             r"warum wir|besser als sein ruf|lieblings|hitliste|tipps?\b")
LEH_SECTIONS = ("leh", "leh_site", "leh_shop")

# Seitenmüll der Fachmedien: Themen-, Autoren- und Ranglistenseiten, Podcasts, Personalmeldungen
JUNK = (r"^thema:|alle beiträge von|nachrichten und informationen im überblick|audio news|themenwoche|"
        r"gehalts-check|\bbeliebteste[rn]?\b|produkt des jahres|\bpodcast\b|newsletter|vergütung:|"
        r"stellenabbau|aufsichtsrat|\bceo\b|umsätze im deutschen lebensmittelhandel nach kalenderwochen")
# Bei Diesel: Regionales und Ausland aussortieren
DIESEL_SKIP = (r"landkreis|in unserer region|in ihrer region|live-übersicht|slowenien|österreich|polen|"
               r"vietnam|schweiz|luxemburg|tschechien|ungarn|kroatien|nordmazedonien|belgien")

# Fachmedien für gezielte Suchen (Google-News-Operator "site:")
SITE_TRADE = ["lebensmittelzeitung.net", "lebensmittelpraxis.de", "supermarktinside.de",
              "horizont.net", "absatzwirtschaft.de"]
SITE_TERMS = 'Ketchup OR Mayonnaise OR Mayo OR Saucen OR Pastasauce OR "Hot Sauce" OR Feinkost OR Dressing OR Dip'

BRANDS = ["Kraft Heinz", "Heinz", "Hellmann", "Develey", "Thomy", "Zeisner", "Unilever", "Estrella",
          "Knorr", "Kühne", "Oetker", "Barilla", "Maggi", "Tabasco", "Sriracha", "Mutti", "Bertolli"]
NEW_RE = r"\bneu(?:e|er|es|heit|heiten)?\b|launch|lanciert|vorgestellt|neue sorte|erweitert sortiment"
DEAL_RE = r"angebot|aktion|prospekt|rabatt|sonderpreis|günstig"
SHOP_ANY = "|".join(pat for _, pat in SHOPS) + r"|\baldi\b"
PRICE_RE = re.compile(r"(\d{1,2}[,.]\d{2})\s?(?:€|Euro)")

# Rohstoffe: (Tag, Suchbegriff, Pflichtwörter, Ausschlusswörter)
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

# LEH: wenige breite Suchen (Google verlangt bei vielen Wörtern ALLE gleichzeitig, das ergab zu oft nichts).
# Die Einordnung in Handel / Innovation / Wettbewerber / Aktionen erfolgt danach über Schlüsselwörter.
BRAND_RE = "|".join(re.escape(b) for b in BRANDS)
BRAND_CTX = (r"lebensmittel|ketchup|mayo|sauce|soße|feinkost|konzern|hersteller|marke|handel|regal|sortiment|"
             r"produkt|werk\b|umsatz|rückruf|supermarkt|discounter|neu\b|launch")

# ----------------------------------------------------------------------------
# NAMENS- UND THEMENFILTER (gegen Verwechslungen wie "Heinz-Rudolf Kunze" = Heinz Ketchup)
# ----------------------------------------------------------------------------
# Alle Listen hier sind nur die Vorgabe. Du kannst sie OHNE Programmieren in der Datei
# filter.json (im Hauptordner des Repos) ergänzen oder ersetzen. Fehlt ein Eintrag dort,
# gilt die Vorgabe von hier. Ablauf je Überschrift (nur LEH-Bereiche, siehe judge()):
#   1. Ausschlussphrase enthalten?            -> sofort aussortiert
#   2. Marke als Vor-/Firmenname benutzt?     -> -3 Punkte  (z. B. "Heinz-Rudolf", "Knorr-Bremse")
#   3. Kultur-/Promi-Wort enthalten?          -> -2 Punkte  (Geburtstag, Konzert, Album ...)
#   4. Mehrdeutiger Händlername ohne Händlerbezug und nicht aus Fachmedium -> -2 Punkte
#   Pluspunkte: Produktwort +2 (schwaches Wort +1), Marke +1, Marktwort +1, Fachmedium +1, Händler +1
# Eine Überschrift braucht mindestens "mindestpunkte" Punkte (Vorgabe 2).
# Marken, die zugleich Produktnamen sind: "Sriracha-Knappheit" ist normal und kein Firmenname
PRODUKTMARKEN = ("Tabasco", "Sriracha")
DEFAULT_FILTER = {
    "mindestpunkte": 2,
    "ausschlussphrasen": [
        "Knorr-Bremse", "Kühne + Nagel", "Kühne+Nagel", "Kuehne+Nagel", "Kühne Logistics", "Kühne-Stiftung",
        "Kühne Holding", "Hotel Oetker", "Oetker Collection", "Muttertag", "Heinz Rühmann", "Heinz Erhardt",
        "Heinz-Rudolf Kunze", "Heinz Rudolf Kunze", "Penny Lane",
    ],
    # Wörter, die zugleich Marken- und Vornamen sind: "Heinz Müller" ist eine Person, "Heinz Ketchup" nicht
    "markenvornamen": ["Heinz", "Maggi", "Mutti"],
    # Danach folgende Großwörter zeigen KEINEN Personennamen an (Heinz Ketchup, Kraft Heinz Company ...)
    "erlaubte_nachwoerter": [
        "Ketchup", "Mayo", "Mayonnaise", "Company", "Co", "Deutschland", "Group", "Gruppe", "Foods", "Food",
        "Europe", "Kitchen", "Salatcreme", "Sauce", "Saucen", "Soße", "Soßen", "Tomato", "Beanz", "Baked",
        "Werk", "Konzern", "Marke", "AG", "GmbH", "SE", "Unternehmen", "Produkte", "Pasta", "Suppe", "Suppen",
        "Fix", "Gewürz", "Gewürze", "Würze", "Brühe", "Dressing", "Senf", "Hersteller",
    ],
    "kulturwoerter": [
        "Geburtstag", "Konzert", "Konzerte", "Album", "Tournee", "Tour", "Sänger", "Sängerin", "Schauspieler",
        "Schauspielerin", "Liedermacher", "Band", "Song", "Film", "Serie", "Roman", "Lesung", "Festival",
        "gestorben", "verstorben", "Nachruf", "Trauer", "Promi", "Fußball", "Bundesliga", "Tatort",
        "Hochzeit", "Schlagersänger", "Theater", "Ausstellung", "Kochbuch", "Rezept", "Rezepte",
    ],
    # Händlernamen, die auch etwas anderes bedeuten. Ohne eines der Kontextwörter (und außerhalb
    # von Fachmedien) gibt es Minuspunkte.
    "mehrdeutige_haendler": ["Penny", "Netto", "Norma", "Globus", "Metro", "Casino", "Dia", "Jumbo"],
    "haendler_kontext": [
        "Markt", "Märkte", "Filiale", "Filialen", "Discounter", "Supermarkt", "Handel", "Händler", "Kette",
        "Lebensmittel", "Sortiment", "Eigenmarke", "Kunden", "Konzern", "Gruppe", "Edeka", "Rewe", "Aldi",
        "Lidl", "Kaufland", "Preis", "Preise", "Angebot", "Aktion", "Einzelhandel", "LEH",
    ],
}


def load_filter(root):
    """Liest filter.json (falls vorhanden) und ergänzt fehlende Einträge mit den Vorgaben."""
    user = read_json(Path(root) / "filter.json", {})
    user = user if isinstance(user, dict) else {}
    f = {}
    for key, default in DEFAULT_FILTER.items():
        val = user.get(key)
        if key == "mindestpunkte":
            f[key] = val if isinstance(val, int) and not isinstance(val, bool) else default
        else:
            f[key] = [str(x) for x in val if str(x).strip()] if isinstance(val, list) else list(default)

    def alt(words):
        return "|".join(re.escape(w) for w in words) or r"(?!x)x"

    f["_phrase"] = re.compile(alt(f["ausschlussphrasen"]), re.I)
    f["_culture"] = re.compile(r"(?<!\w)(?:" + alt(f["kulturwoerter"]) + r")(?!\w)", re.I)
    f["_ambig"] = re.compile(r"(?<!\w)(?:" + alt(f["mehrdeutige_haendler"]) + r")(?!\w)")
    f["_ctx"] = re.compile(r"(?<!\w)(?:" + alt(f["haendler_kontext"]) + r")", re.I)
    # Groß-/Kleinschreibung zählt hier bewusst: Namen sind groß geschrieben
    ok = alt(f["erlaubte_nachwoerter"])
    f["_firstname"] = re.compile(
        r"(?<![\w-])(?<!Kraft )(?:" + alt(f["markenvornamen"]) + r")[ -](?!(?:" + ok + r")(?!\w))[A-ZÄÖÜ][a-zäöüß]+")
    # Marke direkt mit Bindestrich/Plus an einen Firmennamen gehängt: "Knorr-Bremse", "Kühne+Nagel"
    f["_compound"] = re.compile(
        r"(?<![\w-])(?:" + alt([b for b in BRANDS if b not in PRODUKTMARKEN]) + r")(?:-|\s?\+\s?)(?!(?:" + ok
        + r")(?!\w))[A-ZÄÖÜ][a-zäöüß]+")
    return f


def judge(title, section, is_fach, filt):
    """Bewertet eine Überschrift. Rückgabe: (angenommen?, Grund, Detail).
    Außerhalb der LEH-Bereiche wird nur auf Namensverwechslungen geprüft."""
    m = filt["_phrase"].search(title)
    if m:
        return False, "Namensverwechslung", f"Ausschlussphrase '{m.group(0)}'"
    pts, notes = 0, []

    def add(n, why):
        nonlocal pts
        pts += n
        notes.append(f"{n:+d} {why}")

    m = filt["_firstname"].search(title) or filt["_compound"].search(title)
    if m:
        if section not in LEH_SECTIONS:
            return False, "Namensverwechslung", f"Marke als Name '{m.group(0)}'"
        add(-3, f"Marke als Name '{m.group(0)}'")
    if section not in LEH_SECTIONS:
        return True, "", ""
    if re.search(_STRONG, title, re.I):
        add(2, "Produktwort")
    elif re.search(r"(?<!\w)(?:" + _WEAK + r")(?!\w)", title, re.I):
        add(1, "schwaches Produktwort")
    if re.search(BRAND_RE, title, re.I):
        add(1, "Marke")
    if re.search(MARKT, title, re.I):
        add(1, "Marktwort")
    if is_fach:
        add(1, "Fachmedium")
    if section == "leh_shop":
        add(1, "Händler")
    m = filt["_culture"].search(title)
    if m:
        add(-2, f"Kulturwort '{m.group(0)}'")
    m = filt["_ambig"].search(title)
    if m and not is_fach and not filt["_ctx"].search(title):
        add(-2, f"mehrdeutiger Händlername '{m.group(0)}' ohne Händlerbezug")
    detail = f"Punkte {pts}: " + ", ".join(notes)
    if pts < filt["mindestpunkte"]:
        reason = "Kulturmeldung" if any("Kulturwort" in n for n in notes) else (
            "Namensverwechslung" if any("als Name" in n for n in notes) else "Zu wenig Hinweise")
        return False, reason, detail
    return True, "", detail


LEH_QUERIES = [
    ("Ketchup OR Mayonnaise OR Mayo", SAUCE),
    ("Saucen OR Grillsauce OR Pastasauce OR Feinkost OR Dressing", SAUCE),
    ('"Hot Sauce" OR Sriracha OR Chilisauce OR Tabasco OR Sambal', SAUCE),
    ("(Ketchup OR Mayonnaise OR Saucen) (Handel OR Hersteller OR Discounter OR Eigenmarke)", SAUCE),
    ("(Ketchup OR Mayonnaise OR Saucen) (Neuheit OR Launch OR neu OR Innovation)", SAUCE),
    ("(Ketchup OR Mayonnaise OR Saucen OR Grillsauce) (Angebot OR Prospekt OR Aktion)", SAUCE),
    ("Heinz OR Hellmann's OR Develey OR Thomy OR Zeisner OR Knorr OR Maggi OR Barilla OR Estrella",
     rf"(?=.*(?:{BRAND_RE}))(?=.*(?:{SAUCE}|{BRAND_CTX}))"),
]

# Branche: (Suchbegriff, Pflichtwörter)
BRAN_QUERIES = [
    ("Lebensmitteleinzelhandel Branche Handel", BRANCHE),
    ("Lebensmittelpreise Inflation Verbraucherpreise", BRANCHE),
    ("Verpackung PPWR Lebensmittel Hersteller", BRANCHE),
]

# Europa: (Land, hl, gl, ceid, Suchbegriff in Landessprache)
EU_QUERIES = [
    ("Frankreich", "fr", "FR", "FR:fr", '(ketchup OR mayonnaise OR sauce) "grande distribution"'),
    ("Frankreich", "fr", "FR", "FR:fr", "ketchup OR mayonnaise"),
    ("Frankreich", "fr", "FR", "FR:fr", "site:lsa-conso.fr ketchup OR mayonnaise OR sauce"),
    ("Niederlande", "nl", "NL", "NL:nl", "(ketchup OR mayonaise OR saus) supermarkt"),
    ("Niederlande", "nl", "NL", "NL:nl", "ketchup OR mayonaise"),
    ("Niederlande", "nl", "NL", "NL:nl", "site:distrifood.nl ketchup OR mayonaise OR saus"),
    ("Italien", "it", "IT", "IT:it", "(ketchup OR maionese OR salsa) supermercati"),
    ("Italien", "it", "IT", "IT:it", "ketchup OR maionese"),
    ("Italien", "it", "IT", "IT:it", "site:ilfattoalimentare.it ketchup OR maionese OR salse"),
    ("Spanien", "es", "ES", "ES:es", "(kétchup OR mayonesa OR salsa) supermercados"),
    ("Spanien", "es", "ES", "ES:es", "kétchup OR mayonesa"),
    ("Spanien", "es", "ES", "ES:es", "site:alimarket.es kétchup OR mayonesa OR salsas"),
    ("Polen", "pl", "PL", "PL:pl", "(ketchup OR majonez OR sos) sieci handlowe"),
    ("Polen", "pl", "PL", "PL:pl", "ketchup OR majonez"),
    ("Polen", "pl", "PL", "PL:pl", "site:portalspozywczy.pl ketchup OR majonez OR sosy"),
    ("Großbritannien", "en-GB", "GB", "GB:en", "(ketchup OR mayonnaise OR sauce) supermarket"),
    ("Großbritannien", "en-GB", "GB", "GB:en", "ketchup OR mayonnaise"),
    ("Großbritannien", "en-GB", "GB", "GB:en", "site:thegrocer.co.uk ketchup OR mayonnaise OR sauce"),
]


# ============================================================================
# 3. HILFSFUNKTIONEN
# ============================================================================
def log(msg):
    print(msg, flush=True)


def http_get(url, timeout=TIMEOUT):
    """Lädt eine URL (nur https), mit Wiederholung bei Netz-, 429- und 5xx-Fehlern."""
    if not url.startswith("https://"):
        raise ValueError("nur https erlaubt")
    last = None
    for attempt in range(RETRIES):
        time.sleep(PAUSE if attempt == 0 else 2 ** attempt)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ValueError("Antwort zu groß")
            return data
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = e
    raise last if last else RuntimeError("Abruf fehlgeschlagen")


def fmt_de(v, dec):
    return f"{v:,.{dec}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def pct_text(p):
    return f"{p:+.1f}".replace(".", ",") + " %"


def to_float(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip().replace(",", "."))
        except ValueError:
            return None
    return None


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_atomic(path, text):
    """Schreibt erst in eine Hilfsdatei und tauscht sie dann aus: nie halb geschriebene Dateien."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_json(path, obj):
    write_atomic(path, json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


# --- Diesel -----------------------------------------------------------------
def plausible_diesel(x):
    """Dieselpreis in Euro je Liter; Cent-Werte werden umgerechnet."""
    if x is None:
        return None
    if 80 < x < 400:
        x /= 100.0
    return x if 0.8 < x < 4.0 else None


def find_any_price(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            x = find_any_price(v) if isinstance(v, (dict, list)) else plausible_diesel(to_float(v))
            if x is not None:
                return x
    elif isinstance(obj, list):
        for v in obj:
            x = find_any_price(v) if isinstance(v, (dict, list)) else plausible_diesel(to_float(v))
            if x is not None:
                return x
    return None


def find_diesel(obj):
    """Sucht im JSON der API rekursiv einen Dieselpreis (Aufbau der API ist nicht fest verdrahtet)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if "diesel" in str(k).lower():
                x = find_any_price(v) if isinstance(v, (dict, list)) else plausible_diesel(to_float(v))
                if x is not None:
                    return x
        for v in obj.values():
            x = find_diesel(v)
            if x is not None:
                return x
    elif isinstance(obj, list):
        for v in obj:
            x = find_diesel(v)
            if x is not None:
                return x
    return None


# --- Texte ------------------------------------------------------------------
def tokens(title):
    return set(re.findall(r"[a-zäöüß0-9]{3,}", title.lower()))


def is_duplicate(title, seen_tokens):
    t = tokens(title)
    if not t:
        return False
    for s in seen_tokens:
        if len(t & s) / max(1, len(t | s)) >= SIMILAR:
            return True
    return False


def detect_product(title, default="Saucen"):
    low = title.lower()
    if "ketchup" in low or "kétchup" in low or "catsup" in low:
        return "Ketchup"
    if any(w in low for w in ("mayo", "majonez", "maionese", "mayonesa")):
        return "Mayo"
    return default


def classify(title):
    """Ordnet eine LEH-Meldung ein: (Kategorie, Marke oder None)."""
    brand = next((b for b in BRANDS if b.lower() in title.lower()), None)
    if brand:
        return "Wettbewerber", brand
    if re.search(NEW_RE, title, re.I):
        return "Innovation", None
    if re.search(DEAL_RE, title, re.I):
        return "Aktionen", None
    return "Handel", None


def detect_shop(title):
    low = title.lower()
    for name, pat in SHOPS:
        if re.search(pat, low):
            return name
    return "LEH allgemein"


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
    if not isinstance(cfg, dict) or not isinstance(cfg.get("de"), list) or not cfg["de"]:
        return None
    cfg["de"] = [str(d).lower().strip() for d in cfg["de"]]
    fach = cfg.get("de_fach") if isinstance(cfg.get("de_fach"), list) else cfg["de"]
    cfg["fach"] = [str(d).lower().strip() for d in fach]
    cfg["medien"] = [d for d in cfg["de"] if d not in cfg["fach"]]
    sperr = cfg.get("sperrliste") if isinstance(cfg.get("sperrliste"), list) else []
    cfg["sperr"] = [str(d).lower().strip() for d in sperr]
    eu = cfg.get("eu") if isinstance(cfg.get("eu"), dict) else {}
    cfg["eu"] = {k: [str(d).lower().strip() for d in v] for k, v in eu.items() if isinstance(v, list)}
    return cfg


# ============================================================================
# 4. PRÜFBERICHT
# ============================================================================
class Review:
    """Sammelt, was angenommen und abgelehnt wurde und welche Suchen leer blieben."""

    def __init__(self):
        self.accepted = {}
        self.rejected = []
        self.empty = []      # Suchen ohne jede Antwort (nach Zeitfilter)
        self.failed = []     # Suchen mit Fehler
        self.notes = []

    def ok(self, host):
        self.accepted[host] = self.accepted.get(host, 0) + 1

    def no(self, reason, host, title, query, detail=""):
        self.rejected.append((reason, host or "unbekannt", title, query, detail))

    def text(self, now):
        L = [f"Quellenprüfung vom {now:%d.%m.%Y %H:%M} Uhr", ""]
        L.append(f"Angenommen: {sum(self.accepted.values())} Meldungen von {len(self.accepted)} Quellen")
        for h, n in sorted(self.accepted.items(), key=lambda x: -x[1]):
            L.append(f"  {h}: {n}")
        L += ["", f"Abgelehnt: {len(self.rejected)} Meldungen", "Nach Grund und Quelle:"]
        by = {}
        for reason, host, _, _, _ in self.rejected:
            by[(reason, host)] = by.get((reason, host), 0) + 1
        for (reason, host), n in sorted(by.items(), key=lambda x: -x[1])[:40]:
            L.append(f"  [{reason}] {host}: {n}")
        if self.failed:
            L += ["", f"Suchen mit Fehler ({len(self.failed)}):"] + [f"  {q}  ->  {e}" for q, e in self.failed]
        if self.empty:
            L += ["", f"Suchen ohne Treffer ({len(self.empty)}):"] + [f"  {q}" for q in self.empty]
        if self.notes:
            L += ["", "Hinweise:"] + [f"  {n}" for n in self.notes]
        L += ["", "Beispiele abgelehnt (Grund | Quelle | Überschrift | Suche | Begründung):"]
        for reason, host, title, query, detail in self.rejected[:REVIEW_REJECT_LINES]:
            L.append(f"  {reason} | {host} | {title[:90]} | {query}" + (f" | {detail}" if detail else ""))
        L += ["", "Gute Quelle abgelehnt? Dann ihre Domain in sources.json eintragen."]
        return "\n".join(L) + "\n"


# ============================================================================
# 5. RSS UND SUCHPLAN
# ============================================================================
def parse_rss(data, now, max_age_days):
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ValueError("Unerwartete XML-Struktur (DOCTYPE/ENTITY)")
    root = ET.fromstring(data)
    items = []
    for it in root.iter("item"):
        title = html.unescape((it.findtext("title") or "").strip())
        link = (it.findtext("link") or "").strip()
        pub = it.findtext("pubDate")
        el = it.find("source")
        src = (el.text or "").strip() if el is not None else ""
        src_url = (el.get("url") or "").strip() if el is not None else ""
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
        "h": it["h"], "u": it["u"], "s": it["s"],
        "d": it["dt"].strftime("%d.%m."), "z": it["dt"].strftime("%H:%M"),
        "ts": it["dt"].isoformat(timespec="minutes"),
        "g": it["host"],
    }


class Search:
    """Eine geplante Suche samt ihren Prüfregeln."""

    def __init__(self, section, query, allowed, must=None, skip=None, hl="de", gl="DE", ceid="DE:de",
                 meta=None, noise=True, ctx=None, cap=None):
        self.section, self.query, self.allowed = section, query, allowed
        self.must, self.skip, self.hl, self.gl, self.ceid = must, skip, hl, gl, ceid
        self.meta = meta or {}
        self.noise = noise
        self.cap = cap or PER_QUERY
        self.ctx = ctx          # (Domains, Regex): nur mit Marktbezug in der Überschrift zugelassen
        self.items = None
        self.error = None

    def url(self):
        q = urllib.parse.quote_plus(f"{self.query} when:{MAX_AGE_DAYS}d")
        return NEWS_URL.format(q=q, hl=self.hl, gl=self.gl, ceid=self.ceid)


def plan_searches(cfg):
    """Baut die komplette Liste der Suchen (die Reihenfolge bestimmt, wer bei Dubletten gewinnt)."""
    de = cfg["de"]
    ctx = (cfg["medien"], MARKT)
    S = []
    for tag, q, must, skip in RAW_QUERIES:
        # Rapsöl: nur Agrar-, Fach- und Amtsquellen. Eier und Diesel: auch allgemeine Medien.
        S.append(Search("raw", q, cfg["fach"] if tag == "Rapsöl" else de, must, skip, meta={"tag": tag}))

    for q, must in LEH_QUERIES:
        S.append(Search("leh", q, cfg["fach"], must, ctx=ctx))

    for dom in SITE_TRADE:
        S.append(Search("leh_site", f"site:{dom} {SITE_TERMS}", [dom], SAUCE))

    # Händlernews: je Fachmedium die neuesten Artikel holen und lokal nach Händlernamen filtern
    # (Google ignoriert den Händlernamen bei site:-Suchen, deshalb wird nicht je Händler gesucht)
    for dom in SITE_TRADE:
        S.append(Search("leh_shop", f"site:{dom}", [dom], SHOP_ANY, cap=12))

    for q, must in BRAN_QUERIES:
        S.append(Search("bran", q, de, must))

    for land, hl, gl, ceid, q in EU_QUERIES:
        S.append(Search("eu", q, cfg["eu"].get(land, []), EU_PRODUKT, hl=hl, gl=gl, ceid=ceid,
                        meta={"land": land}))
    return S


def fetch_all(searches, fetch, now):
    """Ruft alle Suchen parallel ab. Fehler einer Suche stoppen die anderen nicht."""
    def one(s):
        try:
            s.items = parse_rss(fetch(s.url()), now, MAX_AGE_DAYS)
        except Exception as e:  # Netz, HTTP, XML: nur diese Suche fällt aus
            s.error = f"{type(e).__name__}: {e}"
            s.items = []
        return s

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        list(ex.map(one, searches))


# ============================================================================
# 6. PRÜFUNG UND EINSORTIERUNG
# ============================================================================
def collect_news(fetch, now, cfg, review):
    searches = plan_searches(cfg)
    fetch_all(searches, fetch, now)
    errors = sum(1 for s in searches if s.error)

    seen_keys, seen_tokens = set(), []
    any_de = bool(cfg.get("erlaube_alle_de_domains"))
    noise_re = re.compile(NOISE, re.I)
    leh_noise_re = re.compile(LEH_NOISE, re.I)
    junk_re = re.compile(JUNK, re.I)
    filt = cfg["filter"]

    def select(s):
        """Wendet Quelle, Thema, Störer und Dubletten an und gibt höchstens PER_QUERY Treffer zurück."""
        if s.error:
            review.failed.append((s.query, s.error))
            return []
        if not s.items:
            review.empty.append(s.query)
            return []
        must_re = re.compile(s.must, re.I) if s.must else None
        skip_re = re.compile(s.skip, re.I) if s.skip else None
        good = []
        for it in s.items:
            host, title = it["host"], it["h"]
            is_de = s.section != "eu"
            if domain_ok(host, cfg["sperr"]):
                review.no("Quelle gesperrt", host, title, s.query)
                continue
            host_ok = domain_ok(host, s.allowed) or (is_de and any_de and host.endswith(".de"))
            if not host_ok and s.ctx and domain_ok(host, s.ctx[0]):
                if re.search(s.ctx[1], title, re.I):
                    host_ok = True
                else:
                    review.no("Allgemeinmedium ohne Marktbezug", host, title, s.query)
                    continue
            if not host_ok:
                review.no("Quelle nicht zugelassen", host, title, s.query)
                continue
            if must_re and not must_re.search(title):
                review.no("Thema passt nicht", host, title, s.query)
                continue
            if junk_re.search(title):
                review.no("Seitenmüll", host, title, s.query)
                continue
            if s.section != "raw":
                passed, why, detail = judge(title, s.section, domain_ok(host, cfg["fach"]), filt)
                if not passed:
                    review.no(why, host, title, s.query, detail)
                    continue
            if (skip_re and skip_re.search(title)) or (s.noise and s.section != "bran" and noise_re.search(title)) \
                    or (s.section in LEH_SECTIONS and leh_noise_re.search(title)):
                review.no("Thema ausgeschlossen", host, title, s.query)
                continue
            key = re.sub(r"[^a-z0-9äöüß]", "", title.lower())[:80]
            if key in seen_keys or is_duplicate(title, seen_tokens):
                review.no("Dublette", host, title, s.query)
                continue
            seen_keys.add(key)
            seen_tokens.append(tokens(title))
            review.ok(host)
            good.append(it)
            if len(good) >= s.cap:
                break
        return good

    raw, leh, bran, eu = [], [], [], []
    eu_count = {}

    for s in searches:
        for it in select(s):
            o = base_item(it)
            if s.section == "raw":
                o["t"] = s.meta["tag"]
                raw.append(o)
            elif s.section == "leh":
                o["k"], brand = classify(it["h"])
                if brand:
                    o["w"] = brand
                o["r"] = detect_shop(it["h"])
                o["t"] = detect_product(it["h"])
                if o["k"] == "Aktionen":
                    m = PRICE_RE.search(it["h"])
                    if m:
                        o["x"] = m.group(1).replace(".", ",") + " €"
                leh.append(o)
            elif s.section == "leh_site":
                o["k"], brand = classify(it["h"])
                if brand:
                    o["w"] = brand
                o["r"] = detect_shop(it["h"])
                o["t"] = detect_product(it["h"])
                leh.append(o)
            elif s.section == "leh_shop":
                o["k"] = "Handel"
                o["r"] = detect_shop(it["h"])
                o["t"] = detect_product(it["h"], default="")
                leh.append(o)
            elif s.section == "bran":
                bran.append(o)
            elif s.section == "eu":
                land = s.meta["land"]
                if eu_count.get(land, 0) >= CAP_EU_PER_COUNTRY:
                    continue
                eu_count[land] = eu_count.get(land, 0) + 1
                eu.append({"l": land, "p": detect_product(it["h"]), "o": it["h"], "s": it["s"],
                           "d": it["dt"].strftime("%d.%m."), "g": it["host"], "u": it["u"]})

    raw.sort(key=lambda x: x["ts"], reverse=True)
    raw = raw[:CAP_RAW]
    leh.sort(key=lambda x: x["ts"], reverse=True)
    counts, capped = {}, []
    for o in leh:
        counts[o["k"]] = counts.get(o["k"], 0) + 1
        if counts[o["k"]] <= CAP_LEH:
            capped.append(o)
    leh = capped
    bran.sort(key=lambda x: x["ts"], reverse=True)
    bran = bran[:CAP_BRAN]

    total = len(raw) + len(leh) + len(bran) + len(eu)
    return raw, leh, bran, eu, total, errors, len(searches)


# ============================================================================
# 7. PREISE
# ============================================================================
def add_point(series, name, unit, dec, day_iso, value, manual=False, src=""):
    ser = series.setdefault(name, {"unit": unit, "dec": dec, "points": []})
    ser["unit"], ser["dec"], ser["manual"], ser["src"] = unit, dec, manual, src
    pts = [p for p in ser["points"] if p[0] != day_iso]
    pts.append([day_iso, round(float(value), 4)])
    pts.sort(key=lambda p: p[0])
    ser["points"] = pts[-HIST_MAX:]


def build_kpi(name, ser, day_iso):
    pts = []
    for d, v in ser.get("points", []):
        try:
            if d <= day_iso:
                pts.append((date.fromisoformat(d), float(v)))
        except (ValueError, TypeError):
            continue
    if not pts:
        return None
    last_d, last_v = pts[-1]
    dec = ser.get("dec", 2)

    def change(lo, hi):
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
    age = (date.fromisoformat(day_iso) - last_d).days
    stale = age > (STALE_MANUAL_DAYS if ser.get("manual") else STALE_AUTO_DAYS)
    return {"name": name, "unit": ser.get("unit", ""), "val": fmt_de(last_v, dec), "w": w, "m": m,
            "wu": wu, "mu": mu, "s": vals,
            "asof": last_d.isoformat(), "since": pts[0][0].isoformat(), "n": len(pts),
            "src": "manuell gepflegt" if ser.get("manual") else ser.get("src", ""),
            "stale": stale}


# ============================================================================
# 8. HAUPTLAUF
# ============================================================================
def run(now=None, force=False, root=ROOT, fetch=http_get, dry_run=False):
    now = (now or datetime.now(BERLIN)).astimezone(BERLIN)
    today = now.date().isoformat()
    data = Path(root) / "data"
    day_file = data / f"{today}.json"

    if not force and now.hour < 6:
        log(f"Übersprungen: es ist erst {now:%H:%M} Uhr Berliner Zeit (Start ab 6 Uhr).")
        return 0
    if not force and day_file.exists():
        log(f"Übersprungen: Tagesstand {today} liegt schon vor.")
        return 0

    cfg = load_sources(root)
    if cfg is None:
        log('Fehler: sources.json fehlt oder enthält keine Liste "de". Es wird nichts geschrieben.')
        return 1
    cfg["filter"] = load_filter(root)
    if not dry_run:
        data.mkdir(parents=True, exist_ok=True)

    review = Review()
    series = read_json(data / "series.json", {})
    if not isinstance(series, dict):
        series = {}
    manual = read_json(data / "manual.json", {})
    got_price = False

    # Handgepflegte Preise
    for name, mcfg in (manual.items() if isinstance(manual, dict) else []):
        if not isinstance(mcfg, dict) or mcfg.get("value") in (None, ""):
            continue
        x = to_float(mcfg.get("value"))
        d = str(mcfg.get("date") or today)
        try:
            date.fromisoformat(d)
        except ValueError:
            x = None
        if x is None:
            log(f"Warnung: manual.json, Eintrag '{name}' ist ungültig und wird übersprungen.")
            review.notes.append(f"manual.json: Eintrag '{name}' ungültig")
            continue
        add_point(series, name, mcfg.get("unit", ""), int(mcfg.get("dec", 2)), d, x, manual=True)
        got_price = True
        log(f"Manuell: {name} = {x} am {d}")

    # Diesel
    try:
        diesel = find_diesel(json.loads(fetch(DIESEL_URL).decode("utf-8")))
        if diesel is None:
            log("Warnung: In der Diesel-API wurde kein Dieselpreis gefunden.")
            review.notes.append("Diesel-API: kein Preis gefunden (Aufbau geändert?)")
        else:
            add_point(series, "Diesel", "€/l", 2, today, diesel, src="benzinpreis-aktuell.de")
            got_price = True
            log(f"Diesel: {diesel:.3f} €/l")
    except Exception as e:
        log(f"Warnung: Dieselpreis konnte nicht abgerufen werden: {e}")
        review.notes.append(f"Diesel-API nicht erreichbar: {type(e).__name__}")

    # Meldungen
    log("Meldungen werden gesucht und geprüft ...")
    raw, leh, bran, eu, total, errors, n_search = collect_news(fetch, now, cfg, review)
    log(f"Übernommen: {len(raw)} Rohstoff-, {len(leh)} LEH-, {len(bran)} Branchen-, {len(eu)} Europa-Meldungen "
        f"({len(review.rejected)} abgelehnt, {errors} von {n_search} Suchen mit Fehler, "
        f"{len(review.empty)} ohne Treffer).")

    if dry_run:
        print(review.text(now))
        return 0

    write_atomic(data / "quellenpruefung.txt", review.text(now))

    unreliable = n_search and errors / n_search > MAX_ERROR_SHARE
    if got_price:
        write_json(data / "series.json", series)      # Preise gehen nie verloren
    if unreliable:
        log(f"Fehler: {errors} von {n_search} Suchen schlugen fehl. Der Tagesstand wird nicht geschrieben, "
            "der letzte gute Stand bleibt.")
        return 1
    if total == 0 and not got_price:
        log("Fehler: weder Meldungen noch Preise erhalten. Es wird nichts geschrieben.")
        return 1

    kpis = []
    for name in ["Rapsöl", "Diesel"] + [n for n in series if n not in ("Rapsöl", "Diesel")]:
        if name in series:
            k = build_kpi(name, series[name], today)
            if k:
                kpis.append(k)

    write_json(day_file, {
        "generated": now.isoformat(timespec="minutes"),
        "kpis": kpis, "raw": raw, "leh": leh, "bran": bran, "eu": eu, "fazit": None,
        "meta": {"schema": 2, "angenommen": sum(review.accepted.values()),
                 "abgelehnt": len(review.rejected), "suchfehler": errors, "suchen": n_search},
    })
    log(f"Geschrieben: {day_file.name}")

    days = sorted((p.stem for p in data.glob("*.json") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem)),
                  reverse=True)
    for old in days[KEEP_DAYS:]:
        (data / f"{old}.json").unlink()
        log(f"Gelöscht: {old}.json")
    write_json(data / "index.json", {"days": days[:KEEP_DAYS], "updated": now.isoformat(timespec="minutes")})
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true", help="sofort laufen, auch vor 6 Uhr oder wenn der Tag existiert")
    ap.add_argument("--dry-run", action="store_true", help="nichts schreiben, nur den Prüfbericht ausgeben")
    args = ap.parse_args()
    sys.exit(run(force=args.force or args.dry_run, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
