#!/usr/bin/env python3
"""SPECTRA direct llama.cpp (llama-server) runtime lifecycle, health/adoption & unified control."""

import atexit
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from spectra_hmi.llama_downloader import (
    AI_MANIFEST_DOMAIN_PREFIX,
    MANIFEST_PATH,
    HmiLlamaDownloaderMixin,
    _ALLOWED_DOWNLOAD_HOSTS,
    _MAX_ARCHIVE_EXTRACT_BYTES,
    _SAFE_URL_OPENER,
    _SafeRedirectHandler,
    _copy_bounded,
    _is_path_within,
    _manifest_cache_lock,
    _models_cache_lock,
    _safe_model_dirname,
    _sha256_file,
    _validate_download_url,
    _validate_safe_filename,
    get_cached_update_status,
    invalidate_downloader_caches,
    verify_ai_manifest_signature,
)
from spectra_hmi.llama_hw_probe import (
    HmiLlamaHwProbeMixin,
    _hw_static_cache,
    _hw_static_cached_at,
    _hw_static_lock,
)


LLAMA_SERVER_HOST = "127.0.0.1"
LLAMA_SERVER_PORT = 11435
LLAMA_SERVER_BASE_URL = f"http://{LLAMA_SERVER_HOST}:{LLAMA_SERVER_PORT}"

_llama_lifecycle_lock = threading.Lock()
_sys_status_lock = threading.Lock()

_sys_status_cache: Optional[Dict[str, Any]] = None
_sys_status_cached_at: float = 0.0
_neg_health_cached_at: float = 0.0


def _invalidate_ai_caches() -> None:
    """Invalidate short-lived model/status/health caches after state transitions."""
    global _sys_status_cache, _sys_status_cached_at, _neg_health_cached_at
    invalidate_downloader_caches()
    with _sys_status_lock:
        _sys_status_cache = None
        _sys_status_cached_at = 0.0
    _neg_health_cached_at = 0.0


