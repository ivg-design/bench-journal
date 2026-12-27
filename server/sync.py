"""Projects and per-project git sync (optional GitHub push).

A project groups sessions in <sessions dir>/<project-slug>/, either its own repository
or an isolated worktree on an independent branch of the shared repository.
Bench Journal commits to it locally ALWAYS; when a GitHub remote is configured it pushes after each commit.

- Commit cadence: debounced (default every 60 s while data flows) plus immediately (2 s coalescing) on
  note, marker, snapshot, capture, composite, checklist verdict, session start/stop, export.
- Push: plain fast-forward `git push`, never forced. A rejected push (remote diverged) stops syncing and is shown.
  Network failures queue locally and retry with backoff.
- Credentials: never written anywhere by this module. Push uses GIT_ASKPASS → askpass.py, which reads the token
  from the macOS Keychain (python `keyring`, service "Bench Journal") or from `gh auth token`; the remote URL
  carries no credentials. Every message that leaves this module goes through scrub().
"""
import asyncio
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from config import CONFIG_DIR

KEYRING_SERVICE = "Bench Journal"
KEYRING_USER = "github-token"
HERE = os.path.dirname(os.path.abspath(__file__))
ASKPASS = os.path.join(CONFIG_DIR, "askpass.sh")
GITHUB_API = os.environ.get("BJ_GITHUB_API", "https://api.github.com")
GITHUB_GIT = os.environ.get("BJ_GITHUB_GIT", "https://github.com")   # tests: file:///path/to/bare-repos
SHARED_REPO = ".bench-journal-shared.git"
IMMEDIATE = {"note", "marker", "chart_marker", "timeline_changed", "snapshot", "o2_capture", "o2_screen", "composite", "session_start", "session_stop", "export", "calibration", "overlay"}
CATEGORIES = {   # what can sync; videos off by default (LFS)
    "session": True, "events": True, "csv": True, "checklist": True, "images": True, "scope": True, "reports": True, "videos": False,
}


# ---------------------------------------------------------------- token store (Keychain) — never logged, never returned
def _kr():
    import keyring
    return keyring


def token_get():
    try:
        return _kr().get_password(KEYRING_SERVICE, KEYRING_USER)
    except Exception:  # noqa: BLE001
        return None


class CredentialError(Exception):
    """Safe for display. The original Keychain exception may contain private details."""


def token_set(tok):
    try:
        _kr().set_password(KEYRING_SERVICE, KEYRING_USER, tok)
    except Exception:
        raise CredentialError("Could not save the token in the Keychain.") from None


def token_delete():
    try:
        store = _kr()
        if store.get_password(KEYRING_SERVICE, KEYRING_USER) is not None:
            store.delete_password(KEYRING_SERVICE, KEYRING_USER)
    except Exception:
        raise CredentialError("Could not remove the token from the Keychain.") from None


def gh_token():
    gh = shutil.which("gh") or "/opt/homebrew/bin/gh"
    try:
        r = subprocess.run([gh, "auth", "token", "--hostname", "github.com"], capture_output=True, text=True, timeout=8)
        return r.stdout.strip() or None if r.returncode == 0 else None
    except Exception:  # noqa: BLE001
        return None


def gh_status():
    gh = shutil.which("gh") or "/opt/homebrew/bin/gh"
    if not os.path.exists(gh):
        return {"available": False}
    try:
        r = subprocess.run([gh, "auth", "status", "--hostname", "github.com"], capture_output=True, text=True, timeout=8)
        m = re.search(r"account (\S+)", r.stdout + r.stderr)
        return {"available": True, "logged_in": r.returncode == 0, "user": m.group(1) if m else None}
    except Exception:  # noqa: BLE001
        return {"available": True, "logged_in": False}


def current_token(auth):
    return gh_token() if auth == "gh" else token_get() if auth == "token" else None


