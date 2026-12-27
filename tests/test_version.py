"""Keep the server, packaged app and user-visible changes on one build number."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tomllib

import pytest

from scripts.bump_version import FIELDS, VERSION_PATTERN, bump

ROOT = Path(__file__).resolve().parents[1]


def version_at(root):
    def read(name):
        return (root / name).read_text(encoding="utf-8")

    version = re.search(r'^VERSION = "([^"]+)"$', read("server/app.py"), re.M)[1]
    assert re.fullmatch(VERSION_PATTERN, version)
    assert json.loads(read("desktop/package.json"))["version"] == version
    npm = json.loads(read("desktop/package-lock.json"))
    assert npm["version"] == npm["packages"][""]["version"] == version
    assert json.loads(read("desktop/src-tauri/tauri.conf.json"))["version"] == version
    assert tomllib.loads(read("desktop/src-tauri/Cargo.toml"))["package"]["version"] == version
    packages = tomllib.loads(read("desktop/src-tauri/Cargo.lock"))["package"]
    assert [p["version"] for p in packages if p["name"] == "bench-journal"] == [version]
    entry = read("CHANGELOG.md").split("## [Unreleased]\n", 1)[1].strip().split("\n## ", 1)[0]
    assert re.match(rf"## {re.escape(version)} - \d{{4}}-\d{{2}}-\d{{2}}\n", entry)
    assert re.search(r"^- \S", entry, re.M)
    return version


def test_build_version():
    version = version_at(ROOT)
    base = os.environ.get("BJ_VERSION_BASE")
    if not base or not re.fullmatch("[0-9a-f]{40}", base) or base == "0" * 40:
        return

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True)

    changed = git("diff", "--name-only", base, "--", "bin", "checklist", "desktop", "server", "static",
                  "requirements.lock", "scripts/install.sh", "scripts/agent_plist.py", "scripts/bench-journal-server")
    if changed:
        old = re.search(r'^VERSION = "([^"]+)"$', git("show", base + ":server/app.py"), re.M)[1]
        assert tuple(map(int, version.split("."))) > tuple(map(int, old.split("."))), (
            "App changes require a version bump and changelog entry. Run scripts/bump_version.py."
        )


def test_bump_version(tmp_path):
    for name in [*FIELDS, "CHANGELOG.md"]:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    old = version_at(tmp_path)
    major, minor, patch = old.split(".")
    new = f"{major}.{minor}.{int(patch) + 1}"
    bump(tmp_path, new, "Verify the next build.")
    assert version_at(tmp_path) == new
    for invalid in [old, new, "01.2.3", "latest"]:
        with pytest.raises(ValueError):
            bump(tmp_path, invalid, "Invalid change")
    assert version_at(tmp_path) == new