class HmiLlamaMixin(HmiLlamaHwProbeMixin, HmiLlamaDownloaderMixin):
    """Host CPU/RAM/GPU/Vulkan diagnostics and direct llama.cpp (llama-server) lifecycle + GGUF auto-updater."""

    _llama_state_lock: threading.RLock = threading.RLock()
    _llama_cancel_epoch: int = 0
    _llama_starting: bool = False
    _llama_start_error: str = ""

    @classmethod
    def _invalidate_caches(cls) -> None:
        _invalidate_ai_caches()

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
    def _kill_orphaned_llama_server(cls) -> None:
        """Best-effort cleanup of an orphaned llama-server process listening on LLAMA_SERVER_PORT."""
        try:
            if os.name == "nt":
                cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                netstat = subprocess.run(
                    ["netstat", "-ano", "-p", "TCP"],
                    capture_output=True,
                    text=True,
                    timeout=3.0,
                    creationflags=cflags,
                )
                target_addr = f"{LLAMA_SERVER_HOST}:{LLAMA_SERVER_PORT}"
                pids = set()
                for line in (netstat.stdout or "").splitlines():
                    parts = line.split()
                    if len(parts) >= 5 and parts[1] == target_addr and parts[3].upper() == "LISTENING":
                        if parts[4].isdigit():
                            pids.add(parts[4])
                for pid in pids:
                    tl = subprocess.run(
                        ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                        capture_output=True,
                        text=True,
                        timeout=3.0,
                        creationflags=cflags,
                    )
                    if "llama-server.exe" in (tl.stdout or "").lower():
                        subprocess.run(
                            ["taskkill", "/F", "/PID", pid],
                            capture_output=True,
                            timeout=3.0,
                            creationflags=cflags,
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
        with cls._llama_state_lock:
            cls._llama_cancel_epoch = getattr(cls, "_llama_cancel_epoch", 0) + 1
            cls._llama_starting = False
            cls._llama_start_error = ""
            proc = getattr(cls, "_llama_process", None)
            cls._llama_process = None
            log_fh = getattr(cls, "_llama_log_fh", None)
            cls._llama_log_fh = None
            cls._active_llama_model = ""
            cls._active_llama_ctx = 0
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
            else:
                # If an orphaned llama-server is still live on port 11435, clean it up so Turn AI Off & updates work
                live, _ = cls._probe_llama_health(timeout=0.35)
                if live:
                    cls._kill_orphaned_llama_server()
                    time.sleep(0.25)
            if log_fh is not None:
                try:
                    log_fh.close()
                except Exception:
                    pass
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
            with cls._llama_state_lock:
                cls._llama_starting = True
                cls._llama_start_error = ""
                my_epoch = getattr(cls, "_llama_cancel_epoch", 0)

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

                for attempt_idx, ngl in enumerate(attempts):
                    with cls._llama_state_lock:
                        if not cls._llama_starting or getattr(cls, "_llama_cancel_epoch", 0) != my_epoch:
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

                    log_fh = None
                    try:
                        if os.name != "nt":
                            fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                            log_fh = os.fdopen(fd, "wb")
                        else:
                            log_fh = open(log_path, "wb")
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
                    except Exception as e:
                        if log_fh is not None:
                            try:
                                log_fh.close()
                            except Exception:
                                pass
                        last_err = f"Failed to launch llama-server: {e}"
                        continue

                    with cls._llama_state_lock:
                        if not cls._llama_starting or getattr(cls, "_llama_cancel_epoch", 0) != my_epoch:
                            try:
                                proc.terminate()
                                try:
                                    proc.wait(timeout=3.0)
                                except subprocess.TimeoutExpired:
                                    proc.kill()
                                    proc.wait(timeout=2.0)
                            except Exception:
                                pass
                            try:
                                log_fh.close()
                            except Exception:
                                pass
                            return False, "Startup cancelled by user."
                        cls._llama_log_fh = log_fh
                        cls._llama_process = proc
                        cls._active_llama_model = model_id
                        cls._active_llama_ctx = max(2048, int(ctx_size))

                    deadline = time.time() + timeout
                    ready = False
                    while time.time() < deadline:
                        with cls._llama_state_lock:
                            cancelled = (
                                not cls._llama_starting
                                or getattr(cls, "_llama_cancel_epoch", 0) != my_epoch
                            )
                        if cancelled:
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

                    with cls._llama_state_lock:
                        if getattr(cls, "_llama_cancel_epoch", 0) != my_epoch:
                            cls.stop_llama_server()
                            return False, "Startup cancelled by user."
                        expected_next_epoch = my_epoch + 1
                    cls.stop_llama_server()
                    with cls._llama_state_lock:
                        if getattr(cls, "_llama_cancel_epoch", 0) != expected_next_epoch:
                            return False, "Startup cancelled by user."
                        my_epoch = expected_next_epoch
                        if attempt_idx + 1 < len(attempts):
                            cls._llama_starting = True

                cls._llama_start_error = last_err
                return False, last_err
            finally:
                with cls._llama_state_lock:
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

            # Fast path if already running (managed or verified external server on port 11435)
            chk_now = cls.check_local_llama(timeout=1.5)
            if chk_now.get("available"):
                proc = getattr(cls, "_llama_process", None)
                active_m = getattr(cls, "_active_llama_model", "")
                can_reuse = False
                if proc is not None and proc.poll() is None and (not active_m or active_m == target_model):
                    can_reuse = True
                elif proc is None:
                    loaded_name = cls._probe_llama_loaded_model(timeout=0.5).lower()
                    target_info = next((m for m in installed if m["id"] == target_model), None)
                    gguf_base = os.path.basename(target_info["gguf_path"]).lower() if target_info else ""
                    if loaded_name and (
                        (gguf_base and gguf_base in loaded_name)
                        or target_model.lower() in loaded_name
                    ):
                        can_reuse = True
                if can_reuse:
                    with cls._llama_state_lock:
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
            with cls._llama_state_lock:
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
                    with cls._llama_state_lock:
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
        updates = get_cached_update_status() or cls.check_ai_updates(check_remote=False)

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
