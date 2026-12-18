# navipod

Syncs a Navidrome music library to a Rockbox iPod, optionally along with audiobooks from Audiobookshelf and podcasts from Pocket Casts.
The metadata comes from Navidrome and is written into the files on the iPod during the sync.

- `navipod.py`: the script
- `config.json`: Navidrome address and login, path to a local copy of the music folder, ABS and Pocket Casts access if used (confidential, do not share)
- `/.navipod.json` on the iPod: which files came from the script (music, books, podcasts), the Pocket Casts token and how far the Rockbox logs have been read

## Setting up Navidrome

In `config.json`:

```
"server_url": "https://navidrome.example.com",
"user": "<user>", "password": "<password>",
"local_roots": {"/music/Music": ["/home/<user>/Music", "D:\\Music"]}
```

- `library` is optional: name or ID of a Navidrome library. Without it, all libraries are synced.
- Playlists and smart playlists (`.nsp`) both come from Navidrome. Navidrome evaluates smart playlists itself.
- The user needs the download permission in Navidrome (the default).
- **Local copy:** Through the API, Navidrome normally reports made-up paths. For `local_roots` to work, enable "Report Real Path" for the player `navipod` under *Players* in Navidrome after the first run. The key in `local_roots` is the music folder as Navidrome sees it (here `/music/Music`). Each value is one path or a list of paths; the first one that exists wins, so the same `config.json` works on Linux and Windows. Without a local copy the script downloads everything from Navidrome, which also works, just slower.
- Covers are always embedded as JPEG (Rockbox cannot read PNG), which requires Pillow.

### Migrating from plex2ipod

On the first run, `/.plex2ipod.json` (or `/.plex2pod.json`) on the iPod is renamed to `/.navipod.json`. Tracks already at the same path are mapped to their Navidrome ID and not copied again. Their tags stay the ones from Plex until something changes in Navidrome. To align them right away, run `--retag` once (which copies every file again). Tracks without a match in Navidrome stay on the iPod until you sync once with `--delete`. Plays already reported to Plex are not reported to Navidrome again.

## Usage (terminal in this folder)

```
./navipod.py -n              # dry run, only shows what would happen
./navipod.py                 # sync everything (music, audiobooks, podcasts)
./navipod.py -p "Fav"        # only certain Navidrome playlists (can be repeated)
./navipod.py --delete        # delete tracks that are no longer in Navidrome
./navipod.py --prune         # delete music under /Music that did not come from the script
./navipod.py --retag         # rewrite the tags of all tracks
./navipod.py --only books    # only audiobooks (or --only music, --only podcasts)
```

Audiobooks and podcasts only run if their section is present in `config.json`.

## Reporting plays (scrobbling to Navidrome and Last.fm)

Rockbox writes every playback to `/.rockbox/playback.log` (enable the playback log in the playback settings; `/.rockbox/config.cfg` then contains `play log: on`).
On every music sync the script reads the new lines and reports each played track.
The Rockbox Last.fm plugin and its `/.scrobbler.log` are not needed for this (since Rockbox 4.0 the plugin only writes on demand).

**RockWheel** does not write a `playback.log`; with the Last.fm log enabled it writes every playback directly to `/.scrobbler.log`. The script reads both logs; a playback that appears in both counts only once.

- Reported are tracks that were played at least halfway and are longer than 30 seconds. Skipped tracks do not count. In `.scrobbler.log` the rating decides (`L` listened, `S` skipped).
- Tracks are matched by file path: the script knows which file belongs to which Navidrome track. `.scrobbler.log` has no paths, so there they are matched by artist, album and title.
- Podcasts and audiobooks also appear in the log and are ignored. Played files that are no longer on the iPod or did not come from Navidrome are listed once and not reported.
- What has been reported is stored in the state, separately for Navidrome and Last.fm. So nothing is reported twice, even if you do export from the plugin at some point. The logs themselves are left untouched.
- In a dry run (`-n`) the script only shows what would be reported.
- To turn it off completely: `"scrobble": false` in `config.json`.

