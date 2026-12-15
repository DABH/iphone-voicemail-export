"""Cross-check original voicemail files, database records and audio decoding."""

import csv
import hashlib
import json
import math
import re
import shutil
import sqlite3
import subprocess
import tempfile
import wave
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from . import AUDIO_SUFFIXES


def message_rows(database, verified):
    with tempfile.TemporaryDirectory(dir=database.parent) as work:
        copy = Path(work) / "voicemail.db"
        shutil.copyfile(database, copy)
        for suffix in ("-wal", "-journal"):
            sidecar = database.with_name(database.name + suffix)
            if sidecar in verified:
                shutil.copyfile(sidecar, str(copy) + suffix)
        with closing(sqlite3.connect(copy)) as connection:
            connection.execute("PRAGMA trusted_schema=OFF")
            connection.execute("PRAGMA query_only=ON")
            if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Voicemail database failed integrity check.")
            connection.row_factory = sqlite3.Row
            result = {}
            for table in ("voicemail", "deleted"):
                columns = {column[1].lower() for column in connection.execute(f"PRAGMA table_info({table})")}
                if not columns and table == "deleted":
                    result[table] = []
                    continue
                selected = [key for key in ("date", "duration", "trashed_date", "flags", "sender") if key in columns]
                fields = ", ".join(["rowid AS message_id"] + selected)
                result[table] = [dict(row) for row in connection.execute(
                    f"SELECT {fields} FROM {table} ORDER BY rowid")]
            return result


def decode_audio(ffmpeg, path, wav):
    if not wav:
        return decode_file(ffmpeg, path, None)
    wav.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=wav.parent) as work:
        temporary = Path(work) / "audio.wav"
        status, seconds = decode_file(ffmpeg, path, temporary)
        if status == "ok":
            temporary.rename(wav)
        return status, seconds


