# Türkmek

Nudging-App zum Türkischlernen. Dreimal am Tag kommt eine Karte per Telegram:
Bild, Wort, Beispielsatz, dazu eine Sprachnachricht. Einmal am Tag kommt
zusätzlich ein kleines Grammatik-Bit mit Quiz. Zwei Buttons, ein Tap – oder
eine gesprochene Antwort – daraus lernt ein Spaced-Repetition-Algorithmus,
was morgen wieder dran ist.

Der Name ist ein Wortspiel: `türk` plus die türkische Infinitivendung `-mek`,
wie in `yürümek` (gehen) oder `gülmek` (lachen) – ein Verb, das es nicht gibt.

**Stand:** 98 A1-Wörter (50 Nomen, 20 Verben, 12 Adjektive, 6 Farben,
10 Alltagswörter), 16 Grammatik-Bits (A2/B1), Karten-Pipeline und
Telegram-Bot laufen.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

cp .env.example .env      # Token von @BotFather eintragen
python -m turkmek.bot
```

Alternativ startet `./run.sh` den Bot und legt die venv bei Bedarf an.

Danach im Chat einmal `/start` schicken. Der erste Nutzer wird automatisch
freigeschaltet, alle weiteren ignoriert der Bot.

Läuft, solange der Prozess läuft. Für Dauerbetrieb braucht es später einen
Rechner, der an bleibt (VPS, Pi) oder `python -m turkmek.bot --once` per cron.

## Kommandos im Chat

| Kommando | Wirkung |
|---|---|
| `/next` | sofort eine Karte |
| `/bit` | sofort ein Grammatik-Bit |
| `/was` | sofort eine Hör-Nudge („Was war das?“) |
| `/heute` | was heute noch kommt, wie viel fällig ist |
| `/stats` | Serie, Trefferquote, fällige Karten |
| `/pause 7` | sieben Tage Ruhe (ohne Zahl: ein Tag) |
| `/resume` | weiter |
| `/zeit 08:30 13:00 20:00` | Sendezeiten ändern |
| `/audio an` / `/audio aus` | Sprachnachricht zur Karte ein/aus |

## Kommandozeile

```bash
python -m turkmek.cli status     # Überblick
python -m turkmek.cli due        # was gerade fällig ist
python -m turkmek.cli send       # sofort eine Karte (delegiert an turkmek.send)
python -m turkmek.cli pause 7
python -m turkmek.cli resume
python -m turkmek.cli reset kapi # Wort zurück auf neu
```

## Karte auf Abruf (soft)

Eine Karte pro Aufruf, ohne auf einen Slot zu warten:

```bash
python -m turkmek.send                 # eine Karte
python -m turkmek.send --count 3       # drei Karten
python -m turkmek.send --dry-run       # nur zeigen, was käme
python -m turkmek.send --force         # auch während einer Pause
```

Der Soft-Versand ignoriert das Tagesbudget für neue Wörter – wer fragt,
bekommt. Wiederholt wird trotzdem nichts, was heute schon raus ist. Und er
verbraucht **keinen** Slot: der 13:00-Versand findet danach trotzdem statt.
Gedacht für cron, launchd oder einfach von Hand: ein Aufruf, eine Karte,
Prozess beendet.

```cron
30 9 * * * cd ~/Documents/projects/tuerkmek && .venv/bin/python -m turkmek.send
```

## Sprachnachricht zur Karte

Zu jeder Karte kommt eine Voice Note: erst das Wort, dann der Beispielsatz.
Bei Grammatik-Bits wird der Beispielsatz gesprochen. Die Nachricht wird als
Antwort auf das Foto mit `disable_notification` geschickt – kein zweiter Ping,
die Buttons bleiben am Foto. Mit `/audio aus` schweigt der Bot wieder;
`TURKMEK_AUDIO` in `.env` setzt den Startwert.

Gesprochen wird vorab und lokal mit [Piper](https://github.com/OHF-Voice/piper1-gpl)
(`tr_TR-dfki-medium`), umgewandelt mit `ffmpeg` in OGG/Opus. Die Clips liegen
wie Karten und Icons in `assets/audio/` und sind eingecheckt – der Bot selbst
braucht weder Piper noch ffmpeg. Ein fehlender Clip oder eine kaputte
Voice-Note verhindert nie die Karte.

```bash
pip install -r requirements-audio.txt
python -m piper.download_voices tr_TR-dfki-medium --data-dir data/models/piper

