"""TEST ONLY keyring backend: a JSON file (path in BJ_TEST_KEYRING_FILE), shared with the askpass subprocess.
Never used outside tests (selected with PYTHON_KEYRING_BACKEND=fake_keyring.FileKeyring)."""
import json, os
from keyring.backend import KeyringBackend


class FileKeyring(KeyringBackend):
    priority = 1

    def _load(self):
        p = os.environ["BJ_TEST_KEYRING_FILE"]
        return json.load(open(p)) if os.path.exists(p) else {}

    def get_password(self, service, username):
        return self._load().get(f"{service}/{username}")

    def set_password(self, service, username, password):
        d = self._load(); d[f"{service}/{username}"] = password
        json.dump(d, open(os.environ["BJ_TEST_KEYRING_FILE"], "w"))

    def delete_password(self, service, username):
        d = self._load(); d.pop(f"{service}/{username}", None)
        json.dump(d, open(os.environ["BJ_TEST_KEYRING_FILE"], "w"))
