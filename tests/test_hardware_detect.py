"""Hardware-aware local-model recommendation: pure logic + live probe sanity."""

from __future__ import annotations

from core.hardware_detect import (
    HardwareProfile,
    detect_hardware,
    hardware_report,
    ollama_server_status,
    parse_nvidia_smi_csv,
    recommend_local_model,
    status_line,
)


def _profile(
    ram_gb: float = 0.0,
    vram_gb: float | None = None,
    unified: bool = False,
    gpu_name: str = "",
) -> HardwareProfile:
    return HardwareProfile(
        cpu_cores=8,
        ram_gb=ram_gb,
        gpu_name=gpu_name,
        vram_gb=vram_gb,
        unified_memory=unified,
    )


def test_parse_nvidia_smi_csv() -> None:
    assert parse_nvidia_smi_csv("NVIDIA GeForce RTX 4070, 12282\n") == (
        "NVIDIA GeForce RTX 4070",
        12282 / 1024.0,
    )
    assert parse_nvidia_smi_csv("") is None
    assert parse_nvidia_smi_csv("garbage line\n") is None


def test_recommendation_tiers_by_effective_memory() -> None:
    # Discrete GPU: bounded by VRAM, not system RAM.
    rec = recommend_local_model(_profile(ram_gb=64, vram_gb=12.0, gpu_name="RTX 4070"))
    assert rec.model == "qwen2.5:14b"
    assert rec.inference == "gpu"
    # CPU-only: conservative 50% of RAM.
    assert recommend_local_model(_profile(ram_gb=32)).model == "qwen2.5:14b"
    assert recommend_local_model(_profile(ram_gb=16)).model == "qwen2.5:7b"
    assert recommend_local_model(_profile(ram_gb=8)).model == "llama3.2:3b"
    # Apple unified memory: 70% of RAM.
    rec = recommend_local_model(_profile(ram_gb=24, unified=True, gpu_name="Apple M3"))
    assert rec.model == "qwen2.5:14b"
    assert rec.inference == "unified-memory"
    # Big GPU reaches the top tier.
    assert recommend_local_model(_profile(vram_gb=32.0)).model == "qwen2.5:32b"


def test_unknown_hardware_gets_smallest_model_and_says_so() -> None:
    rec = recommend_local_model(HardwareProfile())
    assert rec.model == "llama3.2:1b"
    assert "unknown" in rec.rationale
    line = status_line(HardwareProfile(), rec)
    assert "GPU unknown" in line
    assert "? cores" in line


class _FakeOllamaResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self, _n=-1):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_ollama_server_status_reachable_with_models(monkeypatch) -> None:
    import json

    body = json.dumps({"models": [{"name": "qwen2.5:7b"}, {"name": "llama3.2:3b"}]}).encode()
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=None: _FakeOllamaResponse(body)
    )
    status = ollama_server_status()
    assert status["reachable"] is True
    assert status["models"] == ["qwen2.5:7b", "llama3.2:3b"]


def test_ollama_server_status_reachable_no_models(monkeypatch) -> None:
    import json

    body = json.dumps({"models": []}).encode()
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda req, timeout=None: _FakeOllamaResponse(body)
    )
    status = ollama_server_status()
    assert status["reachable"] is True
    assert status["models"] == []
    assert "no models pulled" in str(status["detail"])


def test_ollama_server_status_unreachable_is_honest(monkeypatch) -> None:
    def refused(req, timeout=None):
        raise ConnectionRefusedError("no server")

    monkeypatch.setattr("urllib.request.urlopen", refused)
    status = ollama_server_status()
    assert status["reachable"] is False
    assert status["models"] == []
    assert "ollama serve" in str(status["detail"])


def test_detect_hardware_never_raises_and_is_sane() -> None:
    profile = detect_hardware()
    assert profile.cpu_cores >= 1
    assert profile.ram_gb > 0  # this test environment has RAM; 0 would mean probe broke
    report = hardware_report()
    assert report["recommended_model"]["model"]  # type: ignore[index]
    assert "recommended local model" in str(report["status_line"])
