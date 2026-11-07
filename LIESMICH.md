# plex2ipod

Synchronisiert die Plex-Musikbibliothek (plex.example.com) auf den Rockbox-iPod.
Metadaten werden nur in Plex gepflegt und beim Sync in die Dateien auf dem iPod geschrieben.

- `plex2ipod.py`: das Skript
- `config.json`: Plex-Adresse, Token, Pfad zum lokalen Musik-Spiegel (vertraulich, nicht weitergeben)

## Benutzung (Terminal in diesem Ordner)

```
./plex2ipod.py -n              # Probelauf, zeigt nur an
./plex2ipod.py                 # alles syncen
./plex2ipod.py -p "Fav"        # nur bestimmte Plex-Playlists (mehrfach möglich)
./plex2ipod.py --delete        # Titel löschen, die nicht mehr in Plex sind
./plex2ipod.py --prune         # Musik unter /Music löschen, die nicht vom Skript stammt
./plex2ipod.py --retag         # Tags aller Titel neu schreiben
./plex2ipod.py --only books    # nur Hörbücher (bzw. --only music)
```

## Hörbücher aus Audiobookshelf

Alle Bücher der ABS-Sammlung „iPod“ landen unter `/Audiobooks/<Autor>/<Titel>/`.
Ein Buch aus der Sammlung nehmen → beim nächsten Sync wird es vom iPod gelöscht.
In `config.json`:

```
"audiobookshelf": {"server_url": "https://abs.example.com", "token": "<API-Key>", "collection": "iPod"}
```

API-Key: Audiobookshelf → Einstellungen → API-Keys.
Rockbox: Einstellungen → Wiedergabe → Automatisch fortsetzen → Benutzerdefiniert: `/Audiobooks/`.

Danach auf dem iPod: Einstellungen → Allgemein → Datenbank → Jetzt aktualisieren.

Voraussetzung: Python 3 mit `requests` und `mutagen`.
