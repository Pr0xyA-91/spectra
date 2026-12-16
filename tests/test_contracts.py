#!/usr/bin/env python3
"""Cross-layer contract tests across React UI, Python backend, Rust HTTP gateway, and AI manifest."""

import json
import os
import re
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _extract_python_routes() -> set:
    """Collect every literal '/api/...' path registered in spectra_web/."""
    routes = set()
    web_dir = os.path.join(REPO_ROOT, "spectra_web")
    route_re = re.compile(r'["\'](/api/[a-zA-Z0-9_/-]+)["\']')
    for fn in sorted(os.listdir(web_dir)):
        if not fn.endswith(".py"):
            continue
        with open(os.path.join(web_dir, fn), "r", encoding="utf-8") as f:
            for match in route_re.findall(f.read()):
                routes.add(match)
    return routes


def _extract_rust_native_routes() -> set:
    """Collect '/api/...' routes handled directly by crates/spectra-agent/src/http_gateway.rs."""
    gw_path = os.path.join(REPO_ROOT, "crates", "spectra-agent", "src", "http_gateway.rs")
    with open(gw_path, "r", encoding="utf-8") as f:
        text = f.read()
    return set(re.findall(r'"(/api/[a-zA-Z0-9_/-]+)"', text))


def _rust_gateway_is_long_route(path: str) -> bool:
    """Mirror of upstream_response_timeout_for() in crates/spectra-agent/src/http_gateway.rs."""
    return (
        path.startswith("/api/ai/")
        or "/ai_" in path
        or path.startswith("/api/hmi/semantic")
        or path.startswith("/api/hmi/ai/")
        or path.startswith("/api/hmi/audit")
        or path.startswith("/api/hmi/patch")
        or path.startswith("/api/offsets/calibrate")
        or path.startswith("/api/export")
        or path.startswith("/api/stats")
        or path.startswith("/api/mapper/sweep")
        or path.startswith("/api/backup")
    )


