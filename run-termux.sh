#!/usr/bin/env bash
set -euo pipefail
PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"
exec bash "$PROJECT_DIR/ops/start-termux.sh" --show-password "$@"