python -m turkmek.audio              # alles, was fehlt oder veraltet ist
python -m turkmek.audio --only kapi  # nur ein Wort (Karte + Was-Clip)
python -m turkmek.audio --bits       # nur die Grammatik-Bits
python -m turkmek.audio --was        # nur die Hör-Nudge-Clips
python -m turkmek.audio --all        # alles neu sprechen
```

Geändert wird nur, was sich gegenüber dem Hash-Manifest in
`assets/audio/.manifest.json` geändert hat (Text, Stimme oder Formatversion).

## Sprachantwort (lokal)

Antworte per Reply auf eine Vokabelkarte mit einer Sprachnachricht – dem Wort
oder dem Beispielsatz. Transkribiert wird lokal mit
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) (Modell `small`,
beim ersten Mal einmalig nach `data/models/whisper/` geladen, danach offline;
CPU, int8). Das Audio verlässt den Rechner nicht.

Verglichen wird mit dem Wort **oder** dem Beispielsatz der Karte, in drei
Stufen:

- `Tam!` – exakt, inklusive `ı/i`, `ş/s`, `ğ/g` …
- `Anlaşıldı` – ohne Diakritika gleich oder ein Tippfehler (ab 5 Buchstaben)
- `Tekrar dene` – sonst, mit dem, was gehört wurde

Ein verstandener Versuch zählt wie ein Tap auf `Biliyorum` – aber nur, wenn
die Karte noch offen und frisch ist (24 Stunden, wie bei den Buttons). Ein
unklarer Versuch oder ein STT-Fehler ändert den Lernplan **nie**; die Buttons
bleiben. Auch nach einem Tap gibt es auf eine Sprachnachricht noch Feedback,
ohne den Plan ein zweites Mal zu verschieben. `/stats` zeigt
`🎤 Verstanden: x/y`, `python -m turkmek.cli status` ebenso.

Das ist ein Verständlichkeits-Test, kein Phonem-Scoring: Wer deutlich genug
spricht, dass ein Türke es versteht, besteht. Einzelwörter sind für ASR der
schwerste Fall; der Beispielsatz ist zuverlässiger. `TURKMEK_STT=false`
schaltet die Auswertung ab, `TURKMEK_STT_MODEL` wählt ein anderes
Whisper-Modell (z. B. `medium` für mehr Genauigkeit, größerer Download).

## Hör-Nudge „Was war das?“

Am Abend – im letzten konfigurierten Slot, standardmäßig 20:00 – kommt statt
der dritten Vokabelkarte eine Hör-Nudge: eine kurze Sprachnachricht mit nur
dem gesprochenen Wort und drei türkischen Antwortmöglichkeiten. Die
Distraktoren stammen möglichst aus derselben Wortart. Die Clips liegen in
`assets/audio/was/` und werden lokal mit derselben Piper-Stimme erzeugt.

Nach der Antwort ersetzt die Nachricht die Frage: Bei richtig und falsch
steht das richtige Wort samt deutscher Übersetzung dabei (`kapı — die Tür`).
Die Frage selbst verrät die Lösung nicht.

Das Hör-Training hat ein eigenes Tempo, unabhängig vom Lernplan der Karten:
Zwei richtige Antworten **in Folge** nehmen ein Wort dauerhaft aus der
Auswahl, eine falsche setzt den Zähler zurück. Karten-Reviews und `/stats`
bleiben davon unberührt. Gibt es kein aktives Hör-Wort mehr oder fehlt der
Clip, fällt der Abend-Slot auf eine normale Karte zurück.

`/was` schickt sofort eine Hör-Nudge – wie `/bit` auch während einer Pause,
ohne den Abend-Slot zu verbrauchen und ohne heute schon Gehörtes zu
wiederholen.

## Wie der Bot entscheidet

Reihenfolge pro Slot: fällige Wiederholung → neues Wort (höchstens zwei pro
Tag) → irgendetwas, das lange nicht dran war. Ein Slot bleibt dadurch nie leer.
Der letzte Slot des Tages ist der Hör-Nudge vorbehalten (siehe oben).

Ein Slot wird genau einmal bedient. Das erzwingt die Datenbank über
`UNIQUE(slot, local_date)`, damit ein doppelt laufender Tick nicht zweimal
anpingt. Verpasste Slots werden nicht nachgeholt – eine Nudge, die drei Stunden
zu spät kommt, ist keine Nudge mehr.

Die Wiederholung ist **tagesgranular** (1 → 3 → ×2,5 → …), nicht wie Anki mit
Minutenstufen: bei drei Nudges am Tag wäre „in 10 Minuten nochmal“ schlicht
nicht zustellbar.

Zwei richtige Antworten **in Folge** beenden die Wiederholung: Das Wort gilt
als gelernt, wird mit `retired_at` in der Tabelle `reviews` markiert und kommt
danach nie wieder – auch nicht über den Fallback. Eine falsche Antwort setzt
den Zähler zurück. `python -m turkmek.cli reset <id>` holt ein Wort bei Bedarf
zurück in den Umlauf.

## Grammatik-Bits

Einmal am Tag, nach der zweiten Karte, kommt ein Bit: eine kleine Papier-Kachel
mit gezeichnetem Motiv, eine Regel in zwei, drei Zeilen und eine Quizfrage mit
zwei bis vier Antworten. Das Niveau ist A2/B1 – bewusst über der A1-Wortliste,
aber ohne Expertenkram wie `-mış` oder Passivkonstruktionen.

```
Belirtme · Akkusativ
Nesneye -ı/-i/-u/-ü gelir: kapı → kapıyı.

