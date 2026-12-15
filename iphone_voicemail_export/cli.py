"""Export and verify voicemail from a finished local iPhone backup."""

import argparse
import json
import os
import plistlib
import sqlite3
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

from imageio_ffmpeg import get_ffmpeg_exe

from .audit import audit
from .export import choose_backup, export, plist


def arguments(argv):
    parser = argparse.ArgumentParser(prog="iphone-voicemail-export", description=__doc__)
    parser.add_argument("--version", action="version", version=version("iphone-voicemail-export"))
    parser.add_argument("--backup", type=Path, help="backup folder or parent of backups (default: newest finished iPhone)")
    parser.add_argument("--output", type=Path, help="new folder outside the backup (default: dated folder)")
    parser.add_argument("--prompt", choices=("auto", "terminal", "gui"), default="auto",
                        help="masked local password entry; auto prefers an interactive terminal")
    parser.add_argument("--no-wav", action="store_true", help="verify audio without creating WAV copies")
    parser.add_argument("--json", action="store_true", help="print a machine-readable summary")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="check backup selection and prerequisites without exporting")
    mode.add_argument("--export-only", action="store_true", help="save originals without running the audit")
    mode.add_argument("--audit", type=Path, metavar="FOLDER", help="verify a previously unaudited export")
    return parser.parse_args(argv)


def audio_tool():
    try:
        executable = get_ffmpeg_exe()
        subprocess.run([executable, "-version"], check=True, capture_output=True, timeout=15)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        raise RuntimeError("Cannot start FFmpeg. Install FFmpeg on PATH or use --export-only.") from error
    return executable


def destination_for(when, folder, output):
    if output is None:
        parent = Path("C:/Logs") if os.name == "nt" else Path.home()
        base = parent / f"iPhone-Voicemails-{when:%Y-%m-%d-%H%M}"
        output = base
        counter = 1
        while output.exists() or output.is_symlink():
            counter += 1
            output = base.with_name(f"{base.name}-{counter}")
    output = output.expanduser()
    if output.exists() or output.is_symlink() or output.resolve().is_relative_to(folder):
        raise ValueError("Choose a new output folder outside the backup using --output.")
    return output.resolve()


def run(args, result):
    if args.audit:
        if args.output or args.backup:
            raise ValueError("--audit takes an existing export, not --backup or --output.")
        output = args.audit.expanduser().resolve()
        if not (output / "inventory.json").is_file() or (output / "Manifest.db").exists():
            raise ValueError("Expected an unaudited export containing inventory.json.")
        result["output"] = str(output)
        ffmpeg = audio_tool()
    else:
        if not hasattr(sqlite3.Connection, "deserialize"):
            raise RuntimeError("Use a Python build with SQLite deserialize support, e.g. uv's Python 3.12.")
        when, folder = choose_backup(args.backup)
        metadata = plist(folder, "Manifest.plist")
        if any(folder.glob("Manifest.db-*")):
            raise ValueError("Wait for the backup to finish; a manifest sidecar is present.")
        with (folder / "Manifest.db").open("rb") as stream:
            header = stream.read(16)
        if len(header) < 16 or (not metadata["IsEncrypted"] and header != b"SQLite format 3\0"):
            raise ValueError("This backup has an incomplete or invalid manifest.")
        if metadata["IsEncrypted"] and not (metadata.get("BackupKeyBag") and metadata.get("ManifestKey")):
            raise ValueError("This encrypted backup is missing encryption metadata.")
        output = destination_for(when, folder, args.output)
        result.update(backup=when.isoformat(), encrypted=metadata["IsEncrypted"], output=str(output))
        if not args.export_only:
            ffmpeg = audio_tool()
        if args.check:
            return "ready"
        print(f"Backup: {when.isoformat()}\nOutput: {output}", file=sys.stderr, flush=True)
        result.update(export(folder, when, output, metadata, args.prompt))
        if args.export_only:
            return "review" if result["integrity_warnings"] else "exported"
    print("Verifying files and audio...", file=sys.stderr, flush=True)
    result.update(audit(output, not args.no_wav, ffmpeg))
    return "review" if result["warnings"] or result["unmatched"] else "verified"


def display(result):
    status = result["status"]
    if status in {"cancelled", "error"}:
        print(result["error"], file=sys.stderr)
    elif status == "ready":
        print(f"Backup: {result['backup']} (encrypted: {result['encrypted']})")
        print(f"Planned output: {result['output']}\nReady. No files written.")
    elif "messages" in result:
        print(f"Primary messages: {result['messages']} ({result['trashed']} in Trash). "
              f"Additional audio: {result['additional']}.")
        print(f"Decoded {result['decoded']}/{result['audio_files']} files including copies. "
              f"Warnings: {result['warnings']}.")
        print(f"Rows without audio: {result['unmatched']}. "
              f"Original recordings without a matching row: {result['unmatched_audio']}.")
        print(f"Separate deleted records (metadata only): {result['deleted_records']}.")
        print(f"{'Review needed' if status == 'review' else 'Verified'}: {result['output']}")
        print("See verification.txt. Only the local backup was checked, not the phone or iCloud.")
    else:
        print(f"Saved {result['saved']}/{result['selected']} originals. "
              f"Integrity warnings: {result['integrity_warnings']}. Audio not audited.")


def main(argv=None):
    args = arguments(argv)
    result = {}
    try:
        result["status"] = run(args, result)
    except KeyboardInterrupt:
        result.update(status="cancelled", error="Cancelled. Any partial output has been left in place.")
    except PermissionError:
        result.update(status="error", error="Access denied. Check backup read permissions and output location.")
    except (ValueError, RuntimeError) as error:
        result.update(status="error", error=str(error))
    except (OSError, sqlite3.Error, plistlib.InvalidFileException, KeyError, subprocess.SubprocessError) as error:
        result.update(status="error", error=f"{type(error).__name__}: check the backup, output folder and disk space.")
    if args.json:
        print(json.dumps(result))
    else:
        display(result)
    return {"error": 1, "review": 2, "cancelled": 130}.get(result["status"], 0)
