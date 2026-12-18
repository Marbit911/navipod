#!/usr/bin/env python3
"""ipod_watch: navipod starten, sobald der Rockbox-iPod angedockt wird (Windows und Linux).

Läuft unsichtbar im Hintergrund (Windows: pythonw im Autostart, Linux: systemd-Benutzerdienst),
prüft alle paar Sekunden die Laufwerke, startet beim Andocken einmal den kompletten Sync (und
öffnet dazu ein Terminal, das den Fortschritt live zeigt, siehe SHOW_TERMINAL) und
wirft den iPod danach aus, damit Rockbox den USB-Modus verlässt. Erst nach erneutem Andocken
wird wieder gesynct.

  py ipod_watch.py --install     # Autostart bei der Anmeldung einrichten und Wächter starten
  py ipod_watch.py --uninstall   # Autostart entfernen
  py ipod_watch.py               # Wächter im Vordergrund (zum Testen)

Unter Linux entsprechend ./ipod_watch.py …

Logs: logs/watch.log und logs/sync-<Datum>.log neben diesem Skript.
"""

from __future__ import annotations

import argparse
import os
import string
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG_DIR = HERE / "logs"
POLL = 5          # Sekunden zwischen zwei Laufwerksprüfungen
SETTLE = 5        # Sekunden warten nach dem Erkennen, bis das Laufwerk bereit ist
KEEP_LOGS = 20    # so viele Sync-Logs bleiben liegen
COOLDOWN = 600    # Sekunden nach einem Sync, in denen ein erneutes Erkennen nicht wieder synct
STARTUP_NAME = "navipod-watch.pyw"
UNIT_NAME = "navipod-watch.service"
LEGACY_NAMES = ("plex2ipod-watch", "plex2pod-watch")  # frühere Namen des Wächters
WINDOWS = os.name == "nt"
SYNC_BUSY = 75  # Exit-Code von navipod.py, wenn schon ein Sync läuft
SYNC_READONLY = 74  # Exit-Code von navipod.py, wenn das Dateisystem des iPods nur lesbar ist
SHOW_TERMINAL = True  # beim Sync ein Terminal öffnen, das das Sync-Log live anzeigt
AUTO_EJECT = False    # iPod nach dem Sync automatisch auswerfen


def log(msg: str):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {msg}"
    with open(LOG_DIR / "watch.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")
    if sys.stdout:  # unter pythonw gibt es keine Konsole
        print(line, flush=True)


