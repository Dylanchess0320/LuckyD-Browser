# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_all, collect_submodules

# pywinpty powers the in-browser terminal (browser_core.terminal_server does
# a lazy "from winpty import PTY"), so modulegraph never sees it — collect the
# whole package explicitly: _winpty.pyd plus the ConPTY native sidekicks
# (conpty.dll, OpenConsole.exe, winpty.dll, winpty-agent.exe) that must sit
# beside it in _internal/winpty/. Without these the /terminal tab's WS->PTY
# bridge dies on every connection with "terminal failed to start".
wp_datas, wp_binaries, wp_hiddenimports = collect_all('winpty')
ws_hiddenimports = collect_submodules('websockets')

# pydantic v2 is imported at module level by features/deep_research (schemas,
# models, workers) which the frozen browser pulls in at startup via
# browser_core.research_page -> control_server. It must be INSTALLED in the
# build env (see browser/requirements.txt); when it isn't, the frozen app
# dies at launch with "ModuleNotFoundError: No module named 'pydantic...".
# Even when installed, pydantic v2 resolves most of its own submodules lazily
# (PEP 562 __getattr__ + import_module in pydantic/__init__.py: BaseModel,
# Field, _internal, ...), which is invisible to modulegraph -- so collect the
# whole package explicitly. Same for pydantic_core: its compiled Rust
# extension (_pydantic_core.pyd) must be bundled or every BaseModel
# definition fails. Without these the browser dies on startup.
_pd_datas, _pd_binaries, _pd_hidden = [], [], []
for _pkg in ('pydantic', 'pydantic_core'):
    try:
        _d, _b, _h = collect_all(_pkg)
        _pd_datas += _d
        _pd_binaries += _b
        _pd_hidden += _h
    except Exception:
        pass

# The Deep Research swarm imports langgraph lazily; its transitive chain
# (langchain_core -> uuid_utils Rust .pyd, langsmith, xxhash, ...) must be
# bundled wholesale or the frozen swarm dies with "module
# 'langchain_core.runnables'.'base'' not found (No module named
# 'uuid_utils._uuid_utils')" and llm_calls=0. (The swarm also has a
# dependency-free sequential fallback, but the graph path needs this.)
# Fetch/search deps (trafilatura/bs4/lxml/tldextract/tenacity/ddgs) are also
# collected: without them frozen deep-reads yield zero text-backed evidence.
_swarm_datas, _swarm_binaries, _swarm_hidden = [], [], []
for _pkg in (
    'langchain_core',
    'langgraph',
    'langgraph_checkpoint',
    'langgraph_prebuilt',
    'langgraph_sdk',
    'langsmith',
    'uuid_utils',
    'xxhash',
    'httpx_sse',
    'orjson',
    'jsonpatch',
    'requests_toolbelt',
    'ddgs',
    'duckduckgo_search',
    'trafilatura',
    'bs4',
    'beautifulsoup4',
    'lxml',
    'tldextract',
    'tenacity',
    'google.genai',
):
    try:
        _d, _b, _h = collect_all(_pkg)
        _swarm_datas += _d
        _swarm_binaries += _b
        _swarm_hidden += _h
    except Exception:
        pass

# Qt WebEngine 6.8+ decodes ALL media through external FFmpeg DLLs that
# sit beside QtWebEngineProcess.exe (the PySide6 package dir). PyInstaller's
# Qt hooks bundle the Qt6*.dll set + the process exe but skip the non-Qt-
# named avcodec/avformat/avutil/swresample/swscale — so the frozen browser
# played NO video/audio at all even though from-source runs did (VP9/AV1/
# opus/flac/mp3 all work there). Collect them from the installed PySide6
# into the same 'PySide6' destination dir QtWebEngineProcess lands in.
# Glob the majors (avcodec-61, avutil-59, …) so a future Qt bump is picked
# up instead of silently regressing. These are the LGPL FFmpeg builds Qt
# already distributes with PySide6 — no proprietary codecs are added.
import glob as _glob
import os as _os

import PySide6 as _pyside_mod

