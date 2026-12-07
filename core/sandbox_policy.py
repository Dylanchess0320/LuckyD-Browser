"""OS sandbox for agent tool execution (essentials round, item 2).

The pragmatic Windows-first sandbox. True kernel-level confinement on
Windows needs Job Objects + WFP filters — out of scope for a first step —
so this is enforced at the TOOL LAYER: a before_tool hook that refuses
any Read/Write/Edit/Bash/PowerShell/Process/Http-family call that
violates the policy, BEFORE the approval hook and before the tool ever
runs. The gate is single-sourced (like sandbox.py's BLOCKLIST rule):
every entry point that registers ApprovalHook also registers
SandboxHook, and the agent loop treats a non-None hook result as the
tool's output, so the refused call never executes.

Modes — deliberately SEPARATE from the approval gates (ask/auto/step-
through live in trust/policy.json; these live in trust/sandbox.json):

* ``full-access``  (default) — current behaviour, nothing changes.
* ``workspace-write`` — reads, writes and exec are confined to the
  workspace roots (the checkout + any user-added root). Absolute paths
  outside the roots are refused — for file tools by resolved path, for
  shell commands by scanning the command text for Windows/UNC/~/ Unix
  absolute paths and the ``cwd`` argument.
* ``read-only`` — reads anywhere are fine; writes and command execution
  are refused everywhere.

Network — enforced whenever the sandbox is engaged (read-only or
workspace-write):

* outbound network from agent tools is OFF by default: Http/WebFetch/
  WebMCPCall/WebSearch are refused, and shell commands with network
  indicators (curl/wget/iwr/https:///git clone/pip install/…) are
  refused;
* domain allow/deny rules punch through: with the network enabled and
  an allowlist, only listed domains (suffix match: ``pypi.org`` covers
  ``files.pypi.org``) may be reached; deny rules always win.

Honesty: every refusal names the rule that fired and how to change it
(the /sandbox command or trust/sandbox.json). Command-text scanning is
documented as heuristic — env-var-indirection paths (``%APPDATA%``
prefixed) can't be resolved statically, so commands naming such paths
are treated as outside (fail closed).

Storage: ``~/.luckyd/trust/sandbox.json`` (LUCKYD_DATA_DIR overrides —
same store as the trust policy, per "pick the one that already stores
rules").
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from core.hooks import AgentPlugin, HookContext

SANDBOX_MODES = ("read-only", "workspace-write", "full-access")


def _data_dir() -> Path:
    override = os.environ.get("LUCKYD_DATA_DIR")
    base = Path(override) if override else Path.home() / ".luckyd"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _default_workspace_root() -> str:
    """The checkout the CLI runs from (config.PROJECT_DIR, cwd fallback)."""
    try:
        from config import PROJECT_DIR

        return str(Path(PROJECT_DIR).resolve())
    except Exception:
        return str(Path.cwd().resolve())


# ── policy ────────────────────────────────────────────────────────────

class SandboxPolicy:
    """Persistent sandbox rules: mode, extra roots, network allow/deny."""

    def __init__(self, path: Path | None = None):
        self.path = path or (_data_dir() / "trust" / "sandbox.json")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._data: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "version": 1,
            "mode": "full-access",
            "extra_roots": [],
            "network": {"enabled": False, "allowed_domains": [], "denied_domains": []},
        }
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data.update({k: v for k, v in loaded.items() if k in data})
            except (json.JSONDecodeError, OSError):
                pass
        if data["mode"] not in SANDBOX_MODES:
            data["mode"] = "full-access"
        return data

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    # -- mode ----------------------------------------------------------
    @property
    def mode(self) -> str:
        return self._data.get("mode", "full-access")

    def set_mode(self, mode: str) -> None:
        if mode not in SANDBOX_MODES:
            raise ValueError(f"invalid sandbox mode: {mode}")
        with self._lock:
            self._data["mode"] = mode
            self._save()

    @property
    def engaged(self) -> bool:
        """True when any confinement applies (not full-access)."""
        return self.mode != "full-access"

    # -- roots -----------------------------------------------------------
    @property
    def roots(self) -> list[str]:
        return [_default_workspace_root()] + [
            str(r) for r in self._data.get("extra_roots", [])
        ]

    def add_root(self, root: str) -> None:
        root = str(Path(root).expanduser().resolve())
        with self._lock:
            roots = [str(r) for r in self._data.get("extra_roots", [])]
            if root not in roots:
                roots.append(root)
            self._data["extra_roots"] = roots
            self._save()

    def remove_root(self, root: str) -> None:
        root = str(Path(root).expanduser().resolve())
        with self._lock:
            self._data["extra_roots"] = [
                r for r in self._data.get("extra_roots", []) if str(r) != root
            ]
            self._save()

    # -- network ---------------------------------------------------------
    @property
    def network(self) -> dict[str, Any]:
        return self._data.get("network", {}) or {}

    def set_network(self, enabled: bool) -> None:
        with self._lock:
            net = dict(self.network)
            net["enabled"] = bool(enabled)
            self._data["network"] = net
            self._save()

    def allow_domain(self, domain: str) -> None:
        self._domain_rule("allowed_domains", domain, add=True)

    def deny_domain(self, domain: str) -> None:
        self._domain_rule("denied_domains", domain, add=True)

    def remove_allowed_domain(self, domain: str) -> None:
        self._domain_rule("allowed_domains", domain, add=False)

    def _domain_rule(self, key: str, domain: str, add: bool) -> None:
        domain = str(domain or "").strip().lower().lstrip(".")
        if not domain:
            return
        with self._lock:
            net = dict(self.network)
            rules = [d.lower() for d in net.get(key, [])]
            if add and domain not in rules:
                rules.append(domain)
            if not add:
                rules = [d for d in rules if d != domain]
            net[key] = rules
            self._data["network"] = net
            self._save()

    # -- decisions ---------------------------------------------------------
    def path_allowed(self, path: str, action: str) -> tuple[bool, str]:
        """(allowed, reason) for a concrete file/dir path.

        action: "read" | "write" | "exec". read-only mode allows reads
        anywhere (it is the no-mutation mode) but no writes/exec at all;
        workspace-write confines all three to the roots.
        """
        if not self.engaged:
            return True, ""
        if action in ("write", "exec") and self.mode == "read-only":
            return False, (
                f"Sandbox is read-only: {action} operations are refused "
                "everywhere (/sandbox workspace-write or full-access to change)."
            )
        if action == "read" and self.mode == "read-only":
            return True, ""
        target = _normcase(path)
        for root in self.roots:
            norm_root = _normcase(root)
            if target == norm_root or target.startswith(norm_root.rstrip("\\/") + os.sep):
                return True, ""
        return False, (
            f"Sandbox confinement: {action} outside the workspace root is "
            f"refused ({path}). /sandbox add-root <path> to allow it."
        )

    def command_allowed(self, command: str, cwd: str = "") -> tuple[bool, str]:
        """(allowed, reason) for a shell command under the current mode."""
        if not self.engaged:
            return True, ""
        if self.mode == "read-only":
            return False, (
                "Sandbox is read-only: command execution is refused "
                "(/sandbox workspace-write or full-access to change)."
            )
        command = str(command or "")
        # cwd must be inside the roots.
        if cwd and cwd.strip():
            ok, reason = self.path_allowed(cwd, "exec")
            if not ok:
                return False, f"Sandbox confinement: cwd outside the workspace: {reason}"
        # Absolute paths named in the command must be inside the roots.
        for candidate in _ABS_PATH_RE.findall(command):
            ok, reason = self.path_allowed(candidate, "read")
            if not ok:
                return False, (
                    f"Sandbox confinement: command references a path outside "
                    f"the workspace root ('{candidate}'). /sandbox add-root "
                    "<path> to allow it."
                )
        return self.network_allowed_for_command(command)

    def network_allowed(self, url_or_host: str) -> tuple[bool, str]:
        """(allowed, reason) for an agent HTTP-family call."""
        if not self.engaged:
            return True, ""
        net = self.network
        if not net.get("enabled", False):
            return False, (
                "Sandbox network policy: outbound network is off "
                "(/sandbox network on, or allow a domain)."
            )
        host = _host_of(url_or_host)
        if not host:
            return True, ""
        denied = [d.lower() for d in net.get("denied_domains", [])]
        allowed = [d.lower() for d in net.get("allowed_domains", [])]
        if _matches_domain(host, denied):
            return False, f"Sandbox network policy: domain '{host}' is denied."
        if allowed and not _matches_domain(host, allowed):
            return False, (
                f"Sandbox network policy: domain '{host}' is not on the "
                "allowlist (/sandbox allow-domain <domain>)."
            )
        return True, ""

    def network_allowed_for_command(self, command: str) -> tuple[bool, str]:
        """(allowed, reason) for network activity inside a shell command."""
        if not self.engaged:
            return True, ""
        net = self.network
        cmd_lower = str(command or "").lower()
        indicators = _NETWORK_INDICATORS
        if not any(ind in cmd_lower for ind in indicators):
            return True, ""
        if not net.get("enabled", False):
            return False, (
                "Sandbox network policy: this command reaches the network "
                f"({', '.join(i for i in indicators if i in cmd_lower)[:80]}…) "
                "and outbound network is off (/sandbox network on)."
            )
        for host in _DOMAIN_RE.findall(str(command or "")):
            ok, reason = self.network_allowed(host)
            if not ok:
                return False, (
                    f"Sandbox network policy: command targets '{host}' — "
                    f"{reason}"
                )
        return True, ""


# ── helpers (module-level: unit-testable without the policy) ───────────

def _normcase(path: str | Path) -> str:
    try:
        return os.path.normcase(str(Path(str(path)).expanduser().resolve()))
    except (OSError, RuntimeError, ValueError):
        return os.path.normcase(str(path))


#: Windows drive paths, UNC shares, home-relative and Unix-style absolutes.
#: All groups are non-capturing: findall must return plain path strings.
_ABS_PATH_RE = re.compile(
    r"(?://(?:/[A-Za-z][^/\s\"']+)*/?|[A-Za-z]:[\\/][^\s\"']*|(?<![\\\w])~[\\/][^\s\"']*|(?<![.\w])/[A-Za-z][\w\-./]*)"
)
_DOMAIN_RE = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}\b", re.IGNORECASE)
_NETWORK_INDICATORS = (
    "curl", "wget", "invoke-webrequest", "invoke-restmethod", "iwr ", "irm ",
    "https://", "http://", "requests.", "urllib", "aiohttp", "httpx",
    "socket.connect", "test-netconnection", "resolve-dnsname", "ssh ",
    "scp ", "sftp ", "ftp ", "git clone", "git pull", "git push", "git fetch",
    "pip install", "pip download", "npm install", "yarn add", "pnpm add",
    "nuget", "winget", "choco", "cargo install", "go get",
)


def _host_of(url_or_host: str) -> str:
    raw = str(url_or_host or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        try:
            from urllib.parse import urlparse

            return (urlparse(raw).hostname or "").lower()
        except ValueError:
            return ""
    match = _DOMAIN_RE.search(raw)
    return match.group(0).lower() if match else ""


def _matches_domain(host: str, rules: list[str]) -> bool:
    host = str(host or "").lower().strip(".")
    for rule in rules:
        rule = str(rule or "").lower().strip(".")
        if not rule:
            continue
        if host == rule or host.endswith("." + rule):
            return True
    return False


# ── process-wide instance ─────────────────────────────────────────────

_policy: SandboxPolicy | None = None
_policy_lock = threading.Lock()


def get_sandbox_policy() -> SandboxPolicy:
    global _policy
    with _policy_lock:
        if _policy is None:
            _policy = SandboxPolicy()
        return _policy


def reset_sandbox_policy_for_tests() -> None:
    """Drop the cached instance so a new LUCKYD_DATA_DIR takes effect."""
    global _policy
    with _policy_lock:
        _policy = None


# ── the hook ────────────────────────────────────────────────────────────

#: tool name (lowercase) → family
_READ_TOOLS = {"read", "glob", "grep", "filesearch"}
_WRITE_TOOLS = {"write", "edit"}
_EXEC_TOOLS = {"bash", "powershell"}
_NETWORK_TOOLS = {"http", "webfetch", "webmcpcall", "webmcpshim", "websearch"}
_PATH_ARGS = ("file_path", "path", "dir", "directory", "root")
_EXEC_OPS = {"start"}


def _refusal(tool_args: dict, message: str) -> dict:
    return {
        "role": "tool",
        "tool_call_id": str(tool_args.get("_id", "unknown")),
        "content": f"Error: {message}",
    }


class SandboxHook(AgentPlugin):
    """Refuse tool calls that violate the sandbox policy (before approval)."""

    name = "sandbox"

    def __init__(self, policy: SandboxPolicy | None = None):
        self._policy = policy

    @property
    def policy(self) -> SandboxPolicy:
        if self._policy is None:
            self._policy = get_sandbox_policy()
        return self._policy

    def before_tool(self, tool_name: str, tool_args: dict, ctx: HookContext) -> dict | None:
        try:
            return self._check(tool_name, tool_args)
        except Exception as exc:  # fail closed, like the approval gate
            return _refusal(
                tool_args,
                f"sandbox check failed for '{tool_name}' ({exc}); tool "
                "execution blocked (fail closed).",
            )

    def _check(self, tool_name: str, tool_args: dict) -> dict | None:
        name = (tool_name or "").lower()
        policy = self.policy
        if not policy.engaged:
            return None  # full-access: today's behaviour, zero overhead

        if name in _READ_TOOLS:
            for arg in _PATH_ARGS:
                value = str(tool_args.get(arg, "") or "").strip()
                if value:
                    ok, reason = policy.path_allowed(value, "read")
                    if not ok:
                        return _refusal(tool_args, reason)
            return None

        if name in _WRITE_TOOLS:
            value = str(tool_args.get("file_path", "") or "").strip()
            ok, reason = policy.path_allowed(value, "write")
            if not ok:
                return _refusal(tool_args, reason)
            return None

        if name in _EXEC_TOOLS:
            ok, reason = policy.command_allowed(
                str(tool_args.get("command", "") or ""),
                str(tool_args.get("cwd", "") or ""),
            )
            if not ok:
                return _refusal(tool_args, reason)
            return None

        if name == "process":
            op = str(tool_args.get("op", "") or "").lower()
            if op in _EXEC_OPS:
                ok, reason = policy.command_allowed(
                    str(tool_args.get("command", "") or ""),
                    str(tool_args.get("cwd", "") or ""),
                )
                if not ok:
                    return _refusal(tool_args, reason)
            return None

        if name in _NETWORK_TOOLS:
            target = str(
                tool_args.get("url", "") or tool_args.get("query", "") or ""
            )
            ok, reason = policy.network_allowed(target)
            if not ok:
                return _refusal(tool_args, reason)
            return None

        return None
