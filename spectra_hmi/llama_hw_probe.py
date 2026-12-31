#!/usr/bin/env python3
"""SPECTRA host hardware probe (CPU, RAM, GPU, Vulkan, SIMD, Disk) and Gemma model recommender."""

import glob
import json
import os
import platform
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional


_hw_static_lock = threading.Lock()
_hw_static_cache: Optional[Dict[str, Any]] = None
_hw_static_cached_at: float = 0.0


class HmiLlamaHwProbeMixin:
    """Host CPU/RAM/GPU/Vulkan diagnostics and adaptive Google Gemma model tiering."""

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
