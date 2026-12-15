# Agent instructions

## Running the exporter

- Work on the user's computer with their consent, using a finished local
  iPhone backup. The device does not need to be connected. Never change the
  backup, device settings or backup encryption.
- With uv, preflight without a checkout or Git:
  `uvx --python 3.12 --from https://github.com/DABH/iphone-voicemail-export/archive/refs/heads/main.zip iphone-voicemail-export --check --json`.
  Replace `refs/heads/main` with a reviewed commit SHA to pin a revision.
  From a checkout use `uvx --from . iphone-voicemail-export --check --json`;
  if already installed use `iphone-voicemail-export --check --json`.
  For setup without uv, see the README's install-only guidance. The default
  quick-start blocks also start a real export, not just a preflight.
- Confirm the chosen date and destination. If several phones share the machine,
  use `--backup "folder containing Manifest.db"` for the intended phone. Use
  `--output "new folder"` outside the backup, repository and synced locations.
  Repeat those options for the actual export. The check writes no output files
  and does not verify the password or message count.
- Remove `--check` from the same command for the full export.
  For an encrypted backup **the user** enters the password locally. If your
  terminal isn't directly controlled by the user, add `--prompt gui` on a desktop
  with Tk. Otherwise give the command to the user to run in their own terminal
  with `--prompt terminal`. Never request or accept a password in chat, flags,
  environment variables, files or piped stdin. Do not capture the prompt.
- Parse stdout as JSON, not progress on stderr. Check both exit code and
  `status`: 0 / `verified` means the audit ran. Neither `ready` nor `exported`
  implies verification. For 2 / `review`, inspect aggregate counts and
  `verification.txt`. Exit 1 is failure; 130 is cancellation. Invalid flags
  can return 2 with usage text instead of JSON. Keep partial output intact.
- Report the folder, primary count, trashed subset, additional candidates,
  unmatched rows (`unmatched`), original audio without a row (`unmatched_audio`),
  decode counts and limitations. Secondary stores may be copies.
  Deleted-table records are not recordings. Do not promise completeness beyond
  this backup. Never print callers, transcripts, device IDs or audio; do not
  upload, publish, compress or remove personal files without a specific request.

## Maintaining the code

- Package metadata, dependencies and entry point live in `pyproject.toml`.
  Edit `iphone_voicemail_export/`; keep the two root launchers compatible.
- Keep backup reads local, decrypted manifests in memory and exports private.
  Keep unmatched audio and duplicate sources. Fail visibly on partial results.
- Validate with synthetic data only. Use `uv build`, run the built wheel's
  `--version` and `--help`, and exercise encrypted and plaintext fixtures
  when changing extraction. Run `python -I .github/check_export.py` with the
  wheel installed to check overwrite protection, decryption and review exit codes.
- Inspect wheel and source archive contents before sharing. Do not commit
  backups, exports, fixture data, keys, logs, virtual environments or builds.
  Preserve the NCSA license. Never change repository visibility or publish a
  release without the owner's request.
