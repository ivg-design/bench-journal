"""The LaunchAgent file decision (scripts/agent_plist.py): written only when its content changes, wrapper kept.

Nothing here talks to launchd: the helper only reads and writes a property list in a temp folder. No test registers
a LaunchAgent, and none runs scripts/install.sh.
"""
import importlib.util
import os
import plistlib
import stat
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "agent_plist.py")
INSTALL = os.path.join(HERE, "..", "scripts", "install.sh")
_spec = importlib.util.spec_from_file_location("agent_plist", SCRIPT)
ap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ap)

LABEL = "com.ivgdesign.bench-journal"
ROOT = "/opt/example/bench-journal"
LOG = "/tmp/example/bench-journal.log"
LAUNCHER = "/Applications/Bench Journal.app/Contents/MacOS/bench-journal-server"
CORE = [LAUNCHER, ROOT + "/.venv/bin/python", ROOT + "/server/app.py"]


@pytest.fixture
def plist(tmp_path):
    return str(tmp_path / "LaunchAgents" / (LABEL + ".plist"))


@pytest.fixture
def wrapper(tmp_path):
    p = tmp_path / "My Launcher.app" / "Contents" / "MacOS" / "run"
    p.parent.mkdir(parents=True)
    p.write_text("#!/bin/sh\nexec \"$@\"\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


def run(plist, launcher=LAUNCHER, env=None, root=ROOT):
    """What install.sh does: the helper as a program, BJ_LAUNCH_WRAPPER from the environment. -> (first line, note, exit)"""
    e = {k: v for k, v in os.environ.items() if k != "BJ_LAUNCH_WRAPPER"}
    if env is not None:
        e["BJ_LAUNCH_WRAPPER"] = env
    r = subprocess.run([sys.executable, SCRIPT, "--plist", plist, "--label", LABEL, "--root", root, "--log", LOG, "--launcher", launcher],
                       capture_output=True, text=True, env=e)
    lines = r.stdout.splitlines()
    return (lines[0] if lines else ""), (lines[1] if len(lines) > 1 else r.stderr.strip()), r.returncode


def load(plist):
    with open(plist, "rb") as f:
        return plistlib.load(f)


def stamp(path):
    st = os.stat(path)
    return st.st_ino, st.st_mtime_ns, open(path, "rb").read()


def test_first_install_writes_the_file(plist):
    assert run(plist) == ("written", "no wrapper", 0)
    d = load(plist)
    assert d["Label"] == LABEL and d["ProgramArguments"] == CORE and d["AssociatedBundleIdentifiers"] == [LABEL]
    assert d["WorkingDirectory"] == ROOT and d["RunAtLoad"] is True and d["KeepAlive"] is True
    assert d["StandardOutPath"] == LOG == d["StandardErrorPath"] and d["EnvironmentVariables"]["PYTHONUNBUFFERED"] == "1"
    assert oct(os.stat(plist).st_mode & 0o777) == "0o644"


def test_server_only_runs_python_directly(plist):
    assert run(plist, launcher="")[0] == "written"
    d = load(plist)
    assert d["ProgramArguments"] == CORE[1:] and "AssociatedBundleIdentifiers" not in d


def test_second_install_leaves_the_file_alone(plist):
    run(plist)
    before = stamp(plist)
    assert run(plist) == ("unchanged", "no wrapper", 0)
    assert stamp(plist) == before          # same file, same bytes, not rewritten


def test_existing_wrapper_is_kept_and_counts_as_unchanged(plist, wrapper):
    """One extra leading executable plus exactly what the script would write: no rewrite."""
    run(plist)
    d = load(plist)
    d["ProgramArguments"] = [wrapper] + d["ProgramArguments"]
    with open(plist, "wb") as f:                      # another tool put its launcher in front, in its own layout
        plistlib.dump(d, f, fmt=plistlib.FMT_BINARY, sort_keys=True)
    before = stamp(plist)
    assert run(plist) == ("unchanged", f"wrapper kept: {wrapper}", 0)
    assert stamp(plist) == before
    assert load(plist)["ProgramArguments"] == [wrapper] + CORE


def test_wrapper_from_the_environment_goes_first(plist, wrapper):
    assert run(plist, env=wrapper) == ("written", f"wrapper {wrapper} (BJ_LAUNCH_WRAPPER)", 0)
    assert load(plist)["ProgramArguments"] == [wrapper] + CORE
    before = stamp(plist)
    assert run(plist, env=wrapper)[0] == "unchanged"   # and installing again is quiet
    assert run(plist)[0] == "unchanged"                # also without the variable: the wrapper in the file is kept
    assert stamp(plist) == before


def test_same_content_in_another_layout_is_unchanged(plist):
    run(plist)
    d = load(plist)
    with open(plist, "wb") as f:
        plistlib.dump(d, f, fmt=plistlib.FMT_BINARY, sort_keys=True)
    before = stamp(plist)
    assert run(plist)[0] == "unchanged" and stamp(plist) == before


def test_empty_variable_removes_a_wrapper(plist, wrapper):
    run(plist, env=wrapper)
    first, note, code = run(plist, env="")
    assert (first, code) == ("written", 0) and "removed" in note
    assert load(plist)["ProgramArguments"] == CORE


def test_explicit_wrapper_replaces_another(plist, wrapper, tmp_path):
    other = tmp_path / "other-run"
    other.write_text("#!/bin/sh\nexec \"$@\"\n")
    other.chmod(0o755)
    run(plist, env=str(other))
    assert run(plist, env=wrapper)[0] == "written"
    assert load(plist)["ProgramArguments"] == [wrapper] + CORE


def test_a_moved_repository_rewrites_the_file_but_keeps_the_wrapper(plist, wrapper):
    run(plist, env=wrapper)
    assert run(plist, root="/somewhere/else/bench-journal") == ("written", f"wrapper kept: {wrapper}", 0)
    d = load(plist)
    assert d["ProgramArguments"] == [wrapper, LAUNCHER, "/somewhere/else/bench-journal/.venv/bin/python", "/somewhere/else/bench-journal/server/app.py"]
    assert d["WorkingDirectory"] == "/somewhere/else/bench-journal"


def test_the_app_installed_later_keeps_the_wrapper(plist, wrapper):
    run(plist, launcher="", env=wrapper)               # server-only install behind a wrapper
    assert run(plist) == ("written", f"wrapper kept: {wrapper}", 0)   # now with the app's launcher
    assert load(plist)["ProgramArguments"] == [wrapper] + CORE


def test_any_other_difference_rewrites_the_file(plist):
    run(plist)
    d = load(plist)
    d["ThrottleInterval"] = 60
    with open(plist, "wb") as f:
        plistlib.dump(d, f)
    assert run(plist)[0] == "written" and load(plist)["ThrottleInterval"] == 5


@pytest.mark.parametrize("bad", ["relative/run", "/no/such/executable", "__FILE_NOT_EXECUTABLE__"])
def test_a_bad_wrapper_is_refused_and_nothing_is_written(plist, tmp_path, bad):
    if bad == "__FILE_NOT_EXECUTABLE__":
        f = tmp_path / "not-executable"
        f.write_text("x")
        bad = str(f)
    first, note, code = run(plist, env=bad)
    assert code == 2 and first == "" and "BJ_LAUNCH_WRAPPER" in note and not os.path.exists(plist)


def test_split_wrapper_only_accepts_one_leading_executable():
    assert ap.split_wrapper(CORE) == (None, CORE)
    assert ap.split_wrapper(["/w/run"] + CORE) == ("/w/run", CORE)
    assert ap.split_wrapper(["/w/run"] + CORE[1:]) == ("/w/run", CORE[1:])
    assert ap.split_wrapper(["/a", "/b"] + CORE)[0] is None           # two in front: not a shape we know
    assert ap.split_wrapper(["/usr/bin/true"]) == (None, ["/usr/bin/true"])
    assert ap.split_wrapper(None) == (None, [])


def test_the_installer_uses_the_helper_and_parses():
    text = open(INSTALL, encoding="utf-8").read()
    assert "scripts/agent_plist.py" in text and "BJ_LAUNCH_WRAPPER" in text
    assert "cmp -s" not in text                       # no byte comparison of the agent file any more
    assert subprocess.run(["bash", "-n", INSTALL]).returncode == 0


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS bundle tools")
def test_icon_only_rebuild_and_failed_signature_preserve_existing_app(tmp_path):
    from pathlib import Path
    root = Path(HERE).parent
    source = tmp_path / "source.app"
    dest = tmp_path / "Bench Journal.app"
    for bundle in (source, dest):
        contents = bundle / "Contents"
        (contents / "Resources").mkdir(parents=True)
        (contents / "MacOS").mkdir()
        (contents / "MacOS/bench-journal").write_text("binary")
        (contents / "Resources/icon.icns").write_text("icon")
        (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": LABEL}))
    script = Path(INSTALL).read_text()
    helpers = script[script.index("build_id()"):script.index('if [ "$SERVER_ONLY" = 0 ]')]
    args = ["bash", "-c", 'set -euo pipefail\nROOT="$1"; APPDIR="$2"; LABEL="$3";\n' + helpers + """
codesign() { return 7; }
original=$(build_id "$4")
echo changed > "$4/Contents/Resources/icon.icns"
updated=$(build_id "$4")
[ "$original" != "$updated" ]
install_bundle "$4" "$updated"
""", "test", root, dest, LABEL, source]
    assert subprocess.run(args).returncode == 7
    assert (dest / "Contents/Resources/icon.icns").read_text() == "icon"
    assert not list(tmp_path.glob(".bench-journal.*"))
