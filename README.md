# News - Dashboard FK (NDBTFK.de)

Diese Seite zeigt Rohstoffpreise und Handelsnews für Ketchup, Mayo und Saucen. Jeden Morgen um 6 Uhr (deutsche Zeit) erzeugt ein Skript einen neuen Tagesstand. Es bleiben die letzten 4 Tage gespeichert, der Preisverlauf bleibt länger erhalten.

## Wichtig vorab

- **Die Seite liegt dann öffentlich im Internet.** Dieser Weg nutzt GitHub Pages. Eine kostenlose Seite ist für jeden mit dem Link sichtbar, einen Passwortschutz gibt es dabei nicht. Es kommen nur öffentliche Daten vor. Setze trotzdem keine internen Zahlen in die Dateien. Klär den Start im Zweifel mit eurer IT.
- **Die Meldungen** sind Überschriften mit Link zum Original, gefunden über Google-News-Suchen. Volltexte werden nicht übernommen.
- **Rapsöl** gibt es nicht frei als Tageswert. Du trägst den Preis selbst ein (Schritt 8).
- **Diesel** kommt automatisch aus dem bundesweiten Durchschnitt von benzinpreis-aktuell.de.
- **Aktionspreise:** Gefunden werden Meldungen und Prospekt-Artikel. Einen Preis zeigt die Seite nur, wenn er in der Überschrift steht.
- **Händler:** „Aldi“ ohne „Süd“ oder „Nord“ landet unter „LEH allgemein“.

## Einrichtung, Schritt für Schritt

1. **GitHub-Konto anlegen:** auf github.com mit „Sign up“ kostenlos registrieren.
2. **Neues Repository:** oben rechts auf „+“, dann „New repository“. Name: `ndbtfk`. Wähle „Public“. Kein Haken bei „Add a README“. Dann „Create repository“.
3. **Dateien hochladen:** Entpacke die ZIP-Datei. Im neuen Repository klickst du auf „uploading an existing file“. Ziehe diese Dinge ins Fenster: `index.html`, `robots.txt`, `README.md` und die Ordner `data` und `scripts`. Dann unten „Commit changes“.
4. **Zeitplan anlegen:** Klicke auf „Add file“ und „Create new file“. Tippe als Dateinamen genau `.github/workflows/daily.yml` ein (die Schrägstriche erzeugen die Ordner). Kopiere den Inhalt der Datei `daily.yml` aus dem entpackten Ordner `.github/workflows` hinein. Dann „Commit changes“.
5. **Rechte prüfen:** Unter „Settings“, „Actions“, „General“ ganz unten bei „Workflow permissions“ „Read and write permissions“ wählen und speichern.
6. **Seite veröffentlichen:** Unter „Settings“, „Pages“ bei „Source“ „Deploy from a branch“, Branch `main`, Ordner `/ (root)` wählen und speichern. Nach ein bis zwei Minuten steht dort die Adresse, meist `https://DEIN-NAME.github.io/ndbtfk/`.
7. **Ersten Lauf starten:** Klicke auf „Actions“, wähle links „Morgenlauf“ und dann „Run workflow“. Nach ein bis zwei Minuten erscheint ein grüner Haken. Lade die Seite neu (Strg + F5). Ab jetzt läuft das Skript jeden Morgen von selbst.
8. **Rapsöl eintragen:** Öffne im Repository die Datei `data/manual.json`, klicke auf den Stift, trage bei `"value"` den Preis in Euro je Tonne ein (zum Beispiel `1150`) und bei `"date"` das Datum im Format `"2026-12-01"`. Dann „Commit changes“. Der Wert erscheint beim nächsten Lauf. Willst du ihn sofort sehen, startest du den Lauf wie in Schritt 7.

## Wenn etwas nicht klappt

- **Roter Haken bei „Actions“:** Klicke den Lauf an, öffne den Schritt „Tagesstand erzeugen“ und kopiere die Fehlermeldung. Schick sie mir.
- **Diesel fehlt:** Dann hat die Schnittstelle einen anderen Aufbau als erwartet. Die Fehlermeldung aus dem Protokoll genügt mir zur Korrektur.
- **Fehler 403 beim Speichern:** Schritt 5 prüfen.
- **Seite zeigt nach dem Lauf noch den alten Stand:** Strg + F5 drücken. Hilft das nicht, schau unter „Actions“, ob der Pages-Lauf durchgelaufen ist.
- **Zeitplan pausiert:** GitHub kann zeitgesteuerte Läufe nach längerer Inaktivität pausieren. Dann bei „Actions“ den Zeitplan wieder aktivieren.

## Inhalt des Ordners

- `index.html`: die Seite
- `data/`: Tagesstände (`JJJJ-MM-TT.json`), `index.json` (Liste der Tage), `series.json` (Preisverlauf), `manual.json` (deine Preise)
- `scripts/update.py`: das Skript, das jeden Morgen läuft
- `.github/workflows/daily.yml`: der Zeitplan
- `robots.txt` und ein „noindex“-Hinweis in der Seite: bitten Suchmaschinen und KI-Crawler, die Seite nicht zu erfassen. Das ist eine Bitte und keine Sperre.
