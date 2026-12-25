#!/usr/bin/env python3
"""The server's LaunchAgent file: what it should say, and whether the one on disk already says it.

install.sh calls this. It never talks to launchd: it reads one property list, writes it only when its content
has to change, and prints what it did. That keeps a repeated install quiet (no new registration, so no new
"background item added" notification) and makes the decision testable without registering anything.

    agent_plist.py --plist FILE --label LABEL --root DIR --log FILE [--launcher FILE]

First line of output: `unchanged` (the file already says the same; nothing was written) or `written`.
Second line: one sentence for the person running the installer.

The agent runs:  [wrapper] [launcher] ROOT/.venv/bin/python ROOT/server/app.py

  launcher  the small launcher inside "Bench Journal.app" (--launcher). macOS names a background item after the
            app that contains its program, so the item is then listed as "Bench Journal".
  wrapper   one more executable in front, for people who start their background services through a launcher
            they signed themselves. It must run the arguments it is given.
              BJ_LAUNCH_WRAPPER=/path/to/executable   use this wrapper
              BJ_LAUNCH_WRAPPER=                      (set, but empty) no wrapper: remove one that is there
              not set                                 keep a wrapper that is already in the file

The comparison is by content, not by bytes: a file that another tool has rewritten in another layout, with the
same content, counts as unchanged.
"""
import argparse
import os
import plistlib
import sys

PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin"
LAUNCHER_NAME = "bench-journal-server"


def core_args(root, launcher=None):
    """The part of ProgramArguments that is ours."""
    return ([launcher] if launcher else []) + [os.path.join(root, ".venv", "bin", "python"), os.path.join(root, "server", "app.py")]


def split_wrapper(args):
    """(wrapper, ours) for an existing ProgramArguments list.

    Ours starts at the launcher, or at a venv Python that is followed by .../server/app.py. Exactly one
    executable in front of that is a wrapper. Anything else is not a shape this script knows: no wrapper."""
    args = list(args or [])
    for i, a in enumerate(args):
        ours = os.path.basename(str(a)) == LAUNCHER_NAME or (
            str(a).endswith("/bin/python") and i + 1 < len(args) and str(args[i + 1]).endswith("/server/app.py"))
        if ours:
            return (args[0] if i == 1 else None), args[i:]
    return None, args


def desired(label, root, log, launcher=None, wrapper=None):
    d = {"Label": label, "ProgramArguments": ([wrapper] if wrapper else []) + core_args(root, launcher)}
    if launcher:
        d["AssociatedBundleIdentifiers"] = [label]
    d.update({
        "WorkingDirectory": root,
        "EnvironmentVariables": {"PATH": PATH, "PYTHONUNBUFFERED": "1"},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 5,
        "ProcessType": "Interactive",
        "StandardOutPath": log,
        "StandardErrorPath": log,
    })
    return d


def read(path):
    try:
        with open(path, "rb") as f:
            return plistlib.load(f)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None


def decide(plist, label, root, log, launcher=None, env=None):
    """(changed, want, note). `env` is the value of BJ_LAUNCH_WRAPPER, or None when it is not set."""
    old = read(plist)
    kept = split_wrapper(old.get("ProgramArguments"))[0] if isinstance(old, dict) else None
    if env:
        wrapper, note = env, f"wrapper {env} (BJ_LAUNCH_WRAPPER)"
    elif env == "":
        wrapper, note = None, "no wrapper (BJ_LAUNCH_WRAPPER is empty)" + (f": {kept} removed" if kept else "")
    elif kept:
        wrapper, note = kept, f"wrapper kept: {kept}"
    else:
        wrapper, note = None, "no wrapper"
    want = desired(label, root, log, launcher or None, wrapper)
    return old != want, want, note


def write(plist, want):
    os.makedirs(os.path.dirname(plist), exist_ok=True)
    tmp = plist + ".new"
    with open(tmp, "wb") as f:
        plistlib.dump(want, f, fmt=plistlib.FMT_XML, sort_keys=False)
    os.chmod(tmp, 0o644)
    os.replace(tmp, plist)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write the Bench Journal LaunchAgent file if its content has to change.")
    ap.add_argument("--plist", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--root", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--launcher", default="", help="the launcher inside the app; empty for a server-only install")
    a = ap.parse_args(argv)
    env = os.environ.get("BJ_LAUNCH_WRAPPER")
    if env:
        env = os.path.expanduser(env)
        if not (os.path.isabs(env) and os.path.isfile(env) and os.access(env, os.X_OK)):
            print(f"BJ_LAUNCH_WRAPPER must be the full path of an executable file: {env}", file=sys.stderr)
            return 2
    changed, want, note = decide(a.plist, a.label, a.root, a.log, a.launcher or None, env)
    if changed:
        write(a.plist, want)
    print("written" if changed else "unchanged")
    print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