Kapıyı açıyorum.
Ich öffne die Tür.

Doğru biçim hangisi? · Welche Form stimmt?
[ kapıyı ]  [ kapıya ]  [ kapıda ]
[ ✅ Anladım · nicht mehr zeigen ]
```

Das Bit hat ein eigenes, tagesgranulares SRS. Eine richtige Quizantwort heißt
aber nicht automatisch „verstanden“: Nur `Anladım · nicht mehr zeigen` nimmt
das Bit dauerhaft aus der Auswahl. Der Tap wirkt auch nach dem Quiz und auch
bei einer älteren Nachricht. Ist alles abgeschaltet, kommt einfach kein Bit
mehr.

Fehlt eine Karte im Slot, kommt das Bit trotzdem; umgekehrt blockiert ein
Bit-Fehler nie die Karte. Pause und Wochenende gelten für beides.

`/bit` schickt sofort ein weiteres Bit – wie `/next` auch während einer Pause.
Es verbraucht keinen Tages-Slot (das reguläre Bit kommt später trotzdem),
überspringt, was heute schon gezeigt wurde, und kann ganz normal beantwortet
oder mit `Anladım` abgeschaltet werden.

## Zweisprachigkeit

Türkisch führt, Deutsch steht dahinter:

```
[ ✅ Biliyorum · Gewusst ]  [ 🔁 Tekrar · Nochmal ]
```

Nach dem Tap: `Doğru!` oder `Yarın tekrar · morgen nochmal`. Die Bedienvokabeln
wiederholen sich täglich – `biliyorum`, `tekrar`, `doğru`, `yarın` sitzen nach
zwei Wochen von selbst.

Eine Karte nimmt genau eine Antwort an. Ein zweiter Tap wird verworfen
(„Zaten cevaplandı · schon beantwortet“), die Buttons verschwinden nach dem
ersten Tap. Karten, die länger als 24 Stunden unbeantwortet liegen, gelten als
zu alt (`MAX_ANSWER_AGE` in `turkmek/store.py`) – ein später Tap verschiebt den
Plan also nicht rückwirkend.

## Wie eine Karte entsteht

```
content/words.yaml     Vokabel + Beispielsatz
turkmek/icons.py       Zeichenrezept (Python, geometrische Primitive)
turkmek/gags.py        welcher Katzen-Auftritt zu welchem Wort gehört
      │
      ├─ jitter_shapes   jede Form leicht verschieben/drehen, Seed = Wort-ID
      ├─ fit_shapes      auf 64×64 einpassen, damit alle Motive gleich wirken
      ├─ mascot.cat      die Katze in Szene setzen (Pose, Accessoire, Requisite)
      ├─ wobble_shapes   Kanten verbiegen, Linien überschießen lassen
      ├─ misregister     Füllungen leicht neben die Kontur setzen
      │
      ├─► assets/icons/svg/<id>.svg    Vektorquelle
      ├─► assets/icons/png/<id>.png    512 px, transparent
      └─► assets/cards/<id>.jpg        900 px, Papier + Körnung + Rahmen
