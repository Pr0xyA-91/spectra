#!/usr/bin/env python3
"""SPECTRA Web Server GET API route handlers organized by domain."""

import os
import time
import json
import copy
import threading
from collections import OrderedDict
from urllib.parse import urlparse, parse_qs
from typing import Dict, Any, List

import serial_io
import stats_collector as sc
import profiles_db
import spectra_probe
import updater
import report_archive
from version import __version__, __build__, __edition__

from spectra_web import state as _wstate
from spectra_web.state import (
    _SERVER_BOOT_ID,
    _session_lock,
    _cache_lock,
    _debug_log_lock,
    _debug_log_buffer,
    _capture_cache_lock,
    _written_capture_paths,
    _get_sidecar_nonce,
    long_hardware_operation,
    touch_heartbeat,
)
from spectra_web.service_report import generate_service_report_html
from spectra_web.security import (
    _is_allowed_hmi_path,
    build_export_filename,
    get_debug_diagnostics,
    is_valid_port,
    log_debug_event,
    sanitize_filename_prefix,
)
from spectra_web.prefs import load_ui_prefs
from spectra_web.sensors import (
    _canonical_port,
    _decode_raw_sensors,
    _get_or_create_mapper,
    compute_advisor_health,
    serialize_register_entry,
)

_HMI_INSPECTOR_CACHE_MAX = 8
_hmi_inspector_cache_lock = threading.Lock()
_hmi_inspector_cache: "OrderedDict[tuple, Any]" = OrderedDict()


def _get_cached_hmi_inspector(target: str):
    """Return a cached KalermHmiInspector keyed by (realpath, mtime_ns, size)."""
    import hmi_inspector

    real_path = os.path.realpath(target)
    cache_key = None
    try:
        if os.path.isfile(real_path):
            st = os.stat(real_path)
            cache_key = (real_path, st.st_mtime_ns, st.st_size)
    except OSError:
        cache_key = None

    if cache_key is not None:
        with _hmi_inspector_cache_lock:
            cached = _hmi_inspector_cache.get(cache_key)
            if cached is not None:
                _hmi_inspector_cache.move_to_end(cache_key)
                return cached

    inspector = hmi_inspector.KalermHmiInspector(target)

    if cache_key is not None:
        with _hmi_inspector_cache_lock:
            existing = _hmi_inspector_cache.get(cache_key)
            if existing is not None:
                _hmi_inspector_cache.move_to_end(cache_key)
                return existing
            _hmi_inspector_cache[cache_key] = inspector
            while len(_hmi_inspector_cache) > _HMI_INSPECTOR_CACHE_MAX:
                _hmi_inspector_cache.popitem(last=False)

    return inspector


