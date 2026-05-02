#!/usr/bin/env bash
set -euo pipefail

# Remove stale Xvfb :99 locks/sockets from a previous run (e.g. unclean shutdown).
rm -f /tmp/.X99-lock 2>/dev/null || true
if [[ -e /tmp/.X11-unix/X99 ]]; then
  rm -f /tmp/.X11-unix/X99 2>/dev/null || true
fi
mkdir -p /tmp/.X11-unix
chmod 1777 /tmp/.X11-unix 2>/dev/null || true

export DISPLAY="${DISPLAY:-:99}"

# Orca / Qt / GTK: force X11 on Xvfb (avoid Wayland-only paths in headless containers).
export GDK_BACKEND="${GDK_BACKEND:-x11}"
export QT_QPA_PLATFORM="${QT_QPA_PLATFORM:-xcb}"
export XDG_SESSION_TYPE="${XDG_SESSION_TYPE:-x11}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/xdg-runtime}"
mkdir -p "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR" 2>/dev/null || true
unset WAYLAND_DISPLAY 2>/dev/null || true
export LIBGL_ALWAYS_SOFTWARE="${LIBGL_ALWAYS_SOFTWARE:-1}"
export GALLIUM_DRIVER="${GALLIUM_DRIVER:-llvmpipe}"

# GLX + RENDER so Orca can initialize OpenGL for plate thumbnails inside 3MF.
Xvfb :99 -screen 0 1024x1024x24 +extension GLX +extension RENDER +extension RANDR -nolisten tcp -ac &
# Brief pause so clients connect to a ready display.
sleep 0.5

# Default command: FastAPI + Uvicorn (override with e.g. `python3 /app/batch_slice.py -c /app/config.docker.yaml`).
if [[ $# -eq 0 ]]; then
  set -- uvicorn main:app --host 0.0.0.0 --port 8000
fi
exec "$@"
