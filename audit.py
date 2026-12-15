"""Compatibility entry point for the old two-step workflow."""

import argparse

from iphone_voicemail_export.cli import main

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder")
    parser.add_argument("--wav", action="store_true")
    args = parser.parse_args()
    raise SystemExit(main(["--audit", args.folder] + ([] if args.wav else ["--no-wav"])))
