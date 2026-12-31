"""`lucky-code doctor` — provider, sandbox, hardware & mesh diagnostics.

Extracted from main.py (Phase 4 decomposition). Behavior-preserving:
`main._cli_doctor` remains as a thin wrapper for existing callers/tests.
Doctor must never die on diagnostics — every probe is guarded.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def run_doctor(args: list[str]) -> None:
    """lucky-code doctor [--json] — provider & Multi Agent Terminal per-backend health check."""

    from core.providers import (
        detect_provider,
        is_cline_credit_exhausted,
        resolve_provider_config,
    )

    try:
        from browser.browser_core.terminal_server import mesh_doctor
    except ImportError:
        bc = str(Path(__file__).resolve().parent.parent / "browser" / "browser_core")
        if bc not in sys.path:
            sys.path.insert(0, bc)
        from terminal_server import mesh_doctor  # type: ignore

    cfg = resolve_provider_config()
    mesh_rows = mesh_doctor()
    cline_exhausted = is_cline_credit_exhausted()
    free_fallback = detect_provider() or "ollama"
    # Ollama *configuration* is not server health (Phase 2 honesty fix):
    # probe the server directly so "READY" means models really answer.
    try:
        from core.hardware_detect import ollama_server_status

        ollama_info: dict = ollama_server_status()  # type: ignore[assignment]
    except Exception as _ol_exc:  # doctor must never die on diagnostics
        ollama_info = {
            "reachable": False,
            "models": [],
            "detail": f"ollama probe unavailable: {_ol_exc}",
        }
    ollama_ready = bool(ollama_info.get("reachable") and ollama_info.get("models"))
    # OS-sandbox tier for untrusted-code execution (Phase 1): reported
    # honestly — "restricted-fallback" whenever no OS mechanism is active.
    try:
        from core.code_sandbox import sandbox_status

        _sb = sandbox_status()
        sandbox_info: dict = {**_sb.to_dict(), "status_line": _sb.status_line()}
    except Exception as _sb_exc:  # doctor must never die on diagnostics
        sandbox_info = {
            "tier": "restricted-fallback",
            "backend": "none",
            "detail": f"could not determine sandbox status: {_sb_exc}",
            "status_line": "[sandbox] restricted-fallback (status unavailable)",
        }
    # Hardware-aware local-model advice (Phase 2): detected honestly —
    # unknown GPU/RAM is reported as unknown, never guessed.
    try:
        from core.hardware_detect import hardware_report

        hardware_info: dict = hardware_report()
    except Exception as _hw_exc:  # doctor must never die on diagnostics
        hardware_info = {
            "recommended_model": {"model": "llama3.2:3b"},
            "status_line": f"hardware detection unavailable: {_hw_exc}",
        }

    if "--json" in args:
        payload = {
            "active_provider": cfg.get("provider", ""),
            "active_model": cfg.get("model", ""),
            "cline_credit_exhausted": cline_exhausted,
            "ollama_ready": ollama_ready,
            "ollama_server": ollama_info,
            "recommended_fallback": free_fallback,
            "mesh_backends": mesh_rows,
            "sandbox": sandbox_info,
            "hardware": hardware_info,
        }
        print(json.dumps(payload, indent=2))
        return

    print("\nLuckyD Code & Multi Agent Terminal Doctor")
    print("=" * 68)
    print(f"  Active Provider : {cfg.get('provider', '?')} ({cfg.get('model', '?')})")
    print(
        f"  Cline Credits   : {'EXHAUSTED ($0 — auto-degrades to ' + free_fallback + ')' if cline_exhausted else 'OK / not tripped'}"
    )
    if ollama_ready:
        _models = ", ".join(str(m) for m in ollama_info.get("models", [])[:4])
        _ollama_line = f"READY ({len(ollama_info.get('models', []))} model(s): {_models})"
    elif ollama_info.get("reachable"):
        _rec_model = str(hardware_info.get("recommended_model", {}).get("model") or "llama3.2:3b")
        _ollama_line = f"no models pulled — try: ollama pull {_rec_model}"
    else:
        _ollama_line = str(ollama_info.get("detail") or "offline / no models")
    print(f"  Local Ollama    : {_ollama_line}")
    print(f"  Code Sandbox    : {sandbox_info['status_line']}")
    print(f"  Local Hardware  : {hardware_info['status_line']}")
    print("\nMulti Agent Terminal Backends (free vs keyed vs credit-billed):")
    print(f"  {'Backend':<18} {'Tier':<14} {'Binary':<10} {'Auth/Env':<12} Status")
    print("  " + "-" * 64)
    for r in mesh_rows:
        bin_str = "found" if r["installed"] else "missing"
        auth_str = "ready" if r["auth_ok"] else "missing key"
        status_str = "READY" if r["ready"] else str(r["detail"])
        print(f"  {r['label']!s:<18} {r['tier']!s:<14} {bin_str:<10} {auth_str:<12} {status_str}")
    ready_count = sum(1 for r in mesh_rows if r["ready"])
    print(f"\n  Summary: {ready_count}/{len(mesh_rows)} mesh backends ready.\n")
