"""Hardware-aware local-model recommendation (Phase 2).

Detects CPU cores, RAM, and GPU/VRAM (NVIDIA / AMD ROCm / Apple Silicon
unified memory) and recommends the strongest Ollama model with reliable
tool-calling that this machine can actually run — instead of blindly
defaulting everyone to ``llama3.2:3b``.

Honesty rules (same as the sandbox tiers): anything a probe could not
determine is reported as unknown, never guessed; size/speed figures are
labelled estimates. Every probe is exception-safe and time-bounded —
``detect_hardware()`` never raises, because ``doctor`` calls it.
"""

from __future__ import annotations

import contextlib
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, field

_PROBE_TIMEOUT_S = 5

# (model, approx. weights size in GiB on Ollama) — strongest tool-calling
# model first at each capability tier boundary. Sizes are the published
# Ollama library weights sizes, rounded; treat as estimates.
_MODEL_TIERS: tuple[tuple[float, str, float], ...] = (
    (28.0, "qwen2.5:32b", 19.4),
    (12.0, "qwen2.5:14b", 9.0),
    (7.0, "qwen2.5:7b", 4.7),
    (3.5, "llama3.2:3b", 2.0),
    (0.0, "llama3.2:1b", 1.3),
)


@dataclass
class HardwareProfile:
    """Detected local hardware. 0/empty/None means 'could not determine'."""

    cpu_cores: int = 0
    ram_gb: float = 0.0
    gpu_name: str = ""
    vram_gb: float | None = None
    gpu_source: str = "none"  # nvidia-smi | rocm-smi | apple-silicon | none
    unified_memory: bool = False  # Apple Silicon: GPU shares system RAM
    platform: str = field(default_factory=lambda: platform.system().lower())

    @property
    def effective_memory_gb(self) -> float:
        """Memory realistically available to one local model, in GiB.

        Conservative by design: a discrete GPU is bounded by its VRAM;
        Apple unified memory shares RAM with the OS; CPU inference must
        leave headroom for the OS and the app itself.
        """
        if self.unified_memory:
            return self.ram_gb * 0.7
        if self.vram_gb:
            return self.vram_gb
        return self.ram_gb * 0.5

    def to_dict(self) -> dict[str, object]:
        return {
            "cpu_cores": self.cpu_cores,
            "ram_gb": round(self.ram_gb, 1),
            "gpu_name": self.gpu_name or "unknown",
            "vram_gb": round(self.vram_gb, 1) if self.vram_gb else None,
            "gpu_source": self.gpu_source,
            "unified_memory": self.unified_memory,
            "effective_memory_gb": round(self.effective_memory_gb, 1),
            "platform": self.platform,
        }


@dataclass
class LocalModelRecommendation:
    model: str
    est_size_gb: float
    effective_memory_gb: float
    inference: str  # gpu | unified-memory | cpu
    rationale: str

    def to_dict(self) -> dict[str, object]:
        return {
            "model": self.model,
            "est_size_gb": self.est_size_gb,
            "effective_memory_gb": round(self.effective_memory_gb, 1),
            "inference": self.inference,
            "rationale": self.rationale,
        }


def recommend_local_model(profile: HardwareProfile) -> LocalModelRecommendation:
    """Strongest tool-calling Ollama model this profile can run smoothly."""
    effective = profile.effective_memory_gb
    _floor, model, est_gb = next(
        (tier for tier in _MODEL_TIERS if effective >= tier[0]),
        _MODEL_TIERS[-1],
    )
    if profile.unified_memory:
        inference = "unified-memory"
        basis = "unified RAM"
    elif profile.vram_gb:
        inference = "gpu"
        basis = f"{profile.gpu_name} VRAM"
    else:
        inference = "cpu"
        basis = "system RAM (CPU inference, conservative 50% budget)"
    rationale = (
        f"{effective:.1f} GiB effective memory ({basis}) fits {model} "
        f"(~{est_gb:.1f} GiB weights, estimate) with headroom"
    )
    if profile.ram_gb == 0 and profile.vram_gb is None:
        rationale += "; hardware unknown, recommending the smallest model"
    return LocalModelRecommendation(
        model=model,
        est_size_gb=est_gb,
        effective_memory_gb=effective,
        inference=inference,
        rationale=rationale,
    )


