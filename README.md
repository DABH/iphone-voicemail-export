# iPhone Voicemail Export

Save the voicemails in a **local iPhone backup** as dated WAV files you can
play on your computer. The exporter also keeps the original audio and checks
it against the backup's voicemail databases. It's free and runs locally.

## Quick start

**First, finish a backup on this computer** using Apple Devices or iTunes on
Windows, or Finder on a Mac. An iCloud backup alone won't work. You can
disconnect the phone when the backup finishes.

**Copy the entire block for your computer, paste it into the indicated app,
and press Enter.** It installs [uv](https://docs.astral.sh/uv/getting-started/installation/)
if needed, lets uv set up Python 3.12 and the exporter, then starts your first
export. You don't need to install Python or Git, download this repository,
or choose a package file. Internet access is needed for setup, not for the
export. Your backup and password stay on your computer.

The newest finished iPhone backup is selected automatically. If you have
**multiple phones** or a backup in a custom location, see
[Choose the right backup](#choose-the-right-backup) before running the block.

### Windows

Open **Start**, type **PowerShell** and open it normally (not as administrator).

```powershell
& {
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        powershell -NoProfile -Command "irm https://astral.sh/uv/install.ps1 | iex"
        if ($LASTEXITCODE -ne 0) { return }
        $env:Path = "$HOME\.local\bin;$env:Path"
    }
    uv tool install --managed-python --python 3.12 https://github.com/DABH/iphone-voicemail-export/archive/refs/heads/main.zip
    if ($LASTEXITCODE -eq 0) { & "$(uv tool dir --bin)\iphone-voicemail-export.exe" }
}
```

### Mac or Linux

Open **Terminal**. On a Mac, press **Command + Space**, type **Terminal** and
press Return. Linux users need a local copy of the backup and `curl`.

```sh
(
    set -e
    if ! command -v uv >/dev/null; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
        export PATH="$HOME/.local/bin:$PATH"
    fi
    uv tool install --managed-python --python 3.12 https://github.com/DABH/iphone-voicemail-export/archive/refs/heads/main.zip
    "$(uv tool dir --bin)/iphone-voicemail-export"
)
```

### When it runs

1. If prompted, type your **backup encryption password** into the local
   terminal and press Enter. It's normal for nothing to appear as you type.
   The exporter doesn't save the password. Never paste it into chat.
2. Wait for **Verified** or **Review needed**. Open the printed folder:
   inside `C:\Logs` on Windows or your home folder on Mac and Linux.
3. Open **Listen** to play the recordings, **index.csv** to find a message
   by date, and **verification.txt** to check what was found. The exported
   files are **not encrypted**. Keep the folder private.

**Next time**, open a new PowerShell or Terminal window and run just:

```sh
iphone-voicemail-export
```

<details>
<summary>Already have uv, or just want to install without exporting?</summary>

Install only, from any directory:

```sh
uv tool install --managed-python --python 3.12 https://github.com/DABH/iphone-voicemail-export/archive/refs/heads/main.zip
```

Or run once without permanently installing the command:

```sh
uvx --python 3.12 --from https://github.com/DABH/iphone-voicemail-export/archive/refs/heads/main.zip iphone-voicemail-export
```

If the command isn't on PATH, run `uv tool update-shell` and reopen your
terminal. A **wheel** is a prebuilt Python package file. The commands above
build one automatically from the GitHub ZIP. If someone gave you a trusted
`.whl` instead, replace the ZIP URL with the path to that file. From a source
checkout run `uv tool install .` or `python -m pip install .` in a virtual
environment. Supported [imageio-ffmpeg](https://pypi.org/project/imageio-ffmpeg/)
packages include FFmpeg. If unavailable, install FFmpeg on PATH.

</details>

## Choose the right backup

To install without starting an export, remove the last command **inside**
the quick-start block (the line containing `uv tool dir --bin`). Reopen your
terminal, then run `iphone-voicemail-export --check` to see the selected time, encryption
status and proposed output **without a password or writing an export**.
This checks the manifest header and FFmpeg availability, not the audio or
whether the password is correct. The newest finished iPhone backup wins
across the searched folders. If multiple phones are backed up, pass the
specific folder containing `Manifest.db` with `--backup`.

| Platform | Automatic discovery | Default output parent |
| --- | --- | --- |
| Windows | `%USERPROFILE%\Apple\MobileSync\Backup` and `%APPDATA%\Apple Computer\MobileSync\Backup` | `C:\Logs` |
| macOS | `~/Library/Application Support/MobileSync/Backup` | Home directory |
| Linux | `~/MobileSync/Backup` and `~/Apple/MobileSync/Backup` | Home directory |

On macOS, Finder backup access may require permission for your terminal.
On Linux, point the tool at a copied backup or the output of a compatible
local backup utility. Preserve the whole backup tree, including the plists,
manifest and hashed subfolders. A parent folder of backups also works:

```sh
iphone-voicemail-export --backup "/path/to/backups" --output "/path/to/new export"
```

By default a new dated folder is created, adding a numeric suffix on repeat
runs. An explicit output must not exist and must be outside the backup.
Choose a private local disk, not a shared or cloud-synced folder. Windows uses
a restricted ACL; macOS and Linux request mode 0700. **Output is decrypted**:
it can contain phone numbers, message audio, transcripts and databases.

## What to open

- **Listen/** and **index.csv**: dated playback copies and the primary message
  list, including trashed messages that still have audio. Use `--no-wav` to
  skip WAV creation while still decoding and checking recordings.
- **Originals/**: raw files organized by store, including available transcripts,
  summaries and databases. **other-stores.csv** lists secondary recordings.
  Use hashes to identify copies: row IDs are local to each database.
- **Additional/** and **additional.csv**: other candidates such as voicemail
  attachments or unmatched audio. These aren't necessarily new inbox messages.
  An original recording with no matching database row triggers **Review needed**.
- **verification.txt**: start here if review is needed. **unmatched.csv** lists
  voicemail rows with no matching audio. **deleted-records.csv** lists separate
  historical records, not recovered recordings. Empty reports are omitted.
- **inventory.json** records file provenance, sizes and digest results.
  **SHA256SUMS.txt** covers originals that passed read-back, WAVs and reports.
  Missing or changed originals are flagged instead of silently re-hashed.

Verification checks SQLite integrity, matches numeric audio filenames to
rows per store, decodes audio with FFmpeg, checks durations and verifies
available backup digests. A backup may omit a digest or report a stale
database size. Some Live Voicemails and cloud- or carrier-only messages may
not be in the backup. A separate FaceTime message store needs manual review.
Two files for the same message count as one message, but both are retained
and flagged for review. Compare with the phone before deleting anything.

## Automation

See [AGENTS.md](AGENTS.md) for safe agent usage. Add `--json` for a single
JSON result on stdout; progress goes to stderr. For example, after installation:

```sh
iphone-voicemail-export --check --json
iphone-voicemail-export --json --prompt gui
```

| Exit | Meaning |
| --- | --- |
| 0 | Ready, exported only, or verified; see the JSON `status` |
| 1 | Operation failed; check the error and any partial output |
| 2 | Review warnings or unmatched rows; also used for invalid CLI syntax |
| 130 | Cancelled |

For the old two-step workflow use `--export-only` followed by
`iphone-voicemail-export --audit "path/to/export"`. Audit only trusted exports
created by this tool; an audit won't replace existing reports. The original
Python launchers remain available after installing the project.

## Build and share

CI builds the wheel from the source archive on Windows, macOS and Linux and
exercises the installed CLI against synthetic encrypted and unencrypted
backups. To run the same checks locally, install the built wheel in a fresh
environment, then run `python -I .github/check_export.py`. It never searches
for a real backup or prompts for a password.

Run `uv build` in a clean checkout. Share the small platform-independent
`.whl` from `dist/` or the source archive. Dependencies are installed separately
by the package manager. Never distribute a virtual environment or an export.
This package uses [iphone-backup-decrypt](https://github.com/jsharkey13/iphone_backup_decrypt)
and PyCryptodome. Dependencies and FFmpeg retain their own licenses.

[University of Illinois/NCSA Open Source License](LICENSE) · SPDX: `NCSA`.
