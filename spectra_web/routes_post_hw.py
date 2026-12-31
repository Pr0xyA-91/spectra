#!/usr/bin/env python3
"""SPECTRA Web Server POST handlers for hardware commands, mapper, HMI, and app lifecycle."""

import os
import re
import sys
import copy
import time
import json
import uuid
import threading
from typing import Dict, Any, Optional

import serial_io
import stats_collector as sc
import profiles_db
import spectra_probe
import report_archive
from version import __version__, __build__, __edition__

from spectra_web import state as _wstate
from spectra_web.state import (
    PROJECT_DIR,
    _session_lock,
    _cache_lock,
    _capture_cache_lock,
    _cached_captures,
    _written_capture_paths,
    _debug_log_lock,
    _debug_log_buffer,
    _shutdown_callbacks,
    cleanup_resources,
    long_hardware_operation,
    touch_heartbeat,
)
from spectra_web.security import (
    _approve_hmi_path,
    _is_allowed_hmi_path,
    build_export_filename,
    invalidate_debug_ai_cache,
    is_valid_port,
    log_debug_event,
    sanitize_filename_prefix,
)
from spectra_web.prefs import (
    reset_custom_sensor_mappings,
    load_custom_sensor_mappings,
    save_custom_sensor_mapping,
)
from spectra_web.sensors import (
    _canonical_port,
    _get_or_create_mapper,
    serialize_register_entry,
)


