# plex2ipod

Synchronisiert die Plex-Musikbibliothek (plex.example.com) auf den Rockbox-iPod,
dazu optional Hörbücher aus Audiobookshelf und Podcasts aus Pocket Casts.
Metadaten werden nur in Plex gepflegt und beim Sync in die Dateien auf dem iPod geschrieben.

- `plex2ipod.py`: das Skript
- `config.json`: Plex-Adresse, Token, Pfad zum lokalen Musik-Spiegel, ggf. ABS- und Pocket-Casts-Zugang (vertraulich, nicht weitergeben)
- `/.plex2ipod.json` auf dem iPod: welche Datei vom Skript stammt (Musik, Bücher, Podcasts), der Pocket-Casts-Token und der Lesestand der Rockbox-Logs

## Benutzung (Terminal in diesem Ordner)

```
./plex2ipod.py -n              # Probelauf, zeigt nur an
./plex2ipod.py                 # alles syncen (Musik, Hörbücher, Podcasts)
./plex2ipod.py -p "Fav"        # nur bestimmte Plex-Playlists (mehrfach möglich)
./plex2ipod.py --delete        # Titel löschen, die nicht mehr in Plex sind
./plex2ipod.py --prune         # Musik unter /Music löschen, die nicht vom Skript stammt
./plex2ipod.py --retag         # Tags aller Titel neu schreiben
./plex2ipod.py --only books    # nur Hörbücher (bzw. --only music, --only podcasts)
```

Hörbücher und Podcasts laufen nur, wenn ihr Abschnitt in `config.json` steht.

## Gehörtes zurückmelden (Scrobbeln an Plex und Last.fm)

Rockbox schreibt jede Wiedergabe nach `/.rockbox/playback.log` (in den Wiedergabe-Einstellungen das Wiedergabeprotokoll einschalten; in `/.rockbox/config.cfg` steht dann `play log: on`).
Bei jedem Musik-Sync liest das Skript die neuen Zeilen und meldet jeden gehörten Titel weiter.
Das Last.fm-Plugin von Rockbox und sein `/.scrobbler.log` braucht es dafür nicht (seit Rockbox 4.0 schreibt das Plugin nur noch auf Knopfdruck).

**Rockwheel** schreibt kein `playback.log`, sondern bei eingeschaltetem Last.fm-Log jede Wiedergabe direkt ins `/.scrobbler.log`. Das Skript liest beide Logs; steht eine Wiedergabe in beiden, zählt sie nur einmal.

- Gemeldet wird, was mindestens zur Hälfte gespielt wurde und länger als 30 Sekunden ist. Übersprungene Titel zählen nicht. Im `.scrobbler.log` entscheidet die Wertung (`L` gehört, `S` übersprungen).
- Zugeordnet wird über den Dateipfad: das Skript weiß, welche Datei zu welchem Plex-Titel gehört. Das `.scrobbler.log` hat keine Pfade, dort über Künstler, Album und Titel.
- Podcasts und Hörbücher stehen auch im Log und werden ignoriert. Gehörte Dateien, die nicht mehr auf dem iPod liegen oder nicht aus Plex stammen, werden einmal aufgelistet und nicht gemeldet.
- Was schon gemeldet wurde, steht im State, getrennt für Plex und Last.fm. So wird nichts doppelt gemeldet, auch wenn du im Plugin doch einmal exportierst. Die Logs selbst bleiben unverändert.
- Im Probelauf (`-n`) wird nur angezeigt, was gemeldet würde.
- Ganz abschalten: `"scrobble": false` in `config.json`.

**Plex:** Der Wiedergabezähler steigt, „zuletzt gespielt“ wird auf den Sync-Zeitpunkt gesetzt. Im Wiedergabeverlauf
und im Dashboard taucht das nicht auf, und Plex reicht es auch nicht an Last.fm weiter.

**Last.fm:** Das Skript sendet die Titel selbst, mit der Hörzeit aus dem Log. In `config.json`:

```
"lastfm": {"api_key": "<API key>", "api_secret": "<Shared secret>"}
```

Beides steht unter https://www.last.fm/api/accounts. Danach einmalig mit angeschlossenem iPod:

```
./plex2ipod.py --lastfm-login    # Adresse im Browser öffnen, Zugriff erlauben, Enter
```

- Der Sitzungsschlüssel liegt danach in `/.plex2ipod.json` auf dem iPod und gilt damit auch unter Windows.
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
- Ein Buch aus der Sammlung nehmen → beim nächsten Sync wird es vom iPod gelöscht, leere Autorenordner auch. Gelöscht wird nur, was laut `/.plex2ipod.json` vom Skript stammt.
- Ändern sich Autor oder Titel in ABS, wandert das Buch in den neuen Ordner, und der alte wird aufgeräumt.
- Fehlt die Sammlung, werden die Hörbücher übersprungen. Reicht der Platz nicht, auch, und das zählt dann als Fehler.

Rockbox: Einstellungen → Wiedergabe → Automatisch fortsetzen → Benutzerdefiniert: `/Audiobooks/`.

## Podcasts aus Pocket Casts

