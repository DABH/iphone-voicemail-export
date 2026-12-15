"""Read a finished local iPhone backup without modifying it or saving its keys."""

import argparse
import csv
import hashlib
import json
import os
import plistlib
import re
import sqlite3
import subprocess
from collections import Counter
from contextlib import closing
from datetime import timezone
from pathlib import Path, PurePosixPath

from iphone_backup_decrypt import utils


def plist(folder, name):
    return plistlib.loads((folder / name).read_bytes())


def backup_time(folder):
    status = plist(folder, "Status.plist")
    info = plist(folder, "Info.plist")
    if status.get("SnapshotState") != "finished" or not info["Product Type"].startswith("iPhone"):
        return None
    return info["Last Backup Date"].replace(tzinfo=timezone.utc).astimezone()


def choose_backup(location):
    if location:
        when = backup_time(location)
        if not when:
            raise SystemExit("Not a finished iPhone backup.")
        return when, location
    roots = [Path.home() / "Apple"]
    if os.name == "nt":
        roots.append(Path(os.environ["APPDATA"]) / "Apple Computer")
    else:
        roots.append(Path.home() / "Library/Application Support")
    options = []
    for root in roots:
        for folder in (root / "MobileSync/Backup").glob("*/Manifest.db"):
            if (folder.parent / "Info.plist").exists() and (folder.parent / "Status.plist").exists():
                when = backup_time(folder.parent)
                if when:
                    options.append((when, folder.parent))
    if not options:
        raise SystemExit("No finished iPhone backups found. Use --backup FOLDER.")
    return max(options)


def unlock(metadata, when):
    if not metadata["IsEncrypted"]:
        return None
    import tkinter as tk
    from tkinter import simpledialog

    bag = utils.BackupKeyBag(metadata["BackupKeyBag"])
    window = tk.Tk()
    window.withdraw()
    window.attributes("-topmost", True)
    message = (f"iPhone backup: {when:%Y-%m-%d at %I:%M %p %Z}\n\n"
               "Enter the local backup encryption password.\n"
               "It stays on this computer and is not saved.\n"
               "Choose Cancel to stop without exporting.")
    try:
        while True:
            password = simpledialog.askstring("iPhone voicemail export", message,
                                              show="*", parent=window)
            if password is None:
                raise SystemExit("Cancelled. No export created.")
            print("Checking the local backup password...", flush=True)
            success = bag.unlock_with_passphrase(password.encode("utf-8"))
            del password
            if success:
                return bag
            message = "Could not unlock the backup. Try again or choose Cancel."
    finally:
        window.destroy()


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
    counts = Counter()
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
        audio = suffix in {".amr", ".awb", ".caf", ".wav", ".aac", ".m4a", ".mp3", ".aiff", ".opus"}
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
            if "voicemail" in name or "facetime" in name or suffix in {".amr", ".awb"} or audio:
                counts[("outside", domain.split("-")[0], suffix[:12])] += 1
                if suffix in {".db", ".sqlite", ".sqlitedb"}:
                    print("Other database:", PurePosixPath(relative).name)
            continue
        counts[(group, domain.split("-")[0], suffix[:12])] += 1
        selected.append((group, file_id, domain, relative, record))
    for category, count in sorted(counts.items()):
        print(*category, count)
    print("FaceTime message store databases:", database.execute("""
        SELECT count(*) FROM Files WHERE relativePath LIKE '%facetime%messagestore%.sqlite%'
    """).fetchone()[0])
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


def export(folder, when, destination):
    metadata = plist(folder, "Manifest.plist")
    bag = unlock(metadata, when)
    print("Reading the backup file list in memory...", flush=True)
    with closing(manifest_db(folder, metadata, bag)) as database:
        selected = select_files(database)
    print(f"Selected {len(selected)} files.", flush=True)
    if not selected:
        raise SystemExit("No voicemail files found.")
    private_folder(destination)
    files = []
    sources = {}
    for group, file_id, domain, relative, record in selected:
        entry = dict(domain=domain, source=relative, group=group)
        files.append(entry)
        try:
            data, expected, check = read_file(folder, file_id, record, bag)
            filename = PurePosixPath(relative).name
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]{0,119}", filename) or Path(filename).is_reserved():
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
                raise IOError("File read-back failed")
            entry.update(path=target.relative_to(destination).as_posix(), size=len(data),
                         expected_size=expected, backup_digest=check, sha256=checksum)
        except Exception as error:
            entry["error"] = type(error).__name__
            print("File extraction error:", entry["error"])
    result = {"backup": when.isoformat(), "files": files}
    with (destination / "inventory.json").open("x", encoding="utf-8") as stream:
        json.dump(result, stream, indent=2)
    problems = sum("error" in item or item["backup_digest"] == "mismatch" for item in files)
    print("Backup digest checks:", dict(Counter(item.get("backup_digest") for item in files)))
    print("Size discrepancies:", sum(item.get("size") != item.get("expected_size") for item in files))
    print(f"Saved {sum('path' in item for item in files)} files; {problems} integrity warnings.")
    print("Output:", destination)
    if problems:
        raise SystemExit(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup", type=Path, help="Folder containing Manifest.db; default: latest iPhone")
    parser.add_argument("--output", type=Path, help="New, non-existing folder for this export")
    args = parser.parse_args()
    when, folder = choose_backup(args.backup)
    parent = Path("C:/Logs") if os.name == "nt" else Path.home()
    destination = args.output or parent / f"iPhone-Voicemails-{when:%Y-%m-%d-%H%M}"
    if destination.exists() or destination.resolve().is_relative_to(folder.resolve()):
        raise SystemExit("Choose a new output folder outside the backup using --output.")
    print("Using finished iPhone backup:", when.isoformat(), flush=True)
    export(folder, when, destination)


if __name__ == "__main__":
    main()
