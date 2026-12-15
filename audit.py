"""Cross-check original voicemail files, database records and audio decoding."""

import argparse
import csv
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import tempfile
import wave
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath


def message_rows(database):
    with tempfile.TemporaryDirectory(dir=database.parent) as work:
        copy = Path(work) / "voicemail.db"
        shutil.copyfile(database, copy)
        for suffix in ("-wal", "-journal"):
            sidecar = database.with_name(database.name + suffix)
            if sidecar.is_file():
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
    if not path.stat().st_size:
        return "empty", None
    if not ffmpeg:
        return "not checked", None
    command = [ffmpeg, "-n", "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-progress", "pipe:1",
               "-protocol_whitelist", "file", "-i", path, "-map", "0:a:0", "-map_metadata", "-1"]
    if wav:
        wav.parent.mkdir(exist_ok=True)
        command.extend(["-c:a", "pcm_s16le", wav])
    else:
        command.extend(["-f", "null", "-"])
    try:
        result = subprocess.run(command, capture_output=True, timeout=120)
    except subprocess.TimeoutExpired:
        return "timeout", None
    times = re.findall(rb"out_time_us=(\d+)", result.stdout)
    seconds = int(times[-1]) / 1_000_000 if times else None
    if result.returncode or result.stderr.strip() or not seconds:
        return "decode error", seconds
    if wav:
        with wave.open(str(wav), "rb") as stream:
            if abs(stream.getnframes() / stream.getframerate() - seconds) > 0.1:
                return "WAV length mismatch", seconds
    return "ok", seconds


def is_audio(source, content):
    return (source.suffix.lower() in {".amr", ".awb", ".m4a", ".wav", ".caf", ".mp3", ".aac",
                                      ".aif", ".aiff", ".ogg", ".opus", ".flac"}
            or content.startswith((b"#!AMR", b"caff", b"RIFF", b"fLaC", b"OggS", b"ID3"))
            or content[4:8] == b"ftyp")


def timestamp(value):
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value, timezone.utc).astimezone().isoformat(timespec="seconds")
    return ""


def metadata(message):
    sender = str(message.get("sender") or "")
    if sender.lstrip().startswith(("=", "+", "-", "@")):
        sender = "'" + sender
    return dict(message_id=message["message_id"], received=timestamp(message.get("date")),
                trashed=timestamp(message.get("trashed_date")), caller=sender,
                recorded_seconds=message.get("duration"), flags=message.get("flags"))


def write_csv(path, rows):
    if not rows:
        return
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("x", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def audit(folder, make_wav):
    inventory = json.loads((folder / "inventory.json").read_text(encoding="utf-8"))
    ffmpeg = shutil.which("ffmpeg")
    if make_wav and not ffmpeg:
        raise SystemExit("Install FFmpeg before using --wav.")
    if any((folder / name).exists() for name in ("index.csv", "Listen", "verification.txt")):
        raise SystemExit("This export has already been audited. No files overwritten.")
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
        if not path.is_relative_to(folder.resolve()):
            raise ValueError("Inventory path points outside the export.")
        content = path.read_bytes()
        if len(content) != entry["size"] or hashlib.sha256(content).hexdigest() != entry["sha256"]:
            warnings.append(f"Read-back mismatch: {entry['path']}")
            continue
        checks[entry["backup_digest"]] += 1
        if entry["backup_digest"] == "mismatch":
            warnings.append(f"Backup digest mismatch: {entry['path']}")
        database_file = source.name.lower() == "voicemail.db"
        if len(content) != entry["expected_size"]:
            note = (f"{entry['path']}: manifest size {entry['expected_size']}, "
                    f"exported size {len(content)} bytes.")
            if database_file and entry["backup_digest"] in {"stored bytes", "plaintext"}:
                notes.append(note)
            else:
                warnings.append(note)
        if database_file:
            try:
                tables = message_rows(path)
                databases[path.parent] = {row["message_id"]: row for row in tables["voicemail"]}
                deleted.extend(dict(store=path.parent.name, **metadata(row)) for row in tables["deleted"])
            except (ValueError, sqlite3.DatabaseError) as error:
                warnings.append(f"Database read failed: {error}")
        elif is_audio(source, content):
            recordings.append((entry, path, source.stem))
        else:
            other[source.suffix.lower()] += 1
    if not databases:
        warnings.append("No readable voicemail database.")
    primary = folder.resolve() / "Originals" / "Phone"
    if primary not in databases and databases:
        primary = next(iter(databases))
    rows = []
    copies = []
    additional = []
    matches = set()
    primary_hashes = Counter()
    source_hashes = {}
    for entry, path, stem in recordings:
        parent = path.parent
        message = databases.get(parent, {}).get(int(stem)) if stem.isdecimal() else None
        row = dict(store=parent.name, **metadata(message)) if message else dict(store=parent.name)
        wav = None
        if message:
            match = (parent, message["message_id"])
            if match in matches:
                warnings.append(f"Multiple recordings for {parent.name} row {message['message_id']}.")
            matches.add(match)
            source_hashes.setdefault(parent, Counter())[entry["sha256"]] += 1
            if parent == primary:
                primary_hashes[entry["sha256"]] += 1
                if make_wav:
                    date = row["received"][:19].replace(":", "-").replace("T", "_")
                    suffix = "_Trash" if row["trashed"] else ""
                    wav = folder / "Listen" / f"{date}_ID-{message['message_id']}{suffix}.wav"
        status, seconds = decode_audio(ffmpeg, path, wav)
        if status != "ok":
            warnings.append(f"{entry['path']}: {status}")
        if message and seconds and message.get("duration") and abs(seconds - message["duration"]) > 2:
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
                missing.append(dict(store=parent.name, **metadata(message)))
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
    report = [
        f"iPhone backup: {inventory['backup']}",
        f"Files saved / selected: {sum('path' in entry for entry in inventory['files'])} / {len(inventory['files'])}",
        f"Backup digest checks: {dict(checks)}",
        f"Audio files decoded / total (including copies): {sum(row['decode']=='ok' for row in rows+copies+additional)} / {len(recordings)}",
        f"Voicemail databases checked: {len(databases)}",
        f"Voicemail rows matched / total: {len(matches)} / {sum(len(records) for records in databases.values())}",
        f"Main messages: {len(rows)} ({sum(bool(row['trashed']) for row in rows)} marked trashed, included)",
        f"Additional files outside these rows: {len(additional)}",
        f"Rows without matching audio: {len(missing)}",
        f"Separate deleted-table records: {len(deleted)} (metadata only; IDs may be reused)",
        f"Other files by extension: {dict(other)}",
        f"Warnings: {len(warnings)}",
        "Scope: the selected local backup only, not the phone, iCloud or the carrier.",
    ]
    print("\n".join(report + notes))
    (folder / "verification.txt").write_text("\n".join(report + notes + warnings) + "\n", encoding="utf-8")
    with (folder / "SHA256SUMS.txt").open("x", encoding="utf-8") as manifest:
        for path in sorted(folder.rglob("*")):
            if path.is_file() and path.name != "SHA256SUMS.txt":
                manifest.write(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(folder).as_posix()}\n")
    return 2 if missing or warnings else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--wav", action="store_true", help="Create dated WAV listening copies of primary rows")
    args = parser.parse_args()
    raise SystemExit(audit(args.folder, args.wav))
