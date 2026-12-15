"""Read a finished local iPhone backup without modifying it or saving its keys."""

import csv
import getpass
import hashlib
import json
import os
import plistlib
import re
import sqlite3
import subprocess
import sys
import warnings
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from xml.parsers.expat import ExpatError

from iphone_backup_decrypt import utils

from . import AUDIO_SUFFIXES


def plist(folder, name):
    return plistlib.loads((folder / name).read_bytes())


def backup_time(folder):
    status = plist(folder, "Status.plist")
    info = plist(folder, "Info.plist")
    if status.get("SnapshotState") != "finished" or not info.get("Product Type", "").startswith("iPhone"):
        return None
    date = info.get("Last Backup Date")
    if not isinstance(date, datetime):
        return None
    return date.replace(tzinfo=UTC).astimezone()


def backup_roots():
    home = Path.home()
    if os.name == "nt":
        yield home / "Apple/MobileSync/Backup"
        if os.environ.get("APPDATA"):
            yield Path(os.environ["APPDATA"]) / "Apple Computer/MobileSync/Backup"
    elif sys.platform == "darwin":
        yield home / "Library/Application Support/MobileSync/Backup"
    else:
        yield home / "MobileSync/Backup"
        yield home / "Apple/MobileSync/Backup"


def choose_backup(location):
    if location:
        location = location.expanduser().resolve()
        if not location.is_dir():
            raise ValueError("Backup folder not found. Use --backup with a local folder.")
        if (location / "Manifest.db").is_file():
            when = backup_time(location)
            if not when:
                raise ValueError("Not a finished iPhone backup.")
            return when, location
    roots = [location] if location else backup_roots()
    options = []
    for root in roots:
        try:
            candidates = list(root.iterdir())
        except FileNotFoundError:
            continue
        for folder in candidates:
            if not folder.is_dir() or not (folder / "Manifest.db").is_file():
                continue
            try:
                when = backup_time(folder)
            except (FileNotFoundError, plistlib.InvalidFileException):
                continue
            if when:
                options.append((when, folder.resolve()))
    if not options:
        raise ValueError("No finished iPhone backup found. Use --backup with the folder containing Manifest.db.")
    return max(options)


def interactive_input():
    if sys.stdin is None or not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    import ctypes
    import msvcrt

    handle = ctypes.c_void_p(msvcrt.get_osfhandle(sys.stdin.fileno()))
    mode = ctypes.c_ulong()
    return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))


