"""Compact repo map: symbols/signatures, relevance-ranked, token-budgeted.

An OpenCode-style repository map for the agent's context: every source
file distilled to its public shape (classes, functions with signatures,
first docstring line), ranked against the current task query, and
rendered inside a token budget. Python uses the real ``ast``; JS/TS get
a conservative regex pass (functions/classes/exports) — enough to point
the agent at the right file, which is the map's only job.

Consumed by the RepoMap tool (tools/repomap_tool.py); the agent calls it
early instead of Glob/Grep-ing blindly.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

#: Never walked, whatever the ignore file says.
SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "dist",
        "build",
        "target",
        "data",
        "logs",
        "archive",
        "coverage",
        ".idea",
        ".vscode",
    }
)

#: Extensions with symbol extraction (everything else is skipped).
CODE_EXTS = frozenset({".py", ".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs"})


def _estimate_tokens(text: str) -> int:
    """Chars/4 heuristic (matches core.context_manager.estimate_tokens)."""
    return max(1, len(text) // 4)


@dataclass
class _Symbol:
    name: str
    kind: str  # "class" | "def" | "method" | ...
    signature: str  # "def foo(a, b=1) -> str"
    doc: str = ""
    score: float = 0.0


@dataclass
class _FileSymbols:
    path: str  # repo-relative, forward slashes
    symbols: list[_Symbol] = field(default_factory=list)
    score: float = 0.0


_DocNode = ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef


def _first_doc(node: _DocNode) -> str:
    doc = ast.get_docstring(node)
    if not doc:
        return ""
    return doc.strip().splitlines()[0].strip()[:90]


def _python_symbols(source: str) -> list[_Symbol]:
    out: list[_Symbol] = []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return out

    def _sig(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        try:
            args = [a.arg for a in fn.args.args]
            args += [a.arg for a in fn.args.kwonlyargs]
            if fn.args.vararg:
                args.append("*" + fn.args.vararg.arg)
            if fn.args.kwarg:
                args.append("**" + fn.args.kwarg.arg)
            sig = f"def {fn.name}({', '.join(args)})"
            if isinstance(fn.returns, ast.Name):
                sig += f" -> {fn.returns.id}"
            return sig
        except Exception:
            return f"def {fn.name}(…)"

    def _walk(node: ast.AST, depth: int = 0) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append(_Symbol(child.name, "def", _sig(child), _first_doc(child)))
            elif isinstance(child, ast.ClassDef):
                base_names = [getattr(b, "id", getattr(b, "attr", "")) for b in child.bases]
                bases = "(" + ", ".join(n for n in base_names if n) + ")" if base_names else ""
                out.append(
                    _Symbol(child.name, "class", f"class {child.name}{bases}", _first_doc(child))
                )
                # Methods are emitted here — recursing into the class body
                # too would emit every method twice.
                for sub in child.body:
                    if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        out.append(
                            _Symbol(sub.name, "method", "  " + _sig(sub), _first_doc(sub))
                        )
                continue
            if depth < 1:
                _walk(child, depth + 1)

    _walk(tree)
    return out


_TS_FUNCTION_RE = re.compile(
    r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z0-9_$]+)\s*\(([^)]*)\)",
    re.MULTILINE,
)
_TS_CLASS_RE = re.compile(r"^\s*(?:export\s+)?(?:abstract\s+)?class\s+([A-Za-z0-9_$]+)", re.MULTILINE)
_TS_ARROW_RE = re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z0-9_$]+)\s*=\s*(?:async\s*)?\(", re.MULTILINE)


def _js_symbols(source: str) -> list[_Symbol]:
    out: list[_Symbol] = []
    for match in _TS_FUNCTION_RE.finditer(source):
        out.append(_Symbol(match.group(1), "def", f"function {match.group(1)}({match.group(2)})"))
    for match in _TS_CLASS_RE.finditer(source):
        out.append(_Symbol(match.group(1), "class", f"class {match.group(1)}"))
    for match in _TS_ARROW_RE.finditer(source):
        out.append(_Symbol(match.group(1), "def", f"const {match.group(1)} = (…)"))
    return out


def _iter_files(root: Path, max_files: int = 4000) -> list[Path]:
    """Code files under root, pruning heavy dirs while walking."""
    files: list[Path] = []
    stack: list[Path] = [root]
    while stack and len(files) < max_files:
        current = stack.pop()
        try:
            entries = sorted(current.iterdir(), key=lambda e: e.name)
        except Exception:
            continue
        for entry in entries:
            if entry.is_dir():
                if entry.name in SKIP_DIRS or entry.name.startswith("."):
                    continue
                stack.append(entry)
                continue
            if entry.suffix.lower() in CODE_EXTS:
                files.append(entry)
    return files


def _query_tokens(query: str) -> list[str]:
    return [t for t in re.split(r"[^A-Za-z0-9_]+", (query or "").lower()) if len(t) >= 3]


def collect_symbols(
    root: str | Path, max_files: int = 4000
) -> list[_FileSymbols]:
    """Every code file in the repo with its symbols (unranked)."""
    root = Path(root).expanduser().resolve()
    out: list[_FileSymbols] = []
    for path in _iter_files(root, max_files):
        rel = str(path.relative_to(root)).replace("\\", "/")
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        symbols = _python_symbols(source) if path.suffix == ".py" else _js_symbols(source)
        if symbols:
            out.append(_FileSymbols(rel, symbols))
    return out


def rank_files(
    files: list[_FileSymbols], query: str, limit: int = 60
) -> list[_FileSymbols]:
    """Relevance-rank files for the query (name hits > path hits > size)."""
    tokens = _query_tokens(query)
    for fs in files:
        score = 0.0
        if tokens:
            path_lower = fs.path.lower()
            for tok in tokens:
                if tok in path_lower:
                    score += 2.0
                for sym in fs.symbols:
                    if tok == sym.name.lower():
                        score += 3.0
                    elif tok in sym.signature.lower():
                        score += 1.0
                    elif sym.doc and tok in sym.doc.lower():
                        score += 0.5
        else:
            # No query: prefer files with more structure as a sane default.
            score = min(len(fs.symbols), 40) * 0.1
        fs.score = score
    ranked = sorted(files, key=lambda f: (-f.score, f.path))
    return ranked[:limit]


def render_repo_map(
    files: list[_FileSymbols], max_tokens: int = 3000, per_file: int = 12
) -> str:
    """Render the ranked map within a token budget (chars/4 estimate)."""
    lines: list[str] = []
    used = 0
    shown_files = 0
    shown_symbols = 0
    truncated = False
    for fs in files:
        header = f"{fs.path}:"
        if used + _estimate_tokens(header) > max_tokens:
            truncated = True
            break
        lines.append(header)
        used += _estimate_tokens(header)
        shown_files += 1
        for sym in fs.symbols[:per_file]:
            text = f"  {sym.signature}" + (f"  # {sym.doc}" if sym.doc else "")
            if used + _estimate_tokens(text) > max_tokens:
                truncated = True
                break
            lines.append(text)
            used += _estimate_tokens(text)
            shown_symbols += 1
        else:
            continue
        break
    header_line = f"# repo map — {shown_files} file(s), {shown_symbols} symbol(s)"
    out = [header_line, *lines]
    if truncated:
        out.append("… (token budget reached — raise it or narrow the query)")
    return "\n".join(out)


def build_repo_map(
    query: str = "",
    max_tokens: int = 3000,
    root: str | Path = ".",
    max_files: int = 4000,
) -> str:
    """The whole pipeline: collect → rank → budgeted render."""
    files = collect_symbols(root, max_files=max_files)
    ranked = rank_files(files, query)
    return render_repo_map(ranked, max_tokens=max_tokens)
