#!/usr/bin/env python3
"""
SPECTRA Central Local AI Orchestrator (Direct llama.cpp / llama-server 127.0.0.1:11435)
========================================================================================
Provides opt-in, default-OFF local Google Gemma 4 / Gemma 3 LLM capabilities across SPECTRA:
1. Memory Mapper: EEPROM differential & unknown register labeling + Diff Explainer
2. Diagnostic Advisor: Live telemetry fault triage, visual photo triage & bench checklist
3. Service Receipt: Customer-friendly inspection summary & preventive parts checklist
4. J.O.E. Correlator: Cross-language beverage/maintenance label matching & multi-photo OCR
5. Sensors & Machine Library: Telemetry curve anomaly analysis & natural-language fleet search

Design invariants:
- Default state is strictly OFF (`_ai_enabled = False`) so zero RAM/CPU is used unless opted in.
- User can turn AI OFF at any time via `set_ai_enabled(False)`, cancelling active tasks and
  stopping `llama-server` immediately to release 100% of RAM/VRAM.
- All long-running tasks publish live progress state for the global UI status bar.
"""

import base64
import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import hmi_inspector
import github_auth

_LEGACY_AI_CONFIG_FILE = os.path.join(os.path.expanduser("~/.config/spectra"), "ai_config.json")


def _get_ai_config_file() -> str:
    return str(github_auth.get_config_dir() / "ai_config.json")


AI_CONFIG_FILE = _get_ai_config_file()

_ai_lock = threading.Lock()
_ai_enabled: bool = False  # Always strictly OFF on startup so 0 RAM/CPU is used unless opted in
_preferred_model: str = ""
_auto_unload: bool = True
_auto_update_models: bool = False
_enable_reasoning: bool = False
_benchmarks: Dict[str, Dict[str, Any]] = {}
_cancel_epoch: int = 0


_MODEL_ID_RE = re.compile(r"^[a-zA-Z0-9._:/-]{1,128}$")
_MAX_PROMPT_CHARS = 65536


def _sanitize_model_id(name: Optional[str]) -> str:
    val = str(name or "").strip()
    if not val or val.lower() in ("llama.cpp", "llama-server", "ollama"):
        return ""
    if not _MODEL_ID_RE.match(val):
        return ""
    return val


