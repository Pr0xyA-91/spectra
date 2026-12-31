#!/usr/bin/env python3
"""SPECTRA ai_manifest.json loader, pinned SHA-256 HTTPS downloader & archive extractor."""

import base64
import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from tls_utils import get_ssl_context, validate_download_url


_ALLOWED_DOWNLOAD_HOSTS = (
    "github.com",
    "githubusercontent.com",
    "huggingface.co",
    "hf.co",
)

_MAX_ARCHIVE_EXTRACT_BYTES = 512 * 1024 * 1024  # 512 MiB decompression-bomb cap
AI_MANIFEST_DOMAIN_PREFIX = b"SPECTRA-AI-MANIFEST-V1\n"
MANIFEST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai_manifest.json")

_manifest_cache_lock = threading.Lock()
_models_cache_lock = threading.Lock()

_bundled_manifest_cache: Optional[Dict[str, Any]] = None
_bundled_manifest_mtime: float = -1.0
_remote_manifest_cache: Optional[Dict[str, Any]] = None
_remote_manifest_fetched_at: float = 0.0
_update_status_cache: Optional[Dict[str, Any]] = None
_models_cache: Optional[Tuple[List[Dict[str, Any]], List[str]]] = None
_models_cached_at: float = 0.0
_models_cache_dir: str = ""


def get_cached_update_status() -> Optional[Dict[str, Any]]:
    """Return the last cached AI update check snapshot (or None)."""
    return _update_status_cache


def invalidate_downloader_caches() -> None:
    """Clear short-lived installed-model and update-status caches."""
    global _models_cache, _models_cached_at, _update_status_cache
    with _models_cache_lock:
        _models_cache = None
        _models_cached_at = 0.0
    _update_status_cache = None


def verify_ai_manifest_signature(
    manifest: Dict[str, Any],
    trusted_keys: Optional[Dict[str, bytes]] = None,
) -> Tuple[bool, str]:
    """
    Verify Ed25519 signature on a remote `ai_manifest.json` using `offset_db_sync`.
    Always fails closed: unsigned or tampered remote manifests are rejected so the caller
    falls back cleanly to the bundled `spectra_hmi/ai_manifest.json`.
    """
    if not isinstance(manifest, dict):
        return False, "AI manifest must be a JSON object"
    import offset_db_sync

    keys = trusted_keys if trusted_keys is not None else offset_db_sync.get_trusted_public_keys()
    if not keys:
        return False, "No trusted public keys configured for ai_manifest.json"
    key_id = str(manifest.get("key_id") or "").strip()
    sig_b64 = str(manifest.get("signature_b64") or "").strip()
    if not key_id or not sig_b64:
        return False, "Missing key_id or signature_b64 on remote ai_manifest.json"
    pubkey = keys.get(key_id)
    if pubkey is None:
        return False, f"Untrusted key_id: {key_id!r}"
    try:
        sig = base64.b64decode(sig_b64, validate=True)
    except Exception:
        return False, "Malformed base64 signature_b64 in ai_manifest.json"
    msg = AI_MANIFEST_DOMAIN_PREFIX + offset_db_sync.canonical_json_bytes(manifest)
    if not offset_db_sync.ed25519_verify(pubkey, msg, sig):
        return False, "Invalid Ed25519 signature on ai_manifest.json"
    return True, "verified"


def _validate_download_url(url: str) -> Tuple[bool, str]:
    """Ensure remote manifest / engine / GGUF URLs use HTTPS and trusted release hosts."""
    return validate_download_url(url, _ALLOWED_DOWNLOAD_HOSTS, allow_subdomains=True)


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Enforce HTTPS + trusted-host allowlist on every 3xx redirect hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        ok, err = _validate_download_url(newurl)
        if not ok:
            raise urllib.error.URLError(err)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_SAFE_URL_OPENER = urllib.request.build_opener(
    urllib.request.HTTPSHandler(context=get_ssl_context()),
    _SafeRedirectHandler(),
)


def _validate_safe_filename(name: str) -> Tuple[bool, str]:
    """Ensure manifest/metadata filenames are plain basenames with no traversal."""
    s = (name or "").strip()
    if (
        not s
        or "\x00" in s
        or "/" in s
        or "\\" in s
        or s in (".", "..")
        or s.startswith("-")
        or os.path.basename(s) != s
    ):
        return False, f"Invalid unsafe filename: {name!r}"
    return True, s


def _is_path_within(base_dir: str, candidate: str) -> bool:
    try:
        real_base = os.path.realpath(base_dir)
        real_cand = os.path.realpath(candidate)
        return os.path.commonpath([real_base, real_cand]) == real_base
    except Exception:
        return False


def _copy_bounded(src_f, dst_f, remaining_bytes: int, chunk_size: int = 256 * 1024) -> int:
    """Copy stream up to remaining_bytes; raises RuntimeError on decompression bomb."""
    written = 0
    while True:
        buf = src_f.read(chunk_size)
        if not buf:
            break
        written += len(buf)
        if written > remaining_bytes:
            raise RuntimeError("Archive extraction exceeded 512 MiB safety limit.")
        dst_f.write(buf)
    return written


