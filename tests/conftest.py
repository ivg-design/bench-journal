"""Isolate every test from the user's real state: config, sessions, reports and Keychain all go to a temp dir.
Runs before any test module imports server code (config.py reads these at import time)."""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = os.environ.get("BJ_TEST_TMP") or tempfile.mkdtemp(prefix="bj-test-")
os.environ.update({
    "BJ_TEST_TMP": TMP,
    "BJ_STATE_DIR": os.path.join(TMP, "state"),
    "BJ_SESSIONS_DIR": os.path.join(TMP, "sessions"),
    "BJ_REPORT_DIR": os.path.join(TMP, "reports"),
    "BJ_TEST_KEYRING_FILE": os.path.join(TMP, "fake-keychain.json"),
    "PYTHON_KEYRING_BACKEND": "fake_keyring.FileKeyring",
    "BJ_PORT": "8799",          # the port the app believes it has (its Host guard); set here, once, before any import
    "PYTHONPATH": HERE + os.pathsep + os.environ.get("PYTHONPATH", ""),
})
for p in (HERE, os.path.join(HERE, "..", "server")):
    if p not in sys.path:
        sys.path.insert(0, p)

import config  # noqa: E402

assert config.CONFIG_DIR.startswith(TMP), f"tests must not use the real config dir ({config.CONFIG_DIR})"
