#!/usr/bin/env python3
"""navipod: Navidrome-Musikbibliothek auf einen Rockbox-iPod synchronisieren.

Navidrome ist die einzige Quelle der Wahrheit: Dateien kommen vom Navidrome-Server
(oder, falls vorhanden, schneller aus einem lokalen Spiegel desselben Ordners),
und die Metadaten aus Navidrome (Titel, Künstler, Album, Nummer, Jahr, Genre, Cover)
werden beim Sync in die Dateien auf dem iPod geschrieben. Die Quelldateien
werden nie verändert.

Konfiguration: config.json im selben Ordner wie dieses Skript
  {
    "server_url": "https://navidrome.example.com",
    "user": "...", "password": "...",         # Navidrome-Anmeldung
    "library": "Music",                        # optional, Name oder ID der Bibliothek
    "ipod_mount": "/media/marius/IPOD VON MA", # optional, sonst automatisch
    "local_roots": {"/music/Music": ["/home/.../Music", "P:\\..."]},  # optional, Navidrome-Pfad -> lokal
                                               # (ein Pfad oder Liste, der erste vorhandene gilt)
    "audiobookshelf": {                          # optional, Hörbücher
      "server_url": "https://abs.example.com",
      "token": "...",                            # ABS API-Key
      "collection": "iPod",                      # optional, Standard "iPod"
      "progress": true                           # optional, RockWheel-Hörzeit -> ABS (Standard an)
    },
    "pocketcasts": {                             # optional, Podcasts
      "email": "...", "password": "...",
      "source": "up_next",                       # optional, oder "starred"
      "mark_played": true,                       # optional, zu Ende gehört -> gespielt
      "progress": true                           # optional, Position angefangener Episoden (Standard an)
    },
    "scrobble": true,                            # optional, Rockbox-playback.log -> Navidrome (Standard an)
    "lastfm": {"api_key": "...", "api_secret": "..."}  # optional, playback.log -> Last.fm
  }

Status auf dem iPod: /.navipod.json (welche Datei zu welchem Navidrome-Titel gehört).
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import string
import struct
import sys
import tempfile
import time
import unicodedata
import uuid
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import requests
import mutagen
from mutagen.flac import FLAC, Picture
from mutagen.id3 import ID3, APIC, ID3NoHeaderError
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image

CONFIG_PATH = Path(__file__).resolve().parent / "config.json"
STATE_NAME = ".navipod.json"
BACKUP_NAME = ".navipod.bak.json"  # Stand nach dem letzten vollständigen Lauf
LEGACY_STATES = (".plex2pod.json", ".plex2ipod.json")  # frühere Namen, als das Skript aus Plex las
SCROBBLE_LOG = ".scrobbler.log"
MUSIC_DIR = "Music"
PLAYLIST_DIR = "Playlists"
BOOK_DIR = "Audiobooks"
PODCAST_DIR = "Podcasts"
AUDIO_EXT = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".aiff", ".alac", ".wma"}
PREFETCH = 3  # so viele Titel werden lokal vorbereitet, während der iPod schreibt
RETRIES = 3   # so oft wird ein abgebrochener Download erneut versucht
LOCK_PATH = Path(__file__).resolve().parent / "logs" / "sync.lock"
SYNC_BUSY = 75  # Exit-Code, wenn schon ein Sync läuft; ipod_watch.py wirft den iPod dann nicht aus
SYNC_READONLY = 74  # Exit-Code, wenn das Dateisystem des iPods nur lesbar ist; ipod_watch.py wiederholt dann nicht


def fetch(s: requests.Session, url: str, dst: Path, **params):
    """Datei streamen; bei Verbindungsabbruch oder Serverfehler (5xx/429) mit Pause neu versuchen."""
    for attempt in range(RETRIES + 1):
        try:
            with s.get(url, params=params, stream=True, timeout=120) as r:
                r.raise_for_status()
                with open(dst, "wb") as f:
                    for chunk in r.iter_content(1 << 20):
                        f.write(chunk)
            return
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError,
                requests.HTTPError) as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if attempt == RETRIES or (status is not None and status < 500 and status != 429):
                raise
            wait = 2 * 2 ** attempt  # 2, 4, 8 Sekunden
            print(f"   Download abgebrochen, neuer Versuch {attempt + 1}/{RETRIES} in {wait} s …", flush=True)
            time.sleep(wait)


# ── Navidrome ───────────────────────────────────────────────────────────

class Navidrome:
    """Subsonic-API von Navidrome (mit den OpenSubsonic-Feldern, z. B. displayAlbumArtist)."""
    PAGE = 500  # mehr liefern search3 und getAlbumList2 nicht auf einmal

    def __init__(self, url: str, user: str, password: str):
        self.url = url.rstrip("/") + "/rest/"
        self.s = requests.Session()
        salt = secrets.token_hex(8)
        self.auth = {"u": user, "t": hashlib.md5((password + salt).encode("utf-8")).hexdigest(), "s": salt,
                     "v": "1.16.1", "c": "navipod", "f": "json"}

    def get(self, endpoint: str, **params) -> dict:
        r = self.s.get(self.url + endpoint, params={**self.auth, **params}, timeout=60)
        r.raise_for_status()
        data = r.json()["subsonic-response"]
        if data["status"] != "ok":
            err = data.get("error", {})
            raise requests.RequestException(f"Navidrome: {err.get('message')} (Fehler {err.get('code')})")
        return data

    def paged(self, endpoint: str, keys: tuple[str, str], offset: str, **params) -> list[dict]:
        out = []
        while True:
            items = self.get(endpoint, **params, **{offset: len(out)}).get(keys[0], {}).get(keys[1], [])
            out += items
            if len(items) < self.PAGE:
                return out

    def library(self, wanted) -> str | None:
        """ID der Bibliothek (Name oder ID aus der config), ohne Angabe alle."""
        if wanted is None:
            return None
        for f in self.get("getMusicFolders").get("musicFolders", {}).get("musicFolder", []):
            if str(wanted) in (str(f["id"]), f.get("name")):
                return f["id"]
        sys.exit(f"Keine Musikbibliothek gefunden ({wanted!r}).")

    def songs(self, folder) -> list[dict]:
        # leere Suche: alle Titel
        return self.paged("search3", ("searchResult3", "song"), "songOffset", query="", songCount=self.PAGE,
                          artistCount=0, albumCount=0, **({"musicFolderId": folder} if folder else {}))

    def albums(self, folder) -> list[dict]:
        return self.paged("getAlbumList2", ("albumList2", "album"), "offset", type="alphabeticalByName",
                          size=self.PAGE, **({"musicFolderId": folder} if folder else {}))

    def playlists(self) -> dict[str, list[str]]:
        """Name -> Titel-IDs. Smart-Playlists (.nsp) wertet Navidrome dabei selbst aus."""
        out = {}
        for p in self.get("getPlaylists").get("playlists", {}).get("playlist", []):
            out[p["name"]] = [e["id"] for e in self.get("getPlaylist", id=p["id"])["playlist"].get("entry", [])]
        return out

    def download(self, song_id: str, dst: Path):
        fetch(self.s, self.url + "download", dst, **self.auth, id=song_id)

    def scrobble(self, song_id: str, ts: int):
        """Titel als gespielt melden: Wiedergabezähler +1, „zuletzt gespielt“ = Hörzeit.
        Ist in Navidrome Last.fm oder ListenBrainz verbunden, geht es von dort auch weiter."""
        self.get("scrobble", id=song_id, time=ts * 1000, submission="true")

    def image(self, cover_id: str) -> bytes | None:
        try:
            r = self.s.get(self.url + "getCoverArt", params={**self.auth, "id": cover_id, "size": 500}, timeout=60)
            r.raise_for_status()
            return jpeg(r.content)
        except (requests.RequestException, OSError):
            return None


def jpeg(data: bytes) -> bytes:
    """Rockbox liest nur Baseline-JPEG: Navidrome liefert PNG-Cover aber als PNG und
    Originale teils unverändert (womöglich progressiv, größer als verlangt). Darum immer neu kodieren."""
    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail((500, 500))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


# ── Helpers ─────────────────────────────────────────────────────────────

def find_ipod(cfg: dict) -> Path:
    if cfg.get("ipod_mount"):
        p = Path(cfg["ipod_mount"])
        if not p.is_dir():
            sys.exit(f"iPod nicht gefunden: {p}")
        return p
    if os.name == "nt":
        for letter in string.ascii_uppercase[2:]:  # A:/B: überspringen
            p = Path(f"{letter}:/")
            if (p / ".rockbox").is_dir():
                return p
        sys.exit("Kein Rockbox-iPod gefunden. Angeschlossen?")
    for base in (Path("/media") / os.environ.get("USER", ""), Path("/run/media") / os.environ.get("USER", "")):
        if base.is_dir():
            for p in base.iterdir():
                if (p / ".rockbox").is_dir():
                    return p
    sys.exit("Kein Rockbox-iPod gefunden. Angeschlossen und gemountet?")


def safe(name: str) -> str:
    """Dateinamen-tauglich für FAT32."""
    bad = '<>:"/\\|?*'
    name = "".join("_" if c in bad or ord(c) < 32 else c for c in name).strip().rstrip(".")
    return name or "_"


def album_artist(track: dict) -> str:
    return track.get("displayAlbumArtist") or track.get("artist", "")


def target_rel(track: dict) -> str:
    """Pfad auf dem iPod: Music/<Album-Künstler>/<Album>/<NN Titel>.<ext> (aus Navidrome-Metadaten)."""
    ext = "." + (track.get("suffix") or "mp3").lower()
    disc = track.get("discNumber") or 1
    num = track.get("track")
    prefix = (f"{disc}-" if disc > 1 else "") + (f"{num:02d} " if num else "")
    return "/".join([MUSIC_DIR, safe(album_artist(track) or "Unbekannt"),
                     safe(track.get("album") or "Unbekannt"),
                     safe(prefix + (track.get("title") or "Unbekannt"))[:120] + ext])


def file_id(track: dict) -> str:
    """Erkennt eine ausgetauschte Quelldatei (z. B. MP3 durch FLAC ersetzt)."""
    return f"{track.get('size', 0)}.{track.get('suffix', '')}"


def local_source(track: dict, roots: dict) -> Path | None:
    # Echte Pfade liefert Navidrome nur mit „Echten Pfad melden“ beim Player navipod, sonst erfundene
    path = track.get("path", "")
    for nd_root, local_roots in roots.items():
        if path.startswith(nd_root.rstrip("/") + "/"):
            # mehrere Kandidaten, damit dieselbe config.json unter Linux und Windows passt
            for local_root in [local_roots] if isinstance(local_roots, str) else local_roots:
                p = Path(local_root) / path[len(nd_root.rstrip("/")) + 1:]
                if p.is_file():
                    return p
    return None


def build_tags(track: dict) -> dict:
    # Album-Künstler als Künstler: sonst legt die Rockbox-Datenbank für jede Feature-Schreibweise
    # („X feat. Y“, „X/Y“) einen eigenen Künstler an. Nur Sampler behalten den Titel-Künstler.
    artist = album_artist(track)
    if artist == "Various Artists":
        artist = track.get("artist") or artist
    tags = {
        "title": track.get("title", ""),
        "artist": artist,
        "albumartist": album_artist(track),
        "album": track.get("album", ""),
        "tracknumber": str(track.get("track", "")),
        "discnumber": str(track.get("discNumber", "")),
        "date": str(track.get("year") or ""),
        "genre": [g["name"] for g in track.get("genres", [])] or track.get("genre", ""),
    }
    return {k: v for k, v in tags.items() if v}


def tag_hash(tags: dict, cover: str | None) -> str:
    return hashlib.sha1(json.dumps([tags, cover], sort_keys=True).encode()).hexdigest()


def adopt_plex(known: dict, all_tracks: dict, covers: dict):
    """Umstieg von plex2ipod/plex2pod: Titel, die schon am selben Pfad liegen, auf die Navidrome-ID umschreiben,
    statt sie neu zu kopieren. Plex-Einträge erkennt man am Schlüssel "part"."""
    plex = {v["path"].casefold(): k for k, v in known.items() if "part" in v}
    if not plex:
        return
    adopted = 0
    for key, t in all_tracks.items():
        old = plex.pop(target_rel(t).casefold(), None)
        if old and key not in known:
            # alter Pfad: so steht er auf dem iPod und im playback.log (FAT: Schreibweise kann abweichen)
            known[key] = {"path": known.pop(old)["path"], "file": file_id(t),
                          "tags": tag_hash(build_tags(t), covers.get(t.get("albumId")))}
            adopted += 1
    print(f"Umstieg von Plex: {adopted} Titel übernommen"
          + (f", {len(plex)} ohne Gegenstück in Navidrome (mit --delete löschen)." if plex else "."))


def write_tags(path: Path, tags: dict, cover: bytes | None, ext: str):
    f = mutagen.File(path, easy=True)
    if f is None:
        raise ValueError("unbekanntes Format")
    if f.tags is None:
        f.add_tags()
    f.delete()  # alte Tags weg, Navidrome gilt
    for k, v in tags.items():
        try:
            f[k] = v if isinstance(v, list) else [v]
        except (KeyError, ValueError):
            pass
    f.save()
    if cover:
        embed_cover(path, cover, ext)


def embed_cover(path: Path, data: bytes, ext: str):
    if ext == ".flac":
        f = FLAC(path)
        f.clear_pictures()
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, "image/jpeg", data
        f.add_picture(pic)
        f.save()
    elif ext == ".mp3":
        try:
            t = ID3(path)
        except ID3NoHeaderError:
            t = ID3()
        t.delall("APIC")
        t.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=data))
        t.save(path)
    elif ext in (".m4a", ".aac", ".alac"):
        f = MP4(path)
        f["covr"] = [MP4Cover(data, imageformat=MP4Cover.FORMAT_JPEG)]
        f.save()


def atomic_copy(fill, dst: Path):
    """Erst in .part-Datei schreiben, dann umbenennen, damit nie halbe Dateien liegen bleiben."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    try:
        fill(tmp)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)


