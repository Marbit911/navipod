# navipod

Synchronisiert die Navidrome-Musikbibliothek (navidrome.example.com) auf den Rockbox-iPod,
dazu optional Hörbücher aus Audiobookshelf und Podcasts aus Pocket Casts.
Die Metadaten kommen aus Navidrome und werden beim Sync in die Dateien auf dem iPod geschrieben.

- `navipod.py`: das Skript
- `config.json`: Navidrome-Adresse und -Anmeldung, Pfad zum lokalen Musik-Spiegel, ggf. ABS- und Pocket-Casts-Zugang (vertraulich, nicht weitergeben)
- `/.navipod.json` auf dem iPod: welche Datei vom Skript stammt (Musik, Bücher, Podcasts), der Pocket-Casts-Token und der Lesestand der Rockbox-Logs

## Navidrome einrichten

In `config.json`:

```
"server_url": "https://navidrome.example.com",
"user": "<Benutzer>", "password": "<Passwort>",
"local_roots": {"/music/Music": ["/home/<Benutzer>/Music", "P:\\…\\Music"]}
```

- `library` ist optional: Name oder ID einer Navidrome-Bibliothek. Ohne Angabe kommen alle.
- Playlists und Smart-Playlists (`.nsp`) kommen beide aus Navidrome. Navidrome wertet Smart-Playlists selbst aus.
- Der Benutzer braucht in Navidrome die Download-Berechtigung (Standard).
- **Lokaler Spiegel:** Navidrome meldet über die API normalerweise erfundene Pfade. Damit `local_roots` greift, nach dem ersten Lauf in Navidrome unter *Player* beim Player `navipod` „Echten Pfad melden“ einschalten. Der Schlüssel in `local_roots` ist der Musikordner, wie Navidrome ihn sieht (hier `/music/Music`). Ohne lädt das Skript alles von Navidrome, das geht auch, nur langsamer.
- Cover werden immer als JPEG eingebettet (Rockbox liest kein PNG), dafür braucht es Pillow.

### Umstieg von plex2ipod

Beim ersten Lauf wird `/.plex2ipod.json` (bzw. `/.plex2pod.json`) auf dem iPod in `/.navipod.json` umbenannt. Titel, die schon am selben Pfad liegen, werden der Navidrome-ID zugeordnet und nicht neu kopiert. Ihre Tags bleiben die aus Plex, bis sich in Navidrome etwas ändert. Wer sie sofort angleichen will: einmal `--retag` (kopiert dann aber jede Datei neu). Titel ohne Gegenstück in Navidrome bleiben liegen, bis du einmal mit `--delete` syncst. Was schon an Plex gemeldet war, wird nicht nochmal an Navidrome gemeldet.

## Benutzung (Terminal in diesem Ordner)

```
./navipod.py -n              # Probelauf, zeigt nur an
./navipod.py                 # alles syncen (Musik, Hörbücher, Podcasts)
./navipod.py -p "Fav"        # nur bestimmte Navidrome-Playlists (mehrfach möglich)
./navipod.py --delete        # Titel löschen, die nicht mehr in Navidrome sind
./navipod.py --prune         # Musik unter /Music löschen, die nicht vom Skript stammt
./navipod.py --retag         # Tags aller Titel neu schreiben
./navipod.py --only books    # nur Hörbücher (bzw. --only music, --only podcasts)
```

Hörbücher und Podcasts laufen nur, wenn ihr Abschnitt in `config.json` steht.

## Gehörtes zurückmelden (Scrobbeln an Navidrome und Last.fm)

Rockbox schreibt jede Wiedergabe nach `/.rockbox/playback.log` (in den Wiedergabe-Einstellungen das Wiedergabeprotokoll einschalten; in `/.rockbox/config.cfg` steht dann `play log: on`).
Bei jedem Musik-Sync liest das Skript die neuen Zeilen und meldet jeden gehörten Titel weiter.
Das Last.fm-Plugin von Rockbox und sein `/.scrobbler.log` braucht es dafür nicht (seit Rockbox 4.0 schreibt das Plugin nur noch auf Knopfdruck).

**Rockwheel** schreibt kein `playback.log`, sondern bei eingeschaltetem Last.fm-Log jede Wiedergabe direkt ins `/.scrobbler.log`. Das Skript liest beide Logs; steht eine Wiedergabe in beiden, zählt sie nur einmal.

