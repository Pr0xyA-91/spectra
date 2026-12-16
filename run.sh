#!/usr/bin/env bash
# ==============================================================================
# SPECTRA - Universal Hardware Telemetry & Logic Board Diagnostics - Launcher Script
# Appliance Diagnostics Engine (Jura Diagnostics Module)
# Supports modern Jura coffee machines (Generation 7+ & Smart Connect protocol)
# ==============================================================================

set -e
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

# Automatically adopt uucp group if member in /etc/group but current session has not reloaded
if ! id -Gn | grep -qw "uucp" && getent group uucp 2>/dev/null | grep -qw "$USER"; then
    cmd="exec bash $(printf "%q" "$PROJECT_DIR/run.sh")"
    for arg in "$@"; do
        cmd+=" $(printf "%q" "$arg")"
    done
    exec newgrp uucp -c "$cmd"
fi

# Resolve a Python interpreter with BLE (bleak) support out of the box,
# keeping --system-site-packages so system GTK3/WebKitGTK (gi) stays available.
resolve_python() {
    if python3 -c "import bleak" >/dev/null 2>&1; then
        echo "python3"
        return 0
    fi
    local venv_py="$PROJECT_DIR/.venv/bin/python3"
    if [ -x "$venv_py" ] && "$venv_py" -c "import bleak" >/dev/null 2>&1; then
        echo "$venv_py"
        return 0
    fi
    if [ -f "$PROJECT_DIR/requirements.txt" ]; then
        if command -v uv >/dev/null 2>&1; then
            echo "[*] Bootstrapping local BLE Python environment (.venv)..." >&2
            if uv venv --system-site-packages "$PROJECT_DIR/.venv" >/dev/null 2>&1 \
                && uv pip install --python "$venv_py" -r "$PROJECT_DIR/requirements.txt" >/dev/null 2>&1; then
                echo "$venv_py"
                return 0
            fi
        elif python3 -m pip --version >/dev/null 2>&1; then
            echo "[*] Bootstrapping local BLE Python environment (.venv)..." >&2
            if python3 -m venv --system-site-packages "$PROJECT_DIR/.venv" >/dev/null 2>&1 \
                && "$venv_py" -m pip install -q -r "$PROJECT_DIR/requirements.txt" >/dev/null 2>&1; then
                echo "$venv_py"
                return 0
            fi
        fi
    fi
    echo "python3"
}

PYTHON_BIN="$(resolve_python)"

# Check if user requested legacy GTK GUI
if [[ "$*" == *"--legacy-gtk"* ]] || [[ "$*" == *"--gtk"* ]]; then
    exec "$PYTHON_BIN" "$PROJECT_DIR/gui.py" "$@"
fi

# Check if user requested Vite dev hot-reload
if [[ "$*" == *"--dev"* ]]; then
    exec "$PROJECT_DIR/run_ui.sh" --dev
fi

# Check if user requested CLI mode, update checks, or help
if [[ "$*" == *"--cli"* ]] || [[ "$*" == *"-h"* ]] || [[ "$*" == *"--help"* ]] || [[ "$*" == *"--list"* ]] || [[ "$*" == *"--check-update"* ]] || [[ "$*" == *"--update"* ]]; then
    exec "$PYTHON_BIN" "$PROJECT_DIR/cli.py" "$@"
fi

# If specific arguments are passed that don't match web/app flags, pass them to cli.py
if [ $# -gt 0 ] && [[ "$*" != *"--app"* ]] && [[ "$*" != *"--ui"* ]] && [[ "$*" != *"--web"* ]] && [[ "$*" != *"--browser"* ]]; then
    exec "$PYTHON_BIN" "$PROJECT_DIR/cli.py" "$@"
fi

# Check permissions for serial devices
if [ -e "/dev/ttyUSB0" ] && [ ! -r "/dev/ttyUSB0" ]; then
    echo "[!] Notice: /dev/ttyUSB0 exists but is not readable by $USER."
    echo "[!] To grant permanent permissions, run: sudo usermod -aG uucp $USER"
    echo "[!] Note: You must log out and log back in for usermod group changes to activate."
fi

# Launch Standalone Native Desktop App by default
exec "$PYTHON_BIN" "$PROJECT_DIR/spectra_app.py" "$@"