**Navidrome:** The play count goes up, and "last played" is the listening time from the log.
If Last.fm (or ListenBrainz) is connected in Navidrome, Navidrome forwards the plays itself.
In that case leave out the `lastfm` section in `config.json`, otherwise every track arrives at Last.fm twice.

**Last.fm:** The script sends the tracks itself, with the listening time from the log. In `config.json`:

```
"lastfm": {"api_key": "<API key>", "api_secret": "<Shared secret>"}
```

You get both at https://www.last.fm/api/accounts. Then, once, with the iPod connected:

```
./navipod.py --lastfm-login    # open the address in the browser, allow access, press Enter
```

- The session key is then stored in `/.navipod.json` on the iPod, so it also works on Windows.
- The listening time is taken from the iPod's clock. If it lies in the future or more than about two weeks in the past (e.g. the clock was never set), Last.fm rejects it. Such tracks are queued right before the time of the sync.
- Without a login the log simply waits. After `--lastfm-login`, the next sync submits everything.

## Audiobooks from Audiobookshelf

All books in the ABS collection "iPod" end up under `/Audiobooks/<author>/<title>/`.
In `config.json`:

```
"audiobookshelf": {"server_url": "https://abs.example.com", "token": "<API key>", "collection": "iPod"}
```

`collection` is optional (default "iPod"). API key: Audiobookshelf → Settings → API Keys.

How the sync works:

- The audio files are copied unchanged (original names, no new tags), in the order from ABS. Files excluded in ABS are skipped.
- A file is only copied if it is missing or its size does not match. An interrupted sync simply continues next time.
- The book cover is placed as `cover.jpg` in the book folder so Rockbox shows it.
- Remove a book from the collection → the next sync deletes it from the iPod, along with empty author folders. Only what `/.navipod.json` lists as coming from the script is deleted.
- If the author or title changes in ABS, the book moves to the new folder and the old one is cleaned up.
- If the collection is missing, audiobooks are skipped. The same happens if there is not enough space, which then counts as an error.

Rockbox: Settings → Playback Settings → Auto-Resume → Custom: `/Audiobooks/`.

### Reporting listening progress to Audiobookshelf

Before copying, the script reads RockWheel's database (`/.rockbox/database_idx.tcd`). It stores, per file,
how long it has been listened to in total, when it was last played and where playback resumes.
From that, one listening session per book and day is sent to ABS, just like the mobile app does after offline listening:

- The listening time counts in the ABS statistics (total, per day, per book).
- The progress in the book is taken over, but only if it is newer than the one in ABS. If you kept listening
  on your phone in between, your progress is not reset. At the end of the book, ABS marks it as finished
  according to its library settings.
- Only what was added since the last sync is reported (tracked in the state). The first time, everything
  RockWheel has counted so far is reported.
- RockWheel only records listening time and date once a chapter has been played to the end. For the chapter
  in progress the position counts; the date is then the time RockWheel last wrote the database.
- In a dry run (`-n`) the script only shows what would be reported. To turn it off: `"progress": false` in the
  `audiobookshelf` section.
- The format of the RockWheel database is undocumented (reverse-engineered for RockWheel 2.2.1). If the
  script does not recognize it, it reports nothing and says so.

## Podcasts from Pocket Casts

All episodes in "Up Next" (or alternatively the starred episodes) end up as the
original file under `/Podcasts/<podcast>/<YYYY-MM-DD> – <episode title>.<ext>`.
In `config.json`:

```
"pocketcasts": {"email": "<email>", "password": "<password>", "source": "up_next", "mark_played": true}
```

`source` is optional: `up_next` (default) or `starred`. `mark_played` and `progress` are optional, see below.

How the sync works:

- The file comes directly from the podcast host. It is tagged like this: title = episode title, artist/album = podcast name, date, genre "Podcast", plus the podcast cover (also as `cover.jpg` in the folder).
- An episode that is no longer in the source (played or removed) is deleted from the iPod on the next sync. Again, only what came from the script.
- Pocket Casts has no official API. The script uses the unofficial web player API, which can change at any time.
- After the first login, the token is stored in `/.navipod.json` on the iPod and only fetched again when it expires.