- Gemeldet wird, was mindestens zur Hälfte gespielt wurde und länger als 30 Sekunden ist. Übersprungene Titel zählen nicht. Im `.scrobbler.log` entscheidet die Wertung (`L` gehört, `S` übersprungen).
- Zugeordnet wird über den Dateipfad: das Skript weiß, welche Datei zu welchem Navidrome-Titel gehört. Das `.scrobbler.log` hat keine Pfade, dort über Künstler, Album und Titel.
- Podcasts und Hörbücher stehen auch im Log und werden ignoriert. Gehörte Dateien, die nicht mehr auf dem iPod liegen oder nicht aus Navidrome stammen, werden einmal aufgelistet und nicht gemeldet.
- Was schon gemeldet wurde, steht im State, getrennt für Navidrome und Last.fm. So wird nichts doppelt gemeldet, auch wenn du im Plugin doch einmal exportierst. Die Logs selbst bleiben unverändert.
- Im Probelauf (`-n`) wird nur angezeigt, was gemeldet würde.
- Ganz abschalten: `"scrobble": false` in `config.json`.

**Navidrome:** Der Wiedergabezähler steigt, „zuletzt gespielt“ ist die Hörzeit aus dem Log.
Ist in Navidrome Last.fm (oder ListenBrainz) verbunden, reicht Navidrome die Wiedergaben selbst weiter.
Dann den `lastfm`-Abschnitt in `config.json` weglassen, sonst kommt jeder Titel doppelt bei Last.fm an.

**Last.fm:** Das Skript sendet die Titel selbst, mit der Hörzeit aus dem Log. In `config.json`:

```
"lastfm": {"api_key": "<API key>", "api_secret": "<Shared secret>"}
```

Beides steht unter https://www.last.fm/api/accounts. Danach einmalig mit angeschlossenem iPod:

```
./navipod.py --lastfm-login    # Adresse im Browser öffnen, Zugriff erlauben, Enter
```

- Der Sitzungsschlüssel liegt danach in `/.navipod.json` auf dem iPod und gilt damit auch unter Windows.
- Die Hörzeit ist die Uhrzeit der iPod-Uhr. Liegt sie in der Zukunft oder mehr als knapp zwei Wochen zurück (z. B. Uhr nicht gestellt), nimmt Last.fm sie nicht an. Solche Titel werden direkt vor dem Sync-Zeitpunkt eingereiht.
- Ohne Anmeldung wartet das Log einfach. Nach `--lastfm-login` wird beim nächsten Sync alles nachgereicht.

## Hörbücher aus Audiobookshelf

Alle Bücher der ABS-Sammlung „iPod“ landen unter `/Audiobooks/<Autor>/<Titel>/`.
In `config.json`:

```
"audiobookshelf": {"server_url": "https://abs.example.com", "token": "<API-Key>", "collection": "iPod"}
```

`collection` ist optional (Standard „iPod“). API-Key: Audiobookshelf → Einstellungen → API-Keys.

So funktioniert der Sync:

- Die Audiodateien werden unverändert kopiert (Originalnamen, keine neuen Tags), in der Reihenfolge aus ABS. In ABS ausgeschlossene Dateien werden übersprungen.
- Eine Datei wird nur kopiert, wenn sie fehlt oder ihre Größe nicht stimmt. Ein abgebrochener Sync macht also beim nächsten Mal einfach weiter.
- Das Buchcover liegt als `cover.jpg` im Buchordner, damit Rockbox es anzeigt.
- Ein Buch aus der Sammlung nehmen → beim nächsten Sync wird es vom iPod gelöscht, leere Autorenordner auch. Gelöscht wird nur, was laut `/.navipod.json` vom Skript stammt.
- Ändern sich Autor oder Titel in ABS, wandert das Buch in den neuen Ordner, und der alte wird aufgeräumt.
- Fehlt die Sammlung, werden die Hörbücher übersprungen. Reicht der Platz nicht, auch, und das zählt dann als Fehler.

Rockbox: Einstellungen → Wiedergabe → Automatisch fortsetzen → Benutzerdefiniert: `/Audiobooks/`.

### Gehörtes an Audiobookshelf zurückmelden