def in_use(ipod: Path, paths):
    """Prüfer, ob ein Pfad zu einer noch gebrauchten Datei gehört. FAT unterscheidet keine Groß-/
    Kleinschreibung: Nach „OutRun“ → „Outrun“ meint der alte Name die frisch kopierte Datei."""
    by_fold: dict[str, list[str]] = {}
    for p in paths:
        by_fold.setdefault(p.casefold(), []).append(p)

    def check(rel: str) -> bool:
        for p in by_fold.get(rel.casefold(), []):
            try:
                if p == rel or (ipod / p).samefile(ipod / rel):
                    return True
            except OSError:
                pass
        return False

    return check


def write_playlists(ipod: Path, lists: dict[str, list[str]], owned: list[str], dry: bool):
    """Playlists (Name -> Pfade) nach /Playlists schreiben. Fürs Auto: über den Dock-Anschluss
    zeigt RockWheel nur Playlists, Hörbücher und Podcasts meldet es als leer.
    owned: die Dateinamen vom letzten Mal (im State), nur die werden wieder gelöscht."""
    folder = ipod / PLAYLIST_DIR
    files = {safe(name)[:120] + ".m3u8": rels for name, rels in lists.items() if rels}
    for name, rels in files.items():
        print(f"Playlist: {name[:-5]} ({len(rels)} Dateien)")
        if not dry:
            folder.mkdir(exist_ok=True)
            (folder / name).write_text("#EXTM3U\n" + "".join(f"/{r}\n" for r in rels), encoding="utf-8")
    for name in owned:
        if name not in files:
            print(f"lösche {PLAYLIST_DIR}/{name}")
            if not dry:
                (folder / name).unlink(missing_ok=True)
    owned[:] = list(files)


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def human_time(sec: float) -> str:
    sec = int(sec)
    return f"{sec // 3600}:{sec // 60 % 60:02d}:{sec % 60:02d}"


# ── Scrobbeln (Rockbox-playback.log -> Navidrome und Last.fm) ───────────

class LastFM:
    """Last.fm-API 2.0. Der Sitzungsschlüssel läuft nicht ab und liegt im State auf dem iPod."""
    API = "https://ws.audioscrobbler.com/2.0/"
    BATCH = 50  # so viele Scrobbles nimmt Last.fm pro Aufruf

    def __init__(self, lf_cfg: dict, cache: dict):
        self.cfg, self.cache = lf_cfg, cache
        self.s = requests.Session()

    def call(self, method: str, **params) -> dict:
        params = {k: str(v) for k, v in params.items()}
        params.update(method=method, api_key=self.cfg["api_key"])
        sig = "".join(k + params[k] for k in sorted(params)) + self.cfg["api_secret"]
        params.update(api_sig=hashlib.md5(sig.encode("utf-8")).hexdigest(), format="json")
        for attempt in range(4):
            r = self.s.post(self.API, data=params, timeout=60)
            if r.status_code < 500:
                break
            time.sleep(5 * (attempt + 1))  # Last.fm antwortet öfter kurz mit 503: nochmal versuchen
        try:
            data = r.json()
        except ValueError:
            r.raise_for_status()
            raise
        if "error" in data:
            if data["error"] in (4, 9, 14):  # Sitzung ungültig oder Freigabe fehlt
                self.cache.pop("session", None)
                e = PermissionError(f"Last.fm: {data.get('message')}")
                e.code = data["error"]
                raise e
            raise requests.RequestException(f"Last.fm: {data.get('message')} (Fehler {data['error']})")
        return data

    def login(self):
        """Einmalige Freigabe im Browser, danach Sitzungsschlüssel holen."""
        token = self.call("auth.getToken")["token"]
        url = f"https://www.last.fm/api/auth/?api_key={self.cfg['api_key']}&token={token}"
        print(f"Diese Adresse im Browser öffnen und den Zugriff erlauben:\n  {url}")
        webbrowser.open(url)
        while True:
            input("Erst im Browser auf „Zugriff erlauben“ klicken, dann hier Enter drücken … ")
            try:
                session = self.call("auth.getSession", token=token)["session"]
                break
            except PermissionError as e:
                if e.code != 14:  # 14: Freigabe im Browser fehlt noch, der Token bleibt gültig
                    raise
                print("Last.fm hat die Freigabe noch nicht bekommen (Abbrechen mit Strg+C).")
        self.cache.update(session=session["key"], user=session["name"])

    def scrobble(self, plays: list[tuple[list[str], int]]) -> int:
        """Gehörte Titel (Log-Felder, Startzeit) senden, liefert die Zahl der angenommenen."""
        params = {"sk": self.cache["session"]}
        for i, (f, ts) in enumerate(plays):
            params.update({f"artist[{i}]": f[0], f"track[{i}]": f[2], f"timestamp[{i}]": ts})
            if f[1]:
                params[f"album[{i}]"] = f[1]
            if f[3].isdigit() and int(f[3]) > 0:
                params[f"trackNumber[{i}]"] = f[3]
            if f[4].isdigit():
                params[f"duration[{i}]"] = f[4]
        return int(self.call("track.scrobble", **params)["scrobbles"]["@attr"]["accepted"])