def _safe_model_dirname(model_id: str) -> str:
    """Convert a catalog ID like 'gemma4:e4b' into a safe directory name."""
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", (model_id or "").strip().lower())
    cleaned = cleaned.strip("._-")
    return cleaned or "unknown_model"


def _sha256_file(path: str, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk_size)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


class HmiLlamaDownloaderMixin:
    """Manifest loading, pinned SHA-256 HTTPS downloads, archive extraction, and model storage."""

    @classmethod
    def _invalidate_caches(cls) -> None:
        invalidate_downloader_caches()

    @classmethod
    def get_llama_base_dir(cls) -> str:
        if os.name == "nt":
            local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            return os.path.join(local_app, "SPECTRA", "llama-cpp")
        xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        return os.path.join(xdg_data, "spectra", "llama-cpp")

    @classmethod
    def get_llama_bin_dir(cls) -> str:
        return os.path.join(cls.get_llama_base_dir(), "bin")

    @classmethod
    def get_models_dir(cls) -> str:
        if os.name == "nt":
            local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
            return os.path.join(local_app, "SPECTRA", "models")
        xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        return os.path.join(xdg_data, "spectra", "models")

    @classmethod
    def get_model_dir(cls, model_id: str) -> str:
        return os.path.join(cls.get_models_dir(), _safe_model_dirname(model_id))

    @classmethod
    def load_ai_manifest(cls, prefer_remote: bool = False) -> Dict[str, Any]:
        """Load bundled ai_manifest.json (mtime-cached), optionally overlaying a cached remote manifest."""
        global _bundled_manifest_cache, _bundled_manifest_mtime
        if prefer_remote:
            with _manifest_cache_lock:
                if isinstance(_remote_manifest_cache, dict) and _remote_manifest_cache.get("models"):
                    return _remote_manifest_cache

        try:
            mtime = os.path.getmtime(MANIFEST_PATH)
        except OSError:
            mtime = -1.0

        with _manifest_cache_lock:
            if _bundled_manifest_cache is not None and mtime == _bundled_manifest_mtime:
                return _bundled_manifest_cache

        bundled: Dict[str, Any] = {"schema_version": 1, "engine": {}, "models": []}
        try:
            with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                bundled = data
        except Exception:
            pass

        with _manifest_cache_lock:
            _bundled_manifest_cache = bundled
            _bundled_manifest_mtime = mtime
        return bundled

    @classmethod
    def fetch_remote_manifest(cls, timeout: float = 6.0) -> Optional[Dict[str, Any]]:
        """Fetch latest ai_manifest.json from remote URL (Ed25519-verified, cached for 15 minutes)."""
        global _remote_manifest_cache, _remote_manifest_fetched_at
        now = time.time()
        with _manifest_cache_lock:
            if _remote_manifest_cache is not None and (now - _remote_manifest_fetched_at) < 900.0:
                return _remote_manifest_cache

        bundled = cls.load_ai_manifest(prefer_remote=False)
        remote_url = str(bundled.get("remote_manifest_url") or "").strip()
        ok_url, _ = _validate_download_url(remote_url)
        if not ok_url:
            return None
        try:
            req = urllib.request.Request(remote_url, headers={"User-Agent": "SPECTRA-AI-Updater"})
            with _SAFE_URL_OPENER.open(req, timeout=timeout) as resp:
                if resp.status == 200:
                    parsed = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8"))
                    if isinstance(parsed, dict) and isinstance(parsed.get("models"), list) and parsed.get("engine"):
                        ok_sig, _reason = verify_ai_manifest_signature(parsed)
                        if not ok_sig:
                            return None
                        with _manifest_cache_lock:
                            _remote_manifest_cache = parsed
                            _remote_manifest_fetched_at = now
                        return parsed
        except Exception:
            pass
        return None

    @classmethod
    def get_catalog_entry(cls, model_id: str) -> Optional[Dict[str, Any]]:
        target = (model_id or "").strip().lower()
        if not target:
            return None
        manifest = cls.load_ai_manifest(prefer_remote=True)
        for m in manifest.get("models") or []:
            if str(m.get("id") or "").strip().lower() == target:
                return dict(m)
        return None

    @classmethod
    def _llama_binary_name(cls) -> str:
        return "llama-server.exe" if os.name == "nt" else "llama-server"

    @classmethod
    def find_llama_server_binary(cls) -> Optional[str]:
        """Locate managed llama-server binary first, then fall back to PATH."""
        bin_name = cls._llama_binary_name()
        managed = os.path.join(cls.get_llama_bin_dir(), bin_name)
        if os.path.isfile(managed) and (os.name == "nt" or os.access(managed, os.X_OK)):
            return managed
        sys_bin = shutil.which(bin_name) or shutil.which("llama-server")
        if sys_bin and os.path.isfile(sys_bin):
            return sys_bin
        return None

    @classmethod
    def get_installed_engine_meta(cls) -> Dict[str, Any]:
        meta_path = os.path.join(cls.get_llama_base_dir(), "engine_meta.json")
        if os.path.isfile(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        bin_path = cls.find_llama_server_binary()
        if bin_path:
            return {
                "tag": "system",
                "variant": "system",
                "binary_path": bin_path,
                "managed": False,
            }
        return {}

    @classmethod
    def list_installed_models_detailed(cls, use_cache: bool = True) -> Tuple[List[Dict[str, Any]], List[str]]:
        """
        Scan ~/.local/share/spectra/models/ for installed Gemma GGUF models.
        Returns (installed_catalog_models, deprecated_or_unknown_models).
        """
        global _models_cache, _models_cached_at, _models_cache_dir
        models_dir = cls.get_models_dir()
        now_ts = time.time()
        if use_cache:
            with _models_cache_lock:
                if (
                    _models_cache is not None
                    and _models_cache_dir == models_dir
                    and (now_ts - _models_cached_at) < 5.0
                ):
                    return [dict(m) for m in _models_cache[0]], list(_models_cache[1])

        manifest = cls.load_ai_manifest(prefer_remote=True)
        catalog_by_id = {str(m.get("id")): m for m in (manifest.get("models") or []) if m.get("id")}
        catalog_by_dir = {_safe_model_dirname(mid): mid for mid in catalog_by_id}

        installed: List[Dict[str, Any]] = []
        deprecated: List[str] = []

        if not os.path.isdir(models_dir):
            with _models_cache_lock:
                _models_cache = ([], [])
                _models_cached_at = now_ts
                _models_cache_dir = models_dir
            return installed, deprecated

        for entry in sorted(os.listdir(models_dir)):
            full = os.path.join(models_dir, entry)
            if os.path.isfile(full) and entry.lower().endswith(".gguf"):
                deprecated.append(entry)
                continue
            if not os.path.isdir(full):
                continue

            meta_path = os.path.join(full, "model_meta.json")
            meta: Dict[str, Any] = {}
            if os.path.isfile(meta_path):
                try:
                    with open(meta_path, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        meta = loaded
                except Exception:
                    meta = {}

            model_id = str(meta.get("id") or catalog_by_dir.get(entry) or "").strip()
            cat = catalog_by_id.get(model_id)
            if not cat:
                # Unknown / deprecated model folder containing GGUF files
                ggufs = [fn for fn in os.listdir(full) if fn.lower().endswith(".gguf")]
                if ggufs or meta:
                    deprecated.append(model_id or entry)
                continue

            raw_gguf = str(meta.get("gguf_file") or cat.get("gguf_file") or "")
            ok_gf, gguf_file = _validate_safe_filename(raw_gguf)
            gguf_path = os.path.join(full, gguf_file) if ok_gf else ""
            if not gguf_path or not _is_path_within(full, gguf_path) or not os.path.isfile(gguf_path):
                # Check if any complete non-mmproj gguf exists
                alt_ggufs = [
                    fn for fn in os.listdir(full)
                    if fn.lower().endswith(".gguf") and "mmproj" not in fn.lower()
                ]
                if not alt_ggufs:
                    continue
                gguf_file = alt_ggufs[0]
                gguf_path = os.path.join(full, gguf_file)

            raw_mm = str(meta.get("mmproj_file") or cat.get("mmproj_file") or "")
            ok_mm, mmproj_file = _validate_safe_filename(raw_mm)
            mmproj_path = os.path.join(full, mmproj_file) if ok_mm else ""
            has_mmproj = bool(mmproj_path and _is_path_within(full, mmproj_path) and os.path.isfile(mmproj_path))

            total_bytes = os.path.getsize(gguf_path)
            if has_mmproj:
                total_bytes += os.path.getsize(mmproj_path)

            installed_sha = str(meta.get("gguf_sha256") or "")
            expected_sha = str(cat.get("gguf_sha256") or "")
            installed_mm_sha = str(meta.get("mmproj_sha256") or "")
            expected_mm_sha = str(cat.get("mmproj_sha256") or "")

            update_available = False
            if expected_sha and installed_sha and installed_sha != expected_sha:
                update_available = True
            if cat.get("supports_vision") and expected_mm_sha:
                if not has_mmproj or (installed_mm_sha and installed_mm_sha != expected_mm_sha):
                    update_available = True

            installed.append({
                "id": model_id,
                "name": model_id,
                "gguf_path": gguf_path,
                "mmproj_path": mmproj_path if has_mmproj else None,
                "size_bytes": total_bytes,
                "size_mb": round(total_bytes / (1024 * 1024), 1),
                "gguf_sha256": installed_sha,
                "mmproj_sha256": installed_mm_sha,
                "installed_at": meta.get("installed_at"),
                "supports_vision": bool(cat.get("supports_vision") and has_mmproj),
                "update_available": update_available,
            })

        with _models_cache_lock:
            _models_cache = ([dict(m) for m in installed], list(deprecated))
            _models_cached_at = now_ts
            _models_cache_dir = models_dir
        return installed, deprecated

    @classmethod
    def check_ai_updates(cls, check_remote: bool = True) -> Dict[str, Any]:
        """
        Check whether a newer llama.cpp engine build or newer Gemma GGUF revision is available.
        Optionally fetches remote ai_manifest.json (non-fatal when offline).
        """
        global _update_status_cache
        remote_checked = False
        if check_remote:
            remote = cls.fetch_remote_manifest()
            remote_checked = remote is not None

        manifest = cls.load_ai_manifest(prefer_remote=True)
        engine_spec = manifest.get("engine") or {}
        latest_tag = str(engine_spec.get("tag") or "").strip()

        engine_meta = cls.get_installed_engine_meta()
        installed_tag = str(engine_meta.get("tag") or "").strip()
        managed_engine = bool(engine_meta.get("managed", False))
        engine_update_available = bool(
            latest_tag
            and installed_tag
            and managed_engine
            and installed_tag != latest_tag
        )

        installed_detailed, deprecated = cls.list_installed_models_detailed()
        model_updates: List[Dict[str, Any]] = []
        for item in installed_detailed:
            if item.get("update_available"):
                cat = cls.get_catalog_entry(item["id"]) or {}
                model_updates.append({
                    "id": item["id"],
                    "installed_sha256": item.get("gguf_sha256", "")[:12],
                    "latest_sha256": str(cat.get("gguf_sha256") or "")[:12],
                    "size_mb": cat.get("disk_mb", 0),
                })

        result = {
            "checked_at": time.time(),
            "remote_checked": remote_checked,
            "engine_update_available": engine_update_available,
            "installed_engine_tag": installed_tag or None,
            "latest_engine_tag": latest_tag or None,
            "model_updates": model_updates,
            "deprecated_models": deprecated,
            "has_updates": bool(engine_update_available or model_updates),
        }
        _update_status_cache = result
        return result

    @classmethod
    def get_ai_download_progress(cls) -> Dict[str, Any]:
        """Return a thread-safe snapshot of the active engine/model download task."""
        with cls._download_lock:
            return dict(cls._download_state)

    @classmethod
    def _update_dl_state(cls, **kwargs: Any) -> None:
        with cls._download_lock:
            cls._download_state.update(kwargs)

    @classmethod
    def cancel_active_download(cls) -> Dict[str, Any]:
        with cls._download_lock:
            cls._download_state["cancel_requested"] = True
            if cls._download_state.get("active"):
                cls._download_state["status_text"] = "Cancelling download..."
        return {"status": "CANCEL_REQUESTED", "message": "Cancellation requested."}

    @classmethod
    def _select_engine_asset(cls, manifest: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
        """Select the optimal llama.cpp release asset for Linux or Windows (Vulkan if available, else CPU)."""
        assets = (manifest.get("engine") or {}).get("assets") or {}
        machine = platform.machine().lower()
        is_arm = machine in ("aarch64", "arm64")
        use_vulkan = cls.detect_vulkan_available()
        os_prefix = "win" if os.name == "nt" else "linux"

        if is_arm:
            key = f"{os_prefix}_arm64_vulkan" if use_vulkan else f"{os_prefix}_arm64_cpu"
        else:
            key = f"{os_prefix}_x86_64_vulkan" if use_vulkan else f"{os_prefix}_x86_64_cpu"

        if key in assets:
            return key, assets[key]
        fallback_key = f"{os_prefix}_x86_64_cpu"
        return fallback_key, assets.get(fallback_key, {})

    @classmethod
    def _download_file_resumable(
        cls,
        url: str,
        dest_path: str,
        expected_size: int = 0,
        expected_sha256: Optional[str] = None,
        phase_label: str = "Downloading...",
        model_id: str = "",
        base_completed: int = 0,
        grand_total: int = 0,
    ) -> Tuple[bool, str]:
        """
        Download a file via HTTPS with HTTP Range resume, live progress updates,
        optional SHA-256 verification, and atomic rename into `dest_path`.
        """
        ok_url, url_err = _validate_download_url(url)
        if not ok_url:
            return False, url_err
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
        part_path = dest_path + ".part"
        existing = os.path.getsize(part_path) if os.path.isfile(part_path) else 0
        if expected_size > 0 and existing > expected_size:
            try:
                os.remove(part_path)
            except OSError:
                pass
            existing = 0

        headers = {"User-Agent": "SPECTRA-Llama-Downloader/1.0"}
        if existing > 0:
            headers["Range"] = f"bytes={existing}-"

        if not expected_sha256 or not re.fullmatch(r"[0-9a-fA-F]{64}", str(expected_sha256).strip()):
            return False, f"Missing or invalid pinned SHA-256 digest for {os.path.basename(dest_path)}."
        expected_sha256 = str(expected_sha256).strip().lower()

        req = urllib.request.Request(url, headers=headers)
        t0 = time.time()
        session_bytes = 0
        try:
            with _SAFE_URL_OPENER.open(req, timeout=30.0) as resp:
                status = getattr(resp, "status", 200)
                if status == 206:
                    cr_hdr = str(resp.headers.get("Content-Range") or "").strip()
                    m_cr = re.match(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", cr_hdr, re.IGNORECASE)
                    if not m_cr or int(m_cr.group(1)) != existing:
                        try:
                            os.remove(part_path)
                        except OSError:
                            pass
                        return False, f"Resume Content-Range mismatch for {os.path.basename(dest_path)} (expected offset {existing}, got '{cr_hdr}')."
                    mode = "ab"
                    content_len = int(resp.headers.get("Content-Length") or 0)
                    file_total = existing + content_len if content_len > 0 else expected_size
                else:
                    mode = "wb"
                    existing = 0
                    content_len = int(resp.headers.get("Content-Length") or 0)
                    file_total = content_len if content_len > 0 else expected_size

                eff_grand_total = grand_total if grand_total > 0 else (base_completed + file_total)
                downloaded = existing
                last_ui_ts = 0.0

                with open(part_path, mode) as out_f:
                    while True:
                        with cls._download_lock:
                            if cls._download_state.get("cancel_requested"):
                                return False, "Download cancelled by user."
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        downloaded += len(chunk)
                        session_bytes += len(chunk)

                        now = time.time()
                        if (now - last_ui_ts) >= 0.25:
                            last_ui_ts = now
                            elapsed = max(0.05, now - t0)
                            speed_bps = session_bytes / elapsed
                            speed_mbps = round(speed_bps / (1024 * 1024), 2)
                            cur_total = base_completed + downloaded
                            pct = round(min(99.5, (cur_total / max(1, eff_grand_total)) * 100.0), 1)
                            rem_bytes = max(0, eff_grand_total - cur_total)
                            eta_sec = int(rem_bytes / speed_bps) if speed_bps > 1024 else 0
                            cls._update_dl_state(
                                active=True,
                                model=model_id,
                                phase_label=phase_label,
                                status_text=f"{phase_label} ({pct:.1f}% @ {speed_mbps:.1f} MB/s)",
                                completed_bytes=cur_total,
                                total_bytes=eff_grand_total,
                                percent=pct,
                                speed_mbps=speed_mbps,
                                eta_sec=eta_sec,
                            )
        except urllib.error.HTTPError as he:
            if he.code == 416 and expected_size > 0 and existing == expected_size:
                pass  # Already fully downloaded in .part
            else:
                return False, f"HTTP {he.code} while downloading {os.path.basename(dest_path)}: {he.reason}"
        except Exception as e:
            return False, f"Download error for {os.path.basename(dest_path)}: {e}"

        if expected_size > 0:
            actual_size = os.path.getsize(part_path) if os.path.isfile(part_path) else -1
            if actual_size != expected_size:
                try:
                    os.remove(part_path)
                except OSError:
                    pass
                return (
                    False,
                    f"Size mismatch for {os.path.basename(dest_path)} "
                    f"(expected {expected_size} bytes, got {actual_size} bytes).",
                )

        cls._update_dl_state(
            status="VERIFYING",
            phase_label=f"Verifying SHA-256 ({os.path.basename(dest_path)})...",
            status_text=f"Checking SHA-256 integrity of {os.path.basename(dest_path)}...",
        )
        actual_sha = _sha256_file(part_path)
        if not hmac.compare_digest(actual_sha.lower(), expected_sha256):
            try:
                os.remove(part_path)
            except OSError:
                pass
            return (
                False,
                f"SHA-256 mismatch for {os.path.basename(dest_path)} "
                f"(expected {expected_sha256[:12]}..., got {actual_sha[:12]}...).",
            )

        os.replace(part_path, dest_path)
        return True, "OK"

    @classmethod
    def install_or_update_llama_engine(
        cls,
        force: bool = False,
        part_of_model_download: bool = False,
    ) -> Dict[str, Any]:
        """Download and extract the pinned llama.cpp release archive into the managed llama-cpp/bin dir."""
        manifest = cls.load_ai_manifest(prefer_remote=True)
        engine_spec = manifest.get("engine") or {}
        tag = str(engine_spec.get("tag") or "b12927")
        variant_key, asset = cls._select_engine_asset(manifest)
        url = str(asset.get("url") or "").strip()
        raw_filename = str(asset.get("filename") or f"llama-{tag}.tar.gz")
        ok_fn, filename = _validate_safe_filename(raw_filename)
        if not ok_fn:
            return {"status": "ERROR", "message": filename}
        size = int(asset.get("size") or 0)
        expected_sha256 = str(asset.get("sha256") or "").strip()

        if not url:
            return {"status": "ERROR", "message": "No llama.cpp release asset defined in ai_manifest.json for this platform."}
        if not expected_sha256:
            return {"status": "ERROR", "message": "Refusing to install llama.cpp engine without a pinned SHA-256 digest."}

        bin_name = cls._llama_binary_name()
        existing_meta = cls.get_installed_engine_meta()
        managed_bin = os.path.join(cls.get_llama_bin_dir(), bin_name)
        if (
            not force
            and os.path.isfile(managed_bin)
            and existing_meta.get("tag") == tag
            and existing_meta.get("variant") == variant_key
        ):
            return {
                "status": "ALREADY_INSTALLED",
                "message": f"llama.cpp {tag} ({variant_key}) is already installed.",
                "binary_path": managed_bin,
                "tag": tag,
            }

        if not part_of_model_download:
            with cls._download_lock:
                if cls._download_state.get("active"):
                    return {"status": "BUSY", "message": "Another download is already in progress."}
                cls._download_state.update({
                    "active": True,
                    "is_engine": True,
                    "status": "INSTALLING_ENGINE",
                    "model": "llama.cpp",
                    "phase_label": f"Downloading llama.cpp {tag} ({variant_key})...",
                    "status_text": f"Downloading {filename}...",
                    "completed_bytes": 0,
                    "total_bytes": size,
                    "percent": 1.0,
                    "speed_mbps": 0.0,
                    "eta_sec": 0,
                    "error": "",
                })
        else:
            cls._update_dl_state(
                active=True,
                is_engine=True,
                status="INSTALLING_ENGINE",
                model="llama.cpp",
                phase_label=f"Downloading llama.cpp {tag} ({variant_key})...",
                status_text=f"Downloading {filename}...",
                completed_bytes=0,
                total_bytes=size,
                percent=1.0,
                speed_mbps=0.0,
                eta_sec=0,
                error="",
                cancel_requested=False,
            )

        # Stop running server before replacing binaries
        cls.stop_llama_server()

        base_dir = cls.get_llama_base_dir()
        bin_dir = cls.get_llama_bin_dir()
        os.makedirs(bin_dir, exist_ok=True)
        archive_path = os.path.join(base_dir, filename)
        if not _is_path_within(base_dir, archive_path):
            err = "Blocked unsafe engine archive path."
            cls._update_dl_state(active=False, status="ERROR", error=err, status_text=err)
            return {"status": "ERROR", "message": err}

        ok, msg = cls._download_file_resumable(
            url=url,
            dest_path=archive_path,
            expected_size=size,
            expected_sha256=expected_sha256,
            phase_label=f"Downloading llama.cpp {tag}",
            model_id="llama.cpp",
            grand_total=size,
        )
        if not ok:
            cls._update_dl_state(active=False, status="ERROR", error=msg, status_text=msg)
            return {"status": "ERROR", "message": msg}

        cls._update_dl_state(
            status="VERIFYING",
            phase_label="Extracting llama-server & shared libraries...",
            status_text="Extracting llama.cpp archive...",
            percent=96.0,
        )

        # Extract into a staging directory, then copy llama-server + shared libs atomically
        staging_dir = tempfile.mkdtemp(prefix="llama_extract_", dir=base_dir)
        try:
            extracted_bytes = 0
            if archive_path.lower().endswith(".zip"):
                with zipfile.ZipFile(archive_path, "r") as zf:
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        norm_parts = info.filename.replace("\\", "/").split("/")
                        if info.filename.startswith("/") or ".." in norm_parts:
                            continue
                        base_name = os.path.basename(info.filename.replace("\\", "/"))
                        ok_b, base_name = _validate_safe_filename(base_name)
                        if not ok_b:
                            continue
                        low_b = base_name.lower()
                        is_needed = low_b == "llama-server.exe" or low_b.endswith(".dll")
                        if not is_needed:
                            continue
                        target_staging = os.path.join(staging_dir, base_name)
                        if os.path.lexists(target_staging):
                            os.unlink(target_staging)
                        with zf.open(info, "r") as src_f, open(target_staging, "wb") as dst_f:
                            extracted_bytes += _copy_bounded(
                                src_f, dst_f, _MAX_ARCHIVE_EXTRACT_BYTES - extracted_bytes
                            )
            else:
                with tarfile.open(archive_path, "r:gz") as tf:
                    for member in tf.getmembers():
                        if member.name.startswith("/") or ".." in member.name.split("/"):
                            continue
                        base_name = os.path.basename(member.name)
                        ok_b, base_name = _validate_safe_filename(base_name)
                        if not ok_b:
                            continue
                        is_needed = (
                            base_name == "llama-server"
                            or base_name.startswith("libggml")
                            or base_name.startswith("libllama")
                            or base_name.startswith("libmtmd")
                            or base_name.endswith(".so")
                            or ".so." in base_name
                        )
                        if not is_needed:
                            continue
                        target_staging = os.path.join(staging_dir, base_name)
                        if member.issym():
                            link_base = os.path.basename(member.linkname or "")
                            ok_lb, link_base = _validate_safe_filename(link_base)
                            if not ok_lb:
                                continue
                            if os.path.lexists(target_staging):
                                os.unlink(target_staging)
                            os.symlink(link_base, target_staging)
                        elif member.isfile():
                            src_f = tf.extractfile(member)
                            if src_f is not None:
                                if os.path.lexists(target_staging):
                                    os.unlink(target_staging)
                                with open(target_staging, "wb") as dst_f:
                                    extracted_bytes += _copy_bounded(
                                        src_f, dst_f, _MAX_ARCHIVE_EXTRACT_BYTES - extracted_bytes
                                    )
                                if base_name == "llama-server":
                                    os.chmod(target_staging, 0o700)

            staged_server = os.path.join(staging_dir, bin_name)
            if not os.path.isfile(staged_server):
                raise RuntimeError(f"{bin_name} binary was not found inside the downloaded archive.")

            # Clean old bin_dir contents and move staged files in (with Windows brief lock retry)
            retries = 5 if os.name == "nt" else 1
            for fn in os.listdir(bin_dir):
                old_p = os.path.join(bin_dir, fn)
                if not (os.path.islink(old_p) or os.path.isfile(old_p)):
                    continue
                for attempt in range(retries):
                    try:
                        os.unlink(old_p)
                        break
                    except OSError:
                        if attempt + 1 < retries:
                            time.sleep(0.15)

            for fn in os.listdir(staging_dir):
                src_p = os.path.join(staging_dir, fn)
                dst_p = os.path.join(bin_dir, fn)
                for attempt in range(retries):
                    try:
                        os.replace(src_p, dst_p)
                        break
                    except PermissionError:
                        if attempt + 1 < retries:
                            time.sleep(0.2)
                        else:
                            raise

            meta = {
                "tag": tag,
                "variant": variant_key,
                "filename": filename,
                "binary_path": managed_bin,
                "managed": True,
                "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            with open(os.path.join(base_dir, "engine_meta.json"), "w", encoding="utf-8") as mf:
                json.dump(meta, mf, indent=2)

            cls._invalidate_caches()
            if not part_of_model_download:
                cls._update_dl_state(
                    active=False,
                    status="COMPLETED",
                    percent=100.0,
                    phase_label=f"llama.cpp {tag} Ready",
                    status_text=f"Installed llama.cpp {tag} ({variant_key})",
                    error="",
                )
            return {
                "status": "INSTALLED",
                "message": f"Installed llama.cpp {tag} ({variant_key}).",
                "binary_path": managed_bin,
                "tag": tag,
                "variant": variant_key,
            }
        except Exception as e:
            err = f"Failed to extract llama.cpp: {e}"
            cls._update_dl_state(active=False, status="ERROR", error=err, status_text=err)
            return {"status": "ERROR", "message": err}
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)
            try:
                if os.path.isfile(archive_path):
                    os.remove(archive_path)
            except OSError:
                pass

    @classmethod
    def download_or_update_model(cls, model_id: str) -> Dict[str, Any]:
        """
        Download (or update) a Gemma GGUF model + optional mmproj vision projector
        from the versioned catalog with resumable downloads and SHA-256 verification.
        """
        cat = cls.get_catalog_entry(model_id)
        if not cat:
            return {"status": "ERROR", "message": f"Unknown model '{model_id}'. Select a supported Google Gemma model."}

        with cls._download_lock:
            if cls._download_state.get("active"):
                return {"status": "BUSY", "message": "Another download is already in progress."}
            cls._download_state.update({
                "active": True,
                "is_engine": False,
                "status": "PULLING_MODEL",
                "model": cat["id"],
                "phase_label": f"Preparing {cat['id']}...",
                "status_text": f"Starting download for {cat['name']}...",
                "completed_bytes": 0,
                "total_bytes": int(cat.get("gguf_size") or 0) + int(cat.get("mmproj_size") or 0),
                "percent": 0.0,
                "speed_mbps": 0.0,
                "eta_sec": 0,
                "error": "",
                "cancel_requested": False,
            })

        def _worker() -> None:
            try:
                # Ensure llama-server engine is installed first (without emitting premature COMPLETED)
                if not cls.find_llama_server_binary():
                    eng_res = cls.install_or_update_llama_engine(part_of_model_download=True)
                    if eng_res.get("status") not in ("INSTALLED", "ALREADY_INSTALLED"):
                        return
                    cls._update_dl_state(
                        active=True,
                        is_engine=False,
                        status="PULLING_MODEL",
                        model=cat["id"],
                        phase_label=f"Preparing {cat['id']}...",
                        status_text=f"Starting download for {cat['name']}...",
                        completed_bytes=0,
                        total_bytes=int(cat.get("gguf_size") or 0) + int(cat.get("mmproj_size") or 0),
                        percent=0.0,
                        speed_mbps=0.0,
                        eta_sec=0,
                        error="",
                    )

                model_dir = cls.get_model_dir(cat["id"])
                os.makedirs(model_dir, exist_ok=True)

                gguf_size = int(cat.get("gguf_size") or 0)
                mmproj_size = int(cat.get("mmproj_size") or 0)
                grand_total = gguf_size + mmproj_size

                ok_gf, safe_gguf = _validate_safe_filename(str(cat.get("gguf_file") or ""))
                if not ok_gf:
                    cls._update_dl_state(active=False, status="ERROR", error=safe_gguf, status_text=safe_gguf)
                    return
                gguf_dest = os.path.join(model_dir, safe_gguf)
                if not _is_path_within(model_dir, gguf_dest):
                    err = "Blocked unsafe GGUF destination path."
                    cls._update_dl_state(active=False, status="ERROR", error=err, status_text=err)
                    return
                need_gguf = True
                if os.path.isfile(gguf_dest) and cat.get("gguf_sha256"):
                    meta_path = os.path.join(model_dir, "model_meta.json")
                    if os.path.isfile(meta_path):
                        try:
                            with open(meta_path, "r", encoding="utf-8") as mf:
                                cur_meta = json.load(mf)
                            if cur_meta.get("gguf_sha256") == cat["gguf_sha256"]:
                                need_gguf = False
                        except Exception:
                            pass

                if need_gguf:
                    ok, msg = cls._download_file_resumable(
                        url=cat["gguf_url"],
                        dest_path=gguf_dest,
                        expected_size=gguf_size,
                        expected_sha256=cat.get("gguf_sha256"),
                        phase_label=f"Downloading {cat['id']} weights",
                        model_id=cat["id"],
                        base_completed=0,
                        grand_total=grand_total,
                    )
                    if not ok:
                        status_code = "CANCELLED" if "cancelled" in msg.lower() else "ERROR"
                        cls._update_dl_state(active=False, status=status_code, error=msg, status_text=msg)
                        return

                # Download vision projector if model supports vision
                safe_mm: Optional[str] = None
                if cat.get("mmproj_url") and cat.get("mmproj_file"):
                    ok_mf, safe_mm = _validate_safe_filename(str(cat.get("mmproj_file") or ""))
                    if not ok_mf:
                        cls._update_dl_state(active=False, status="ERROR", error=safe_mm, status_text=safe_mm)
                        return
                    mm_dest = os.path.join(model_dir, safe_mm)
                    if not _is_path_within(model_dir, mm_dest):
                        err = "Blocked unsafe mmproj destination path."
                        cls._update_dl_state(active=False, status="ERROR", error=err, status_text=err)
                        return
                    ok_mm, msg_mm = cls._download_file_resumable(
                        url=cat["mmproj_url"],
                        dest_path=mm_dest,
                        expected_size=mmproj_size,
                        expected_sha256=cat.get("mmproj_sha256"),
                        phase_label=f"Downloading {cat['id']} vision projector",
                        model_id=cat["id"],
                        base_completed=gguf_size,
                        grand_total=grand_total,
                    )
                    if not ok_mm:
                        status_code = "CANCELLED" if "cancelled" in msg_mm.lower() else "ERROR"
                        cls._update_dl_state(active=False, status=status_code, error=msg_mm, status_text=msg_mm)
                        return

                # Clean up any stale/old GGUF files in this model's folder (e.g. after model update)
                keep_files = {safe_gguf, "model_meta.json"}
                if safe_mm:
                    keep_files.add(safe_mm)
                for fn in os.listdir(model_dir):
                    if fn not in keep_files and (fn.endswith(".gguf") or fn.endswith(".part")):
                        try:
                            os.remove(os.path.join(model_dir, fn))
                        except OSError:
                            pass

                meta = {
                    "id": cat["id"],
                    "repo": cat.get("repo"),
                    "gguf_file": safe_gguf,
                    "gguf_sha256": cat.get("gguf_sha256"),
                    "mmproj_file": safe_mm,
                    "mmproj_sha256": cat.get("mmproj_sha256"),
                    "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }
                with open(os.path.join(model_dir, "model_meta.json"), "w", encoding="utf-8") as mf:
                    json.dump(meta, mf, indent=2)

                cls._invalidate_caches()
                cls._update_dl_state(
                    active=False,
                    is_engine=False,
                    status="COMPLETED",
                    percent=100.0,
                    completed_bytes=grand_total,
                    total_bytes=grand_total,
                    phase_label=f"{cat['id']} Ready (SHA-256 Verified)",
                    status_text=f"Downloaded and verified {cat['name']}.",
                    error="",
                )
            except Exception as e:
                cls._update_dl_state(
                    active=False,
                    status="ERROR",
                    error=str(e),
                    status_text=f"Download failed: {e}",
                )

        t = threading.Thread(target=_worker, name=f"spectra-dl-{_safe_model_dirname(cat['id'])}", daemon=True)
        t.start()
        return {
            "status": "STARTED",
            "message": f"Downloading {cat['name']}...",
            "model": cat["id"],
        }

    @classmethod
    def delete_model(cls, model_id: str) -> Dict[str, Any]:
        """Delete an installed or deprecated GGUF model directory/file from ~/.local/share/spectra/models/."""
        target = (model_id or "").strip()
        if not target:
            return {"status": "ERROR", "message": "Model ID is required."}

        # Unload if currently loaded
        if getattr(cls, "_active_llama_model", "") == target:
            cls.stop_llama_server()

        models_dir = cls.get_models_dir()
        candidates = [
            cls.get_model_dir(target),
            os.path.join(models_dir, target),
        ]
        removed = False
        for path in candidates:
            real_base = os.path.realpath(models_dir)
            real_target = os.path.realpath(path)
            if not real_target.startswith(real_base + os.sep):
                continue
            if os.path.isdir(real_target):
                shutil.rmtree(real_target, ignore_errors=True)
                removed = True
                break
            if os.path.isfile(real_target):
                os.remove(real_target)
                removed = True
                break

        if removed:
            cls._invalidate_caches()
            return {"status": "DELETED", "message": f"Removed model '{target}' from disk."}
        return {"status": "NOT_FOUND", "message": f"Model '{target}' was not found on disk."}
