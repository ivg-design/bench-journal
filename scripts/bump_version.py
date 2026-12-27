#!/usr/bin/env python3
"""Update the app version and add a dated changelog entry for one build."""
import argparse
import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_PATTERN = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
# Match only the application, never a dependency with the same version.
FIELDS = {
    "server/app.py": r'^VERSION = "',
    "desktop/package.json": r'^  "version": "',
    "desktop/package-lock.json": r'^      "name": "bench-journal-desktop",\n      "version": "|^  "version": "',
    "desktop/src-tauri/Cargo.toml": r'^version = "',
    "desktop/src-tauri/Cargo.lock": r'^name = "bench-journal"\nversion = "',
    "desktop/src-tauri/tauri.conf.json": r'^  "version": "',
}


def bump(root, version, note):
    if not re.fullmatch(VERSION_PATTERN, version) or not note.strip() or len(note.splitlines()) != 1:
        raise ValueError("provide a numeric X.Y.Z version and a one-line changelog entry")
    changes = {}
    for name, prefix in FIELDS.items():
        path = root / name
        old = path.read_text(encoding="utf-8")
        pattern = re.compile(rf'({prefix})({VERSION_PATTERN})"', re.MULTILINE)
        matches = pattern.findall(old)
        if len(matches) != (2 if name.endswith("package-lock.json") else 1):
            raise ValueError(f"unexpected version fields in {name}")
        if name == "server/app.py" and tuple(map(int, version.split("."))) <= tuple(map(int, matches[0][1].split("."))):
            raise ValueError("choose a higher version than " + matches[0][1])
        changes[path] = pattern.sub(rf'\g<1>{version}"', old)

    log = root / "CHANGELOG.md"
    heading = "## [Unreleased]\n"
    original = log.read_text(encoding="utf-8")
    if original.count(heading) != 1:
        raise ValueError("expected one Unreleased heading")
    entry = f"\n## {version} - {date.today().isoformat()}\n### Changed\n- {note.strip()}\n"
    changes[log] = original.replace(heading, heading + entry)
    for path, content in changes.items():
        path.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("note")
    args = parser.parse_args()
    try:
        bump(ROOT, args.version, args.note)
    except ValueError as exc:
        parser.error(str(exc))
