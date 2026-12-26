# mypy typing debt — burn-down list

The CI mypy gate is **hard** (any error in any module fails the build).

**Debt as of 2026-12-23 (v11.3.3+): 0 errors in 0 modules.**

The 17 remaining grandfathered modules were burned down in one pass and the
`ignore_errors = true` override block was removed from `pyproject.toml`. All
235 source files now pass the hard gate with no module-level exclusions.

## Burn-down history

- **2026-12-23 (v11.3.3+):** Removed the final 17 grandfathered modules
  (`core.advanced_debugging`, `core.advanced_memory`, `core.agent_loop`,
  `core.approval_hook`, `core.code_sandbox`, `core.mcp_client`,
  `core.multi_model_orchestrator`, `core.parallel_executor`,
  `core.project_intelligence`, `core.run_lock`,
  `features.deep_research.graph`,
  `features.deep_research.models.openai_compat`,
  `features.deep_research.runtime.tui`, `llm.anthropic_client`,
  `memory.embeddings`, `memory.graph`, `memory.store`) — 71 errors fixed
  with explicit annotations, Optional guards, and loop-variable renames.
- **2026-10-19 (v10.7.5):** Burned down 22 more modules — 100% strict mypy
  coverage across all of `tools/` and `browser/`.
- **2026-10-19 (v10.7.4):** Burned down 18 modules.
- **2026-09-13:** 13 stale `# type: ignore` comments removed
  (`warn_unused_ignores`), 7 missing variable annotations added.

## Policy going forward

- Any new module must pass `mypy` clean; do not add module-level
  `ignore_errors` overrides.
- Prefer real types/fixes over `# type: ignore` (and keep
  `warn_unused_ignores` honest so stale ignores are removed).
