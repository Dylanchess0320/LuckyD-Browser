#!/usr/bin/env bash
# LuckyD Browser - Linux installer (Linux Mint / Ubuntu / Debian).
#
# Sets up system libraries, a Python virtual environment, the browser
# dependencies, a command launcher, an app-menu entry and a desktop shortcut.
# Safe to re-run: it updates an existing checkout/venv in place.
#
# Usage:
#   bash install-linux.sh
#   bash install-linux.sh --with-ollama
#   bash install-linux.sh --dir ~/LuckyD-Browser
#   bash install-linux.sh --uninstall
#
# Run as your normal user, NOT with sudo. The script asks for sudo only for
# system packages (and optionally Ollama).
set -euo pipefail

REPO_URL="https://github.com/Dylanchess0320/LuckyD-Browser.git"
OLLAMA_DEFAULT_MODEL="llama3.2:3b"

if [ -t 1 ]; then
    C_INFO=$'\033[1;36m'
    C_WARN=$'\033[1;33m'
    C_OK=$'\033[1;32m'
    C_OFF=$'\033[0m'
else
    C_INFO=""
    C_WARN=""
    C_OK=""
    C_OFF=""
fi

say()  { printf '%s==>%s %s\n' "$C_INFO" "$C_OFF" "$*"; }
warn() { printf '%swarning:%s %s\n' "$C_WARN" "$C_OFF" "$*" >&2; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

usage() {
    cat <<'EOF'
LuckyD Browser - Linux installer (Linux Mint / Ubuntu / Debian)

Usage:
  bash install-linux.sh [options]

Options:
  --dir PATH          Checkout folder to use/create.
                      Default: the repo containing this script, else
                      ~/luckyd-work/repo (or an existing install there).
  --with-ollama       Also install Ollama and pull a local model (~2 GB).
  --ollama-model M    Model to pull with --with-ollama (default: llama3.2:3b).
  --no-deps           Skip the apt system-package installation.
  --no-desktop        Skip the app-menu entry and desktop shortcut.
  --uninstall         Remove the launcher, menu entry and desktop shortcut.
  -h, --help          Show this help.

One-liner (downloads the repo automatically):
  curl -fsSL https://raw.githubusercontent.com/Dylanchess0320/LuckyD-Browser/main/install-linux.sh | bash

Run as your normal user, without sudo. The script asks for sudo only when
installing system packages.
EOF
}

INSTALL_DIR="${LUCKYD_INSTALL_DIR:-}"
WITH_OLLAMA=0
OLLAMA_MODEL="$OLLAMA_DEFAULT_MODEL"
INSTALL_DEPS=1
INSTALL_SHORTCUTS=1
UNINSTALL=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --dir)
            [ "$#" -ge 2 ] || die "--dir needs a path"
            INSTALL_DIR="$2"
            shift 2
            ;;
        --dir=*)
            INSTALL_DIR="${1#*=}"
            shift
            ;;
        --with-ollama)
            WITH_OLLAMA=1
            shift
            ;;
        --ollama-model)
            [ "$#" -ge 2 ] || die "--ollama-model needs a model name"
            OLLAMA_MODEL="$2"
            shift 2
            ;;
        --ollama-model=*)
            OLLAMA_MODEL="${1#*=}"
            shift
            ;;
        --no-deps)
            INSTALL_DEPS=0
            shift
            ;;
        --no-desktop)
            INSTALL_SHORTCUTS=0
            shift
            ;;
        --uninstall)
            UNINSTALL=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            usage >&2
            die "unknown option: $1"
            ;;
    esac
done

if [ "$(id -u)" -eq 0 ] && [ -n "${SUDO_USER:-}" ]; then
    die "run this script as your normal user (without sudo); it asks for sudo only when needed"
fi

# The script may be executed from a checkout, from a copied file (e.g. a USB
# stick), or from curl. Resolve the checkout directory accordingly.
SCRIPT_PATH="${BASH_SOURCE[0]:-}"
SCRIPT_DIR=""
if [ -n "$SCRIPT_PATH" ] && [ -f "$SCRIPT_PATH" ]; then
    SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
fi

IN_REPO=0
if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/browser/main.py" ]; then
    IN_REPO=1
fi

if [ -n "$INSTALL_DIR" ]; then
    REPO_DIR="$INSTALL_DIR"
elif [ "$IN_REPO" -eq 1 ]; then
    REPO_DIR="$SCRIPT_DIR"
