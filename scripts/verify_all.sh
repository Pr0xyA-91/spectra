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

if [ -f "$REPO_ROOT/publish_release.sh" ]; then
  echo "=== [3b/4] Sanitized public-tree test import & private-exclusion check ==="
  python3 - "$REPO_ROOT" <<'PYEOF'
import os
import re
import shutil
import subprocess
import sys
import tempfile

repo_root = sys.argv[1]
pub_script = os.path.join(repo_root, "publish_release.sh")
with open(pub_script, "r", encoding="utf-8") as fh:
    pub_text = fh.read()

m = re.search(r"PRIVATE_ITEMS=\((.*?)\)", pub_text, re.DOTALL)
if not m:
    print("ERROR: Could not parse PRIVATE_ITEMS from publish_release.sh", file=sys.stderr)
    sys.exit(1)

private_items = [item.strip().strip('"').strip("'") for item in re.findall(r'"([^"]+)"', m.group(1))]
private_set = {p.rstrip("/") for p in private_items}

# Build a lightweight symlinked mirror of repo_root excluding PRIVATE_ITEMS
sandbox = tempfile.mkdtemp(prefix="spectra_sanitized_check_")
try:
    # Collect parent dirs that contain a private item so we mirror them selectively
    partial_dirs = set()
    for rel in private_set:
        parts = rel.split("/")
        for i in range(1, len(parts)):
            partial_dirs.add("/".join(parts[:i]))

    def link_tree(src_dir, dst_dir, rel_prefix=""):
        os.makedirs(dst_dir, exist_ok=True)
        for entry in os.listdir(src_dir):
            if entry in (".git", "target", "__pycache__") or (rel_prefix == "web" and entry == "node_modules"):
                continue
            rel = f"{rel_prefix}/{entry}" if rel_prefix else entry
            if rel in private_set:
                continue
            src_path = os.path.join(src_dir, entry)
            dst_path = os.path.join(dst_dir, entry)
            if rel in partial_dirs and os.path.isdir(src_path):
                link_tree(src_path, dst_path, rel)
            else:
                os.symlink(src_path, dst_path)

    link_tree(repo_root, sandbox)

    # 1) Verify every test module discovers & imports cleanly without private files
    check_code = r"""
import sys, unittest
loader = unittest.TestLoader()
suite = loader.discover("tests")
errors = []
def walk(s):
    for item in s:
        if isinstance(item, unittest.TestSuite):
            walk(item)
        elif item.__class__.__name__ == "_FailedTest":
            errors.append(f"{item.id()}: {getattr(item, '_exception', 'import failed')}")
walk(suite)
if errors:
    print("Sanitized public-tree test discovery FAILED:\n" + "\n".join(errors), file=sys.stderr)
    sys.exit(1)
print(f"Sanitized discovery OK ({suite.countTestCases()} tests discovered with 0 import errors).")
"""
    res = subprocess.run([sys.executable, "-c", check_code], cwd=sandbox)
    if res.returncode != 0:
        sys.exit(res.returncode)

    # 2) Run any test file that references a stripped private item's basename
    private_tokens = {os.path.basename(p).removesuffix(".py") for p in private_set if os.path.basename(p)}
    targeted = []
    tests_dir = os.path.join(sandbox, "tests")
    for fname in sorted(os.listdir(tests_dir)):
        if not (fname.startswith("test_") and fname.endswith(".py")):
            continue
        fpath = os.path.join(tests_dir, fname)
        with open(fpath, "r", encoding="utf-8", errors="ignore") as tfh:
            body = tfh.read()
        if any(tok in body for tok in private_tokens):
            targeted.append(f"tests/{fname}")

    if targeted:
        print(f"Running sanitized-tree targeted tests: {', '.join(targeted)}")
        res2 = subprocess.run([sys.executable, "-m", "unittest", *targeted, "-q"], cwd=sandbox)
        if res2.returncode != 0:
            sys.exit(res2.returncode)
finally:
    shutil.rmtree(sandbox, ignore_errors=True)
PYEOF
fi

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