def terminal_password():
    if not interactive_input():
        raise RuntimeError("An interactive terminal is required. Run locally or use --prompt gui.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass("Local iPhone backup password: ")
        except (getpass.GetPassWarning, EOFError) as error:
            raise RuntimeError("Cannot read a masked password. Use --prompt gui.") from error


def gui_password(when):
    try:
        import tkinter as tk
        from tkinter import simpledialog
    except ImportError as error:
        raise RuntimeError("Tk is unavailable. Run locally with --prompt terminal.") from error
    try:
        window = tk.Tk()
    except tk.TclError as error:
        raise RuntimeError("Cannot open a password window. Run locally with --prompt terminal.") from error
    try:
        window.withdraw()
        message = (f"iPhone backup: {when:%Y-%m-%d at %I:%M %p %Z}\n\n"
                   "Enter the local backup encryption password.\n"
                   "It stays on this computer and is not saved.")
        return simpledialog.askstring("iPhone voicemail export", message, show="*", parent=window)
    finally:
        window.destroy()


def unlock(metadata, when, prompt):
    if not metadata["IsEncrypted"]:
        return None
    if prompt == "auto":
        prompt = "terminal" if interactive_input() else "gui"
    password = terminal_password() if prompt == "terminal" else gui_password(when)
    if password is None:
        raise KeyboardInterrupt
    bag = utils.BackupKeyBag(metadata["BackupKeyBag"])
    if not bag.unlock_with_passphrase(password.encode("utf-8")):
        raise ValueError("Backup password not accepted. No output created. Run again to retry.")
    return bag


def decrypt(data, key):
    return utils.remove_cbc_padding(utils.aes_decrypt_cbc(data=data, key=key))


def manifest_db(folder, metadata, bag):
    source = folder / "Manifest.db"
    if any(folder.glob("Manifest.db-*")):
        raise RuntimeError("Manifest sidecar detected. Wait for the backup to finish.")
    data = source.read_bytes()
    if bag:
        wrapped = metadata["ManifestKey"]
        key = bag.unwrap_key_for_class(int.from_bytes(wrapped[:4], "little"), wrapped[4:])
        data = decrypt(data, key)
    if not data.startswith(b"SQLite format 3\0"):
        raise ValueError("Not a SQLite manifest.")
    database = sqlite3.connect(":memory:")
    database.deserialize(data[:18] + b"\x01\x01" + data[20:])
    database.execute("PRAGMA trusted_schema=OFF")
    database.execute("PRAGMA query_only=ON")
    database.execute("PRAGMA temp_store=MEMORY")
    if database.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("Manifest integrity check failed.")
    return database


def private_folder(destination):
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    if os.name == "nt":
        system = Path(os.environ["SystemRoot"]) / "System32"
        identity = subprocess.check_output([system / "whoami.exe", "/user", "/fo", "csv", "/nh"])
        sid = next(csv.reader([identity.decode(errors="replace")]))[-1]
        if not re.fullmatch(r"S-1-[0-9-]+", sid):
            raise RuntimeError("Could not determine the current user's Windows SID.")
        subprocess.run([system / "icacls.exe", destination, "/inheritance:r", "/grant:r",
                        f"*{sid}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F"],
                       check=True, stdout=subprocess.DEVNULL)


def select_files(database):
    selected = []
    query = """
        SELECT fileID, domain, relativePath, file FROM Files
        WHERE flags=1 AND (
            domain LIKE '%voicemail%' OR domain LIKE '%facetime%' OR domain LIKE '%mobilephone%' OR
            relativePath LIKE '%voicemail%' OR relativePath LIKE '%facetime%' OR
            relativePath LIKE '%.amr' OR relativePath LIKE '%.awb' OR
            relativePath LIKE '%vvm/%' OR relativePath LIKE '%CallServices/%' OR
            relativePath LIKE '%callhistory%/%' OR relativePath LIKE '%/telephony/%'
        ) ORDER BY domain, relativePath
    """
    for file_id, domain, relative, record in database.execute(query):
        name = (domain + "/" + relative).lower()
        suffix = PurePosixPath(relative).suffix.lower()
        audio = suffix in AUDIO_SUFFIXES
        if "/voicemail/" in name or "/voicemails/" in name or "/vvm/" in name:
            if name.endswith(("com.apple.voicemail.imap.parameters.plist",
                              "com.apple.voicemail.imap.plist", "/vmlanguagefrequencymap")):
                continue
            group = "Originals"
        elif "facetimemessagestore" in name and suffix not in {".mov", ".mp4", ".m4v", ".plist"}:
            group = "MessageStore"
        elif audio and ("voicemail" in name or "facetime" in name or "callservices" in name
                        or "callhistory" in name or "/telephony/" in name or "mobilephone" in name):
            group = "Additional"
        elif "voicemail.db" in name:
            group = "Originals"
        else:
            continue
        selected.append((group, file_id, domain, relative, record))
    return selected


def read_file(folder, file_id, record, bag):
    location = Path(utils.backup_file_path(str(folder), file_id))
    stored = location.read_bytes()
    data = stored
    details = utils.FilePlist(record)
    if bag and details.encryption_key:
        key = bag.unwrap_key_for_class(details.protection_class, details.encryption_key)
        data = decrypt(data, key) if data else data
    elif bag and data:
        raise ValueError("Missing file key")
    archive = details.plist
    root = archive["$objects"][archive["$top"]["root"].data]
    digest = root.get("Digest")
    if isinstance(digest, plistlib.UID):
        digest = archive["$objects"][digest.data]
    if isinstance(digest, dict):
        digest = digest.get("NS.data")
    check = "unavailable"
    if isinstance(digest, bytes) and len(digest) == 20:
        if hashlib.sha1(stored).digest() == digest:
            check = "stored bytes"
        elif hashlib.sha1(data).digest() == digest:
            check = "plaintext"
        else:
            check = "mismatch"
    return data, details.filesize, check


def export(folder, when, destination, metadata, prompt):
    bag = unlock(metadata, when, prompt)
    with closing(manifest_db(folder, metadata, bag)) as database:
        selected = select_files(database)
    if not selected:
        raise ValueError("No voicemail files found in this backup.")
    private_folder(destination)
    files = []
    sources = {}
    for group, file_id, domain, relative, record in selected:
        entry = {"domain": domain, "source": relative, "group": group}
        files.append(entry)
        try:
            data, expected, check = read_file(folder, file_id, record, bag)
            filename = PurePosixPath(relative).name
            reserved = re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)", filename)
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,119}", filename) or reserved:
                filename = file_id + ".bin"
            directory = destination / group
            if group == "Originals":
                parent = PurePosixPath(relative).parent.as_posix()
                if domain == "HomeDomain" and parent.lower() == "library/voicemail":
                    directory /= "Phone"
                else:
                    number = sources.setdefault((domain, parent), len(sources) + 1)
                    directory /= f"Source-{number:02}"
            target = directory / filename
            if target.exists():
                target = target.with_name(file_id + "-" + filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(data)
            checksum = hashlib.sha256(data).hexdigest()
            if hashlib.sha256(target.read_bytes()).hexdigest() != checksum:
                raise OSError("File read-back failed")
            entry.update(path=target.relative_to(destination).as_posix(), size=len(data),
                         expected_size=expected, backup_digest=check, sha256=checksum)
        except (OSError, LookupError, ValueError, TypeError, AttributeError, OverflowError, ExpatError,
                plistlib.InvalidFileException) as error:
            entry["error"] = type(error).__name__
    result = {"backup": when.isoformat(), "files": files}
    with (destination / "inventory.json").open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
    problems = sum("error" in item or item["backup_digest"] == "mismatch" for item in files)
    return {"selected": len(files), "saved": sum("path" in item for item in files), "integrity_warnings": problems}