Vor dem Kopieren liest das Skript die Datenbank von RockWheel (`/.rockbox/database_idx.tcd`). Dort steht
pro Datei, wie lange sie insgesamt gehört wurde, wann zuletzt und an welcher Stelle sie fortgesetzt wird.
Daraus wird pro Buch und Tag eine Hörsitzung an ABS geschickt, wie es die Handy-App nach Offline-Hören tut:

- Die Hörzeit zählt in der ABS-Statistik (gesamt, pro Tag, pro Buch).
- Der Fortschritt im Buch wird übernommen, aber nur, wenn er neuer ist als der in ABS. Wer zwischendurch am
  Handy weitergehört hat, wird nicht zurückgesetzt. Am Ende des Buchs markiert ABS es nach seinen
  Bibliothekseinstellungen als fertig.
- Gemeldet wird nur, was seit dem letzten Sync dazugekommen ist (Stand im State). Beim ersten Mal kommt
  alles, was RockWheel bisher gezählt hat.
- RockWheel trägt Hörzeit und Datum erst ein, wenn ein Kapitel zu Ende gehört ist. Für das angefangene
  Kapitel zählt die Position; als Datum gilt dann, wann RockWheel die Datenbank zuletzt geschrieben hat.
- Im Probelauf (`-n`) wird nur angezeigt, was gemeldet würde. Abschalten: `"progress": false` im
  `audiobookshelf`-Abschnitt.
- Das Format der RockWheel-Datenbank ist nicht dokumentiert (ausgelesen für RockWheel 2.2.1). Erkennt das
  Skript es nicht, meldet es nichts und sagt das.

## Podcasts aus Pocket Casts

Alle Episoden aus „Up Next“ (oder alternativ den markierten Episoden) landen als
Originaldatei unter `/Podcasts/<Podcast>/<JJJJ-MM-TT> – <Episodentitel>.<ext>`.
In `config.json`:

```
"pocketcasts": {"email": "<E-Mail>", "password": "<Passwort>", "source": "up_next", "mark_played": true}
```

`source` ist optional: `up_next` (Standard) oder `starred`. `mark_played` und `progress` sind optional, siehe unten.

So funktioniert der Sync:

- Die Datei kommt direkt vom Podcast-Anbieter. Getaggt wird so: Titel = Episodentitel, Künstler/Album = Podcastname, Datum, Genre „Podcast“, dazu das Podcast-Cover (auch als `cover.jpg` im Ordner).
- Eine Episode, die nicht mehr in der Quelle ist (gehört oder entfernt), wird beim nächsten Sync vom iPod gelöscht. Auch hier nur, was vom Skript stammt.
- Pocket Casts hat keine offizielle API. Das Skript nutzt die inoffizielle Web-Player-API, die sich jederzeit ändern kann.
- Nach dem ersten Login wird der Token in `/.navipod.json` auf dem iPod gespeichert und erst neu geholt, wenn er abläuft.

### Gehörtes an Pocket Casts zurückmelden

Das Skript liest die Datenbank von RockWheel (siehe Hörbücher) und, falls vorhanden, Rockbox' `/.rockbox/playback.log`.

- **Fertig gehört** (`"mark_played": true`): Episoden, die zu Ende gehört wurden (im `playback.log`: mindestens
  90 %), werden in Pocket Casts als gespielt markiert und (bei `up_next`) aus Up Next entfernt. Im selben
  Lauf verschwinden sie dann auch vom iPod. Bei `starred` bleibt der Stern gesetzt, die Episode bleibt also
  auf dem iPod, bis du den Stern entfernst.
- **Angefangen** (Standard an, abschalten mit `"progress": false`): Die Position wird an Pocket Casts
  gemeldet, damit die App dort weitermacht. Nur vorwärts: Steht die Episode in Pocket Casts schon weiter
  oder ist sie dort gespielt, bleibt es dabei. Unter 30 Sekunden zählt nicht.
- Was schon gemeldet wurde, steht im State, so wird nichts doppelt verarbeitet.
- Pocket Casts' Hörstatistik lässt sich über die API nicht füllen.

## Im Auto (Dock-Anschluss, z. B. Audi MMI)

Über den Dock-Anschluss fragt das Autoradio RockWheel nach Interpreten, Alben, Hörbüchern und Podcasts.
RockWheel beantwortet davon nur die Playlists richtig (wie Rockbox, `apps/iap/iap-lingo4.c`): Interpreten und
Alben zeigen nur die laufende Wiedergabeliste, Hörbücher und Podcasts sind leer. Darum legt das Skript zusätzlich an:

- pro Hörbuch eine Playlist `Hörbuch - <Titel>` mit allen Dateien in der Reihenfolge aus ABS
- eine Playlist `Podcasts` mit allen Episoden auf dem iPod, in der Reihenfolge von Up Next

Fällt ein Buch aus der Sammlung, verschwindet seine Playlist beim nächsten Sync. Gelöscht werden nur
Playlists, die das Skript selbst geschrieben hat (stehen im State).

## Windows: automatisch beim Andocken

`ipod_watch.py` läuft unsichtbar im Hintergrund. Sobald der iPod (z. B. im Dock) als Laufwerk
erscheint, startet er einmal den kompletten Sync (Musik, Hörbücher, Podcasts). Danach wirfst du den iPod
von Hand aus. Mit `AUTO_EJECT = True` in `ipod_watch.py` wirft der Wächter ihn selbst aus; dann verlässt
Rockbox den USB-Modus, und der iPod lädt nur noch und ist spielbereit.

Einrichten (einmalig, Eingabeaufforderung im Projektordner):

```
git clone https://github.com/Marbit911/plex2ipod.git
cd plex2ipod
py -m pip install requests mutagen pillow
(config.json vom Linux-Rechner hierher kopieren)
py navipod.py -n               # Probelauf mit angedocktem iPod
py ipod_watch.py --install     # Autostart einrichten und Wächter starten
```

- `--install` legt `navipod-watch.pyw` in den Autostart-Ordner (`shell:startup`) und entfernt ein altes `plex2ipod-watch.pyw` bzw. `plex2pod-watch.pyw`. Ab dann startet der Wächter bei jeder Anmeldung. Mit `py ipod_watch.py --uninstall` wird das wieder entfernt.
- Logs liegen in `logs\`: `watch.log` (erkannt, fertig, ausgeworfen) und pro Sync eine `sync-<Datum>.log` (die letzten 20).
- Beim Sync erscheint eine Benachrichtigung und ein Fenster, das den Fortschritt live zeigt. Nach dem Sync schließt Enter das Fenster. Wer kein Fenster will, setzt `SHOW_TERMINAL = False` in `ipod_watch.py`.
- Gesynct wird einmal pro Andocken. Taucht der iPod innerhalb von 10 Minuten nach einem Sync wieder auf, wird das übersprungen.
- Ist `AUTO_EJECT` an und lässt sich der iPod nicht auswerfen (z. B. weil ein Explorer-Fenster darauf offen ist), steht das in `watch.log`. Dann einfach von Hand auswerfen.
- Musik kommt unter Windows von einem lokalen Laufwerk: In `local_roots` stehen dafür beide Pfade, gilt der erste, der existiert. Ohne lokalen Spiegel lädt das Skript die Musik von Navidrome, das geht auch, nur langsamer.
- Der State liegt auf dem iPod, Linux und Windows können sich also abwechseln.

## Linux (Ubuntu): automatisch beim Andocken

Derselbe Wächter läuft unter Linux als systemd-Benutzerdienst. Sobald der Desktop den iPod einhängt,
startet einmal der komplette Sync. Mit `AUTO_EJECT = True` wird der iPod danach ausgehängt und abgeschaltet.

```
./ipod_watch.py --install      # Dienst einrichten und starten (ab dann bei jeder Anmeldung)
./ipod_watch.py --uninstall    # Dienst stoppen und entfernen
systemctl --user status navipod-watch.service
```

- Logs, Benachrichtigungen, einmal pro Andocken und die 10-Minuten-Sperre funktionieren wie unter Windows.
- Der iPod lässt sich nur auswerfen, wenn nichts mehr darauf zugreift. Ein offenes Fenster der Dateiverwaltung oder ein Terminal im iPod-Ordner blockiert das. Dann steht es in `watch.log`, und du wirfst ihn von Hand aus.
- `--install` entfernt einen alten `plex2ipod-watch.service` bzw. `plex2pod-watch.service`.
- Nach Änderungen an `ipod_watch.py`: `systemctl --user restart navipod-watch.service`.

## Danach

Auf dem iPod: Einstellungen → Allgemein → Datenbank → Jetzt aktualisieren.

Voraussetzung: Python 3 mit `requests`, `mutagen` und `pillow`.