def status_line(profile: HardwareProfile, rec: LocalModelRecommendation) -> str:
    cores = str(profile.cpu_cores) if profile.cpu_cores else "?"
    ram = f"{profile.ram_gb:.1f} GiB" if profile.ram_gb else "unknown"
    if profile.vram_gb:
        gpu = f"{profile.gpu_name} ({profile.vram_gb:.1f} GiB VRAM)"
    elif profile.unified_memory:
        gpu = f"{profile.gpu_name} (unified memory)"
    elif profile.gpu_name:
        gpu = profile.gpu_name
    else:
        gpu = "unknown"
    return (
        f"{cores} cores · {ram} RAM · GPU {gpu} · recommended local model "
        f"{rec.model} (~{rec.est_size_gb:.1f} GiB, {rec.inference} inference est.)"
    )


# ── Probes (all best-effort, never raise) ───────────────────────────────


def _run_probe(argv: list[str]) -> str:
    exe = shutil.which(argv[0])
    if not exe:
        return ""
    try:
        proc = subprocess.run(
            [exe, *argv[1:]],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def parse_nvidia_smi_csv(text: str) -> tuple[str, float] | None:
    """Parse `nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits`."""
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2:
            try:
                mib = float(parts[1])
            except ValueError:
                continue
            if mib > 0:
                return parts[0], mib / 1024.0
    return None


def _detect_ram_gb() -> float:
    try:
        import psutil

        return float(psutil.virtual_memory().total) / 1024**3
    except Exception:
        pass
    try:
        sysconf = getattr(os, "sysconf", None)  # POSIX only
        if sysconf is None:
            raise AttributeError("os.sysconf unavailable")
        pages = sysconf("SC_PHYS_PAGES")
        page_size = sysconf("SC_PAGE_SIZE")
        return float(pages * page_size) / 1024**3
    except (AttributeError, OSError, ValueError):
        return 0.0


def _detect_gpu(profile: HardwareProfile) -> None:
    nvidia = _run_probe(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"]
    )
    parsed = parse_nvidia_smi_csv(nvidia) if nvidia else None
    if parsed:
        profile.gpu_name, profile.vram_gb = parsed
        profile.gpu_source = "nvidia-smi"
        return
    rocm = _run_probe(["rocm-smi", "--showmeminfo", "vram"])
    if rocm:
        for line in rocm.splitlines():
            if "Total Memory" in line and ":" in line:
                try:
                    profile.vram_gb = int(line.rsplit(":", 1)[1].strip()) / 1024**3
                    profile.gpu_name = "AMD (ROCm)"
                    profile.gpu_source = "rocm-smi"
                    return
                except ValueError:
                    break
    if profile.platform == "darwin":
        brand = _run_probe(["sysctl", "-n", "machdep.cpu.brand_string"]).strip()
        if "Apple" in brand:
            profile.gpu_name = brand
            profile.gpu_source = "apple-silicon"
            profile.unified_memory = True


def detect_hardware() -> HardwareProfile:
    """Best-effort hardware profile; unknown fields stay 0/empty/None."""
    profile = HardwareProfile(
        cpu_cores=os.cpu_count() or 0,
        ram_gb=_detect_ram_gb(),
    )
    with contextlib.suppress(Exception):  # doctor must never die on diagnostics
        _detect_gpu(profile)
    return profile


def hardware_report() -> dict[str, object]:
    """Profile + recommendation + status line, as one doctor-ready dict."""
    profile = detect_hardware()
    rec = recommend_local_model(profile)
    return {
        **profile.to_dict(),
        "recommended_model": rec.to_dict(),
        "status_line": status_line(profile, rec),
    }


def ollama_server_status(timeout_s: float = 1.5) -> dict[str, object]:
    """Is a local Ollama server actually answering, and with which models?

    Provider *configuration* is not server health: an absent Ollama binary
    used to make `doctor` claim "READY (models installed)". This probes
    127.0.0.1:11434/api/tags directly (short timeout, never raises) so the
    status line can say exactly what is true and what to do about it.
    """
    import json
    import urllib.request

    url = "http://127.0.0.1:11434/api/tags"
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # nosec B310 -- fixed loopback URL, no redirects followed to file://
            payload = json.loads(resp.read(1_000_000).decode("utf-8", "replace"))
    except Exception as exc:
        return {
            "reachable": False,
            "models": [],
            "detail": (
                f"no Ollama server answering at 127.0.0.1:11434 ({type(exc).__name__}); "
                "install Ollama and run `ollama serve`, or ignore local models"
            ),
        }
    models = [
        str(m.get("name") or "")
        for m in payload.get("models", [])
        if isinstance(m, dict) and m.get("name")
    ]
    return {
        "reachable": True,
        "models": models,
        "detail": (
            f"Ollama server reachable with {len(models)} model(s)"
            if models
            else "Ollama server reachable but no models pulled yet"
        ),
    }