Alle Episoden aus „Up Next“ (oder alternativ den markierten Episoden) landen als
Originaldatei unter `/Podcasts/<Podcast>/<JJJJ-MM-TT> – <Episodentitel>.<ext>`.
In `config.json`:

```
"pocketcasts": {"email": "<E-Mail>", "password": "<Passwort>", "source": "up_next", "mark_played": true}
```

`source` ist optional: `up_next` (Standard) oder `starred`. `mark_played` ist optional, siehe unten.

So funktioniert der Sync:

- Die Datei kommt direkt vom Podcast-Anbieter. Getaggt wird so: Titel = Episodentitel, Künstler/Album = Podcastname, Datum, Genre „Podcast“, dazu das Podcast-Cover (auch als `cover.jpg` im Ordner).
- Eine Episode, die nicht mehr in der Quelle ist (gehört oder entfernt), wird beim nächsten Sync vom iPod gelöscht. Auch hier nur, was vom Skript stammt.
- Pocket Casts hat keine offizielle API. Das Skript nutzt die inoffizielle Web-Player-API, die sich jederzeit ändern kann.
- Nach dem ersten Login wird der Token in `/.plex2ipod.json` auf dem iPod gespeichert und erst neu geholt, wenn er abläuft.

### Gehörtes an Pocket Casts zurückmelden (`"mark_played": true`)

Das Skript liest `/.rockbox/playback.log` auf dem iPod. Episoden, die dort zu mindestens 90 % gespielt
wurden, werden in Pocket Casts als gespielt markiert und (bei `up_next`) aus Up Next entfernt.
Im selben Lauf verschwinden sie dann auch vom iPod. Wie weit das Log schon gelesen wurde, steht im
State, so wird nichts doppelt verarbeitet. Bei `starred` bleibt der Stern gesetzt, die Episode bleibt also
auf dem iPod, bis du den Stern entfernst.

Dafür muss das Log in Rockbox eingeschaltet sein: Einstellungen → Wiedergabe → Protokollierung (Logging) → An.

## Windows: automatisch beim Andocken

`ipod_watch.py` läuft unsichtbar im Hintergrund. Sobald der iPod (z. B. im Dock) als Laufwerk
erscheint, startet er einmal den kompletten Sync (Musik, Hörbücher, Podcasts) und wirft den iPod danach aus.
So verlässt Rockbox den USB-Modus, und der iPod lädt nur noch und ist spielbereit.

Einrichten (einmalig, Eingabeaufforderung im Projektordner):

```
git clone https://github.com/Marbit911/plex2ipod.git
cd plex2ipod
py -m pip install requests mutagen
(config.json vom Linux-Rechner hierher kopieren)
py plex2ipod.py -n             # Probelauf mit angedocktem iPod
py ipod_watch.py --install     # Autostart einrichten und Wächter starten
```

- `--install` legt `plex2ipod-watch.pyw` in den Autostart-Ordner (`shell:startup`). Ab dann startet der Wächter bei jeder Anmeldung. Mit `py ipod_watch.py --uninstall` wird das wieder entfernt.
- Logs liegen in `logs\`: `watch.log` (erkannt, fertig, ausgeworfen) und pro Sync eine `sync-<Datum>.log` (die letzten 20).
- Gesynct wird einmal pro Andocken. Taucht der iPod innerhalb von 10 Minuten nach einem Sync wieder auf, wird das übersprungen.
- Lässt sich der iPod nicht auswerfen (z. B. weil ein Explorer-Fenster darauf offen ist), steht das in `watch.log`. Dann einfach von Hand auswerfen.
- Musik kommt unter Windows von einem lokalen Laufwerk: In `local_roots` stehen dafür beide Pfade, gilt der erste, der existiert. Ohne lokalen Spiegel lädt das Skript die Musik von Plex, das geht auch, nur langsamer.
- Der State liegt auf dem iPod, Linux und Windows können sich also abwechseln.

## Linux (Ubuntu): automatisch beim Andocken

Derselbe Wächter läuft unter Linux als systemd-Benutzerdienst. Sobald der Desktop den iPod einhängt,
startet einmal der komplette Sync, danach wird der iPod ausgehängt und abgeschaltet.

```
./ipod_watch.py --install      # Dienst einrichten und starten (ab dann bei jeder Anmeldung)
./ipod_watch.py --uninstall    # Dienst stoppen und entfernen
systemctl --user status plex2ipod-watch.service
```

- Logs, Benachrichtigungen, einmal pro Andocken und die 10-Minuten-Sperre funktionieren wie unter Windows.
- Der iPod lässt sich nur auswerfen, wenn nichts mehr darauf zugreift. Ein offenes Fenster der Dateiverwaltung oder ein Terminal im iPod-Ordner blockiert das. Dann steht es in `watch.log`, und du wirfst ihn von Hand aus.
- Nach Änderungen an `ipod_watch.py`: `systemctl --user restart plex2ipod-watch.service`.

## Danach

Auf dem iPod: Einstellungen → Allgemein → Datenbank → Jetzt aktualisieren.

Voraussetzung: Python 3 mit `requests` und `mutagen`.