class PostHardwareRoutesMixin:
    """Hardware, mapper, HMI, and app-lifecycle POST handlers."""

    def _post_hw_and_mapper(self, url, data: Dict[str, Any]) -> bool:
        # 0. API: Full Interrogation & Statistics (POST) & Mapper Sweep (POST)
        if url.path == "/api/stats":
            port = str(data.get("port", "") or "").strip()
            self._handle_stats_request(port)
            return True

        if url.path == "/api/mapper/sweep":
            port = str(data.get("port", "") or "").strip()
            block_param = str(data.get("block", "all") or "all").strip()
            self._handle_mapper_sweep_request(port, block_param)
            return True

        if url.path == "/api/session/confirm_model":
            from spectra_web.sensors import compute_advisor_health

            art = str(data.get("article_number") or "").strip()
            ef = str(data.get("ef_code") or "").strip()
            model_fam = str(data.get("model_family") or "").strip()
            if not (art or ef or model_fam):
                self._send_json({"success": False, "error": "Provide article_number, ef_code, or model_family"})
                return True

            with _session_lock:
                sess = _wstate._active_session
                if sess is None:
                    self._send_json({"success": False, "error": "No active interrogation session"})
                    return True
                from spectra_engine import SpectraSession
                is_spectra_sess = isinstance(sess, SpectraSession) or (
                    getattr(sess, "telemetry", None) is not None and not isinstance(getattr(sess, "telemetry", None), dict)
                )
                target_ef = ef or getattr(sess, "raw_model_str", "") or getattr(sess, "ef_code", "")
                new_profile = profiles_db.find_profile(target_ef, article_number=art or None)
                sess.profile = new_profile
                resolved_fam = model_fam or str(new_profile.get("model_family") or getattr(sess, "model_family", "") or "")

                if is_spectra_sess:
                    ident_obj = getattr(sess, "identification", None)
                    if ident_obj is not None:
                        if resolved_fam:
                            ident_obj.model = resolved_fam
                        if art:
                            ident_obj.article_number = art
                        if ef:
                            ident_obj.firmware_version = ef
                    telem_obj = getattr(sess, "telemetry", None)
                    if telem_obj is not None and not isinstance(telem_obj, dict):
                        if resolved_fam:
                            telem_obj.model = resolved_fam
                        if getattr(telem_obj, "identification", None) is not None:
                            if resolved_fam:
                                telem_obj.identification.model = resolved_fam
                            if art:
                                telem_obj.identification.article_number = art
                            if ef:
                                telem_obj.identification.firmware_version = ef
                        if isinstance(getattr(telem_obj, "operational_metrics", None), dict):
                            if art:
                                telem_obj.operational_metrics["article_number"] = art
                    sess.detection_source = "user_confirmed"
                    sess.detection_confidence = "high"
                    updated_stats = sess.get_structured_summary()
                    if not isinstance(updated_stats, dict) or not updated_stats:
                        updated_stats = copy.deepcopy(_wstate._last_stats_cache) if isinstance(_wstate._last_stats_cache, dict) else {}
                        if resolved_fam:
                            updated_stats["machine_model"] = resolved_fam
                            updated_stats["appliance_type"] = resolved_fam
                    if art and isinstance(updated_stats, dict):
                        updated_stats["article_number"] = art
                    if ef and isinstance(updated_stats, dict):
                        updated_stats["ef_code"] = ef
                    if isinstance(updated_stats, dict):
                        updated_stats["detection_source"] = "user_confirmed"
                        updated_stats["detection_confidence"] = "high"
                else:
                    if resolved_fam:
                        sess.model_family = resolved_fam
                    if art:
                        sess.telemetry["article_number"] = art
                        sess.telemetry["appliance_type"] = str(new_profile.get("appliance_type") or f"{art} {sess.model_family}").strip()
                    elif resolved_fam:
                        sess.telemetry["appliance_type"] = resolved_fam
                    sess.detection_source = "user_confirmed"
                    sess.detection_confidence = "high"
                    if getattr(sess, "last_eeprom", None) and hasattr(sess, "apply_local_offset_override"):
                        sess.apply_local_offset_override(sess.last_eeprom, article_num=art or sess.telemetry.get("article_number"))
                    updated_stats = sess.get_structured_summary()

                score, cards = compute_advisor_health(updated_stats, updated_stats.get("live_sensors") or {})
                updated_stats["health_score"] = score
                updated_stats["advisor_cards"] = cards
                with _cache_lock:
                    _wstate._last_stats_cache = updated_stats

            self._send_json({"success": True, "updated_stats": updated_stats})
            return True

        if url.path == "/api/session/disconnect":
            clear_cache = bool(data.get("clear_cache", True))
            acquired = _session_lock.acquire(timeout=0.4)
            if not acquired:
                # A wedged serial read (e.g. unplugged USB adapter) may be holding _session_lock.
                # Best-effort close the active session to unblock the serial fd, then retry briefly.
                wedged_sess = _wstate._active_session
                if wedged_sess is not None:
                    try:
                        wedged_sess.close()
                    except Exception:
                        pass
                acquired = _session_lock.acquire(timeout=0.6)
            if not acquired:
                self._send_json(
                    {
                        "success": False,
                        "error": "Session busy; disconnect signal sent, retry shortly",
                    },
                    status=409,
                )
                return True
            try:
                prev_port = _wstate._current_port
                if _wstate._active_session is not None:
                    try:
                        _wstate._active_session.close()
                    except Exception:
                        pass
                    _wstate._active_session = None
                _wstate._mapper_engine = None
                _wstate._guided_probe_session = None
                _wstate._consecutive_sensor_errors = 0
                with _cache_lock:
                    _wstate._current_port = ""
                    _wstate._last_sensor_payload = None
                    if clear_cache:
                        _wstate._last_stats_cache = None
            finally:
                _session_lock.release()

            self._send_json({
                "success": True,
                "disconnected": True,
                "previous_port": prev_port,
                "cache_cleared": clear_cache,
                "forced": False,
            })
            return True

        # 1. API: Raw Command Injection (Safe prefixes or hex)
        if url.path == "/api/command":
            port = str(data.get("port", "") or "").strip()
            raw_cmd = data.get("cmd", "")

            if not port or not is_valid_port(port):
                self._send_json({"error": "Invalid serial port", "success": False})
                return True
            if not isinstance(raw_cmd, str) or not raw_cmd.strip():
                self._send_json({"error": "No command specified", "success": False})
                return True
            if any(ord(ch) < 0x20 or ord(ch) >= 0x7F for ch in raw_cmd) or len(raw_cmd) > 64:
                self._send_json({
                    "error": "Refusing command: control characters, newlines, NUL bytes, or length > 64 are forbidden.",
                    "success": False,
                })
                return True

            cmd_stripped = raw_cmd.strip()
            cmd_upper = cmd_stripped.upper()
            is_nsp_cmd = (
                cmd_upper.startswith("NSP:")
                or cmd_upper in ("SVE", "SF", "SEL", "SEQ", "SEG", "SRE")
                or bool(re.match(r"^(?:SER|SMA|SMI|SMF|SMS|SEA)(?:\s+|:|\(|$)", cmd_upper))
            )

            norm_port = _canonical_port(port)
            with _session_lock:
                try:
                    sess_obj = (
                        _wstate._active_session
                        if (_wstate._active_session is not None and _canonical_port(_wstate._current_port) == norm_port)
                        else None
                    )
                    active_conn = (
                        sess_obj.conn
                        if (sess_obj is not None and sess_obj.conn is not None and sess_obj.conn.is_open)
                        else None
                    )
                    owns_conn = False
                    conn_obj = active_conn
                    if conn_obj is None:
                        conn_obj = serial_io.JuraSerialConnection(norm_port)
                        owns_conn = True

                    nsp_payload = None
                    try:
                        is_nivona = (
                            str(getattr(conn_obj, "_detected_vendor", "") or "").strip().lower() == "nivona"
                            or str(getattr(conn_obj, "demo_vendor", "") or "").strip().lower() == "nivona"
                            or str(getattr(sess_obj, "detected_vendor", "") or "").strip().lower() == "nivona"
                        )

                        if is_nivona and not is_nsp_cmd:
                            self._send_json(
                                {
                                    "error": (
                                        f"Refusing Jura ASCII/wire command '{cmd_stripped}' on active Nivona session. "
                                        "Nivona Serial uses read-only commands: SVE, SF, SEL, SEQ, SEG, SRE, "
                                        "SER <blk>, SMA <ch>, SMI <ch>, SMF <ch>, SMS <ch>, SEA <idType>."
                                    ),
                                    "success": False,
                                },
                                status=400,
                            )
                            return True

                        if is_nsp_cmd:
                            if "&" in cmd_stripped or ";" in cmd_stripped:
                                self._send_json(
                                    {
                                        "error": f"Refusing command '{cmd_stripped}': multi-command delimiter is forbidden.",
                                        "success": False,
                                    },
                                    status=400,
                                )
                                return True
                            from drivers.nivona.driver import NivonaDriver
                            try:
                                niv_drv = NivonaDriver()
                                if getattr(conn_obj, "is_ble", False):
                                    nsp_res = niv_drv.ble_query_readonly(conn_obj, cmd_stripped)
                                else:
                                    nsp_res = niv_drv.nivona_query_readonly(conn_obj, cmd_stripped)
                            except (PermissionError, ValueError) as nsp_err:
                                self._send_json(
                                    {
                                        "error": f"Refusing Nivona serial command '{cmd_stripped}': {nsp_err}",
                                        "success": False,
                                    },
                                    status=400,
                                )
                                return True
                            cmd = cmd_stripped
                            if isinstance(nsp_res, dict):
                                nsp_payload = nsp_res
                                if not nsp_res.get("ok"):
                                    resp = "[NO_REPLY]"
                                elif "program_version" in nsp_res:
                                    resp = f"nsp:SVE {nsp_res.get('program_version') or ''}".strip()
                                elif "model_id" in nsp_res:
                                    resp = f"nsp:SF {nsp_res.get('model_id') or ''}".strip()
                                elif "serial_number" in nsp_res:
                                    resp = f"nsp:SEL {nsp_res.get('serial_number') or ''}".strip()
                                elif "pcb_serial" in nsp_res:
                                    resp = f"nsp:SEQ {nsp_res.get('pcb_serial') or ''}".strip()
                                elif "d0" in nsp_res and "d1" in nsp_res:
                                    resp = f"nsp:SEG D0=0x{int(nsp_res['d0']):02X} D1=0x{int(nsp_res['d1']):02X}"
                                elif "identification_ascii" in nsp_res:
                                    id_txt = nsp_res.get("identification_ascii") or nsp_res.get("raw_hex", "")[:32]
                                    resp = f"nsp:SEA({nsp_res.get('id_type')}) {id_txt}".strip()
                                elif "text" in nsp_res and str(nsp_res.get("cmd", "")).startswith("SMS"):
                                    resp = f"nsp:SMS({nsp_res.get('channel')}) {nsp_res.get('text') or ''}".strip()
                                elif "block_hex" in nsp_res:
                                    blk_hex = str(nsp_res.get("block_hex") or "")
                                    preview = blk_hex[:32] + ("..." if len(blk_hex) > 32 else "")
                                    tag = "SRE" if nsp_res.get("legacy") else f"SER({nsp_res.get('block')})"
                                    resp = f"nsp:{tag} [{nsp_res.get('byte_count', 0)}B] {preview}"
                                elif "decoded_value" in nsp_res:
                                    resp = (
                                        f"nsp:SMA({nsp_res.get('channel')}) "
                                        f"{nsp_res.get('decoded_value')} {nsp_res.get('unit', '')} "
                                        f"({nsp_res.get('label', '')})"
                                    ).strip()
                                elif "state" in nsp_res:
                                    op_tag = str(nsp_res.get("cmd", "SMI")).split()[0]
                                    resp = (
                                        f"nsp:{op_tag}({nsp_res.get('channel')}) "
                                        f"{nsp_res.get('state')} ({nsp_res.get('label', '')})"
                                    ).strip()
                                else:
                                    resp = json.dumps(nsp_res, ensure_ascii=False)
                            else:
                                resp = str(nsp_res) if nsp_res else "[NO_REPLY]"
                        else:
                            try:
                                cmd = serial_io.validate_readonly_command(raw_cmd)
                            except PermissionError as pe:
                                self._send_json({
                                    "error": f"Refusing command '{cmd_stripped}': {pe}",
                                    "success": False,
                                })
                                return True
                            jura_cmd_upper = cmd.upper()
                            if cmd.startswith("@"):
                                enc_key = 0x42 if jura_cmd_upper.startswith("@TF") else 0x20
                                resp = conn_obj.query_encrypted(cmd + "\r\n", key=enc_key, timeout=1.2)
                            else:
                                resp = conn_obj.query_ascii(cmd, timeout=1.2)
                    finally:
                        if owns_conn and conn_obj is not None:
                            try:
                                conn_obj.close()
                            except Exception:
                                pass

                    out_payload: Dict[str, Any] = {
                        "success": True,
                        "cmd": cmd,
                        "response": resp or "[NO_REPLY]",
                        "timestamp": time.strftime("%H:%M:%S")
                    }
                    if nsp_payload is not None:
                        out_payload["nivona_serial"] = nsp_payload
                    self._send_json(out_payload)
                except Exception as e:
                    self._send_json({"error": str(e), "success": False})
            return True

        # 1b. API: Diagnostic Hardware Dump Bundle Capture
        if url.path == "/api/export_capture":
            cached_id = str(data.get("capture_id") or "").strip()
            port = str(data.get("port") or "").strip()
            joe_csv = str(data.get("joe_csv") or "").strip()
            prefix = str(data.get("prefix") or "")
            save_dialog = bool(data.get("save_dialog", False))
            use_ollama = bool(data.get("use_ollama", False))
            ollama_model = data.get("model")

            try:
                bundle = None
                capture_id = ""
                if cached_id:
                    with _capture_cache_lock:
                        if cached_id in _cached_captures:
                            capture_id = cached_id
                            bundle = _cached_captures[cached_id]

                if bundle is None:
                    if not port or not is_valid_port(port):
                        self._send_json({"error": "Invalid or missing serial port", "success": False})
                        return True

                    norm_port = _canonical_port(port)
                    joe_data = spectra_probe.parse_joe_csv_text(joe_csv) if joe_csv else {}
                    with long_hardware_operation(), _session_lock:
                        safe_conn = _wstate._active_session.conn if (_wstate._active_session and _canonical_port(_wstate._current_port) == norm_port and _wstate._active_session.conn and _wstate._active_session.conn.is_open) else None
                        owns = False
                        if safe_conn is None:
                            safe_conn = serial_io.JuraSerialConnection(norm_port)
                            owns = True
                        try:
                            bundle = spectra_probe.capture_machine_bundle(
                                safe_conn,
                                joe_data=joe_data,
                                on_progress=lambda *_a: touch_heartbeat(),
                                use_ollama=False,
                            )
                        finally:
                            if owns:
                                safe_conn.close()

                    if use_ollama and joe_data and isinstance(bundle, dict):
                        raw_words = bundle.get("eeprom_words") or {}
                        eeprom_int = {}
                        for k_hex, w_val in raw_words.items():
                            try:
                                addr_i = int(str(k_hex), 16) if str(k_hex).lower().startswith("0x") else int(k_hex)
                                eeprom_int[addr_i] = int(w_val)
                            except Exception:
                                pass
                        bundle["correlations"] = spectra_probe.correlate_with_joe(
                            eeprom_int,
                            joe_data,
                            use_ollama=True,
                            ollama_model=ollama_model,
                        )

                    if isinstance(bundle, dict) and isinstance(bundle.get("metadata"), dict) and bundle["metadata"].get("port"):
                        from spectra_engine import redact_ble_mac
                        bundle["metadata"]["port"] = redact_ble_mac(str(bundle["metadata"]["port"]))

                    capture_id = uuid.uuid4().hex[:12]
                    with _capture_cache_lock:
                        _cached_captures[capture_id] = bundle
                        # Keep max 20 captures in memory
                        if len(_cached_captures) > 20:
                            oldest_k = next(iter(_cached_captures))
                            _cached_captures.pop(oldest_k, None)

                timestamp = time.strftime("%Y%m%d_%H%M%S")
                filename = build_export_filename(
                    "capture",
                    bundle.get("identity", {}).get("model_name") or "appliance",
                    timestamp,
                    "json",
                    prefix=prefix,
                )

                try:
                    c_ident = bundle.get("identity") or {}
                    c_vendor = (
                        c_ident.get("manufacturer")
                        or c_ident.get("vendor")
                        or bundle.get("vendor")
                        or bundle.get("manufacturer")
                        or (getattr(_wstate._active_session, "detected_vendor", None) if _wstate._active_session else None)
                        or "Jura"
                    )
                    report_archive.archive_report_async(
                        report_type="capture",
                        content=json.dumps(bundle, indent=2, ensure_ascii=False),
                        ext="json",
                        ticket_prefix=sanitize_filename_prefix(prefix),
                        manufacturer=str(c_vendor),
                        model_name=str(c_ident.get("model_name") or ""),
                        ef_code=str(c_ident.get("ef_code") or ""),
                        article_number=str(c_ident.get("article_number") or ""),
                        serial_number=str(c_ident.get("serial_number") or ""),
                        filename=filename,
                    )
                except Exception:
                    pass

                if save_dialog:
                    try:
                        import hmi_inspector
                        try:
                            saved_path = hmi_inspector.prompt_save_file_dialog(
                                default_filename=filename,
                                title="Save Full Hardware Diagnostic Dump Bundle"
                            )
                        except getattr(hmi_inspector, "DialogUnavailableError", RuntimeError) as due:
                            self._send_json({
                                "success": False,
                                "dialog_unavailable": True,
                                "error": f"Native file dialog unavailable: {due}",
                                "capture_id": capture_id,
                                "filename": filename,
                                "bundle": bundle
                            })
                            return True

                        if not saved_path:
                            self._send_json({
                                "success": False,
                                "cancelled": True,
                                "message": "Save cancelled by user.",
                                "capture_id": capture_id,
                                "filename": filename,
                                "bundle": bundle
                            })
                            return True

                        if os.path.islink(saved_path):
                            raise OSError("Refusing to overwrite symlink destination")
                        import tempfile
                        save_dir = os.path.dirname(os.path.abspath(saved_path)) or "."
                        tmp_fd, tmp_path = tempfile.mkstemp(prefix=".spectra_cap_", suffix=".tmp", dir=save_dir)
                        try:
                            with os.fdopen(tmp_fd, "w", encoding="utf-8", newline="") as f:
                                json.dump(bundle, f, indent=2, ensure_ascii=False)
                            os.replace(tmp_path, saved_path)
                        except Exception:
                            try:
                                os.remove(tmp_path)
                            except OSError:
                                pass
                            raise
                        with _capture_cache_lock:
                            real_saved = os.path.realpath(saved_path)
                            if real_saved not in _written_capture_paths:
                                _written_capture_paths.append(real_saved)
                        self._send_json({
                            "success": True,
                            "saved_path": saved_path,
                            "filename": os.path.basename(saved_path),
                            "capture_id": capture_id,
                            "bundle": bundle
                        })
                    except Exception as write_err:
                        self._send_json({
                            "error": f"Failed to save file: {write_err}",
                            "success": False,
                            "capture_id": capture_id,
                            "filename": filename,
                            "bundle": bundle
                        })
                    return True

                self._send_json({
                    "success": True,
                    "capture_id": capture_id,
                    "filename": filename,
                    "bundle": bundle
                })
            except Exception as e:
                self._send_json({"error": str(e), "success": False})
            return True

        # 2. API: Set Optical Bean Sensor Threshold
        elif url.path == "/api/set_threshold":
            try:
                val = int(data.get("threshold", 115))
                new_t = sc.set_optical_bean_threshold(val, save=True)
                self._send_json({"success": True, "threshold": new_t, "calib": sc.get_optical_bean_calibration()})
            except (ValueError, TypeError) as e:
                self._send_json({"success": False, "error": f"Invalid threshold value: {e}"}, status=400)
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 3. API: Reset Optical Bean Sensor Threshold
        elif url.path == "/api/reset_threshold":
            try:
                new_t = sc.reset_optical_bean_threshold(save=True)
                self._send_json({"success": True, "threshold": new_t, "calib": sc.get_optical_bean_calibration()})
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 4. API: Capture Baseline Reference [DEV ONLY]
        elif url.path == "/api/mapper/baseline":
            try:
                port = str(data.get("port", "") or "").strip()
                with _session_lock:
                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"error": err, "success": False})
                        return True
                    snap = mapper.capture_baseline()
                    summary = mapper.get_summary_stats()
                    self._send_json({
                        "success": True,
                        "timestamp": snap.timestamp,
                        "summary": summary
                    })
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 5. API: Map Register to Model Spec [DEV ONLY]
        elif url.path == "/api/mapper/map_register":
            try:
                port = str(data.get("port", "") or "").strip()
                addr = int(data.get("addr", 0))
                name = str(data.get("name", "")).strip()
                desc = str(data.get("desc", "")).strip()
                category = str(data.get("category", "settings")).strip()
                unit = str(data.get("unit", "")).strip()
                status = str(data.get("status", "mapped")).strip()

                with _session_lock:
                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"error": err, "success": False})
                        return True
                    ok, msg = mapper.map_register(addr, name, desc, category, unit, status)
                    self._send_json({
                        "success": ok,
                        "message": msg,
                        "summary": mapper.get_summary_stats(),
                        "registers": [serialize_register_entry(r) for r in mapper.classified_registers]
                    })
            except (ValueError, TypeError) as e:
                self._send_json({"success": False, "error": f"Invalid register payload: {e}"}, status=400)
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 6. API: Map Sensor Field [DEV ONLY]
        elif url.path == "/api/mapper/map_sensor_field":
            try:
                field_key = str(data.get("key", "")).strip()
                if not field_key:
                    self._send_json({"error": "No sensor field key specified", "success": False}, status=400)
                    return True
                ok = save_custom_sensor_mapping(field_key, {
                    "name": str(data.get("name", "")).strip(),
                    "category": str(data.get("category", "General")).strip(),
                    "unit": str(data.get("unit", "")).strip(),
                    "scale": float(data.get("scale", 1.0)),
                    "desc": str(data.get("desc", "")).strip(),
                })
                self._send_json({
                    "success": ok,
                    "mappings": load_custom_sensor_mappings(),
                    "message": f"Saved custom mapping for {field_key}"
                })
            except (ValueError, TypeError) as e:
                self._send_json({"success": False, "error": f"Invalid sensor field payload: {e}"}, status=400)
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 7. API: Reset Custom Sensor Mappings to Defaults [DEV ONLY]
        elif url.path == "/api/mapper/reset_sensor_mappings":
            try:
                reset_custom_sensor_mappings()
                self._send_json({
                    "success": True,
                    "mappings": load_custom_sensor_mappings(),
                    "message": "Reset sensor mappings to defaults"
                })
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 8. API: Guided Hardware Probe — Start Session
        elif url.path == "/api/mapper/probe/start":
            try:
                from spectra_mapper.guided_probe import GuidedProbeSession, DEFAULT_LATCH_EEPROM_ADDRS
                port = str(data.get("port", "") or "").strip()
                component_id = str(data.get("component_id", "") or "").strip()
                custom_label = str(data.get("custom_label", "") or "").strip()
                cycles = int(data.get("cycles", 3))
                include_eeprom_latch = bool(data.get("include_eeprom_latch", False))
                raw_block = data.get("eeprom_block")
                raw_addrs = data.get("eeprom_addrs")

                eeprom_addrs = None
                if isinstance(raw_addrs, list) and raw_addrs:
                    eeprom_addrs = [int(a, 16) if isinstance(a, str) else int(a) for a in raw_addrs[:16]]
                elif raw_block is not None and str(raw_block).strip() != "":
                    blk = int(raw_block)
                    if 0 <= blk < 64:
                        eeprom_addrs = list(range(blk * 16, blk * 16 + 16))
                elif include_eeprom_latch:
                    eeprom_addrs = list(DEFAULT_LATCH_EEPROM_ADDRS)

                if not component_id:
                    self._send_json({"success": False, "error": "component_id is required"}, status=400)
                    return True

                with _session_lock:
                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"success": False, "error": err})
                        return True
                    if not getattr(mapper, "ef_code", "") or mapper.ef_code == "UNKNOWN":
                        try:
                            mapper.refresh_identity()
                        except Exception:
                            pass
                    sess = GuidedProbeSession(
                        component_id=component_id,
                        custom_label=custom_label,
                        target_cycles=cycles,
                        include_eeprom_latch=include_eeprom_latch,
                        eeprom_addrs=eeprom_addrs,
                    )
                    _wstate._guided_probe_session = sess
                    self._send_json({
                        "success": True,
                        "session": sess.to_status_dict(),
                        "ef_code": getattr(mapper, "ef_code", ""),
                        "model_name": getattr(mapper, "model_name", ""),
                    })
            except (ValueError, TypeError) as e:
                self._send_json({"success": False, "error": f"Invalid probe start payload: {e}"}, status=400)
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 9. API: Guided Hardware Probe — Idle Noise Floor Calibration
        elif url.path == "/api/mapper/probe/calibrate_noise":
            try:
                from spectra_mapper.guided_probe import extract_probe_signals
                port = str(data.get("port", "") or "").strip()
                sample_count = max(2, min(6, int(data.get("samples", 4))))
                with long_hardware_operation(), _session_lock:
                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"success": False, "error": err})
                        return True
                    sess = _wstate._guided_probe_session
                    if sess is None:
                        self._send_json({"success": False, "error": "No active guided probe session."}, status=400)
                        return True
                    samples = []
                    for i in range(sample_count):
                        snap = extract_probe_signals(
                            mapper,
                            include_eeprom_latch=sess.include_eeprom_latch,
                            eeprom_addrs=sess.eeprom_addrs,
                        )
                        samples.append(snap)
                        if i < sample_count - 1:
                            time.sleep(0.18)
                    cal = sess.calibrate_noise(samples)
                    self._send_json({
                        "success": True,
                        "calibration": cal,
                        "session": sess.to_status_dict(),
                    })
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 10. API: Guided Hardware Probe — Live Activity Poll
        elif url.path == "/api/mapper/probe/poll":
            try:
                from spectra_mapper.guided_probe import extract_probe_signals
                port = str(data.get("port", "") or "").strip()
                with _session_lock:
                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"success": False, "error": err})
                        return True
                    sess = _wstate._guided_probe_session
                    if sess is None:
                        self._send_json({"success": False, "error": "No active guided probe session."}, status=400)
                        return True
                    snap = extract_probe_signals(
                        mapper,
                        include_eeprom_latch=sess.include_eeprom_latch,
                        eeprom_addrs=sess.eeprom_addrs,
                    )
                    activity = sess.compute_live_activity(snap)
                    self._send_json({
                        "success": True,
                        "activity": activity,
                        "expected_phase": sess.expected_phase,
                        "raw_frames": snap.get("raw_frames", {}),
                    })
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 11. API: Guided Hardware Probe — Capture Actuate / Restore State
        elif url.path == "/api/mapper/probe/capture":
            try:
                from spectra_mapper.guided_probe import extract_probe_signals
                port = str(data.get("port", "") or "").strip()
                phase = str(data.get("phase", "") or "").strip().lower()
                with _session_lock:
                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"success": False, "error": err})
                        return True
                    sess = _wstate._guided_probe_session
                    if sess is None:
                        self._send_json({"success": False, "error": "No active guided probe session."}, status=400)
                        return True
                    if not phase:
                        phase = sess.expected_phase
                    snap = extract_probe_signals(
                        mapper,
                        include_eeprom_latch=sess.include_eeprom_latch,
                        eeprom_addrs=sess.eeprom_addrs,
                    )
                    res = sess.record_capture(phase, snap)
                    self._send_json({
                        "success": True,
                        **res,
                        "session": sess.to_status_dict(),
                    })
            except ValueError as e:
                self._send_json({"success": False, "error": str(e)}, status=400)
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 12. API: Guided Hardware Probe — Mark Skipped or Not Tracked
        elif url.path == "/api/mapper/probe/mark":
            try:
                from spectra_mapper.guided_probe import build_not_tracked_entry, sanitize_component_id
                port = str(data.get("port", "") or "").strip()
                component_id = sanitize_component_id(data.get("component_id", ""))
                label = str(data.get("label", "") or "").strip()
                status = str(data.get("status", "") or "").strip().lower()
                notes = str(data.get("notes", "") or "").strip()

                if status not in ("skipped", "not_tracked"):
                    self._send_json({"success": False, "error": "status must be 'skipped' or 'not_tracked'"}, status=400)
                    return True

                with _session_lock:
                    if status == "skipped":
                        if _wstate._guided_probe_session and _wstate._guided_probe_session.component_id == component_id:
                            _wstate._guided_probe_session = None
                        self._send_json({"success": True, "status": "skipped", "component_id": component_id})
                        return True

                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"success": False, "error": err})
                        return True
                    entry = build_not_tracked_entry(component_id, label=label, notes=notes)
                    ok, msg, eff_map = mapper.save_sensor_map_entry(component_id, entry)
                    if _wstate._guided_probe_session and _wstate._guided_probe_session.component_id == component_id:
                        _wstate._guided_probe_session = None
                    self._send_json({
                        "success": ok,
                        "status": "not_tracked",
                        "component_id": component_id,
                        "message": msg,
                        "sensor_map": eff_map,
                    })
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 13. API: Guided Hardware Probe — Save Verified Mapping
        elif url.path == "/api/mapper/probe/save":
            try:
                from spectra_mapper.guided_probe import build_sensor_map_entry
                port = str(data.get("port", "") or "").strip()
                cand_idx = int(data.get("candidate_index", 0))
                invert = bool(data.get("invert_polarity", False))
                notes = str(data.get("notes", "") or "").strip()
                live_tested = bool(data.get("live_tested", True))

                with _session_lock:
                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"success": False, "error": err})
                        return True
                    sess = _wstate._guided_probe_session
                    if sess is None or not sess.candidates:
                        self._send_json({"success": False, "error": "No verified probe candidates to save."}, status=400)
                        return True
                    idx = max(0, min(cand_idx, len(sess.candidates) - 1))
                    primary = sess.candidates[idx]
                    secondaries = [c for i, c in enumerate(sess.candidates) if i != idx][:5]
                    entry = build_sensor_map_entry(
                        component_id=sess.component_id,
                        label=sess.label,
                        primary_candidate=primary,
                        secondary_candidates=secondaries,
                        invert_polarity=invert,
                        verified_cycles=len(sess.cycles) or sess.target_cycles,
                        live_tested=live_tested,
                        notes=notes,
                    )
                    ok, msg, eff_map = mapper.save_sensor_map_entry(sess.component_id, entry)
                    self._send_json({
                        "success": ok,
                        "component_id": sess.component_id,
                        "entry": entry,
                        "message": msg,
                        "sensor_map": eff_map,
                    })
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 14. API: Guided Hardware Probe — Contribute Verified Sensor Map to Public Community Repo
        elif url.path == "/api/mapper/probe/contribute":
            try:
                import datetime
                import version as _ver

                port = str(data.get("port", "") or "").strip()
                ef_code = str(data.get("ef_code", "") or "").strip()
                article_number = str(data.get("article_number", "") or "").strip()
                model_name = str(data.get("model_name", "") or "").strip()
                sensor_map = data.get("sensor_map") if isinstance(data.get("sensor_map"), dict) else None
                manufacturer = "Jura"

                with _session_lock:
                    mapper = _wstate._mapper_engine
                    if mapper is None and port:
                        mapper, _ = _get_or_create_mapper(port)
                    if mapper is not None:
                        ef_code = ef_code or str(getattr(mapper, "ef_code", "") or "").strip()
                        model_name = model_name or str(
                            (mapper.model_spec or {}).get("model_family")
                            or getattr(mapper, "model_family", "")
                            or getattr(mapper, "model_name", "")
                            or ""
                        ).strip()
                        article_number = article_number or str(
                            getattr(mapper, "article_number", "")
                            or (mapper.model_spec or {}).get("article_number")
                            or ""
                        ).strip()
                    if _wstate._active_session is not None:
                        _sess_tel_obj = getattr(_wstate._active_session, "telemetry", None)
                        sess_tel = _sess_tel_obj if isinstance(_sess_tel_obj, dict) else {}
                        sess_prof = getattr(_wstate._active_session, "profile", None)
                        if not isinstance(sess_prof, dict):
                            sess_prof = {}
                        _sess_ident = getattr(_wstate._active_session, "identification", None) or (
                            getattr(_sess_tel_obj, "identification", None)
                            if _sess_tel_obj is not None and not isinstance(_sess_tel_obj, dict)
                            else None
                        )
                        _ident_art = str(getattr(_sess_ident, "article_number", "") or "").strip() if _sess_ident else ""
                        if _ident_art.upper() in ("N/A", "UNKNOWN", "NONE"):
                            _ident_art = ""
                        ef_code = ef_code or str(
                            getattr(_wstate._active_session, "ef_code", "")
                            or sess_prof.get("ef_code", "")
                            or ""
                        ).strip()
                        article_number = article_number or str(
                            sess_tel.get("article_number")
                            or _ident_art
                            or sess_prof.get("article_number")
                            or ""
                        ).strip()
                        model_name = model_name or str(
                            getattr(_wstate._active_session, "model_family", "")
                            or sess_prof.get("model_family")
                            or sess_prof.get("model")
                            or sess_prof.get("name")
                            or ""
                        ).strip()
                        if getattr(_wstate._active_session, "detected_vendor", None):
                            manufacturer = str(_wstate._active_session.detected_vendor).title()
                        elif _sess_tel_obj is not None and not isinstance(_sess_tel_obj, dict) and getattr(_sess_tel_obj, "vendor", None):
                            manufacturer = str(_sess_tel_obj.vendor).title()
                    if manufacturer == "Jura" and mapper is not None:
                        _m_vendor = getattr(getattr(mapper, "conn", None), "_detected_vendor", None)
                        if _m_vendor:
                            manufacturer = str(_m_vendor).title()

                    if not sensor_map:
                        sensor_map = profiles_db.get_effective_sensor_map(
                            ef_code=ef_code,
                            article_number=article_number or None,
                            model_name=model_name or None,
                        )

                if not isinstance(sensor_map, dict) or not sensor_map:
                    self._send_json({
                        "success": False,
                        "error": "No verified or not-tracked sensor mappings to contribute yet.",
                    })
                    return True

                from spectra_engine import redact_ble_mac
                clean_art = article_number if article_number.upper() not in ("", "N/A", "UNKNOWN", "NONE") else ""
                bundle = {
                    "schema": "spectra.sensor_map.v1",
                    "build": _ver.BUILD_NUMBER,
                    "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "metadata": {
                        "timestamp": datetime.datetime.now().isoformat(),
                        "spectra_build": _ver.BUILD_NUMBER,
                        "probe_version": "guided_probe_v1",
                        "port": redact_ble_mac(str(port or "UNKNOWN")),
                    },
                    "identity": {
                        "manufacturer": manufacturer,
                        "ef_code": ef_code or "UNKNOWN",
                        "article_number": clean_art or "unknown",
                        "model_name": model_name or ef_code or "Unknown",
                    },
                    "gateways": (
                        {"TY:": f"ty:{ef_code}" if ef_code else ""}
                        if manufacturer.strip().lower() == "jura"
                        else {}
                    ),
                    "sensor_map": sensor_map,
                    "eeprom_words": {},
                }

                ok, msg, url_out = spectra_probe.upload_capture_to_community_repo(
                    bundle_data=bundle,
                    open_browser=False,
                )
                self._send_json({
                    "success": ok,
                    "message": msg,
                    "url": url_out,
                    "error": "" if ok else msg,
                })
            except Exception as e:
                self._send_json({"success": False, "error": str(e)}, status=500)
            return True
        return False

    def _post_hmi_and_app(self, url, data: Dict[str, Any]) -> bool:

        if url.path == "/api/hmi/browse":
            try:
                body = data
                initial_dir = body.get("initial_dir") or body.get("dir") or os.path.expanduser("~/Downloads")
                import hmi_inspector
                selected = hmi_inspector.KalermHmiInspector.prompt_file_browser(initial_dir)
                if selected:
                    _approve_hmi_path(selected)
                    self._send_json({"success": True, "path": selected})
                else:
                    self._send_json({"success": False, "cancelled": True})
            except Exception as e:
                self._send_json({"success": False, "error": str(e)})
            return True

        elif url.path == "/api/hmi/patch":
            try:
                body = data
                downloads_root = os.path.realpath(os.path.expanduser("~/Downloads"))
                raw_target = body.get("path") or downloads_root
                allowed, target = _is_allowed_hmi_path(raw_target)
                if not allowed:
                    self._send_json({"success": False, "error": "Access denied: HMI input path outside approved folders"}, status=403)
                    return True
                out_path = body.get("output_path") or None
                resolved_out: Optional[str] = None
                if out_path is not None:
                    out_str = str(out_path).strip()
                    if not os.path.isabs(out_str):
                        out_str = os.path.join(downloads_root, out_str)
                    resolved_out = os.path.realpath(out_str)
                    try:
                        in_downloads = os.path.commonpath([downloads_root, resolved_out]) == downloads_root
                    except ValueError:
                        in_downloads = False
                    if not in_downloads:
                        self._send_json({"success": False, "error": "Output path must reside inside ~/Downloads"}, status=403)
                        return True

                import hmi_inspector
                inspector = hmi_inspector.KalermHmiInspector(target)
                if resolved_out is None:
                    base, ext = os.path.splitext(os.path.basename(inspector.binary_path))
                    resolved_out = os.path.realpath(os.path.join(downloads_root, f"{base}_patched{ext}"))
                    try:
                        in_downloads = os.path.commonpath([downloads_root, resolved_out]) == downloads_root
                    except ValueError:
                        in_downloads = False
                    if not in_downloads:
                        self._send_json({"success": False, "error": "Output path must reside inside ~/Downloads"}, status=403)
                        return True
                res = inspector.apply_patches(resolved_out)
                self._send_json({"success": True, "result": res})
            except Exception as e:
                self._send_json({"success": False, "error": str(e)})
            return True

        elif url.path == "/api/hmi/export_report":
            try:
                body = data
                downloads_root = os.path.realpath(os.path.expanduser("~/Downloads"))
                raw_target = body.get("path") or downloads_root
                allowed, target = _is_allowed_hmi_path(raw_target)
                if not allowed:
                    self._send_json({"success": False, "error": "Access denied: HMI input path outside approved folders"}, status=403)
                    return True
                fmt = str(body.get("format") or "md").strip().lower()
                if fmt not in ("md", "html", "pdf"):
                    self._send_json({"success": False, "error": "Unsupported report format (expected md, html, or pdf)"}, status=400)
                    return True
                raw_locale = str(body.get("locale") or "cs-CZ").strip()
                target_locale = re.sub(r"[^A-Za-z0-9_-]", "", raw_locale)[:16] or "cs-CZ"
                out_path = body.get("output_path")
                save_dialog = bool(body.get("save_dialog", False))
                used_save_dialog = False

                import hmi_inspector
                in_test_runner = "unittest" in sys.modules or "pytest" in sys.modules
                if save_dialog or (not out_path and not in_test_runner):
                    def_out = f"SPECTRA_Firmware_Audit_Report_{target_locale}.{fmt}"
                    out_path = hmi_inspector.prompt_save_file_dialog(
                        default_filename=def_out,
                        title="Save SPECTRA Firmware Audit Report"
                    )
                    if not out_path:
                        self._send_json({"success": False, "cancelled": True, "message": "Save cancelled by user."})
                        return True
                    used_save_dialog = True

                if not out_path:
                    out_path = os.path.join(downloads_root, f"SPECTRA_Firmware_Audit_Report_{target_locale}.{fmt}")
                elif not os.path.isabs(str(out_path)):
                    out_path = os.path.join(downloads_root, str(out_path))

                if not used_save_dialog:
                    resolved_out = os.path.realpath(str(out_path))
                    try:
                        in_downloads = os.path.commonpath([downloads_root, resolved_out]) == downloads_root
                    except ValueError:
                        in_downloads = False
                    if not in_downloads:
                        self._send_json({"success": False, "error": "Output path must reside inside ~/Downloads"}, status=403)
                        return True
                    out_path = resolved_out

                inspector = hmi_inspector.KalermHmiInspector(target)
                saved = inspector.export_bug_report(out_path, format_type=fmt, target_locale=target_locale)
                self._send_json({"success": True, "saved_path": saved, "filename": os.path.basename(saved)})
            except Exception as e:
                self._send_json({"success": False, "error": str(e)})
            return True

        elif url.path == "/api/hmi/semantic":
            try:
                body = data
                raw_target = body.get("path") or os.path.expanduser("~/Downloads")
                allowed, target = _is_allowed_hmi_path(raw_target)
                if not allowed:
                    self._send_json({"success": False, "error": "Access denied: HMI path outside approved folders", "report": None}, status=403)
                    return True
                target_locale = body.get("locale") or "cs-CZ"
                use_ollama = bool(body.get("use_ollama", False))
                ollama_model = body.get("model")
                auto_unload = bool(body.get("auto_unload", True))
                import hmi_inspector
                inspector = hmi_inspector.KalermHmiInspector(target)
                report = inspector.run_semantic_audit(
                    target_locale=target_locale,
                    use_ollama=use_ollama,
                    ollama_model=ollama_model,
                    auto_unload=auto_unload
                )
                self._send_json({"success": True, "report": report})
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "report": None})
            return True

        elif url.path in ("/api/ai/control", "/api/hmi/ai/control"):
            try:
                body = data if isinstance(data, dict) else {}
                raw_action = body.get("action", "")
                raw_model = body.get("model")
                if not isinstance(raw_action, str) or (raw_model is not None and not isinstance(raw_model, str)):
                    self._send_json(
                        {"success": False, "is_error": True, "error": "Invalid action or model parameter type."},
                        status=400,
                    )
                    return True
                action = raw_action.strip()
                model = raw_model.strip() if isinstance(raw_model, str) else None
                import hmi_inspector
                if action.lower() == "stop":
                    try:
                        import spectra_ai
                        res = spectra_ai.set_ai_enabled(False, model=model)
                        invalidate_debug_ai_cache()
                        stop_res = res.get("stop_result") or {"status": "STOPPED"}
                        self._send_json({"success": True, "is_error": False, "result": stop_res, "ai_status": res["status"]["system"]})
                        return True
                    except Exception:
                        pass
                res = hmi_inspector.KalermHmiInspector.control_local_ai(action=action, model=model)
                invalidate_debug_ai_cache()
                is_error = res.get("status") in ("ERROR", "NOT_INSTALLED", "NO_MODELS", "BUSY")
                ai_status = hmi_inspector.KalermHmiInspector.get_ai_system_status(use_cache=False)
                self._send_json({"success": not is_error, "is_error": is_error, "result": res, "ai_status": ai_status})
            except Exception:
                self._send_json({"success": False, "is_error": True, "error": "Local AI control request failed."}, status=500)
            return True

        # 16. API: Native App Mode Lifecycle (Heartbeat & Window Closed)
        elif url.path == "/api/app/heartbeat":
            _wstate._last_heartbeat_time = time.time()
            self._send_json({"success": True, "status": "ALIVE"})
            return True

        elif url.path in ("/api/app/window_closed", "/api/app/close"):
            # When running inside legacy pywebview/GTK container, ignore beforeunload beacons
            # unless caller explicitly requests immediate shutdown.
            is_immediate = bool(isinstance(data, dict) and data.get("immediate"))
            if _wstate._is_native_webview and not is_immediate:
                self._send_json({"success": True, "status": "IGNORED_NATIVE_CONTAINER"})
                return True

            if is_immediate:
                self._send_json({"success": True, "status": "TERMINATING_IMMEDIATE"})
                def _immediate_exit():
                    cleanup_resources()
                    for cb in list(_shutdown_callbacks):
                        try:
                            cb()
                        except Exception:
                            pass
                    os._exit(0)
                threading.Timer(0.05, _immediate_exit).start()
                return True

            self._send_json({"success": True, "status": "TERMINATING"})
            def _deferred_exit_if_not_reloaded():
                # Allow 3.0s grace: if heartbeat received or page active, do not terminate!
                if time.time() - _wstate._last_heartbeat_time < 3.0:
                    return  # Page is still active (download, navigation, or refresh)
                cleanup_resources()
                for cb in list(_shutdown_callbacks):
                    try:
                        cb()
                    except Exception:
                        pass
                os._exit(0)
            threading.Timer(3.0, _deferred_exit_if_not_reloaded).start()
            return True

        # 17. API: Clear Debug Log Buffer
        elif url.path == "/api/debug/clear":
            with _debug_log_lock:
                _debug_log_buffer.clear()
            log_debug_event("INFO", "DEBUG", "Debug log cleared")
            self._send_json({"success": True})
            return True

        # 18. API: Push Frontend Client-Side Error to Debug Buffer
        elif url.path == "/api/debug/client_error":
            msg = str(data.get("message", "Unknown client-side error"))[:2048]
            details = str(data.get("details", ""))[:16384]
            src = str(data.get("source", "FRONTEND"))[:64]
            log_debug_event("ERROR", src, msg, details)
            self._send_json({"success": True})
            return True

        # 19. API: Upload Telemetry Capture to Community Repository
        return False
