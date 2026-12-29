#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$PROJECT_DIR"

VERSION="1.2.1"
VENV_DIR="$PROJECT_DIR/.venv"
DEPS_STAMP="$VENV_DIR/.deps-termux-${VERSION}"

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8790}"
SHOW_PASSWORD=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --lan)
      HOST="0.0.0.0"
      shift
      ;;
    --no-open)
      export DRAWING_NO_OPEN=1
      shift
      ;;
    --show-password)
      SHOW_PASSWORD=1
      shift
      ;;
    --port)
      PORT="${2:?Missing value for --port}"
      shift 2
      ;;
    --port=*)
      PORT="${1#--port=}"
      shift
      ;;
    -h|--help)
      echo "Usage: bash ops/start-termux.sh [--lan] [--no-open] [--show-password] [--port 8790]"
      exit 0
      ;;
    *)
      echo "[Warn] Unknown argument ignored: $1"
      shift
      ;;
  esac
done

if [ ! -f "$PROJECT_DIR/web/dist/index.html" ]; then
  echo "[Error] Missing web/dist/index.html. Please use the android-termux or prebuilt bundle."
  exit 1
fi

if [ ! -x "$VENV_DIR/bin/uvicorn" ] || [ ! -f "$DEPS_STAMP" ]; then
  echo "[Setup] Initializing Termux environment (first run only)..."
  bash "$PROJECT_DIR/ops/install-termux.sh"
fi

mkdir -p "$PROJECT_DIR/data" "$PROJECT_DIR/config/private"
chmod 700 "$PROJECT_DIR/config/private"

WAKELOCK_ACQUIRED=0
cleanup() {
  if [ "$WAKELOCK_ACQUIRED" -eq 1 ] && command -v termux-wake-unlock >/dev/null 2>&1; then
    termux-wake-unlock >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT INT TERM

if [ "${DRAWING_TERMUX_WAKELOCK:-1}" = "1" ] && command -v termux-wake-lock >/dev/null 2>&1; then
  if termux-wake-lock >/dev/null 2>&1; then
    WAKELOCK_ACQUIRED=1
  fi
fi

export DRAWING_DATA="${DRAWING_DATA:-$PROJECT_DIR/data}"
export DRAWING_COLAB_CREDENTIALS="${DRAWING_COLAB_CREDENTIALS:-$PROJECT_DIR/config/private/colab.json}"
export DRAWING_DRIVE_CREDENTIALS="${DRAWING_DRIVE_CREDENTIALS:-$PROJECT_DIR/config/private/drive.json}"
export PYTHONUNBUFFERED=1

FIRST_BOOT=0
if [ ! -f "$DRAWING_DATA/admin-password" ]; then
  FIRST_BOOT=1
fi

echo "============================================================"
echo "  Drawing Studio v${VERSION} (Android Termux)"
echo "  Listen URL   : http://${HOST}:${PORT}"
echo "  Browser URL  : http://127.0.0.1:${PORT}"
echo "  Data Dir     : $DRAWING_DATA"
echo "  Wake Lock    : $([ "$WAKELOCK_ACQUIRED" -eq 1 ] && echo "enabled (termux-wake-lock)" || echo "unavailable / skipped")"
if [ -f "$DRAWING_DATA/admin-password" ]; then
  if [ "$SHOW_PASSWORD" -eq 1 ]; then
    echo "  Admin Pass   : $(cat "$DRAWING_DATA/admin-password")"
  else
    echo "  Admin Pass   : see $DRAWING_DATA/admin-password (or pass --show-password)"
  fi
else
  echo "  Admin Pass   : will be generated on boot -> printed below once ready"
fi
echo "============================================================"
echo "  Stop anytime with Ctrl+C."

(
  i=0
  while [ "$i" -lt 45 ]; do
    if command -v curl >/dev/null 2>&1 && curl -fsS --noproxy '*' "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
      echo ""
      echo "[Ready] Drawing Studio is live at http://127.0.0.1:${PORT}"
      if [ -f "$DRAWING_DATA/admin-password" ]; then
        if [ "$FIRST_BOOT" -eq 1 ] || [ "$SHOW_PASSWORD" -eq 1 ]; then
          echo "[Login] 管理员密码: $(cat "$DRAWING_DATA/admin-password")"
        else
          echo "[Login] 密码文件: $DRAWING_DATA/admin-password"
        fi
      fi
      if [ "${DRAWING_NO_OPEN:-0}" != "1" ] && command -v termux-open-url >/dev/null 2>&1; then
        termux-open-url "http://127.0.0.1:${PORT}" >/dev/null 2>&1 || true
      fi
      break
    fi
    i=$((i + 1))
    sleep 1
  done
) &

exec "$VENV_DIR/bin/uvicorn" backend.main:app --host "$HOST" --port "$PORT" --proxy-headers
