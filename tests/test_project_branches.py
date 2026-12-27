"""Shared projects use real worktrees and temporary file-only Git remotes."""
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import sync as S


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(S, "GITHUB_GIT", tmp_path.as_uri())
    monkeypatch.setattr(S, "token_get", lambda: None)
    return S.SyncManager(SimpleNamespace(session=None), str(tmp_path / "sessions"), {})


def git(folder, *args):
    return subprocess.run(["git", "-C", folder, *args], text=True, capture_output=True, check=True).stdout.strip()


def project(manager, name):
    meta = manager.create(name, layout="shared")
    manager.use(meta["slug"])
    return manager.active()


def remote(tmp_path, name):
    path = tmp_path / "user" / f"{name}.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(path))
    return path


def test_default_and_legacy_projects_remain_standalone(manager):
    meta = manager.create("Original")
    assert (meta.pop("layout"), meta.pop("branch")) == ("separate", "main")
    manager.use(meta["slug"])
    assert (Path(manager.active().folder) / ".git").is_dir()
    assert manager.info()["projects"] == [{"name": "Original", "slug": "original", "layout": "separate", "branch": "main"}]
    assert manager.info()["project"]["layout"] == "separate"
    assert manager.info()["project"]["branch"] == "main"
    for bad in ("unknown", [], None, False):
        with pytest.raises(ValueError, match="layout"):
            manager.create("Invalid", layout=bad)
    assert not (Path(manager.root) / "invalid").exists()
    assert not (Path(manager.root) / S.SHARED_REPO).exists()


@pytest.mark.asyncio
async def test_isolated_worktrees_survive_restart(manager):
    a = project(manager, "Board A")
    local = Path(a.folder) / "private.csv"
    local.write_text("A")
    await manager.tick(force=True)
    head_a = git(a.folder, "rev-parse", "HEAD")
    b = project(manager, "Board..B.lock")
    assert b.branch == "projects/board.b-lock"
    assert git(a.folder, "rev-parse", "--git-common-dir") == git(b.folder, "rev-parse", "--git-common-dir")
    assert git(a.folder, "rev-parse", "--git-dir") != git(b.folder, "rev-parse", "--git-dir")
    assert git(a.folder, "branch", "--show-current") == "projects/board-a"
    assert git(b.folder, "branch", "--show-current") == b.branch
    assert git(b.folder, "rev-list", "--count", "HEAD") == "1"
    assert "private.csv" not in git(b.folder, "ls-files")
    assert not (Path(b.folder) / "private.csv").exists()
    (Path(b.folder) / "private.csv").write_text("B")
    await manager.tick(force=True)
    assert git(b.folder, "show", "HEAD:private.csv") == "B"
    assert git(a.folder, "rev-parse", "HEAD") == head_a and local.read_text() == "A"
    resumed = S.SyncManager(manager.bench, manager.root, json.loads(json.dumps(manager.state)))
    resumed.use("board-a")
    assert resumed.info()["project"]["branch"] == "projects/board-a"
    assert resumed.info()["projects"][1]["branch"] == b.branch
    assert resumed.session_base() == a.folder
    local.write_text("A2")
    await resumed.tick(force=True)
    assert git(a.folder, "show", "HEAD:private.csv") == "A2"
    assert git(b.folder, "show", "HEAD:private.csv") == "B"


