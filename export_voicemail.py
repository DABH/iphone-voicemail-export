"""Compatibility entry point. Install the project first with pip install ."""

import sys

from iphone_voicemail_export.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["--export-only", *sys.argv[1:]]))