def decode_file(ffmpeg, path, wav):
    if not path.stat().st_size:
        return "empty", None
    if not ffmpeg:
        return "not checked", None
    command = [ffmpeg, "-n", "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-progress", "pipe:1",
               "-protocol_whitelist", "file", "-i", path, "-map", "0:a:0", "-map_metadata", "-1"]
    if wav:
        command.extend(["-c:a", "pcm_s16le", wav])
    else:
        command.extend(["-f", "null", "-"])
    try:
        result = subprocess.run(command, check=False, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return "timeout", None
    times = re.findall(rb"out_time_us=(\d+)", result.stdout)
    seconds = int(times[-1]) / 1_000_000 if times else None
    if result.returncode or result.stderr.strip() or not seconds:
        return "decode error", seconds
    if wav:
        try:
            with wave.open(str(wav), "rb") as stream:
                if abs(stream.getnframes() / stream.getframerate() - seconds) > 0.1:
                    return "WAV length mismatch", seconds
        except (wave.Error, EOFError, FileNotFoundError):
            return "invalid WAV output", seconds
    return "ok", seconds


def is_audio(source, content):
    return (source.suffix.lower() in AUDIO_SUFFIXES
            or content.startswith((b"#!AMR", b"caff", b"RIFF", b"fLaC", b"OggS", b"ID3"))
            or content[4:8] == b"ftyp")


def metadata(message, warnings):
    ident = message["message_id"]

    def timestamp(field):
        value = message.get(field)
        if not value:
            return ""
        try:
            if isinstance(value, (int, float)):
                if value <= 0:
                    return ""
                return datetime.fromtimestamp(value, UTC).astimezone().isoformat(timespec="seconds")
        except (ValueError, OSError, OverflowError):
            pass
        warnings.append(f"Invalid {field} for row {ident}; date omitted.")
        return ""

    duration = message.get("duration")
    if duration is not None and (not isinstance(duration, (int, float)) or not math.isfinite(duration) or duration < 0):
        warnings.append(f"Invalid duration for row {ident}; recorded duration omitted.")
        duration = None
    sender = str(message.get("sender") or "")
    if sender.lstrip().startswith(("=", "+", "-", "@")):
        sender = "'" + sender
    return {
        "message_id": ident, "received": timestamp("date"), "trashed": timestamp("trashed_date"),
        "caller": sender, "recorded_seconds": duration, "flags": message.get("flags"),
    }


def write_csv(path, rows):
    if not rows:
        return
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("x", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def read_inventory(folder):
    try:
        inventory = json.loads((folder / "inventory.json").read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("Unreadable inventory.json. Use an intact export.") from error
    valid = (isinstance(inventory, dict) and isinstance(inventory.get("backup"), str)
             and isinstance(inventory.get("files"), list))
    if not valid:
        raise ValueError("Invalid inventory.json. Use an intact export.")
    for entry in inventory["files"]:
        if not isinstance(entry, dict) or not all(isinstance(entry.get(key), str) for key in ("source", "group")):
            raise ValueError("Invalid file entry in inventory.json.")
        if "error" not in entry and (not isinstance(entry.get("path"), str)
                                     or not {"size", "expected_size", "sha256", "backup_digest"} <= entry.keys()):
            raise ValueError("Incomplete file entry in inventory.json.")
    return inventory


def audit(folder, make_wav, ffmpeg):
    folder = folder.resolve()
    inventory = read_inventory(folder)
    reports = ("index.csv", "other-stores.csv", "additional.csv", "deleted-records.csv",
               "unmatched.csv", "Listen", "verification.txt", "SHA256SUMS.txt")
    if any((folder / name).exists() for name in reports):
        raise ValueError("This export has already been audited. No files overwritten.")
    verified = {}
    database_paths = []
    databases = {}
    deleted = []
    recordings = []
    warnings = []
    notes = []
    checks = Counter()
    other = Counter()
    for entry in inventory["files"]:
        source = PurePosixPath(entry["source"])
        if "error" in entry:
            warnings.append(f"Not extracted: {source.name} ({entry['error']})")
            continue
        path = (folder / entry["path"]).resolve()
        if not path.is_relative_to(folder):
            raise ValueError("Inventory path points outside the export.")
        try:
            with path.open("rb") as stream:
                size = path.stat().st_size
                checksum = hashlib.file_digest(stream, "sha256").hexdigest()
                stream.seek(0)
                header = stream.read(12)
        except OSError as error:
            warnings.append(f"Cannot read {entry['path']}: {type(error).__name__}")
            continue
        if size != entry["size"] or checksum != entry["sha256"]:
            warnings.append(f"Read-back mismatch: {entry['path']}")
            continue
        verified[path] = checksum
        checks[entry["backup_digest"]] += 1
        if entry["backup_digest"] == "mismatch":
            warnings.append(f"Backup digest mismatch: {entry['path']}")
        database_file = source.name.lower() == "voicemail.db"
        if size != entry["expected_size"]:
            note = (f"{entry['path']}: manifest size {entry['expected_size']}, "
                    f"exported size {size} bytes.")
            if database_file and entry["backup_digest"] in {"stored bytes", "plaintext"}:
                notes.append(note)
            else:
                warnings.append(note)
        if database_file:
            database_paths.append(path)
        elif is_audio(source, header):
            recordings.append((entry, path, source.stem))
        else:
            other[source.suffix.lower()] += 1
    for path in database_paths:
        try:
            tables = message_rows(path, verified)
            databases[path.parent] = {row["message_id"]: metadata(row, warnings) for row in tables["voicemail"]}
            deleted.extend(dict(store=path.parent.name, **metadata(row, warnings)) for row in tables["deleted"])
        except (ValueError, sqlite3.DatabaseError) as error:
            warnings.append(f"Database read failed: {error}")
    if not databases:
        warnings.append("No readable voicemail database.")
    primary = folder / "Originals" / "Phone"
    if primary not in databases and databases:
        primary = next(iter(databases))
    rows = []
    copies = []
    additional = []
    matches = Counter()
    unmatched_audio = 0
    primary_hashes = Counter()
    source_hashes = {}
    for entry, path, stem in recordings:
        parent = path.parent
        message = databases.get(parent, {}).get(int(stem)) if stem.isdecimal() else None
        row = dict(store=parent.name, **(message or {}))
        wav = None
        if message:
            match = (parent, message["message_id"])
            matches[match] += 1
            if matches[match] > 1:
                warnings.append(f"Multiple recordings for {parent.name} row {message['message_id']}.")
            source_hashes.setdefault(parent, Counter())[entry["sha256"]] += 1
            if parent == primary:
                primary_hashes[entry["sha256"]] += 1
                if make_wav:
                    date = row["received"][:19].replace(":", "-").replace("T", "_")
                    suffix = "_Trash" if row["trashed"] else ""
                    if matches[match] > 1:
                        suffix += f"_copy-{matches[match]}"
                    wav = folder / "Listen" / f"{date}_ID-{message['message_id']}{suffix}.wav"
        elif entry["group"] == "Originals":
            unmatched_audio += 1
            warnings.append(f"No database row for original audio: {entry['path']}. See additional.csv.")
        status, seconds = decode_audio(ffmpeg, path, wav)
        if status != "ok":
            warnings.append(f"{entry['path']}: {status}")
        if message and seconds and message["recorded_seconds"] and abs(seconds - message["recorded_seconds"]) > 2:
            warnings.append(f"{entry['path']}: duration differs by over two seconds.")
        row.update(original=entry["path"], decoded_seconds=seconds, decode=status, sha256=entry["sha256"])
        if wav and status == "ok":
            row["playable"] = wav.relative_to(folder).as_posix()
        if not message:
            additional.append(row)
        elif parent == primary:
            rows.append(row)
        else:
            copies.append(row)
    missing = []
    for parent, messages in databases.items():
        for ident, message in messages.items():
            if (parent, ident) not in matches:
                missing.append(dict(store=parent.name, **message))
    if not recordings:
        warnings.append("No recordings found.")
    if any(entry["group"] == "MessageStore" for entry in inventory["files"]):
        warnings.append("The separate FaceTime message store is not covered by the voicemail.db row check.")
    for parent, hashes in source_hashes.items():
        if parent != primary:
            count = sum((hashes & primary_hashes).values())
            notes.append(f"{parent.name}: {count}/{sum(hashes.values())} recordings identical to Phone by SHA-256.")
            if hashes - primary_hashes:
                warnings.append(f"{parent.name}: see other-stores.csv for audio not in the main set.")
    for name, records in (("index", rows), ("other-stores", copies), ("additional", additional),
                          ("deleted-records", deleted), ("unmatched", missing)):
        write_csv(folder / f"{name}.csv", sorted(records, key=lambda row: row.get("received", "")))
    decoded = sum(row["decode"] == "ok" for row in rows + copies + additional)
    messages = len({row["message_id"] for row in rows})
    trashed = len({row["message_id"] for row in rows if row["trashed"]})
    report = [
        f"iPhone backup: {inventory['backup']}",
        f"Files saved / selected: {sum('path' in entry for entry in inventory['files'])} / {len(inventory['files'])}",
        f"Backup digest checks: {dict(checks)}",
        f"Audio files decoded / total (including copies): {decoded} / {len(recordings)}",
        f"Voicemail databases checked: {len(databases)}",
        f"Voicemail rows matched / total: {len(matches)} / {sum(len(records) for records in databases.values())}",
        f"Main messages: {messages} ({trashed} marked trashed, included)",
        f"Additional files outside these rows: {len(additional)}",
        f"Of these, original recordings without a matching row: {unmatched_audio}",
        f"Rows without matching audio: {len(missing)}",
        f"Separate deleted-table records: {len(deleted)} (metadata only; IDs may be reused)",
        f"Other files by extension: {dict(other)}",
        f"Warnings: {len(warnings)}",
        "Scope: the selected local backup only, not the phone, iCloud or the carrier.",
    ]
    with (folder / "verification.txt").open("x", encoding="utf-8") as stream:
        stream.write("\n".join(report + notes + warnings) + "\n")
    generated = [folder / "inventory.json", folder / "verification.txt"]
    generated.extend(folder / name for name in reports if name.endswith(".csv") and (folder / name).is_file())
    generated.extend(folder / row["playable"] for row in rows if "playable" in row)
    for path in generated:
        with path.open("rb") as stream:
            verified[path] = hashlib.file_digest(stream, "sha256").hexdigest()
    with (folder / "SHA256SUMS.txt").open("x", encoding="utf-8") as manifest:
        for path, checksum in sorted(verified.items()):
            manifest.write(f"{checksum}  {path.relative_to(folder).as_posix()}\n")
    return {
        "messages": messages, "trashed": trashed, "secondary": len(copies), "additional": len(additional),
        "audio_files": len(recordings), "decoded": decoded, "unmatched": len(missing),
        "unmatched_audio": unmatched_audio, "deleted_records": len(deleted), "warnings": len(warnings),
    }