def log_rel(path: str) -> str:
    """Pfad aus dem Rockbox-Log relativ zum iPod. Rockbox schreibt mal /Music/…, mal /<HDD0>/Music/…"""
    return re.sub(r"^/<HDD0>", "", path).lstrip("/")


RW_MAGIC = 0x52574403  # "\x03DWR": Datenbank von RockWheel 2.x
CLOCK_OK = 1577836800  # Zeitstempel davor (vor 2020): Uhr des iPods war verstellt


def rockwheel_db(ipod: Path) -> dict[str, dict]:
    """Laufzeitdaten aus der RockWheel-Datenbank, nach Pfad (casefold, FAT) relativ zum iPod:
    {length, playcount, playtime, lastplayed, elapsed, heard, when} – Zeiten in ms, lastplayed und when
    als Unix-Zeit. elapsed ist die Fortsetzposition und 0, wenn die Datei zu Ende lief. RockWheel zählt
    playtime und lastplayed erst, wenn eine Datei zu Ende lief; bei der angefangenen steht nur elapsed.
    Darum heard = playtime + elapsed (wächst mit jedem Hören) und when = lastplayed, ersatzweise der
    Zeitpunkt, an dem RockWheel die Datenbank zuletzt geschrieben hat.
    database_idx.tcd: 32 Byte Kopf (Magic, Größe, Anzahl, …, Kopfgröße, Eintragsgröße), dann je Datei
    26 Zahlen wie beim Rockbox-Tagcache; die Pfade stehen in database_4.tcd (Länge, ID, Text)."""
    try:
        idx = (ipod / ".rockbox" / "database_idx.tcd").read_bytes()
        names = (ipod / ".rockbox" / "database_4.tcd").read_bytes()
        written = int((ipod / ".rockbox" / "database_idx.tcd").stat().st_mtime)
    except OSError:
        return {}
    magic, _, count, *_, head, size = struct.unpack_from("<8I", idx)
    if magic != RW_MAGIC or size != 104:
        print("RockWheel-Datenbank in unbekanntem Format – Hörfortschritt wird nicht gemeldet.", file=sys.stderr)
        return {}
    db = {}
    for k in range(min(count, (len(idx) - head) // size)):
        f = struct.unpack_from("<26I", idx, head + k * size)
        if f[25] & 1 or f[4] + 8 > len(names):  # gelöscht
            continue
        n = struct.unpack_from("<I", names, f[4])[0]
        path = names[f[4] + 8:f[4] + 8 + n].split(b"\0")[0].decode("utf-8", "replace")
        db[log_rel("/" + path.lstrip("/")).casefold()] = {
            "length": f[14], "playcount": f[15], "playtime": f[17], "lastplayed": f[18], "elapsed": f[21],
            "heard": f[17] + f[21], "when": f[18] if f[18] > CLOCK_OK and not f[21] else written}
    return db


def read_plays(ipod: Path) -> list[tuple[str, int, int, int, str]]:
    """Gehörte Musik aus den Rockbox-Wiedergabelogs (/.rockbox/playback*.log) als
    (Kennung, Ende, gespielt in ms, Länge in ms, Pfad), nach Zeit sortiert.
    Zeilen: timestamp:elapsed(ms):length(ms):/pfad. Hat das Last.fm-Plugin ein Log exportiert,
    steht davor ein Zeichen (' ', '!' oder '@'). Gehört heißt wie bei Last.fm: mindestens die
    Hälfte gespielt und länger als 30 Sekunden."""
    rows = []
    for log in (ipod / ".rockbox").glob("playback*.log"):
        data = log.read_bytes()
        prev = None  # (Pfad, gespielt, gezählt) der Zeile davor
        # nur vollständige Zeilen verarbeiten, eine halbe wird beim nächsten Mal gelesen
        for line in data[:data.rfind(b"\n") + 1].decode("utf-8", "replace").splitlines():
            parts = line.lstrip(" !@").split(":", 3)
            if line.startswith("#") or len(parts) != 4:
                continue
            try:
                ts, elapsed, length = (int(x) for x in parts[:3])
            except ValueError:
                continue
            rel = unicodedata.normalize("NFC", log_rel(parts[3]))
            # Pause, Ausschalten, Weiterhören: Rockbox schreibt denselben Titel zweimal, nur der letzte zählt
            if prev and prev[2] and prev[0] == rel and prev[1] < min(elapsed, 0.9 * length):
                rows.pop()
            heard = rel.startswith(MUSIC_DIR + "/") and length > 30000 and 2 * elapsed >= length
            if heard:
                ident = hashlib.sha1(":".join(parts).encode("utf-8")).hexdigest()[:12]
                rows.append((ident, ts, elapsed, length, rel))
            prev = (rel, elapsed, heard)
    return sorted(rows, key=lambda r: r[1])


def norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).casefold().strip()


def read_scrobbles(ipod: Path) -> list[tuple[str, int, list[str]]]:
    """Gehörte Titel (Wertung L) aus dem Audioscrobbler-Log /.scrobbler.log als (Kennung, Ende der
    Zeile in Byte, Felder). Rockwheel schreibt jede Wiedergabe dorthin statt ins playback.log.
    Felder: Künstler, Album, Titel, Nummer, Länge, Wertung (L = gehört, S = übersprungen), Zeit, MBID."""
    log = ipod / SCROBBLE_LOG
    data = log.read_bytes() if log.is_file() else b""
    out, pos = [], 0
    # nur vollständige Zeilen verarbeiten, eine halbe wird beim nächsten Mal gelesen
    while (end := data.find(b"\n", pos) + 1) > 0:
        line = data[pos:end].decode("utf-8", "replace").rstrip("\r\n")
        f = line.split("\t")
        if not line.startswith("#") and len(f) >= 7 and f[5] == "L":
            out.append(("s" + hashlib.sha1(line.encode("utf-8")).hexdigest()[:11], end, f))
        pos = end
    return out


def play_times(plays: list[list[str]], now: int) -> list[int]:
    """Startzeiten für Last.fm. Rockbox schreibt die Ortszeit der iPod-Uhr, als wäre sie UTC.
    Last.fm lehnt Zeiten ab, die in der Zukunft oder mehr als zwei Wochen zurück liegen
    (z. B. Jahr 2000, wenn die Uhr nicht gestellt war): solche Titel reihen wir vor dem Sync auf."""
    out, fake = [], now
    for f in reversed(plays):
        length = int(f[4]) if f[4].isdigit() else 180
        try:
            ts = int(time.mktime(time.gmtime(int(f[6]))[:8] + (-1,)))
        except (ValueError, IndexError, OverflowError):
            ts = 0
        if not now - 13 * 86400 < ts <= now:
            ts = fake = fake - length
        out.append(ts)
    return out[::-1]


def scrobble_plays(nd: Navidrome, lf_cfg: dict | None, ipod: Path, state: dict, all_tracks: dict,
                   save_state, dry: bool) -> list[str]:
    """Auf dem iPod gehörte Titel (Rockbox-Wiedergabelog und .scrobbler.log von Rockwheel) in
    Navidrome als gespielt melden und, wenn eingerichtet, an Last.fm senden. Was je Ziel schon gemeldet wurde,
    steht im State, so wird nichts doppelt gemeldet, auch wenn Rockbox oder das Last.fm-Plugin die
    Logs umbenennt. Steht eine Wiedergabe in beiden Logs, zählt die aus dem playback.log."""
    if lf_cfg and not (lf_cfg.get("api_key") and lf_cfg.get("api_secret")):
        print('Last.fm übersprungen: in config.json fehlt "api_key" oder "api_secret".', file=sys.stderr)
        lf_cfg = None
    rows = read_plays(ipod)
    srows = read_scrobbles(ipod)
    cache = state.setdefault("scrobble", {})
    if "done" not in cache:
        # Umstieg vom .scrobbler.log (Lesestand "offset" für den Server, "lastfm" für Last.fm):
        # was daraus schon gemeldet wurde, gilt als erledigt. Die alten Einträge bleiben stehen.
        old = (ipod / SCROBBLE_LOG).read_bytes() if (ipod / SCROBBLE_LOG).is_file() else b""
        cache["done"] = {}
        for t, k in (("navidrome", "offset"), ("lastfm", "lastfm")):
            fields = (line.split("\t") for line in old[:cache.get(k, 0)].decode("utf-8", "replace").splitlines())
            until = max((int(f[6]) for f in fields if len(f) >= 7 and f[6].isdigit()), default=0)
            cache["done"][t] = [r[0] for r in rows if r[1] <= until]
    done = cache["done"]
    if "plex" in done:
        # Umstieg von Plex: was Plex schon bekommen hat, nicht nochmal an Navidrome melden
        done["navidrome"] = done.pop("plex")
    if not cache.get("scrobbler_log"):
        # Umstieg auf Rockwheel, das wieder ins .scrobbler.log schreibt: was dort bis zum
        # alten Lesestand steht, ist schon gemeldet
        for t, k in (("navidrome", "offset"), ("lastfm", "lastfm")):
            done.setdefault(t, []).extend(i for i, end, _ in srows if end <= cache.get(k, 0))
        cache["scrobbler_log"] = True
    targets = ["navidrome"] + (["lastfm"] if lf_cfg else [])
    seen = {t: set(done.setdefault(t, [])) for t in targets}
    # nach einem vollständigen Lauf: alles erledigt, Verschwundenes vergessen
    everything = [r[0] for r in rows] + [r[0] for r in srows]
    if all(i in seen[t] for i in everything for t in targets):
        print("Wiedergabelog: nichts Neues.")
        return []

    # Zuordnung über den Pfad: der State weiß, welche Datei zu welchem Navidrome-Titel gehört.
    # Die Felder sind die des Audioscrobbler-Logs: Künstler, Album, Titel, Nummer, Länge, Wertung, Start.
    def fields(t: dict, length: int, start: int) -> list[str]:
        return [t.get("artist", ""), t.get("album", ""), t.get("title", ""), str(t.get("track", "")),
                str(length), "L", str(start)]

    by_path = {unicodedata.normalize("NFC", v["path"]): k for k, v in state["tracks"].items()}
    plays, unknown = [], []  # plays: (Kennung, Felder, Titel-ID)
    starts = {}  # Titel-ID -> Startzeiten aus dem playback.log, gegen Doppelte aus dem .scrobbler.log
    for ident, ts, elapsed, length, rel in rows:
        key = by_path.get(rel)
        starts.setdefault(key, []).append(ts - elapsed // 1000)
        if any(ident not in seen[t] for t in targets):
            if key in all_tracks:
                plays.append((ident, fields(all_tracks[key], length // 1000, ts - elapsed // 1000), key))
            else:
                unknown.append(rel[len(MUSIC_DIR) + 1:])

    # .scrobbler.log hat keine Pfade: über die Tags zuordnen, die beim Sync geschrieben wurden.
    # Titel, die auf dem iPod liegen, zuerst eintragen: sie gewinnen bei Dubletten.
    exact, loose = {}, {}
    for key in sorted(all_tracks, key=lambda k: k not in state["tracks"]):
        t = all_tracks[key]
        title, album = norm(t.get("title", "")), norm(t.get("album", ""))
        for artist in {norm(t.get("artist", "")), norm(album_artist(t))}:
            exact.setdefault((artist, album, title), key)
            loose.setdefault((artist, title), key)
    # Podcasts und Hörbücher stehen auch im Log, sind aber keine Musik aus Navidrome
    other = ({norm(v.get("album", "")) for v in state["podcasts"].values()}
             | {norm(v.get("title", "")) for v in state["books"].values()})
    for ident, _, f in srows:
        if all(ident in seen[t] for t in targets):
            continue
        artist, album, title = (norm(x) for x in f[:3])
        key = exact.get((artist, album, title)) or loose.get((artist, title))
        start = int(f[6]) if f[6].isdigit() else 0
        if key and any(abs(s - start) <= 60 for s in starts.get(key, [])):
            continue  # schon über das playback.log erfasst
        if key:
            plays.append((ident, fields(all_tracks[key], int(f[4]) if f[4].isdigit() else 0, start), key))
        elif album not in other and f[0] != "<Untagged>":
            unknown.append(f"{f[0]} – {f[2]}")
    plays.sort(key=lambda p: int(p[1][6]))
    for _, f, _ in plays:
        print(f"gehört: {f[0]} – {f[2]}")
    errors = []

    # Navidrome: Wiedergabezähler und Verlauf, mit Hörzeit
    todo = [p for p in plays if p[0] not in seen["navidrome"]]
    times = play_times([f for _, f, _ in todo], int(time.time()))
    try:
        for (ident, _, key), ts in zip(todo, times):
            if not dry:
                nd.scrobble(key, ts)
            done["navidrome"].append(ident)
        done["navidrome"] = everything
        print(f"Wiedergabelog: {len(todo)} gehörte Titel an Navidrome gemeldet.")
    except requests.RequestException as e:
        # bis hierher Gemeldetes merken, der Rest kommt beim nächsten Sync
        print(f"Scrobbeln an Navidrome abgebrochen: {e}", file=sys.stderr)
        errors.append(f"Scrobbeln (Navidrome): {e}")
    save_state()

    # Last.fm: mit Hörzeit
    if lf_cfg:
        lf_cache = state.setdefault("lastfm", {})
        lf = LastFM(lf_cfg, lf_cache)
        todo = [p for p in plays if p[0] not in seen["lastfm"]]
        times = play_times([f for _, f, _ in todo], int(time.time()))
        if not lf_cache.get("session"):
            print("Last.fm ist noch nicht freigegeben – einmal ./navipod.py --lastfm-login ausführen. "
                  f"{len(todo)} Titel warten.", file=sys.stderr)
            errors.append("Last.fm: nicht angemeldet (--lastfm-login)")
        else:
            try:
                accepted = 0
                for i in range(0, len(todo), lf.BATCH):
                    batch = todo[i:i + lf.BATCH]
                    if not dry:
                        accepted += lf.scrobble([(f, ts) for (_, f, _), ts in zip(batch, times[i:])])
                    done["lastfm"] += [p[0] for p in batch]
                done["lastfm"] = everything
                print(f"Wiedergabelog: {len(todo)} gehörte Titel an Last.fm gesendet"
                      + (f", {accepted} angenommen." if not dry else "."))
            except PermissionError as e:
                print(f"{e} – bitte ./navipod.py --lastfm-login ausführen.", file=sys.stderr)
                errors.append(str(e))
            except (requests.RequestException, ValueError, KeyError) as e:
                print(f"Scrobbeln an Last.fm abgebrochen: {e}", file=sys.stderr)
                errors.append(f"Scrobbeln (Last.fm): {e}")
        save_state()

    if unknown:
        print(f"   {len(unknown)} gehörte Titel nicht mehr auf dem iPod oder nicht aus Navidrome:")
    for u in dict.fromkeys(unknown):
        print(f"   ? {u}")
    return errors


# ── Sync ────────────────────────────────────────────────────────────────

def readonly(e: Exception) -> bool:
    """Findet der Kernel einen Fehler im FAT, setzt er das Dateisystem auf nur lesbar.
    Dann scheitert jede weitere Datei: nicht als Einzelfehler sammeln, sondern abbrechen."""
    return isinstance(e, OSError) and e.errno == errno.EROFS


def single_run():
    """Nur ein Sync gleichzeitig (Wächter oder von Hand): zwei Läufe überschreiben sich
    gegenseitig die .part-Dateien und den State. Die Sperre hält, solange der Prozess läuft."""
    LOCK_PATH.parent.mkdir(exist_ok=True)
    f = open(LOCK_PATH, "w")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Es läuft schon ein Sync (Wächter oder von Hand) – abgebrochen.", file=sys.stderr)
        sys.exit(SYNC_BUSY)
    return f


def main():
    ap = argparse.ArgumentParser(description="Navidrome-Musik auf den iPod (Rockbox) synchronisieren.")
    ap.add_argument("-n", "--dry-run", action="store_true", help="nur anzeigen, nichts ändern")
    ap.add_argument("-p", "--playlist", action="append", metavar="NAME",
                    help="nur diese Navidrome-Playlist(s) syncen statt der ganzen Bibliothek")
    ap.add_argument("--delete", action="store_true",
                    help="vom Skript kopierte Titel löschen, die nicht mehr in der Auswahl sind")
    ap.add_argument("--prune", action="store_true",
                    help="ALLE Audiodateien unter /Music löschen, die nicht vom Skript stammen "
                         "(z. B. alte, doppelte Kopien)")
    ap.add_argument("--retag", action="store_true", help="Tags aller Titel neu schreiben")
    ap.add_argument("--only", choices=["music", "books", "podcasts"],
                    help="nur Musik (Navidrome), Hörbücher (Audiobookshelf) oder Podcasts (Pocket Casts) syncen")
    ap.add_argument("--lastfm-login", action="store_true",
                    help="einmalig: Zugriff auf dein Last.fm-Konto im Browser freigeben")
    args = ap.parse_args()
    lock = None if args.dry_run else single_run()  # noqa: F841 - muss offen bleiben

    if not CONFIG_PATH.exists():
        sys.exit(f"Konfiguration fehlt: {CONFIG_PATH}")
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    ipod = find_ipod(cfg)
    dry = args.dry_run
    print(f"iPod: {ipod}" + ("   [Probelauf]" if dry else ""))

    state_path = ipod / STATE_NAME
    # der neueste vorhandene State gilt, ältere Namen werden ersetzt
    src = next((p for p in [state_path] + [ipod / n for n in LEGACY_STATES] if p.exists()), state_path)
    if src != state_path and not dry:
        os.replace(src, state_path)
        src = state_path
    for name in LEGACY_STATES:
        if not dry and (ipod / name).exists():
            (ipod / name).unlink()
    def load(p: Path) -> dict | None:
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    state = load(src) if src.exists() else {}
    if state is None:
        # z. B. Strom weg, während RockWheel schrieb: fsck kürzt die Datei dann oder sie ist unlesbar
        state = load(ipod / BACKUP_NAME)
        if state is None:
            sys.exit(f"Der State {src.name} auf dem iPod ist unlesbar, und es gibt keine Sicherung. "
                     "Dateisystem prüfen (fsck.fat), dann den State löschen: der nächste Sync kopiert alles neu.")
        print(f"Der State {src.name} ist unlesbar – nehme die Sicherung vom letzten Lauf.", file=sys.stderr)
    state.setdefault("tracks", {})
    state.setdefault("books", {})
    state.setdefault("podcasts", {})

    def save_state():
        if not dry:
            tmp = state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, state_path)

    if args.lastfm_login:
        if not (cfg.get("lastfm", {}).get("api_key") and cfg["lastfm"].get("api_secret")):
            sys.exit('In config.json fehlt "lastfm": {"api_key": "...", "api_secret": "..."}.')
        lf = LastFM(cfg["lastfm"], state.setdefault("lastfm", {}))
        try:
            lf.login()
        except (PermissionError, requests.RequestException, ValueError, KeyError) as e:
            sys.exit(f"Last.fm-Anmeldung fehlgeschlagen: {e}")
        except (KeyboardInterrupt, EOFError):
            sys.exit("\nAbgebrochen.")
        save_state()
        return print(f"Angemeldet als {lf.cache['user']}. Ab jetzt scrobbelt jeder Sync.")

    errors = []
    if args.only in (None, "music"):
        errors += sync_music(args, cfg, ipod, state, save_state)
    if args.only in (None, "books"):
        if "audiobookshelf" in cfg:
            errors += sync_books(cfg["audiobookshelf"], ipod, state, save_state, dry)
        elif args.only == "books":
            sys.exit("Kein \"audiobookshelf\"-Abschnitt in config.json.")
    if args.only in (None, "podcasts"):
        if "pocketcasts" in cfg:
            errors += sync_podcasts(cfg["pocketcasts"], ipod, state, save_state, dry)
        elif args.only == "podcasts":
            sys.exit("Kein \"pocketcasts\"-Abschnitt in config.json.")

    if not dry and state_path.exists():
        shutil.copyfile(state_path, ipod / BACKUP_NAME)
    print(f"\nFertig. {len(errors)} Fehler." if errors else "\nFertig.")
    for e in errors:
        print("  " + e, file=sys.stderr)
    sys.exit(1 if errors else 0)


def sync_music(args, cfg: dict, ipod: Path, state: dict, save_state) -> list[str]:
    nd = Navidrome(cfg["server_url"], cfg["user"], cfg["password"])
    roots = cfg.get("local_roots", {})
    dry = args.dry_run
    known = state["tracks"]
    print("\n── Musik (Navidrome) ──")

    # Auswahl aus Navidrome holen
    folder = nd.library(cfg.get("library"))
    all_tracks = {t["id"]: t for t in nd.songs(folder)}
    # Cover pro Album: die Cover-ID der Titel zeigt auf die Datei und hieße einen Abruf pro Titel
    album_covers = {a["id"]: a.get("coverArt") for a in nd.albums(folder)}
    pl_items = nd.playlists()
    adopt_plex(known, all_tracks, album_covers)
    save_state()

    # Rückweg zuerst: was auf dem iPod gehört wurde, in Navidrome als gespielt melden
    errors = scrobble_plays(nd, cfg.get("lastfm"), ipod, state, all_tracks, save_state, dry) if cfg.get("scrobble", True) else []

    if args.playlist:
        missing = [n for n in args.playlist if n not in pl_items]
        if missing:
            sys.exit(f"Playlist(s) nicht gefunden: {', '.join(missing)}\n"
                     f"Vorhanden: {', '.join(pl_items)}")
        wanted = {k for n in args.playlist for k in pl_items[n] if k in all_tracks}
    else:
        wanted = set(all_tracks)

    # Plan
    plan, retag = [], []
    for key in sorted(wanted, key=lambda k: target_rel(all_tracks[k])):
        t = all_tracks[key]
        rel = target_rel(t)
        tags = build_tags(t)
        th = tag_hash(tags, album_covers.get(t.get("albumId")))
        prev = known.get(key)
        dst = ipod / rel
        # 0 Byte: Rest einer Dateisystemreparatur (fsck kürzt kaputte Dateien so)
        if not dst.exists() or dst.stat().st_size == 0 or not prev or prev.get("file") != file_id(t) or prev["path"] != rel:
            plan.append((key, t, rel, tags, th))
        elif args.retag or prev.get("tags") != th:
            retag.append((key, t, rel, tags, th))

    stale = [k for k in known if k not in wanted] if args.delete else []
    # Umbenannte Titel: alte Datei gehört weg, sobald die neue liegt
    moved = [known[k]["path"] for k, _, rel, *_ in plan if k in known and known[k]["path"] != rel]

    new_bytes = sum(p[1].get("size", 0) for p in plan)
    # Auch geänderte Tags gehen als ganze Datei auf den iPod (siehe unten)
    total = new_bytes + sum(p[1].get("size", 0) for p in retag)
    free = shutil.disk_usage(ipod).free
    print(f"Navidrome: {len(all_tracks)} Titel, Auswahl: {len(wanted)}")
    print(f"Zu kopieren: {len(plan)} ({human(new_bytes)}), nur Tags: {len(retag)}, "
          f"zu löschen: {len(stale)}   frei auf iPod: {human(free)}")
    if new_bytes > free:
        sys.exit("Nicht genug Platz auf dem iPod.")

    covers: dict[str, bytes | None] = {}
    covered: set[Path] = set()  # Ordner, deren cover.jpg in diesem Lauf schon geschrieben ist

    def cover_for(t: dict) -> bytes | None:
        cover_id = album_covers.get(t.get("albumId")) or t.get("coverArt")
        if not cover_id:
            return None
        if cover_id not in covers:
            covers[cover_id] = nd.image(cover_id)
        return covers[cover_id]

    def prepare(stage: str, t: dict, rel: str, tags: dict) -> tuple[Path, bytes | None]:
        """Titel lokal holen und taggen (läuft parallel), damit der iPod nur noch einmal am Stück schreibt."""
        fd, name = tempfile.mkstemp(suffix=Path(rel).suffix, dir=stage)
        os.close(fd)
        tmp = Path(name)
        try:
            src = local_source(t, roots)
            if src:
                shutil.copyfile(src, tmp)
            else:
                nd.download(t["id"], tmp)
            cover = cover_for(t)
            write_tags(tmp, tags, cover, tmp.suffix.lower())
            return tmp, cover
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    done_bytes, t0 = 0, time.time()
    # Pool zuletzt schließen, damit laufende Vorbereitungen fertig sind, bevor stage gelöscht wird
    with tempfile.TemporaryDirectory(prefix="navipod-") as stage, ThreadPoolExecutor(PREFETCH) as pool:
        # Geänderte Tags laufen wie neue Titel: lokal taggen, als ganze Datei ersetzen. Direkt auf dem
        # iPod umschreiben verschiebt Dateiinhalte an Ort und Stelle; bricht USB dabei ab, ist die
        # Datei samt FAT-Kette kaputt.
        upcoming, pending = iter(plan + retag), deque()

        def refill():
            while len(pending) < PREFETCH and (item := next(upcoming, None)):
                _, t, rel, tags, _ = item
                pending.append(pool.submit(prepare, stage, t, rel, tags))

        for i, (key, t, rel, tags, th) in enumerate(plan + retag, 1):
            dst = ipod / rel
            is_copy = i <= len(plan)
            label = f"[{i}/{len(plan) + len(retag)}] {'kopiere' if is_copy else 'Tags  '} {rel[len(MUSIC_DIR) + 1:]}"
            print(label, flush=True)
            if dry:
                continue
            try:
                refill()
                local, cover = pending.popleft().result()
                refill()
                try:
                    atomic_copy(lambda tmp: shutil.copyfile(local, tmp), dst)
                finally:
                    local.unlink(missing_ok=True)
                done_bytes += t.get("size", 0)
                # Rockbox liest Ordner-Cover; einmal pro Lauf neu schreiben, das Cover kann sich geändert haben
                if cover and dst.parent not in covered:
                    (dst.parent / "cover.jpg").write_bytes(cover)
                    covered.add(dst.parent)
                known[key] = {"path": rel, "file": file_id(t), "tags": th}
                if i % 10 == 0:
                    save_state()
                    rate = done_bytes / max(time.time() - t0, 1)
                    print(f"   … {human(done_bytes)} von {human(total)} ({human(rate)}/s)", flush=True)
            except (OSError, requests.RequestException, mutagen.MutagenError, ValueError) as e:
                if readonly(e):
                    raise
                errors.append(f"{rel}: {e}")
                print(f"   FEHLER: {e}", file=sys.stderr)
    save_state()

    def remove(rel: str):
        p = ipod / rel
        print(f"lösche {rel}")
        if not dry and p.exists():
            p.unlink()
            for d in (p.parent, p.parent.parent):
                try:
                    if all(x.name == "cover.jpg" for x in d.iterdir()):
                        shutil.rmtree(d)
                except OSError:
                    pass

    gone = moved + [known.pop(key)["path"] for key in stale]
    paths = {k: v["path"] for k, v in known.items()}
    if dry:  # nichts kopiert, also mit den geplanten Pfaden rechnen
        paths |= {key: rel for key, _, rel, *_ in plan}
    used = in_use(ipod, paths.values())
    for rel in gone:
        if not used(rel):
            remove(rel)

    if args.prune:
        extra = [p for p in (ipod / MUSIC_DIR).rglob("*")
                 if p.is_file() and p.suffix.lower() in AUDIO_EXT
                 and not used(p.relative_to(ipod).as_posix())]
        print(f"Prune: {len(extra)} fremde Audiodateien unter /{MUSIC_DIR}")
        for p in extra:
            remove(p.relative_to(ipod).as_posix())
    save_state()

    # Playlists als .m3u8 für Rockbox
    if not dry:
        (ipod / PLAYLIST_DIR).mkdir(exist_ok=True)
    for title, keys in pl_items.items():
        keys = [k for k in keys if k in known and k in all_tracks]
        if not keys:
            continue
        print(f"Playlist: {title} ({len(keys)} Titel)")
        if not dry:
            lines = ["#EXTM3U"]
            for k in keys:
                t = all_tracks[k]
                lines.append(f"#EXTINF:{t.get('duration', 0)},{t.get('artist', '')} - {t.get('title', '')}")
                lines.append("/" + known[k]["path"])
            (ipod / PLAYLIST_DIR / f"{safe(title)}.m3u8").write_text("\n".join(lines) + "\n", encoding="utf-8")

    if plan and not dry:
        print("Tipp: Auf dem iPod Einstellungen → Allgemein → Datenbank → Jetzt aktualisieren.")
    return errors


# ── Hörbücher (Audiobookshelf) ──────────────────────────────────────────

def book_sessions(durations: dict, db: dict, seen: dict) -> list[tuple[dict, dict]]:
    """Hörsitzungen aus der RockWheel-Datenbank: pro Buch und Tag die seit dem letzten Sync
    dazugekommene Hörzeit, dazu die Position im Buch nach dem zuletzt an dem Tag gehörten Kapitel.
    Liefert (Sitzung für ABS, {Datei: Hörzeit-Zähler}) nach Zeit sortiert. Ist der Zähler gesunken
    (zurückgespult oder Datenbank neu aufgebaut), zählt erst, was danach dazukommt: das steht in der
    Sitzung mit None statt einer Sitzung."""
    out, reset = [], {}
    for bid, files in durations.items():
        days, start = {}, 0.0
        for rel, dur in files:
            e = db.get(rel.casefold())
            gained = e["heard"] - seen.get(rel, 0) if e else 0
            if gained < 0:
                reset[rel] = e["heard"]
            if gained > 0:
                when = e["when"]
                d = days.setdefault(time.strftime("%Y-%m-%d", time.localtime(when)),
                                    {"ms": 0, "when": 0, "pos": 0.0, "files": {}})
                d["ms"] += gained
                d["files"][rel] = e["heard"]
                if when >= d["when"]:
                    # elapsed 0 heißt: Kapitel zu Ende gehört, weiter geht es mit dem nächsten
                    d["when"], d["pos"] = when, start + (e["elapsed"] / 1000 if e["elapsed"] else dur)
            start += dur
        for day, d in days.items():
            # Datum selbst mitschicken, sonst datiert ABS nach der Zeitzone des Servers
            weekday = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
                       "Sunday")[time.localtime(d["when"]).tm_wday]
            out.append(({"id": str(uuid.uuid4()), "libraryItemId": bid, "mediaType": "book",
                         "date": day, "dayOfWeek": weekday,
                         "playMethod": 3, "mediaPlayer": "navipod", "currentTime": round(d["pos"], 1),
                         "startTime": max(0.0, round(d["pos"] - d["ms"] / 1000, 1)),
                         "timeListening": round(d["ms"] / 1000), "startedAt": d["when"] * 1000 - d["ms"],
                         "updatedAt": d["when"] * 1000}, d["files"]))
    return sorted(out, key=lambda x: x[0]["updatedAt"]) + ([(None, reset)] if reset else [])


def report_books(s: requests.Session, url: str, books: dict, durations: dict, ipod: Path,
                 state: dict, save_state, dry: bool):
    """Gehörtes als lokale Hörsitzungen an ABS melden, wie es die Handy-App nach Offline-Hören tut.
    Die Hörzeit zählt dann in der Statistik; den Fortschritt übernimmt ABS nur, wenn er neuer ist
    als der vorhandene (z. B. am Handy weitergehört)."""
    seen = state.setdefault("abs", {}).setdefault("played", {})  # Datei -> Hörzeit-Zähler beim letzten Melden
    sessions = book_sessions(durations, rockwheel_db(ipod), seen)
    if sessions and sessions[-1][0] is None:
        reset = sessions.pop()[1]
        if not dry:
            seen.update(reset)
    for sess, _ in sessions:
        print(f"gehört: {books[sess['libraryItemId']][0]} – {human_time(sess['timeListening'])} am "
              f"{time.strftime('%d.%m.', time.localtime(sess['updatedAt'] / 1000))}, "
              f"Position {human_time(sess['currentTime'])}")
    if dry:
        return
    if not sessions:
        return save_state()
    r = s.post(url + "/api/session/local-all", timeout=120, json={
        "deviceInfo": {"deviceId": "navipod", "clientName": "navipod", "manufacturer": "Apple", "model": "iPod"},
        "sessions": [sess for sess, _ in sessions]})
    r.raise_for_status()
    ok = {x["id"] for x in r.json().get("results", []) if x.get("success")}
    for sess, files in sessions:
        if sess["id"] in ok:
            seen.update(files)
        else:
            print(f"   ABS hat die Sitzung für {books[sess['libraryItemId']][0]} abgelehnt", file=sys.stderr)
    save_state()


def sync_books(abs_cfg: dict, ipod: Path, state: dict, save_state, dry: bool) -> list[str]:
    """Alle Bücher der ABS-Sammlung (Standard "iPod") nach /Audiobooks/<Autor>/<Titel>/ kopieren.
    Bücher, die aus der Sammlung entfernt wurden, werden vom iPod gelöscht. Dateien bleiben unverändert."""
    print("\n── Hörbücher (Audiobookshelf) ──")
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {abs_cfg['token']}"})
    url = abs_cfg["server_url"].rstrip("/")
    name = abs_cfg.get("collection", "iPod")
    known = state["books"]
    errors = []

    r = s.get(url + "/api/collections", timeout=60)
    r.raise_for_status()
    coll = next((c for c in r.json()["collections"] if c["name"] == name), None)
    if coll is None:
        print(f"Sammlung {name!r} nicht gefunden – Hörbücher übersprungen.")
        return []

    # Plan: welche Dateien gehören wohin
    books, durations = {}, {}
    for b in coll["books"]:
        r = s.get(f"{url}/api/items/{b['id']}", params={"expanded": 1}, timeout=60)
        r.raise_for_status()
        item = r.json()
        meta = item["media"]["metadata"]
        folder = "/".join([BOOK_DIR, safe(meta.get("authorName") or "Unbekannt"),
                           safe(meta.get("title") or "Unbekannt")[:120]])
        files = [(f["ino"], f"{folder}/{safe(f['metadata']['filename'])}", f["metadata"]["size"])
                 for f in sorted(item["media"].get("audioFiles", []), key=lambda f: f["index"])
                 if not f.get("exclude")]
        books[item["id"]] = (meta.get("title", "?"), folder, files)
        durations[item["id"]] = [(f"{folder}/{safe(f['metadata']['filename'])}", f.get("duration") or 0)
                                 for f in sorted(item["media"].get("audioFiles", []), key=lambda f: f["index"])
                                 if not f.get("exclude")]

    # Rückweg zuerst: auf dem iPod Gehörtes als Hörsitzungen an ABS (Statistik und Fortschritt)
    if abs_cfg.get("progress", True):
        try:
            report_books(s, url, books, durations, ipod, state, save_state, dry)
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"Hörfortschritt nicht gemeldet: {e}", file=sys.stderr)
            errors.append(f"Hörfortschritt (ABS): {e}")

    todo = [(bid, ino, rel, size) for bid, (_, _, files) in books.items() for ino, rel, size in files
            if not ((ipod / rel).is_file() and (ipod / rel).stat().st_size == size)]
    total = sum(t[3] for t in todo)
    free = shutil.disk_usage(ipod).free
    stale = [bid for bid in known if bid not in books]
    print(f"Sammlung {name!r}: {len(books)} Bücher. Zu kopieren: {len(todo)} Dateien ({human(total)}), "
          f"zu löschen: {len(stale)} Bücher   frei auf iPod: {human(free)}")
    if total > free:
        print("Nicht genug Platz auf dem iPod – Hörbücher übersprungen.", file=sys.stderr)
        return ["Hörbücher: nicht genug Platz auf dem iPod"]

    def download(path: str, dst: Path, **params):
        fetch(s, url + path, dst, **params)

    for i, (bid, ino, rel, size) in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] kopiere {rel[len(BOOK_DIR) + 1:]} ({human(size)})", flush=True)
        if dry:
            continue
        try:
            atomic_copy(lambda tmp: download(f"/api/items/{bid}/file/{ino}/download", tmp), ipod / rel)
        except (OSError, requests.RequestException) as e:
            if readonly(e):
                raise
            errors.append(f"{rel}: {e}")
            print(f"   FEHLER: {e}", file=sys.stderr)

    def remove(rel: str):
        p = ipod / rel
        print(f"lösche {rel}")
        if not dry and p.exists():
            p.unlink()

    def prune_dirs(folder: str):
        """Buchordner und leeren Autorenordner entfernen, wenn nur noch cover.jpg übrig ist."""
        for d in (ipod / folder, (ipod / folder).parent):
            try:
                if d.is_dir() and all(x.name == "cover.jpg" for x in d.iterdir()):
                    shutil.rmtree(d)
            except OSError:
                pass

    used = in_use(ipod, [rel for _, _, files in books.values() for _, rel, _ in files])
    if not dry:
        for bid, (title, folder, files) in books.items():
            # Cover für Rockbox; Dateien, die nicht mehr zum Buch gehören, entfernen
            cover = ipod / folder / "cover.jpg"
            if files and not cover.exists():
                try:
                    atomic_copy(lambda tmp: download(f"/api/items/{bid}/cover", tmp,
                                                     format="jpeg", width=500), cover)
                except (OSError, requests.RequestException):
                    pass
            prev = known.get(bid, {})
            rels = [rel for _, rel, _ in files]
            for rel in prev.get("files", []):
                if not used(rel):
                    remove(rel)
            if prev.get("dir") and prev["dir"] != folder:
                prune_dirs(prev["dir"])
            known[bid] = {"title": title, "dir": folder, "files": rels}
    for bid in stale:
        entry = known.pop(bid)
        for rel in entry["files"]:
            if not used(rel):
                remove(rel)
        if not dry:
            prune_dirs(entry["dir"])
    # pro Buch eine Playlist, damit man es im Auto gezielt starten kann
    write_playlists(ipod, {f"Hörbuch - {title}": [rel for _, rel, _ in files if dry or (ipod / rel).is_file()]
                           for title, _, files in books.values()},
                    state.setdefault("playlists", {}).setdefault("books", []), dry)
    save_state()
    return errors


# ── Podcasts (Pocket Casts) ─────────────────────────────────────────────

class PocketCasts:
    """Inoffizielle Web-Player-API. Das Token wird im State gecacht und nur bei 401 erneuert."""
    API = "https://api.pocketcasts.com"

    def __init__(self, pc_cfg: dict, cache: dict):
        self.cfg, self.cache = pc_cfg, cache
        self.s = requests.Session()

    def login(self):
        r = self.s.post(self.API + "/user/login", timeout=60,
                        json={"email": self.cfg["email"], "password": self.cfg["password"], "scope": "webplayer"})
        if r.status_code in (400, 401):
            raise PermissionError(f"Pocket-Casts-Login abgelehnt (HTTP {r.status_code})")
        r.raise_for_status()
        self.cache["token"] = r.json()["token"]

    def post(self, path: str, body: dict) -> dict:
        for attempt in range(2):
            if not self.cache.get("token"):
                self.login()
            r = self.s.post(self.API + path, json=body, timeout=60,
                            headers={"Authorization": f"Bearer {self.cache['token']}"})
            if r.status_code == 401 and attempt == 0:
                self.cache.pop("token")  # abgelaufen: einmal neu anmelden
                continue
            r.raise_for_status()
            return r.json() if r.content else {}

    def episodes(self, source: str) -> list[dict]:
        """Episoden der Quelle als {uuid, title, url, podcast, published}."""
        if source == "starred":
            eps = self.post("/user/starred", {}).get("episodes", [])
        else:
            data = self.post("/up_next/list", {"version": 2, "model": "webplayer"})
            eps = data.get("episodes", [])
            if isinstance(eps, dict):  # altes Format: order + episodes nach uuid
                eps = [{"uuid": u, **eps.get(u, {})} for u in data.get("order", [])]
        return [{"uuid": e["uuid"], "title": e.get("title", ""), "url": e.get("url", ""),
                 "podcast": e.get("podcast") or e.get("podcastUuid", ""), "published": e.get("published", "")}
                for e in eps]

    def podcast(self, uuid: str) -> dict:
        """Öffentliche Podcastinfos (Titel, Episoden mit Dateigröße), ohne Login."""
        r = self.s.get(f"https://podcast-api.pocketcasts.com/podcast/full/{uuid}", timeout=60)
        r.raise_for_status()
        return r.json().get("podcast", {})

    def artwork(self, uuid: str) -> bytes | None:
        try:
            r = self.s.get(f"https://static.pocketcasts.com/discover/images/400/{uuid}.jpg", timeout=60)
            r.raise_for_status()
            return r.content
        except requests.RequestException:
            return None


def played_from_log(ipod: Path, offsets: dict, by_path: dict) -> tuple[set[str], dict]:
    """Episoden-UUIDs, die laut Rockbox-playback.log (fast) vollständig gespielt wurden.
    Zeilen: timestamp:elapsed(ms):length(ms):/pfad. Rockbox benennt volle Logs in
    playback_NNNN.log um, daher merken wir uns den Stand pro Datei anhand ihrer ersten Zeile."""
    played, new_offsets = set(), dict(offsets)
    for log in sorted((ipod / ".rockbox").glob("playback*.log")):
        data = log.read_bytes()
        key = data.split(b"\n", 1)[0].decode("utf-8", "replace")
        start = offsets.get(key, 0)
        if start > len(data):
            start = 0
        # nur vollständige Zeilen verarbeiten, eine halbe wird beim nächsten Mal gelesen
        end = data.rfind(b"\n", start) + 1 if b"\n" in data[start:] else start
        for line in data[start:end].decode("utf-8", "replace").splitlines():
            parts = line.split(":", 3)
            if line.startswith("#") or len(parts) != 4:
                continue
            try:
                elapsed, length = int(parts[1]), int(parts[2])
            except ValueError:
                continue
            uuid = by_path.get(log_rel(parts[3]))
            if uuid and length and elapsed >= 0.9 * length:
                played.add(uuid)
        new_offsets[key] = end
    return played, new_offsets


def podcast_plays(known: dict, db: dict, seen: dict) -> tuple[set[str], dict[str, int], dict]:
    """Aus der RockWheel-Datenbank: Episoden, die seit dem letzten Sync zu Ende gehört wurden,
    und angefangene mit ihrer Position in Sekunden. Dazu der neue Stand für den State."""
    played, partial, now_seen = set(), {}, {}
    for uuid, v in known.items():
        e = db.get(v["path"].casefold())
        if not e or not e["heard"] or [e["playcount"], e["heard"]] == seen.get(uuid):
            continue
        now_seen[uuid] = [e["playcount"], e["heard"]]
        count_before = seen.get(uuid, [0])[0]
        if e["length"] and (e["elapsed"] >= 0.9 * e["length"] or (not e["elapsed"] and e["playcount"] > count_before)):
            played.add(uuid)
        elif e["elapsed"] >= 30_000:
            partial[uuid] = e["elapsed"] // 1000
    return played, partial, now_seen


def report_podcast_progress(pc: PocketCasts, partial: dict[str, int], known: dict, dry: bool):
    """Position angefangener Episoden an Pocket Casts. Nur vorwärts: Steht die Episode in Pocket Casts
    schon weiter oder ist sie dort gespielt (z. B. am Handy weitergehört), bleibt es dabei."""
    by_podcast = {}
    for uuid in partial:
        by_podcast.setdefault(known[uuid]["podcast"], []).append(uuid)
    for podcast, uuids in by_podcast.items():
        there = {e["uuid"]: e for e in pc.post("/user/podcast/episodes", {"uuid": podcast}).get("episodes", [])}
        for uuid in uuids:
            e, pos = there.get(uuid, {}), partial[uuid]
            if e.get("playingStatus") == 3 or (e.get("playedUpTo") or 0) >= pos:
                continue
            print(f"angehört bis {human_time(pos)}: {known[uuid]['path'][len(PODCAST_DIR) + 1:]}")
            if not dry:
                pc.post("/sync/update_episode", {"uuid": uuid, "podcast": podcast, "position": pos, "status": 2})


def sync_podcasts(pc_cfg: dict, ipod: Path, state: dict, save_state, dry: bool) -> list[str]:
    """Episoden aus Up Next (oder "starred") nach /Podcasts/<Podcast>/<Datum> – <Titel>.<ext> laden.
    Episoden, die nicht mehr in der Quelle sind, werden vom iPod gelöscht. Mit "mark_played"
    werden auf dem iPod fertig gehörte Episoden vorher in Pocket Casts als gespielt markiert."""
    print("\n── Podcasts (Pocket Casts) ──")
    source = pc_cfg.get("source", "up_next")
    if source not in ("up_next", "starred"):
        return [f"Podcasts: unbekannte Quelle {source!r} (up_next oder starred)"]
    known = state["podcasts"]
    cache = state.setdefault("pocketcasts", {})
    pc = PocketCasts(pc_cfg, cache)
    errors = []

    try:
        # Rückweg zuerst, damit gespielte Episoden noch im selben Lauf vom iPod verschwinden
        if pc_cfg.get("mark_played") or pc_cfg.get("progress", True):
            by_path = {v["path"]: uuid for uuid, v in known.items()}
            played, offsets = played_from_log(ipod, cache.get("log", {}), by_path)
            seen = cache.setdefault("played", {})  # Episode -> [Wiedergaben, Hörzeit-Zähler] beim letzten Melden
            db_played, partial, now_seen = podcast_plays(known, rockwheel_db(ipod), seen)
            if pc_cfg.get("mark_played"):
                played |= db_played
                for uuid in sorted(played):
                    print(f"gespielt: {known[uuid]['path'][len(PODCAST_DIR) + 1:]}")
                    if not dry:
                        pc.post("/sync/update_episode", {"uuid": uuid, "podcast": known[uuid]["podcast"], "status": 3})
                if played and source == "up_next" and not dry:
                    pc.post("/up_next/remove", {"version": 2, "uuids": sorted(played)})
            if pc_cfg.get("progress", True):
                report_podcast_progress(pc, {u: p for u, p in partial.items() if u not in played}, known, dry)
            if not dry:
                cache["log"] = offsets
                seen.update(now_seen)
                save_state()
        episodes = [e for e in pc.episodes(source) if e["url"]]
    except PermissionError as e:
        print(f"{e} – Podcasts übersprungen.", file=sys.stderr)
        return [f"Podcasts: {e}"]
    except (OSError, requests.RequestException, ValueError) as e:
        print(f"Pocket Casts nicht erreichbar ({e}) – Podcasts übersprungen.", file=sys.stderr)
        return [f"Podcasts: {e}"]

    # Podcastnamen und Dateigrößen aus den öffentlichen Podcastinfos
    podcasts = {}
    for pid in {e["podcast"] for e in episodes}:
        try:
            podcasts[pid] = pc.podcast(pid)
        except (requests.RequestException, ValueError):
            podcasts[pid] = {}

    # Plan
    wanted = {}
    for e in episodes:
        info = podcasts[e["podcast"]]
        name = info.get("title") or known.get(e["uuid"], {}).get("album") or "Unbekannt"
        size = next((x.get("file_size") or 0 for x in info.get("episodes", []) if x["uuid"] == e["uuid"]), 0)
        ext = Path(urlparse(e["url"]).path).suffix.lower()
        ext = ext if ext in AUDIO_EXT else ".mp3"
        date = e["published"][:10]
        stem = f"{date} – {e['title']}" if date else e["title"]
        rel = "/".join([PODCAST_DIR, safe(name)[:120], safe(stem)[:120] + ext])
        tags = {"title": e["title"], "artist": name, "albumartist": name, "album": name,
                "date": date, "genre": "Podcast"}
        wanted[e["uuid"]] = (e, rel, {k: v for k, v in tags.items() if v}, size)

    todo = [(uuid, *w) for uuid, w in wanted.items()
            if not (ipod / w[1]).is_file() or known.get(uuid, {}).get("path") != w[1]]
    stale = [uuid for uuid in known if uuid not in wanted]
    total = sum(t[4] for t in todo)
    free = shutil.disk_usage(ipod).free
    print(f"Quelle {source!r}: {len(wanted)} Episoden. Zu kopieren: {len(todo)} ({human(total)}), "
          f"zu löschen: {len(stale)}   frei auf iPod: {human(free)}")
    if total > free:
        print("Nicht genug Platz auf dem iPod – Podcasts übersprungen.", file=sys.stderr)
        return errors + ["Podcasts: nicht genug Platz auf dem iPod"]

    def download(url: str, dst: Path):
        fetch(pc.s, url, dst)

    def remove(rel: str):
        p = ipod / rel
        print(f"lösche {rel}")
        if not dry and p.exists():
            p.unlink()
            try:
                if all(x.name == "cover.jpg" for x in p.parent.iterdir()):
                    shutil.rmtree(p.parent)
            except OSError:
                pass

    covers: dict[str, bytes | None] = {}
    with tempfile.TemporaryDirectory(prefix="navipod-") as stage:
        for i, (uuid, e, rel, tags, size) in enumerate(todo, 1):
            print(f"[{i}/{len(todo)}] lade {rel[len(PODCAST_DIR) + 1:]}" + (f" ({human(size)})" if size else ""),
                  flush=True)
            if dry:
                continue
            dst = ipod / rel
            tmp = Path(stage) / ("episode" + dst.suffix)
            try:
                download(e["url"], tmp)
                if e["podcast"] not in covers:
                    covers[e["podcast"]] = pc.artwork(e["podcast"])
                cover = covers[e["podcast"]]
                try:
                    write_tags(tmp, tags, cover, dst.suffix)
                except (mutagen.MutagenError, ValueError) as err:
                    print(f"   Tags nicht geschrieben: {err}", file=sys.stderr)
                atomic_copy(lambda part: shutil.copyfile(tmp, part), dst)
                if cover and not (dst.parent / "cover.jpg").exists():
                    (dst.parent / "cover.jpg").write_bytes(cover)  # Rockbox liest Ordner-Cover
                old = known.get(uuid, {}).get("path")
                known[uuid] = {"path": rel, "podcast": e["podcast"], "album": tags.get("album", "")}
                if old and not in_use(ipod, [v["path"] for v in known.values()])(old):
                    remove(old)
                save_state()
            except (OSError, requests.RequestException) as err:
                if readonly(err):
                    raise
                errors.append(f"{rel}: {err}")
                print(f"   FEHLER: {err}", file=sys.stderr)
            finally:
                tmp.unlink(missing_ok=True)

    used = in_use(ipod, [v["path"] for uuid, v in known.items() if uuid not in stale])
    for uuid in stale:
        if not used(known[uuid]["path"]):
            remove(known[uuid]["path"])
        if not dry:
            del known[uuid]
    # alle Episoden in der Reihenfolge der Quelle, nur was auch auf dem iPod liegt
    write_playlists(ipod, {"Podcasts": [w[1] for uuid, w in wanted.items()
                                        if dry or (uuid in known and (ipod / w[1]).is_file())]},
                    state.setdefault("playlists", {}).setdefault("podcasts", []), dry)
    save_state()
    if todo and not dry:
        print("Tipp: Auf dem iPod Einstellungen → Allgemein → Datenbank → Jetzt aktualisieren.")
    return errors


if __name__ == "__main__":
    try:
        main()
    except OSError as e:
        if not readonly(e):
            raise
        print(f"\nAbgebrochen: Das Dateisystem des iPods ist nur lesbar ({e.filename}).\n"
              "Der Kernel hat einen Fehler im Dateisystem gefunden (dmesg zeigt ihn). Reparieren:\n"
              "  iPod aushängen, dann  sudo fsck.vfat -a -w /dev/sdX2  (Gerät mit lsblk prüfen)\n"
              "Danach neu syncen.", file=sys.stderr)
        sys.exit(SYNC_READONLY)
