#!/usr/bin/env python3
"""SPECTRA direct llama.cpp (llama-server) runtime, GGUF model manager & auto-updater (Linux)."""

import atexit
import base64
import glob
import hashlib
import hmac
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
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


LLAMA_SERVER_HOST = "127.0.0.1"
LLAMA_SERVER_PORT = 11435
LLAMA_SERVER_BASE_URL = f"http://{LLAMA_SERVER_HOST}:{LLAMA_SERVER_PORT}"
MANIFEST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai_manifest.json")

_manifest_cache_lock = threading.Lock()
_llama_lifecycle_lock = threading.Lock()
_hw_static_lock = threading.Lock()
_models_cache_lock = threading.Lock()
_sys_status_lock = threading.Lock()

_bundled_manifest_cache: Optional[Dict[str, Any]] = None
_bundled_manifest_mtime: float = -1.0
_remote_manifest_cache: Optional[Dict[str, Any]] = None
_remote_manifest_fetched_at: float = 0.0
_update_status_cache: Optional[Dict[str, Any]] = None
_hw_static_cache: Optional[Dict[str, Any]] = None
_hw_static_cached_at: float = 0.0
_models_cache: Optional[Tuple[List[Dict[str, Any]], List[str]]] = None
_models_cached_at: float = 0.0
_models_cache_dir: str = ""
_sys_status_cache: Optional[Dict[str, Any]] = None
_sys_status_cached_at: float = 0.0
_neg_health_cached_at: float = 0.0


def _invalidate_ai_caches() -> None:
    """Invalidate short-lived model/status/health caches after state transitions."""
    global _models_cache, _models_cached_at, _sys_status_cache, _sys_status_cached_at
    global _update_status_cache, _neg_health_cached_at
    with _models_cache_lock:
        _models_cache = None
        _models_cached_at = 0.0
    with _sys_status_lock:
        _sys_status_cache = None
        _sys_status_cached_at = 0.0
    _update_status_cache = None
    _neg_health_cached_at = 0.0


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


