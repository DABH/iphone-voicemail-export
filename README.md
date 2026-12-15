# iPhone voicemail export

Export voicemail from a **finished local iPhone backup** on Windows. The original
backup is read-only. For an encrypted backup, a local dialog asks for its backup
password. The password, decryption keys and decrypted backup manifest are not
saved by the scripts. The scripts do not contact any external service.

## Run from PowerShell

Use 64-bit Python 3.12 with Tk, SQLite and pip. Install FFmpeg and make sure
the command ffmpeg is on PATH for audio verification and WAV copies. Open
PowerShell in this directory:

~~~powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements.txt
$out = Join-Path 'C:\Logs' ('Voicemails-' + (Get-Date -Format yyyy-MM-dd-HHmmss))
.\.venv\Scripts\python.exe -I -B export_voicemail.py --output $out
if ($LASTEXITCODE -eq 0) {
    .\.venv\Scripts\python.exe -I -B audit.py $out --wav
}
~~~

By default the exporter picks the most recent completed iPhone backup by
the date in Info.plist, across the Apple and legacy Apple Computer MobileSync
folders. If more than one phone is backed up, supply --backup with the exact
folder containing Manifest.db. Wait until backups have finished. Do not put
the export inside the backup or this repository.

The output must be a new folder. On Windows the exporter restricts inheritance
and grants access to the current user, SYSTEM and local administrators. The
export is **not encrypted**. Protect it like the phone itself. Never share the
backup, password, reports, recordings or databases when sharing this code.

## Check the results

- Listen contains dated WAV listening copies when --wav is used. These are
  decoded copies, not higher-quality recordings. Originals retains original
  filenames, audio, voicemail databases and available transcripts or summaries,
  grouped by source. Trashed messages with audio are not filtered out.
- index.csv lists primary messages. other-stores.csv lists secondary copies.
  Row numbers are local to each database. Compare SHA-256 hashes rather than
  assuming matching row numbers or counting every copy as a new message.
- Additional can contain other candidate audio, including shared voicemail
  attachments. Check additional.csv for files outside the matched database
  rows. They may be duplicates or unrelated to the Phone inbox.
- deleted-records.csv contains separate historical database entries, **not**
  recovered recordings. IDs in the deleted table can overlap current IDs.
  unmatched.csv, when present, reports voicemail rows without matching audio.
- Read verification.txt. The audit checks SQLite integrity, matches numeric
  audio filenames within each store, decodes the audio with FFmpeg, compares
  lengths and verifies hashes. inventory.json records the backup path, byte
  sizes and digest result for each selected file. Some backups omit digests or
  report a different size for a SQLite file. SHA256SUMS.txt covers the export
  and its reports. An exit status of 2 means review is needed.

## Limits

Designed for modern Manifest.db backups. Some Live Voicemail, iCloud or
carrier-only audio may not be in the local backup. A separate FaceTime
message store, if present, needs manual review. Nonstandard filenames may
not match a database row; retained extras are indexed separately. No deleted
data carving, password recovery, device modification or cloud access is
performed. Verify the dates and counts against the phone before deleting
anything. Use a different output folder for another run.

Decryption uses [iphone-backup-decrypt](https://github.com/jsharkey13/iphone_backup_decrypt)
and PyCryptodome. FFmpeg is a separate installation.