### Reporting plays to Pocket Casts

The script reads RockWheel's database (see audiobooks) and, if present, Rockbox's `/.rockbox/playback.log`.

- **Finished** (`"mark_played": true`): Episodes played to the end (in `playback.log`: at least
  90 %) are marked as played in Pocket Casts and (with `up_next`) removed from Up Next. In the same
  run they then also disappear from the iPod. With `starred` the star stays, so the episode remains
  on the iPod until you remove the star.
- **Started** (on by default, turn off with `"progress": false`): The position is reported to Pocket Casts
  so the app continues from there. Forward only: if the episode is already further along in Pocket Casts
  or marked as played there, that stays. Less than 30 seconds does not count.
- What has been reported is stored in the state, so nothing is processed twice.
- Pocket Casts' listening statistics cannot be filled through the API.

## In the car (dock connector, e.g. Audi MMI)

Through the dock connector, the car stereo asks RockWheel for artists, albums, audiobooks and podcasts.
RockWheel only answers the playlists correctly (like Rockbox, `apps/iap/iap-lingo4.c`): artists and
albums only show the current playlist, audiobooks and podcasts are empty. That is why the script also creates:

- one playlist `Audiobook - <title>` per audiobook, with all files in the order from ABS
- one playlist `Podcasts` with all episodes on the iPod, in Up Next order

If a book is removed from the collection, its playlist disappears on the next sync. Only playlists the
script wrote itself (listed in the state) are deleted.

## Windows: automatically when docking

`ipod_watch.py` runs invisibly in the background. As soon as the iPod (e.g. in its dock) shows up as a drive,
it runs the full sync once (music, audiobooks, podcasts). Afterwards you eject the iPod
manually. With `AUTO_EJECT = True` in `ipod_watch.py` the watcher ejects it itself; Rockbox then leaves
USB mode, and the iPod just charges and is ready to play.

Setup (once, command prompt):

```
git clone https://github.com/Marbit911/navipod.git
cd navipod
py -m pip install requests mutagen pillow
(copy config.json here from the Linux machine)
py navipod.py -n               # dry run with the iPod docked
py ipod_watch.py --install     # set up autostart and start the watcher
```

- `--install` puts `navipod-watch.pyw` into the startup folder (`shell:startup`) and removes an old `plex2ipod-watch.pyw` or `plex2pod-watch.pyw`. From then on the watcher starts at every login. `py ipod_watch.py --uninstall` removes it again.
- Logs are in `logs\`: `watch.log` (detected, finished, ejected) and one `sync-<date>.log` per sync (the last 20).
- During the sync a notification appears along with a window that shows the progress live. After the sync, Enter closes the window. If you do not want a window, set `SHOW_TERMINAL = False` in `ipod_watch.py`.
- It syncs once per docking. If the iPod shows up again within 10 minutes after a sync, the sync is skipped.
- If `AUTO_EJECT` is on and the iPod cannot be ejected (e.g. because an Explorer window is open on it), this is noted in `watch.log`. Then just eject it manually.
- The state lives on the iPod, so Linux and Windows can take turns.

## Linux (Ubuntu): automatically when docking

The same watcher runs on Linux as a systemd user service. As soon as the desktop mounts the iPod,
the full sync runs once. With `AUTO_EJECT = True` the iPod is unmounted and powered off afterwards.

```
./ipod_watch.py --install      # set up and start the service (from then on at every login)
./ipod_watch.py --uninstall    # stop and remove the service
systemctl --user status navipod-watch.service
```

- Logs, notifications, once per docking and the 10-minute cooldown work as on Windows.
- The iPod can only be ejected when nothing accesses it anymore. An open file manager window or a terminal in the iPod folder blocks it. This is then noted in `watch.log`, and you eject it manually.
- `--install` removes an old `plex2ipod-watch.service` or `plex2pod-watch.service`.
- After changes to `ipod_watch.py`: `systemctl --user restart navipod-watch.service`.

## Afterwards

On the iPod: Settings → General Settings → Database → Update Now.

Requirements: Python 3 with `requests`, `mutagen` and `pillow`.
