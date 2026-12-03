#!/usr/bin/env bash
# SPECTRA unified 4-layer verification gate.
# Usage:
#   bash scripts/verify_all.sh                   # Full Linux lint + build + Rust + Python tests
#   bash scripts/verify_all.sh --windows-parity  # Also check parity against ../spectra-win
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

CHECK_WIN=0
for arg in "$@"; do
  case "$arg" in
    --windows-parity) CHECK_WIN=1 ;;
  esac
done

echo "=== [1/4] Frontend static lint (no-undef) & production build ==="
npm --prefix web run lint
npm --prefix web run build

echo "=== [2/4] Rust workspace unit & gateway tests ==="
cargo test --workspace --exclude spectra-py

echo "=== [3/4] Python unit, contract & mock llama-server E2E tests ==="
python3 -m unittest discover -s tests -q

if [ "$CHECK_WIN" -eq 1 ]; then
  WIN_DIR="${SPECTRA_WIN_DIR:-$(dirname "$REPO_ROOT")/spectra-win}"
  echo "=== [4/4] Windows parity check ($WIN_DIR) ==="
  if [ ! -d "$WIN_DIR" ]; then
    echo "ERROR: Windows checkout not found at $WIN_DIR" >&2
    exit 1
  fi
  for rel in \
    spectra_ai.py \
    spectra_hmi/llama_service.py \
    spectra_hmi/ai_manifest.json \
    spectra_hmi/semantic_audit.py \
    spectra_web/routes_post_cloud_ai.py \
    spectra_web/routes_post_hw.py \
    crates/spectra-agent/src/http_gateway.rs \
    web/src/components/MemMapperTab.jsx \
    web/src/components/AiStatusBar.jsx \
    web/src/components/workspace/useGlobalAiControl.js
  do
    if ! cmp -s "$REPO_ROOT/$rel" "$WIN_DIR/$rel"; then
      echo "ERROR: Drift detected between Linux and Windows on: $rel" >&2
      exit 1
    fi
  done
  if ! grep -q "spectra_hmi/ai_manifest.json" "$WIN_DIR/spectra.spec"; then
    echo "ERROR: spectra-win/spectra.spec is missing spectra_hmi/ai_manifest.json" >&2
    exit 1
  fi
  echo "Windows parity OK."
else
  echo "=== [4/4] Windows parity check skipped (pass --windows-parity to enable) ==="
fi

echo ""
echo "[OK] All SPECTRA verification gates passed."
