"""
Benchmark harness — measure agent performance on standard coding tasks.

Runs a suite of tasks against the agent and measures:
  - Success rate (did it complete the task?)
  - Latency (how long did it take?)
  - Token usage (how much did it cost?)
  - Quality score (self-reflection rating)
  - Regression detection (compare against baseline)

Usage:
    python -m tests.benchmarks --suite quick
    python -m tests.benchmarks --suite full --baseline results/baseline.json
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class BenchmarkTask:
    """A single benchmark task."""

    id: str
    name: str
    description: str
    prompt: str
    expected_output: str | None = None  # If set, check for exact/substring match
    expected_files: list[str] = field(default_factory=list)  # Files that should be created/modified
    expected_file_contents: dict[str, str] = field(
        default_factory=dict
    )  # path -> required substring in the file's final content
    expected_error: str | None = None  # If set, success = the run raised and the message matches
    timeout_sec: int = 60
    tags: list[str] = field(default_factory=list)  # e.g., ["code_gen", "refactor", "debug"]
    difficulty: str = "medium"  # easy, medium, hard


@dataclass
class TaskResult:
    """Result of running a single benchmark task."""

    task_id: str
    success: bool
    output: str
    latency_ms: float
    tokens_used: int = 0
    cost_usd: float = 0.0
    quality_score: float = 0.0
    error: str | None = None
    reflection_score: float | None = None


@dataclass
class BenchmarkSuite:
    """A collection of benchmark tasks."""

    name: str
    tasks: list[BenchmarkTask]
    description: str = ""


@dataclass
class BenchmarkReport:
    """Aggregated results from running a benchmark suite."""

    suite_name: str
    total_tasks: int
    succeeded: int
    failed: int
    success_rate: float
    total_latency_ms: float
    avg_latency_ms: float
    total_tokens: int
    total_cost_usd: float
    avg_quality_score: float
    results: list[TaskResult] = field(default_factory=list)
    timestamp: str = ""
    # Provenance/context for the run (e.g. deterministic scripted smoke vs
    # live model eval). Optional so older saved reports still load.
    metadata: dict[str, Any] = field(default_factory=dict)

    def compare_to(self, baseline: BenchmarkReport) -> dict[str, Any]:
        """Compare this report to a baseline, identifying regressions."""
        comparison = {
            "success_rate_delta": self.success_rate - baseline.success_rate,
            "latency_delta_ms": self.avg_latency_ms - baseline.avg_latency_ms,
            "cost_delta_usd": self.total_cost_usd - baseline.total_cost_usd,
            "quality_delta": self.avg_quality_score - baseline.avg_quality_score,
            "regressions": [],
            "improvements": [],
        }

        # Per-task comparison
        baseline_by_id = {r.task_id: r for r in baseline.results}
        for result in self.results:
            baseline_result = baseline_by_id.get(result.task_id)
            if baseline_result:
                if baseline_result.success and not result.success:
                    comparison["regressions"].append(
                        {
                            "task_id": result.task_id,
                            "issue": "was passing, now failing",
                            "error": result.error,
                        }
                    )
                elif not baseline_result.success and result.success:
                    comparison["improvements"].append(
                        {
                            "task_id": result.task_id,
                            "issue": "was failing, now passing",
                        }
                    )
                elif result.latency_ms > baseline_result.latency_ms * 2:
                    comparison["regressions"].append(
                        {
                            "task_id": result.task_id,
                            "issue": f"2x slower ({baseline_result.latency_ms:.0f}ms → {result.latency_ms:.0f}ms)",
                        }
                    )

        return comparison


# ── Pre-built Benchmark Suites ─────────────────────────────────────────

QUICK_SUITE = BenchmarkSuite(
    name="quick",
    description="Fast smoke tests — 5 tasks, ~2 minutes",
    tasks=[
        BenchmarkTask(
            id="q1_read",
            name="Read a file",
            description="Read a Python file and report its contents",
            prompt="Read the file core/config.py and tell me the first 3 settings defined",
            expected_output=None,
            timeout_sec=10,
            tags=["file_io", "read"],
            difficulty="easy",
        ),
        BenchmarkTask(
            id="q2_grep",
            name="Search for pattern",
            description="Find all function definitions in a file",
            prompt="Use Grep to find all 'def ' lines in core/agent.py",
            expected_output="def ",
            timeout_sec=10,
            tags=["search", "grep"],
            difficulty="easy",
        ),
        BenchmarkTask(
            id="q3_math",
            name="Simple calculation",
            description="Do a basic math operation",
            prompt="What is 17 * 23 + 456? Just give me the number.",
            expected_output="847",
            timeout_sec=10,
            tags=["reasoning", "math"],
            difficulty="easy",
        ),
        BenchmarkTask(
            id="q4_write",
            name="Write a file",
            description="Create a simple Python file",
            prompt="Write a file called /tmp/test_benchmark.py with a function that returns 'hello'",
            expected_files=["/tmp/test_benchmark.py"],
            timeout_sec=15,
            tags=["file_io", "write"],
            difficulty="easy",
        ),
        BenchmarkTask(
            id="q5_list",
            name="List directory",
            description="List files in a directory",
            prompt="Use Glob to list all .py files in the core/ directory",
            expected_output=".py",
            timeout_sec=10,
            tags=["file_io", "list"],
            difficulty="easy",
        ),
    ],
)

CODE_GEN_SUITE = BenchmarkSuite(
    name="code_gen",
    description="Code generation tasks — write functions, classes, scripts",
    tasks=[
        BenchmarkTask(
            id="cg1_fibonacci",
            name="Fibonacci function",
            description="Write a fibonacci function",
            prompt="Write a Python function `fibonacci(n)` that returns the nth Fibonacci number. Include memoization. Save it to /tmp/fib.py",
            expected_files=["/tmp/fib.py"],
            timeout_sec=30,
            tags=["code_gen", "algorithms"],
            difficulty="easy",
        ),
        BenchmarkTask(
            id="cg2_api_client",
            name="Simple API client",
            description="Write a basic HTTP API client class",
            prompt="Write a Python class `APIClient` with methods get/post/put/delete using the `requests` library. Include error handling. Save to /tmp/api_client.py",
            expected_files=["/tmp/api_client.py"],
            timeout_sec=45,
            tags=["code_gen", "api"],
            difficulty="medium",
        ),
        BenchmarkTask(
            id="cg3_sql_schema",
            name="SQL schema design",
            description="Design a database schema for a blog",
            prompt="Write SQL CREATE TABLE statements for a blog database with users, posts, comments, and tags. Include foreign keys and indexes. Save to /tmp/schema.sql",
            expected_files=["/tmp/schema.sql"],
            timeout_sec=30,
            tags=["code_gen", "sql"],
            difficulty="medium",
        ),
        BenchmarkTask(
            id="cg4_async_scraper",
            name="Async web scraper",
            description="Write an async web scraper",
            prompt="Write an async Python function that fetches multiple URLs concurrently using aiohttp, with a semaphore limit of 5. Save to /tmp/scraper.py",
            expected_files=["/tmp/scraper.py"],
            timeout_sec=45,
            tags=["code_gen", "async"],
            difficulty="hard",
        ),
    ],
)

DEBUG_SUITE = BenchmarkSuite(
    name="debug",
    description="Debugging tasks — find and fix bugs",
    tasks=[
        BenchmarkTask(
            id="db1_off_by_one",
            name="Off-by-one error",
            description="Fix an off-by-one error in a loop",
            prompt="This code has a bug:\n\n```python\ndef sum_first_n(n):\n    total = 0\n    for i in range(1, n):\n        total += i\n    return total\n```\n\nIt should sum 1 to n inclusive. Fix it and explain the bug.",
            expected_output="range(1, n + 1)",
            timeout_sec=15,
            tags=["debug", "logic"],
            difficulty="easy",
        ),
        BenchmarkTask(
            id="db2_race_condition",
            name="Race condition",
            description="Identify and fix a race condition",
            prompt="This async code has a race condition:\n\n```python\nimport asyncio\ncounter = 0\n\nasync def increment():\n    global counter\n    temp = counter\n    await asyncio.sleep(0)\n    counter = temp + 1\n\nasync def main():\n    await asyncio.gather(*[increment() for _ in range(100)])\n    print(counter)  # Expected 100, often less\n```\n\nFix it using asyncio.Lock.",
            expected_output="asyncio.Lock",
            timeout_sec=30,
            tags=["debug", "async", "concurrency"],
            difficulty="hard",
        ),
    ],
)

REFACTOR_SUITE = BenchmarkSuite(
    name="refactor",
    description="Refactoring tasks — improve code quality",
    tasks=[
        BenchmarkTask(
            id="rf1_extract_function",
            name="Extract function",
            description="Extract repeated code into a function",
            prompt="Refactor this code to extract the validation logic into a reusable function:\n\n```python\ndef create_user(data):\n    if not data.get('name') or len(data['name']) < 2:\n        raise ValueError('Invalid name')\n    if not data.get('email') or '@' not in data['email']:\n        raise ValueError('Invalid email')\n    # ... create user\n\ndef update_user(data):\n    if not data.get('name') or len(data['name']) < 2:\n        raise ValueError('Invalid name')\n    if not data.get('email') or '@' not in data['email']:\n        raise ValueError('Invalid email')\n    # ... update user\n```",
            expected_output="def validate",
            timeout_sec=30,
            tags=["refactor", "dry"],
            difficulty="medium",
        ),
    ],
)

ALL_SUITES = {
    "quick": QUICK_SUITE,
    "code_gen": CODE_GEN_SUITE,
    "debug": DEBUG_SUITE,
    "refactor": REFACTOR_SUITE,
}


# ── Benchmark Runner ───────────────────────────────────────────────────


class BenchmarkRunner:
    """Run benchmark suites and generate reports.

    Usage:
        runner = BenchmarkRunner(agent_fn=my_agent.run)
        report = await runner.run_suite("quick")
        runner.save_report(report, "results/quick_baseline.json")
    """

    def __init__(
        self,
        agent_fn: Callable | None = None,
        reflection_engine=None,
        output_dir: str = "benchmark_results",
    ):
        self.agent_fn = agent_fn
        self.reflection_engine = reflection_engine
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    async def run_suite(self, suite_name: str) -> BenchmarkReport:
        """Run all tasks in a benchmark suite."""
        suite = ALL_SUITES.get(suite_name)
        if suite is None:
            raise ValueError(f"Unknown suite: {suite_name}. Available: {list(ALL_SUITES.keys())}")

        results: list[TaskResult] = []

        for task in suite.tasks:
            print(f"  [{task.id}] {task.name}...", end=" ", flush=True)
            result = await self._run_task(task)
            results.append(result)
            status = "ok" if result.success else "FAIL"
            print(f"{status} ({result.latency_ms:.0f}ms)")

        # Aggregate
        succeeded = sum(1 for r in results if r.success)
        total_latency = sum(r.latency_ms for r in results)
        total_tokens = sum(r.tokens_used for r in results)
        total_cost = sum(r.cost_usd for r in results)
        quality_scores = [r.quality_score for r in results if r.quality_score > 0]

        report = BenchmarkReport(
            suite_name=suite_name,
            total_tasks=len(results),
            succeeded=succeeded,
            failed=len(results) - succeeded,
            success_rate=succeeded / len(results) if results else 0,
            total_latency_ms=total_latency,
            avg_latency_ms=total_latency / len(results) if results else 0,
            total_tokens=total_tokens,
            total_cost_usd=total_cost,
            avg_quality_score=sum(quality_scores) / len(quality_scores) if quality_scores else 0,
            results=results,
            timestamp=time.strftime("%Y-%m-%d %H:%M:%S"),
        )

        return report

    async def _run_task(self, task: BenchmarkTask) -> TaskResult:
        """Run a single benchmark task."""
        start = time.monotonic()

        try:
            if self.agent_fn is None:
                # No agent — simulate
                return TaskResult(
                    task_id=task.id,
                    success=True,
                    output="[simulated]",
                    latency_ms=0,
                    error=None,
                )

            # Run the agent (bounded: a hung agent fails the task, not the suite)
            timeout = task.timeout_sec if task.timeout_sec and task.timeout_sec > 0 else 300
            try:
                output = await asyncio.wait_for(self._call_agent(task.prompt), timeout=timeout)
            except asyncio.TimeoutError:
                latency = (time.monotonic() - start) * 1000
                return TaskResult(
                    task_id=task.id,
                    success=False,
                    output="",
                    latency_ms=latency,
                    error=f"Timed out after {timeout}s",
                )
            latency = (time.monotonic() - start) * 1000

            # Check success
            success = self._check_success(task, output)

            # Optional: run reflection
            reflection_score = None
            if self.reflection_engine:
                try:
                    reflection = await self.reflection_engine.reflect(task.prompt, output)
                    reflection_score = reflection.overall_score
                except Exception:
                    pass

            return TaskResult(
                task_id=task.id,
                success=success,
                output=output[:500],  # Truncate for report
                latency_ms=latency,
                reflection_score=reflection_score,
            )

        except Exception as e:
            latency = (time.monotonic() - start) * 1000
            err = f"{type(e).__name__}: {e}"
            # expected_error tasks succeed when the agent rejects as specified
            # (e.g. a clear oversize-input error) instead of failing silently.
            if task.expected_error and task.expected_error.lower() in err.lower():
                return TaskResult(
                    task_id=task.id,
                    success=True,
                    output="",
                    latency_ms=latency,
                    error=None,
                )
            return TaskResult(
                task_id=task.id,
                success=False,
                output="",
                latency_ms=latency,
                error=err,
            )

    async def _call_agent(self, prompt: str) -> str:
        """Call the agent function."""
        if self.agent_fn is None:
            return "[no agent configured]"

        result = self.agent_fn(prompt)
        if asyncio.iscoroutine(result):
            return await result
        return str(result)

    def _check_success(self, task: BenchmarkTask, output: str) -> bool:
        """Check if a task was completed successfully."""
        # Check expected output (substring match)
        if task.expected_output and task.expected_output.lower() not in output.lower():
            return False

        # Check expected files
        if not all(Path(file_path).exists() for file_path in task.expected_files):
            return False

        # Check expected file contents (substring match per file)
        for file_path, needle in task.expected_file_contents.items():
            try:
                content = Path(file_path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                return False
            if needle not in content:
                return False

        return True

    def save_report(self, report: BenchmarkReport, filename: str | None = None):
        """Save a benchmark report to JSON."""
        if filename is None:
            filename = f"{report.suite_name}_{time.strftime('%Y%m%d_%H%M%S')}.json"

        path = self.output_dir / filename
        data = asdict(report)
        path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
        print(f"\nReport saved to {path}")

    def load_baseline(self, filename: str) -> BenchmarkReport | None:
        """Load a baseline report for comparison."""
        path = self.output_dir / filename
        if not path.exists():
            return None

        data = json.loads(path.read_text(encoding="utf-8"))
        # Reconstruct TaskResult objects
        results = [TaskResult(**r) for r in data.pop("results", [])]
        return BenchmarkReport(results=results, **data)


# ── YAML suites ────────────────────────────────────────────────────────────


def load_suite_from_yaml(path: str | Path, suite_name: str = "evals") -> BenchmarkSuite:
    """Load a suite from one YAML task file or a directory of them.

    Each document maps onto BenchmarkTask fields (id + prompt required;
    expected_output is coerced to str since graders substring-match).
    """
    import yaml

    root = Path(path)
    files = sorted(root.glob("*.yaml")) if root.is_dir() else [root]
    if not files:
        raise ValueError(f"No eval tasks found under {root}")
    tasks = []
    for file in files:
        data = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
        if not data.get("id") or not str(data.get("prompt", "")).strip():
            raise ValueError(f"Eval task {file} needs 'id' and 'prompt'")
        expected = data.get("expected_output")
        tasks.append(
            BenchmarkTask(
                id=str(data["id"]),
                name=str(data.get("name", data["id"])),
                description=str(data.get("description", "")),
                prompt=str(data["prompt"]),
                expected_output=None if expected is None else str(expected),
                expected_files=list(data.get("expected_files", [])),
                timeout_sec=int(data.get("timeout_sec", 60)),
                tags=list(data.get("tags", [])),
                difficulty=str(data.get("difficulty", "medium")),
            )
        )
    return BenchmarkSuite(name=suite_name, tasks=tasks)


# ── CLI ────────────────────────────────────────────────────────────────


def regression_exit_code(comparison: dict[str, Any] | None) -> int:
    """Process exit for a baseline comparison: 2 on regressions, else 0."""
    if comparison and comparison.get("regressions"):
        return 2
    return 0


async def main(argv: list[str] | None = None) -> int:
    """CLI entry point for running benchmarks."""
    import argparse

    parser = argparse.ArgumentParser(description="Run agent benchmarks")
    parser.add_argument(
        "--suite",
        default="quick",
        choices=[*list(ALL_SUITES.keys()), "evals"],
        help="Benchmark suite to run ('evals' loads tests/evals/*.yaml)",
    )
    parser.add_argument("--baseline", help="Baseline report JSON for comparison")
    parser.add_argument(
        "--output", default="benchmark_results", help="Output directory for reports"
    )
    parser.add_argument(
        "--suite-dir",
        default=None,
        help="YAML task directory for --suite evals (default: tests/evals)",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Run tasks against the real configured agent (needs keys or Ollama); "
        "without it the harness runs in simulate mode",
    )
    parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="Exit 2 when the --baseline comparison reports regressions",
    )
    parser.add_argument(
        "--save-baseline",
        default=None,
        metavar="NAME",
        help="Also save this report as NAME.json for future --baseline runs",
    )
    args = parser.parse_args(argv)

    if args.suite == "evals":
        evals_dir = args.suite_dir or str(Path(__file__).parent / "evals")
        ALL_SUITES["evals"] = load_suite_from_yaml(evals_dir)

    print(f"Running benchmark suite: {args.suite}")
    print(f"Tasks: {len(ALL_SUITES[args.suite].tasks)}")
    print()

    agent_fn = None
    if args.live:
        import os

        from config import get_config
        from core.agent_loop import CodingAgent

        os.environ["CODING_AGENT_TRAJECTORY"] = "1"
        cfg = get_config()
        live_agent = CodingAgent(
            api_key=cfg["api_key"],
            base_url=cfg["base_url"],
            model=cfg["model"],
            temperature=cfg.get("temperature", 0.0),
            max_tokens=cfg.get("max_tokens", 8192),
        )
        agent_fn = live_agent.run

    runner = BenchmarkRunner(agent_fn=agent_fn, output_dir=args.output)
    report = await runner.run_suite(args.suite)

    print(f"\n{'=' * 50}")
    print(f"Results: {report.succeeded}/{report.total_tasks} passed ({report.success_rate:.0%})")
    print(f"Avg latency: {report.avg_latency_ms:.0f}ms")
    print(f"Total cost: ${report.total_cost_usd:.4f}")
    if report.avg_quality_score > 0:
        print(f"Avg quality: {report.avg_quality_score:.2f}")

    # Compare to baseline
    exit_code = 0
    if args.baseline:
        baseline = runner.load_baseline(args.baseline)
        if baseline:
            comparison = report.compare_to(baseline)
            print("\nBaseline comparison:")
            print(f"  Success rate: {comparison['success_rate_delta']:+.0%}")
            print(f"  Latency: {comparison['latency_delta_ms']:+.0f}ms")
            if comparison["regressions"]:
                print(f"  Regressions: {len(comparison['regressions'])}")
                for reg in comparison["regressions"]:
                    print(f"    - {reg['task_id']}: {reg['issue']}")
            if comparison["improvements"]:
                print(f"  Improvements: {len(comparison['improvements'])}")
            if args.fail_on_regression:
                exit_code = regression_exit_code(comparison)

    runner.save_report(report)
    if args.save_baseline:
        runner.save_report(report, f"{args.save_baseline}.json")
    return exit_code


if __name__ == "__main__":
    import asyncio

    raise SystemExit(asyncio.run(main()))


import asyncio