@pytest.mark.asyncio
async def test_shared_push_requires_each_project_to_link(manager, tmp_path):
    repo = remote(tmp_path, "boards")
    a = project(manager, "A")
    git(a.folder, "config", "push.followTags", "true")
    git(a.folder, "tag", "-a", "private-tag", "-m", "private")
    manager.set_remote(a, "user", "boards")
    assert manager.ahead(a) == 1
    await manager.tick(force=True)
    assert manager.status["state"] == "synced" and manager.ahead(a) == 0
    b = project(manager, "B")
    await manager.tick(force=True)
    assert b.sync["remote"] is None and b.sync["auth"] is None and manager.status["state"] == "local"
    assert git(repo, "for-each-ref", "--format=%(refname)") == "refs/heads/projects/a"
    manager.set_remote(b, "user", "boards")
    assert manager.status["pending"] == 1
    await manager.tick()
    assert manager.status["state"] == "synced"
    assert git(repo, "for-each-ref", "--format=%(refname)").splitlines() == ["refs/heads/projects/a", "refs/heads/projects/b"]
    assert git(repo, "show", "projects/a:README.md").startswith("# A\n")
    assert git(repo, "show", "projects/b:README.md").startswith("# B\n")
    other = remote(tmp_path, "other")
    manager.set_remote(b, "user", "other")
    assert manager.ahead(b) == 1 and manager.ahead(a) == 0
    await manager.tick()
    assert git(other, "for-each-ref", "--format=%(refname)") == "refs/heads/projects/b"
    assert git(a.folder, "remote", "get-url", a.remote_name) == a.sync["remote"]["url"]
    manager.use("a")
    (Path(a.folder) / "reading").write_text("update")
    manager.on_event({"type": "note"})
    await manager.tick(commit_only=True)
    assert manager.ahead(a) == 1 and manager.ahead(b) == 0
    await manager.tick()
    assert git(repo, "show", "projects/a:reading") == "update"
    assert git(other, "for-each-ref", "--format=%(refname)") == "refs/heads/projects/b"


@pytest.mark.asyncio
async def test_shared_push_blocks_redirects_and_non_fast_forwards(manager, tmp_path):
    repo = remote(tmp_path, "boards")
    unexpected = remote(tmp_path, "unexpected")
    a = project(manager, "A")
    manager.set_remote(a, "user", "boards")
    git(a.folder, "remote", "set-url", "--push", a.remote_name, unexpected.as_uri())
    await manager.tick(force=True)
    assert manager.status["state"] == "error"
    assert git(unexpected, "for-each-ref") == "" and git(repo, "for-each-ref") == ""
    git(a.folder, "config", "--unset", f"remote.{a.remote_name}.pushurl")
    (Path(a.folder) / "reading").write_text("first")
    await manager.tick(force=True)
    original = git(repo, "rev-parse", a.branch)
    other = S.SyncManager(SimpleNamespace(session=None), str(tmp_path / "other"), {})
    same_name = project(other, "A")
    (Path(same_name.folder) / "reading").write_text("second")
    other.set_remote(same_name, "user", "boards")
    await other.tick(force=True)
    assert other.status["state"] == "diverged"
    assert git(repo, "rev-parse", a.branch) == original


@pytest.mark.asyncio
async def test_foreign_git_link_and_branch_changes_stop_sync(manager, tmp_path):
    a = project(manager, "A")
    b = project(manager, "B")
    repo = remote(tmp_path, "boards")
    manager.set_remote(b, "user", "boards")
    marker = Path(b.folder) / ".git"
    original = marker.read_text()
    marker.write_text((Path(a.folder) / ".git").read_text())
    assert S.git(b.folder, "status")[0] != 0
    (Path(b.folder) / "secret").write_text("B")
    await manager.tick(force=True)
    assert manager.dirty and manager.status["state"] == "error"
    assert git(a.folder, "status", "--porcelain") == ""
    marker.write_text(original)
    git(b.folder, "switch", "-q", "-c", "wrong-branch")
    await manager.tick(force=True)
    assert manager.dirty and "projects/b" in manager.status["error"]
    assert git(repo, "for-each-ref") == ""
    git(b.folder, "switch", "-q", "projects/b")
    await manager.tick(force=True)
    assert manager.status["state"] == "synced" and not manager.dirty
    assert git(repo, "show", "projects/b:secret") == "B"


def test_shared_repository_never_adopts_foreign_paths(manager, tmp_path):
    unrelated = remote(tmp_path, "unrelated")
    common = Path(manager.root) / S.SHARED_REPO
    common.parent.mkdir()
    common.symlink_to(unrelated)
    with pytest.raises(ValueError, match="shared project repository"):
        manager.create("Redirected", layout="shared")
    common.unlink()
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(common))
    with pytest.raises(ValueError, match="shared project repository"):
        manager.create("Unrelated", layout="shared")
    assert not manager.projects()
    assert not (unrelated / "worktrees").exists() and not (common / "worktrees").exists()
