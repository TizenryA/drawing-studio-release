#!/usr/bin/env bash
set -euo pipefail

# One-click installer & launcher for Drawing Studio on Android Termux.
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/TizenryA/drawing-studio-release/main/ops/termux-oneclick.sh | bash
# Optional env vars:
#   DRAWING_VERSION=1.2.1
#   DRAWING_STUDIO_DIR="$HOME/drawing-studio"
#   GITHUB_PROXY="https://ghproxy.net/"   # optional GitHub download accelerator prefix

VERSION="${DRAWING_VERSION:-1.2.1}"
TARGET_DIR="${DRAWING_STUDIO_DIR:-$HOME/drawing-studio}"
GITHUB_REPO="TizenryA/drawing-studio-release"
ZIP_NAME="drawing-studio-${VERSION}-android-termux.zip"
RAW_URL="https://github.com/${GITHUB_REPO}/releases/download/v${VERSION}/${ZIP_NAME}"
DOWNLOAD_URL="${GITHUB_PROXY:-}${RAW_URL}"

echo "============================================================"
echo "  Drawing Studio v${VERSION} · Termux 一键安装与启动"
echo "============================================================"

# If already running inside an extracted bundle / git repo, just install & start in place
if [ -f "./ops/start-termux.sh" ] && [ -f "./web/dist/index.html" ]; then
  TARGET_DIR="$(pwd)"
  echo "[Local] Detected extracted bundle at $TARGET_DIR"
  bash "$TARGET_DIR/ops/install-termux.sh"
  exec bash "$TARGET_DIR/ops/start-termux.sh" --show-password "$@"
fi

if command -v pkg >/dev/null 2>&1; then
  pkg update -y
  pkg install -y curl unzip python python-pip python-pillow ffmpeg openssl
fi

WORK_TMP="${TMPDIR:-}"
if [ -z "$WORK_TMP" ] || [ ! -d "$WORK_TMP" ]; then
  if [ -n "${PREFIX:-}" ] && [ -d "$PREFIX/tmp" ]; then
    WORK_TMP="$PREFIX/tmp"
  else
    WORK_TMP="/tmp"
  fi
fi
TMP_ZIP="$(mktemp "$WORK_TMP/drawing-studio-${VERSION}-XXXXXX.zip")"
TMP_EXTRACT="$(mktemp -d "$WORK_TMP/drawing-studio-extract-XXXXXX")"
cleanup_dl() {
  rm -f "$TMP_ZIP"
  rm -rf "$TMP_EXTRACT"
}
trap cleanup_dl EXIT

echo "[Download] Fetching ${ZIP_NAME} ..."
curl -fsSL "$DOWNLOAD_URL" -o "$TMP_ZIP"

echo "[Extract] Unpacking to $TARGET_DIR (existing data/ & config/ preserved)..."
unzip -q -o "$TMP_ZIP" -d "$TMP_EXTRACT"

ROOT_SUB="$(find "$TMP_EXTRACT" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
if [ -z "$ROOT_SUB" ] || [ ! -f "$ROOT_SUB/ops/start-termux.sh" ]; then
  echo "[Error] Unexpected archive layout in $ZIP_NAME"
  exit 1
fi

mkdir -p "$TARGET_DIR"
cp -a "$ROOT_SUB"/. "$TARGET_DIR"/

rm -f "$TMP_ZIP"
rm -rf "$TMP_EXTRACT"
trap - EXIT

cd "$TARGET_DIR"
chmod +x ops/install-termux.sh ops/start-termux.sh ops/termux-widget-start.sh ops/termux-oneclick.sh || true
[ -f "./run-termux.sh" ] && chmod +x "./run-termux.sh" || true

bash "$TARGET_DIR/ops/install-termux.sh"
exec bash "$TARGET_DIR/ops/start-termux.sh" --show-password "$@"