class HmiLlamaMixin:
    """Host CPU/RAM/GPU/Vulkan diagnostics and direct llama.cpp (llama-server) lifecycle + GGUF auto-updater."""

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
    def detect_vulkan_available(cls) -> bool:
        """Detect whether Vulkan runtime + GPU device are present (Linux or Windows)."""
        if os.name == "nt":
            sys_root = os.environ.get("SystemRoot") or r"C:\Windows"
            if os.path.isfile(os.path.join(sys_root, "System32", "vulkan-1.dll")):
                return True
            try:
                import ctypes
                # LOAD_LIBRARY_SEARCH_SYSTEM32 (0x0800) prevents CWD/PATH DLL planting
                ctypes.WinDLL("vulkan-1.dll", winmode=0x00000800)
                return True
            except Exception:
                return False
        lib_candidates = [
            "/usr/lib/libvulkan.so.1",
            "/usr/lib64/libvulkan.so.1",
            "/usr/lib/x86_64-linux-gnu/libvulkan.so.1",
            "/usr/lib/aarch64-linux-gnu/libvulkan.so.1",
        ]
        has_lib = any(os.path.exists(p) for p in lib_candidates)
        has_drm = bool(glob.glob("/dev/dri/renderD*"))
        if has_lib and has_drm:
            return True
        if shutil.which("vulkaninfo"):
            try:
                p = subprocess.run(["vulkaninfo", "--summary"], capture_output=True, text=True, timeout=2.0)
                if p.returncode == 0 and "deviceName" in (p.stdout or ""):
                    return True
            except Exception:
                pass
        return False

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
    def probe_host_hardware(
        cls,
        override_ram_mb: Optional[int] = None,
        override_avx2: Optional[bool] = None,
        override_gpu: Optional[Dict[str, Any]] = None,
        override_installed_models: Optional[List[str]] = None,
        installed_detailed_in: Optional[List[Dict[str, Any]]] = None,
        deprecated_installed_in: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        Dynamically probe host hardware (CPU, RAM, GPU, Vulkan, SIMD, Disk) and compute
        the optimal offline Google Gemma 4 / Gemma 3 GGUF recommendation.
        """
        # 1-3. Static CPU / GPU / Vulkan Info (thread-safe cache, 600s TTL when no overrides are supplied)
        global _hw_static_cache, _hw_static_cached_at
        use_static_cache = (
            override_ram_mb is None
            and override_avx2 is None
            and override_gpu is None
        )
        now_ts = time.time()
        cached_static: Optional[Dict[str, Any]] = None
        if use_static_cache:
            with _hw_static_lock:
                if _hw_static_cache is not None and (now_ts - _hw_static_cached_at) < 600.0:
                    cached_static = dict(_hw_static_cache)

        if cached_static is not None:
            cpu_model = cached_static["cpu_model"]
            simd_flags = list(cached_static["simd_flags"])
            arch = cached_static["arch"]
            logical_cores = cached_static["logical_cores"]
            physical_cores = cached_static["physical_cores"]
            recommended_threads = cached_static["recommended_threads"]
            has_avx2 = cached_static["has_avx2"]
            has_discrete_gpu = cached_static["has_discrete_gpu"]
            gpu_vendor = cached_static["gpu_vendor"]
            gpu_name = cached_static["gpu_name"]
            vram_total_mb = cached_static["vram_total_mb"]
            vram_free_mb = cached_static["vram_free_mb"]
            vulkan_available = cached_static["vulkan_available"]
        else:
            # 1. CPU Info
            cpu_model = "Generic CPU"
            simd_flags: List[str] = []
            try:
                if os.path.exists("/proc/cpuinfo"):
                    with open("/proc/cpuinfo", "r", encoding="utf-8", errors="ignore") as f:
                        for line in f:
                            if any(line.startswith(k) for k in ["model name", "Hardware", "Processor"]):
                                cpu_model = line.split(":", 1)[1].strip()
                                break
                        f.seek(0)
                        for line in f:
                            if line.startswith("flags") or line.startswith("Features"):
                                raw_flags = line.split(":", 1)[1].strip().split()
                                wanted = {"avx512f", "avx2", "fma", "avx", "sse4_2", "neon", "asimd"}
                                simd_flags = [fl for fl in raw_flags if fl in wanted]
                                break
            except Exception:
                pass

            if cpu_model == "Generic CPU":
                cpu_model = platform.processor() or platform.machine() or "Generic CPU"

            if os.name == "nt" and not simd_flags:
                try:
                    import ctypes
                    # PF_AVX2_INSTRUCTIONS_AVAILABLE = 40, PF_AVX_INSTRUCTIONS_AVAILABLE = 39
                    if ctypes.windll.kernel32.IsProcessorFeaturePresent(40):
                        simd_flags.append("avx2")
                    elif ctypes.windll.kernel32.IsProcessorFeaturePresent(39):
                        simd_flags.append("avx")
                except Exception:
                    pass

            arch = platform.machine().lower()
            logical_cores = os.cpu_count() or 2
            physical_cores = max(1, logical_cores // 2) if logical_cores >= 4 else logical_cores
            recommended_threads = max(2, min(8, physical_cores))

            has_avx2 = (
                override_avx2
                if override_avx2 is not None
                else ("avx2" in simd_flags or "avx512f" in simd_flags or "neon" in simd_flags or "asimd" in simd_flags)
            )

            # 3. GPU / Vulkan Info
            has_discrete_gpu = False
            gpu_vendor = "none"
            gpu_name = "Integrated / CPU"
            vram_total_mb = 0
            vram_free_mb = 0

            win_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
            nvsmi = shutil.which("nvidia-smi")
            if nvsmi:
                try:
                    run_kw: Dict[str, Any] = {"capture_output": True, "text": True, "timeout": 1.5}
                    if os.name == "nt":
                        run_kw["creationflags"] = win_no_window
                    p = subprocess.run(
                        [nvsmi, "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"],
                        **run_kw,
                    )
                    if p.returncode == 0 and p.stdout.strip():
                        parts = p.stdout.strip().splitlines()[0].split(",")
                        if len(parts) >= 3:
                            gpu_vendor = "nvidia"
                            gpu_name = parts[0].strip()
                            vram_total_mb = int(parts[1].strip())
                            vram_free_mb = int(parts[2].strip())
                            has_discrete_gpu = True
                except Exception:
                    pass

            if not has_discrete_gpu and os.name == "nt":
                # Windows fallback for AMD Radeon RX / Intel Arc / non-NVIDIA GPUs
                try:
                    ps = shutil.which("powershell") or shutil.which("pwsh")
                    if ps:
                        p = subprocess.run(
                            [
                                ps, "-NoProfile", "-NonInteractive", "-Command",
                                "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM | ConvertTo-Json -Compress",
                            ],
                            capture_output=True, text=True, timeout=2.5,
                            creationflags=win_no_window,
                        )
                        if p.returncode == 0 and p.stdout.strip():
                            raw_gpus = json.loads(p.stdout.strip())
                            if isinstance(raw_gpus, dict):
                                raw_gpus = [raw_gpus]
                            for g in (raw_gpus or []):
                                gname = str(g.get("Name") or "").strip()
                                low_g = gname.lower()
                                adapter_ram = int(g.get("AdapterRAM") or 0) // (1024 * 1024)
                                if gname and gpu_name == "Integrated / CPU":
                                    gpu_name = gname
                                if any(d in low_g for d in ("nvidia", "geforce", "quadro", "rtx", "radeon rx", "radeon pro", "arc a", "arc b")):
                                    has_discrete_gpu = True
                                    gpu_name = gname
                                    gpu_vendor = "nvidia" if ("nvidia" in low_g or "geforce" in low_g) else ("intel" if "arc" in low_g else "amd")
                                    if adapter_ram > 0:
                                        vram_total_mb = max(vram_total_mb, adapter_ram)
                                        vram_free_mb = max(vram_free_mb, adapter_ram // 2)
                                    break
                except Exception:
                    pass

            if not has_discrete_gpu:
                for p in glob.glob("/sys/class/drm/card*/device/mem_info_vram_total"):
                    try:
                        with open(p, "r", encoding="utf-8") as vf:
                            v = int(vf.read().strip()) // (1024 * 1024)
                        if v >= 2048:
                            gpu_vendor = "amd"
                            vram_total_mb = v
                            has_discrete_gpu = True
                            break
                    except Exception:
                        pass

            if not has_discrete_gpu and shutil.which("lspci"):
                try:
                    p = subprocess.run(["lspci"], capture_output=True, text=True, timeout=1.5)
                    if p.returncode == 0:
                        for line in p.stdout.splitlines():
                            lower = line.lower()
                            if any(t in lower for t in ["vga compatible controller", "3d controller", "display controller"]):
                                clean_name = line.split(":", 2)[-1].strip() if line.count(":") >= 2 else line
                                gpu_name = clean_name
                                if any(d in lower for d in ["nvidia", "geforce", "quadro", "rtx", "radeon rx", "radeon pro", "arc a", "arc b"]):
                                    has_discrete_gpu = True
                                    gpu_vendor = "nvidia" if ("nvidia" in lower or "geforce" in lower) else ("intel" if "arc" in lower else "amd")
                                break
                except Exception:
                    pass

            if override_gpu is not None:
                has_discrete_gpu = override_gpu.get("has_discrete_gpu", False)
                vram_total_mb = override_gpu.get("vram_total_mb", 0)
                vram_free_mb = override_gpu.get("vram_free_mb", vram_total_mb // 2)
                gpu_name = override_gpu.get("gpu_name", gpu_name)
                gpu_vendor = override_gpu.get("gpu_vendor", gpu_vendor)

            vulkan_available = cls.detect_vulkan_available()

            if use_static_cache:
                with _hw_static_lock:
                    _hw_static_cache = {
                        "cpu_model": cpu_model,
                        "simd_flags": list(simd_flags),
                        "arch": arch,
                        "logical_cores": logical_cores,
                        "physical_cores": physical_cores,
                        "recommended_threads": recommended_threads,
                        "has_avx2": has_avx2,
                        "has_discrete_gpu": has_discrete_gpu,
                        "gpu_vendor": gpu_vendor,
                        "gpu_name": gpu_name,
                        "vram_total_mb": vram_total_mb,
                        "vram_free_mb": vram_free_mb,
                        "vulkan_available": vulkan_available,
                    }
                    _hw_static_cached_at = now_ts

        # 2. RAM Info
        ram_total_mb = 4096
        ram_available_mb = 2048
        try:
            if os.name == "nt":
                import ctypes

                class _MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]

                stat_ex = _MEMORYSTATUSEX()
                stat_ex.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat_ex)):
                    ram_total_mb = int(stat_ex.ullTotalPhys // (1024 * 1024))
                    ram_available_mb = int(stat_ex.ullAvailPhys // (1024 * 1024))
            elif os.path.exists("/proc/meminfo"):
                with open("/proc/meminfo", "r", encoding="utf-8") as f:
                    for line in f:
                        if line.startswith("MemTotal:"):
                            ram_total_mb = int(line.split()[1]) // 1024
                        elif line.startswith("MemAvailable:"):
                            ram_available_mb = int(line.split()[1]) // 1024
        except Exception:
            pass

        if override_ram_mb is not None:
            ram_total_mb = override_ram_mb
            ram_available_mb = int(override_ram_mb * 0.72)

        # 4. Disk Free Space
        try:
            disk_free_gb = round(shutil.disk_usage(os.path.expanduser("~")).free / (1024 ** 3), 1)
        except Exception:
            disk_free_gb = 10.0

        # 5. Hardware Tier & Adaptive Google Gemma 4 / Gemma 3 Recommendation
        if (has_discrete_gpu and vram_total_mb >= 20000) or ram_available_mb >= 30000:
            hw_tier = "STUDIO_WORKSTATION"
            recommended_model = "gemma4:26b"
            tier_desc = "High-Capacity GPU / 32GB+ Workstation (Gemma 4 26B MoE / 31B Dense Vision + Text)"
        elif (has_discrete_gpu and vram_total_mb >= 10000) or ram_available_mb >= 16000:
            hw_tier = "HIGH_END_GPU"
            recommended_model = "gemma4:e4b"
            tier_desc = "Discrete GPU / 16GB+ Workstation (Gemma 4 E4B Multimodal Vision + Text)"
        elif (has_discrete_gpu and vram_total_mb >= 6000) or (has_avx2 and ram_available_mb >= 8000):
            hw_tier = "WORKSTATION_MID"
            recommended_model = "gemma4:e2b"
            tier_desc = "Modern Laptop / Workshop PC (Gemma 4 E2B Edge Vision + Text, 128K Context)"
        elif (has_discrete_gpu and vram_total_mb >= 4000) or (has_avx2 and ram_available_mb >= 4500):
            hw_tier = "BALANCED_CPU"
            recommended_model = "gemma3:4b"
            tier_desc = "Balanced 8GB Laptop (Gemma 3 4B Multimodal Vision + Text)"
        else:
            hw_tier = "ULTRA_LIGHT_CPU"
            recommended_model = "gemma3:1b"
            tier_desc = "Ultra-Light CPU Inference (Google Gemma 3 1B for Low-RAM / Legacy CPUs)"

        # Installed models (reuse caller-provided scan when available to avoid double disk I/O)
        if installed_detailed_in is not None:
            installed_detailed = list(installed_detailed_in)
            deprecated_installed = list(deprecated_installed_in or [])
        else:
            installed_detailed, deprecated_installed = cls.list_installed_models_detailed()
        installed_by_id = {m["id"]: m for m in installed_detailed}
        if override_installed_models is not None:
            installed_models = list(override_installed_models)
            deprecated_installed = [
                m for m in installed_models
                if not any(m.lower().startswith(p) for p in ("gemma3", "gemma4"))
            ]
        else:
            installed_models = [m["id"] for m in installed_detailed]

        manifest = cls.load_ai_manifest(prefer_remote=True)
        catalog_defs = manifest.get("models") or []
        catalog: List[Dict[str, Any]] = []
        for c in catalog_defs:
            mid = str(c["id"])
            is_installed = any(m == mid or m.startswith(mid + ":") for m in installed_models)
            inst_meta = installed_by_id.get(mid) or {}
            min_ram = int(c.get("min_ram_mb", 0) or 0)
            fits_ram = ram_available_mb >= min_ram or (ram_total_mb >= min_ram * 1.15)
            fits_vram = has_discrete_gpu and (vram_total_mb >= min_ram)
            if mid == recommended_model:
                compat = "RECOMMENDED"
            elif fits_vram or ram_available_mb >= min_ram:
                compat = "COMPATIBLE"
            elif fits_ram:
                compat = "TIGHT_RAM"
            else:
                compat = "INSUFFICIENT_RAM"
            catalog.append({
                "id": mid,
                "name": c.get("name", mid),
                "family": c.get("family", "gemma4"),
                "disk_mb": c.get("disk_mb", 0),
                "min_ram_mb": min_ram,
                "languages": c.get("languages", "140+ Multilingual"),
                "speed_cpu": c.get("speed_cpu", ""),
                "supports_vision": bool(c.get("supports_vision", False)),
                "description": c.get("description", ""),
                "is_recommended": (mid == recommended_model),
                "is_installed": is_installed,
                "update_available": bool(inst_meta.get("update_available", False)),
                "fits_ram": fits_ram,
                "fits_vram": fits_vram,
                "compatibility": compat,
            })

        default_selected_model = recommended_model
        if not any(m["is_installed"] and m["id"] == recommended_model for m in catalog):
            installed_cat = [m["id"] for m in catalog if m["is_installed"]]
            if installed_cat:
                default_selected_model = installed_cat[-1]
            elif installed_models:
                default_selected_model = installed_models[0]

        auto_unload_rec = bool(ram_available_mb < 8192 or not has_discrete_gpu)

        return {
            "cpu": {
                "model": cpu_model,
                "arch": arch,
                "logical_cores": logical_cores,
                "physical_cores": physical_cores,
                "simd_flags": simd_flags,
                "has_avx2": has_avx2,
            },
            "memory": {
                "ram_total_mb": ram_total_mb,
                "ram_available_mb": ram_available_mb,
            },
            "gpu": {
                "has_discrete_gpu": has_discrete_gpu,
                "vendor": gpu_vendor,
                "name": gpu_name,
                "vram_total_mb": vram_total_mb,
                "vram_free_mb": vram_free_mb,
                "vulkan_available": vulkan_available,
            },
            "disk": {
                "disk_free_gb": disk_free_gb,
            },
            "tier": hw_tier,
            "hw_tier": hw_tier,
            "tier_description": tier_desc,
            "recommended_threads": recommended_threads,
            "recommended_model": recommended_model,
            "default_selected_model": default_selected_model,
            "auto_unload_recommended": auto_unload_rec,
            "vulkan_available": vulkan_available,
            "model_catalog": catalog,
            "deprecated_installed_models": deprecated_installed,
        }

    @classmethod
    def get_llama_api_key(cls) -> str:
        """Return (creating if absent) a per-user 0600 API key for loopback llama-server auth."""
        cached = getattr(cls, "_llama_api_key", None)
        if isinstance(cached, str) and len(cached) >= 32:
            return cached
        key_path = os.path.join(cls.get_llama_base_dir(), ".api_key")
        try:
            if os.path.isfile(key_path) and not os.path.islink(key_path):
                with open(key_path, "r", encoding="utf-8") as kf:
                    val = kf.read().strip()
                if len(val) >= 32 and re.fullmatch(r"[0-9a-fA-F]+", val):
                    cls._llama_api_key = val
                    return val
        except OSError:
            pass
        val = secrets.token_hex(24)
        try:
            os.makedirs(os.path.dirname(key_path), exist_ok=True)
            if os.name != "nt":
                fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as kf:
                    kf.write(val)
            else:
                with open(key_path, "w", encoding="utf-8") as kf:
                    kf.write(val)
        except OSError:
            pass
        cls._llama_api_key = val
        return val

    @classmethod
    def get_llama_auth_headers(cls) -> Dict[str, str]:
        """Return Authorization header for loopback llama-server requests."""
        key = cls.get_llama_api_key()
        return {"Authorization": f"Bearer {key}"} if key else {}

    @classmethod
    def _probe_llama_health(cls, timeout: float = 0.35) -> Tuple[bool, str]:
        """Lightweight loopback GET /health probe (zero disk I/O)."""
        try:
            headers = {"User-Agent": "SPECTRA-Llama-Client"}
            headers.update(cls.get_llama_auth_headers())
            req = urllib.request.Request(
                f"{LLAMA_SERVER_BASE_URL}/health",
                headers=headers,
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read(65536).decode("utf-8"))
                st = str(data.get("status") or "").lower()
                if resp.status == 200 and st == "ok":
                    return True, "ok"
                return False, st or "loading"
        except urllib.error.HTTPError as he:
            if he.code == 503:
                return False, "loading"
            return False, "offline"
        except Exception:
            return False, "offline"

    @classmethod
    def _probe_llama_loaded_model(cls, timeout: float = 0.5) -> str:
        """Query /v1/models on the live loopback llama-server to verify which model is loaded."""
        try:
            headers = {"User-Agent": "SPECTRA-Llama-Client"}
            headers.update(cls.get_llama_auth_headers())
            req = urllib.request.Request(
                f"{LLAMA_SERVER_BASE_URL}/v1/models",
                headers=headers,
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read(131072).decode("utf-8"))
                items = data.get("data") or data.get("models") or []
                if isinstance(items, list) and items:
                    first = items[0]
                    if isinstance(first, dict):
                        return str(first.get("id") or first.get("name") or first.get("model") or "")
        except Exception:
            pass
        return ""

    @classmethod
    def check_local_llama(cls, timeout: float = 0.35) -> Dict[str, Any]:
        """Check whether the managed direct llama-server is running on 127.0.0.1:11435."""
        global _neg_health_cached_at
        installed_detailed, deprecated_installed = cls.list_installed_models_detailed()
        installed_ids = [m["id"] for m in installed_detailed]
        bin_path = cls.find_llama_server_binary()
        engine_meta = cls.get_installed_engine_meta()

        proc = getattr(cls, "_llama_process", None)
        starting_flag = bool(getattr(cls, "_llama_starting", False))
        now_ts = time.time()
        if proc is None and not starting_flag and (now_ts - _neg_health_cached_at) < 2.0:
            available, server_status = False, "offline"
        else:
            available, server_status = cls._probe_llama_health(timeout=min(float(timeout), 0.5))
            if not available and proc is None and not starting_flag:
                _neg_health_cached_at = now_ts
            elif available:
                _neg_health_cached_at = 0.0

        loaded_model = getattr(cls, "_active_llama_model", "") if available else ""
        loaded_models = [loaded_model] if loaded_model else []
        starting = starting_flag and not available
        if starting and server_status == "offline":
            server_status = "loading"

        return {
            "available": available,
            "starting": starting,
            "start_error": str(getattr(cls, "_llama_start_error", "") or ""),
            "server_status": server_status,
            "backend": "llama.cpp",
            "host": LLAMA_SERVER_HOST,
            "port": LLAMA_SERVER_PORT,
            "endpoint": LLAMA_SERVER_BASE_URL,
            "binary_installed": bool(bin_path),
            "binary_path": bin_path,
            "engine_tag": engine_meta.get("tag"),
            "engine_variant": engine_meta.get("variant"),
            "models": installed_ids,
            "models_detailed": installed_detailed,
            "deprecated_installed": deprecated_installed,
            "loaded_model": loaded_model,
            "loaded_models": loaded_models,
        }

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
                    "cancel_requested": False,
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

            _invalidate_ai_caches()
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

                _invalidate_ai_caches()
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
            _invalidate_ai_caches()
            return {"status": "DELETED", "message": f"Removed model '{target}' from disk."}
        return {"status": "NOT_FOUND", "message": f"Model '{target}' was not found on disk."}

    @classmethod
    def _kill_orphaned_llama_server(cls) -> None:
        """Best-effort cleanup of an orphaned llama-server process listening on LLAMA_SERVER_PORT."""
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/IM", "llama-server.exe"],
                    capture_output=True,
                    timeout=3.0,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                )
            else:
                # Only terminate llama-server processes started with our port
                pkill = shutil.which("pkill")
                if pkill:
                    subprocess.run(
                        [pkill, "-f", f"llama-server.*--port {LLAMA_SERVER_PORT}"],
                        capture_output=True,
                        timeout=3.0,
                    )
        except Exception:
            pass

    @classmethod
    def stop_llama_server(cls) -> Dict[str, Any]:
        """Terminate the managed llama-server subprocess so 0 MB RAM/VRAM is consumed."""
        cls._llama_starting = False
        cls._llama_start_error = ""
        proc = getattr(cls, "_llama_process", None)
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=4.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2.0)
            except Exception:
                pass
            cls._llama_process = None
        else:
            # If an orphaned llama-server is still live on port 11435, clean it up so Turn AI Off & updates work
            live, _ = cls._probe_llama_health(timeout=0.35)
            if live:
                cls._kill_orphaned_llama_server()
                time.sleep(0.25)
        log_fh = getattr(cls, "_llama_log_fh", None)
        if log_fh is not None:
            try:
                log_fh.close()
            except Exception:
                pass
            cls._llama_log_fh = None
        cls._active_llama_model = ""
        cls._active_llama_ctx = 0
        _invalidate_ai_caches()
        return {"status": "STOPPED", "message": "llama-server stopped and memory released."}

    @classmethod
    def ensure_model_loaded(
        cls,
        model_id: str,
        ctx_size: int = 4096,
        threads: Optional[int] = None,
        timeout: float = 60.0,
    ) -> Tuple[bool, str]:
        """
        Ensure llama-server is running on 127.0.0.1:11435 with `model_id` loaded.
        Uses Flash Attention + q8_0 KV-cache quantization, single slot (-np 1), --no-warmup,
        and automatic Vulkan->CPU fallback.
        """
        with _llama_lifecycle_lock:
            installed_detailed, _ = cls.list_installed_models_detailed()
            model_info = next((m for m in installed_detailed if m["id"] == model_id), None)
            if not model_info:
                cls._llama_starting = False
                return False, f"Model '{model_id}' is not downloaded yet. Open Settings -> Local AI & Models to download it."

            bin_path = cls.find_llama_server_binary()
            if not bin_path:
                cls._llama_starting = False
                return False, "llama-server binary is not installed yet. Click 'Install Engine' in Settings -> Local AI & Models."

            # Fast path: already running with the exact model and sufficient context
            proc = getattr(cls, "_llama_process", None)
            if (
                proc is not None
                and proc.poll() is None
                and getattr(cls, "_active_llama_model", "") == model_id
                and getattr(cls, "_active_llama_ctx", 0) >= ctx_size
            ):
                live, _ = cls._probe_llama_health(timeout=0.35)
                if live:
                    cls._llama_starting = False
                    cls._llama_start_error = ""
                    return True, "ALREADY_RUNNING"
            elif proc is None:
                # Only re-adopt an already-running llama-server if /v1/models confirms the requested model
                live, _ = cls._probe_llama_health(timeout=0.35)
                if live:
                    loaded_name = cls._probe_llama_loaded_model(timeout=0.5).lower()
                    gguf_base = os.path.basename(model_info["gguf_path"]).lower()
                    if loaded_name and (gguf_base in loaded_name or model_id.lower() in loaded_name):
                        cls._active_llama_model = model_id
                        cls._active_llama_ctx = max(2048, int(ctx_size))
                        cls._llama_starting = False
                        cls._llama_start_error = ""
                        return True, "ALREADY_RUNNING"

            # Restart with requested model
            cls.stop_llama_server()
            cls._llama_starting = True
            cls._llama_start_error = ""

            try:
                if threads is None:
                    logical = os.cpu_count() or 4
                    threads = max(2, min(8, logical // 2 if logical >= 4 else logical))

                env = os.environ.copy()
                bin_dir = os.path.dirname(os.path.abspath(bin_path))
                if os.name == "nt":
                    prev_path = env.get("PATH", "")
                    env["PATH"] = f"{bin_dir};{prev_path}" if prev_path else bin_dir
                else:
                    prev_ld = env.get("LD_LIBRARY_PATH", "")
                    env["LD_LIBRARY_PATH"] = f"{bin_dir}:{prev_ld}" if prev_ld else bin_dir

                try_vulkan = cls.detect_vulkan_available() and not getattr(cls, "_vulkan_runtime_unsupported", False)
                attempts = ["auto", "0"] if try_vulkan else ["0"]
                last_err = "llama-server failed to start."
                log_path = os.path.join(cls.get_llama_base_dir(), "llama-server.log")
                os.makedirs(os.path.dirname(log_path), exist_ok=True)

                for ngl in attempts:
                    if not cls._llama_starting:
                        return False, "Startup cancelled by user."

                    cmd = [
                        bin_path,
                        "--host", LLAMA_SERVER_HOST,
                        "--port", str(LLAMA_SERVER_PORT),
                        "--api-key", cls.get_llama_api_key(),
                        "-m", model_info["gguf_path"],
                        "-c", str(max(2048, int(ctx_size))),
                        "-np", "1",
                        "-t", str(max(1, int(threads))),
                        "--flash-attn", "on",
                        "--cache-type-k", "q8_0",
                        "--cache-type-v", "q8_0",
                        "-ngl", ngl,
                        "--reasoning-budget", "1024",
                        "--no-ui",
                        "--no-warmup",
                    ]
                    if ngl == "0":
                        # Force pure CPU mode so Vulkan-linked builds do not probe unsupported
                        # iGPUs (e.g. Ivy Bridge lacking 16-bit storage) during --fit or mmproj load.
                        cmd.extend(["--device", "none", "--fit", "off"])
                    if model_info.get("mmproj_path"):
                        cmd.extend(["--mmproj", model_info["mmproj_path"]])
                        if ngl == "0":
                            cmd.append("--no-mmproj-offload")

                    try:
                        if os.name != "nt":
                            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                            log_fh = os.fdopen(fd, "wb")
                        else:
                            log_fh = open(log_path, "wb")
                        cls._llama_log_fh = log_fh
                        popen_kwargs: Dict[str, Any] = {
                            "stdout": subprocess.DEVNULL,
                            "stderr": log_fh,
                            "env": env,
                        }
                        if os.name == "nt":
                            popen_kwargs["creationflags"] = (
                                getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                            )
                        else:
                            popen_kwargs["start_new_session"] = True
                        proc = subprocess.Popen(cmd, **popen_kwargs)
                        cls._llama_process = proc
                        cls._active_llama_model = model_id
                        cls._active_llama_ctx = max(2048, int(ctx_size))
                    except Exception as e:
                        last_err = f"Failed to launch llama-server: {e}"
                        continue

                    deadline = time.time() + timeout
                    ready = False
                    while time.time() < deadline:
                        if not cls._llama_starting:
                            cls.stop_llama_server()
                            return False, "Startup cancelled by user."
                        if proc.poll() is not None:
                            err_tail = ""
                            try:
                                with open(log_path, "rb") as rf:
                                    err_tail = rf.read()[-400:].decode("utf-8", errors="replace").strip()
                            except Exception:
                                pass
                            last_err = f"llama-server exited early (code {proc.returncode}, ngl={ngl}): {err_tail}"
                            break
                        live, _ = cls._probe_llama_health(timeout=0.35)
                        if live:
                            ready = True
                            break
                        time.sleep(0.25)

                    if ready:
                        if ngl == "0" and try_vulkan:
                            # Remember that Vulkan failed on this host so subsequent starts go straight to CPU
                            cls._vulkan_runtime_unsupported = True
                        cls._llama_start_error = ""
                        _invalidate_ai_caches()
                        return True, f"STARTED (ngl={ngl})"

                    cls.stop_llama_server()
                    cls._llama_starting = True

                cls._llama_start_error = last_err
                return False, last_err
            finally:
                cls._llama_starting = False

    @classmethod
    def control_local_ai(cls, action: str, model: Optional[str] = None) -> Dict[str, Any]:
        """Unified control interface for direct llama.cpp engine and GGUF models."""
        act = (action or "").strip().lower()
        if act in ("stop", "unload"):
            return cls.stop_llama_server()

        if act == "cancel":
            return cls.cancel_active_download()

        if act in ("install_engine", "update_engine"):
            with cls._download_lock:
                if cls._download_state.get("active"):
                    return {"status": "BUSY", "message": "Another download is already in progress."}
            force_eng = act == "update_engine"

            def _bg_eng() -> None:
                cls.install_or_update_llama_engine(force=force_eng, part_of_model_download=False)

            t = threading.Thread(target=_bg_eng, name="spectra-llama-engine", daemon=True)
            t.start()
            return {
                "status": "STARTED",
                "message": "Updating llama.cpp engine..." if force_eng else "Installing llama.cpp engine...",
                "model": "llama.cpp",
            }

        if act == "check_updates":
            upd = cls.check_ai_updates(check_remote=True)
            return {"status": "OK", "updates": upd, "message": "Update check completed."}

        if act in ("pull", "download", "update_model"):
            if not model:
                return {"status": "ERROR", "message": "No model specified."}
            return cls.download_or_update_model(model)

        if act == "delete":
            if not model:
                return {"status": "ERROR", "message": "No model specified to delete."}
            return cls.delete_model(model)

        if act == "start":
            if not cls.find_llama_server_binary():
                return {
                    "status": "NOT_INSTALLED",
                    "message": "llama-server engine is not installed yet. Click 'Install Engine' first.",
                }
            installed, _ = cls.list_installed_models_detailed()
            if not installed:
                return {
                    "status": "NO_MODELS",
                    "message": "No Gemma GGUF models installed yet. Download a model first.",
                }
            target_model = (model or "").strip()
            if not target_model or not any(m["id"] == target_model for m in installed):
                target_model = installed[0]["id"]

            # Fast path if already running (managed or re-adopted on port 11435)
            chk_now = cls.check_local_llama(timeout=1.5)
            if chk_now.get("available"):
                proc = getattr(cls, "_llama_process", None)
                active_m = getattr(cls, "_active_llama_model", "")
                if (proc is None) or (proc.poll() is None and (not active_m or active_m == target_model)):
                    cls._active_llama_model = target_model
                    cls._llama_starting = False
                    cls._llama_start_error = ""
                    return {
                        "status": "ALREADY_RUNNING",
                        "starting": False,
                        "message": f"llama-server ready ({target_model}).",
                        "model": target_model,
                    }

            # Avoid spawning duplicate startup threads if a startup is already in flight
            if getattr(cls, "_llama_starting", False):
                return {
                    "status": "STARTING",
                    "starting": True,
                    "message": f"Starting llama-server ({target_model})...",
                    "model": target_model,
                }

            # Non-blocking background startup so HTTP /api/ai/toggle never stalls the UI
            cls._llama_starting = True
            cls._llama_start_error = ""

            def _bg_start() -> None:
                try:
                    cls.ensure_model_loaded(target_model)
                except Exception as e:
                    cls._llama_start_error = str(e)
                    cls._llama_starting = False

            t = threading.Thread(target=_bg_start, name="spectra-llama-start", daemon=True)
            t.start()
            return {
                "status": "STARTING",
                "starting": True,
                "message": f"Starting llama-server ({target_model})...",
                "model": target_model,
            }

        return {"status": "ERROR", "message": f"Unknown Local AI action: {action}"}

    @classmethod
    def get_ai_system_status(cls, use_cache: bool = True) -> Dict[str, Any]:
        """Unified snapshot of host hardware, direct llama.cpp runtime, installed models, and update state."""
        global _sys_status_cache, _sys_status_cached_at
        now_ts = time.time()
        dl_info = cls.get_ai_download_progress()
        if use_cache:
            with _sys_status_lock:
                if _sys_status_cache is not None and (now_ts - _sys_status_cached_at) < 3.0:
                    snap = dict(_sys_status_cache)
                    snap["download"] = dl_info
                    return snap

        llama_info = cls.check_local_llama(timeout=0.35)
        hw_info = cls.probe_host_hardware(
            override_installed_models=llama_info.get("models"),
            installed_detailed_in=llama_info.get("models_detailed"),
            deprecated_installed_in=llama_info.get("deprecated_installed"),
        )
        manifest = cls.load_ai_manifest(prefer_remote=True)
        latest_tag = str((manifest.get("engine") or {}).get("tag") or "")
        updates = _update_status_cache or cls.check_ai_updates(check_remote=False)

        result = {
            "backend": "llama.cpp",
            "hardware": hw_info,
            "runtime": llama_info,
            "download": dl_info,
            "updates": updates,
            "binary_installed": bool(llama_info.get("binary_installed")),
            "binary_path": llama_info.get("binary_path"),
            "engine_tag": llama_info.get("engine_tag"),
            "latest_engine_tag": latest_tag,
            "vulkan_available": bool(hw_info.get("vulkan_available")),
        }
        with _sys_status_lock:
            _sys_status_cache = dict(result)
            _sys_status_cached_at = now_ts
        return result


atexit.register(HmiLlamaMixin.stop_llama_server)
