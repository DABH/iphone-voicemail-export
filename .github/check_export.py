"""Exercise the installed wheel using disposable synthetic backups."""

import hashlib
import io
import json
import os
import plistlib
import sqlite3
import struct
import subprocess
import sys
from contextlib import closing, redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from iphone_voicemail_export.cli import main


def run(*args, expected=0):
    result = subprocess.run(
        [sys.executable, "-I", "-m", "iphone_voicemail_export", "--json", *args],
        check=False, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=45,
    )
    assert result.returncode == expected, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def keybag(password, class_key):
    def field(tag, value):
        if isinstance(value, int):
            value = struct.pack(">I", value)
        return tag + struct.pack(">I", len(value)) + value

    salt = os.urandom(20)
    first = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 10, 32)
    key = hashlib.pbkdf2_hmac("sha1", first, salt, 10, 32)
    fields = [(b"TYPE", 1), (b"UUID", os.urandom(16)), (b"WRAP", 0),
              (b"DPIC", 10), (b"ITER", 10), (b"DPSL", salt), (b"SALT", salt),
              (b"UUID", os.urandom(16)), (b"CLAS", 1), (b"WRAP", 2),
              (b"WPKY", AES.new(key, AES.MODE_KW).seal(class_key))]
    return b"".join(field(tag, value) for tag, value in fields)


def backup(folder, password=None, incomplete=False):
    folder.mkdir()
    info = {"Last Backup Date": datetime(2024, 1, 1), "Product Type": "iPhone"}
    (folder / "Info.plist").write_bytes(plistlib.dumps(info))
    (folder / "Status.plist").write_bytes(plistlib.dumps({"SnapshotState": "finished"}))
    metadata = {"IsEncrypted": password is not None}
    class_key = os.urandom(32)

    def encrypt(data):
        key = os.urandom(32)
        wrapped = struct.pack("<I", 1) + AES.new(class_key, AES.MODE_KW).seal(key)
        return AES.new(key, AES.MODE_CBC, iv=bytes(16)).encrypt(pad(data, 16)), wrapped

    with closing(sqlite3.connect(":memory:")) as database:
        database.execute("CREATE TABLE voicemail(date INTEGER, duration INTEGER, trashed_date INTEGER)")
        database.execute("INSERT INTO voicemail VALUES (1700000000, 1, 1700000001)")
        if incomplete:
            database.execute("UPDATE voicemail SET duration='unknown', date=9223372036854775807")
        database.commit()
        voicemail = database.serialize()
    audio = b"#!AMR\n" + (b"\x3c" + bytes(31)) * 50
    files = {"Voicemail/voicemail.db": voicemail, "Voicemail/1.amr": audio,
             "Voicemail/Account/voicemail.db": voicemail, "Voicemail/Account/1.amr": audio,
             "SMS/Attachments/voicemail.amr": audio, "Unrelated/file.amr": audio}
    if incomplete:
        files.update({"Voicemail/1.awb": audio, "Voicemail/92.amr": audio})
    with closing(sqlite3.connect(":memory:")) as manifest:
        manifest.execute("CREATE TABLE Files(fileID, domain, relativePath, flags, file)")
        for name, data in files.items():
            source = "Library/" + name
            ident = hashlib.sha1(("HomeDomain-" + source).encode()).hexdigest()
            root = {"Size": len(data), "ProtectionClass": 1}
            objects = ["$null", root]
            if password:
                data, wrapped = encrypt(data)
                objects.append({"NS.data": wrapped})
                root["EncryptionKey"] = plistlib.UID(2)
            root["Digest"] = hashlib.sha1(data).digest()
            record = plistlib.dumps({"$objects": objects, "$top": {"root": plistlib.UID(1)}},
                                    fmt=plistlib.FMT_BINARY)
            manifest.execute("INSERT INTO Files VALUES (?, 'HomeDomain', ?, 1, ?)", (ident, source, record))
            (folder / ident[:2]).mkdir(exist_ok=True)
            (folder / ident[:2] / ident).write_bytes(data)
        manifest.commit()
        data = manifest.serialize()
    if password:
        metadata["BackupKeyBag"] = keybag(password, class_key)
        data, metadata["ManifestKey"] = encrypt(data)
    (folder / "Manifest.plist").write_bytes(plistlib.dumps(metadata))
    (folder / "Manifest.db").write_bytes(data)


def snapshot(folder):
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def check_export(source, output):
    backup(source)
    before = snapshot(source)
    options = ["--backup", source, "--output", output]
    assert run(*options, "--check")["status"] == "ready" and not output.exists()
    assert run("--backup", source, "--output", source / "inside", expected=1)["status"] == "error"
    summary = run(*options)
    assert summary["status"] == "verified" and summary["saved"] == 5
    assert summary["messages"] == summary["trashed"] == summary["secondary"] == summary["additional"] == 1
    assert summary["decoded"] == summary["audio_files"] == 3
    assert len(list((output / "Listen").glob("*_Trash.wav"))) == 1
    for line in (output / "SHA256SUMS.txt").read_text().splitlines():
        digest, name = line.split("  ", 1)
        assert digest == hashlib.sha256((output / name).read_bytes()).hexdigest()
    assert run(*options, expected=1)["status"] == "error"
    partial = output.with_name("partial")
    assert run("--backup", source, "--output", partial, "--export-only")["status"] == "exported"
    (partial / "Originals/Phone/1.amr").unlink()
    result = run("--audit", partial, "--no-wav", expected=2)
    assert result["status"] == "review" and result["unmatched"] == 1
    assert (partial / "unmatched.csv").is_file() and not (partial / "Listen").exists()
    assert snapshot(source) == before


def check_review(source, output):
    backup(source, incomplete=True)
    summary = run("--backup", source, "--output", output, expected=2)
    assert summary["status"] == "review" and summary["messages"] == summary["trashed"] == 1
    assert summary["decoded"] == 5 and summary["unmatched_audio"] == 1
    assert len(list((output / "Listen").glob("*.wav"))) == 2
    assert "Invalid duration" in (output / "verification.txt").read_text()


def check_encrypted(source, output):
    password = os.urandom(16).hex()
    backup(source, password)
    options = ["--backup", str(source), "--output", str(output)]
    assert run(*options, "--check")["encrypted"]
    assert run(*options, "--prompt", "terminal", expected=1)["status"] == "error"
    for answer, expected in [(None, 130), ("wrong", 1), (password, 0)]:
        stream = io.StringIO()
        with patch("iphone_voicemail_export.export.gui_password", return_value=answer), redirect_stdout(stream):
            code = main([*options, "--json", "--prompt", "gui", "--no-wav"])
        assert code == expected and output.exists() == (code == 0)
        assert password not in stream.getvalue()
        if code == 0:
            assert json.loads(stream.getvalue())["status"] == "verified"


with TemporaryDirectory(prefix="voicemail-ci-") as temporary:
    work = Path(temporary)
    check_export(work / "backup", work / "new export")
    check_review(work / "incomplete", work / "review")
    check_encrypted(work / "encrypted", work / "unlocked")