def scrub(text, extra=()):
    """Remove anything that looks like a credential before a message leaves this module."""
    s = str(text or "")
    if not s:
        return ""
    for t in [token_get(), *extra]:
        if t and len(t) >= 8:
            s = s.replace(t, "***")
    s = re.sub(r"(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})", "***", s)
    s = re.sub(r"(https?://)[^/@\s]+@", r"\1", s)
    return s


# ---------------------------------------------------------------- git helpers
def _shared_repo(path):
    # Never adopt an existing repository just because its name matches.
    marker = path / "bench-journal"
    return path.is_dir() and not path.is_symlink() and marker.is_file() and not marker.is_symlink()


def _repo_error(repo, layout=None):
    """Accept only ordinary repositories and our own reciprocal Git worktree links."""
    folder = Path(repo)
    dotgit = folder / ".git"
    if not folder.is_symlink() and not dotgit.is_symlink():
        if dotgit.is_dir() and layout != "shared":
            return None
        if dotgit.is_file() and layout != "separate":
            try:
                folder = folder.resolve()
                common = folder.parent / SHARED_REPO
                admin = common / "worktrees" / folder.name
                if (_shared_repo(common) and not admin.parent.is_symlink() and not admin.is_symlink()
                        and all(not (admin / f).is_symlink() for f in ("gitdir", "commondir", "HEAD", "index"))
                        and dotgit.read_text().rstrip("\n") == f"gitdir: {admin}"
                        and (admin / "gitdir").read_text().rstrip("\n") == str(folder / ".git")
                        and (admin / "commondir").read_text().strip() == "../.."):
                    if (admin / "HEAD").read_text().strip() != f"ref: refs/heads/projects/{folder.name}":
                        return f"project worktree must be on branch projects/{folder.name}"
                    return None
            except (OSError, UnicodeError, RuntimeError):
                pass
            return "invalid project worktree"
    return "project repository is missing"


def git(repo, *args, env=None, timeout=60, layout=None):
    if args[0] != "init":
        error = _repo_error(repo, layout)
        if error:
            return 1, error
    return _run_git(repo, *args, env=env, timeout=timeout)


def _run_git(repo, *args, env=None, timeout=60):
    e = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})}
    # Git normally walks up into the nearest enclosing repository. A missing project
    # must never redirect a command to a different working tree.
    e["GIT_CEILING_DIRECTORIES"] = os.path.dirname(os.path.realpath(repo))
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        e.pop(key, None)
    try:
        r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=timeout, env=e)
    except subprocess.TimeoutExpired:
        return 124, f"git timed out after {timeout} seconds"
    except OSError as exc:
        return 1, scrub(str(exc))
    if r.returncode == 0 and not r.stderr and r.stdout.strip().isdecimal():
        return 0, r.stdout
    return r.returncode, scrub((r.stdout or "") + (r.stderr or ""))


def slugify(name):
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip()).strip("-.").lower()
    return (s or "project")[:60]


def _project_info(slug, meta):
    layout = meta.get("layout", "separate")
    return {"slug": slug, "name": meta["name"], "layout": layout,
            "branch": _project_branch(slug, layout)}


def _project_branch(slug, layout):
    return f"projects/{slug}" if layout == "shared" else "main"


def gitignore_text(cats):
    lines = ["# generated by Bench Journal — edit the sync settings in the app, not this file", ".DS_Store", "*.tmp", ".*.tmp",
             "# never synced: settings, secrets", "*.key", "*.token", "secrets*", ".env"]
    if not cats.get("session"):
        lines.append("*/session.json")
    if not cats.get("events"):
        lines += ["*/events.jsonl", "*/markers.json"]
    if not cats.get("csv"):
        lines += ["*/*.csv", "*/charts/*.csv"]
    if not cats.get("checklist"):
        lines.append("*/checklist.json")
    if not cats.get("images"):
        lines += ["*/images/", "*/charts/*.png"]
    if not cats.get("scope"):
        lines += ["*/scope/", "*/scope_measurements.csv"]
    if not cats.get("reports"):
        lines.append("reports/")
    if not cats.get("videos"):
        lines.append("*/video/")
    return "\n".join(lines) + "\n"


