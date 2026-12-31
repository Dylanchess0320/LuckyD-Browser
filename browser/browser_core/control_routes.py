"""Control API route catalog (extracted from control_server.py, Phase 4).

Pure data: (route, about) pairs rendered by GET /help. Behavior lives in
control_server.py; this module keeps the catalog diff-able and importable
without dragging in the server (tests read _ROUTES via control_server's
re-export).
"""

from __future__ import annotations

ROUTES = (
    ("GET  /help", "this route list"),
    ("GET  /dashboard", "live new-tab dashboard (HTML hub of the platform)"),
    ("GET  /mesh", "Multi Agent Terminal — four parallel terminal sessions in one workspace"),
    ("GET  /mesh/doctor", "per-backend Multi Agent Terminal health check + tier labels (JSON)"),
    ("GET  /chat", "LuckyD Chat - local controls + optional Hub chat/Claw tasks"),
    (
        "GET  /chat/state",
        "Chat status: reachability + last-seen for Hub and Claw, plus provider state (JSON)",
    ),
    (
        "POST /chat/provider",
        '{"provider": "…|auto"} — pin the chat provider (persisted, survives restart)',
    ),
    (
        "GET  /chat/handoff",
        "shared handoff log: latest note + count (JSON)",
    ),
    (
        "POST /chat/handoff",
        '{"source": "…", "text": "…"} — append a handoff note every surface can read',
    ),
    (
        "GET  /chat/cards",
        "proactive Hub cards: current (undismissed) growth-watch cards (JSON)",
    ),
    (
        "POST /chat/cards",
        '{"type": "github_stars|discord_members", "from": N, "to": N, '
        '"new_stargazers": […]} — ingest one growth-watch change as a card',
    ),
    (
        "POST /chat/cards/dismiss",
        '{"id": "…"} — dismiss a card so it stops rendering',
    ),
    ("POST /chat/send", '{"messages": [{"role", "content"}...]} — send to the Hub chat route'),
    ("GET  /chat/tasks", "Claw task list (JSON, proxied)"),
    (
        "POST /chat/task",
        '{"project": "…", "prompt": "…", "profile": "look|build"} — submit a Claw task',
    ),
    ("GET  /chat/task?id=", "one Claw task incl. its result receipt when finished (JSON)"),
    ("POST /chat/task/cancel", '{"id": "…"} — cancel a queued/running Claw task'),
    ("GET  /onboarding/status", "first-run Ollama & provider onboarding status + FAQ"),
    ("GET  /setup", "guided first-run page: one-click Ollama pull + paste-a-key (10.9.x)"),
    ("POST /onboarding/ollama-pull", '{"model": "llama3.2:3b"} — pull local Ollama model'),
    (
        "POST /onboarding/ollama-setup",
        '{"model": "llama3.2:3b"} — alias for /onboarding/ollama-pull',
    ),
    ("GET  /keys", "providers with a saved API key (masked) + the shared .env path"),
    (
        "POST /keys",
        '{"provider": "openrouter", "key": "…"} — save a key to the shared per-user .env '
        "(same store as LuckyD Code's /key)",
    ),
    ("GET  /terminal", "live LuckyD Code terminal in a tab (xterm.js + PTY)"),
    ("GET  /status", "browser state + harness/AI reachability"),
    ("GET  /tabs", "open tabs (index, url, title, active)"),
    ("POST /navigate", '{"url": "https://…", "new_tab": false}'),
    ("POST /tab/new", '{"url": "https://…" (optional)}'),
    ("POST /tab/activate", '{"index": N}'),
    ("POST /tab/close", '{"index": N} (refuses to close the last tab)'),
    (
        "POST /tab/action",
        '{"action": "pin|mute|duplicate|move|close_duplicates|reopen_closed|undo",'
        ' "index": N, "to_index": M}',
    ),
    ("GET  /tabs/undo", "reversible tab-bar operations recorded in this window"),
    ("POST /tabs/undo", "revert the most recent reversible tab-bar operation"),
    ("POST /snapshot", "URL, title, numbered interactive elements, visible text"),
    (
        "POST /act",
        '{"action": "click|dblclick|hover|drag|type|press|select|upload|scroll|'
        'navigate|back|undo|wait|open_tab|switch_tab|close_tab",'
        ' "index": N, "to_index": M, "text": "…", "url": "https://…"}',
    ),
    ("GET  /undo/stack", "reversible browser actions recorded in the active tab"),
    ("POST /undo", "revert the most recent reversible browser action"),
    ("GET  /screenshot?url=", "base64 JPEG of a tab (CDP; needs websockets)"),
    ("POST /eval", '{"js": "…"} — run JavaScript in the active tab'),
    ("POST /ask", '{"question": "…", "provider": "…" (optional)} — AI + page context'),
    (
        "POST /extract",
        '{"instruction": "…", "schema": {…} (optional), "provider": "…" (optional)}'
        " — structured JSON data from the page (AI)",
    ),
    ("POST /theme", '{"name": "neon|cyber|solar|arctic|synthwave"} — live theme switch'),
    (
        "GET  /adblock",
        "ad-blocker status: enabled, blocked count, installed lists, per-site exceptions (JSON)",
    ),
    (
        "POST /adblock/site",
        '{"host": "example.com", "blocked": false} — per-site toggle (persisted)',
    ),
    (
        "POST /adblock/update",
        '{"ids": ["easylist", "easyprivacy"]} (optional — defaults to all) '
        "— download/refresh EasyList-scale lists, then reload the engine",
    ),
    (
        "POST /adblock/list/remove",
        '{"id": "easylist"} — uninstall one downloaded list (built-ins stay)',
    ),
    (
        "GET  /passwords",
        "saved logins (site, username, saved-at — passwords NEVER included) (JSON)",
    ),
    (
        "POST /passwords/add",
        '{"origin_url": "https://…", "username": "…", "password": "…"} — save a login',
    ),
    (
        "POST /passwords/update",
        '{"origin_url": "…", "username": "…", "new_origin_url": "…" (opt), '
        '"new_username": "…" (opt), "new_password": "…" (opt)} — edit one login',
    ),
    (
        "POST /passwords/delete",
        '{"origin_url": "…", "username": "…"} — delete one login',
    ),
    (
        "POST /passwords/manage",
        "open the LuckyD Passwords manager dialog (list/add/edit/delete/fill)",
    ),
    (
        "POST /passwords/fill",
        '{"origin_url": "…", "username": "…"} — fill the matching login into the ACTIVE tab',
    ),
    ("GET  /passwords/page", "dashboard opener: opens the manager dialog"),
    (
        "GET  /translate/status",
        "in-page translation status: endpoint, target language, site exceptions (JSON)",
    ),
    (
        "POST /translate/page",
        "translate the ACTIVE tab's visible texts in place (the built-in pipeline)",
    ),
    (
        "GET  /pip/state",
        "pop-out video window state: open?, kind, url (JSON)",
    ),
    (
        "POST /pip/pop",
        'pop out the ACTIVE tab\'s video {"url": "…" (optional — defaults to the page\'s first video)}',
    ),
    (
        "GET  /notes",
        'local notes (id, title, preview, updated) — {"query": "…"} via ?query= (JSON)',
    ),
    ("POST /notes/add", '{"title": "…", "body": "…"} — create a note (local, no cloud)'),
    ("POST /notes/update", '{"id": N, "title": "…", "body": "…"} — edit one note'),
    ("POST /notes/delete", '{"id": N} — delete one note'),
    ("POST /notes/manage", "open the LuckyD Notes panel (create/edit/delete/search)"),
    ("GET  /notes/page", "dashboard opener: opens the notes panel"),
    (
        "GET  /runs",
        "detached agent runs (status, exit, timestamps — JSON) — survive tab close",
    ),
    (
        "POST /runs/submit",
        '{"prompt": "…", "name": "…" (opt), "max_turns": N (opt)} — start a detached run',
    ),
    (
        "GET  /runs/log",
        "?id=N&since=CHARS — incremental output of one run (JSON)",
    ),
    ("POST /runs/cancel", '{"id": N} — kill a running job (whole process tree)'),
    ("GET  /runs/page", "the Agent Runs page (submit + live output, survives tab close)"),
    ("GET  /network", "network monitor page (live request log of the active tab)"),
    ("GET  /network/events?since=N", "incremental request rows (JSON)"),
    ("GET  /network/har", "download the capture as HAR 1.2"),
    ("POST /network/start", '{"url": "…" (optional — defaults to the active tab)}'),
    ("POST /network/stop", "stop capturing"),
    ("POST /network/clear", "clear captured rows"),
    (
        "GET  /terminal-token",
        "terminal WebSocket token for the in-browser terminal (same-origin, authenticated)",
    ),
)
