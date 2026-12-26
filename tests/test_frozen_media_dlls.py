"""Frozen-build media DLLs (stability round, Priority 2 adjacent bug).

Qt WebEngine 6.8+ decodes ALL media through external FFmpeg DLLs sitting
beside QtWebEngineProcess.exe. PyInstaller's Qt hooks bundle Qt6*.dll and
the process exe but skip the non-Qt-named avcodec/avformat/avutil/
swresample/swscale — so frozen LuckyDBrowser played NO video/audio while
from-source runs played VP9/AV1/opus/flac/mp3 fine. The spec now globs the
LGPL FFmpeg DLLs out of the installed PySide6 into the same 'PySide6'
destination dir (no proprietary codecs are added).
"""

from __future__ import annotations

import glob
import os
import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SPEC = _REPO_ROOT / "browser" / "LuckyDBrowser.spec"

_PATTERNS = (
    "avcodec-*.dll",
    "avformat-*.dll",
    "avutil-*.dll",
    "swresample-*.dll",
    "swscale-*.dll",
)


def test_spec_collects_ffmpeg_dlls_into_pyside6_dir() -> None:
    src = _SPEC.read_text(encoding="utf-8")
    for pat in _PATTERNS:
        assert f'"{pat}"' in src, f"spec lost the {pat} collection"
    # They must be appended to the Analysis binaries, destination PySide6
    # (the dir QtWebEngineProcess.exe lands in).
    assert re.search(r"binaries=.*_ffmpeg_binaries", src, re.S)
    assert '_ffmpeg_binaries.append((_dll, "PySide6"))' in src


def test_spec_ffmpeg_collection_stays_license_clean() -> None:
    """The bundle must only add Qt's own LGPL FFmpeg — no codec-licensed
    H.264/HEVC enablers (that path is a Dylan decision, see the stability
    status file)."""
    src = _SPEC.read_text(encoding="utf-8")
    block = src[src.index("# Qt WebEngine 6.8+ decodes") : src.index("a = Analysis(")]
    assert "no proprietary codecs are added" in block
    for banned in ("proprietary", "h264", "hevc", "openh264"):
        assert not re.search(rf"['\"]{banned}['\"]", block, re.I)


def test_installed_pyside6_satisfies_the_globs() -> None:
    """The installed wheel must ship matching media libraries for the build.

    On Windows (the packaging target) the spec globs DLLs out of the
    PySide6 package dir. On Linux the wheel keeps the same FFmpeg major
    libraries as ``.so`` files under ``PySide6/Qt/lib``; checking them on
    Linux too keeps this contract tested on the headless CI runner instead
    of failing on a Windows-only filename.

    Resolves the wheel directory via sysconfig, NOT by importing PySide6:
    full-suite runs install MagicMock PySide6 stubs (the test_crash_ui
    pattern), and a mocked package has no usable ``__file__``.
    """
    import sys
    import sysconfig

    import pytest

    base = os.path.join(sysconfig.get_paths()["purelib"], "PySide6")
    if not os.path.isdir(base):  # pragma: no cover - build machine has it
        pytest.skip("PySide6 wheel not installed")

    if sys.platform == "win32":
        patterns = _PATTERNS
        search_base = base
    elif sys.platform.startswith("linux"):
        patterns = tuple(
            p.replace("-*.dll", ".so*")
            .replace("avcodec", "libavcodec")
            .replace("avformat", "libavformat")
            .replace("avutil", "libavutil")
            .replace("swresample", "libswresample")
            .replace("swscale", "libswscale")
            for p in _PATTERNS
        )
        search_base = os.path.join(base, "Qt", "lib")
        if not os.path.isdir(search_base):  # pragma: no cover - wheel layout
            pytest.skip("PySide6 Qt/lib not installed")
    else:
        pytest.skip("FFmpeg bundle check is Windows/Linux build-machine specific")

    matched = {pat: glob.glob(os.path.join(search_base, pat)) for pat in patterns}
    for pat, hits in matched.items():
        assert hits, f"{pat} matched nothing under {search_base} — spec would bundle nothing"
    names = sorted(os.path.basename(h) for hits in matched.values() for h in hits)
    # The majors PySide6 6.11 ships (a Qt bump changes these — that is why
    # the spec globs instead of hardcoding).
    assert any(n.startswith(("avcodec-", "libavcodec.so")) for n in names)
    assert len(names) >= 5
