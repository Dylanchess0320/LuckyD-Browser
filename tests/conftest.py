"""
Shared test fixtures and configuration for LuckyD Code.

Usage:
    pytest -v                       # Run all tests
    pytest -v -m "not slow"         # Skip slow tests
    pytest -v -m integration        # Only integration tests
    pytest --cov                    # With coverage
"""

from __future__ import annotations

import sys
from pathlib import Path

# Add project root to sys.path so tests can find core/, sandbox, etc.
# Works both locally and in CI with pip install -e .
_project_root = str(Path(__file__).resolve().parent.parent)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)


import contextlib
import json
import os
import tempfile
from collections.abc import AsyncGenerator, Generator
from pathlib import Path

import pytest

# 10.9: the shared per-user credentials file (%LOCALAPPDATA%/LuckyDBrowser/
# .env) is injected into os.environ by config.load_env() at IMPORT time, so
# the autouse fixture below cannot stop it — the first test that imports
# config/web_server/agent would flood the process with the developer's real
# saved keys and flip provider-rotation results (config.py now honors this
# override, the same one core/credentials.py already honors). Set it at
# collection time instead, pointing at a path that never exists; tests that
# exercise the real reader set their own per-test value (monkeypatch wins
# over this default).
os.environ.setdefault("LUCKYD_ENV_FILE", str(Path(tempfile.gettempdir()) / "luckyd-tests-user.env"))


# ── PySide6 stub-pollution guard ──────────────────────────────────────
# Many browser suites install MagicMock PySide6 modules into sys.modules at
# collection time (guarded by "not in sys.modules"). The first such file in
# a session used to win, silently downgrading every real-Qt test collected
# after it (test_palette_fix.py / test_fullscreen_state.py skipped with
# "needs a real PySide6" even on machines where PySide6 IS installed).
# conftest is imported before any test module, so decide the mode here,
# once: if a real PySide6 import works, preload its submodules into
# sys.modules (the guarded stub loops then no-op) and set
# LUCKYD_TEST_REAL_QT=1 — files that wholesale-replace sys.modules entries
# or mutate attributes on the PySide6 modules must check that flag and
# leave the real modules alone. With no PySide6 installed (headless CI)
# the flag is 0 and the historical stub behaviour is unchanged.
def _preload_real_pyside6() -> bool:
    import importlib

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    required = ("QtCore", "QtGui", "QtWidgets", "QtWebEngineCore", "QtWebEngineWidgets")
    try:
        importlib.import_module("PySide6")
        for _sub in required:
            importlib.import_module(f"PySide6.{_sub}")
    except Exception:
        return False
    for _sub in ("QtWebChannel", "QtNetwork", "QtPrintSupport", "QtTest"):
        with contextlib.suppress(Exception):
            importlib.import_module(f"PySide6.{_sub}")
    return True


os.environ.setdefault("LUCKYD_TEST_REAL_QT", "1" if _preload_real_pyside6() else "0")