elif [ -f "$HOME/luckyd-work/repo/browser/main.py" ]; then
    REPO_DIR="$HOME/luckyd-work/repo"
elif [ -f "$HOME/.local/share/luckyd-browser/repo/browser/main.py" ]; then
    REPO_DIR="$HOME/.local/share/luckyd-browser/repo"
else
    REPO_DIR="$HOME/luckyd-work/repo"
fi

# Expand a quoted leading ~ (the shell only does this for unquoted words).
case "$REPO_DIR" in
    "~") REPO_DIR="$HOME" ;;
    "~/"*) REPO_DIR="$HOME/${REPO_DIR#\~/}" ;;
esac
case "$REPO_DIR" in
    /*) : ;;
    *) REPO_DIR="$PWD/$REPO_DIR" ;;
esac

desktop_dir() {
    local dir=""
    if command -v xdg-user-dir >/dev/null 2>&1; then
        dir="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
    fi
    if [ -z "$dir" ] || [ ! -d "$dir" ]; then
        dir="$HOME/Desktop"
    fi
    printf '%s\n' "$dir"
}

remove_shortcuts() {
    say "Removing LuckyD Browser launchers and shortcuts..."
    rm -f "$HOME/.local/bin/luckyd-browser"
    rm -f "$HOME/.local/share/applications/luckyd-browser.desktop"
    rm -f "$HOME/start-luckyd.sh"
    local ddir
    ddir="$(desktop_dir)"
    rm -f "$ddir/luckyd-browser.desktop"
    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
    fi
    printf '\nRemoved the launchers and shortcuts.\n'
    printf 'Your checkout, virtual environment and browser data were left untouched:\n'
    printf '  %s\n' "$REPO_DIR"
    printf 'Delete that folder manually if you want a full wipe.\n'
}

if [ "$UNINSTALL" -eq 1 ]; then
    remove_shortcuts
    exit 0
fi

SUDO=""
if [ "$(id -u)" -ne 0 ]; then
    command -v sudo >/dev/null 2>&1 || die "sudo is required to install system packages (or rerun with --no-deps)"
    SUDO="sudo"
fi
as_root() {
    if [ -n "$SUDO" ]; then
        "$SUDO" "$@"
    else
        "$@"
    fi
}

install_system_deps() {
    if [ "$INSTALL_DEPS" -ne 1 ]; then
        return 0
    fi

    if ! command -v apt-get >/dev/null 2>&1; then
        warn "automatic system-package installation supports apt (Linux Mint / Ubuntu / Debian) only"
        warn "install git, Python 3.10+, python3-venv/pip and the Qt XCB libraries manually, then rerun with --no-deps"
        return 0
    fi

    say "Installing system packages (sudo may ask for your password)..."
    as_root env DEBIAN_FRONTEND=noninteractive apt-get update -qq \
        || warn "apt-get update failed; trying with the existing package lists"

    local audio_pkg
    if apt-cache show libasound2t64 >/dev/null 2>&1; then
        audio_pkg="libasound2t64"
    else
        audio_pkg="libasound2"
    fi

    local candidates=(
        git ca-certificates curl xdg-utils
        python3 python3-venv python3-pip
        libxcb-cursor0 libxkbcommon-x11-0 libnss3 "$audio_pkg"
        libxdamage1 libxcomposite1 libxrandr2 libxtst6 libxi6
        libegl1 libgl1 libopengl0 libfontconfig1
        libxcb-xinerama0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1
        libxcb-render-util0 libxcb-shape0 libx11-xcb1 libxext6
        libxfixes3 libxrender1 libdbus-1-3
    )
    local pkgs=()
    local pkg
    for pkg in "${candidates[@]}"; do
        if apt-cache show "$pkg" >/dev/null 2>&1; then
            pkgs+=("$pkg")
        fi
    done
    [ "${#pkgs[@]}" -gt 0 ] || die "could not find the required apt packages"

    as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "${pkgs[@]}"
}

clone_or_reuse_repo() {
    if [ -f "$REPO_DIR/browser/main.py" ]; then
        if [ -d "$REPO_DIR/.git" ] && [ "$IN_REPO" -eq 0 ]; then
            say "Updating the LuckyD Browser checkout..."
            if ! git -C "$REPO_DIR" pull --ff-only; then
                warn "could not update the checkout (offline or local changes); using the existing files"
            fi
        fi
        return 0
    fi

    if [ -e "$REPO_DIR" ]; then
        if [ -d "$REPO_DIR" ] && [ -z "$(ls -A "$REPO_DIR" 2>/dev/null || true)" ]; then
            rmdir "$REPO_DIR" 2>/dev/null || true
        else
            die "$REPO_DIR exists but is not a LuckyD Browser checkout; move it away or pass --dir"
        fi
    fi

    say "Cloning LuckyD Browser into $REPO_DIR ..."
    mkdir -p "$(dirname "$REPO_DIR")"
    if git clone --depth 1 "$REPO_URL" "$REPO_DIR"; then
        return 0
    fi

    warn "git clone failed; looking for an offline snapshot (luckyd-browser-main.tar.gz)..."
    rm -rf "$REPO_DIR"
    local search_dirs=()
    local d
    if [ -n "$SCRIPT_DIR" ] && [ -d "$SCRIPT_DIR" ]; then
        search_dirs+=("$SCRIPT_DIR")
    fi
    if [ -d "$HOME/luckyd-work" ]; then
        search_dirs+=("$HOME/luckyd-work")
    fi
    if [ -n "${USER:-}" ] && [ -d "/media/$USER" ]; then
        search_dirs+=("/media/$USER")
    fi
    if [ -d "/mnt" ]; then
        search_dirs+=("/mnt")
    fi

    local snapshot=""
    if [ "${#search_dirs[@]}" -gt 0 ]; then
        snapshot="$(find "${search_dirs[@]}" -maxdepth 5 -name 'luckyd-browser-main.tar.gz' 2>/dev/null | head -n 1 || true)"
    fi
    if [ -z "$snapshot" ]; then
        die "could not clone the repo or find luckyd-browser-main.tar.gz; check your internet connection and rerun"
    fi
    say "Extracting offline snapshot: $snapshot"
    mkdir -p "$REPO_DIR"
    tar -xzf "$snapshot" -C "$REPO_DIR"
}

install_system_deps

command -v git >/dev/null 2>&1 || die "git is not installed (Mint/Ubuntu: sudo apt-get install -y git)"
command -v python3 >/dev/null 2>&1 || die "python3 is not installed"
python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' \
    || die "Python 3.10+ is required (found $(python3 --version 2>&1))"

clone_or_reuse_repo
REPO_DIR="$(cd "$REPO_DIR" && pwd)"
[ -f "$REPO_DIR/browser/main.py" ] || die "the checkout at $REPO_DIR does not contain browser/main.py"

VENV_DIR="${LUCKYD_VENV:-$REPO_DIR/.venv}"
if [ ! -x "$VENV_DIR/bin/python" ]; then
    say "Creating Python virtual environment at $VENV_DIR ..."
    if ! python3 -m venv "$VENV_DIR"; then
        die "could not create the virtual environment; install python3-venv and python3-pip (Mint/Ubuntu: sudo apt-get install -y python3-venv python3-pip) and rerun"
    fi
fi
VENV_PY="$VENV_DIR/bin/python"
[ -x "$VENV_PY" ] || die "the virtual environment is incomplete: $VENV_PY is missing"

export PIP_DISABLE_PIP_VERSION_CHECK=1
say "Updating pip and wheel..."
"$VENV_PY" -m pip install --quiet --upgrade pip wheel

say "Installing Python dependencies (this can take several minutes)..."
"$VENV_PY" -m pip install \
    -r "$REPO_DIR/browser/requirements.txt" \
    -r "$REPO_DIR/requirements.txt"

say "Verifying the installation..."
(
    cd "$REPO_DIR"
    "$VENV_PY" browser/main.py --version
)
"$VENV_PY" -c 'import PySide6, httpx, websockets, pydantic; print("Python dependencies OK (PySide6 " + str(getattr(PySide6, "__version__", "installed")) + ")")'

write_launchers() {
    local bin_dir="$HOME/.local/bin"
    mkdir -p "$bin_dir"
    local launcher="$bin_dir/luckyd-browser"

    local q_repo q_py q_main q_launcher
    printf -v q_repo '%q' "$REPO_DIR"
    printf -v q_py '%q' "$VENV_PY"
    printf -v q_main '%q' "$REPO_DIR/browser/main.py"
    printf -v q_launcher '%q' "$launcher"

    cat > "$launcher" <<EOF
#!/usr/bin/env bash
# LuckyD Browser launcher - generated by install-linux.sh
cd $q_repo || exit 1
exec $q_py $q_main "\$@"
EOF
    chmod +x "$launcher"

    # Keep the older ~/start-luckyd.sh command working too.
    cat > "$HOME/start-luckyd.sh" <<EOF
#!/usr/bin/env bash
# LuckyD Browser launcher - generated by install-linux.sh
exec $q_launcher "\$@"
EOF
    chmod +x "$HOME/start-luckyd.sh"

    if [ "$INSTALL_SHORTCUTS" -ne 1 ]; then
        return 0
    fi

    local apps_dir="$HOME/.local/share/applications"
    mkdir -p "$apps_dir"
    local icon="$REPO_DIR/browser/assets/luckyd-browser-icon-v2.png"
    [ -f "$icon" ] || icon="$REPO_DIR/browser/assets/icon.png"
    [ -f "$icon" ] || icon="$REPO_DIR/browser/assets/luckyd-browser-icon-v2.ico"

    local exec_value
    exec_value="$(printf '%s' "$launcher" | sed 's/\\/\\\\/g; s/"/\\"/g; s/`/\\`/g; s/\$/\\$/g')"

    local desktop_file="$apps_dir/luckyd-browser.desktop"
    cat > "$desktop_file" <<EOF
[Desktop Entry]
Type=Application
Name=LuckyD Browser
Comment=Chromium browser with AI assistant, coding agent and multi-agent terminal
Exec="$exec_value"
Icon=$icon
Terminal=false
Categories=Network;WebBrowser;
StartupNotify=true
EOF
    chmod +x "$desktop_file"

    if command -v update-desktop-database >/dev/null 2>&1; then
        update-desktop-database "$apps_dir" >/dev/null 2>&1 || true
    fi

    local ddir
    ddir="$(desktop_dir)"
    if [ -d "$ddir" ]; then
        cp -f "$desktop_file" "$ddir/luckyd-browser.desktop"
        chmod +x "$ddir/luckyd-browser.desktop"
        if command -v gio >/dev/null 2>&1; then
            gio set "$ddir/luckyd-browser.desktop" metadata::trusted true >/dev/null 2>&1 || true
        fi
    fi
}

write_launchers

setup_ollama() {
    command -v curl >/dev/null 2>&1 || {
        warn "curl is required to install Ollama; skipping local AI setup"
        return 0
    }

    if ! command -v ollama >/dev/null 2>&1; then
        say "Installing Ollama (local AI runtime)..."
        if ! curl -fsSL https://ollama.com/install.sh | sh; then
            warn "Ollama installation failed; skipping local AI setup"
            return 0
        fi
    fi

    if ! curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
        say "Starting the Ollama server..."
        nohup ollama serve >/dev/null 2>&1 &
        local i=0
        while [ "$i" -lt 20 ]; do
            if curl -fsS --max-time 1 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
                break
            fi
            sleep 0.5
            i=$((i + 1))
        done
    fi

    if curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
        say "Pulling local model $OLLAMA_MODEL (one-time download, can be ~2 GB)..."
        ollama pull "$OLLAMA_MODEL" \
            || warn "could not pull $OLLAMA_MODEL; run 'ollama pull $OLLAMA_MODEL' later"
    else
        warn "Ollama is not responding on 127.0.0.1:11434; run 'ollama serve' then 'ollama pull $OLLAMA_MODEL'"
    fi
}

if [ "$WITH_OLLAMA" -eq 1 ]; then
    setup_ollama
fi

printf '\n%s============================================================%s\n' "$C_OK" "$C_OFF"
printf '%s LuckyD Browser is installed!%s\n' "$C_OK" "$C_OFF"
printf '%s============================================================%s\n' "$C_OK" "$C_OFF"
printf ' Start it from:\n'
printf '   - the app menu or desktop icon: LuckyD Browser\n'
printf '   - the terminal:                 %s\n' "$HOME/.local/bin/luckyd-browser"
printf '   - the old command:              bash ~/start-luckyd.sh\n'
printf '\n Checkout:   %s\n' "$REPO_DIR"
printf ' Virtualenv: %s\n' "$VENV_DIR"
if [ "$WITH_OLLAMA" -ne 1 ]; then
    printf '\n Optional local offline AI: rerun this script with --with-ollama\n'
    printf ' (installs Ollama and pulls %s, about 2 GB).\n' "$OLLAMA_DEFAULT_MODEL"
fi
printf '\n To remove the launchers and shortcuts later: rerun this script with --uninstall\n'