```

Alle Koordinaten laufen von 0 bis 100, y zeigt nach unten, gezeichnet wird von
hinten nach vorn. Es gibt nur zwei Primitive – geschlossenes Polygon und offene
Linie –, deshalb sind SVG-Export und Rasterizer knapp und identisch.

**Warum gezeichnet und nicht generiert:** Ein Bildmodell liefert für 500 Wörter
500 verschiedene Strichstärken und Perspektiven. Hier kommt der Stil aus dem
Code: eine Palette, eine Kontur, eine Geometrie.

**Warum die Bilder absichtlich schief sind:** Eine perfekte Vektorgrafik ist
hübsch, aber austauschbar. Damit das Wort hängen bleibt, darf das Bild ruhig
etwas falsch aussehen: `jitter_shapes` verschiebt ganze Formen,
`wobble_shapes` verbiegt jede Kante wie eine zittrige Hand, `misregister_shapes`
setzt Füllungen neben die Kontur, und der Kartenrahmen ist von Hand gezogen.
Der Witz ist der Anker – alles bleibt geseedet (Seed = Wort-ID) und damit bei
jedem Build identisch.

## Die Katze

Dieselbe beige Katze taucht auf fast jeder Karte auf, aber nie einfach nur
daneben: `gags.py` gibt jedem Wort einen eigenen Auftritt. Sie liegt auf dem
Bett, hängt am Baum, reitet auf dem Pferd, guckt aus dem Busfenster, hält den
Fisch oder schläft auf der Schnecke. Die Position wird relativ zur
Bounding-Box des Icons aufgelöst, nicht in festen Koordinaten:

| Anker | Bedeutung |
|---|---|
| `beside_left` / `beside_right` | steht neben dem Motiv |
| `on_top` | sitzt oder liegt auf der Oberkante (Tisch, Buch, Dach) |
| `inside` | Kopf in einer Öffnung (Fenster, Tür, Fahrzeug) |
| `behind_left` / `behind_right` | lugt hervor, teilweise verdeckt |
| `under` | darunter |
| `edge` | nur Kopf und Pfoten am Bildrand |

Dazu kommen Pose (`sit`, `lie`, `hang`, `ride`, `walk`, `run`, `sniff`,
`peek`, `sleep`, `point`, `hold`, `wave`, `push`, `reach`), Blickrichtung,
Größe, Schicht (vor/hinter dem Motiv) und optional ein Accessoire, eine
Requisite oder ein Effekt.

Zehn Karten bleiben bewusst katzenfrei: `gunes`, `ay`, `yildiz`, `yagmur`,
`kar`, `bulut`, `su`, `tuz`, `seker`, `beyaz`. Dort liegt nur ein
Pfotenabdruck – die Abwesenheit ist selbst ein kleiner Gag.

**Warum die Karte keinen Text trägt:** Die Vokabel steht in der Bildunterschrift.
So bleibt sie kopierbar, durchsuchbar und im gesperrten Bildschirm trotzdem
sichtbar.

## Rendern

```bash
python -m turkmek.render              # alles, was fehlt oder veraltet ist
python -m turkmek.render --all        # alles neu
python -m turkmek.render --only kapi  # nur ein Wort
python -m turkmek.render --bits       # nur die Grammatik-Bit-Icons
python -m turkmek.render --sheet      # Kontaktabzug nach assets/sheet.png
python -m turkmek.render --jitter 0.03  # unordentlicher zeichnen
```

Gerendert wird nur, was sich geändert hat (Hash-Manifest in
`assets/.manifest.json`).

## Ein Wort hinzufügen

1. Eintrag in `content/words.yaml` (ASCII-`id`, `tr`, `de`, `pos`, Beispielsatz).
   `pos` ist eine von `noun`, `verb`, `adj`, `color`, `phrase`.
2. Funktion in `turkmek/icons.py` schreiben und in `ICONS` eintragen.
3. Auftritt in `turkmek/gags.py` unter `SCENES` eintragen (Pose, Anker,
   Accessoire, Requisite, Effekt) – oder bewusst in `NO_CAT` aufnehmen.
4. `python -m turkmek.render --only <id> && python -m turkmek.render --sheet`

Die Prüfung in `turkmek/content.py` meckert, wenn ein Wort kein Icon hat, ein
Icon kein Wort, oder eine `id` doppelt bzw. nicht ASCII ist. Die Tests prüfen
zusätzlich, dass jede Karte auf die 100×100-Fläche passt, dass jedes Wort
entweder eine Szene oder einen bewussten Katzenverzicht hat, und dass in
`gags.py` nur bekannte Posen, Accessoires und Requisiten referenziert werden.

## Ein Grammatik-Bit hinzufügen

1. Eintrag in `content/grammar.yaml`: `id`, `icon`, `title`, `text`, `example`,
   `question`, `options`, `answer`. Die Erklärung bleibt kurz; der Loader
   begrenzt die komplette Caption auf `MAX_CAPTION` Zeichen.
2. Falls das Motiv neu ist: Funktion in `turkmek/bit_icons.py` schreiben und in
   `BIT_ICONS` eintragen. Mehrere Bits dürfen dasselbe Motiv verwenden.
3. `python -m turkmek.render --bits`

Die Prüfung in `turkmek/grammar.py` meckert bei fehlenden Feldern, unbekannten
Icons, doppelten Antworten, ungültigem Antwortindex oder zu langer Caption.

## Struktur

```
content/words.yaml      A1-Wortliste (98 Wörter, fünf Wortarten)
content/grammar.yaml    Grammatik-Bits (A2/B1)
turkmek/geometry.py     Punkte für Kreis, Rechteck, Stern, Bézier, Mondsichel
turkmek/scene.py        Formen, Jitter, Wobble, Füllungsversatz, Einpassen
turkmek/svg.py          Szene → SVG
turkmek/raster.py       Szene → PNG (Pillow, 4× Supersampling)
turkmek/card.py         Papierkarte mit Körnung, schiefem Rahmen, Gebrauchsspuren
turkmek/icons.py        die 98 Zeichenrezepte
turkmek/bit_icons.py    die zwölf kleinen Grammatik-Motive
turkmek/mascot.py       die Katze in vielen Posen plus Accessoires und Requisiten
turkmek/gags.py         Wort → Katzen-Auftritt (Anker, Pose, Requisit)
turkmek/content.py      Laden und Prüfen der Wortliste
turkmek/grammar.py      Laden, Quiz, Callback und Caption der Bits
turkmek/render.py       Render-CLI
turkmek/audio.py        Sprachnachrichten erzeugen (Piper → OGG/Opus)
turkmek/speech.py       Lokale Spracherkennung (faster-whisper) und Vergleich
turkmek/config.py       .env, Zeitzone, Slots, Pfade
turkmek/store.py        SQLite: Reviews, Sendungen, Antworten, Bit-Zustand
turkmek/srs.py          Spaced Repetition
turkmek/planner.py      Karten- und Bit-Auswahl
turkmek/cards.py        Caption und Inline-Buttons
turkmek/hearing.py      Hör-Nudge: Optionen, Buttons, Feedback
turkmek/telegram.py     API-Client (Long Polling)
turkmek/bot.py          Polling, Scheduler, Kommandos
turkmek/send.py         Einzelversand pro Aufruf (soft)
turkmek/cli.py          Zustand von der Kommandozeile
assets/                 generierte Icons, Karten, Bit-Kacheln und Audios (eingecheckt)
data/                   SQLite und Log (nicht eingecheckt)
```

Icons und Karten liegen im Repo, weil sie Teil des Inhalts sind. Eine Karte ist
~75 KB, eine Bit-Kachel ~15 KB.

## Tests

```bash
pytest
```

Abgedeckt: SRS-Intervalle, Kartenauswahl, Idempotenz des Versands (der Tick darf
nie zweimal dieselbe Karte oder dasselbe Bit schicken), Caption- und
Button-Format, Wortliste und Icons, Grammatik-Bits samt Quiz und
„nicht mehr zeigen“, Determinismus von Jitter und Wobble, ob jede Karte und
jedes Bit-Icon auf die Zeichenfläche passt, ob jedes Wort entweder eine Szene
oder einen bewussten Katzenverzicht hat, ob `gags.py` nur bekannte Posen,
Accessoires und Requisiten referenziert, den Audio-Generator samt
Manifest-Logik (Piper/ffmpeg gemockt), die türkische Normalisierung und den
Vergleich von Sprachantworten, den kompletten Voice-Flow mit gemocktem
Transkriberer (zählen, Diakritika-Hinweis, falsch, doppelt, zu alt,
STT-Fehler) sowie die Hör-Nudge (Abend-Slot, `/was`, Distraktoren,
2-in-Folge-Regel, eigener Zustand, Fallback auf die Karte).

## Nächste Schritte

- Multiple Choice statt Selbstbewertung – dafür braucht `words.yaml` ein
  `topic`-Feld, damit die Distraktoren aus derselben Kategorie kommen.
- Mehr Wörter: Familie (`anne`, `baba`, `çocuk`), Körper (`göz`, `el`, `ayak`)
  und Zahlen. Für Pronomen und Konjunktionen braucht es neue Symbolideen.
- Mehrere Karten pro Nudge, sobald die Wortliste über ~200 wächst.
