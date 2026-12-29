#!/usr/bin/env bash
set -euo pipefail

resolve_project_dir() {
  if [ -n "${DRAWING_STUDIO_DIR:-}" ] && [ -f "$DRAWING_STUDIO_DIR/ops/start-termux.sh" ]; then
    printf '%s\n' "$DRAWING_STUDIO_DIR"
    return 0
  fi
  local script_parent
  script_parent="$(cd "$(dirname "$0")/.." && pwd)"
  if [ -f "$script_parent/ops/start-termux.sh" ]; then
    printf '%s\n' "$script_parent"
    return 0
  fi
  for cand in "$HOME/drawing-studio" "$HOME/drawing-studio-1.2.1" "$HOME/drawing-studio-1.2.0" "$HOME/drawing-studio-1.1.2" "$HOME/drawing-studio-1.1.1" "$HOME/drawing-studio-1.1.0" "$HOME/drawing-studio-1.0.49" "$HOME/drawing-studio-1.0.48" "$HOME/drawing-studio-1.0.47" "$HOME/drawing-studio-1.0.46" "$HOME/drawing-studio-1.0.45" "$HOME/storage/downloads/drawing-studio"; do
    if [ -f "$cand/ops/start-termux.sh" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  return 1
}

PROJECT_DIR="$(resolve_project_dir || true)"
if [ -z "$PROJECT_DIR" ]; then
  echo "[Error] Cannot find Drawing Studio directory."
  echo "        Set DRAWING_STUDIO_DIR=/path/to/drawing-studio before launching."
  read -r -p "Press Enter to close..." _
  exit 1
fi

cd "$PROJECT_DIR"
exec bash "$PROJECT_DIR/ops/start-termux.sh" "$@"
