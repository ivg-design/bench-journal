"""GIT_ASKPASS helper for Bench Journal pushes. git calls it with a prompt; it prints the username or the token.
The token comes from the macOS Keychain (service "Bench Journal") or from `gh auth token`, at run time only.
It is printed to git's pipe and nowhere else."""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sync  # noqa: E402

prompt = sys.argv[1] if len(sys.argv) > 1 else ""
# Git runs with LC_ALL=C. Never return a token for an unrelated prompt or destination.
match = re.fullmatch(r"(Username|Password) for 'https://(?:x-access-token@)?github\.com(?::443)?(?:/[^']*)?':\s*", prompt)
if not match:
    sys.exit(1)
if match[1] == "Username":
    print("x-access-token")
else:
    tok = sync.current_token(os.environ.get("BJ_AUTH") or "")
    print(tok or "")