_ffmpeg_binaries = []
for _pat in ("avcodec-*.dll", "avformat-*.dll", "avutil-*.dll",
            "swresample-*.dll", "swscale-*.dll"):
    for _dll in _glob.glob(
        _os.path.join(_os.path.dirname(_pyside_mod.__file__), _pat)
    ):
        _ffmpeg_binaries.append((_dll, "PySide6"))

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=wp_binaries + _swarm_binaries + _pd_binaries + _ffmpeg_binaries,
    # Bundle the coding-agent backend beside LuckyDBrowser.exe so the frozen
    # app can auto-start the harness anywhere (portable or installed) —
    # browser_core.harness_bridge._find_exe() checks the exe's own folder.
    # The LIVE-source harness (luckyd-harness.py + web_server.py) is preferred
    # over the frozen luckyd-code.exe because it runs the FIXED llm_client.
    # We bundle the lean backend source (core/llm/memory/tools + entry modules)
    # so the HQ works on machines without the full repo; heavy deps (torch,
    # playwright, …) are optional and degrade gracefully.
    datas=[('assets', 'assets'),
           ('../luckyd-harness.py', '.'),
           ('../web_server.py', '.'),
           ('../agent.py', '.'),
           ('../config.py', '.'),
           ('../model_resolver.py', '.'),
           ('../ui.py', '.'),
           ('../project', 'project'),
           ('../core', 'core'),
           ('../llm', 'llm'),
           ('../memory', 'memory'),
           ('../tools', 'tools'),
           ('../features', 'features'),
           ('../skills', 'skills'),
           # Ship browser_core (esp. cline_session.py) as a data folder so the
           # bundled core/providers.py can locate it at browser/browser_core/
           # relative to _internal (its __file__.parent.parent) in the frozen app.
           ('browser_core', 'browser/browser_core'),
           ('../luckyd-code.exe', '.'),
           # The real interactive terminal CLI (main.py via main.spec) --
           # distinct from luckyd-code.exe above (the headless HQ server).
           # browser_core/terminal_server.py's "agent" shell spawns this one.
           ('../luckyd-cli.exe', '.'),
           # Ship the clean template (never the dev .env — it holds real keys),
           # plus a ready-made _internal/.env so the bundled harness/terminal
           # exes default to free local Ollama on end-user machines.
           ('../.env.example', '.env.example'),
           ('installer/env/.env', '.'),
           ] + wp_datas + _swarm_datas + _pd_datas,
    # websockets + winpty are imported lazily (CDP driver / screenshots /
    # terminal bridge) - pin them. assets/ ships recursively, including
    # assets/terminal/ (the vendored xterm.js page the /terminal tab needs).
    hiddenimports=ws_hiddenimports + wp_hiddenimports + _swarm_hidden + _pd_hidden + [
        'features.deep_research',
        'features.deep_research.models.openai_compat',
        'features.deep_research.models.router',
        'features.deep_research.models.luckyd',
        'features.deep_research.models.luckyd_bridge',
        'features.deep_research.models.mock',
        'features.deep_research.models.gemini',
        'langgraph',
        'langgraph.graph',
        'langchain_core',
        'langchain_core.runnables',
        'langchain_core.runnables.base',
        'uuid_utils',
        'uuid_utils._uuid_utils',
        'google.genai',
        'ddgs',
        'duckduckgo_search',
        'trafilatura',
        'bs4',
        'lxml',
        'tldextract',
        'tenacity',
        'tools.deep_research_tool',
        'tools.minimax_cli',
        'core.goals',
        'core.plugins',
        'core.custom_providers',
        'core.credentials',
        'cline_session',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # rich: unused by the browser. PIL: only used by the make_icon.py dev
    # tool, and Pillow 12.3's Image.py crashes Python 3.10.0's dis during
    # modulegraph scanning (IndexError) - excluding it fixes the build.
    # pygame: same dis crash (tuple index out of range) when some installed
    # package's conditional import drags it into modulegraph; the browser
    # never imports it. werkzeug/flask: same story (transitively scanned via
    # try/except imports, crash in werkzeug/http.py on py3.10.0).
    excludes=['rich', 'PIL', 'pygame', 'werkzeug', 'flask'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='LuckyDBrowser',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version='version_info.txt',
    icon=['assets\\professional_icon.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    # Never UPX the ConPTY sidekicks — they are spawned as live processes /
    # loaded as DLLs by the terminal bridge; keep their bytes pristine.
    upx_exclude=['winpty*', 'conpty.dll', 'OpenConsole.exe', '_winpty*'],
    name='LuckyDBrowser',
)
