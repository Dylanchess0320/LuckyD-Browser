"""Git-native workflow (continuation item 4): auto-commit-per-change,
compact repo map, and the /diff + /autocommit slash commands.

All git work happens in throwaway temp repositories — the real repo is
never touched.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from core.git_workflow import (
    AutoCommitTracker,
    _repo_root,
    get_autocommit,
    reset_for_tests,
)
from core.repo_map import (
    build_repo_map,
    collect_symbols,
    rank_files,
    render_repo_map,
)
from core.slash_commands import handle_slash


def _git(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=30
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """A fresh git repo with identity configured."""
    root = tmp_path / "repo"
    root.mkdir()
    _git("init", "-q", cwd=root)
    _git("config", "user.name", "LuckyD Test", cwd=root)
    _git("config", "user.email", "test@example.com", cwd=root)
    return root


@pytest.fixture()
def tracker():
    reset_for_tests()
    t = get_autocommit()
    t.enabled = False
    yield t
    reset_for_tests()


def _log_count(root: Path) -> int:
    proc = _git("rev-list", "--count", "HEAD", cwd=root)
    return int(proc.stdout.strip()) if proc.returncode == 0 else 0


def _clean_tree(root: Path) -> bool:
    proc = _git("status", "--porcelain", cwd=root)
    return proc.returncode == 0 and not proc.stdout.strip()


# ── AutoCommitTracker ────────────────────────────────────────────────────


class TestAutoCommit:
    def test_repo_root_detection(self, repo: Path):
        sub = repo / "a" / "b"
        sub.mkdir(parents=True)
        assert Path(_repo_root(sub)).resolve() == repo.resolve()

    def test_non_repo_is_none(self, tmp_path: Path):
        assert _repo_root(tmp_path) is None

    def test_disabled_by_default(self, tracker):
        assert tracker.enabled is False
        assert tracker.status().startswith("Auto-commit: off")

    def test_env_enables(self, monkeypatch, tmp_path: Path):
        monkeypatch.setenv("LUCKYD_AUTOCOMMIT", "1")
        t = AutoCommitTracker()
        assert t.enabled is True

    def test_baseline_commits_dirty_work(self, tracker, repo: Path):
        (repo / "existing.txt").write_text("user's work in progress\n", encoding="utf-8")
        note = tracker.set_enabled(True, cwd=repo)
        assert "Baseline" in note
        assert _clean_tree(repo)
        assert _log_count(repo) == 1
        log = _git("log", "-1", "--pretty=%B", cwd=repo).stdout
        assert "baseline" in log

    def test_baseline_skipped_when_clean(self, tracker, repo: Path):
        (repo / "seed.txt").write_text("seed\n", encoding="utf-8")
        _git("add", "-A", cwd=repo)
        _git("commit", "-m", "seed", "--no-verify", cwd=repo)
        note = tracker.set_enabled(True, cwd=repo)
        assert "Baseline" not in note
        assert _log_count(repo) == 1

    def test_each_change_its_own_commit(self, tracker, repo: Path):
        tracker.set_enabled(True, cwd=repo)
        a = repo / "a.txt"
        a.write_text("one\n", encoding="utf-8")
        note = tracker.record_change(str(a), "write", context="add feature one")
        assert "auto-commit" in note
        b = repo / "b.txt"
        b.write_text("two\n", encoding="utf-8")
        note2 = tracker.record_change(str(b), "write", context="add feature two")
        assert "auto-commit" in note2
        # clean tree at ON -> no baseline commit; one commit per change.
        assert _log_count(repo) == 2
        log = _git("log", "--pretty=%B", cwd=repo).stdout
        assert "agent(write): a.txt" in log
        assert "agent(write): b.txt" in log
        assert "Task: add feature one" in log
        assert _clean_tree(repo)

    def test_edit_uses_relative_path_from_repo_root(self, tracker, repo: Path):
        tracker.set_enabled(True, cwd=repo)
        sub = repo / "src"
        sub.mkdir()
        f = sub / "mod.py"
        f.write_text("x = 1\n", encoding="utf-8")
        note = tracker.record_change(str(f), "edit")
        assert "auto-commit" in note
        show = _git("show", "--pretty=", "--name-only", "HEAD", cwd=repo).stdout
        assert "src/mod.py" in show

    def test_off_means_no_commits(self, tracker, repo: Path):
        f = repo / "x.txt"
        f.write_text("x\n", encoding="utf-8")
        note = tracker.record_change(str(f), "write")
        assert note == ""
        assert _log_count(repo) == 0

    def test_non_repo_silent(self, tracker, tmp_path: Path):
        tracker.set_enabled(True, cwd=tmp_path)  # not a repo: no baseline note
        f = tmp_path / "x.txt"
        f.write_text("x\n", encoding="utf-8")
        note = tracker.record_change(str(f), "write")
        assert note == ""

    def test_diff_view_lists_session_commits(self, tracker, repo: Path):
        tracker.set_enabled(True, cwd=repo)
        f = repo / "x.txt"
        f.write_text("x\n", encoding="utf-8")
        tracker.record_change(str(f), "write")
        view = tracker.diff_view(cwd=repo)
        assert "Session commits:" in view
        assert "agent(write): x.txt" in view or "write x.txt" in view
        assert "Working tree clean." in view
        f.write_text("dirty again\n", encoding="utf-8")
        view2 = tracker.diff_view(cwd=repo)
        assert "Working tree (uncommitted):" in view2

    def test_diff_view_outside_repo(self, tracker, tmp_path: Path):
        assert "not inside a git repository" in tracker.diff_view(cwd=tmp_path)


# ── slash commands ───────────────────────────────────────────────────────


class TestSlashCommands:
    def test_autocommit_toggle_and_status(self, tracker, repo: Path, monkeypatch):
        monkeypatch.chdir(repo)
        handled, out = handle_slash("/autocommit status")
        assert handled and out.startswith("Auto-commit: off")
        handled, out = handle_slash("/autocommit on")
        assert handled and "Auto-commit ON" in out
        assert tracker.enabled is True
        handled, out = handle_slash("/autocommit off")
        assert handled and "Auto-commit OFF" in out
        assert tracker.enabled is False

    def test_diff_command(self, tracker, repo: Path, monkeypatch):
        monkeypatch.chdir(repo)
        handled, out = handle_slash("/diff")
        assert handled
        assert "No auto-commits this session" in out

    def test_diff_outside_repo(self, tracker, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        handled, out = handle_slash("/diff")
        assert handled and "not inside a git repository" in out

    def test_help_lists_new_commands(self):
        handled, out = handle_slash("/help")
        assert handled
        assert "/diff" in out
        assert "/autocommit" in out


# ── file-tools integration (Write/Edit auto-commit) ──────────────────────


class TestFileToolIntegration:
    @pytest.mark.asyncio
    async def test_write_auto_commits(self, tracker, repo: Path, monkeypatch):
        monkeypatch.chdir(repo)
        tracker.set_enabled(True, cwd=repo)
        from tools.file_tools import WriteTool

        out = await WriteTool().execute(file_path=str(repo / "new.txt"), content="hi\n")
        assert out.error is False
        assert "auto-commit" in out.text
        assert _clean_tree(repo)
        assert _log_count(repo) == 1

    @pytest.mark.asyncio
    async def test_edit_auto_commits(self, tracker, repo: Path, monkeypatch):
        monkeypatch.chdir(repo)
        f = repo / "code.txt"
        f.write_text("alpha\n", encoding="utf-8")
        _git("add", "-A", cwd=repo)
        _git("commit", "-m", "seed", "--no-verify", cwd=repo)
        tracker.set_enabled(True, cwd=repo)
        from tools.file_tools import EditTool

        out = await EditTool().execute(
            file_path=str(f), old_string="alpha", new_string="beta"
        )
        assert out.error is False
        assert "auto-commit" in out.text
        assert _clean_tree(repo)
        assert _log_count(repo) == 2  # seed + the edit (no baseline: clean at ON)
        log = _git("log", "-1", "--pretty=%B", cwd=repo).stdout
        assert "agent(edit): code.txt" in log

    @pytest.mark.asyncio
    async def test_disabled_write_has_no_note(self, tracker, repo: Path, monkeypatch):
        monkeypatch.chdir(repo)
        from tools.file_tools import WriteTool

        out = await WriteTool().execute(file_path=str(repo / "plain.txt"), content="x\n")
        assert "auto-commit" not in out.text
        assert _log_count(repo) == 0


# ── repo map ─────────────────────────────────────────────────────────────


@pytest.fixture()
def fake_repo(tmp_path: Path) -> Path:
    root = tmp_path / "maprepo"
    (root / "core").mkdir(parents=True)
    (root / "web").mkdir(parents=True)
    (root / "node_modules" / "junk").mkdir(parents=True)
    (root / "__pycache__").mkdir()
    (root / "core" / "passwords.py").write_text(
        '''"""Password storage module."""

def encrypt_password(plain: str, salt: str) -> str:
    """Encrypt a password with the given salt."""
    return plain + salt


class PasswordStore:
    """DPAPI-backed password storage."""

    def __init__(self, path):
        self.path = path

    def load(self):
        return {}


def unrelated_helper(x):
    return x
''',
        encoding="utf-8",
    )
    (root / "web" / "server.ts").write_text(
        "export function startServer(port: number) {\n"
        "  return port;\n}\n"
        "export class RequestHandler {\n"
        "  handle() { return 1; }\n}\n",
        encoding="utf-8",
    )
    (root / "node_modules" / "junk" / "noise.py").write_text(
        "def noisy_function_should_not_appear():\n    pass\n", encoding="utf-8"
    )
    (root / "__pycache__" / "x.py").write_text("def cached():\n    pass\n", encoding="utf-8")
    return root


class TestRepoMap:
    def test_collect_skips_heavy_dirs(self, fake_repo: Path):
        files = collect_symbols(fake_repo)
        paths = [f.path for f in files]
        assert any("passwords.py" in p for p in paths)
        assert any("server.ts" in p for p in paths)
        assert not any("node_modules" in p for p in paths)
        assert not any("__pycache__" in p for p in paths)

    def test_python_symbols_with_signatures_and_docs(self, fake_repo: Path):
        files = {f.path: f for f in collect_symbols(fake_repo)}
        key = next(k for k in files if k.endswith("passwords.py"))
        syms = files[key].symbols
        names = [s.name for s in syms]
        assert "encrypt_password" in names
        assert "PasswordStore" in names
        assert "load" in names  # method, one level
        sig = next(s for s in syms if s.name == "encrypt_password")
        assert "plain" in sig.signature and "salt" in sig.signature
        assert "Encrypt a password" in sig.doc
        assert any(s.doc.startswith("DPAPI-backed") for s in syms)

    def test_js_symbols(self, fake_repo: Path):
        files = {f.path: f for f in collect_symbols(fake_repo)}
        key = next(k for k in files if k.endswith("server.ts"))
        names = [s.name for s in files[key].symbols]
        assert "startServer" in names
        assert "RequestHandler" in names

    def test_rank_by_query(self, fake_repo: Path):
        files = collect_symbols(fake_repo)
        ranked = rank_files(files, "password storage dpapi")
        assert ranked[0].path.endswith("passwords.py")
        ranked_none = rank_files(files, "startserver request")
        assert ranked_none[0].path.endswith("server.ts")

    def test_render_respects_token_budget(self, fake_repo: Path):
        files = collect_symbols(fake_repo)
        ranked = rank_files(files, "password")
        text = render_repo_map(ranked, max_tokens=30)
        assert "token budget reached" in text
        # The budget governs the counted symbol/file lines; header and
        # truncation marker are small fixed extras.
        small = build_repo_map("password", max_tokens=60, root=fake_repo)
        assert _tokens(small) <= 60 + 40
        big = build_repo_map("password", max_tokens=3000, root=fake_repo)
        assert _tokens(big) > _tokens(small)

    def test_full_pipeline_shape(self, fake_repo: Path):
        text = build_repo_map("password storage", max_tokens=3000, root=fake_repo)
        assert text.startswith("# repo map")
        assert "passwords.py" in text
        assert "PasswordStore" in text

    def test_empty_query_still_maps(self, fake_repo: Path):
        text = build_repo_map("", max_tokens=2000, root=fake_repo)
        assert text.startswith("# repo map")


def _tokens(text: str) -> int:
    return max(1, len(text) // 4)


# ── repomap tool ─────────────────────────────────────────────────────────


class TestRepoMapTool:
    def test_in_always_advertised(self):
        from core.agent_loop import ALWAYS_ADVERTISED_TOOLS

        assert "repomap" in ALWAYS_ADVERTISED_TOOLS

    def test_registered_by_agent_import(self):
        import agent  # noqa: F401
        from tools.registry import registry

        assert registry.get("repomap") is not None

    @pytest.mark.asyncio
    async def test_execute_budget_clamp(self, fake_repo: Path, monkeypatch):
        monkeypatch.chdir(fake_repo)
        from tools.repomap_tool import RepoMapTool

        out = await RepoMapTool().execute(query="password", max_tokens=10)
        assert not out.error
        assert "# repo map" in out.text

    def test_permission_always_allow(self):
        from core.approval_hook import resolve_permission_level
        from tools.registry import registry

        tool = registry.get("repomap")
        level = resolve_permission_level("repomap", tool)
        assert level.value.upper() == "ALWAYS_ALLOW"