# ── Disable API calls in tests ─────────────────────────────────────────
@pytest.fixture(autouse=True)
def _mock_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Prevent accidental API calls during testing.

    Set CODING_AGENT_TEST_API=1 to allow real API calls for integration tests.
    """
    if not os.environ.get("CODING_AGENT_TEST_API"):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-fake-key-for-testing-only")
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-fake-key")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-fake-key")
        monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")
        monkeypatch.setenv("ZAI_API_KEY", "sk-test-zai-key")
        monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test-openrouter-key")
        monkeypatch.setenv("CODING_AGENT_LOG_LEVEL", "CRITICAL")
        # Trajectory recording is on by default in production; keep it off
        # for the suite so agent.run() tests don't write data/trajectories/.
        # (test_trajectory.py opts back in per-test.)
        monkeypatch.setenv("CODING_AGENT_TRAJECTORY", "0")
        # 10.4: a developer's real Cline 402 marker must never flip suite
        # results — point the credit-state file at a per-test path that
        # starts nonexistent. (tests/test_cline_credit.py overrides this.)
        monkeypatch.setenv("LUCKYD_CLINE_CREDIT_STATE", str(tmp_path / "cline_credit_state.json"))
        # 10.5: same for the last-known-working record — a developer's real
        # ~/.luckyd/last_working_model.json must never reorder rotation in
        # the suite. (tests/test_last_working_105.py overrides this.)
        monkeypatch.setenv("LUCKYD_LAST_WORKING_STATE", str(tmp_path / "last_working_model.json"))
        # 10.9: same for the live free-detection cache — a developer's real
        # ~/.luckyd/free_models_cache.json (refreshed by actual LuckyD usage)
        # must never steer effective_free_priority()/best_free_provider() in
        # the suite. (tests/test_free_rotation.py, test_free_detection.py,
        # and test_1075_free_models.py set this per-test when they exercise
        # the cache path itself.)
        monkeypatch.setenv("LUCKYD_FREE_MODELS_CACHE", str(tmp_path / "free_models_cache.json"))
        # 10.7.4: same for the browser sidebar's saved provider pick — a
        # developer's real (gitignored) browser/data/settings.json (e.g.
        # ai_provider=cline-usage) must never steer resolve_provider_config().
        # tests/test_cov_providers.py exercises the real reader via its
        # module-level import, and per-test patches still override this.
        try:
            from core import providers as _providers

            monkeypatch.setattr(_providers, "_assistant_browser_settings", lambda: {})
        except Exception:
            pass
    # 10.5: the rotator's live active pair is module-global — reset it every
    # test so agent constructions can't leak state across tests.
    try:
        from core.free_rotation import reset_active_pair

        reset_active_pair()
    except Exception:
        pass


# ── Temporary directory fixtures ───────────────────────────────────────


@pytest.fixture
def tmp_project_dir() -> Generator[Path, None, None]:
    """Create a temporary project directory with some test files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        project_dir = Path(tmpdir)

        # Create some test files
        (project_dir / "test.py").write_text("# Test file\nprint('hello')", encoding="utf-8")
        (project_dir / "README.md").write_text("# Test Project\n", encoding="utf-8")
        (project_dir / "requirements.txt").write_text("pytest>=8.0\n", encoding="utf-8")
        (project_dir / ".env").write_text("# Test env\n", encoding="utf-8")

        # Create a subdirectory
        (project_dir / "src").mkdir(exist_ok=True)
        (project_dir / "src" / "__init__.py").write_text("", encoding="utf-8")
        (project_dir / "src" / "module.py").write_text(
            "def foo():\n    return 42\n", encoding="utf-8"
        )

        yield project_dir


@pytest.fixture
def tmp_memory_dir() -> Generator[Path, None, None]:
    """Create a temporary directory for memory store testing."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


# ── Async fixtures ─────────────────────────────────────────────────────


@pytest.fixture
async def async_context() -> AsyncGenerator[dict, None]:
    """Provide a shared async context dictionary."""
    ctx = {"counter": 0, "items": []}
    yield ctx


# ── Mock data fixtures ─────────────────────────────────────────────────


@pytest.fixture
def sample_messages() -> list[dict]:
    """Sample conversation messages for testing."""
    return [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "Hello, how are you?"},
        {"role": "assistant", "content": "I'm doing great! How can I help you today?"},
    ]


@pytest.fixture
def sample_tool_schema() -> dict:
    """Sample OpenAI tool schema for testing."""
    return {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read the contents of a file",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "The file path to read",
                    }
                },
                "required": ["path"],
            },
        },
    }


@pytest.fixture
def sample_model_response() -> dict:
    """Sample LLM response for testing."""
    return {
        "id": "test-response-id",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": "This is a test response.",
                },
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 50,
            "completion_tokens": 10,
            "total_tokens": 60,
        },
    }


# ── Configuration fixtures ─────────────────────────────────────────────


@pytest.fixture
def temp_config_file(tmp_project_dir: Path) -> Path:
    """Create a temporary config file."""
    config = {
        "model": "test-model",
        "temperature": 0.0,
        "max_tokens": 100,
        "max_turns": 5,
    }
    config_path = tmp_project_dir / "test_config.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")
    return config_path


# ── Helper markers ─────────────────────────────────────────────────────


def pytest_configure(config: pytest.Config) -> None:
    """Register custom markers."""
    config.addinivalue_line(
        "markers", "slow: marks tests as slow (deselect with '-m \"not slow\"')"
    )
    config.addinivalue_line("markers", "integration: marks tests as integration tests")
    config.addinivalue_line("markers", "network: marks tests that require network access")
    config.addinivalue_line("markers", "llm: marks tests that call an LLM API")