def notify(title: str, msg: str):
    """Desktop-Benachrichtigung ohne Zusatzpakete (Windows: Toast über PowerShell, Linux: notify-send).
    Fehler werden nur geloggt."""
    if not WINDOWS:
        try:
            subprocess.run(["notify-send", "-a", "navipod", "-i", "multimedia-player", title, msg],
                           capture_output=True, timeout=30, check=True)
        except (OSError, subprocess.SubprocessError) as e:
            log(f"Benachrichtigung fehlgeschlagen: {e}")
        return
    ps = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(
    [Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$t = $xml.GetElementsByTagName('text')
$t.Item(0).AppendChild($xml.CreateTextNode($env:P2I_TITLE)) > $null
$t.Item(1).AppendChild($xml.CreateTextNode($env:P2I_MSG)) > $null
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show(
    [Windows.UI.Notifications.ToastNotification]::new($xml))
"""
    env = dict(os.environ, P2I_TITLE=title, P2I_MSG=msg)
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], env=env,
                       capture_output=True, timeout=30, check=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        log(f"Benachrichtigung fehlgeschlagen: {e}")


def find_drive() -> str | None:
    if not WINDOWS:
        # der Desktop hängt den iPod selbst ein (udisks): /media/<Benutzer>/<Name>
        user = os.environ.get("USER", "")
        for base in (Path("/media") / user, Path("/run/media") / user):
            try:
                for p in sorted(base.iterdir()):
                    if (p / ".rockbox").is_dir():
                        return str(p)
            except OSError:
                pass
        return None
    for letter in string.ascii_uppercase[2:]:  # A:/B: überspringen
        if os.path.isdir(f"{letter}:\\.rockbox"):
            return f"{letter}:"
    return None


def show_log(path: Path, pid: int):
    """Terminalfenster öffnen, das das Sync-Log live mitliest, bis der Sync endet.
    Der Sync selbst läuft unabhängig davon; schließt man das Fenster, geht nichts verloren."""
    if WINDOWS:
        # wie tail -f --pid: lesen, bis der Sync-Prozess beendet und das Log leer gelesen ist
        ps = r"""
$Host.UI.RawUI.WindowTitle = 'navipod'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$p = Get-Process -Id $env:P2I_PID -ErrorAction SilentlyContinue
$fs = [IO.File]::Open($env:P2I_LOG, 'Open', 'Read', 'ReadWrite')
$r = New-Object IO.StreamReader($fs, [Text.Encoding]::UTF8)
while ($true) {
    $done = (-not $p) -or $p.HasExited
    $s = $r.ReadToEnd()
    if ($s) { [Console]::Write($s) } elseif ($done) { break } else { Start-Sleep -Milliseconds 300 }
}
$r.Close()
Write-Host ''
Read-Host 'Sync beendet – Enter schließt das Fenster' > $null
"""
        cmds = [["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps]]
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    else:
        sh = ('tail -n +1 -f --pid="$P2I_PID" "$P2I_LOG"; echo; '
              'read -rp "Sync beendet – Enter schließt das Fenster. "')
        cmds = [["gnome-terminal", "--title=navipod", "--", "bash", "-c", sh],
                ["x-terminal-emulator", "-e", "bash", "-c", sh],
                ["xterm", "-T", "navipod", "-e", "bash", "-c", sh]]
        flags = 0
    env = dict(os.environ, P2I_LOG=str(path), P2I_PID=str(pid))
    # Windows: Ein-/Ausgabe gehören der neuen Konsole, sonst sieht man nichts und Read-Host endet sofort
    io = None if WINDOWS else subprocess.DEVNULL
    for cmd in cmds:
        try:
            subprocess.Popen(cmd, env=env, stdin=io, stdout=io, stderr=io,
                             start_new_session=not WINDOWS, creationflags=flags)
            return
        except OSError:
            continue
    log("Kein Terminal gefunden – Fortschritt nur im Sync-Log")


def run_sync() -> int:
    """navipod komplett laufen lassen, Ausgabe ins Sync-Log."""
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe" and (exe.parent / "pythonw.exe").exists():
        exe = exe.parent / "pythonw.exe"  # kein Konsolenfenster
    path = LOG_DIR / f"sync-{time.strftime('%Y-%m-%d_%H%M%S')}.log"
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    with open(path, "w", encoding="utf-8") as out:
        proc = subprocess.Popen([str(exe), str(HERE / "navipod.py")], cwd=HERE, env=env,
                                stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if SHOW_TERMINAL:
            show_log(path, proc.pid)
        rc = proc.wait()
    for old in sorted(LOG_DIR.glob("sync-*.log"))[:-KEEP_LOGS]:
        old.unlink(missing_ok=True)
    return rc


def eject_linux(mount: str) -> bool:
    """Aushängen und Gerät abschalten (wie „Auswerfen“ in Dateien), über udisks ohne root."""
    def run(*cmd: str) -> subprocess.CompletedProcess:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=120)

    try:
        part = run("findmnt", "-no", "SOURCE", mount).stdout.strip()
        if not part:
            return False
        disk = run("lsblk", "-no", "PKNAME", part).stdout.strip()
        # Aushängen klappt nur, wenn keine Datei mehr offen ist (z. B. Terminal im Ordner): kurz wiederholen
        for _ in range(10):
            r = run("udisksctl", "unmount", "-b", part)
            if r.returncode == 0:
                break
            time.sleep(1)
        else:
            log(f"Aushängen fehlgeschlagen: {r.stderr.strip()}")
            return False
        r = run("udisksctl", "power-off", "-b", f"/dev/{disk}" if disk else part)
        if r.returncode != 0:
            log(f"Abschalten fehlgeschlagen: {r.stderr.strip()}")
        return True  # ausgehängt ist er, abstecken ist damit sicher
    except (OSError, subprocess.SubprocessError) as e:
        log(f"Auswerfen fehlgeschlagen: {e}")
        return False


def eject(drive: str) -> bool:
    """Laufwerk sperren, aushängen und auswerfen (wie „Auswerfen“ im Explorer)."""
    if not WINDOWS:
        return eject_linux(drive)
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                    wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                    wintypes.LPVOID]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    FSCTL_LOCK_VOLUME, FSCTL_DISMOUNT_VOLUME = 0x90018, 0x90020
    IOCTL_STORAGE_MEDIA_REMOVAL, IOCTL_STORAGE_EJECT_MEDIA = 0x2D4804, 0x2D4808

    h = k32.CreateFileW(f"\\\\.\\{drive}", 0xC0000000, 3, None, 3, 0, None)  # lesen+schreiben, geteilt
    if h in (None, wintypes.HANDLE(-1).value):
        return False
    try:
        done = wintypes.DWORD()

        def ioctl(code, buf=None, size=0):
            return k32.DeviceIoControl(h, code, buf, size, None, 0, ctypes.byref(done), None)

        # Sperren klappt nur, wenn keine Datei mehr offen ist (z. B. Explorer-Fenster): kurz wiederholen
        for _ in range(10):
            if ioctl(FSCTL_LOCK_VOLUME):
                break
            time.sleep(1)
        else:
            return False
        ioctl(FSCTL_DISMOUNT_VOLUME)
        allow = ctypes.c_bool(False)
        ioctl(IOCTL_STORAGE_MEDIA_REMOVAL, ctypes.byref(allow), 1)
        return bool(ioctl(IOCTL_STORAGE_EJECT_MEDIA))
    finally:
        k32.CloseHandle(h)


def gone(drive: str, wait: int = 10) -> bool:
    """True, sobald das Laufwerk wirklich verschwunden ist (Auswerfen kann „klappen“, ohne dass es weg ist)."""
    for _ in range(wait):
        if not os.path.isdir(os.path.join(drive + os.sep, ".rockbox")):
            return True
        time.sleep(1)
    return False


def eject_shell(drive: str) -> bool:
    """Ausweichweg über den Explorer (Linux: über gio, wie die Dateiverwaltung)."""
    if not WINDOWS:
        try:
            subprocess.run(["gio", "mount", "-e", drive], capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            pass
        return gone(drive)
    ps = f"(New-Object -ComObject Shell.Application).Namespace(17).ParseName('{drive}').InvokeVerb('Eject')"
    subprocess.call(["powershell", "-NoProfile", "-Command", ps],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return gone(drive)


def single_instance():
    """Nur ein Wächter gleichzeitig; die Sperre hält, solange der Prozess läuft."""
    f = open(LOG_DIR / "watch.lock", "w")
    try:
        if WINDOWS:
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("Wächter läuft schon.")
    return f


def startup_file(name: str = STARTUP_NAME) -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup" / name


def unit_file(name: str = UNIT_NAME) -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "systemd/user" / name


def systemctl(*args: str) -> int:
    return subprocess.call(["systemctl", "--user", *args])


def remove_legacy():
    """Wächter unter früherem Namen abschalten, sonst syncen zwei Wächter gleichzeitig."""
    for name in LEGACY_NAMES:
        if WINDOWS:
            startup_file(name + ".pyw").unlink(missing_ok=True)
        elif unit_file(name + ".service").exists():
            systemctl("disable", "--now", name + ".service")
            unit_file(name + ".service").unlink()
            systemctl("daemon-reload")
            print(f"Alten Dienst {name} entfernt.")


def install_linux():
    # Benutzerdienst: startet mit der Anmeldung, läuft in der Sitzung (Benachrichtigungen, udisks)
    unit_file().parent.mkdir(parents=True, exist_ok=True)
    unit_file().write_text(f"""[Unit]
Description=navipod: Sync beim Andocken des iPods

[Service]
ExecStart="{sys.executable}" "{HERE / 'ipod_watch.py'}"
WorkingDirectory={HERE}
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
""", encoding="utf-8")
    print(f"Dienst eingerichtet: {unit_file()}")
    systemctl("daemon-reload")
    if systemctl("enable", UNIT_NAME) or systemctl("restart", UNIT_NAME):
        sys.exit("Dienst ließ sich nicht starten, siehe: systemctl --user status " + UNIT_NAME)
    print("Wächter läuft. Log: " + str(LOG_DIR / "watch.log"))


def uninstall_linux():
    systemctl("disable", "--now", UNIT_NAME)
    unit_file().unlink(missing_ok=True)
    systemctl("daemon-reload")
    print("Dienst gestoppt und entfernt.")


def install():
    remove_legacy()
    if not WINDOWS:
        return install_linux()
    # .pyw im Autostart-Ordner wird bei der Anmeldung ohne Fenster von pythonw ausgeführt
    startup_file().write_text(f"import runpy\nrunpy.run_path({str(HERE / 'ipod_watch.py')!r}, "
                              f"run_name='__main__')\n", encoding="utf-8")
    print(f"Autostart eingerichtet: {startup_file()}")
    os.startfile(startup_file())
    print("Wächter läuft. Log: " + str(LOG_DIR / "watch.log"))


def main():
    ap = argparse.ArgumentParser(description="navipod beim Andocken des iPods starten.")
    ap.add_argument("--install", action="store_true", help="Autostart einrichten und Wächter starten")
    ap.add_argument("--uninstall", action="store_true", help="Autostart entfernen")
    args = ap.parse_args()
    LOG_DIR.mkdir(exist_ok=True)
    if args.install:
        return install()
    if args.uninstall:
        remove_legacy()
    if args.uninstall and not WINDOWS:
        return uninstall_linux()
    if args.uninstall:
        startup_file().unlink(missing_ok=True)
        return print("Autostart entfernt. Ein laufender Wächter endet bei der nächsten Abmeldung.")

    lock = single_instance()  # noqa: F841 - muss offen bleiben
    log("Wächter gestartet")
    present, last, failed, retried = None, float("-inf"), False, False
    while True:
        drive = find_drive()
        in_cooldown = time.time() - last < COOLDOWN
        if drive and drive != present and in_cooldown and not (failed and not retried):
            # taucht direkt nach dem Auswerfen wieder auf (Dock): nicht gleich nochmal syncen
            log(f"iPod wieder auf {drive}, letzter Sync ist keine {COOLDOWN // 60} Minuten her – übersprungen")
            notify("navipod", f"Sync übersprungen – der letzte ist keine {COOLDOWN // 60} Minuten her.")
        elif drive and drive != present:
            # nach einem Sync mit Fehlern darf innerhalb der Sperre genau ein Wiederholungs-Sync laufen
            retried = in_cooldown
            log(f"iPod erkannt auf {drive}, Sync startet" + (" (Wiederholung nach Fehlern)" if retried else ""))
            notify("navipod", "iPod erkannt – Sync läuft, bitte nicht abstecken.")
            time.sleep(SETTLE)
            try:
                rc = run_sync()
                result = ("Sync fertig" if rc == 0 else
                          "Dateisystem des iPods ist beschädigt und nur lesbar – bitte fsck ausführen"
                          if rc == SYNC_READONLY else f"Sync mit Fehlern beendet (Code {rc})")
                # ein kaputtes Dateisystem repariert auch ein zweiter Lauf nicht
                failed = rc not in (0, SYNC_BUSY, SYNC_READONLY)
            except OSError as e:
                rc, result = None, "Sync konnte nicht starten"
                log(f"{result}: {e}")
                failed = True
            if rc == SYNC_BUSY:
                # ein Sync von Hand läuft noch: nicht auswerfen, sonst bricht er mittendrin ab
                log("Es läuft schon ein Sync von Hand – iPod bleibt eingehängt")
                notify("navipod", "Es läuft schon ein Sync von Hand – bitte danach selbst auswerfen.")
                present = drive
                time.sleep(POLL)
                continue
            if rc is not None:
                log(result if rc == 0 else result + ", siehe Sync-Log")
            last = time.time()
            if not AUTO_EJECT:
                notify("navipod", f"{result}. Bitte iPod von Hand auswerfen.")
            elif (eject(drive) and gone(drive)) or eject_shell(drive):
                log("iPod ausgeworfen")
                notify("navipod", f"{result}. iPod ausgeworfen, du kannst ihn abstecken.")
            else:
                log("Auswerfen fehlgeschlagen, Laufwerk noch da – nächster Sync erst nach Ab- und Anstecken")
                notify("navipod", f"{result}. Auswerfen fehlgeschlagen – bitte von Hand auswerfen "
                                    "und abstecken.")
        present = drive
        time.sleep(POLL)


if __name__ == "__main__":
    main()