def _load_persisted_ai_prefs() -> None:
    global _preferred_model, _auto_unload, _auto_update_models, _enable_reasoning, _benchmarks
    cfg_path = AI_CONFIG_FILE if os.path.exists(AI_CONFIG_FILE) else _LEGACY_AI_CONFIG_FILE
    if not os.path.exists(cfg_path):
        return
    try:
        with open(cfg_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        if isinstance(cfg, dict):
            if cfg.get("preferred_model"):
                _preferred_model = _sanitize_model_id(cfg["preferred_model"])
            if "auto_unload" in cfg:
                _auto_unload = bool(cfg["auto_unload"])
            if "auto_update_models" in cfg:
                _auto_update_models = bool(cfg["auto_update_models"])
            if "enable_reasoning" in cfg:
                _enable_reasoning = bool(cfg["enable_reasoning"])
            if isinstance(cfg.get("benchmarks"), dict):
                _benchmarks = dict(cfg["benchmarks"])
    except Exception:
        pass


def _save_persisted_ai_prefs(
    preferred_model: str,
    auto_unload: bool,
    auto_update_models: Optional[bool] = None,
    enable_reasoning: Optional[bool] = None,
    benchmarks: Optional[Dict[str, Dict[str, Any]]] = None,
) -> None:
    tmp_path = ""
    eff_auto_upd = _auto_update_models if auto_update_models is None else bool(auto_update_models)
    eff_reasoning = _enable_reasoning if enable_reasoning is None else bool(enable_reasoning)
    eff_benchmarks = _benchmarks if benchmarks is None else dict(benchmarks)
    try:
        parent = os.path.dirname(os.path.abspath(AI_CONFIG_FILE))
        if parent:
            os.makedirs(parent, exist_ok=True)
            if os.name != "nt":
                try:
                    os.chmod(parent, 0o700)
                except OSError:
                    pass
        with tempfile.NamedTemporaryFile(
            "w",
            dir=parent or ".",
            prefix=".ai_config_",
            suffix=".tmp",
            delete=False,
            encoding="utf-8",
        ) as f:
            json.dump(
                {
                    "preferred_model": preferred_model,
                    "auto_unload": bool(auto_unload),
                    "auto_update_models": eff_auto_upd,
                    "enable_reasoning": eff_reasoning,
                    "benchmarks": eff_benchmarks,
                },
                f,
                indent=2,
            )
            tmp_path = f.name
        if os.name != "nt":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
        os.replace(tmp_path, AI_CONFIG_FILE)
    except Exception:
        if tmp_path:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass


_load_persisted_ai_prefs()

_task_state: Dict[str, Any] = {
    "active": False,
    "task_id": "",
    "task_label": "",
    "step": "IDLE",
    "detail": "",
    "current": 0,
    "total": 0,
    "percent": 0,
    "eta_seconds": None,
    "model": "",
    "cancel_requested": False,
    "error": "",
    "slow_warning": "",
    "time_limit_exceeded": False,
    "time_limit_seconds": 0,
    "elapsed_seconds": 0,
    "tok_per_sec": 0.0,
    "started_at": 0.0,
}


def is_ai_enabled() -> bool:
    """Return True only when the user has explicitly enabled Local AI."""
    with _ai_lock:
        return bool(_ai_enabled)


def is_cancel_requested() -> bool:
    """Return True if the user turned AI OFF or requested task cancellation."""
    with _ai_lock:
        return bool(_task_state.get("cancel_requested")) or (not _ai_enabled)


def get_cancel_epoch() -> int:
    """Monotonic counter incremented each time the user explicitly turns AI OFF."""
    with _ai_lock:
        return _cancel_epoch


def get_preferred_model() -> str:
    with _ai_lock:
        return _preferred_model


def set_preferred_model(model: Optional[str]) -> None:
    global _preferred_model
    if model is not None:
        clean = _sanitize_model_id(model)
        if not clean and str(model).strip():
            return
        with _ai_lock:
            _preferred_model = clean
            _save_persisted_ai_prefs(_preferred_model, _auto_unload, _auto_update_models)


def update_ai_config(
    model: Optional[str] = None,
    auto_unload: Optional[bool] = None,
    auto_update_models: Optional[bool] = None,
    enable_reasoning: Optional[bool] = None,
) -> Dict[str, Any]:
    """Update persistent AI preferences (default model, auto_unload, auto_update_models, enable_reasoning)."""
    global _preferred_model, _auto_unload, _auto_update_models, _enable_reasoning
    with _ai_lock:
        if model is not None:
            clean = _sanitize_model_id(model)
            if clean or not str(model).strip():
                _preferred_model = clean
        if auto_unload is not None:
            _auto_unload = bool(auto_unload)
        if auto_update_models is not None:
            _auto_update_models = bool(auto_update_models)
        if enable_reasoning is not None:
            _enable_reasoning = bool(enable_reasoning)
        _save_persisted_ai_prefs(_preferred_model, _auto_unload, _auto_update_models, _enable_reasoning)
    return {"success": True, **get_ai_global_status()}


def update_task_progress(
    *,
    active: Optional[bool] = None,
    task_id: Optional[str] = None,
    task_label: Optional[str] = None,
    step: Optional[str] = None,
    detail: Optional[str] = None,
    current: Optional[int] = None,
    total: Optional[int] = None,
    percent: Optional[int] = None,
    eta_seconds: Optional[int] = None,
    model: Optional[str] = None,
    error: Optional[str] = None,
    slow_warning: Optional[str] = None,
    time_limit_exceeded: Optional[bool] = None,
    time_limit_seconds: Optional[int] = None,
    elapsed_seconds: Optional[int] = None,
    tok_per_sec: Optional[float] = None,
) -> None:
    """Thread-safe update for the global AI progress status bar."""
    with _ai_lock:
        if active is not None:
            _task_state["active"] = bool(active)
            if active and _task_state.get("started_at", 0.0) <= 0.0:
                _task_state["started_at"] = time.time()
                _task_state["cancel_requested"] = False
                _task_state["slow_warning"] = ""
                _task_state["time_limit_exceeded"] = False
                _task_state["time_limit_seconds"] = 0
                _task_state["elapsed_seconds"] = 0
                _task_state["tok_per_sec"] = 0.0
            elif not active:
                _task_state["started_at"] = 0.0
                _task_state["slow_warning"] = ""
                _task_state["time_limit_exceeded"] = False
                _task_state["time_limit_seconds"] = 0
                _task_state["elapsed_seconds"] = 0
                _task_state["tok_per_sec"] = 0.0
        if task_id is not None:
            _task_state["task_id"] = task_id
        if task_label is not None:
            _task_state["task_label"] = task_label
        if step is not None:
            _task_state["step"] = step
        if detail is not None:
            _task_state["detail"] = detail
        if current is not None:
            _task_state["current"] = int(current)
        if total is not None:
            _task_state["total"] = int(total)
        if percent is not None:
            _task_state["percent"] = max(0, min(100, int(percent)))
        if eta_seconds is not None:
            _task_state["eta_seconds"] = eta_seconds
        if model is not None:
            _task_state["model"] = model
        if error is not None:
            _task_state["error"] = error
        if slow_warning is not None:
            _task_state["slow_warning"] = slow_warning
        if time_limit_exceeded is not None:
            _task_state["time_limit_exceeded"] = bool(time_limit_exceeded)
        if time_limit_seconds is not None:
            _task_state["time_limit_seconds"] = max(0, int(time_limit_seconds))
        if elapsed_seconds is not None:
            _task_state["elapsed_seconds"] = max(0, int(elapsed_seconds))
        if tok_per_sec is not None:
            _task_state["tok_per_sec"] = round(float(tok_per_sec), 2)


def get_task_progress() -> Dict[str, Any]:
    """Return current global AI task progress, including Firmware Inspector semantic audit if active."""
    with _ai_lock:
        task = dict(_task_state)

    if not task.get("active"):
        sem = hmi_inspector.KalermHmiInspector.get_semantic_scan_progress()
        if sem.get("active"):
            return {
                "active": True,
                "task_id": "semantic_audit",
                "task_label": "Firmware Semantic Audit",
                "step": sem.get("status", "SCANNING"),
                "detail": sem.get("detail_text") or sem.get("phase_label") or "Analyzing firmware localization...",
                "current": int(sem.get("current") or 0),
                "total": int(sem.get("total") or 0),
                "percent": int(round(float(sem.get("percent") or 0))),
                "eta_seconds": sem.get("eta_sec"),
                "model": sem.get("model") or "",
                "cancel_requested": False,
                "error": "",
            }
    return task


def _is_model_in_installed(model_id: str, installed: List[str]) -> bool:
    """Return True when `model_id` matches any locally installed Gemma GGUF model ID."""
    target = (model_id or "").strip()
    if not target or not installed:
        return False
    for raw_ins in installed:
        ins = raw_ins.strip()
        if not ins:
            continue
        if ins == target or ins == f"{target}:latest" or ins.startswith(f"{target}:"):
            return True
    return False


def set_ai_enabled(
    enabled: bool,
    model: Optional[str] = None,
    auto_unload: Optional[bool] = None,
    require_installed_model: bool = False,
    start_runtime: bool = False,
) -> Dict[str, Any]:
    """
    Enable or disable Local AI globally.
    Turning OFF immediately cancels active AI tasks and stops `llama-server` to free 100% of RAM/VRAM.
    When `require_installed_model` is True, refuses to enable AI if 0 GGUF models are installed.
    When `start_runtime` is True, starts `llama-server` on 127.0.0.1:11435 with the active model.
    """
    global _ai_enabled, _preferred_model, _auto_unload, _cancel_epoch

    sys_status_initial: Optional[Dict[str, Any]] = None
    if enabled and require_installed_model:
        sys_status_initial = hmi_inspector.KalermHmiInspector.get_ai_system_status()
        installed = [
            m.get("name") if isinstance(m, dict) else str(m)
            for m in ((sys_status_initial.get("runtime") or {}).get("models") or [])
            if (m.get("name") if isinstance(m, dict) else str(m)).strip()
        ]
        if not installed:
            with _ai_lock:
                _ai_enabled = False
            return {
                "success": False,
                "requires_model_install": True,
                "ai_enabled": False,
                "error": "No local Gemma GGUF model is installed yet. Please download a model first.",
                "preferred_model": get_preferred_model(),
                "status": get_ai_global_status(),
            }

        req_model = str(model).strip() if model is not None else ""
        with _ai_lock:
            candidate = req_model or _preferred_model
            if not _is_model_in_installed(candidate, installed):
                _preferred_model = installed[0]
                _save_persisted_ai_prefs(_preferred_model, _auto_unload, _auto_update_models)
                model = _preferred_model

    clean_model = _sanitize_model_id(model) if model is not None else ""
    with _ai_lock:
        _ai_enabled = bool(enabled)
        if clean_model:
            _preferred_model = clean_model
        if auto_unload is not None:
            _auto_unload = bool(auto_unload)
        if clean_model or auto_unload is not None:
            _save_persisted_ai_prefs(_preferred_model, _auto_unload, _auto_update_models)
        if not _ai_enabled:
            _cancel_epoch += 1
            _task_state["cancel_requested"] = True
            _task_state["active"] = False
            _task_state["step"] = "STOPPED"
            _task_state["detail"] = "Local AI turned off by user."
            _task_state["percent"] = 0
            _task_state["eta_seconds"] = None
            _task_state["slow_warning"] = ""
            _task_state["time_limit_exceeded"] = False
            _task_state["time_limit_seconds"] = 0
            _task_state["elapsed_seconds"] = 0
        else:
            _task_state["cancel_requested"] = False
            _task_state["error"] = ""

    stop_result = None
    start_result = None
    if not enabled:
        try:
            stop_result = hmi_inspector.KalermHmiInspector.control_local_ai("stop")
        except Exception as e:
            stop_result = {"status": "ERROR", "message": str(e)}
    elif start_runtime:
        already_online = bool(((sys_status_initial or {}).get("runtime") or {}).get("available"))
        if not already_online and sys_status_initial is None:
            try:
                chk = hmi_inspector.KalermHmiInspector.check_local_llama(timeout=0.5)
                already_online = bool(chk.get("available"))
            except Exception:
                already_online = False
        if not already_online:
            try:
                start_result = hmi_inspector.KalermHmiInspector.control_local_ai(
                    "start", model=get_preferred_model() or None
                )
            except Exception as e:
                start_result = {"status": "ERROR", "message": str(e)}

    out: Dict[str, Any] = {
        "success": True,
        "ai_enabled": is_ai_enabled(),
        "preferred_model": get_preferred_model(),
        "stop_result": stop_result,
        "status": get_ai_global_status(),
    }
    if start_result is not None:
        out["start_result"] = start_result
    return out


def get_ai_global_status() -> Dict[str, Any]:
    """Return full global AI status: opt-in toggle state, active task progress, downloads, and llama.cpp runtime."""
    # Read download progress BEFORE scanning disk so COMPLETED status always reflects newly installed GGUFs
    dl_prog = hmi_inspector.KalermHmiInspector.get_ai_download_progress()
    sys_status = hmi_inspector.KalermHmiInspector.get_ai_system_status()
    task = get_task_progress()
    with _ai_lock:
        enabled = _ai_enabled
        pref_model = _sanitize_model_id(_preferred_model)
        auto_unl = _auto_unload
        auto_upd = _auto_update_models
        en_reason = _enable_reasoning
        benches = dict(_benchmarks)

    return {
        "ai_enabled": enabled,
        "preferred_model": pref_model or sys_status.get("hardware", {}).get("default_selected_model", ""),
        "auto_unload": auto_unl,
        "auto_update_models": auto_upd,
        "enable_reasoning": en_reason,
        "benchmarks": benches,
        "task": task,
        "download": dl_prog,
        "system": sys_status,
    }


def _is_vision_model(model_name: str) -> bool:
    low = (model_name or "").lower()
    return any(
        tok in low
        for tok in ("gemma4", "gemma3:4b", "gemma3:12b", "gemma3:27b", "vl", "llava", "minicpm-v", "vision", "moondream", "bakllava")
    )


def _resolve_active_model(
    requested_model: Optional[str] = None,
    require_vision: bool = False,
) -> Tuple[bool, str, Optional[str]]:
    """
    Ensure Local AI is enabled, llama-server binary is present, and an installed
    Google Gemma GGUF model is selected. Returns (ok, model_id, error_msg).
    """
    if not is_ai_enabled():
        return False, "", "Local AI is currently OFF. Enable Local AI to run this feature."

    cls = hmi_inspector.KalermHmiInspector
    chk = cls.check_local_llama(timeout=0.45)
    if not chk.get("binary_installed"):
        return False, "", "llama-server engine is not installed. Open Config -> Local AI & Models to install llama.cpp."

    installed = [m.get("name") if isinstance(m, dict) else str(m) for m in (chk.get("models") or [])]
    installed = [m for m in installed if m]
    if not installed:
        return False, "", "No Local AI models installed. Open Config -> Local AI & Models to download a Gemma model."

    cand = (requested_model or get_preferred_model() or "").strip()
    if require_vision:
        if cand and _is_vision_model(cand):
            for m in installed:
                if m == cand or m.startswith(cand + ":"):
                    return True, m, None
        vision_installed = [m for m in installed if _is_vision_model(m)]
        if vision_installed:
            return True, vision_installed[0], None
        return (
            False,
            "",
            "No vision-capable Local AI model installed (e.g. gemma4:e2b or gemma3:4b). Download one in Config -> Local AI & Models to read screenshots, or upload a CSV file.",
        )

    if cand and cand in installed:
        return True, cand, None
    if cand:
        for m in installed:
            if m == cand or m.startswith(cand + ":"):
                return True, m, None
    return True, installed[0], None


def _parse_json_response(raw_text: str) -> Dict[str, Any]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    if "{" in text and "}" in text:
        text = text[text.index("{"):text.rindex("}") + 1]
    parsed = json.loads(text)
    return parsed if isinstance(parsed, dict) else {}


def _adaptive_num_ctx(model: str, requested_ctx: int) -> int:
    """Scale context window cleanly for larger Google Gemma 4 / Gemma 3 models."""
    low = (model or "").lower()
    if any(tok in low for tok in ("26b", "31b", "27b", "12b", "gemma4")):
        return max(int(requested_ctx or 2048), 8192)
    if any(tok in low for tok in ("4b", "7b", "8b")):
        return max(int(requested_ctx or 2048), 4096)
    return max(int(requested_ctx or 2048), 2048)


def _detect_image_mime(b64_data: str) -> str:
    s = (b64_data or "").lstrip()
    if s.startswith("iVBOR"):
        return "image/png"
    if s.startswith("UklGR"):
        return "image/webp"
    return "image/jpeg"


def _query_llama_json(
    prompt: str,
    model: str,
    timeout: float = 180.0,
    temperature: float = 0.15,
    images: Optional[List[str]] = None,
    num_ctx: int = 2048,
    num_predict: int = 1536,
    max_wall_time: float = 600.0,
    json_schema: Optional[Dict[str, Any]] = None,
    allow_reasoning: bool = True,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Invoke direct llama-server OpenAI-compatible /v1/chat/completions with SSE streaming,
    structured JSON schema enforcement, multimodal base64 image input & live cancellation.
    """
    if is_cancel_requested():
        return None, "Cancelled by user (AI turned off)."

    cls = hmi_inspector.KalermHmiInspector
    sys_status = cls.get_ai_system_status()
    hw_info = sys_status.get("hardware") or {}
    threads = int(hw_info.get("recommended_threads", 2) or 2)
    eff_ctx = _adaptive_num_ctx(model, num_ctx)

    with _ai_lock:
        use_reasoning = bool(allow_reasoning and _enable_reasoning)
        bench = dict(_benchmarks.get(model) or {})

    # Adaptive timeout & upfront slow-hardware heads-up
    measured_tps = float(bench.get("tok_per_sec") or 0.0)
    has_discrete_gpu = bool((hw_info.get("gpu") or {}).get("has_discrete_gpu"))
    hw_tier = str(hw_info.get("tier") or "")
    is_slow_host = (measured_tps > 0.0 and measured_tps < 6.0) or (
        measured_tps <= 0.0 and not has_discrete_gpu and hw_tier in ("ULTRA_LIGHT_CPU", "BALANCED_CPU")
    )

    # Soft time limit (no hard cutoff — triggers a user-dismissible popup with Terminate button)
    soft_warn_sec = float(max_wall_time) if (0.0 < float(max_wall_time) < 240.0) else 240.0

    if is_slow_host:
        speed_note = f"~{measured_tps:.1f} tok/s" if measured_tps > 0.0 else "CPU-only"
        rea_note = " (Deep Reasoning ON may take 5+ min)" if use_reasoning else ""
        update_task_progress(
            slow_warning=(
                f"Slower hardware detected ({speed_note}) — inference may take 1–4 min{rea_note}. "
                f"You can click Turn AI Off anytime to cancel."
            )
        )

    prev_detail: Optional[str] = None
    if not (sys_status.get("runtime") or {}).get("available"):
        with _ai_lock:
            if _task_state.get("active"):
                prev_detail = str(_task_state.get("detail") or "")
                _task_state["detail"] = f"Loading AI model ({model})..."

    ok_load, load_msg = cls.ensure_model_loaded(model, ctx_size=eff_ctx, threads=threads)
    if prev_detail is not None:
        with _ai_lock:
            if _task_state.get("active") and _task_state.get("detail") == f"Loading AI model ({model})...":
                _task_state["detail"] = prev_detail
    if not ok_load:
        return None, load_msg

    if len(prompt) > _MAX_PROMPT_CHARS:
        prompt = prompt[:_MAX_PROMPT_CHARS] + "\n...[truncated]"

    if images:
        content_parts: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]
        for img_b64 in images:
            clean_b64 = (img_b64 or "").strip()
            if not clean_b64:
                continue
            if clean_b64.startswith("data:"):
                if not re.match(r"^data:image/(png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=\s]+$", clean_b64, re.IGNORECASE):
                    return None, "Invalid image data URI (only PNG, JPEG, or WebP base64 images are allowed)."
                data_uri = clean_b64
            else:
                mime = _detect_image_mime(clean_b64)
                data_uri = f"data:{mime};base64,{clean_b64}"
            content_parts.append({"type": "image_url", "image_url": {"url": data_uri}})
        user_content: Any = content_parts
    else:
        user_content = prompt

    if isinstance(json_schema, dict) and json_schema:
        response_format: Dict[str, Any] = {
            "type": "json_schema",
            "json_schema": {
                "name": "spectra_response",
                "strict": True,
                "schema": json_schema,
            },
        }
    else:
        response_format = {"type": "json_object"}

    # Give extra token headroom for bounded thinking (<=1024 tokens) so JSON output is never starved
    eff_max_tokens = int(num_predict) + (1024 if use_reasoning else 0)

    req_body: Dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "user", "content": user_content},
        ],
        "stream": True,
        "temperature": temperature,
        "max_tokens": eff_max_tokens,
        "response_format": response_format,
        "chat_template_kwargs": {"enable_thinking": use_reasoning},
    }

    payload = json.dumps(req_body).encode("utf-8")
    req_headers = {"Content-Type": "application/json", "User-Agent": "SPECTRA-Direct-Llama"}
    req_headers.update(hmi_inspector.KalermHmiInspector.get_llama_auth_headers())
    req = urllib.request.Request(
        "http://127.0.0.1:11435/v1/chat/completions",
        data=payload,
        headers=req_headers,
    )
    t_start = time.time()
    t_first_tok: Optional[float] = None
    last_progress_ts = 0.0
    accumulated: List[str] = []
    accumulated_bytes = 0
    max_response_bytes = 4 * 1024 * 1024  # 4 MiB cap (content + reasoning)
    token_count = 0
    reasoning_chunks = 0
    watchdog_done = threading.Event()

    def _soft_limit_watchdog() -> None:
        poll_step = min(1.0, max(0.02, soft_warn_sec / 4.0))
        while not watchdog_done.wait(poll_step):
            if is_cancel_requested():
                break
            elapsed_now = time.time() - t_start
            if elapsed_now >= soft_warn_sec:
                with _ai_lock:
                    cur_tps = float(_task_state.get("tok_per_sec") or 0.0)
                mins, secs = divmod(int(elapsed_now), 60)
                tps_str = f" • {cur_tps:.1f} tok/s" if cur_tps > 0.0 else ""
                update_task_progress(
                    time_limit_exceeded=True,
                    time_limit_seconds=int(round(soft_warn_sec)),
                    elapsed_seconds=int(elapsed_now),
                    slow_warning=(
                        f"Slow hardware detected — time limit exceeded ({mins}m {secs:02d}s{tps_str}). "
                        f"Continuing in background; click Turn AI Off to terminate."
                    ),
                )

    watchdog_thread = threading.Thread(target=_soft_limit_watchdog, daemon=True)
    watchdog_thread.start()
    try:
        # No hard socket or wall-clock timeout: slow CPU hosts continue until done or user cancels.
        with urllib.request.urlopen(req, timeout=None) as resp:
            if resp.status != 200:
                return None, f"llama-server HTTP {resp.status}"
            while True:
                raw_line = resp.readline(262144)
                if not raw_line:
                    break
                if is_cancel_requested():
                    return None, "Cancelled by user (AI turned off)."
                now_ts = time.time()
                elapsed = now_ts - t_start

                line_str = raw_line.decode("utf-8", errors="replace").strip()
                if not line_str:
                    continue
                if line_str.startswith("data:"):
                    line_str = line_str[5:].strip()
                if line_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(line_str)
                except Exception:
                    continue
                if chunk.get("error"):
                    err_obj = chunk.get("error")
                    err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                    return None, f"llama-server runtime error: {err_msg}"
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content") or ""
                if piece:
                    if t_first_tok is None:
                        t_first_tok = now_ts
                    piece_len = len(piece.encode("utf-8", errors="ignore"))
                    if accumulated_bytes + piece_len > max_response_bytes:
                        return None, "Local AI response exceeded 4 MiB safety limit."
                    accumulated.append(piece)
                    accumulated_bytes += piece_len
                    token_count += 1
                    if token_count == 1 or (now_ts - last_progress_ts) >= 0.35:
                        last_progress_ts = now_ts
                        total_gen = token_count + reasoning_chunks
                        gen_dt = max(0.1, now_ts - t_first_tok)
                        live_tps = total_gen / gen_dt
                        warn_msg = None
                        exceeded = elapsed >= soft_warn_sec
                        if exceeded:
                            mins, secs = divmod(int(elapsed), 60)
                            warn_msg = (
                                f"Slow hardware detected — time limit exceeded ({mins}m {secs:02d}s • {live_tps:.1f} tok/s). "
                                f"Continuing in background; click Turn AI Off to terminate."
                            )
                        update_task_progress(
                            detail=f"Streaming from {model} ({token_count} chunks, {live_tps:.1f} tok/s, {int(elapsed)}s)...",
                            tok_per_sec=live_tps,
                            elapsed_seconds=int(elapsed),
                            time_limit_exceeded=True if exceeded else None,
                            time_limit_seconds=int(round(soft_warn_sec)) if exceeded else None,
                            slow_warning=warn_msg,
                        )
                elif delta.get("reasoning_content"):
                    if t_first_tok is None:
                        t_first_tok = now_ts
                    r_piece = str(delta.get("reasoning_content") or "")
                    r_len = len(r_piece.encode("utf-8", errors="ignore"))
                    if accumulated_bytes + r_len > max_response_bytes:
                        return None, "Local AI response exceeded 4 MiB safety limit."
                    accumulated_bytes += r_len
                    reasoning_chunks += 1
                    if reasoning_chunks == 1 or (now_ts - last_progress_ts) >= 0.35:
                        last_progress_ts = now_ts
                        total_gen = token_count + reasoning_chunks
                        gen_dt = max(0.1, now_ts - t_first_tok)
                        live_tps = total_gen / gen_dt
                        warn_msg = None
                        exceeded = elapsed >= soft_warn_sec
                        if exceeded:
                            mins, secs = divmod(int(elapsed), 60)
                            warn_msg = (
                                f"Slow hardware detected — time limit exceeded ({mins}m {secs:02d}s • {live_tps:.1f} tok/s). "
                                f"Continuing in background; click Turn AI Off to terminate."
                            )
                        update_task_progress(
                            detail=f"Reasoning ({model}, {reasoning_chunks} chunks, {live_tps:.1f} tok/s, {int(elapsed)}s)...",
                            tok_per_sec=live_tps,
                            elapsed_seconds=int(elapsed),
                            time_limit_exceeded=True if exceeded else None,
                            time_limit_seconds=int(round(soft_warn_sec)) if exceeded else None,
                            slow_warning=warn_msg,
                        )
                if choices[0].get("finish_reason"):
                    break

            raw_response = "".join(accumulated).strip()
            if not raw_response:
                if reasoning_chunks > 0:
                    return None, (
                        f"llama-server spent all {eff_max_tokens} tokens on internal reasoning "
                        f"without emitting JSON output. Try disabling Deep Reasoning in Settings."
                    )
                return None, "llama-server returned an empty response."
            parsed = _parse_json_response(raw_response)
            return parsed, None
    except urllib.error.HTTPError as he:
        return None, f"llama-server HTTP {he.code}: {he.reason}"
    except Exception as e:
        return None, f"llama-server query error: {e}"
    finally:
        watchdog_done.set()


def _maybe_auto_unload(model: str) -> None:
    with _ai_lock:
        should_unload = _auto_unload
    if should_unload and model:
        try:
            hmi_inspector.KalermHmiInspector.control_local_ai("unload", model)
        except Exception:
            pass


def run_local_ai_benchmark(model: Optional[str] = None) -> Dict[str, Any]:
    """
    Run a quick ~32-token synthetic benchmark against local llama-server to measure
    real prompt & generation tok/s, persist per-model speed metrics, and compute
    recommended timeout / reasoning guidance for this host.
    """
    global _benchmarks
    cls = hmi_inspector.KalermHmiInspector
    installed_detailed, _ = cls.list_installed_models_detailed()
    installed_ids = [m["id"] for m in installed_detailed]
    if not installed_ids:
        return {"success": False, "error": "No local Gemma GGUF models installed yet."}
    if not cls.find_llama_server_binary():
        return {"success": False, "error": "llama-server engine is not installed yet."}

    with _ai_lock:
        if _task_state.get("active"):
            return {"success": False, "error": "Another Local AI task is currently running. Wait or turn AI off first."}
        pref = _sanitize_model_id(_preferred_model)
        target_model = _sanitize_model_id(model) or pref
        if not target_model or target_model not in installed_ids:
            target_model = installed_ids[0]
        _task_state.update({
            "active": True,
            "task_id": "ai_benchmark",
            "task_label": "Local AI Hardware Benchmark",
            "step": "LOADING",
            "detail": f"Loading {target_model} for 32-token speed test...",
            "percent": 15,
            "model": target_model,
            "error": "",
            "started_at": time.time(),
            "slow_warning": "",
            "tok_per_sec": 0.0,
        })

    was_enabled = is_ai_enabled()
    try:
        sys_status = cls.get_ai_system_status()
        threads = int((sys_status.get("hardware") or {}).get("recommended_threads", 2) or 2)
        bench_ctx = _adaptive_num_ctx(target_model, 2048)
        ok_load, load_msg = cls.ensure_model_loaded(target_model, ctx_size=bench_ctx, threads=threads)
        if not ok_load:
            return {"success": False, "error": load_msg}

        update_task_progress(
            step="BENCHMARKING",
            detail=f"Measuring prompt & generation speed on {target_model}...",
            percent=55,
            model=target_model,
        )
        req_body = {
            "model": target_model,
            "messages": [
                {
                    "role": "user",
                    "content": (
                        "Return JSON with keys status and summary describing a Jura espresso machine "
                        "with 4200 brew cycles and nominal thermoblock temperature."
                    ),
                }
            ],
            "stream": False,
            "temperature": 0.1,
            "max_tokens": 36,
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False},
        }
        req = urllib.request.Request(
            "http://127.0.0.1:11435/v1/chat/completions",
            data=json.dumps(req_body).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "SPECTRA-AI-Benchmark"},
        )
        t0 = time.time()
        with urllib.request.urlopen(req, timeout=180.0) as resp:
            raw = json.loads(resp.read(1024 * 1024).decode("utf-8"))
        elapsed_s = max(0.05, time.time() - t0)

        timings = raw.get("timings") or {}
        usage = raw.get("usage") or {}
        gen_tokens = int(timings.get("predicted_n") or usage.get("completion_tokens") or 32)
        prompt_tokens = int(timings.get("prompt_n") or usage.get("prompt_tokens") or 28)
        tok_per_sec = float(timings.get("predicted_per_second") or (gen_tokens / elapsed_s))
        prompt_tps = float(timings.get("prompt_per_second") or (prompt_tokens / max(0.05, elapsed_s * 0.25)))

        if tok_per_sec >= 20.0:
            speed_tier = "fast"
            rec_wall = 240
            recommendation = (
                f"Fast ({tok_per_sec:.1f} tok/s): ideal for all tasks, including Deep Reasoning."
            )
        elif tok_per_sec >= 6.0:
            speed_tier = "moderate"
            rec_wall = 420
            recommendation = (
                f"Moderate ({tok_per_sec:.1f} tok/s): fast for standard triage; Deep Reasoning adds ~1–2 min."
            )
        else:
            speed_tier = "slow"
            rec_wall = 600
            recommendation = (
                f"Slow CPU ({tok_per_sec:.1f} tok/s): no hard timeout (soft prompt after 4m); keep Deep Reasoning OFF "
                f"(or use gemma3:1b) for quickest bench triage."
            )

        entry = {
            "model": target_model,
            "tok_per_sec": round(tok_per_sec, 2),
            "prompt_tok_per_sec": round(prompt_tps, 2),
            "elapsed_sec": round(elapsed_s, 2),
            "speed_tier": speed_tier,
            "recommended_wall_time_sec": rec_wall,
            "recommendation": recommendation,
            "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        with _ai_lock:
            _benchmarks[target_model] = entry
            _save_persisted_ai_prefs(
                _preferred_model, _auto_unload, _auto_update_models, _enable_reasoning, _benchmarks
            )

        update_task_progress(
            step="DONE",
            detail=f"Benchmark complete: {tok_per_sec:.1f} tok/s ({speed_tier})",
            percent=100,
            tok_per_sec=tok_per_sec,
        )
        return {"success": True, "benchmark": entry, "benchmarks": dict(_benchmarks)}
    except Exception as e:
        return {"success": False, "error": f"Benchmark failed: {e}"}
    finally:
        update_task_progress(active=False)
        if not was_enabled:
            try:
                cls.stop_llama_server()
            except Exception:
                pass
        else:
            _maybe_auto_unload(target_model)


def suggest_eeprom_mappings(
    candidates: List[Dict[str, Any]],
    context_registers: Optional[List[Dict[str, Any]]] = None,
    machine_model: str = "Coffee Machine",
    model: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Use local Gemma (llama.cpp) to suggest register names, categories, units, and bitflag hypotheses
    for changed or unknown EEPROM words in Memory Mapper.
    """
    ok, active_model, err = _resolve_active_model(model)
    if not ok:
        return {"success": False, "error": err, "suggestions": []}

    target_items = list(candidates[:12])
    if not target_items:
        return {"success": False, "error": "No changed or unknown EEPROM registers supplied.", "suggestions": []}

    ctx_lines = []
    for r in (context_registers or [])[:25]:
        ctx_lines.append(
            f"0x{int(r.get('addr', 0)):04X}: val={r.get('val')} name='{r.get('name')}' cat={r.get('category')}"
        )
    ctx_block = "\n".join(ctx_lines) if ctx_lines else "None provided"

    suggestions: List[Dict[str, Any]] = []
    total = len(target_items)
    t0 = time.time()

    update_task_progress(
        active=True,
        task_id="mem_mapper",
        task_label="Memory Mapper AI Labeling",
        step="INITIALIZING",
        detail=f"Analyzing {total} EEPROM register(s) with {active_model}...",
        current=0,
        total=total,
        percent=5,
        eta_seconds=total * 2,
        model=active_model,
        error="",
    )

    try:
        for idx, item in enumerate(target_items):
            if is_cancel_requested():
                return {"success": False, "cancelled": True, "error": "AI turned off by user.", "suggestions": suggestions}

            addr_hex = str(item.get("addr_hex") or f"{int(item.get('addr', 0)):04X}").upper()
            elapsed = time.time() - t0
            eta = int(((elapsed / idx) if idx > 0 else 2.5) * (total - idx))
            pct = int(10 + 85 * (idx / max(1, total)))

            update_task_progress(
                active=True,
                step="ANALYZING_REGISTER",
                detail=f"Register 0x{addr_hex} ({idx + 1}/{total})",
                current=idx + 1,
                total=total,
                percent=pct,
                eta_seconds=max(0, eta),
                model=active_model,
            )

            prompt = (
                f"You are reverse-engineering EEPROM registers on a {machine_model} espresso machine.\n"
                f"Nearby known registers:\n{ctx_block}\n\n"
                f"Target unknown/changed register:\n"
                f"- Address: 0x{addr_hex}\n"
                f"- Current value: {item.get('val')} (hex 0x{int(item.get('val', 0)):04X})\n"
                f"- Previous value: {item.get('prev_val', 'unknown')}\n"
                f"- Bit flips: {item.get('flips', [])}\n"
                f"- Current status: {item.get('status', 'unknown')}\n\n"
                "Respond in JSON only with keys:\n"
                "\"suggested_name\" (concise string), \"category\" (one of: counters, maintenance, settings, alerts, telemetry, system), "
                "\"unit\" (e.g. \"cups\", \"pulses\", \"°C\", \"flags\", \"\"), \"confidence\" (\"low\"|\"medium\"|\"high\"), "
                "\"reasoning\" (1-2 short sentences)."
            )

            parsed, q_err = _query_llama_json(prompt, active_model)
            if parsed:
                suggestions.append({
                    "addr": item.get("addr"),
                    "addr_hex": addr_hex,
                    "val": item.get("val"),
                    "suggested_name": str(parsed.get("suggested_name") or f"Register 0x{addr_hex}")[:64],
                    "category": str(parsed.get("category") or "settings"),
                    "unit": str(parsed.get("unit") or ""),
                    "confidence": str(parsed.get("confidence") or "low"),
                    "reasoning": str(parsed.get("reasoning") or "Suggested from register delta and nearby memory context."),
                })
            elif q_err and "Cancelled" in q_err:
                return {"success": False, "cancelled": True, "error": q_err, "suggestions": suggestions}

        update_task_progress(active=False, step="COMPLETED", detail=f"Generated {len(suggestions)} register suggestions.", current=total, total=total, percent=100, eta_seconds=0)
        return {"success": True, "model": active_model, "suggestions": suggestions}
    finally:
        _maybe_auto_unload(active_model)
        update_task_progress(active=False)


def analyze_fault_triage(
    telemetry: Dict[str, Any],
    stats_summary: Optional[Dict[str, Any]] = None,
    model: Optional[str] = None,
    lang: str = "en",
) -> Dict[str, Any]:
    """
    Use local Gemma (llama.cpp) to produce a structured technician bench triage summary & check list
    from live machine telemetry and interrogated fault history.
    """
    ok, active_model, err = _resolve_active_model(model)
    if not ok:
        return {"success": False, "error": err}

    is_cs = str(lang).lower().startswith("cs")
    update_task_progress(
        active=True,
        task_id="fault_triage",
        task_label="AI servisní diagnostika" if is_cs else "AI Bench Fault Triage",
        step="ANALYZING_TELEMETRY",
        detail=f"Vyhodnocuji senzory a historii chyb pomocí {active_model}..." if is_cs else f"Evaluating live sensors & fault latch with {active_model}...",
        current=1,
        total=2,
        percent=35,
        eta_seconds=4,
        model=active_model,
        error="",
    )

    try:
        stats_s = stats_summary if isinstance(stats_summary, dict) else {}
        nested_tel = telemetry.get("telemetry") if isinstance(telemetry.get("telemetry"), dict) else {}
        stats_tel = stats_s.get("telemetry") if isinstance(stats_s.get("telemetry"), dict) else {}

        machine_model = stats_s.get("machine_model") or telemetry.get("machine_model") or "Coffee Machine"
        vendor = stats_s.get("vendor") or stats_s.get("manufacturer") or (telemetry.get("capabilities") or {}).get("vendor") or ""

        heater_coffee_c = telemetry.get("heater_coffee_c")
        if heater_coffee_c is None:
            heater_coffee_c = nested_tel.get("heater_coffee_c")
        heater_steam_c = telemetry.get("heater_steam_c")
        if heater_steam_c is None:
            heater_steam_c = nested_tel.get("heater_steam_c")
        flow_rate = telemetry.get("flow_rate_ml_s")
        if flow_rate is None:
            flow_rate = nested_tel.get("flow_rate_ml_s")
        if flow_rate is None:
            flow_rate = telemetry.get("flow_rate_mls")

        switches_list = list(telemetry.get("switches") or [])[:10]
        machine_ready = telemetry.get("machine_ready")
        if machine_ready is None:
            for sw in switches_list:
                if isinstance(sw, dict) and sw.get("id") == "machine_ready":
                    machine_ready = sw.get("ok")
                    break
        readiness = telemetry.get("readiness") or nested_tel.get("machine_state_status") or stats_tel.get("readiness")

        sensor_rails: Dict[str, Any] = {}
        for sens in (telemetry.get("sensors") or []):
            if isinstance(sens, dict) and sens.get("id") in ("rail_5v", "rail_24v", "mains_ac"):
                sensor_rails[sens["id"]] = {
                    "status": sens.get("status"),
                    "ok": sens.get("ok"),
                    "value": sens.get("value"),
                    "unit": sens.get("unit"),
                }

        err_counters = dict(stats_s.get("error_counters") or telemetry.get("error_counters") or {})
        nivona_diag = {
            k: stats_tel[k]
            for k in (
                "ntc_faults",
                "brew_unit_faults",
                "no_heat_faults",
                "motor_valve_faults",
                "system_errors",
                "decalc_counter",
                "water_hardness",
            )
            if k in stats_tel
        }

        compact_ctx: Dict[str, Any] = {
            "vendor": vendor or None,
            "machine_model": machine_model,
            "protocol": telemetry.get("protocol") or stats_s.get("protocol_mode"),
            "readiness": readiness,
            "machine_ready": machine_ready,
            "tb1_temp_c": heater_coffee_c,
            "tb2_temp_c": heater_steam_c,
            "flow_rate_ml_s": flow_rate,
            "bu_pos": telemetry.get("bu_pos") if telemetry.get("bu_pos") is not None else nested_tel.get("bu_encoder_pos"),
            "switches": [
                {"id": s.get("id"), "ok": s.get("ok"), "status": s.get("status")}
                for s in switches_list
                if isinstance(s, dict)
            ],
            "power_rails": sensor_rails or None,
            "error_counters": err_counters or None,
            "eeprom_diag": nivona_diag or None,
            "alerts": (stats_s.get("alerts") or telemetry.get("alerts") or [])[:8],
            "health_score": stats_s.get("health_score"),
            "last_fault_raw": telemetry.get("last_fault_str") or telemetry.get("fault_latch"),
        }
        compact_ctx = {k: v for k, v in compact_ctx.items() if v is not None}

        lang_note = " Write all text values (summary, probable_causes, bench_checks) in natural Czech (čeština)." if is_cs else ""
        prompt = (
            "You are a senior espresso machine bench technician. Analyze this telemetry snapshot and provide practical diagnostic triage.\n"
            f"Telemetry JSON:\n{json.dumps(compact_ctx, ensure_ascii=False)}\n\n"
            "Respond in JSON only with keys:\n"
            "\"summary\" (2-3 sentence diagnosis), "
            "\"urgency\" (\"LOW\"|\"MEDIUM\"|\"HIGH\"), "
            "\"probable_causes\" (array of up to 3 short strings), "
            "\"bench_checks\" (array of up to 4 actionable technician check steps)."
            f"{lang_note}"
        )

        parsed, q_err = _query_llama_json(prompt, active_model)
        if not parsed:
            return {"success": False, "error": q_err or "Failed to generate fault triage."}

        update_task_progress(active=False, step="COMPLETED", detail="Fault triage complete.", current=2, total=2, percent=100, eta_seconds=0)
        return {
            "success": True,
            "model": active_model,
            "triage": {
                "summary": str(parsed.get("summary") or "Telemetry evaluated."),
                "urgency": str(parsed.get("urgency") or "LOW").upper(),
                "probable_causes": [str(x) for x in (parsed.get("probable_causes") or [])[:4]],
                "bench_checks": [str(x) for x in (parsed.get("bench_checks") or [])[:5]],
            },
        }
    finally:
        _maybe_auto_unload(active_model)
        update_task_progress(active=False)


def generate_customer_service_summary(
    summary: Dict[str, Any],
    health_score: int,
    model: Optional[str] = None,
    lang: str = "en",
) -> Dict[str, Any]:
    """
    Generate a concise, jargon-free customer handoff summary for the service inspection certificate.
    """
    ok, active_model, err = _resolve_active_model(model)
    if not ok:
        return {"success": False, "error": err}

    is_cs = str(lang).lower().startswith("cs")
    update_task_progress(
        active=True,
        task_id="service_summary",
        task_label="Zpráva pro zákazníka" if is_cs else "Customer Service Summary",
        step="GENERATING_NOTE",
        detail=f"Píši srozumitelný souhrn pomocí {active_model}..." if is_cs else f"Writing plain-language handoff summary with {active_model}...",
        current=1,
        total=2,
        percent=40,
        eta_seconds=4,
        model=active_model,
        error="",
    )

    try:
        compact = {
            "machine_model": summary.get("machine_model", "Coffee Machine"),
            "total_cups": summary.get("total_cups", 0),
            "health_score": health_score,
            "maintenance": summary.get("maintenance", [])[:6],
            "alerts": summary.get("alerts", [])[:5],
        }
        lang_note = " Write all text values in natural, polite Czech (čeština)." if is_cs else ""
        prompt = (
            "Write a friendly, concise customer service handoff note (no raw hex codes) for an espresso machine inspection certificate, "
            "plus a practical preventive wear-parts checklist based on lifetime cup count and maintenance counters "
            "(e.g. brew unit O-rings/seals >5k cups, drainage valve/ceramic valve seals >10k cups, grinder burrs >15k cups, filter/descaling tablets).\n"
            f"Inspection data:\n{json.dumps(compact, ensure_ascii=False)}\n\n"
            "Respond in JSON only with keys:\n"
            "\"customer_summary\" (3-4 plain-language sentences), "
            "\"recommended_next_service\" (1 short sentence), "
            "\"preventive_parts\" (array of 2-5 concise strings of recommended wear parts or consumables)."
            f"{lang_note}"
        )
        parsed, q_err = _query_llama_json(prompt, active_model)
        if not parsed:
            return {"success": False, "error": q_err or "Failed to generate customer summary."}

        raw_parts = parsed.get("preventive_parts")
        parts_list = [str(p).strip() for p in raw_parts if str(p).strip()][:8] if isinstance(raw_parts, list) else []

        update_task_progress(active=False, step="COMPLETED", detail="Customer summary ready.", current=2, total=2, percent=100, eta_seconds=0)
        return {
            "success": True,
            "model": active_model,
            "customer_summary": str(parsed.get("customer_summary") or ""),
            "recommended_next_service": str(parsed.get("recommended_next_service") or ""),
            "preventive_parts": parts_list,
        }
    finally:
        _maybe_auto_unload(active_model)
        update_task_progress(active=False)


def match_joe_labels_with_ai(
    unmatched_labels: List[str],
    canonical_names: List[str],
    model: Optional[str] = None,
) -> Dict[str, str]:
    """
    Optional AI fallback to translate/match localized J.O.E. beverage or maintenance labels
    to canonical SPECTRA counter names. Returns {original_label: canonical_name}.
    """
    if not unmatched_labels or not canonical_names:
        return {}

    ok, active_model, _ = _resolve_active_model(model)
    if not ok:
        return {}

    items = list(unmatched_labels[:20])
    update_task_progress(
        active=True,
        task_id="joe_match",
        task_label="J.O.E. Cross-Language Matching",
        step="MATCHING_LABELS",
        detail=f"Normalizing {len(items)} localized J.O.E. labels with {active_model}...",
        current=1,
        total=2,
        percent=45,
        eta_seconds=4,
        model=active_model,
        error="",
    )

    try:
        prompt = (
            "Map each localized coffee machine beverage/maintenance label to the closest canonical English name from the candidate list, or empty string if none fits.\n"
            f"Unmatched labels: {json.dumps(items, ensure_ascii=False)}\n"
            f"Canonical candidates: {json.dumps(canonical_names[:40], ensure_ascii=False)}\n"
            "Respond in JSON only with a single key \"mappings\" mapping each unmatched label to a canonical candidate string (or \"\")."
        )
        parsed, _ = _query_llama_json(prompt, active_model)
        raw_map = (parsed or {}).get("mappings")
        out: Dict[str, str] = {}
        if isinstance(raw_map, dict):
            canon_set = set(canonical_names)
            for k, v in raw_map.items():
                if isinstance(k, str) and isinstance(v, str) and v in canon_set:
                    out[k] = v
        update_task_progress(active=False, step="COMPLETED", detail=f"Matched {len(out)} J.O.E. labels.", current=2, total=2, percent=100, eta_seconds=0)
        return out
    finally:
        _maybe_auto_unload(active_model)
        update_task_progress(active=False)


def _parse_eeprom_addr(raw_addr: Any) -> Optional[int]:
    if isinstance(raw_addr, int):
        return raw_addr if raw_addr >= 0 else None
    s = str(raw_addr or "").strip().lower()
    if not s:
        return None
    try:
        return int(s, 16) if s.startswith("0x") or any(c in "abcdef" for c in s) else int(s, 10)
    except ValueError:
        return None


def calibrate_eeprom_offsets_from_joe(
    bundle: Dict[str, Any],
    model: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Use deterministic J.O.E. value correlation + Local Gemma (llama.cpp) disambiguation to produce
    a verified EEPROM offset map for machines whose counters/maintenance are mis-read.

    Every address returned is verified against actual `eeprom_words` so Ollama cannot
    hallucinate invalid offsets.
    """
    ok, active_model, err = _resolve_active_model(model)
    if not ok:
        return {"success": False, "error": err}

    if not isinstance(bundle, dict):
        return {"success": False, "error": "Invalid capture bundle."}

    raw_words = bundle.get("eeprom_words") or {}
    joe_data = bundle.get("joe_ground_truth") or {}
    if not raw_words:
        return {"success": False, "error": "Capture bundle contains no EEPROM words."}
    if not joe_data or (not joe_data.get("products") and not joe_data.get("maintenance") and not joe_data.get("cockpit")):
        return {"success": False, "error": "Attach a valid J.O.E. CSV export first to calibrate EEPROM offsets."}

    eeprom_int: Dict[int, int] = {}
    for k, v in raw_words.items():
        addr_i = _parse_eeprom_addr(k)
        if addr_i is not None and isinstance(v, int):
            eeprom_int[addr_i] = v

    if not eeprom_int:
        return {"success": False, "error": "Failed to parse EEPROM word table from capture bundle."}

    update_task_progress(
        active=True,
        task_id="offset_calibrate",
        task_label="AI EEPROM Offset Calibration",
        step="CORRELATING_JOE",
        detail=f"Cross-referencing J.O.E. counts against {len(eeprom_int)} EEPROM words...",
        current=1,
        total=3,
        percent=20,
        eta_seconds=6,
        model=active_model,
        error="",
    )

    try:
        if is_cancel_requested():
            return {"success": False, "cancelled": True, "error": "Cancelled by user (AI turned off)."}

        import spectra_probe
        correlations = spectra_probe.correlate_with_joe(
            eeprom_int, joe_data, use_ollama=False
        )

        # Build compact non-zero bank context around known counter blocks
        bank_ranges = [
            range(0x0000, 0x0040),
            range(0x00E0, 0x0100),
            range(0x0160, 0x01F0),
            range(0x0330, 0x0350),
        ]
        bank_words = {}
        for r in bank_ranges:
            for a in r:
                if a in eeprom_int and eeprom_int[a] != 0:
                    bank_words[f"0x{a:04X}"] = eeprom_int[a]

        ident = bundle.get("identity") or {}
        gateways = bundle.get("gateways") or {}
        ty_str = str(gateways.get("TY:") or "").replace("ty:", "").replace("TY:", "").strip()
        model_name = str(ident.get("model_name") or joe_data.get("model_name") or "Unknown Jura").strip()
        article_number = str(ident.get("article_number") or "unknown").strip()

        update_task_progress(
            active=True,
            step="AI_DISAMBIGUATION",
            detail=f"Disambiguating candidate EEPROM banks & percentages with {active_model}...",
            current=2,
            total=3,
            percent=55,
            eta_seconds=4,
            model=active_model,
        )

        prompt_ctx = {
            "machine": {"model_name": model_name, "ef_code": ty_str, "article_number": article_number},
            "joe_product_candidates": [
                {
                    "name": p["name"],
                    "joe_count": p["joe_count"],
                    "candidates": p["candidate_addresses"][:8],
                    **({"dual_spout_pair": p["dual_spout_pair"]} if p.get("dual_spout_pair") else {}),
                }
                for p in correlations.get("products", [])[:25]
                if p.get("candidate_addresses") or p.get("dual_spout_pair")
            ],
            "joe_maintenance_candidates": [
                {
                    "name": m["name"],
                    "joe_count": m["joe_count"],
                    "candidates": m["candidate_addresses"][:8],
                }
                for m in correlations.get("maintenance", [])[:12]
                if m.get("candidate_addresses")
            ],
            "joe_cockpit_pct_candidates": [
                {
                    "label": c["label"],
                    "percent_int": c["percent_int"],
                    "candidates": [
                        {
                            "addr": a_hex,
                            "word_hex": f"0x{eeprom_int[_parse_eeprom_addr(a_hex)]:04X}",
                        }
                        for a_hex in c["candidate_addresses"][:6]
                        if _parse_eeprom_addr(a_hex) in eeprom_int
                    ],
                }
                for c in correlations.get("cockpit", [])[:8]
                if c.get("candidate_addresses") and int(c.get("percent_int") or 0) > 0
            ],
            "non_zero_counter_bank_sample": dict(list(bank_words.items())[:80]),
        }

        prompt = (
            "You are calibrating Jura espresso machine EEPROM memory offsets against J.O.E. ground-truth counters.\n"
            "Rules:\n"
            "1. For each product/maintenance item with candidates, pick the SINGLE best hex address belonging to a coherent contiguous bank for this model.\n"
            "2. Do NOT assign the same EEPROM address to two different items unless only 1 candidate exists.\n"
            "3. Set is_double=true for double beverages (e.g. '2 Espressi', '2x Coffee', 'Doppio').\n"
            "4. For cockpit percentages, choose 'byte': 'low' if (word & 0xFF)==percent_int else 'high'.\n"
            f"Input JSON:\n{json.dumps(prompt_ctx, ensure_ascii=False)}\n\n"
            "Respond in JSON only with keys:\n"
            "- \"products\": [{\"name\": str, \"addr\": \"0xXXXX\", \"is_double\": bool, \"reason\": str}]\n"
            "- \"maintenance\": [{\"name\": str, \"addr\": \"0xXXXX\", \"reason\": str}]\n"
            "- \"maintenance_pct\": [{\"name\": str, \"addr\": \"0xXXXX\", \"byte\": \"low\"|\"high\", \"reason\": str}]\n"
            "- \"notes\": short summary string."
        )

        parsed, q_err = _query_llama_json(prompt, active_model, timeout=180.0)
        if q_err and "Cancelled" in q_err:
            return {"success": False, "cancelled": True, "error": q_err}

        update_task_progress(
            active=True,
            step="VERIFYING_OFFSETS",
            detail="Verifying AI-selected addresses against raw EEPROM ground truth...",
            current=3,
            total=3,
            percent=85,
            eta_seconds=1,
            model=active_model,
        )

        ai_prod_map: Dict[str, Dict[str, Any]] = {}
        for item in (parsed or {}).get("products") or []:
            if isinstance(item, dict) and item.get("name"):
                ai_prod_map[str(item["name"]).strip().lower()] = item

        ai_maint_map: Dict[str, Dict[str, Any]] = {}
        for item in (parsed or {}).get("maintenance") or []:
            if isinstance(item, dict) and item.get("name"):
                ai_maint_map[str(item["name"]).strip().lower()] = item

        ai_pct_map: Dict[str, Dict[str, Any]] = {}
        for item in (parsed or {}).get("maintenance_pct") or []:
            if isinstance(item, dict) and item.get("name"):
                ai_pct_map[str(item["name"]).strip().lower()] = item

        used_addrs = set()
        verified_products: List[Dict[str, Any]] = []
        next_prod_code = 1
        for p in correlations.get("products", []):
            pname = str(p["name"])
            joe_cnt = int(p["joe_count"])
            cands = [_parse_eeprom_addr(a) for a in p.get("candidate_addresses", [])]
            cands = [a for a in cands if a is not None and a in eeprom_int]

            # Dual-spout (1x + 2 * 2x == joe_count) verified pair handling
            pair = p.get("dual_spout_pair")
            if isinstance(pair, dict) and pair.get("prefer_over_exact"):
                s_addr = _parse_eeprom_addr(pair.get("single_addr"))
                d_addr = _parse_eeprom_addr(pair.get("double_addr"))
                if (
                    s_addr is not None
                    and d_addr is not None
                    and s_addr in eeprom_int
                    and d_addr in eeprom_int
                    and s_addr != d_addr
                    and s_addr not in used_addrs
                    and d_addr not in used_addrs
                    and (eeprom_int[s_addr] + 2 * eeprom_int[d_addr] == joe_cnt)
                ):
                    s_val = eeprom_int[s_addr]
                    d_val = eeprom_int[d_addr]
                    used_addrs.add(s_addr)
                    used_addrs.add(d_addr)
                    verified_products.append({
                        "code": next_prod_code,
                        "name": pname,
                        "addr": s_addr,
                        "addr_hex": f"0x{s_addr:04X}",
                        "is_double": False,
                        "joe_count": s_val,
                        "eeprom_val": s_val,
                        "verified_exact": True,
                        "confidence": "high",
                        "reason": f"Dual-spout 1x ({s_val} + 2*{d_val} = {joe_cnt} J.O.E.)",
                    })
                    next_prod_code += 1
                    verified_products.append({
                        "code": next_prod_code,
                        "name": f"2 x {pname}",
                        "addr": d_addr,
                        "addr_hex": f"0x{d_addr:04X}",
                        "is_double": True,
                        "joe_count": d_val,
                        "eeprom_val": d_val,
                        "verified_exact": True,
                        "confidence": "high",
                        "reason": f"Dual-spout 2x ({s_val} + 2*{d_val} = {joe_cnt} J.O.E.)",
                    })
                    next_prod_code += 1
                    continue

            if joe_cnt <= 0 or not cands:
                continue

            chosen = None
            ai_choice = ai_prod_map.get(pname.lower())
            reason = "Exact J.O.E. value match"
            if ai_choice:
                ai_addr = _parse_eeprom_addr(ai_choice.get("addr"))
                if ai_addr is not None and ai_addr in eeprom_int:
                    if eeprom_int[ai_addr] == joe_cnt:
                        chosen = ai_addr
                        reason = str(ai_choice.get("reason") or "AI bank-aligned match")

            if chosen is None and cands:
                unused = [a for a in cands if a not in used_addrs]
                chosen = unused[0] if unused else cands[0]

            if chosen is None:
                continue

            used_addrs.add(chosen)
            is_dbl = bool((ai_choice or {}).get("is_double")) or bool(
                re.match(r'^\s*(2\s*x?\s+|doppio\b)', pname, re.IGNORECASE)
            )
            verified_products.append({
                "code": next_prod_code,
                "name": pname,
                "addr": chosen,
                "addr_hex": f"0x{chosen:04X}",
                "is_double": is_dbl,
                "joe_count": joe_cnt,
                "eeprom_val": eeprom_int[chosen],
                "verified_exact": eeprom_int[chosen] == joe_cnt,
                "confidence": "high" if (len(cands) == 1 or ai_choice) else "medium",
                "reason": reason,
            })
            next_prod_code += 1

        verified_maint: List[Dict[str, Any]] = []
        for m in correlations.get("maintenance", []):
            mname = str(m["name"])
            joe_cnt = int(m["joe_count"])
            cands = [_parse_eeprom_addr(a) for a in m.get("candidate_addresses", [])]
            cands = [a for a in cands if a is not None and a in eeprom_int]

            if joe_cnt <= 0 or not cands:
                continue

            chosen = None
            ai_choice = ai_maint_map.get(mname.lower())
            reason = "Exact J.O.E. maintenance match"
            if ai_choice:
                ai_addr = _parse_eeprom_addr(ai_choice.get("addr"))
                if ai_addr is not None and ai_addr in eeprom_int and eeprom_int[ai_addr] == joe_cnt:
                    chosen = ai_addr
                    reason = str(ai_choice.get("reason") or "AI verified maintenance offset")

            if chosen is None and cands:
                unused = [a for a in cands if a not in used_addrs]
                chosen = unused[0] if unused else cands[0]

            if chosen is None:
                continue
            used_addrs.add(chosen)
            verified_maint.append({
                "name": mname,
                "addr": chosen,
                "addr_hex": f"0x{chosen:04X}",
                "joe_count": joe_cnt,
                "eeprom_val": eeprom_int[chosen],
                "verified_exact": eeprom_int[chosen] == joe_cnt,
                "confidence": "high" if (len(cands) == 1 or ai_choice) else "medium",
                "reason": reason,
            })

        verified_pct: List[Dict[str, Any]] = []
        for c in correlations.get("cockpit", []):
            cname = str(c["label"])
            pct_val = int(c["percent_int"])
            cands = [_parse_eeprom_addr(a) for a in c.get("candidate_addresses", [])]
            cands = [a for a in cands if a is not None and a in eeprom_int]

            if pct_val <= 0 or not cands:
                continue

            chosen = None
            chosen_byte = "low"
            ai_choice = ai_pct_map.get(cname.lower())
            if ai_choice:
                ai_addr = _parse_eeprom_addr(ai_choice.get("addr"))
                if ai_addr is not None and ai_addr in eeprom_int:
                    w = eeprom_int[ai_addr]
                    pref_byte = str(ai_choice.get("byte") or "low").lower()
                    if pref_byte == "high" and ((w >> 8) & 0xFF) == pct_val:
                        chosen, chosen_byte = ai_addr, "high"
                    elif (w & 0xFF) == pct_val:
                        chosen, chosen_byte = ai_addr, "low"
                    elif ((w >> 8) & 0xFF) == pct_val:
                        chosen, chosen_byte = ai_addr, "high"

            if chosen is None and cands:
                chosen = cands[0]
                w = eeprom_int[chosen]
                chosen_byte = "low" if (w & 0xFF) == pct_val else "high"

            if chosen is None:
                continue

            verified_pct.append({
                "name": cname,
                "addr": chosen,
                "addr_hex": f"0x{chosen:04X}",
                "byte": chosen_byte,
                "joe_pct": pct_val,
                "eeprom_word_hex": f"0x{eeprom_int[chosen]:04X}",
                "confidence": "high" if (len(cands) == 1 or ai_choice) else "medium",
            })

        override = {
            "source": "ai_joe_calibration",
            "model_used": active_model,
            "ef_code": ty_str,
            "article_number": article_number,
            "model_name": model_name,
            "products": verified_products,
            "maintenance": verified_maint,
            "maintenance_pct": verified_pct,
            "notes": str((parsed or {}).get("notes") or q_err or f"Calibrated {len(verified_products)} beverage and {len(verified_maint)} maintenance offsets against J.O.E. export."),
        }

        update_task_progress(
            active=False,
            step="COMPLETED",
            detail=f"Calibrated {len(verified_products)} beverage + {len(verified_maint)} maintenance offsets.",
            current=3,
            total=3,
            percent=100,
            eta_seconds=0,
        )
        return {
            "success": True,
            "model": active_model,
            "override": override,
            "matched_products": len(verified_products),
            "matched_maintenance": len(verified_maint),
            "matched_pct": len(verified_pct),
            "notes": override["notes"],
        }
    finally:
        _maybe_auto_unload(active_model)
        update_task_progress(active=False)


def _normalize_joe_struct(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize AI/OCR extracted counters and identity fields into canonical spectra_probe J.O.E. dict shape."""
    products: Dict[str, int] = {}
    maintenance: Dict[str, int] = {}
    cockpit: Dict[str, str] = {}
    ident_block = raw.get("identity") if isinstance(raw.get("identity"), dict) else {}

    def _clean_ident(key: str, *aliases: str) -> str:
        for k in (key, *aliases):
            val = raw.get(k) if raw.get(k) is not None else ident_block.get(k)
            s = str(val or "").strip()
            if s and s.lower() not in ("none", "null", "n/a", "unknown", "—"):
                return s
        return ""

    model_name = _clean_ident("model_name", "machine_model", "model", "appliance")
    article_number = _clean_ident("article_number", "model_number", "art_no")
    serial_number = _clean_ident("serial_number", "serial")
    market_region = _clean_ident("market_region", "market", "region", "country")

    def _to_int(v: Any) -> Optional[int]:
        if isinstance(v, bool):
            return None
        if isinstance(v, (int, float)):
            return int(round(v))
        m = re.search(r"-?\d+", str(v or ""))
        return int(m.group(0)) if m else None

    raw_prods = raw.get("products")
    if isinstance(raw_prods, dict):
        for k, v in raw_prods.items():
            cnt = _to_int(v)
            if str(k).strip() and cnt is not None and cnt >= 0:
                products[str(k).strip()] = cnt
    elif isinstance(raw_prods, list):
        for item in raw_prods:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("label") or "").strip()
                cnt = _to_int(item.get("count") if "count" in item else item.get("value"))
                if name and cnt is not None and cnt >= 0:
                    products[name] = cnt

    raw_maint = raw.get("maintenance")
    if isinstance(raw_maint, dict):
        for k, v in raw_maint.items():
            cnt = _to_int(v)
            if str(k).strip() and cnt is not None and cnt >= 0:
                maintenance[str(k).strip()] = cnt
    elif isinstance(raw_maint, list):
        for item in raw_maint:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("label") or "").strip()
                cnt = _to_int(item.get("count") if "count" in item else item.get("value"))
                if name and cnt is not None and cnt >= 0:
                    maintenance[name] = cnt

    raw_cockpit = raw.get("cockpit") if "cockpit" in raw else raw.get("percentages")
    if isinstance(raw_cockpit, dict):
        for k, v in raw_cockpit.items():
            pct = _to_int(v)
            if str(k).strip() and pct is not None and 0 <= pct <= 100:
                cockpit[str(k).strip()] = f"{pct}%"
    elif isinstance(raw_cockpit, list):
        for item in raw_cockpit:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("label") or "").strip()
                pct = _to_int(item.get("percent") if "percent" in item else item.get("value"))
                if name and pct is not None and 0 <= pct <= 100:
                    cockpit[name] = f"{pct}%"

    return {
        "model_name": model_name,
        "article_number": article_number,
        "serial_number": serial_number,
        "market_region": market_region,
        "products": products,
        "maintenance": maintenance,
        "cockpit": cockpit,
    }


