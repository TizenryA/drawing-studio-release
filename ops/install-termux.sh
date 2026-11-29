#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_DIR"

VERSION="1.0.45"
VENV_DIR="$PROJECT_DIR/.venv"
DEPS_STAMP="$VENV_DIR/.deps-termux-${VERSION}"
INSTALL_WIDGET=0

for arg in "$@"; do
  case "$arg" in
    --install-widget) INSTALL_WIDGET=1 ;;
    -h|--help)
      echo "Usage: bash ops/install-termux.sh [--install-widget]"
      exit 0
      ;;
  esac
done

echo "============================================================"
echo "  Drawing Studio v${VERSION} · Android Termux Installer"
echo "  Project Dir: $PROJECT_DIR"
echo "============================================================"

if [ ! -f "$PROJECT_DIR/web/dist/index.html" ]; then
  if command -v npm >/dev/null 2>&1; then
    echo "[Build] web/dist/index.html missing; building frontend..."
    (cd "$PROJECT_DIR/web" && npm ci && npm run build)
  else
    echo "[Error] Missing web/dist/index.html!"
    echo "        Please extract drawing-studio-${VERSION}-android-termux.zip"
    echo "        (or run 'cd web && npm ci && npm run build' on a PC first)."
    exit 1
  fi
fi

if command -v pkg >/dev/null 2>&1; then
  echo "[Termux] Updating pkg repositories and installing system packages..."
  pkg update -y
  pkg install -y python python-pip python-pillow ffmpeg openssl git curl
  # Try optional Termux binary wheel package for pydantic-core if present
  pkg install -y python-pydantic-core >/dev/null 2>&1 || true
else
  echo "[Hint] 'pkg' command not found (non-Termux environment). Checking python3..."
fi

PYTHON_BIN="${PYTHON_BIN:-}"
if [ -z "$PYTHON_BIN" ]; then
  for cand in python python3; do
    if command -v "$cand" >/dev/null 2>&1; then
      PYTHON_BIN="$(command -v "$cand")"
      break
    fi
  done
fi

if [ -z "$PYTHON_BIN" ]; then
  echo "[Error] Python 3 not found. Run 'pkg install python' in Termux first."
  exit 1
fi

PY_VER="$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
echo "[Python] Using $PYTHON_BIN (Python $PY_VER)"

if [ ! -d "$VENV_DIR" ]; then
  echo "[Setup] Creating virtual environment (--system-site-packages)..."
  "$PYTHON_BIN" -m venv --system-site-packages "$VENV_DIR"
fi

if ! "$VENV_DIR/bin/python" -c "import PIL" >/dev/null 2>&1; then
  echo "[Setup] PIL not inherited from system-site-packages; installing Pillow..."
  "$VENV_DIR/bin/pip" install "Pillow>=11,<13"
fi

echo "[Setup] Installing Python runtime dependencies (requirements-termux.txt)..."
if ! "$VENV_DIR/bin/pip" install -r "$PROJECT_DIR/requirements-termux.txt"; then
  if command -v pkg >/dev/null 2>&1; then
    echo "[Retry] Pip build failed (likely pydantic-core). Installing Rust toolchain in Termux and retrying..."
    pkg install -y rust binutils clang >/dev/null 2>&1 || pkg install -y rust binutils
    "$VENV_DIR/bin/pip" install -r "$PROJECT_DIR/requirements-termux.txt"
  else
    exit 1
  fi
fi

touch "$DEPS_STAMP"
mkdir -p "$PROJECT_DIR/data" "$PROJECT_DIR/config/private"
chmod 700 "$PROJECT_DIR/config/private"

SHORTCUT_DIR="$HOME/.shortcuts"
if [ "$INSTALL_WIDGET" -eq 1 ] || [ -d "$SHORTCUT_DIR" ]; then
  mkdir -p "$SHORTCUT_DIR"
  cat > "$SHORTCUT_DIR/Drawing-Studio.sh" <<EOF
#!/data/data/com.termux/files/usr/bin/bash
export DRAWING_STUDIO_DIR="$PROJECT_DIR"
exec bash "$PROJECT_DIR/ops/termux-widget-start.sh"
EOF
  chmod +x "$SHORTCUT_DIR/Drawing-Studio.sh"
  echo "[Widget] Installed Termux:Widget launcher: $SHORTCUT_DIR/Drawing-Studio.sh"
fi

echo ""
echo "============================================================"
echo "  [Done] Drawing Studio v${VERSION} Termux setup complete!"
echo "  Start server : bash ops/start-termux.sh"
echo "  LAN access   : bash ops/start-termux.sh --lan"
echo "  Web UI URL   : http://127.0.0.1:8790"
echo "  Password file: $PROJECT_DIR/data/admin-password"
echo "  Tip: Allow unrestricted battery usage for Termux to keep"
echo "       tasks & auto-queue GPU retry running in the background."
echo "============================================================"