class GetRoutesMixin:
    """Domain-grouped GET endpoint handlers mixed into SpectraApiHandler."""

    def _get_telemetry_and_exports(self, url, params) -> bool:
        # 1. API: List Serial or Wireless BLE Ports
        if url.path == "/api/ports":
            want_ble = params.get("ble", ["0"])[0].strip().lower() in ("1", "true", "yes")
            if want_ble:
                ble_ports: List[str] = []
                try:
                    import asyncio
                    from bleak import BleakScanner
                    from drivers.nivona.ble_transport import (
                        NIVONA_BLE_SERVICE_UUID,
                        NIVONA_BLE_MANUFACTURER_ID,
                    )
                    from drivers.jura.ble_transport import (
                        JURA_BLE_ADV_SERVICE_SHORT,
                        JURA_BLE_MANUFACTURER_ID,
                        JURA_BLE_SERVICE_DEFAULT,
                    )

                    async def _scan_all_ble() -> List[str]:
                        found: List[str] = []
                        devices = await BleakScanner.discover(timeout=3.5, return_adv=True)
                        for addr, (dev, adv) in devices.items():
                            uuids = [u.lower() for u in (adv.service_uuids or [])]
                            mfr_data = adv.manufacturer_data or {}
                            name = (dev.name or adv.local_name or "").strip()
                            name_low = name.lower()
                            if (
                                NIVONA_BLE_SERVICE_UUID in uuids
                                or NIVONA_BLE_MANUFACTURER_ID in mfr_data
                            ):
                                label = name or "Nivona BLE"
                                found.append(f"ble://{addr} ({label})")
                            elif (
                                JURA_BLE_SERVICE_DEFAULT in uuids
                                or JURA_BLE_ADV_SERVICE_SHORT in uuids
                                or JURA_BLE_MANUFACTURER_ID in mfr_data
                                or "bluefrog" in name_low
                                or "tt214h" in name_low
                                or "smart connect" in name_low
                            ):
                                label = name or "Jura Smart Connect"
                                found.append(f"ble://jura:{addr} ({label})")
                        return found

                    for p_label in asyncio.run(_scan_all_ble()):
                        if p_label not in ble_ports:
                            ble_ports.append(p_label)
                except Exception:
                    pass
                ble_ports.append("ble://demo (Nivona BLE Demo)")
                ble_ports.append("ble://jura:demo (Jura Smart Connect BLE Demo)")
                self._send_json(ble_ports)
                return True
            ports = serial_io.list_serial_ports()
            self._send_json(ports)
            return True

        # 2. API: Live Sensors & Microswitches
        if url.path == "/api/sensors":
            port = params.get("port", [""])[0].strip()
            fast_poll = params.get("fast", ["1"])[0] == "1"
            manufacturer = params.get("manufacturer", ["auto"])[0].strip().lower() or "auto"

            if not port:
                self._send_json({"error": "No serial port specified", "switches": [], "sensors": []})
                return True
            if not is_valid_port(port):
                self._send_json({"error": "Invalid serial port", "switches": [], "sensors": []})
                return True

            norm_port = _canonical_port(port)
            with _session_lock:
                try:
                    if _wstate._active_session is None or _canonical_port(_wstate._current_port) != norm_port:
                        if _wstate._active_session is not None:
                            try:
                                _wstate._active_session.close()
                            except Exception:
                                pass
                        _wstate._active_session = sc.JuraStatsSession(port_name=norm_port)
                        _wstate._consecutive_sensor_errors = 0
                        with _cache_lock:
                            _wstate._current_port = norm_port
                            _wstate._last_sensor_payload = None

                    if _wstate._active_session.conn is not None and not _wstate._active_session.conn.is_open:
                        try:
                            _wstate._active_session.conn.close()
                        except Exception:
                            pass
                        _wstate._active_session.conn = None

                    if _wstate._active_session.conn is None or not _wstate._active_session.conn.is_open:
                        _wstate._active_session.conn = serial_io.JuraSerialConnection(norm_port)

                    eff_mfr = manufacturer
                    if eff_mfr == "auto":
                        p_up = port.upper()
                        if p_up.startswith("BLE://JURA:"):
                            eff_mfr = "jura"
                        elif p_up.startswith("BLE://") or any(tok in p_up for tok in ("NIVONA", "NICR", "NIVO")):
                            eff_mfr = "nivona"
                        elif "LAMANTI-KL" in p_up or "KALERM" in p_up:
                            eff_mfr = "lamanti-kl"
                        elif "LAMANTI-JN" in p_up or "JETINNO" in p_up:
                            eff_mfr = "lamanti-jn"
                        elif getattr(_wstate._active_session, "detected_vendor", None):
                            eff_mfr = str(getattr(_wstate._active_session, "detected_vendor")).lower()

                    _sess_telem_obj = getattr(_wstate._active_session, "telemetry", None)
                    _sess_telem = _sess_telem_obj if isinstance(_sess_telem_obj, dict) else {}
                    _sess_prof = _wstate._active_session.profile if isinstance(getattr(_wstate._active_session, "profile", None), dict) else {}
                    _sess_art = _sess_telem.get("article_number") or _sess_prof.get("article_number")
                    if not _sess_art and _sess_telem_obj is not None and not isinstance(_sess_telem_obj, dict):
                        _ident_obj = getattr(_sess_telem_obj, "identification", None) or getattr(_wstate._active_session, "identification", None)
                        if _ident_obj is not None:
                            _cand_art = str(getattr(_ident_obj, "article_number", "") or "").strip()
                            if _cand_art and _cand_art.upper() not in ("N/A", "UNKNOWN", "NONE"):
                                _sess_art = _cand_art
                    data = sc.query_live_sensors(
                        port_name=norm_port,
                        conn=_wstate._active_session.conn,
                        profile=_sess_prof or None,
                        is_legacy=bool(getattr(_wstate._active_session, "is_legacy_cleartext", False)),
                        fast_poll=fast_poll,
                        manufacturer=eff_mfr,
                        article_number=_sess_art,
                    )
                    _conn = _wstate._active_session.conn
                    _conn_vendor = getattr(_conn, "_detected_vendor", None)
                    _cached_spec_sess = getattr(_conn, "_cached_spectra_session", None)
                    _res_vendor = None
                    if isinstance(data, dict):
                        _res_vendor = data.get("vendor") or (data.get("capabilities") or {}).get("vendor")
                    _eff_detected = str(_res_vendor or _conn_vendor or "").strip().lower()
                    if not _conn_vendor and _eff_detected:
                        try:
                            setattr(_conn, "_detected_vendor", _eff_detected)
                            _conn_vendor = _eff_detected
                        except Exception:
                            pass

                    if _cached_spec_sess is not None or (_eff_detected and _eff_detected not in ("jura", "auto")):
                        from spectra_engine import SpectraSession
                        if not isinstance(_wstate._active_session, SpectraSession):
                            _promoted = _cached_spec_sess if isinstance(_cached_spec_sess, SpectraSession) else None
                            if _promoted is None:
                                _promoted = SpectraSession(
                                    port_name=norm_port,
                                    manufacturer=_eff_detected or "nivona",
                                    conn=_conn,
                                )
                                try:
                                    setattr(_conn, "_cached_spectra_session", _promoted)
                                except Exception:
                                    pass
                            _promoted._owns_conn = True
                            try:
                                _wstate._active_session.conn = None
                            except Exception:
                                pass
                            _wstate._active_session = _promoted
                        else:
                            _wstate._active_session._owns_conn = True
                    elif _conn_vendor and not getattr(_wstate._active_session, "detected_vendor", None):
                        try:
                            setattr(_wstate._active_session, "detected_vendor", _conn_vendor)
                        except Exception:
                            pass

                    if isinstance(data, dict):
                        data.setdefault("timestamp", time.strftime("%Y-%m-%d %H:%M:%S"))
                        data.setdefault("port", norm_port)

                    if data.get("error"):
                        raise IOError(str(data["error"]))

                    _wstate._consecutive_sensor_errors = 0
                    with _cache_lock:
                        _wstate._last_sensor_payload = data
                except Exception as e:
                    _wstate._consecutive_sensor_errors += 1
                    err_msg = str(e)
                    is_fatal_disconnect = (
                        isinstance(e, (FileNotFoundError, PermissionError))
                        or "SerialException" in type(e).__name__
                        or "denied" in err_msg.lower()
                        or "does not exist" in err_msg.lower()
                        or "serial port is not open" in err_msg.lower()
                        or "enodev" in err_msg.lower()
                        or "input/output error" in err_msg.lower()
                        or "errno 5" in err_msg.lower()
                        or "errno 19" in err_msg.lower()
                    )

                    if is_fatal_disconnect or _wstate._consecutive_sensor_errors >= 3 or _wstate._last_sensor_payload is None:
                        # Full tear-down on fatal disconnect or sustained errors (>= 3)
                        if _wstate._active_session is not None:
                            try:
                                _wstate._active_session.close()
                            except Exception:
                                pass
                            _wstate._active_session = None
                        data = {
                            "error": err_msg,
                            "timestamp": time.strftime("%H:%M:%S"),
                            "switches": [],
                            "sensors": [],
                            "telemetry": {},
                        }
                    else:
                        # Debounce transient jitter / timeout: keep session alive and return last valid telemetry
                        data = copy.deepcopy(_wstate._last_sensor_payload)
                        data["timestamp"] = time.strftime("%H:%M:%S")
                        data["transient_retry"] = _wstate._consecutive_sensor_errors

            self._send_json(data)
            return True

        # 3. API: Full Interrogation & Statistics
        elif url.path == "/api/stats":
            port = params.get("port", [""])[0].strip()
            include_health = params.get("health", ["0"])[0].strip().lower() in ("1", "true", "yes")
            self._handle_stats_request(port, include_health=include_health)
            return True

        # 3b. API: On-Demand Live Hardware Health Check (decoupled from fast data-pull)
        elif url.path == "/api/stats/health":
            port = params.get("port", [""])[0].strip()
            norm_port = _canonical_port(port)
            if not norm_port:
                self._send_json({"success": False, "error": "Missing port parameter"}, status=400)
                return True
            with long_hardware_operation(), _session_lock:
                try:
                    if _wstate._active_session is None or _canonical_port(_wstate._current_port) != norm_port:
                        if _wstate._active_session is not None:
                            try:
                                _wstate._active_session.close()
                            except Exception:
                                pass
                        _wstate._active_session = sc.JuraStatsSession(port_name=norm_port)
                        with _cache_lock:
                            _wstate._current_port = norm_port
                    if _wstate._active_session.conn is None or not _wstate._active_session.conn.is_open:
                        _wstate._active_session.conn = serial_io.JuraSerialConnection(norm_port)

                    _sess_prof = _wstate._active_session.profile if isinstance(getattr(_wstate._active_session, "profile", None), dict) else {}
                    _sess_telem = getattr(_wstate._active_session, "telemetry", None)
                    _sess_art = (_sess_telem.get("article_number") if isinstance(_sess_telem, dict) else None) or _sess_prof.get("article_number")
                    eff_mfr = str(getattr(_wstate._active_session, "detected_vendor", "") or "auto").lower()

                    live_data = sc.query_live_sensors(
                        port_name=norm_port,
                        conn=_wstate._active_session.conn,
                        profile=_sess_prof or None,
                        is_legacy=bool(getattr(_wstate._active_session, "is_legacy_cleartext", False)),
                        fast_poll=False,
                        manufacturer=eff_mfr,
                        article_number=_sess_art,
                    )
                    if hasattr(_wstate._active_session, "live_sensors"):
                        _wstate._active_session.live_sensors = live_data

                    updated = dict(_wstate._last_stats_cache) if isinstance(_wstate._last_stats_cache, dict) else {}
                    updated["live_sensors"] = live_data
                    if isinstance(live_data, dict) and live_data.get("alerts"):
                        updated["active_alerts"] = [
                            {
                                "bit": 0,
                                "blocking": a.get("blocking", True),
                                "name": a.get("message") or (f"{a.get('name')}: {a.get('details', '')}" if a.get("name") else str(a)),
                            }
                            for a in live_data["alerts"]
                        ]
                    score, cards = compute_advisor_health(updated, live_data if isinstance(live_data, dict) else {})
                    updated["health_score"] = score
                    updated["advisor_cards"] = cards
                    updated["live_health_checked"] = True
                    with _cache_lock:
                        _wstate._last_stats_cache = updated
                        _wstate._last_sensor_payload = live_data
                    self._send_json({
                        "success": True,
                        "live_sensors": live_data,
                        "health_score": score,
                        "advisor_cards": cards,
                        "live_health_checked": True,
                        "stats": updated,
                    })
                except Exception as e:
                    self._send_json({"success": False, "error": str(e)}, status=500)
            return True

        # 4. API: Optical Bean Threshold Calibration Info
        elif url.path == "/api/calibration":
            calib = sc.get_optical_bean_calibration()
            self._send_json(calib)
            return True

        # 4b. API: List Local EEPROM Offset Overrides
        elif url.path == "/api/offsets/overrides":
            try:
                self._send_json({"success": True, "overrides": profiles_db.list_eeprom_offset_overrides()})
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "overrides": {}})
            return True

        # 4c. API: Unified Machine Library (Built-in Profiles + Model Specs + Local Overrides)
        elif url.path == "/api/machines":
            try:
                import machine_library
                ef = params.get("ef", [""])[0].strip()
                art = params.get("art", [""])[0].strip()
                mdl = params.get("model", [""])[0].strip()
                if not (ef or art or mdl):
                    with _cache_lock:
                        cached_stats = copy.deepcopy(_wstate._last_stats_cache) if isinstance(_wstate._last_stats_cache, dict) else None
                    if isinstance(cached_stats, dict):
                        ef = str(cached_stats.get("ef_code") or "")
                        art = str(cached_stats.get("article_number") or "")
                        mdl = str(
                            cached_stats.get("machine_model")
                            or cached_stats.get("model_name")
                            or cached_stats.get("model_family")
                            or ""
                        )
                catalog = machine_library.list_machines(
                    detected_ef=ef,
                    detected_art=art,
                    detected_model=mdl,
                )
                catalog["success"] = True
                self._send_json(catalog)
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "machines": []})
            return True

        # 5. API: Branded Service Report (HTML Inspection Certificate)
        elif url.path == "/api/service_report":
            port = params.get("port", [""])[0].strip()
            lang = params.get("lang", ["en"])[0].strip().lower()
            is_cs = lang.startswith("cs")
            include_ai = params.get("ai_summary", ["0"])[0].lower() in ("1", "true", "yes")
            if not port or not is_valid_port(port):
                self._send_json({"error": "Invalid or missing serial port"})
                return True

            with _cache_lock:
                summary = copy.deepcopy(_wstate._last_stats_cache) if isinstance(_wstate._last_stats_cache, dict) else None
                active_port = _wstate._current_port
            if summary is None or _canonical_port(active_port) != _canonical_port(port):
                self.send_response(400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self._send_security_headers()
                self.end_headers()
                try:
                    msg_html = (
                        "<html><body style='background:#070709;color:#e4e4e7;font-family:monospace;padding:40px;'><h2>Data zatím nebyla načtena</h2><p>Před vygenerováním servisního protokolu nejprve klikněte na Načíst stroj.</p></body></html>"
                        if is_cs
                        else "<html><body style='background:#070709;color:#e4e4e7;font-family:monospace;padding:40px;'><h2>Data Not Read Yet</h2><p>Please interrogate the machine first before generating a service certificate.</p></body></html>"
                    )
                    self.wfile.write(msg_html.encode("utf-8"))
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ConnectionError):
                    pass
                return True

            score, _ = compute_advisor_health(summary, summary.get("live_sensors") or {})
            _telem_d = summary.get("telemetry") if isinstance(summary.get("telemetry"), dict) else {}
            _ls_d = summary.get("live_sensors") if isinstance(summary.get("live_sensors"), dict) else {}
            _ls_telem_d = _ls_d.get("telemetry") if isinstance(_ls_d.get("telemetry"), dict) else {}
            _vendor_low = str(summary.get("vendor") or summary.get("manufacturer") or "jura").strip().lower()
            _is_dual_heater = bool(
                _telem_d.get("is_dual_heater")
                if "is_dual_heater" in _telem_d
                else _ls_telem_d.get("is_dual_heater", _vendor_low == "jura")
            )
            if _vendor_low == "nivona":
                if is_cs:
                    checklist = [
                        ("Vizuální kontrola tlakových hadiček a těsnění spařovací jednotky", True),
                        ("Kontrola tepelné pojistky termobloku (TB1: 0,1 Ω) a NTC čidla", True),
                        ("Provedení odvápnění, proplachu napěňovače a ověření průtokoměru", True),
                        ("Vyčištění vyjímatelné spařovací jednotky a kontaktů odkapní misky", True),
                    ]
                else:
                    checklist = [
                        ("Visual inspection of pressure hoses & brew unit O-ring seals", True),
                        ("Primary thermoblock thermal cutoff continuity (TB1: 0.1Ω) & NTC check", True),
                        ("Descaling cycle, frother rinse & flowmeter verification", True),
                        ("Clean removable brew group rails & drip tray contact sensors", True),
                    ]
            elif not _is_dual_heater:
                if is_cs:
                    checklist = [
                        ("Vizuální kontrola silikonových hadiček a mosazných spojek", True),
                        ("Kontrola tepelné pojistky a kontinuity primárního termobloku (TB1: 0,1 Ω)", True),
                        ("Provedení odvápnění a ověření impulzů průtokoměru", True),
                        ("Očištění kontaktů mikrospínače odkapní misky", True),
                    ]
                else:
                    checklist = [
                        ("Visual inspection of silicone pressure lines & brass fittings", True),
                        ("Primary thermoblock thermal cutoff continuity (TB1: 0.1Ω)", True),
                        ("Descaling cycle execution & flowmeter verification", True),
                        ("Clean microswitch contact leaves on rear chassis", True),
                    ]
            else:
                if is_cs:
                    checklist = [
                        ("Vizuální kontrola silikonových hadiček a mosazných spojek", True),
                        ("Kontrola tepelných pojistek a kontinuity (TB1: 0,1 Ω, TB2: 0,1 Ω)", True),
                        ("Provedení odvápnění a ověření impulzů průtokoměru", True),
                        ("Očištění kontaktů mikrospínače odkapní misky", True),
                    ]
                else:
                    checklist = [
                        ("Visual inspection of silicone pressure lines & brass fittings", True),
                        ("Safety thermal cutoff continuity (TB1: 0.1Ω, TB2: 0.1Ω)", True),
                        ("Descaling cycle execution & flowmeter verification", True),
                        ("Clean microswitch contact leaves on rear chassis", True),
                    ]
            ai_summary_data = None
            if include_ai:
                try:
                    import spectra_ai
                    if spectra_ai.is_ai_enabled():
                        ai_res = spectra_ai.generate_customer_service_summary(summary, score, lang=lang)
                        if ai_res.get("success"):
                            ai_summary_data = ai_res
                except Exception:
                    pass
            from spectra_engine import redact_ble_mac
            html_content = redact_ble_mac(
                generate_service_report_html(summary, score, checklist, ai_summary=ai_summary_data, lang=lang)
            )

            try:
                telem = summary.get("telemetry") if isinstance(summary.get("telemetry"), dict) else {}
                report_archive.archive_report_async(
                    report_type="service_report",
                    content=html_content,
                    ext="html",
                    manufacturer=str(summary.get("vendor") or "Jura"),
                    model_name=str(summary.get("machine_model") or summary.get("appliance_type") or ""),
                    ef_code=str(summary.get("ef_code") or ""),
                    article_number=str(summary.get("article_number") or telem.get("article_number") or ""),
                    serial_number=str(summary.get("serial_number") or telem.get("serial_number") or ""),
                    total_cups=int(summary.get("total_cups") or 0),
                    health_score=int(score),
                    filename=build_export_filename(
                        "service_report",
                        summary.get("machine_model") or "appliance",
                        time.strftime("%Y%m%d_%H%M%S"),
                        "html",
                    ),
                    summary_text=(ai_summary_data or {}).get("customer_summary", ""),
                )
            except Exception:
                pass

            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self._send_security_headers()
            self.end_headers()
            try:
                self.wfile.write(html_content.encode("utf-8"))
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ConnectionError):
                pass
            return True

        # 6. API: Export Data (JSON, CSV, Plain Text Report, Diagnostic Capture Bundle)
        elif url.path == "/api/export":
            port = params.get("port", [""])[0].strip()
            fmt = params.get("format", ["json"])[0].lower()
            save_dialog = params.get("save_dialog", ["0"])[0].lower() in ("1", "true", "yes")
            prefix = params.get("prefix", [""])[0]

            if not port or not is_valid_port(port):
                self._send_json({"error": "Invalid or missing serial port", "success": False})
                return True

            timestamp = time.strftime("%Y%m%d_%H%M%S")

            norm_port = _canonical_port(port)
            if fmt in ("capture", "dump"):
                with long_hardware_operation(), _session_lock:
                    # Full hardware diagnostic capture bundle (raw EEPROM + gateways)
                    safe_conn = _wstate._active_session.conn if (_wstate._active_session and _canonical_port(_wstate._current_port) == norm_port and _wstate._active_session.conn and _wstate._active_session.conn.is_open) else None
                    owns = False
                    if safe_conn is None:
                        safe_conn = serial_io.JuraSerialConnection(norm_port)
                        owns = True
                    try:
                        bundle = spectra_probe.capture_machine_bundle(
                            safe_conn,
                            on_progress=lambda *_a: touch_heartbeat(),
                        )
                    finally:
                        if owns:
                            safe_conn.close()

                    from spectra_engine import redact_ble_mac
                    content = redact_ble_mac(json.dumps(bundle, indent=2, ensure_ascii=False))
                    filename = build_export_filename(
                        "capture",
                        bundle.get("identity", {}).get("model_name") or "appliance",
                        timestamp,
                        "json",
                        prefix=prefix,
                    )
                    mime = "application/json; charset=utf-8"
                    ext = "json"
            else:
                with _session_lock:
                    # Resolve active session or detect vendor session for telemetry export
                    session = _wstate._active_session if (_wstate._active_session and _canonical_port(_wstate._current_port) == norm_port) else None
                    owns_export_sess = False
                    if session is None:
                        export_conn = None
                        det_drv = None
                        det_ident = None
                        det_vendor = "jura"
                        try:
                            export_conn = serial_io.JuraSerialConnection(norm_port)
                            from drivers import detect_driver
                            det_drv, det_ident = detect_driver(export_conn)
                            if det_drv is not None and det_ident is not None:
                                det_vendor = (det_drv.vendor or "jura").strip().lower()
                        except Exception:
                            det_drv = None
                            det_ident = None
                            det_vendor = "jura"

                        if (det_vendor != "jura" or getattr(export_conn, "is_jura_ble", False)) and det_drv is not None and export_conn is not None:
                            from spectra_engine import SpectraSession
                            session = SpectraSession(port_name=norm_port, manufacturer=det_vendor, conn=export_conn)
                            session._owns_conn = True
                            session.driver = det_drv
                            session.identification = det_ident
                            try:
                                with long_hardware_operation():
                                    session.run_interrogation()
                            except Exception:
                                pass
                            owns_export_sess = True
                        else:
                            session = sc.JuraStatsSession(port_name=norm_port)
                            if export_conn is not None:
                                session.conn = export_conn
                            try:
                                with long_hardware_operation():
                                    session.run_interrogation()
                            except Exception:
                                pass
                            owns_export_sess = True

                    try:
                        if fmt == "csv":
                            content = session.export_csv()
                            mime = "text/csv; charset=utf-8"
                            ext = "csv"
                        elif fmt in ("text", "txt"):
                            content = session.export_text_report()
                            mime = "text/plain; charset=utf-8"
                            ext = "txt"
                        else:
                            content = session.export_json()
                            mime = "application/json; charset=utf-8"
                            ext = "json"

                        from spectra_engine import redact_ble_mac
                        content = redact_ble_mac(content)
                        filename = build_export_filename(
                            "export",
                            session.model_family or "appliance",
                            timestamp,
                            ext,
                            prefix=prefix,
                        )
                    finally:
                        if owns_export_sess:
                            try:
                                session.close()
                            except Exception:
                                pass

            try:
                arc_meta = {}
                if fmt in ("capture", "dump"):
                    arc_ident = bundle.get("identity") or {}
                    arc_meta = {
                        "manufacturer": str(arc_ident.get("manufacturer") or "Jura"),
                        "model_name": str(arc_ident.get("model_name") or ""),
                        "ef_code": str(arc_ident.get("ef_code") or ""),
                        "article_number": str(arc_ident.get("article_number") or ""),
                        "serial_number": str(arc_ident.get("serial_number") or ""),
                    }
                else:
                    _s_telem = getattr(session, "telemetry", None)
                    _s_telem_dict = _s_telem if isinstance(_s_telem, dict) else {}
                    _s_ident = getattr(session, "identification", None) or (
                        getattr(_s_telem, "identification", None)
                        if _s_telem is not None and not isinstance(_s_telem, dict)
                        else None
                    )
                    _s_art = _s_telem_dict.get("article_number")
                    if not _s_art and _s_ident is not None:
                        _cand_art = str(getattr(_s_ident, "article_number", "") or getattr(_s_ident, "raw_ident", "") or "").strip()
                        if _cand_art and _cand_art.upper() not in ("N/A", "UNKNOWN", "NONE"):
                            _s_art = _cand_art
                    _s_serial = _s_telem_dict.get("serial_number")
                    if not _s_serial and _s_ident is not None:
                        _cand_sn = str(getattr(_s_ident, "serial_number", "") or "").strip()
                        if _cand_sn and _cand_sn.upper() not in ("N/A", "UNKNOWN", "NONE"):
                            _s_serial = _cand_sn
                    _s_vendor = (
                        getattr(session, "detected_vendor", None)
                        or (getattr(_s_telem, "vendor", None) if _s_telem is not None and not isinstance(_s_telem, dict) else None)
                        or "Jura"
                    )
                    arc_meta = {
                        "manufacturer": str(_s_vendor),
                        "model_name": str(getattr(session, "model_family", "") or ""),
                        "ef_code": str(getattr(session, "ef_code", "") or ""),
                        "article_number": str(_s_art or ""),
                        "serial_number": str(_s_serial or ""),
                        "total_cups": int(getattr(session, "total_cups", 0) or 0),
                    }
                report_archive.archive_report_async(
                    report_type="capture" if fmt in ("capture", "dump") else f"export_{ext}",
                    content=content,
                    ext=ext,
                    ticket_prefix=sanitize_filename_prefix(prefix),
                    filename=filename,
                    **arc_meta,
                )
            except Exception:
                pass

            # If user requested OS save dialog, prompt via prompt_save_file_dialog
            if save_dialog:
                try:
                    import hmi_inspector
                    try:
                        saved_path = hmi_inspector.prompt_save_file_dialog(
                            default_filename=filename,
                            title="Save SPECTRA Diagnostic Report"
                        )
                    except getattr(hmi_inspector, "DialogUnavailableError", RuntimeError) as due:
                        self._send_json({
                            "success": False,
                            "dialog_unavailable": True,
                            "error": f"Native file dialog unavailable: {due}",
                            "content": content,
                            "filename": filename,
                            "mime": mime
                        })
                        return True

                    if not saved_path:
                        self._send_json({
                            "success": False,
                            "cancelled": True,
                            "message": "Save cancelled by user.",
                            "content": content,
                            "filename": filename,
                            "mime": mime
                        })
                        return True

                    if os.path.islink(saved_path):
                        raise OSError("Refusing to overwrite symlink destination")
                    import tempfile
                    save_dir = os.path.dirname(os.path.abspath(saved_path)) or "."
                    tmp_fd, tmp_path = tempfile.mkstemp(prefix=".spectra_exp_", suffix=".tmp", dir=save_dir)
                    try:
                        with os.fdopen(tmp_fd, "w", encoding="utf-8", newline="") as f:
                            f.write(content)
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
                        "format": ext
                    })
                except Exception as e:
                    self._send_json({
                        "success": False,
                        "error": f"Failed to export report: {e}",
                        "content": content,
                        "filename": filename,
                        "mime": mime
                    })
                return True

            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self._send_security_headers()
            self.end_headers()
            try:
                self.wfile.write(content.encode("utf-8") if isinstance(content, str) else content)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, ConnectionError):
                pass
            return True

        return False

    def _get_mapper(self, url, params) -> bool:
        # 7. API: Developer Memory Mapper Info [DEV ONLY]
        if url.path == "/api/mapper/info":
            port = params.get("port", [""])[0].strip()
            with long_hardware_operation(), _session_lock:
                try:
                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"error": err})
                        return True
                    stats = mapper.get_summary_stats()
                    self._send_json({
                        "ef_code": mapper.ef_code,
                        "article_number": getattr(mapper, "article_number", ""),
                        "model_family": mapper.model_family,
                        "address_width": mapper.address_width,
                        "max_words": mapper.max_words,
                        "is_two_digit": mapper.is_two_digit,
                        "spec_file": os.path.basename(mapper.spec_file_path or ""),
                        "summary": stats
                    })
                except Exception as e:
                    self._send_json({"error": str(e)})
            return True

        # 8. API: Developer Memory Mapper Sweep [DEV ONLY]
        elif url.path == "/api/mapper/sweep":
            port = params.get("port", [""])[0].strip()
            block_param = params.get("block", ["all"])[0].strip()
            self._handle_mapper_sweep_request(port, block_param)
            return True

        # 9. API: Developer Memory Mapper Diff [DEV ONLY]
        elif url.path == "/api/mapper/diff":
            port = params.get("port", [""])[0].strip()
            with _session_lock:
                try:
                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"error": err, "changed_registers": []})
                        return True
                    diff = mapper.compute_diff(mask_noise=True)
                    diff["changed_registers"] = [serialize_register_entry(r) for r in diff["changed_registers"]]
                    diff["summary"] = mapper.get_summary_stats()
                    self._send_json(diff)
                except Exception as e:
                    self._send_json({"error": str(e), "changed_registers": []})
            return True

        # 10. API: Developer Raw Sensor Telemetry & Field Breakdown [DEV ONLY]
        elif url.path == "/api/mapper/raw_sensors":
            port = params.get("port", [""])[0].strip()
            with _session_lock:
                try:
                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"error": err, "frames": {}, "fields": []})
                        return True
                    raw_data = _decode_raw_sensors(mapper)
                    self._send_json(raw_data)
                except Exception as e:
                    self._send_json({"error": str(e), "frames": {}, "fields": []})
            return True

        # 10a. API: Guided Hardware Probe Status & Component Catalog
        elif url.path == "/api/mapper/probe/status":
            port = params.get("port", [""])[0].strip()
            with _session_lock:
                try:
                    from spectra_mapper.guided_probe import DEFAULT_PROBE_COMPONENTS

                    ef_code = ""
                    model_name = ""
                    article_number = None
                    if port:
                        mapper, err = _get_or_create_mapper(port)
                        if mapper is not None:
                            if not getattr(mapper, "ef_code", "") or mapper.ef_code == "UNKNOWN":
                                try:
                                    mapper.refresh_identity()
                                except Exception:
                                    pass
                            ef_code = str(getattr(mapper, "ef_code", "") or "")
                            model_name = str(getattr(mapper, "model_name", "") or "")
                            article_number = (mapper.model_spec or {}).get("article_number")
                    sensor_map = profiles_db.get_effective_sensor_map(
                        ef_code=ef_code,
                        article_number=article_number,
                        model_name=model_name,
                    )
                    sess = _wstate._guided_probe_session
                    self._send_json({
                        "success": True,
                        "ef_code": ef_code,
                        "model_name": model_name,
                        "components": DEFAULT_PROBE_COMPONENTS,
                        "sensor_map": sensor_map,
                        "session": sess.to_status_dict() if sess is not None else None,
                    })
                except Exception as e:
                    self._send_json({"success": False, "error": str(e), "components": [], "sensor_map": {}})
            return True

        # 10b. API: Guided Hardware Probe Live Test Poll
        elif url.path == "/api/mapper/probe/live_test":
            port = params.get("port", [""])[0].strip()
            invert = (params.get("invert", ["0"])[0] or "0").lower() in ("1", "true", "yes")
            try:
                cand_idx = int(params.get("candidate_index", ["0"])[0])
            except ValueError:
                cand_idx = 0
            with _session_lock:
                try:
                    from spectra_mapper.guided_probe import extract_probe_signals, evaluate_sensor_rule

                    mapper, err = _get_or_create_mapper(port)
                    if mapper is None:
                        self._send_json({"success": False, "error": err})
                        return True
                    sess = _wstate._guided_probe_session
                    if sess is None or not sess.candidates:
                        self._send_json({"success": False, "error": "No active probe candidate for live test."})
                        return True
                    idx = max(0, min(cand_idx, len(sess.candidates) - 1))
                    primary = sess.candidates[idx]
                    snap = extract_probe_signals(
                        mapper,
                        include_eeprom_latch=sess.include_eeprom_latch,
                        eeprom_addrs=sess.eeprom_addrs,
                    )
                    primary_eval = evaluate_sensor_rule(snap, primary, invert_polarity=invert)
                    secondary_evals = []
                    for s_idx, sec in enumerate(sess.candidates):
                        if s_idx == idx:
                            continue
                        ev = evaluate_sensor_rule(snap, sec, invert_polarity=invert)
                        secondary_evals.append({
                            "signal_label": sec.get("signal_label"),
                            "field": sec.get("field"),
                            "bit": sec.get("bit"),
                            **ev,
                        })
                    self._send_json({
                        "success": True,
                        "component_id": sess.component_id,
                        "label": sess.label,
                        "present_label": sess.meta.get("present_label", "PRESENT"),
                        "actuated_label": sess.meta.get("actuated_label", "ACTUATED"),
                        "primary": primary,
                        "evaluation": primary_eval,
                        "secondary_evaluations": secondary_evals,
                        "timestamp": time.strftime("%H:%M:%S"),
                    })
                except Exception as e:
                    self._send_json({"success": False, "error": str(e)})
            return True

        return False

    def _get_hmi(self, url, params) -> bool:
        # 10b. API: Kalerm HMI Dynamic Local Firmware Discovery
        if url.path == "/api/hmi/discover":
            try:
                import hmi_inspector
                search_dir = params.get("dir", [None])[0]
                allowed, safe_dir = _is_allowed_hmi_path(search_dir)
                if not allowed:
                    self._send_json(
                        {"success": False, "error": "Access denied: HMI discovery directory must reside in ~/Downloads, ~/Desktop, ~/Documents, or an approved browse folder", "targets": []},
                        status=403,
                    )
                    return True
                targets = hmi_inspector.KalermHmiInspector.discover_local_targets(safe_dir if search_dir else None)
                default_dir = os.path.expanduser("~/Downloads")
                self._send_json({
                    "success": True,
                    "targets": targets,
                    "default_dir": default_dir,
                })
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "targets": []})
            return True

        # 11. API: Kalerm HMI Info & Metadata
        elif url.path == "/api/hmi/info":
            raw_target = params.get("path", [""])[0].strip() or os.path.expanduser("~/Downloads")
            allowed, target = _is_allowed_hmi_path(raw_target)
            if not allowed:
                self._send_json({"success": False, "error": "Access denied: HMI path outside approved folders"}, status=403)
                return True
            try:
                inspector = _get_cached_hmi_inspector(target)
                sig = inspector.verify_signature()
                self._send_json({
                    "success": True,
                    "binary_path": inspector.binary_path,
                    "file_size": inspector.file_size,
                    "container_type": getattr(inspector, "container_type", "ELF32_LVGL"),
                    "container_badge": getattr(inspector, "container_badge", "ELF32 ARM (LVGL)"),
                    "companion_ctr_bin": getattr(inspector, "companion_ctr_bin", None),
                    "sha256": sig["sha256"],
                    "signature_status": sig["status_label"],
                    "signature_present": sig["signature_present"],
                    "signature_path": sig["signature_path"],
                    "warning": sig["warning"],
                    "sections_count": len(inspector.sections),
                    "symbols_count": len(inspector.symbols),
                })
            except Exception as e:
                self._send_json({"success": False, "error": str(e)})
            return True

        # 12. API: Kalerm HMI Automated Audit Findings
        elif url.path == "/api/hmi/audit":
            raw_target = params.get("path", [""])[0].strip() or os.path.expanduser("~/Downloads")
            allowed, target = _is_allowed_hmi_path(raw_target)
            if not allowed:
                self._send_json({"success": False, "error": "Access denied: HMI path outside approved folders", "findings": []}, status=403)
                return True
            target_locale = params.get("locale", ["cs-CZ"])[0].strip() or "cs-CZ"
            try:
                inspector = _get_cached_hmi_inspector(target)
                findings = inspector.run_audit(target_locale=target_locale)
                sig = inspector.verify_signature()
                self._send_json({
                    "success": True,
                    "binary_path": inspector.binary_path,
                    "target_locale": target_locale,
                    "sha256": sig["sha256"],
                    "findings": findings,
                })
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "findings": []})
            return True

        # 12b. API: Kalerm HMI 3-Tier Semantic Hybrid Audit & Glossary
        elif url.path == "/api/hmi/semantic":
            raw_target = params.get("path", [""])[0].strip() or os.path.expanduser("~/Downloads")
            allowed, target = _is_allowed_hmi_path(raw_target)
            if not allowed:
                self._send_json({"success": False, "error": "Access denied: HMI path outside approved folders", "report": None}, status=403)
                return True
            target_locale = params.get("locale", ["cs-CZ"])[0].strip() or "cs-CZ"
            use_ollama = params.get("use_ollama", ["false"])[0].lower() in ("true", "1", "yes")
            ollama_model = params.get("model", [None])[0]
            auto_unload = params.get("auto_unload", ["true"])[0].lower() in ("true", "1", "yes")
            try:
                inspector = _get_cached_hmi_inspector(target)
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

        # 12c. API: Kalerm HMI AI System Status & Hardware Profile
        elif url.path in ("/api/hmi/ai_status", "/api/hmi/ai/status"):
            try:
                import hmi_inspector
                status = hmi_inspector.KalermHmiInspector.get_ai_system_status()
                status["semantic_progress"] = hmi_inspector.KalermHmiInspector.get_semantic_scan_progress()
                self._send_json({"success": True, "status": status})
            except Exception as e:
                self._send_json({"success": False, "error": str(e)})
            return True

        # 12d. API: Direct llama.cpp Download & Engine Install Streaming Progress
        elif url.path in ("/api/ai/progress", "/api/hmi/ai/progress"):
            try:
                import hmi_inspector
                prog = hmi_inspector.KalermHmiInspector.get_ai_download_progress()
                self._send_json({"success": True, "progress": prog})
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "progress": {}})
            return True

        # 12d-2. API: Check for llama.cpp engine & Gemma GGUF model updates
        elif url.path == "/api/ai/updates":
            try:
                import hmi_inspector
                updates = hmi_inspector.KalermHmiInspector.check_ai_updates(check_remote=True)
                self._send_json({"success": True, "updates": updates})
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "updates": {}})
            return True

        # 12e. API: Kalerm HMI Deep Semantic Hybrid Scan Streaming Progress
        elif url.path in ("/api/hmi/semantic/progress", "/api/hmi/semantic_progress"):
            try:
                import hmi_inspector
                prog = hmi_inspector.KalermHmiInspector.get_semantic_scan_progress()
                self._send_json({"success": True, "progress": prog})
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "progress": {}})
            return True

        # 13. API: Kalerm HMI Languages List
        elif url.path == "/api/hmi/languages":
            raw_target = params.get("path", [""])[0].strip() or os.path.expanduser("~/Downloads")
            allowed, target = _is_allowed_hmi_path(raw_target)
            if not allowed:
                self._send_json({"success": False, "error": "Access denied: HMI path outside approved folders", "languages": []}, status=403)
                return True
            try:
                inspector = _get_cached_hmi_inspector(target)
                langs = inspector.extract_all_languages()
                summary = [
                    {
                        "locale": loc,
                        "phrase_count": len(data["phrases"]),
                        "struct_vma": f"0x{data.get('struct_vma', 0):08x}",
                        "singulars_vma": f"0x{data.get('singulars_vma', 0):08x}",
                    }
                    for loc, data in langs.items()
                ]
                self._send_json({"success": True, "languages": summary})
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "languages": []})
            return True

        # 14. API: Kalerm HMI Phrases Explorer
        elif url.path == "/api/hmi/phrases":
            raw_target = params.get("path", [""])[0].strip() or os.path.expanduser("~/Downloads")
            allowed, target = _is_allowed_hmi_path(raw_target)
            if not allowed:
                self._send_json({"success": False, "error": "Access denied: HMI path outside approved folders", "phrases": []}, status=403)
                return True
            loc = params.get("locale", ["cs-CZ"])[0].strip() or "cs-CZ"
            query = params.get("query", [""])[0].strip().lower()
            try:
                inspector = _get_cached_hmi_inspector(target)
                langs = inspector.extract_all_languages()
                if loc not in langs and "MCU-STRINGS" in langs:
                    loc = "MCU-STRINGS"
                lang_data = langs.get(loc, {})
                phrases_data = lang_data.get("phrases", {})
                en_phrases = langs.get("en-GB", {}).get("phrases", {})

                result = []
                for k, p in phrases_data.items():
                    if not query or query in k.lower() or query in p["val"].lower():
                        result.append({
                            "index": p["index"],
                            "key": p["key"],
                            "val": p["val"],
                            "key_vma": f"0x{p['key_vma']:08x}",
                            "val_vma": f"0x{p['val_vma']:08x}",
                            "slot_file_off": f"0x{p['slot_file_off']:08x}",
                            "val_file_off": f"0x{p['val_file_off']:08x}",
                            "en_ref": en_phrases.get(k, {}).get("val", "-"),
                        })
                self._send_json({
                    "success": True,
                    "locale": loc,
                    "count": len(result),
                    "phrases": result,
                })
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "phrases": []})
            return True

        return False

    def _get_system_and_history(self, url, params) -> bool:
        # API: Hidden Debug & Process Monitor Diagnostics & Ring-Buffer Logs
        if url.path == "/api/debug/status":
            summary_only = (params.get("summary_only", ["0"])[0] or "0").strip().lower() in ("1", "true", "yes")
            with _debug_log_lock:
                total_logs = len(_debug_log_buffer)
                latest_log_id = _debug_log_buffer[-1].get("id") if _debug_log_buffer else None
                err_cnt = sum(1 for x in _debug_log_buffer if x.get("level") == "ERROR")
                warn_cnt = sum(1 for x in _debug_log_buffer if x.get("level") == "WARN")
                logs_copy = [] if summary_only else list(_debug_log_buffer)
            if summary_only:
                self._send_json({
                    "success": True,
                    "build": __build__,
                    "version": __version__,
                    "error_count": err_cnt,
                    "warn_count": warn_cnt,
                    "total_logs": total_logs,
                    "latest_log_id": latest_log_id,
                    "logs": [],
                })
                return True
            diag = get_debug_diagnostics()
            self._send_json({
                "success": True,
                "build": __build__,
                "version": __version__,
                "offset_db_version": (diag.get("offset_db") or {}).get("offset_db_version", f"bundled-{__build__}"),
                "diagnostics": diag,
                "logs": logs_copy,
                "total_logs": total_logs,
                "latest_log_id": latest_log_id,
                "error_count": err_cnt,
                "warn_count": warn_cnt,
            })
            return True

        elif url.path == "/api/version":
            nonce = _get_sidecar_nonce()
            extra = {"X-Spectra-Nonce": nonce} if nonce else None
            try:
                import offset_db_sync
                odb_st = offset_db_sync.get_offset_db_status()
            except Exception:
                odb_st = {"offset_db_version": f"bundled-{__build__}", "source": "bundled_factory"}
            self._send_json({
                "success": True,
                "build": __build__,
                "version": __version__,
                "edition": __edition__,
                "offset_db_version": odb_st.get("offset_db_version", f"bundled-{__build__}"),
                "offset_db_source": odb_st.get("source", "bundled_factory"),
                "boot_id": _SERVER_BOOT_ID,
                "ui_prefs": load_ui_prefs(),
            }, extra_headers=extra)
            return True

        elif url.path == "/api/offsets_db/status":
            try:
                import offset_db_sync
                st = offset_db_sync.get_offset_db_status()
                self._send_json({"success": True, **st})
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "offset_db_version": f"bundled-{__build__}"})
            return True

        elif url.path == "/api/offsets_db/check":
            try:
                import offset_db_sync
                force_val = (params.get("force", ["0"])[0] or "0").lower() in ("1", "true", "yes")
                res = offset_db_sync.check_for_offset_db_updates(force=force_val)
                # Strip raw manifest blob from public API response
                out = {k: v for k, v in res.items() if k != "manifest"}
                self._send_json(out)
            except Exception as e:
                self._send_json({"success": False, "ok": False, "update_available": False, "error": str(e)})
            return True

        elif url.path == "/api/ui_prefs":
            self._send_json({
                "success": True,
                "prefs": load_ui_prefs(),
            })
            return True

        elif url.path == "/api/update/check":
            force_val = (params.get("force", ["0"])[0] or "0").lower() in ("1", "true", "yes")
            info = updater.check_for_updates(force=force_val)
            self._send_json({
                "success": bool(info.get("ok", True)),
                **info,
            })
            return True

        elif url.path == "/api/update/status":
            self._send_json({
                "success": True,
                "boot_id": _SERVER_BOOT_ID,
                **updater.get_update_progress(),
            })
            return True

        elif url.path == "/api/github/auth/status":
            try:
                import github_auth
                self._send_json(github_auth.get_auth_status())
            except Exception as e:
                self._send_json({"authenticated": False, "login": None, "method": None, "device_flow_available": False, "error": str(e)})
            return True

        elif url.path == "/api/ai/status":
            try:
                import spectra_ai
                self._send_json({"success": True, **spectra_ai.get_ai_global_status()})
            except Exception as e:
                self._send_json({"success": False, "ai_enabled": False, "error": str(e)})
            return True

        elif url.path == "/api/reports/history":
            try:
                q_str = params.get("query", [""])[0].strip() or None
                serial_q = params.get("serial", [""])[0].strip() or None
                article_q = params.get("article", [""])[0].strip() or None
                cursor_q = params.get("cursor", [""])[0].strip() or None
                try:
                    lim_q = int(params.get("limit", ["50"])[0])
                except ValueError:
                    lim_q = 50
                res = report_archive.search_reports(
                    query=q_str,
                    serial_number=serial_q,
                    article_number=article_q,
                    limit=lim_q,
                    cursor=cursor_q,
                )
                self._send_json({"success": True, **res})
            except Exception as e:
                self._send_json({"success": False, "error": str(e), "items": []})
            return True

        return False

    def do_GET(self):
        if not self._is_allowed_host():
            self._send_json({"error": "Forbidden host header", "success": False}, status=403)
            return

        url = urlparse(self.path)
        params = parse_qs(url.query)

        if not self._is_allowed_get_request(url.path):
            self._send_json({"error": "Forbidden cross-site API request", "success": False}, status=403)
            return

        if not self._is_valid_api_token(url.path):
            self._send_json({"error": "Unauthorized: missing or invalid X-Spectra-Token", "success": False}, status=401)
            return

        if self._get_telemetry_and_exports(url, params):
            return
        if self._get_mapper(url, params):
            return
        if self._get_hmi(url, params):
            return
        if self._get_system_and_history(url, params):
            return

        # Static Assets (Compiled React App in web/dist)
        self._serve_static(url.path)