def _parse_counters_from_ocr_text(ocr_text: str) -> Dict[str, Any]:
    """Heuristic fallback parser for Tesseract OCR text from J.O.E. / legacy Jura screenshots."""
    products: Dict[str, int] = {}
    maintenance: Dict[str, int] = {}
    cockpit: Dict[str, str] = {}

    maint_kw = ("clean", "decalc", "descal", "filter", "rinse", "milk", "capp", "brew")
    for raw_line in (ocr_text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        pct_m = re.match(r"^(.{2,45}?)[\s:=\-]+(\d{1,3})\s*%$", line)
        if pct_m:
            lbl = pct_m.group(1).strip(" :-•|")
            val = int(pct_m.group(2))
            if lbl and 0 <= val <= 100:
                cockpit[lbl] = f"{val}%"
            continue
        cnt_m = re.match(r"^(.{2,45}?)[\s:=\-]+(\d[\d,\.]{0,8})$", line)
        if cnt_m:
            lbl = cnt_m.group(1).strip(" :-•|")
            val = int(re.sub(r"[^\d]", "", cnt_m.group(2)))
            if not lbl:
                continue
            if any(k in lbl.lower() for k in maint_kw):
                maintenance[lbl] = val
            else:
                products[lbl] = val

    return {
        "model_name": "",
        "article_number": "",
        "serial_number": "",
        "market_region": "",
        "products": products,
        "maintenance": maintenance,
        "cockpit": cockpit,
    }


def _merge_joe_dicts(primary: Dict[str, Any], secondary: Dict[str, Any]) -> Dict[str, Any]:
    """Merge deterministic parsed J.O.E. dict (primary) with AI-extracted metadata/counters (secondary)."""
    out = {
        "model_name": str(primary.get("model_name") or secondary.get("model_name") or "").strip(),
        "article_number": str(primary.get("article_number") or secondary.get("article_number") or "").strip(),
        "serial_number": str(primary.get("serial_number") or secondary.get("serial_number") or "").strip(),
        "market_region": str(primary.get("market_region") or secondary.get("market_region") or "").strip(),
        "products": dict(secondary.get("products") or {}),
        "maintenance": dict(secondary.get("maintenance") or {}),
        "cockpit": dict(secondary.get("cockpit") or {}),
        "total_products": primary.get("total_products"),
        "raw_lines": list(primary.get("raw_lines") or []),
    }
    out["products"].update(primary.get("products") or {})
    out["maintenance"].update(primary.get("maintenance") or {})
    out["cockpit"].update(primary.get("cockpit") or {})
    return out


def extract_joe_from_text_with_ai(
    raw_text: str,
    model: Optional[str] = None,
    current_identity: Optional[Dict[str, str]] = None,
    auto_unload: bool = True,
) -> Dict[str, Any]:
    """
    Use the active Local AI model to parse unstructured `.txt` reports, J.O.E. text
    snippets, or user machine notes into normalized counters plus US/EU machine identity.
    """
    snippet = (raw_text or "").strip()
    if not snippet:
        return {"success": False, "error": "Uploaded text / notes payload is empty."}

    ok, active_model, err = _resolve_active_model(requested_model=model, require_vision=False)
    if not ok:
        return {"success": False, "error": err}

    cur_ident = current_identity if isinstance(current_identity, dict) else {}
    clipped = snippet[:6000]
    prompt = (
        "You are analyzing a diagnostic text file or technician notes from a Jura espresso machine.\n"
        "Hardware telemetry reported so far (may have wrong US vs EU model variant): "
        f"{json.dumps(cur_ident, ensure_ascii=False)}\n\n"
        "Extract machine identity AND any beverage/maintenance counters from the text below.\n"
        "Respond with ONLY valid JSON matching this schema:\n"
        "{\n"
        '  "model_name": "exact Jura model name e.g. Jura E8 (NA) or WE8 (EA), empty if absent",\n'
        '  "article_number": "5-digit article or model number e.g. 15364, empty if absent",\n'
        '  "serial_number": "serial number string, empty if absent",\n'
        '  "market_region": "US, NA, EU, UK, CH, etc. if indicated (e.g. 120V/60Hz -> US), empty if absent",\n'
        '  "products": [{"name": "Espresso", "count": 123}],\n'
        '  "maintenance": [{"name": "Cleanings", "count": 12}],\n'
        '  "cockpit": [{"name": "Filter", "percent": 80}],\n'
        '  "notes": "short extraction summary"\n'
        "}\n"
        "Rules: use integers for counts/percentages; only extract values explicitly supported by the text. "
        "If this is a legacy Jura Statistics report, IGNORE CUSTOMER SETTINGS (recipe ml/sec like '1 Espresso / 150 Water quantity') "
        "and SERVICE INFORMATION error counts; read actual counts from COFFEE PREPARATIONS, WATER/STEAM PREPARATIONS, DESCALINGS, CLEANINGS, OPERATIONAL DATA, and FILTER where the integer count precedes the label (e.g. '1750 Product 1 Cup Espresso:' -> count 1750, NOT 1).\n\n"
        f"TEXT INPUT:\n{clipped}"
    )

    update_task_progress(
        active=True,
        task_id="text_extract",
        task_label="AI Text & Identity Parsing",
        step="Parsing Diagnostic Text & Identity",
        detail=f"Extracting counters and market identity via {active_model}...",
        current=1,
        total=2,
        percent=35,
        eta_seconds=15,
        model=active_model,
        error="",
    )
    try:
        parsed, q_err = _query_llama_json(
            prompt,
            active_model,
            timeout=90.0,
            temperature=0.05,
            num_ctx=4096,
            num_predict=2048,
        )
        if parsed is None:
            return {"success": False, "error": q_err or "Local AI did not return structured JSON from text."}
        norm = _normalize_joe_struct(parsed)
        return {
            "success": True,
            "method": f"ai_text:{active_model}",
            "model": active_model,
            "joe_data": norm,
            "notes": str(parsed.get("notes") or f"Parsed text via {active_model}."),
        }
    finally:
        if auto_unload:
            _maybe_auto_unload(active_model)
        update_task_progress(active=False)


def extract_joe_from_image_with_ai(
    image_b64: str,
    model: Optional[str] = None,
    auto_unload: bool = True,
) -> Dict[str, Any]:
    """
    Extract beverage counters, maintenance cycle counts, and maintenance percentages
    from a J.O.E. or legacy Jura diagnostic screenshot using a vision-capable Local AI
    model (or local Tesseract OCR fallback).
    """
    import base64
    import binascii

    clean_b64 = (image_b64 or "").strip()
    if "," in clean_b64 and clean_b64.lower().startswith("data:"):
        clean_b64 = clean_b64.split(",", 1)[1].strip()
    if not clean_b64:
        return {"success": False, "error": "Empty image payload provided."}
    try:
        base64.b64decode(clean_b64, validate=True)
    except (ValueError, binascii.Error):
        return {"success": False, "error": "Invalid base64 image payload provided."}

    prompt = (
        "You are reading a screenshot from Jura Operating Experience (J.O.E.) or legacy Jura diagnostic software.\n"
        "Extract ALL visible diagnostic counters AND any visible machine identity (US/EU model variant, article number, serial number) and return ONLY valid JSON with exact schema:\n"
        "{\n"
        '  "model_name": "Jura model name if shown, empty if absent",\n'
        '  "article_number": "model/article number if shown, empty if absent",\n'
        '  "serial_number": "serial number if shown, empty if absent",\n'
        '  "market_region": "US, NA, EU, etc. if indicated, empty if absent",\n'
        '  "products": [{"name": "Espresso", "count": 1234}],\n'
        '  "maintenance": [{"name": "Cleanings", "count": 45}],\n'
        '  "cockpit": [{"name": "Filter", "percent": 65}],\n'
        '  "notes": "short summary"\n'
        "}\n"
        "Rules: use integers for counts and percentages; preserve exact counter labels shown on screen."
    )

    ok_vis, vis_model, vis_err = _resolve_active_model(requested_model=model, require_vision=True)
    if ok_vis:
        update_task_progress(
            active=True,
            task_id="image_extract",
            task_label="Screenshot Counter Extraction",
            step="Extracting Counters from Screenshot",
            detail=f"Analyzing image via {vis_model}...",
            current=1,
            total=2,
            percent=40,
            eta_seconds=25,
            model=vis_model,
            error="",
        )
        try:
            parsed, q_err = _query_llama_json(
                prompt,
                vis_model,
                timeout=120.0,
                temperature=0.05,
                images=[clean_b64],
                num_ctx=4096,
                num_predict=2048,
            )
            if parsed is not None:
                norm = _normalize_joe_struct(parsed)
                total_items = len(norm["products"]) + len(norm["maintenance"]) + len(norm["cockpit"])
                if total_items > 0:
                    return {
                        "success": True,
                        "method": f"vision:{vis_model}",
                        "model": vis_model,
                        "joe_data": norm,
                        "notes": str(parsed.get("notes") or f"Extracted {total_items} counters via {vis_model}."),
                    }
                return {
                    "success": False,
                    "error": "Vision model did not find numeric counters in the screenshot.",
                }
            return {"success": False, "error": q_err or "Failed to extract counters from screenshot."}
        finally:
            if auto_unload:
                _maybe_auto_unload(vis_model)
            update_task_progress(active=False)

    # Optional offline Tesseract OCR fallback if installed cleanly on host
    import base64
    import shutil
    import subprocess
    import tempfile

    tess_bin = shutil.which("tesseract")
    if tess_bin:
        try:
            raw_img = base64.b64decode(clean_b64)
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tf.write(raw_img)
                tmp_path = tf.name
            try:
                proc = subprocess.run([tess_bin, tmp_path, "stdout"], capture_output=True, text=True, timeout=20)
                ocr_txt = proc.stdout or ""
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            norm = _parse_counters_from_ocr_text(ocr_txt)
            total_items = len(norm["products"]) + len(norm["maintenance"]) + len(norm["cockpit"])
            if total_items > 0:
                return {
                    "success": True,
                    "method": "ocr:tesseract",
                    "model": "tesseract",
                    "joe_data": norm,
                    "notes": f"Extracted {total_items} counters via Tesseract OCR.",
                }
        except Exception:
            pass

    return {"success": False, "error": vis_err or "Screenshot OCR requires a vision model (e.g. gemma3:4b)."}


def calibrate_offsets_from_upload(
    eeprom_words: Dict[Any, Any],
    file_name: str,
    csv_text: Optional[str] = None,
    image_b64: Optional[str] = None,
    images_b64: Optional[List[str]] = None,
    ty_str: str = "",
    model_name: str = "",
    article_number: str = "",
    current_stats: Optional[Dict[str, Any]] = None,
    model: Optional[str] = None,
    user_notes: Optional[str] = None,
    user_model_name: Optional[str] = None,
    user_article_number: Optional[str] = None,
    user_serial_number: Optional[str] = None,
    user_market_region: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Unified offset & machine-identity calibration from uploaded J.O.E. / Legacy CSV,
    freeform `.txt` export / technician notes, or one/multiple Screenshot/LCD Photos.
    Extracts ground-truth counters and US/EU machine identity via Local AI, correlates
    EEPROM words, verifies addresses, and returns a ready-to-apply override + preview.
    """
    import spectra_probe

    fname = (file_name or "").strip()
    lower = fname.lower()
    image_list: List[str] = []
    if isinstance(images_b64, list):
        image_list.extend(str(img).strip() for img in images_b64 if isinstance(img, str) and img.strip())
    if image_b64 and str(image_b64).strip() and str(image_b64).strip() not in image_list:
        image_list.insert(0, str(image_b64).strip())
    image_list = image_list[:6]
    is_image = bool(image_list) or lower.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp"))
    u_model = str(user_model_name or "").strip()
    u_art = str(user_article_number or "").strip()
    u_serial = str(user_serial_number or "").strip()
    u_market = str(user_market_region or "").strip()
    u_notes = str(user_notes or "").strip()
    hw_serial = str((current_stats or {}).get("serial_number") or "")
    hw_market = str((current_stats or {}).get("country_code") or "")

    extracted_ai_model: Optional[str] = None
    ran_calibration_model: Optional[str] = None
    try:
        if is_image and image_list:
            merged_joe: Optional[Dict[str, Any]] = None
            extraction_source = "vision"
            total_imgs = len(image_list)
            for img_idx, img_payload in enumerate(image_list, start=1):
                if total_imgs > 1:
                    update_task_progress(
                        active=True,
                        task_name="Vision Counter OCR",
                        detail=f"Reading photo {img_idx}/{total_imgs} with Gemma Vision...",
                        percent=min(45, int(10 + (35 * (img_idx - 1) / total_imgs))),
                    )
                ext_res = extract_joe_from_image_with_ai(img_payload, model=model, auto_unload=False)
                if str(ext_res.get("method") or "").startswith("vision:") and ext_res.get("model"):
                    extracted_ai_model = str(ext_res.get("model"))
                if not ext_res.get("success"):
                    if merged_joe is None:
                        return ext_res
                    continue
                extraction_source = ext_res.get("method", "vision")
                merged_joe = ext_res["joe_data"] if merged_joe is None else _merge_joe_dicts(merged_joe, ext_res["joe_data"])
            if merged_joe is None:
                return {"success": False, "error": "No counters could be extracted from the uploaded images."}
            joe_data = merged_joe
            if total_imgs > 1:
                extraction_source = f"{extraction_source} ({total_imgs} images)"
            if u_notes:
                note_parsed = spectra_probe.parse_joe_csv_text(u_notes)
                joe_data = _merge_joe_dicts(joe_data, note_parsed)
        else:
            has_manual_ident = bool(u_model or u_art or u_serial or u_market)
            if csv_text is not None and str(csv_text) != "":
                ok_src, src_err = spectra_probe.validate_calibration_source_text(csv_text, fname)
                if not ok_src and not u_notes and not has_manual_ident:
                    return {"success": False, "error": src_err, "unreadable_source": True}
            elif fname and not u_notes and not has_manual_ident:
                ok_src, src_err = spectra_probe.validate_calibration_source_text("", fname)
                if not ok_src:
                    return {"success": False, "error": src_err, "unreadable_source": True}

            raw_text = spectra_probe._clean_uploaded_text(csv_text or "").strip()
            combined_parts = [p for p in (raw_text, u_notes) if p]
            combined_text = "\n".join(combined_parts).strip()

            if not combined_text and not has_manual_ident:
                return {"success": False, "error": "Source file cannot be read: uploaded file / notes payload is empty.", "unreadable_source": True}

            det_data = spectra_probe.parse_joe_csv_text(combined_text) if combined_text else {
                "model_name": "",
                "article_number": "",
                "serial_number": "",
                "market_region": "",
                "cockpit": {},
                "maintenance": {},
                "products": {},
                "raw_lines": [],
            }
            det_count = (
                len(det_data.get("products", {}))
                + len(det_data.get("maintenance", {}))
                + len(det_data.get("cockpit", {}))
            )
            is_structured_legacy_txt = (
                det_data.get("format") == "legacy_jura_stats_txt"
                and det_count > 0
                and bool(det_data.get("model_name"))
            )
            extraction_source = (
                "legacy_jura_txt"
                if is_structured_legacy_txt
                else ("txt_parser" if lower.endswith(".txt") else "csv_parser")
            )
            joe_data = det_data

            # Run Local AI text extraction for unstructured `.txt`, freeform user notes, incomplete counters, or missing identity.
            # Skip AI text extraction when a structured legacy Jura Statistics `.txt` report was cleanly parsed deterministically.
            should_use_ai_text = bool(combined_text) and (
                bool(u_notes)
                or det_count == 0
                or not det_data.get("model_name")
                or (lower.endswith(".txt") and not is_structured_legacy_txt)
            )
            if should_use_ai_text:
                ai_txt_res = extract_joe_from_text_with_ai(
                    combined_text,
                    model=model,
                    current_identity={
                        "ef_code": ty_str,
                        "model_name": model_name or "",
                        "article_number": article_number or "",
                        "serial_number": hw_serial,
                        "market_region": hw_market,
                    },
                    auto_unload=False,
                )
                if str(ai_txt_res.get("method") or "").startswith("ai_text:") and ai_txt_res.get("model"):
                    extracted_ai_model = str(ai_txt_res.get("model"))
                if ai_txt_res.get("success"):
                    ai_joe = ai_txt_res.get("joe_data") or {}
                    joe_data = _merge_joe_dicts(det_data, ai_joe)
                    ai_items = (
                        len(ai_joe.get("products", {}))
                        + len(ai_joe.get("maintenance", {}))
                        + len(ai_joe.get("cockpit", {}))
                    )
                    if ai_items > 0 or ai_joe.get("model_name") or ai_joe.get("article_number") or ai_joe.get("serial_number"):
                        extraction_source = str(ai_txt_res.get("method") or "ai_text")
                elif det_count == 0 and not has_manual_ident:
                    return ai_txt_res

        total_parsed = (
            len(joe_data.get("products", []))
            + len(joe_data.get("maintenance", []))
            + len(joe_data.get("cockpit", []))
        )

        ai_det_model = str(joe_data.get("model_name") or "").strip()
        ai_det_art = str(joe_data.get("article_number") or "").strip()
        ai_det_serial = str(joe_data.get("serial_number") or "").strip()
        ai_det_market = str(joe_data.get("market_region") or "").strip()

        resolved_model = u_model or ai_det_model or model_name or "Unknown"
        resolved_article = u_art or ai_det_art or article_number or "unknown"
        resolved_serial = u_serial or ai_det_serial or (hw_serial if hw_serial != "N/A" else "")
        resolved_market = u_market or ai_det_market or (hw_market if hw_market != "N/A" else "")
        has_identity_update = bool(
            u_model or u_art or u_serial or u_market or ai_det_model or ai_det_art or ai_det_serial or ai_det_market
        )

        detected_identity = {
            "ef_code": ty_str,
            "model_name": resolved_model,
            "article_number": resolved_article,
            "serial_number": resolved_serial,
            "market_region": resolved_market,
            "ai_detected_model": ai_det_model,
            "ai_detected_article": ai_det_art,
            "ai_detected_serial": ai_det_serial,
            "ai_detected_market": ai_det_market,
        }

        if total_parsed == 0:
            if not has_identity_update:
                return {
                    "success": False,
                    "unreadable_source": True,
                    "error": "Source file cannot be read: no readable diagnostic counters or machine identity details were found. Verify this is a J.O.E. CSV, legacy Jura Statistics .txt, or clear screenshot.",
                }
            # Identity-only override (e.g. user supplied US/EU model name, article #, or serial #)
            override = {
                "source": "ai_identity_override",
                "model_used": model or "manual_or_ai",
                "extraction_source": extraction_source or "identity_input",
                "uploaded_filename": fname or "manual_notes.txt",
                "ef_code": ty_str,
                "model_name": resolved_model,
                "article_number": resolved_article,
                "serial_number": resolved_serial,
                "market_region": resolved_market,
                "identity_only": True,
                "products": [],
                "maintenance": [],
                "maintenance_pct": [],
                "notes": f"Machine identity updated to {resolved_model} (Article {resolved_article}).",
            }
            return {
                "success": True,
                "model": model or "identity_override",
                "extraction_source": override["extraction_source"],
                "detected_identity": detected_identity,
                "joe_summary": {
                    "products_found": 0,
                    "maintenance_found": 0,
                    "cockpit_found": 0,
                    "sample_products": [],
                    "sample_maintenance": [],
                },
                "override": override,
                "preview_before": {
                    "total_preps": (current_stats or {}).get("total_preps"),
                    "products": (current_stats or {}).get("products", []),
                    "maintenance": (current_stats or {}).get("maintenance_counters", {}),
                } if isinstance(current_stats, dict) else {},
                "preview_after": {
                    "total_preps": (current_stats or {}).get("total_preps"),
                    "products": (current_stats or {}).get("products", []),
                    "maintenance_counters": (current_stats or {}).get("maintenance_counters", {}),
                    "maintenance_pct": {},
                } if isinstance(current_stats, dict) else {},
                "matched_products": 0,
                "matched_maintenance": 0,
                "matched_pct": 0,
                "notes": override["notes"],
            }

        # Reject trivial-only extractions (e.g. LLM misreading "1 Espresso" / "0 Filter" from settings)
        has_nontrivial_counter = any(
            isinstance(v, int) and v > 1 for v in (joe_data.get("products") or {}).values()
        ) or any(
            isinstance(v, int) and v > 1 for v in (joe_data.get("maintenance") or {}).values()
        ) or any(
            int(re.sub(r"[^\d]", "", str(v)) or 0) > 0 for v in (joe_data.get("cockpit") or {}).values()
        )
        if total_parsed > 0 and not has_nontrivial_counter and not has_manual_ident:
            return {
                "success": False,
                "unreadable_source": True,
                "error": (
                    "Source file could not be reliably read: only trivial counter values (0 or 1) were found. "
                    "Verify the uploaded file is an uncorrupted J.O.E. CSV, legacy Jura Statistics .txt, or clear screenshot."
                ),
            }

        cal_warnings: List[str] = []
        serial_mismatch = False
        hw_sn_clean = hw_serial.strip()
        file_sn_clean = ai_det_serial.strip()
        if (
            hw_sn_clean.isdigit()
            and len(hw_sn_clean) >= 12
            and file_sn_clean.isdigit()
            and len(file_sn_clean) >= 12
            and hw_sn_clean != file_sn_clean
        ):
            serial_mismatch = True
            cal_warnings.append(
                f"Serial number mismatch: uploaded file is for {file_sn_clean}, "
                f"but the connected machine reports {hw_sn_clean}. Verify you uploaded the report for this machine."
            )

        bundle = {
            "identity": {
                "ef_code": ty_str,
                "model_name": resolved_model,
                "article_number": resolved_article,
                "serial_number": resolved_serial,
                "market_region": resolved_market,
            },
            "gateways": {
                "TY:": ty_str,
            },
            "eeprom_words": eeprom_words,
            "joe_ground_truth": joe_data,
        }

        cal = calibrate_eeprom_offsets_from_joe(bundle, model=model)
        if cal.get("model"):
            ran_calibration_model = str(cal.get("model"))
        if not cal.get("success"):
            return cal
    finally:
        if extracted_ai_model and extracted_ai_model != ran_calibration_model:
            _maybe_auto_unload(extracted_ai_model)
            update_task_progress(active=False)

    override = cal["override"]
    override["extraction_source"] = extraction_source
    override["uploaded_filename"] = fname or "notes.txt"
    override["model_name"] = resolved_model
    override["article_number"] = resolved_article
    override["serial_number"] = resolved_serial
    override["market_region"] = resolved_market

    eeprom_int: Dict[int, int] = {}
    for k, v in (eeprom_words or {}).items():
        ak = _parse_eeprom_addr(k)
        if ak is not None:
            try:
                eeprom_int[ak] = int(v)
            except Exception:
                pass

    before_counters = {}
    if isinstance(current_stats, dict):
        before_counters = {
            "total_preps": current_stats.get("total_preparations", current_stats.get("total_preps")),
            "products": current_stats.get("beverages", current_stats.get("products", [])),
            "maintenance": current_stats.get("maintenance", current_stats.get("maintenance_counters", {})),
        }

    # Build pure After preview directly from calibrated offsets & verified EEPROM words
    after_products = []
    after_total = 0
    for p in override.get("products") or []:
        addr_i = _parse_eeprom_addr(p.get("addr"))
        val = eeprom_int.get(addr_i, p.get("eeprom_val", 0)) if addr_i is not None else p.get("eeprom_val", 0)
        after_total += int(val or 0)
        after_products.append({
            "name": p.get("name", "Product"),
            "addr_hex": p.get("addr_hex") or (f"0x{addr_i:04X}" if addr_i is not None else ""),
            "count": int(val or 0),
            "joe_count": p.get("joe_count"),
        })

    after_maint = {}
    for m in override.get("maintenance") or []:
        addr_i = _parse_eeprom_addr(m.get("addr"))
        val = eeprom_int.get(addr_i, m.get("eeprom_val", 0)) if addr_i is not None else m.get("eeprom_val", 0)
        after_maint[str(m.get("name", "Maintenance"))] = {
            "count": int(val or 0),
            "addr_hex": m.get("addr_hex") or (f"0x{addr_i:04X}" if addr_i is not None else ""),
            "joe_count": m.get("joe_count"),
        }

    after_pct = {}
    for pc in override.get("maintenance_pct") or []:
        after_pct[str(pc.get("name", "Level"))] = {
            "percent": pc.get("joe_pct"),
            "addr_hex": pc.get("addr_hex", ""),
            "byte": pc.get("byte", "low"),
        }

    simulated = {
        "total_preps": after_total,
        "products": after_products,
        "maintenance_counters": after_maint,
        "maintenance_pct": after_pct,
    }

    return {
        "success": True,
        "model": cal.get("model"),
        "extraction_source": extraction_source,
        "detected_identity": detected_identity,
        "warnings": cal_warnings,
        "serial_mismatch": serial_mismatch,
        "joe_data": joe_data,
        "joe_summary": {
            "products_found": len(joe_data.get("products", {})),
            "maintenance_found": len(joe_data.get("maintenance", {})),
            "cockpit_found": len(joe_data.get("cockpit", {})),
            "sample_products": [{"name": k, "count": v} for k, v in list((joe_data.get("products") or {}).items())[:8]],
            "sample_maintenance": [{"name": k, "count": v} for k, v in list((joe_data.get("maintenance") or {}).items())[:8]],
        },
        "override": override,
        "preview_before": before_counters,
        "preview_after": simulated,
        "matched_products": cal.get("matched_products", 0),
        "matched_maintenance": cal.get("matched_maintenance", 0),
        "matched_pct": cal.get("matched_pct", 0),
        "eeprom_words_scanned": len(eeprom_int),
        "notes": cal.get("notes", ""),
    }


def analyze_telemetry_anomalies(
    samples: List[Dict[str, Any]],
    sensors: Optional[Dict[str, Any]] = None,
    alerts: Optional[List[Any]] = None,
    model_family: str = "",
    ef_code: str = "",
    model: Optional[str] = None,
    lang: str = "en",
) -> Dict[str, Any]:
    """Analyze live oscilloscope / HZ: / AS: telemetry curves for heating, flow, or valve anomalies."""
    ok, active_model, err = _resolve_active_model(model)
    if not ok:
        return {"success": False, "error": err}

    is_cs = str(lang).lower().startswith("cs")
    update_task_progress(
        active=True,
        task_id="telemetry_anomaly",
        task_label="Analýza telemetrie" if is_cs else "Telemetry Curve Analysis",
        step="ANALYZING_CURVE",
        detail=f"Analyzing live sensor curves with {active_model}...",
        current=1,
        total=2,
        percent=45,
        eta_seconds=5,
        model=active_model,
        error="",
    )
    try:
        compact = {
            "machine": model_family or "Coffee Machine",
            "ef_code": ef_code or "",
            "samples": (samples or [])[-40:],
            "latest_sensors": sensors or {},
            "alerts": (alerts or [])[:8],
        }
        lang_note = " Write all descriptions and recommendations in concise Czech (čeština)." if is_cs else ""
        prompt = (
            "You are an expert Jura/Nivona/Kalerm espresso machine diagnostic engineer.\n"
            "Analyze these live oscilloscope/sensor telemetry samples (thermoblock temperatures, flowmeter pulses, NTC shunt, switches).\n"
            "Identify heating lag/scaling, erratic flowmeter readings, thermal runaway, or stuck switches. If nominal, report status='NOMINAL'.\n"
            f"Telemetry:\n{json.dumps(compact, ensure_ascii=False)}\n\n"
            "Respond in JSON only with keys:\n"
            "\"status\" ('NOMINAL' | 'WARNING' | 'CRITICAL'), "
            "\"summary\" (2 concise sentences), "
            "\"anomalies\" (array of objects: {\"component\", \"severity\", \"observation\", \"likely_cause\", \"next_step\"})."
            f"{lang_note}"
        )
        parsed, q_err = _query_llama_json(prompt, active_model, temperature=0.1, num_predict=2048)
        if not parsed:
            return {"success": False, "error": q_err or "Failed to analyze telemetry curves."}
        anoms = parsed.get("anomalies") if isinstance(parsed.get("anomalies"), list) else []
        update_task_progress(active=False, step="COMPLETED", detail="Telemetry analysis complete.", current=2, total=2, percent=100, eta_seconds=0)
        return {
            "success": True,
            "model": active_model,
            "status": str(parsed.get("status") or "NOMINAL").upper(),
            "summary": str(parsed.get("summary") or ""),
            "anomalies": anoms[:10],
        }
    finally:
        _maybe_auto_unload(active_model)
        update_task_progress(active=False)


def explain_eeprom_diff(
    diff_entries: List[Dict[str, Any]],
    user_action: str = "",
    model_family: str = "",
    ef_code: str = "",
    model: Optional[str] = None,
    lang: str = "en",
) -> Dict[str, Any]:
    """Guided live differential bench assistant: explain changed EEPROM registers after a physical action."""
    ok, active_model, err = _resolve_active_model(model)
    if not ok:
        return {"success": False, "error": err}

    if not diff_entries:
        return {"success": False, "error": "No EEPROM register changes provided to explain."}

    is_cs = str(lang).lower().startswith("cs")
    update_task_progress(
        active=True,
        task_id="explain_diff",
        task_label="Vysvětlení EEPROM diffu" if is_cs else "EEPROM Diff Assistant",
        step="EXPLAINING_DIFF",
        detail=f"Analyzing {len(diff_entries)} changed registers with {active_model}...",
        current=1,
        total=2,
        percent=45,
        eta_seconds=5,
        model=active_model,
        error="",
    )
    try:
        compact = {
            "machine": model_family or "Coffee Machine",
            "ef_code": ef_code or "",
            "user_action": (user_action or "Unspecified machine action").strip()[:240],
            "changed_registers": diff_entries[:40],
        }
        lang_note = " Write all explanations in concise Czech (čeština)." if is_cs else ""
        prompt = (
            "You are a Jura/Nivona/Kalerm embedded EEPROM reverse-engineering assistant.\n"
            "Given the technician's physical action and the resulting EEPROM register deltas, explain what each changed register likely represents "
            "(e.g. 1x/2x drink counter, grinder seconds, brew-group puck counter, cleaning/rinse counter, rolling checksum).\n"
            f"Diff context:\n{json.dumps(compact, ensure_ascii=False)}\n\n"
            "Respond in JSON only with keys:\n"
            "\"summary\" (2 concise sentences), "
            "\"hypotheses\" (array of objects: {\"addr\", \"likely_name\", \"confidence\" ('HIGH'|'MEDIUM'|'LOW'), \"reason\"})."
            f"{lang_note}"
        )
        parsed, q_err = _query_llama_json(prompt, active_model, temperature=0.1, num_predict=2048)
        if not parsed:
            return {"success": False, "error": q_err or "Failed to explain EEPROM diff."}
        hyps = parsed.get("hypotheses") if isinstance(parsed.get("hypotheses"), list) else []
        update_task_progress(active=False, step="COMPLETED", detail="Diff explanation ready.", current=2, total=2, percent=100, eta_seconds=0)
        return {
            "success": True,
            "model": active_model,
            "summary": str(parsed.get("summary") or ""),
            "hypotheses": hyps[:30],
        }
    finally:
        _maybe_auto_unload(active_model)
        update_task_progress(active=False)


def analyze_workshop_photo(
    image_b64: str,
    mode: str = "auto",
    model_family: str = "",
    ef_code: str = "",
    model: Optional[str] = None,
    lang: str = "en",
) -> Dict[str, Any]:
    """Visual triage via Gemma 3/4 Vision: read type-plate stickers, on-screen error codes, or PCB/service connectors."""
    if not image_b64 or not str(image_b64).strip():
        return {"success": False, "error": "No photo provided for visual triage."}

    ok, active_model, err = _resolve_active_model(model, require_vision=True)
    if not ok:
        return {"success": False, "error": err or "Visual photo triage requires a Gemma Vision model (e.g. gemma4:e2b or gemma3:4b)."}

    raw_b64 = str(image_b64).strip()
    if raw_b64.lower().startswith("data:"):
        if not re.match(r"^data:image/(png|jpeg|jpg|webp);base64,", raw_b64, re.IGNORECASE):
            return {"success": False, "error": "Unsupported photo format. Upload a PNG, JPEG, or WebP image."}
        raw_b64 = raw_b64.split(",", 1)[1].strip()
    try:
        decoded_img = base64.b64decode(raw_b64, validate=True)
        if not decoded_img or len(decoded_img) > 10 * 1024 * 1024:
            return {"success": False, "error": "Photo is empty or exceeds the 10 MiB safety limit."}
    except Exception:
        return {"success": False, "error": "Invalid base64 image payload."}

    is_cs = str(lang).lower().startswith("cs")
    safe_mode = str(mode or "auto").strip().lower()
    if safe_mode not in ("auto", "type_plate", "error_screen", "pcb_connector"):
        safe_mode = "auto"

    update_task_progress(
        active=True,
        task_id="visual_triage",
        task_label="Vizuální diagnostika" if is_cs else "Workshop Visual Triage",
        step="VISION_ANALYSIS",
        detail=f"Inspecting photo ({safe_mode}) with {active_model}...",
        current=1,
        total=2,
        percent=40,
        eta_seconds=10,
        model=active_model,
        error="",
    )
    try:
        lang_note = " Write summary and recommended_actions in concise Czech (čeština)." if is_cs else ""
        prompt = (
            f"You are an espresso machine hardware technician inspecting a workshop photo (mode={safe_mode}, machine={model_family or 'unknown'}, ef={ef_code or 'unknown'}).\n"
            "1. If it is a type-plate/rating label, extract model_name, article_number, serial_number, voltage/power.\n"
            "2. If it is a machine screen showing an error or status, transcribe the exact text and diagnose the hardware cause.\n"
            "3. If it is a PCB or diagnostic/service connector, identify visible markings, pin-1 indicator, and inspection checks.\n"
            "Respond in JSON only with keys:\n"
            "\"detected_type\" ('type_plate' | 'error_screen' | 'pcb_connector' | 'other'), "
            "\"extracted_identity\" (object with optional keys: model_name, article_number, serial_number, voltage), "
            "\"transcription\" (exact key text visible in photo), "
            "\"summary\" (2-3 concise sentences), "
            "\"recommended_actions\" (array of 2-4 concise technician steps)."
            f"{lang_note}"
        )
        parsed, q_err = _query_llama_json(
            prompt,
            active_model,
            temperature=0.1,
            images=[raw_b64],
            num_ctx=4096,
            num_predict=2048,
            timeout=120.0,
        )
        if not parsed:
            return {"success": False, "error": q_err or "Visual triage returned no structured output."}
        actions = parsed.get("recommended_actions") if isinstance(parsed.get("recommended_actions"), list) else []
        ident = parsed.get("extracted_identity") if isinstance(parsed.get("extracted_identity"), dict) else {}
        update_task_progress(active=False, step="COMPLETED", detail="Visual triage complete.", current=2, total=2, percent=100, eta_seconds=0)
        return {
            "success": True,
            "model": active_model,
            "detected_type": str(parsed.get("detected_type") or safe_mode),
            "extracted_identity": ident,
            "transcription": str(parsed.get("transcription") or ""),
            "summary": str(parsed.get("summary") or ""),
            "recommended_actions": [str(a).strip() for a in actions if str(a).strip()][:6],
        }
    finally:
        _maybe_auto_unload(active_model)
        update_task_progress(active=False)


def search_machines_natural_language(
    query: str,
    machines: List[Dict[str, Any]],
    model: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Safely translate a natural-language fleet query into structured read-only filter predicates
    evaluated deterministically in Python (never executes LLM-generated SQL).
    """
    q_clean = str(query or "").strip()
    if not q_clean:
        return {"success": True, "filters": {}, "matches": machines, "explanation": "Showing all machines."}

    ok, active_model, err = _resolve_active_model(model)
    if not ok:
        return {"success": False, "error": err}

    update_task_progress(
        active=True,
        task_id="nl_machine_search",
        task_label="AI Fleet Search",
        step="PARSING_QUERY",
        detail=f"Translating search query with {active_model}...",
        current=1,
        total=2,
        percent=45,
        eta_seconds=3,
        model=active_model,
        error="",
    )
    try:
        prompt = (
            "Translate this coffee-machine service fleet search query into safe read-only JSON filter predicates.\n"
            f"Query: {json.dumps(q_clean, ensure_ascii=False)}\n\n"
            "Respond in JSON only with optional keys:\n"
            "\"model_contains\" (string or null), "
            "\"ef_contains\" (string or null), "
            "\"serial_contains\" (string or null), "
            "\"min_cups\" (integer or null), "
            "\"max_cups\" (integer or null), "
            "\"has_alerts\" (boolean or null), "
            "\"sort_by\" ('cups_desc' | 'cups_asc' | 'recent' | null), "
            "\"explanation\" (1 short sentence)."
        )
        parsed, q_err = _query_llama_json(prompt, active_model, temperature=0.05, num_predict=512, allow_reasoning=False)
        if not parsed:
            return {"success": False, "error": q_err or "Failed to parse natural-language search query."}

        model_sub = str(parsed.get("model_contains") or "").strip().lower()
        ef_sub = str(parsed.get("ef_contains") or "").strip().lower()
        serial_sub = str(parsed.get("serial_contains") or "").strip().lower()
        min_cups = parsed.get("min_cups")
        max_cups = parsed.get("max_cups")
        has_alerts = parsed.get("has_alerts")
        sort_by = str(parsed.get("sort_by") or "").strip().lower()

        try:
            min_cups = int(min_cups) if min_cups is not None else None
        except Exception:
            min_cups = None
        try:
            max_cups = int(max_cups) if max_cups is not None else None
        except Exception:
            max_cups = None

        matched: List[Dict[str, Any]] = []
        for m in machines or []:
            if not isinstance(m, dict):
                continue
            m_model = str(m.get("machine_model") or m.get("model_name") or m.get("model") or "").lower()
            m_ef = str(m.get("ef_code") or m.get("firmware_string") or "").lower()
            m_ser = str(m.get("serial_number") or "").lower()
            try:
                m_cups = int(m.get("total_cups") or m.get("total_preparations") or 0)
            except Exception:
                m_cups = 0
            m_alerts = m.get("alerts") or []

            if model_sub and model_sub not in m_model:
                continue
            if ef_sub and ef_sub not in m_ef:
                continue
            if serial_sub and serial_sub not in m_ser:
                continue
            if min_cups is not None and m_cups < min_cups:
                continue
            if max_cups is not None and m_cups > max_cups:
                continue
            if has_alerts is True and not m_alerts:
                continue
            if has_alerts is False and m_alerts:
                continue
            matched.append(m)

        if sort_by == "cups_desc":
            matched.sort(key=lambda x: int(x.get("total_cups") or x.get("total_preparations") or 0), reverse=True)
        elif sort_by == "cups_asc":
            matched.sort(key=lambda x: int(x.get("total_cups") or x.get("total_preparations") or 0))

        filters_out = {
            "model_contains": model_sub or None,
            "ef_contains": ef_sub or None,
            "serial_contains": serial_sub or None,
            "min_cups": min_cups,
            "max_cups": max_cups,
            "has_alerts": has_alerts if isinstance(has_alerts, bool) else None,
            "sort_by": sort_by or None,
        }
        update_task_progress(active=False, step="COMPLETED", detail="Fleet search complete.", current=2, total=2, percent=100, eta_seconds=0)
        return {
            "success": True,
            "model": active_model,
            "filters": filters_out,
            "matches": matched,
            "count": len(matched),
            "explanation": str(parsed.get("explanation") or f"Matched {len(matched)} machine(s)."),
        }
    finally:
        _maybe_auto_unload(active_model)
        update_task_progress(active=False)


def plan_guided_probe(
    machine_model: str = "Coffee Machine",
    ef_code: str = "",
    existing_sensor_map: Optional[Dict[str, Any]] = None,
    available_components: Optional[List[Dict[str, Any]]] = None,
    model: Optional[str] = None,
    lang: str = "en",
    vendor: str = "",
    protocol: str = "",
) -> Dict[str, Any]:
    """
    Optional local AI co-pilot: prioritize and tailor the Guided Hardware Probe
    component checklist for the connected coffee machine.
    """
    ok, active_model, err = _resolve_active_model(model)
    if not ok:
        return {"success": False, "error": err, "recommended_order": [], "hints": {}}

    comp_ids = [str(c.get("id") or "") for c in (available_components or []) if c.get("id")]
    already_mapped = sorted((existing_sensor_map or {}).keys())
    lang_hint = "Write bench_hints in Czech (cs)." if str(lang).lower().startswith("cs") else "Write bench_hints in English."

    update_task_progress(
        active=True,
        task_id="guided_probe_plan",
        task_label="Guided Probe AI Planner",
        step="PLANNING",
        detail=f"Tailoring probe checklist for {machine_model or ef_code}...",
        current=1,
        total=2,
        percent=35,
        eta_seconds=4,
        model=active_model,
        error="",
    )

    try:
        eff_vendor = str(vendor or "").strip()
        if not eff_vendor:
            low_m = str(machine_model or "").lower()
            if "nivona" in low_m or "nicr" in low_m or "nivo" in low_m:
                eff_vendor = "Nivona"
            elif "kalerm" in low_m or "lamanti-kl" in low_m:
                eff_vendor = "Kalerm"
            elif "jetinno" in low_m or "lamanti-jn" in low_m:
                eff_vendor = "Jetinno"
            elif "jura" in low_m:
                eff_vendor = "Jura"
            else:
                eff_vendor = "automatic coffee"
        proto_str = str(protocol or "").strip()
        proto_line = f"Active protocol: {proto_str}.\n" if proto_str else ""
        prompt = (
            f"You are an {eff_vendor} espresso machine bench diagnostics engineer.\n"
            f"Connected machine: {machine_model or 'Unknown'} (EF: {ef_code or 'unknown'}).\n"
            f"{proto_line}"
            f"Available component IDs to probe: {comp_ids}.\n"
            f"Already mapped/verified component IDs: {already_mapped}.\n"
            f"{lang_hint}\n"
            "Return JSON ONLY with keys:\n"
            "- \"recommended_order\": array of component IDs (from the available list) ordered by diagnostic priority (unmapped high-value sensors first).\n"
            "- \"likely_not_tracked\": array of component IDs this machine likely does NOT track electronically.\n"
            "- \"bench_hints\": object mapping component_id -> concise 1-sentence physical bench tip.\n"
            "- \"summary\": 1 short sentence explaining the plan."
        )
        parsed, q_err = _query_llama_json(prompt, active_model)
        if not parsed:
            return {"success": False, "error": q_err or "AI returned empty probe plan.", "recommended_order": [], "hints": {}}

        valid_set = set(comp_ids)
        rec_order = [str(x) for x in (parsed.get("recommended_order") or []) if str(x) in valid_set]
        for cid in comp_ids:
            if cid not in rec_order:
                rec_order.append(cid)
        likely_nt = [str(x) for x in (parsed.get("likely_not_tracked") or []) if str(x) in valid_set]
        raw_hints = parsed.get("bench_hints") if isinstance(parsed.get("bench_hints"), dict) else {}
        hints = {str(k): str(v)[:180] for k, v in raw_hints.items() if str(k) in valid_set and v}

        update_task_progress(active=False, step="COMPLETED", detail="Probe checklist tailored.", current=2, total=2, percent=100, eta_seconds=0)
        return {
            "success": True,
            "model": active_model,
            "recommended_order": rec_order,
            "likely_not_tracked": likely_nt,
            "hints": hints,
            "summary": str(parsed.get("summary") or "")[:240],
        }
    finally:
        _maybe_auto_unload(active_model)
        update_task_progress(active=False)


def analyze_probe_candidates(
    component_id: str,
    component_label: str,
    candidates: List[Dict[str, Any]],
    machine_model: str = "Coffee Machine",
    ef_code: str = "",
    model: Optional[str] = None,
    lang: str = "en",
    vendor: str = "",
    protocol: str = "",
) -> Dict[str, Any]:
    """
    Optional local AI co-pilot: interpret deterministic multi-cycle probe candidates,
    distinguish primary raw switch inputs from debounced state/fault flags,
    and flag possible polarity inversion or coupled switches.
    """
    ok, active_model, err = _resolve_active_model(model)
    if not ok:
        return {"success": False, "error": err}

    cands = list((candidates or [])[:8])
    if not cands:
        return {"success": False, "error": "No probe candidates supplied for AI analysis."}

    lines = []
    for idx, c in enumerate(cands):
        if c.get("kind") == "analog_threshold":
            lines.append(
                f"[{idx}] ANALOG {c.get('field')} ({c.get('command')}): rest_mean={c.get('rest_mean')} -> "
                f"actuated_mean={c.get('actuated_mean')}, thresh={c.get('threshold')} ({c.get('direction')}), "
                f"consistency={c.get('consistency')}"
            )
        else:
            lines.append(
                f"[{idx}] DIGITAL {c.get('field')}.b{c.get('bit')} ({c.get('command')}, source={c.get('source')}): "
                f"rest={c.get('present_value')} -> actuated={c.get('actuated_value')}, "
                f"consistency={c.get('consistency')} ({c.get('matched_cycles')}/{c.get('total_cycles')} cycles)"
            )

    lang_hint = "Write explanation and coupling_warning in Czech (cs)." if str(lang).lower().startswith("cs") else "Write explanation and coupling_warning in English."

    update_task_progress(
        active=True,
        task_id="guided_probe_analyze",
        task_label="Guided Probe AI Signal Analysis",
        step="ANALYZING",
        detail=f"Disambiguating {len(cands)} signal candidate(s) for {component_label}...",
        current=1,
        total=2,
        percent=40,
        eta_seconds=4,
        model=active_model,
        error="",
    )

    try:
        is_efsp = "efsp" in str(protocol or "").lower() or any(
            any(tok in f"{c.get('command', '')} {c.get('field', '')}".upper() for tok in ("SMA", "SMI", "EFSP"))
            for c in cands
        )
        if is_efsp:
            proto_ctx = (
                "Protocol context (Nivona / Eugster EFSP Binary): SMA <ch> = ReadAnalogIO 16-bit ADC channels "
                "(e.g. A1=Thermoblock NTC 0.1°C, A10=5V rail, A11=24V bus, A12=Mains AC); "
                "SMI <ch> = ReadDigitalIO 1-bit switch channels (1=OK/Seated/Closed, 0=Open/Missing); "
                "SER <blk> = 256-byte EEPROM blocks."
            )
        else:
            proto_ctx = (
                "Protocol context: IC: = raw MCU digital input lines; HZ: = firmware operational state/debounced switches; "
                "CS: = component/actuator status; RE:0028 = hardware fault latch; AS: = optical IR ADC; EE_* = EEPROM latch word."
            )
        vendor_prefix = f"{vendor.strip()} " if str(vendor or "").strip() else ""
        prompt = (
            f"You are analyzing deterministic multi-cycle hardware switch probe results on a {vendor_prefix}{machine_model} (EF: {ef_code or 'unknown'}).\n"
            f"Component physically actuated: {component_label} ({component_id}).\n"
            f"Locked signal candidates:\n" + "\n".join(lines) + "\n\n"
            f"{proto_ctx}\n"
            f"{lang_hint}\n"
            "Respond in JSON ONLY with keys:\n"
            "- \"primary_index\": integer index (0..N-1) of the best primary sensor signal to save.\n"
            "- \"likely_inverted\": boolean (true if the polarity looks inverted/active-low worth double-checking).\n"
            "- \"coupling_warning\": short string warning if this switch is likely shared/coupled with another component (or empty string).\n"
            "- \"confidence\": \"low\" | \"medium\" | \"high\".\n"
            "- \"explanation\": 2 concise sentences explaining primary vs secondary signals."
        )
        parsed, q_err = _query_llama_json(prompt, active_model)
        if not parsed:
            return {"success": False, "error": q_err or "AI returned empty signal analysis."}

        try:
            p_idx = int(parsed.get("primary_index", 0))
        except (ValueError, TypeError):
            p_idx = 0
        p_idx = max(0, min(p_idx, len(cands) - 1))

        conf = str(parsed.get("confidence") or "medium").strip().lower()
        if conf not in ("low", "medium", "high"):
            conf = "medium"

        update_task_progress(active=False, step="COMPLETED", detail="Signal analysis complete.", current=2, total=2, percent=100, eta_seconds=0)
        return {
            "success": True,
            "model": active_model,
            "primary_index": p_idx,
            "likely_inverted": bool(parsed.get("likely_inverted", False)),
            "coupling_warning": str(parsed.get("coupling_warning") or "")[:220],
            "confidence": conf,
            "explanation": str(parsed.get("explanation") or "")[:500],
        }
    finally:
        _maybe_auto_unload(active_model)
        update_task_progress(active=False)