class Project:
    def __init__(self, root, meta):
        self.meta = meta
        if meta["slug"] in ("", ".", "..") or os.path.basename(meta["slug"]) != meta["slug"]:
            raise ValueError("invalid project folder")
        self.folder = os.path.join(root, meta["slug"])
        if os.path.islink(self.folder):
            raise ValueError("project folder cannot be a symlink")

    @property
    def name(self):
        return self.meta["name"]

    @property
    def sync(self):
        return self.meta.setdefault("sync", {})

    @property
    def layout(self):
        return self.meta.get("layout", "separate")

    @property
    def branch(self):
        return _project_branch(self.meta["slug"], self.layout)

    @property
    def remote_name(self):
        # Remote config is shared between worktrees. Never change a sibling's target.
        return f"bench-{self.meta['slug']}" if self.layout == "shared" else "origin"

    @property
    def tracking_ref(self):
        return f"refs/remotes/{self.remote_name}/{self.branch}"

    def git(self, *args, **kwargs):
        return git(self.folder, *args, layout=self.layout, **kwargs)

    def _create_worktree(self):
        folder = Path(self.folder).absolute()
        common = folder.parent / SHARED_REPO
        if not os.path.lexists(common):
            common.mkdir()
            for args in (("init", "-q", "--bare", "-b", "main"),
                         ("--git-dir=.", "config", "user.name", "Bench Journal"),
                         ("--git-dir=.", "config", "user.email", "bench-journal@localhost")):
                rc, out = _run_git(common, *args)
                if rc:
                    raise ValueError(f"shared git setup failed: {out.strip()[:200]}")
            (common / "bench-journal").touch(exist_ok=False)
        if not _shared_repo(common) or (common / "worktrees").is_symlink():
            raise ValueError("invalid shared project repository")
        # An unborn branch starts with an empty index and no other project's ancestors.
        rc, out = _run_git(common, "--git-dir=.", "-c", "worktree.useRelativePaths=false",
                           "worktree", "add", "-q", "--orphan", "-b", self.branch, str(folder))
        if rc:
            raise ValueError(f"cannot create project branch: {out.strip()[:200]}")
        error = _repo_error(self.folder, self.layout)
        if error:
            raise ValueError(error)

    def ensure_repo(self):
        if self.layout == "shared":
            self._create_worktree()
        else:
            os.makedirs(self.folder, exist_ok=True)
        if self.layout == "separate" and not os.path.isdir(os.path.join(self.folder, ".git")):
            for args in (("init", "-q", "-b", "main"),
                         ("config", "user.name", self.sync.get("git_name") or "Bench Journal"),
                         ("config", "user.email", self.sync.get("git_email") or "bench-journal@localhost")):
                rc, out = git(self.folder, *args)
                if rc:
                    raise ValueError(f"git setup failed: {out.strip()[:200]}")
        self.write_meta_files()

    def write_meta_files(self):
        cats = {**CATEGORIES, **self.sync.get("include", {})}
        with open(os.path.join(self.folder, ".gitignore"), "w") as f:
            f.write(gitignore_text(cats))
        ga = os.path.join(self.folder, ".gitattributes")
        rules = ["*.mp4 filter=lfs diff=lfs merge=lfs -text", "*.webm filter=lfs diff=lfs merge=lfs -text"]
        lines = []
        if os.path.isfile(ga):
            with open(ga, encoding="utf-8") as f:
                lines = [line for line in f.read().splitlines() if line not in rules]
        if cats.get("videos"):
            lines.extend(rules)
        if lines:
            with open(ga, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        elif os.path.exists(ga):
            os.remove(ga)
        self.write_readme()

    def write_readme(self):
        rows = []
        cats = {**CATEGORIES, **self.sync.get("include", {})}
        for d in sorted(os.listdir(self.folder), reverse=True):
            p = os.path.join(self.folder, d, "session.json")
            if cats["session"] and not os.path.islink(os.path.dirname(p)) and not os.path.islink(p) and os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        j = json.load(f)
                except Exception:  # noqa: BLE001
                    continue
                c = j.get("counts") or {}
                rep = f"[report](reports/{d}/report.md)" if cats["reports"] and os.path.isfile(os.path.join(self.folder, "reports", d, "report.md")) else ""
                name = str(j.get("name", "")).replace("|", "\\|").replace("\n", " ")
                rows.append(f"| [{d}]({d}/) | {name} | {(j.get('started') or '')[:16].replace('T', ' ')} | "
                            f"{'running' if not j.get('stopped') else (j.get('stopped') or '')[11:16]} | {c.get('events', 0)} | {c.get('images', 0)} | {rep} |")
        txt = [f"# {self.name}", "", "Bench sessions recorded with Bench Journal. This file is regenerated automatically.", "",
               "| session | name | started | stopped | events | images | report |", "|---|---|---|---|---|---|---|", *rows, ""]
        with open(os.path.join(self.folder, "README.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(txt))


class SyncManager:
    def __init__(self, bench, root, state):
        self.bench = bench
        self.root = root                       # sessions dir
        self.state = state                     # settings["projects"] (persisted by the caller)
        self.pending = []                      # events since the last commit (for the message)
        self.dirty = False
        self.immediate_at = None
        self.last_commit = None
        self.last_commits = {}
        self.last_commit_at = 0
        self.last_push = None
        self.status = {"state": "local", "error": None, "pending": 0}
        self.retry_at = 0
        self.backoff = float(os.environ.get("BJ_SYNC_RETRY_MIN", "15"))
        self.lock = asyncio.Lock()

    # ------------- projects
    def projects(self):
        return self.state.setdefault("items", {})

    def active(self):
        pid = self.state.get("active")
        meta = self.projects().get(pid) if pid else None
        return Project(self.root, meta) if meta else None

    def create(self, name, layout="separate"):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("give the project a name")
        if layout not in ("separate", "shared"):
            raise ValueError("layout must be separate or shared")
        slug = slugify(name)
        if layout == "shared":
            # Git does not allow consecutive dots, a trailing dot, or a .lock suffix.
            slug = re.sub(r"\.{2,}", ".", slug).rstrip(".")
            if slug.endswith(".lock"):
                slug = slug[:-5] + "-lock"
        if slug == "reports":
            raise ValueError("reports is reserved for exported reports")
        if slug in self.projects() or os.path.lexists(os.path.join(self.root, slug)):
            raise ValueError(f"a project '{slug}' exists already")
        meta = {"name": name.strip()[:80], "slug": slug, "layout": layout, "created": datetime.now().astimezone().isoformat(timespec="seconds"),
                "sync": {"interval": 60, "include": dict(CATEGORIES), "paused": False, "remote": None, "auth": None}}
        p = Project(self.root, meta)
        meta["branch"] = p.branch
        os.makedirs(self.root, exist_ok=True)
        if layout == "separate":
            os.mkdir(p.folder)
        p.ensure_repo()
        self.last_commits[slug] = self._commit_now(p, f"{p.name}: project created")
        self.projects()[slug] = meta
        return meta

    def use(self, slug):
        if slug and slug not in self.projects():
            raise ValueError(f"no project '{slug}'")
        if (slug or None) == self.state.get("active"):
            return
        if self.dirty:
            raise ValueError("commit pending changes before switching projects")
        self.state["active"] = slug or None
        self.bench.last_session_id = None
        self.bench.device_flow = None
        self.pending.clear()
        self.immediate_at = self.last_push = None
        self.last_commit = self.last_commits.get(slug)
        self.last_commit_at = time.time()
        self.retry_at = 0
        self.backoff = float(os.environ.get("BJ_SYNC_RETRY_MIN", "15"))
        self.status = {"state": "local", "error": None, "pending": 0}

    def session_base(self):
        p = self.active()
        return p.folder if p else None

    # ------------- events → commits
    def on_event(self, ev):
        p = self.active()
        if not p:
            return
        self.pending.append(ev)
        self.dirty = True
        if ev.get("type") in IMMEDIATE or (ev.get("type") == "checklist" and (ev.get("data") or {}).get("verdict")):
            self.immediate_at = self.immediate_at or time.time() + 2.0

    def message(self, p):
        evs = self.pending
        if not evs:
            return f"{p.name}: data update"
        # Do not put a removed note's text into the next commit message, including retried batches.
        changed = {(e["session_id"], e["seq"]) for e in evs if e.get("type") == "timeline_changed"}
        if changed:
            evs = [e for e in evs if (e.get("session_id"), e.get("seq")) not in changed]
        cats = {**CATEGORIES, **p.sync.get("include", {})}
        sess = self.bench.session.name if self.bench.session and cats["session"] else p.name
        cnt = {}
        for e in evs:
            cnt[e.get("type")] = cnt.get(e.get("type"), 0) + 1
        bits = []
        first_label = next((e.get("text") for e in evs if e.get("type") in ("marker", "chart_marker", "note") and e.get("text")), None)
        if first_label and cats["events"]:
            bits.append(f"{'note' if cnt.get('note') and not cnt.get('marker') else 'marker'} '{first_label[:60]}'")
        nmk = cnt.get("marker", 0) + cnt.get("chart_marker", 0) - (1 if first_label and not (cnt.get("note") and not cnt.get("marker")) else 0)
        if nmk > 0:
            bits.append(f"{nmk} marker{'s' if nmk > 1 else ''}")
        for k, name in (("snapshot", "snapshot"), ("composite", "composite"), ("o2_capture", "scope capture"), ("o2_screen", "LCD capture"), ("checklist", "checklist reading"),
                        ("session_start", "session start"), ("session_stop", "session stop"), ("export", "report")):
            if cnt.get(k):
                bits.append(f"{cnt[k]} {name}{'s' if cnt[k] > 1 and not name.endswith('s') else ''}" if cnt[k] > 1 or k == "checklist" else name)
        rest = sum(v for k, v in cnt.items() if k not in ("snapshot", "composite", "o2_capture", "o2_screen", "checklist", "session_start", "session_stop", "export", "note", "marker", "chart_marker"))
        if rest:
            bits.append(f"{rest} event{'s' if rest > 1 else ''}")
        return f"{sess}: " + (" + ".join(bits) if bits else "data update")

    def _commit_now(self, p, msg):
        cats = {**CATEGORIES, **p.sync.get("include", {})}
        # .gitignore alone does not stop updates to files already in the index.
        # Only remove entries from the index. The local journal and history stay intact.
        excluded = [":(glob)" + path + ("**" if path.endswith("/") else "")
                    for path in gitignore_text(cats).splitlines() if path.startswith(("*/", "reports/"))]
        if excluded:
            rc, out = p.git("rm", "-rq", "--cached", "--ignore-unmatch", "--", *excluded)
            if rc:
                raise ValueError(f"cannot exclude files: {out.strip()[:200]}")
        rc, out = p.git("add", "-A")
        if rc:
            raise ValueError(f"git add failed: {out.strip()[:200]}")
        rc, out = p.git("diff", "--cached", "--quiet")
        if rc == 0:
            return None
        if rc != 1:
            raise ValueError(f"git diff failed: {out.strip()[:200]}")
        rc, out = p.git("commit", "-q", "-m", msg)
        if rc:
            raise ValueError(f"commit failed: {out.strip()[:200]}")
        rc, sha = p.git("rev-parse", "--short", "HEAD")
        if rc:
            raise ValueError(f"git rev-parse failed: {sha.strip()[:200]}")
        return {"sha": sha.strip(), "message": msg, "at": time.time()}

    def _save_batch(self, p, msg):
        error = _repo_error(p.folder, p.layout)
        if error:
            raise ValueError(error)
        p.write_readme()
        return self._commit_now(p, msg)

    async def tick(self, force=False, commit_only=False):
        async with self.lock:
            p = self.active()
            if not p:
                return
            now = time.time()
            # Pollers append to the CSV logs even when there are no timeline events.
            due = (force or (commit_only and self.dirty) or (self.immediate_at and now >= self.immediate_at)
                   or ((self.dirty or self.bench.session) and now - self.last_commit_at >= float(p.sync.get("interval", 60))))
            if due:
                msg, events = self.message(p), self.pending
                self.immediate_at, self.pending, self.dirty = None, [], False
                saving = asyncio.create_task(asyncio.to_thread(self._save_batch, p, msg))
                try:
                    commit = await asyncio.shield(saving)
                except asyncio.CancelledError:
                    # A cancelled executor await does not stop git. Finish before releasing the
                    # lock so the shutdown flush cannot overlap this write or lose the batch.
                    result, = await asyncio.gather(saving, return_exceptions=True)
                    if isinstance(result, BaseException):
                        self.pending = events + self.pending
                        self.dirty = True
                    raise
                except (OSError, ValueError) as exc:
                    self.pending = events + self.pending
                    self.dirty = True
                    self.last_commit_at = now
                    self.status.update(state="error", error=scrub(str(exc)))
                    return
                self.last_commit_at = now
                if commit:
                    self.last_commits[p.meta["slug"]] = self.last_commit = commit
                if self.status["state"] == "error" and not p.sync.get("remote"):
                    self.status.update(state="local", error=None)
            if not commit_only:
                await self.maybe_push(p, force)
                await asyncio.to_thread(self.refresh_status, p)

    async def maybe_push(self, p, force=False):
        remote = p.sync.get("remote")
        if not remote or p.sync.get("paused") or (self.status.get("state") == "diverged" and not force):
            return
        if not force and time.time() < self.retry_at:
            return
        ahead = await asyncio.to_thread(self.ahead, p)
        if ahead == 0 and not force:
            return
        if not remote["url"].startswith("file://") and not p.sync.get("auth"):
            self.status.update(state="error", error="set a credential before syncing")
            return
        rc, url = await asyncio.to_thread(p.git, "remote", "get-url", "--push", "--all", p.remote_name)
        if rc or url.strip() != remote["url"]:
            self.status.update(state="error", error=f"{p.remote_name} changed: link the repository again before syncing")
            return
        env = {"GIT_ASKPASS": ASKPASS, "BJ_AUTH": p.sync.get("auth") or "", "SSH_ASKPASS": "/usr/bin/false", "LC_ALL": "C"}
        target = f"refs/heads/{p.branch}"
        source = target if p.layout == "shared" else "HEAD"
        rc, out = await asyncio.to_thread(p.git, "-c", "credential.helper=", "push", "--no-follow-tags",
                                         "--recurse-submodules=no", "-u", p.remote_name, f"{source}:{target}", env=env, timeout=120)
        if rc == 0:
            self.last_push = time.time()
            self.retry_at = 0
            self.backoff = float(os.environ.get("BJ_SYNC_RETRY_MIN", "15"))
            self.status.update(state="synced", error=None)
            return
        low = out.lower()
        if "rejected" in low or "fetch first" in low or "non-fast-forward" in low:
            self.status.update(state="diverged", error="the GitHub repo has commits this project doesn't have — pushing stopped (never force-pushed). Resolve it in the project folder with git, then press Sync now. " + out.strip()[-200:])
        else:
            self.retry_at = time.time() + self.backoff
            self.backoff = min(600.0, self.backoff * 2)
            state = "offline" if any(w in low for w in ("could not resolve", "unable to access", "timed out", "network", "does not appear to be a git repository", "no such file")) else "error"
            self.status.update(state=state, error=out.strip()[-300:])

    def ahead(self, p):
        rc, out = p.git("rev-list", "--count", f"{p.tracking_ref}..HEAD")
        if rc != 0:
            rc2, out2 = p.git("rev-list", "--count", "HEAD")
            return int(out2.strip() or 0) if rc2 == 0 else 0
        return int(out.strip() or 0)

    def refresh_status(self, p=None):
        p = p or self.active()
        if not p:
            self.status = {"state": "none", "error": None, "pending": 0}
            return self.status
        error = _repo_error(p.folder, p.layout)
        if error:
            self.status.update(state="error", error=error, pending=0)
            return self.status
        self.status["pending"] = self.ahead(p) if p.sync.get("remote") else 0
        if p.sync.get("paused"):
            self.status["state"] = "paused"
        elif not p.sync.get("remote"):
            if self.status.get("state") != "error":
                self.status["state"] = "local"
        elif self.status.get("state") not in ("diverged", "offline", "error"):
            self.status["state"] = "synced" if self.status["pending"] == 0 else "pending"
        return self.status

    def info(self):
        p = self.active()
        st = dict(self.refresh_status(p))
        st["error"] = scrub(st.get("error"))
        out = {"project": None, "status": st, "last_commit": self.last_commit, "last_push": self.last_push,
               "projects": [_project_info(k, v) for k, v in self.projects().items()]}
        if p:
            s = dict(p.sync)
            s.pop("token", None)
            tok = current_token(s.get("auth"))
            out["project"] = {**_project_info(p.meta["slug"], p.meta), "folder": p.folder, "sync": s,
                              "credential": {"auth": s.get("auth"), "set": bool(tok), "last4": (tok[-4:] if tok and s.get("auth") == "token" else None)}}
        return out

    # ------------- GitHub (create / link)
    def gh_api(self, method, path, token, body=None):
        req = urllib.request.Request(GITHUB_API + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                     headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}", "User-Agent": "bench-journal",
                                              "Content-Type": "application/json", "X-GitHub-Api-Version": "2022-11-28"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except Exception:  # noqa: BLE001
                return e.code, {"message": f"HTTP {e.code}"}
        except Exception as e:  # noqa: BLE001
            return 0, {"message": scrub(str(e))}

    def set_remote(self, p, owner, name):
        url = f"{GITHUB_GIT}/{owner}/{name}.git"
        rc, old_url = p.git("remote", "get-url", p.remote_name)
        if rc:
            tracking = ("-t", p.branch) if p.layout == "shared" else ()
            rc, out = p.git("remote", "add", *tracking, p.remote_name, url)
        else:
            rc, out = p.git("remote", "set-url", p.remote_name, url)
            if not rc and p.layout == "shared" and old_url.strip() != url:
                # The cached tip belongs to the previous server. Only invalidate this
                # project's tracking ref, never a local branch or a sibling's ref.
                rc, out = p.git("update-ref", "--no-deref", "-d", p.tracking_ref)
        if rc:
            raise ValueError(f"cannot set remote: {out.strip()[:200]}")
        self.retry_at = 0
        p.sync["remote"] = {"owner": owner, "name": name, "url": url}
        self.status = {"state": "pending", "error": None, "pending": self.ahead(p)}


def write_askpass():
    """GIT_ASKPASS helper (no secrets in it): asks askpass.py, which reads the Keychain or gh at run time."""
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = ASKPASS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(os.path.join(HERE, "askpass.py"))} "$@"\n')
    os.chmod(tmp, 0o700)
    os.replace(tmp, ASKPASS)
    return ASKPASS
