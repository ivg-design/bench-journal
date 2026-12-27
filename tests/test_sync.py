"""Projects + git sync: local bare repos and a mocked GitHub API only (no real GitHub, no real Keychain)."""
import asyncio, json, os, subprocess, sys, time
from pathlib import Path
from types import SimpleNamespace
import pytest
from api_body import BENCH

TMP = os.environ["BJ_TEST_TMP"]          # set by conftest.py (temp state, sessions, reports, fake Keychain)
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import sync as S  # noqa: E402

FAKE_TOKEN = "ghp_" + "Z9fakeTokenForLeakTest0123456789abcdEF"


@pytest.fixture(autouse=True)
def local_git_only(monkeypatch):
    # These modules may already be imported by other tests.
    monkeypatch.setattr(S, "GITHUB_GIT", (Path(TMP) / "github").as_uri())
    monkeypatch.setattr(S, "GITHUB_API", "http://127.0.0.1:1")
    monkeypatch.setenv("BJ_SYNC_RETRY_MIN", "0.2")
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(S, "gh_status", lambda: {"available": False})
    monkeypatch.setattr(S, "gh_token", lambda: None)


def sh(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class B:  # minimal Bench stand-in
    session = None


def mgr(name):
    st = {"active": None, "items": {}}
    m = S.SyncManager(B(), os.path.join(TMP, "sessions", name), st)
    meta = m.create("Board 1 bring-up")
    m.use(meta["slug"])
    return m, m.active()


def bare(owner, name):
    p = os.path.join(TMP, "github", owner, f"{name}.git")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    sh("git", "init", "-q", "--bare", "-b", "main", p)
    return p


def add_session_file(p, rel, text):
    f = os.path.join(p.folder, rel); os.makedirs(os.path.dirname(f), exist_ok=True)
    Path(f).write_text(text)


def test_create_initializes_repo_lfs_off():
    m, p = mgr("a")
    assert os.path.isdir(os.path.join(p.folder, ".git"))
    gi = open(os.path.join(p.folder, ".gitignore")).read()
    assert "*/video/" in gi and not os.path.exists(os.path.join(p.folder, ".gitattributes"))   # videos/LFS off by default
    assert "project created" in sh("git", "log", "-1", "--format=%s", cwd=p.folder)
    assert "# Board 1 bring-up" in open(os.path.join(p.folder, "README.md")).read()


def test_debounce_and_immediate():
    m, p = mgr("b")
    n0 = int(sh("git", "rev-list", "--count", "HEAD", cwd=p.folder))
    add_session_file(p, "s1/dps.csv", "t,v\n1,5\n")
    m.on_event({"type": "dps_set", "text": "set"})           # data, not immediate
    asyncio.run(m.tick())
    assert int(sh("git", "rev-list", "--count", "HEAD", cwd=p.folder)) == n0   # debounced (interval 60 s)
    m.on_event({"type": "marker", "text": "before load step"})
    m.immediate_at = time.time() - 0.01                        # the 2 s coalescing window has passed
    asyncio.run(m.tick())
    assert int(sh("git", "rev-list", "--count", "HEAD", cwd=p.folder)) == n0 + 1
    msg = sh("git", "log", "-1", "--format=%s", cwd=p.folder)
    assert "marker 'before load step'" in msg and "1 event" in msg, msg
    add_session_file(p, "s1/dmm.csv", "t,v\n1,3.3\n")
    m.on_event({"type": "dps_set"}); m.last_commit_at = time.time() - 61   # interval elapsed
    asyncio.run(m.tick())
    assert int(sh("git", "rev-list", "--count", "HEAD", cwd=p.folder)) == n0 + 2


def test_push_offline_queue_then_retry():
    m, p = mgr("c")
    m.set_remote(p, "octo-test", "board1")                        # bare repo does not exist yet → offline/error
    add_session_file(p, "s1/events.jsonl", "{}\n"); m.on_event({"type": "note", "text": "hello"}); m.immediate_at = time.time() - 1
    asyncio.run(m.tick())
    assert m.status["state"] in ("offline", "error") and m.ahead(p) >= 1 and m.retry_at > time.time() - 1
    b = bare("octo-test", "board1")
    time.sleep(0.3); asyncio.run(m.tick())                      # backoff elapsed → retried and pushed
    assert m.status["state"] == "synced", m.status
    assert sh("git", "rev-parse", "main", cwd=b) == sh("git", "rev-parse", "HEAD", cwd=p.folder)


def test_divergence_stops_never_forces():
    m, p = mgr("d")
    b = bare("octo-test", "board-div")
    m.set_remote(p, "octo-test", "board-div"); asyncio.run(m.tick(force=True))
    assert m.status["state"] == "synced"
    other = os.path.join(TMP, "other"); sh("git", "clone", "-q", b, other)
    sh("git", "-c", "user.name=x", "-c", "user.email=x@x", "commit", "-q", "--allow-empty", "-m", "remote-only", cwd=other); sh("git", "push", "-q", "origin", "main", cwd=other)
    remote_head = sh("git", "rev-parse", "main", cwd=b)
    add_session_file(p, "s2/session.json", "{}"); m.on_event({"type": "snapshot"}); m.immediate_at = time.time() - 1
    asyncio.run(m.tick())
    assert m.status["state"] == "diverged" and "never force" in m.status["error"]
    assert sh("git", "rev-parse", "main", cwd=b) == remote_head         # remote untouched: no force-push
    asyncio.run(m.tick(force=True))
    assert sh("git", "rev-parse", "main", cwd=b) == remote_head and m.status["state"] == "diverged"
    # A manual fast-forward reconciliation allows Sync now to recover.
    sh("git", "fetch", "-q", "origin", cwd=p.folder)
    sh("git", "merge", "-q", "--no-edit", "origin/main", cwd=p.folder)
    asyncio.run(m.tick(force=True))
    assert m.status["state"] == "synced"


def test_videos_through_lfs_only_when_enabled():
    m, p = mgr("e")
    attributes = Path(p.folder) / ".gitattributes"
    attributes.write_text("*.csv text\n")
    p.sync["include"]["videos"] = True; p.write_meta_files()
    assert "filter=lfs" in open(os.path.join(p.folder, ".gitattributes")).read() and "*/video/" not in open(os.path.join(p.folder, ".gitignore")).read()
    p.sync["include"]["videos"] = False
    p.write_meta_files()
    assert attributes.read_text() == "*.csv text\n"


def test_scrub():
    S.token_set(FAKE_TOKEN)
    assert FAKE_TOKEN not in S.scrub(f"fatal: auth failed for https://x-access-token:{FAKE_TOKEN}@github.com/a/b.git ({FAKE_TOKEN})")
    assert "github_pat_" not in S.scrub("github_pat_11ABCDEFGHIJKLMNOPQRSTUVWXYZ0123")
    S.token_delete()


# ---------------------------------------------------------------- HTTP level: credential rules + token never leaked
def test_http_credentials_and_no_leak(capfd):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    import app as appmod

    async def run():
        gh_calls = []
        async def gh_user(req):
            gh_calls.append(("user", req.headers.get("Authorization")))
            return web.json_response({"login": "octo-test"} if req.headers.get("Authorization") == f"Bearer {FAKE_TOKEN}" else {"message": "Bad credentials"}, status=200 if req.headers.get("Authorization") == f"Bearer {FAKE_TOKEN}" else 401)
        async def gh_create(req):
            b = await req.json(); gh_calls.append(("create", b))
            assert b["private"] is True
            bare("octo-test", b["name"]); return web.json_response({"full_name": f"octo-test/{b['name']}", "private": True}, status=201)
        async def gh_org(req):  # an error message that would leak the token if it were not scrubbed
            return web.json_response({"message": f"denied for {req.headers.get('Authorization')}"}, status=403)
        ghapp = web.Application(); ghapp.router.add_get("/user", gh_user); ghapp.router.add_post("/user/repos", gh_create); ghapp.router.add_post("/orgs/{o}/repos", gh_org)
        async with TestServer(ghapp) as ghs:
            S.GITHUB_API = str(ghs.make_url("")).rstrip("/")
            async with TestClient(TestServer(appmod.make_app())) as c:
                UI = {"X-Bench-UI": "1", "Host": f"127.0.0.1:{appmod.PORT}"}
                H = {"Host": f"127.0.0.1:{appmod.PORT}"}
                r = await (await c.post("/api/project/create", json={"name": "Leak test"}, headers=H)).json(); assert r["ok"], r
                assert (await c.get("/api/sync/now", headers=H)).status == 405
                assert (await c.get("/api/sync/pause", headers=H)).status == 405
                before = (await (await c.get("/api/project", headers=H)).json())["project"]["sync"]
                for bad in [{"interval": "bad"}, {"interval": 20, "include": {"images": False, "other": 1}},
                            {"include": {"videos": "false"}}, {"include": [1]}]:
                    assert (await c.post("/api/sync/config", json=bad, headers=H)).status == 400
                assert (await (await c.get("/api/project", headers=H)).json())["project"]["sync"] == before
                r = await c.post("/api/sync/credential", json={"auth": "token", "token": FAKE_TOKEN}, headers=H)
                assert r.status == 403                                              # not from agents/CLI
                r = await c.post("/api/sync/config", json={"token": FAKE_TOKEN}, headers=H)
                assert r.status == 403                                              # sync config never takes credentials
                r = await (await c.post("/api/sync/credential", json={"auth": "token", "token": FAKE_TOKEN}, headers=UI)).json()
                assert r["ok"] and r["project"]["credential"] == {"auth": "token", "set": True, "last4": FAKE_TOKEN[-4:]}
                r = await c.post("/api/sync/create", json={"owner": "octo-test", "name": "board-leak", "private": False}, headers=UI)
                assert r.status == 409 and (await r.json())["error"] == "confirm_public"   # public needs an explicit confirm
                r = await (await c.post("/api/sync/create", json={"owner": "other-org", "name": "x"}, headers=UI)).json()
                assert not r["ok"] and FAKE_TOKEN not in json.dumps(r)                       # error text scrubbed
                r = await (await c.post("/api/sync/create", json={"owner": "octo-test", "name": "board-leak"}, headers=UI)).json()
                assert r["ok"], r
                bench = c.server.app[BENCH]
                bench.start_session("leak session", "ui"); bench.event("note", "ui", text="pushed?"); bench.sync.immediate_at = time.time() - 1
                assert (await c.post("/api/project/create", json={"name": "Other"}, headers=H)).status == 409
                await bench.sync.tick(); bench.stop_session("ui"); await bench.sync.tick(force=True)
                st = await (await c.get("/api/sync/status", headers=H)).json()
                assert st["status"]["state"] == "synced", st
                assert FAKE_TOKEN not in json.dumps(st)
                remote = bench.sync.active().sync["remote"]["url"]
                assert "@" not in remote and FAKE_TOKEN not in remote
                assert ("create", {"name": "board-leak", "private": True, "auto_init": False, "description": "Bench Journal project: Leak test"}) in gh_calls
    asyncio.run(run())
    out, err = capfd.readouterr()
    assert FAKE_TOKEN not in out + err
    # grep every file we wrote (sessions, git objects, settings, logs) — only the fake keychain may hold it
    leaks = []
    for root, _, files in os.walk(TMP):
        for f in files:
            p = os.path.join(root, f)
            if p == os.environ["BJ_TEST_KEYRING_FILE"]:
                continue
            try:
                data = Path(p).read_bytes()
            except OSError:
                continue
            if FAKE_TOKEN.encode() in data:
                leaks.append(p)
    assert not leaks, leaks
    gitdirs = [r for r, d, _ in os.walk(TMP) if r.endswith(".git") or r.endswith(".git" + os.sep)]
    for g in gitdirs:
        out = subprocess.run(["git", "--git-dir", g, "log", "--all", "-p"], capture_output=True, text=True).stdout
        assert FAKE_TOKEN not in out, g


def test_device_flow_with_mock(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    import app as appmod
    DEV_TOKEN = "gho_" + "DeviceFlowFakeToken0123456789abcdefXY"

    async def run():
        polls = {"n": 0}
        async def code(req):
            return web.json_response({"device_code": "dc1", "user_code": "ABCD-1234", "verification_uri": "https://github.com/login/device", "interval": 1})
        async def tok(req):
            polls["n"] += 1
            return web.json_response({"error": "authorization_pending"} if polls["n"] == 1 else {"access_token": DEV_TOKEN, "token_type": "bearer"})
        w = web.Application(); w.router.add_post("/login/device/code", code); w.router.add_post("/login/oauth/access_token", tok)
        async with TestServer(w) as ws_:
            monkeypatch.setenv("BJ_GITHUB_WEB", str(ws_.make_url("")).rstrip("/"))
            async with TestClient(TestServer(appmod.make_app())) as c:
                UI = {"X-Bench-UI": "1", "Host": f"127.0.0.1:{appmod.PORT}"}
                await c.post("/api/project/create", json={"name": "Device flow"}, headers=UI)
                r = await (await c.post("/api/sync/device", json={"step": "start"}, headers=UI)).json()
                assert r.get("error") == "no_client_id"                     # nothing registered by default
                monkeypatch.setenv("BJ_GITHUB_OAUTH_CLIENT_ID", "Iv1.testclientid")
                r = await (await c.post("/api/sync/device", json={"step": "start"}, headers=UI)).json()
                assert r["user_code"] == "ABCD-1234"
                r = await (await c.post("/api/sync/device", json={"step": "poll"}, headers=UI)).json()
                assert r.get("pending")
                r = await (await c.post("/api/sync/device", json={"step": "poll"}, headers=UI)).json()
                assert r["ok"] and r["project"]["credential"]["set"] and DEV_TOKEN not in json.dumps(r)
                assert S.token_get() == DEV_TOKEN
                S.token_delete()
    asyncio.run(run())


def test_existing_project_folder_never_adopted(tmp_path):
    m = S.SyncManager(B(), str(tmp_path), {})
    existing = tmp_path / "board"
    existing.mkdir()
    readme = existing / "README.md"
    readme.write_text("unrelated")
    for name in ("Board", "reports", ""):
        with pytest.raises(ValueError):
            m.create(name)
    assert readme.read_text() == "unrelated"
    assert not m.projects()


def test_excluded_files_stop_tracking_without_deleting_local_copies():
    m, p = mgr("exclusions")
    paths = ["s1/dps.csv", "s1/charts/dps.csv", "s1/images/one.png", "s1/events.jsonl",
             "s1/markers.json", "reports/s1/report.md"]
    for rel in paths:
        add_session_file(p, rel, "original")
    asyncio.run(m.tick(force=True))
    assert set(paths) <= set(sh("git", "ls-files", cwd=p.folder).splitlines())
    p.sync["include"].update(csv=False, images=False, events=False, reports=False)
    p.write_meta_files()
    for rel in paths:
        add_session_file(p, rel, "changed")
    m.on_event({"type": "note", "text": "private label"})
    asyncio.run(m.tick(force=True))
    assert m.status["state"] == "local", m.status
    assert set(paths).isdisjoint(sh("git", "ls-files", cwd=p.folder).splitlines())
    assert "private label" not in sh("git", "log", "-1", "--format=%s", cwd=p.folder)
    assert all((Path(p.folder) / path).read_text() == "changed" for path in paths)


def test_commit_retry_and_csv_only_updates(monkeypatch):
    m, p = mgr("commit-retry")
    add_session_file(p, "s/dps.csv", "first")
    m.on_event({"type": "note", "text": "pending"})
    real_git = S.git
    with monkeypatch.context() as mp:
        mp.setattr(S, "git", lambda repo, *args, **kw: (1, "cannot add") if args[0] == "add" else real_git(repo, *args, **kw))
        asyncio.run(m.tick(commit_only=True))
        assert m.dirty and m.pending and m.status["state"] == "error"
    asyncio.run(m.tick(commit_only=True))
    assert not m.dirty and not m.pending
    assert "pending" in sh("git", "log", "-1", "--format=%s", cwd=p.folder)
    m.bench.session = SimpleNamespace(name="session")
    add_session_file(p, "s/dps.csv", "second")
    m.last_commit_at = time.time() - 61
    asyncio.run(m.tick())
    assert sh("git", "show", "HEAD:s/dps.csv", cwd=p.folder) == "second"


def test_askpass_only_answers_github_prompts(monkeypatch):
    helper = S.write_askpass()
    monkeypatch.setenv("BJ_AUTH", "token")
    S.token_set(FAKE_TOKEN)
    try:
        assert sh(helper, "Username for 'https://github.com': ") == "x-access-token"
        assert sh(helper, "Password for 'https://x-access-token@github.com': ") == FAKE_TOKEN
        for prompt in ("", "Password for 'https://elsewhere.invalid': ", "Password for 'https://github.com.invalid': "):
            result = subprocess.run([helper, prompt], capture_output=True)
            assert result.returncode and result.stdout == b""
    finally:
        S.token_delete()


@pytest.mark.asyncio
async def test_cancelled_tick_finishes_before_shutdown_flush(monkeypatch):
    import threading
    m, p = mgr("shutdown")
    started, release = threading.Event(), threading.Event()
    original = m._save_batch

    def slow_save(project, message):
        started.set()
        assert release.wait(5)
        return original(project, message)

    monkeypatch.setattr(m, "_save_batch", slow_save)
    add_session_file(p, "s/events.jsonl", "first")
    m.on_event({"type": "note", "text": "first"})
    tick = asyncio.create_task(m.tick(commit_only=True))
    assert await asyncio.to_thread(started.wait, 3)
    tick.cancel()
    await asyncio.sleep(0)
    assert m.lock.locked()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await tick
    add_session_file(p, "s/events.jsonl", "second")
    m.on_event({"type": "session_stop"})
    await m.tick(commit_only=True)
    assert sh("git", "show", "HEAD:s/events.jsonl", cwd=p.folder) == "second"
    assert "session stop" in sh("git", "log", "-1", "--format=%s", cwd=p.folder)


@pytest.mark.asyncio
async def test_credential_removal_respects_auth_and_storage_failures(monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    import app
    from unittest.mock import Mock

    headers = {"Host": f"127.0.0.1:{app.PORT}", "X-Bench-UI": "1"}
    async with TestClient(TestServer(app.make_app())) as client:
        route = "/api/sync/credential"

        async def post(**payload):
            response = await client.post(route, json=payload, headers=headers)
            return response.status, await response.json()

        response = await client.post("/api/project/create", json={"name": "Credential changes"}, headers=headers)
        assert response.status == 200
        project = client.server.app[BENCH].sync.active()
        store = Mock()
        store.get_password.return_value = FAKE_TOKEN
        monkeypatch.setattr(S, "_kr", lambda: store)
        project.sync["auth"] = "gh"
        assert (await post(remove=True))[0] == 200
        assert project.sync["auth"] is None
        store.delete_password.assert_not_called()
        store.set_password.side_effect = RuntimeError(FAKE_TOKEN)
        status, data = await post(auth="token", token=FAKE_TOKEN)
        assert status == 409 and data["error"] == "keychain" and FAKE_TOKEN not in str(data)
        assert project.sync["auth"] is None
        project.sync["auth"] = "token"
        assert (await post(remove="false"))[0] == 400
        store.delete_password.assert_not_called()
        store.delete_password.side_effect = RuntimeError(FAKE_TOKEN)
        status, data = await post(remove=True)
        assert status == 409 and data["error"] == "keychain" and FAKE_TOKEN not in str(data)
        assert project.sync["auth"] == "token"
        store.delete_password.side_effect = None
        assert (await post(remove=True))[0] == 200
        assert project.sync["auth"] is None
