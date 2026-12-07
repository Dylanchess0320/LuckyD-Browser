# /init - Scaffold an AGENTS.md for this repo

You are initializing project guidance for this repository. Explore the repo
first (top-level layout, entry points, build/test commands, config, linters,
test framework, visible conventions), then produce the guidance FILE — not
just a chat briefing:

1. If an AGENTS.md (or CLAUDE.md) already exists at the project root, read
   it, keep the content that is still accurate, and refresh only what is
   stale or missing.
2. Otherwise write a NEW `AGENTS.md` at the project root covering:
   - **What this project is** — one short paragraph.
   - **Build / test / run commands** — the exact commands that work here.
   - **Code conventions** — language version, linters/formatters, file
     layout, import rules, naming.
   - **Do-not-break rules** — contracts, registries, permission levels,
     manual wiring points a new contributor must not silently change.
3. Ask NO questions — infer everything from the repo; where you cannot
   verify something, note it inline (e.g. "verify: …") instead of blocking.
4. Report what you wrote: the file path, its section headings, and anything
   you could not determine from the repo alone.

Additional notes from the user: {args}

Keep the file compact (under ~120 lines): it is injected into every future
agent session for this project, so every line costs context in perpetuity.
