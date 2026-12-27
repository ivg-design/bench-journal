"""Bench Journal configuration.

Order of precedence: environment variables (BJ_*) > config file > defaults.
Config dir: ~/Library/Application Support/Bench Journal/ (config.json, settings.json, calibrations.json, checklists/).
No personal paths are built in; everything user-specific lives in the config file.

config.json keys (all optional):
  sessions_dir   where sessions are recorded           default ~/Bench Sessions
  report_dir     where "Export report" writes          default <sessions_dir>/reports  (a project's own reports/ when one is active)
  user_name      the name the UI's own actions carry    default "user"
  checklist      path of the checklist JSON to use      default: first *.json in <config dir>/checklists/, else the bundled example
  oauth_client_id     GitHub OAuth app client id for device sign-in (none by default)
"""
import json
import os
import shutil

HOME = os.path.expanduser("~")
_OLD_DIR = os.path.join(HOME, "Library", "Application Support", "BenchJournal")
CONFIG_DIR = os.path.expanduser(os.environ.get("BJ_STATE_DIR") or os.path.join(HOME, "Library", "Application Support", "Bench Journal"))

# one-time migration from the pre-0.3 folder name
if not os.environ.get("BJ_STATE_DIR") and os.path.isdir(_OLD_DIR) and not os.path.exists(CONFIG_DIR):
    try:
        shutil.move(_OLD_DIR, CONFIG_DIR)
    except OSError:
        pass

_cfg = {}
_p = os.path.join(CONFIG_DIR, "config.json")
if os.path.isfile(_p):
    try:
        with open(_p, encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                _cfg = {k: v for k, v in data.items() if isinstance(v, str)}
    except Exception:  # noqa: BLE001
        _cfg = {}


def get(key, env=None, default=None):
    v = os.environ.get(env) if env else None
    if v not in (None, ""):
        return v
    v = _cfg.get(key)
    return default if v in (None, "") else v


SESSIONS_DIR = os.path.expanduser(get("sessions_dir", "BJ_SESSIONS_DIR", "~/Bench Sessions"))
REPORT_DIR = os.path.expanduser(get("report_dir", "BJ_REPORT_DIR", os.path.join(SESSIONS_DIR, "reports")))
USER_NAME = str(get("user_name", "BJ_USER_NAME", "user"))[:24]
OAUTH_CLIENT_ID = get("oauth_client_id", "BJ_GITHUB_OAUTH_CLIENT_ID")


def checklist_path(bundled):
    p = get("checklist", "BJ_CHECKLIST")
    if p:
        return os.path.expanduser(p)
    d = os.path.join(CONFIG_DIR, "checklists")
    if os.path.isdir(d):
        files = sorted(f for f in os.listdir(d) if f.endswith(".json"))
        if files:
            return os.path.join(d, files[0])
    return bundled