class TestCrossLayerContracts(unittest.TestCase):
    def test_every_ai_and_long_python_route_gets_long_gateway_timeout(self):
        """Every AI, calibration, HMI audit/semantic/patch, and sweep route must get the 660s timeout."""
        routes = _extract_python_routes()
        self.assertGreater(len(routes), 20)

        long_running_markers = (
            "/ai/",
            "/ai_",
            "/hmi/semantic",
            "/hmi/audit",
            "/hmi/patch",
            "/offsets/calibrate",
            "/mapper/sweep",
        )
        uncovered = []
        for route in sorted(routes):
            if any(m in route for m in long_running_markers):
                if not _rust_gateway_is_long_route(route):
                    uncovered.append(route)
        self.assertEqual(
            uncovered,
            [],
            f"Long-running backend routes missing from Rust 660s gateway timeout: {uncovered}",
        )

        # Also verify http_gateway.rs actually contains the '/ai_' and '/api/ai/' guards
        gw_path = os.path.join(REPO_ROOT, "crates", "spectra-agent", "src", "http_gateway.rs")
        with open(gw_path, "r", encoding="utf-8") as f:
            gw_src = f.read()
        for needle in (
            'path.starts_with("/api/ai/")',
            'path.contains("/ai_")',
            'path.starts_with("/api/hmi/semantic")',
            'path.starts_with("/api/hmi/audit")',
            'path.starts_with("/api/hmi/patch")',
            'path.starts_with("/api/offsets/calibrate")',
        ):
            self.assertIn(needle, gw_src, f"Missing expected long-timeout guard in http_gateway.rs: {needle}")

    def test_every_frontend_fetch_api_route_exists_in_backend(self):
        """Every fetch('/api/...') path in web/src/ must exist in spectra_web/ or http_gateway.rs."""
        valid_routes = _extract_python_routes() | _extract_rust_native_routes()
        src_root = os.path.join(REPO_ROOT, "web", "src")
        fetch_re = re.compile(r"""fetch\(\s*[`'"](/api/[a-zA-Z0-9_/-]+)""")
        missing = []
        for dirpath, _, filenames in os.walk(src_root):
            for fn in sorted(filenames):
                if not fn.endswith((".js", ".jsx")):
                    continue
                full = os.path.join(dirpath, fn)
                with open(full, "r", encoding="utf-8") as f:
                    content = f.read()
                for route in fetch_re.findall(content):
                    if route not in valid_routes:
                        rel = os.path.relpath(full, REPO_ROOT)
                        missing.append(f"{rel}: {route}")
        self.assertEqual(missing, [], f"Frontend fetch() calls targeting unknown API routes: {missing}")

    def test_ai_manifest_engine_assets_have_valid_sha256_and_https_urls(self):
        """All llama.cpp engine assets in ai_manifest.json must pin 64-hex SHA-256 and trusted HTTPS URLs."""
        from spectra_hmi.llama_service import _validate_download_url

        manifest_path = os.path.join(REPO_ROOT, "spectra_hmi", "ai_manifest.json")
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)

        assets = (manifest.get("engine") or {}).get("assets") or {}
        self.assertGreaterEqual(len(assets), 8, "Expected Linux + Windows x64/arm64 CPU/Vulkan assets")
        sha_re = re.compile(r"^[0-9a-f]{64}$")
        for key, asset in assets.items():
            url = str(asset.get("url") or "")
            ok, msg = _validate_download_url(url)
            self.assertTrue(ok, f"Engine asset {key} has invalid URL: {msg}")
            sha = str(asset.get("sha256") or "")
            self.assertRegex(sha, sha_re, f"Engine asset {key} missing valid 64-hex sha256")

        for m in manifest.get("models") or []:
            ok, msg = _validate_download_url(str(m.get("gguf_url") or ""))
            self.assertTrue(ok, f"Model {m.get('id')} has invalid gguf_url: {msg}")
            if m.get("mmproj_url"):
                ok_mm, msg_mm = _validate_download_url(str(m.get("mmproj_url") or ""))
                self.assertTrue(ok_mm, f"Model {m.get('id')} has invalid mmproj_url: {msg_mm}")

    def test_no_stale_ollama_port_or_status_refs(self):
        """Guard against regressions to legacy 11434 port or aiStatus?.ollama bindings."""
        forbidden = [
            ("127.0.0.1:11434", "stale Ollama port 11434"),
            ("aiStatus?.ollama", "stale aiStatus?.ollama reference (use aiStatus?.runtime)"),
            ("aiStatus.ollama", "stale aiStatus.ollama reference (use aiStatus.runtime)"),
        ]
        scan_dirs = [
            os.path.join(REPO_ROOT, "web", "src"),
            os.path.join(REPO_ROOT, "spectra_hmi"),
        ]
        hits = []
        for root in scan_dirs:
            for dirpath, _, filenames in os.walk(root):
                for fn in sorted(filenames):
                    if not fn.endswith((".js", ".jsx", ".py")):
                        continue
                    full = os.path.join(dirpath, fn)
                    with open(full, "r", encoding="utf-8") as f:
                        content = f.read()
                    for needle, reason in forbidden:
                        if needle in content:
                            rel = os.path.relpath(full, REPO_ROOT)
                            hits.append(f"{rel}: {reason}")
        self.assertEqual(hits, [], f"Found stale Ollama references: {hits}")

    def test_no_local_import_shadowing_in_spectra_web(self):
        """Guard against local `import X` inside route methods shadowing module-level imports (UnboundLocalError)."""
        import ast

        web_pkg = os.path.join(REPO_ROOT, "spectra_web")
        shadows = []
        for fn in sorted(os.listdir(web_pkg)):
            if not fn.endswith(".py"):
                continue
            path = os.path.join(web_pkg, fn)
            with open(path, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), path)
            mod_imports = set()
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for a in node.names:
                        mod_imports.add(a.asname or a.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    for a in node.names:
                        mod_imports.add(a.asname or a.name)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for sub in ast.walk(node):
                        if sub is node:
                            continue
                        if isinstance(sub, (ast.Import, ast.ImportFrom)):
                            for a in sub.names:
                                nm = a.asname or a.name.split(".")[0]
                                if nm in mod_imports:
                                    shadows.append(f"spectra_web/{fn}:{sub.lineno} in {node.name}() shadows {nm!r}")
        self.assertEqual(shadows, [], f"Local imports shadow module-level imports: {shadows}")


if __name__ == "__main__":
    unittest.main()
