#!/usr/bin/env python3
"""SPECTRA Web Server mapper session lookup, raw sensor decoding, and advisor health scoring."""

import time
from typing import Dict, Any, Optional, Tuple, List

import serial_io
import stats_collector as sc
import memory_mapper

from spectra_web import state as _wstate
from spectra_web.state import _session_lock
from spectra_web.prefs import DEFAULT_SENSOR_MAPPINGS, load_custom_sensor_mappings
from spectra_web.security import is_valid_port

def serialize_register_entry(r: memory_mapper.RegisterEntry) -> Dict[str, Any]:
    return {
        "addr": r.addr,
        "hex_addr": r.hex_addr,
        "val": r.val,
        "val_hex": f"0x{r.val:04X}",
        "val_dec": r.val,
        "status": r.status,
        "name": r.name,
        "desc": r.desc,
        "category": r.category,
        "unit": r.unit,
        "baseline_val": r.baseline_val,
        "baseline_hex": f"0x{r.baseline_val:04X}",
        "delta": r.delta,
        "is_changed": r.is_changed,
        "bits_flipped": r.bits_flipped,
        "high_byte": r.high_byte,
        "low_byte": r.low_byte,
        "signed_val": r.signed_val,
        "ascii_repr": r.ascii_repr,
    }


def _canonical_port(port: str) -> str:
    norm = serial_io.normalize_port_name(port)
    if norm.upper().startswith(("COM", "\\\\.\\COM")):
        return norm.upper()
    return norm


def _get_or_create_mapper(port: str) -> Tuple[Optional[memory_mapper.MemoryMapperEngine], Optional[str]]:
    if not port or not is_valid_port(port):
        return None, "Invalid or missing serial port"

    norm_port = _canonical_port(port)
    if _wstate._active_session is not None and _canonical_port(_wstate._current_port) != norm_port:
        try:
            _wstate._active_session.close()
        except Exception:
            pass
        _wstate._active_session = None
        _wstate._mapper_engine = None

    if _wstate._active_session is not None and _wstate._active_session.conn is not None and not _wstate._active_session.conn.is_open:
        try:
            _wstate._active_session.conn.close()
        except Exception:
            pass
        _wstate._active_session.conn = None
        _wstate._mapper_engine = None

    conn = (
        _wstate._active_session.conn
        if (_wstate._active_session is not None and _wstate._active_session.conn is not None and _wstate._active_session.conn.is_open)
        else None
    )
    if conn is None:
        conn = serial_io.JuraSerialConnection(norm_port)
        _wstate._mapper_engine = None

    det_vendor = getattr(conn, "_detected_vendor", None)
    det_drv = None
    det_ident = None
    if not det_vendor:
        try:
            from drivers import detect_driver
            det_drv, det_ident = detect_driver(conn)
            if det_drv is not None and det_ident is not None:
                det_vendor = (det_drv.vendor or "jura").strip().lower()
                try:
                    setattr(conn, "_detected_vendor", det_vendor)
                except Exception:
                    pass
        except Exception:
            det_vendor = None

    if det_vendor and str(det_vendor).lower() != "jura":
        vendor_key = str(det_vendor).strip().lower()
        from spectra_engine import SpectraSession
        if not isinstance(_wstate._active_session, SpectraSession):
            cached_sess = getattr(conn, "_cached_spectra_session", None)
            if isinstance(cached_sess, SpectraSession):
                sess = cached_sess
            else:
                sess = SpectraSession(port_name=norm_port, manufacturer=vendor_key, conn=conn)
                sess.driver = det_drv
                sess.identification = det_ident
                try:
                    setattr(conn, "_cached_spectra_session", sess)
                except Exception:
                    pass
            sess._owns_conn = True
            if _wstate._active_session is not None:
                try:
                    _wstate._active_session.conn = None
                except Exception:
                    pass
            _wstate._active_session = sess
        else:
            _wstate._active_session.conn = conn
            _wstate._active_session._owns_conn = True
    elif _wstate._active_session is None:
        _wstate._active_session = sc.JuraStatsSession(port_name=norm_port)
        _wstate._active_session.conn = conn
        if det_vendor:
            _wstate._active_session.detected_vendor = det_vendor
    else:
        _wstate._active_session.conn = conn

    with _wstate._cache_lock:
        _wstate._current_port = norm_port

    if _wstate._mapper_engine is None or _wstate._mapper_engine.conn != _wstate._active_session.conn:
        _wstate._mapper_engine = memory_mapper.MemoryMapperEngine(_wstate._active_session.conn)

    return _wstate._mapper_engine, None


def _decode_nivona_serial_raw_sensors(conn: Any) -> Dict[str, Any]:
    """Poll Nivona serial SMA/SMI telemetry channels without sending Jura ASCII frames."""
    from drivers.nivona.driver import NivonaDriver

    drv = NivonaDriver()
    custom_mappings = load_custom_sensor_mappings()
    fields: List[Dict[str, Any]] = []

    sma_specs = (
        (1, "Coffee Thermoblock NTC", "Thermal", "°C", 0.1, "Nivona Serial Analog[1] coffee thermoblock temperature (0.1 °C/LSB)"),
        (10, "Logic 5V Rail", "Power", "V", 0.001, "Nivona Serial Analog[10] 5V logic rail voltage (mV)"),
        (11, "Actuator 24V Bus", "Power", "V", 0.001, "Nivona Serial Analog[11] 24V actuator rail voltage (mV)"),
        (12, "Mains AC Voltage", "Power", "V", 1.0, "Nivona Serial Analog[12] AC mains line voltage (V)"),
    )
    sma_vals: Dict[int, Optional[int]] = {}
    for ch, name, category, unit, scale, desc in sma_specs:
        val = drv._nsp_read_analog(conn, ch)
        sma_vals[ch] = val
        key = f"SMA_{ch}"
        if val is not None:
            raw_hex = f"{val:04X}"
            val_bin = f"{val:016b}"
            val_bin_spaced = " ".join(val_bin[i:i + 4] for i in range(0, 16, 4))
            scaled = round(val * scale, 2)
            if scale == 0.1:
                formatted = f"{scaled:.1f} {unit}".strip()
            elif scale == 0.001:
                formatted = f"{scaled:.2f} {unit}".strip()
            else:
                formatted = f"{val} {unit}".strip()
            notes = f"{desc}: raw={val} ({formatted})"
        else:
            raw_hex = ""
            val_bin_spaced = ""
            scaled = None
            formatted = "N/A"
            notes = f"{desc}: No Nivona serial reply"

        fields.append({
            "key": key,
            "frame": "SMA",
            "index": ch,
            "raw_hex": raw_hex,
            "raw_dec": val,
            "raw_bin": val_bin_spaced,
            "name": name,
            "category": category,
            "unit": unit,
            "scale": scale,
            "scaled_val": scaled,
            "formatted": formatted,
            "desc": desc,
            "notes": notes,
            "is_custom": False,
        })

    smi_specs = (
        (3, "Brew Group Lock Switch", "Locked / Seated", "Unlocked / Out"),
        (7, "Drip Tray Presence Switch", "Inserted / OK", "Missing / Out"),
        (9, "Pre-Ground Coffee Chute", "Closed / OK", "Lid Open"),
        (11, "Water Tank Float Switch", "Full / Seated", "Empty / Removed"),
    )
    smi_vals: Dict[int, Optional[int]] = {}
    for ch, name, high_lbl, low_lbl in smi_specs:
        val = drv._nsp_read_digital(conn, ch)
        smi_vals[ch] = val
        key = f"SMI_{ch:02d}"
        if val is not None:
            raw_hex = f"{val & 0xFF:02X}"
            val_bin_spaced = f"{val & 0xFF:08b}"
            state_lbl = high_lbl if val != 0 else low_lbl
            formatted = f"{val} ({state_lbl})"
            notes = f"Nivona Serial ReadDigitalIO({ch}) = {val} -> {state_lbl}"
        else:
            raw_hex = ""
            val_bin_spaced = ""
            formatted = "N/A"
            notes = f"Nivona Serial ReadDigitalIO({ch}): No reply"

        fields.append({
            "key": key,
            "frame": "SMI",
            "index": ch,
            "raw_hex": raw_hex,
            "raw_dec": val,
            "raw_bin": val_bin_spaced,
            "name": name,
            "category": "Switches",
            "unit": "state",
            "scale": 1.0,
            "scaled_val": val,
            "formatted": formatted,
            "desc": f"Nivona Serial Digital IO channel {ch}",
            "notes": notes,
            "is_custom": False,
        })

    return {
        "timestamp": time.strftime("%H:%M:%S"),
        "vendor": "Nivona",
        "protocol": "Nivona Serial Binary",
        "frames": {
            "SMA": ", ".join(f"A{ch}={val if val is not None else 'N/A'}" for ch, val in sma_vals.items()),
            "SMI": ", ".join(f"D{ch:02d}={val if val is not None else 'N/A'}" for ch, val in smi_vals.items()),
        },
        "fields": fields,
        "custom_mappings": custom_mappings,
    }


def _decode_raw_sensors(mapper: Any) -> Dict[str, Any]:
    conn = getattr(mapper, "conn", mapper)
    vendor = str(
        getattr(conn, "_detected_vendor", None)
        or getattr(mapper, "_detected_vendor", None)
        or ""
    ).strip().lower()
    if vendor == "nivona":
        return _decode_nivona_serial_raw_sensors(conn)
    if vendor and vendor not in ("jura", "auto"):
        return {
            "timestamp": time.strftime("%H:%M:%S"),
            "vendor": vendor,
            "unsupported": True,
            "message": f"Raw Jura ASCII sensor frames are not supported for vendor '{vendor}'.",
            "frames": {},
            "fields": [],
            "custom_mappings": load_custom_sensor_mappings(),
        }

    # Query raw frames safely
    hz_raw = mapper.query_safe("HZ:", timeout=1.2) or ""
    as_raw = mapper.query_safe("AS:", timeout=1.2) or ""
    cs_raw = mapper.query_safe("CS:", timeout=1.2) or ""
    ic_raw = mapper.query_safe("IC:", timeout=1.2) or ""
    r28_raw = mapper.query_safe("RE:0028", timeout=1.2) or ""

    custom_mappings = load_custom_sensor_mappings()
    fields = []

    # 1. HZ: Frame parsing
    hz_clean = hz_raw.strip()
    if hz_clean.lower().startswith("hz:"):
        hz_clean = hz_clean[3:].strip()
    hz_parts = hz_clean.split(",") if hz_clean else []

    for idx, part in enumerate(hz_parts):
        key = f"HZ_{idx}"
        cfg = custom_mappings.get(key, DEFAULT_SENSOR_MAPPINGS.get(key, {}))
        name = cfg.get("name", f"HZ Field {idx}")
        category = cfg.get("category", "General")
        unit = cfg.get("unit", "")
        scale = float(cfg.get("scale", 1.0))
        desc = cfg.get("desc", f"Volatile HZ operational parameter {idx}")
        is_custom = key in custom_mappings and custom_mappings[key] != DEFAULT_SENSOR_MAPPINGS.get(key)

        raw_hex = part.strip()
        val_dec = None
        val_bin = ""
        scaled_val = None
        formatted = ""

        try:
            val_dec = int(raw_hex, 16)
            bit_len = max(len(raw_hex) * 4, 16)
            val_bin = f"{val_dec:0{bit_len}b}"
            val_bin_spaced = " ".join([val_bin[max(0, i - 4):i] for i in range(len(val_bin), 0, -4)][::-1])
        except ValueError:
            val_bin_spaced = ""

        if val_dec is not None:
            scaled_val = round(val_dec * scale, 2)
            if scale == 0.1:
                formatted = f"{scaled_val:.1f} {unit}".strip()
            elif scale == 1.0:
                formatted = f"{val_dec} {unit}".strip()
            else:
                formatted = f"{scaled_val} {unit}".strip()
        else:
            formatted = raw_hex

        notes = desc
        if idx == 0 and len(raw_hex) >= 7:
            bu_ok = raw_hex[1] == "1" if len(raw_hex) > 1 else False
            mv_busy = raw_hex[2] == "1" if len(raw_hex) > 2 else False
            heat_ready = raw_hex[5] == "1" if len(raw_hex) > 5 else False
            mv_ok = raw_hex[6] == "1" if len(raw_hex) > 6 else False
            notes = f"BU Init: {'OK' if bu_ok else 'Fault'} | Valve: {'Moving' if mv_busy else 'Idle'} | Heater: {'Ready' if heat_ready else 'Heating'} | Valve Init: {'OK' if mv_ok else 'Uninit'}"
        elif idx == 2 and val_dec is not None:
            notes = f"Brew Unit Encoder Position ({val_dec} ticks from home)"
        elif idx == 3 and val_dec is not None:
            vol_ml = round(val_dec / 2.366, 1)
            notes = f"Dispense Cycle Volume: ~{vol_ml} ml ({val_dec} flowmeter pulses)"
        elif idx == 4 and val_dec is not None:
            notes = f"Coffee Thermoblock Temp: {val_dec * 0.1:.1f} °C"
        elif idx == 5 and val_dec is not None:
            notes = f"Steam Thermoblock Temp: {val_dec * 0.1:.1f} °C"
        elif idx == 7 and len(raw_hex) >= 3:
            tray_missing = raw_hex[0] == "1"
            water_low = raw_hex[2] == "1" if len(raw_hex) > 2 else False
            notes = f"Drip Tray: {'MISSING' if tray_missing else 'OK'} | Water Tank: {'EMPTY/LOW' if water_low else 'OK'}"

        fields.append({
            "key": key,
            "frame": "HZ",
            "index": idx,
            "raw_hex": raw_hex,
            "raw_dec": val_dec,
            "raw_bin": val_bin_spaced,
            "name": name,
            "category": category,
            "unit": unit,
            "scale": scale,
            "scaled_val": scaled_val,
            "formatted": formatted,
            "desc": desc,
            "notes": notes,
            "is_custom": is_custom
        })

    # 2. AS: Frame parsing
    as_clean = as_raw.strip()
    if as_clean.lower().startswith("as:"):
        as_clean = as_clean[3:].strip()
    as_parts = as_clean.split(",") if as_clean else []
    off_adc = None
    on_adc = None

    if len(as_parts) >= 2:
        for idx in range(2):
            key = f"AS_{idx}"
            cfg = custom_mappings.get(key, DEFAULT_SENSOR_MAPPINGS.get(key, {}))
            name = cfg.get("name", f"AS Field {idx}")
            unit = cfg.get("unit", "counts")
            scale = float(cfg.get("scale", 1.0))
            desc = cfg.get("desc", "Optical IR ADC reading")
            raw_hex = as_parts[idx].strip()
            sub_hex = raw_hex[-4:] if len(raw_hex) >= 4 else raw_hex
            try:
                val_dec = int(sub_hex, 16)
                val_bin = f"{val_dec:016b}"
                val_bin_spaced = " ".join([val_bin[max(0, i - 4):i] for i in range(len(val_bin), 0, -4)][::-1])
            except ValueError:
                val_dec = None
                val_bin_spaced = ""

            if idx == 0:
                off_adc = val_dec
                notes = f"Ambient Background IR Light (LED OFF): {val_dec} ADC counts"
            else:
                on_adc = val_dec
                notes = f"Reflected IR Light (LED PULSED ON): {val_dec} ADC counts"

            fields.append({
                "key": key,
                "frame": "AS",
                "index": idx,
                "raw_hex": sub_hex,
                "raw_dec": val_dec,
                "raw_bin": val_bin_spaced,
                "name": name,
                "category": "Optical Hopper",
                "unit": unit,
                "scale": scale,
                "scaled_val": val_dec,
                "formatted": f"{val_dec} {unit}".strip() if val_dec is not None else sub_hex,
                "desc": desc,
                "notes": notes,
                "is_custom": key in custom_mappings and custom_mappings[key] != DEFAULT_SENSOR_MAPPINGS.get(key)
            })

        if off_adc is not None and on_adc is not None:
            delta = on_adc - off_adc
            key = "AS_DELTA"
            cfg = custom_mappings.get(key, DEFAULT_SENSOR_MAPPINGS.get(key, {}))
            calib = sc.get_optical_bean_calibration()
            thresh = calib.get("threshold", 115)
            hyst = calib.get("hysteresis", 5)
            beans_ok = (delta >= (thresh - hyst))
            notes = f"Differential Delta: {delta} counts | Threshold: {thresh} ± {hyst} | Status: {'BEANS OK (Beam Reflected)' if beans_ok else 'FILL BEANS (Hopper Empty)'}"
            fields.append({
                "key": key,
                "frame": "AS",
                "index": 2,
                "raw_hex": f"{delta & 0xFFFF:04X}",
                "raw_dec": delta,
                "raw_bin": f"{delta & 0xFFFF:016b}",
                "name": cfg.get("name", "Optical Hopper Differential Delta"),
                "category": "Optical Hopper",
                "unit": "counts",
                "scale": 1.0,
                "scaled_val": delta,
                "formatted": f"{delta} counts ({'BEANS OK' if beans_ok else 'FILL BEANS'})",
                "desc": cfg.get("desc", "Differential IR reflection delta"),
                "notes": notes,
                "is_custom": key in custom_mappings and custom_mappings[key] != DEFAULT_SENSOR_MAPPINGS.get(key)
            })

    # 3. RE:0028 Hardware Fault Latch
    r28_clean = r28_raw.strip()
    if r28_clean.lower().startswith("re:"):
        r28_clean = r28_clean[3:].strip()
    if r28_clean:
        try:
            val_r28 = int(r28_clean, 16)
            val_bin = f"{val_r28:016b}"
            val_bin_spaced = " ".join([val_bin[i:i+4] for i in range(0, 16, 4)])
        except ValueError:
            val_r28 = 0
            val_bin_spaced = ""

        fault_active = (val_r28 != 0)
        fault_notes = "Hardware nominal — No faults latched." if not fault_active else f"ACTIVE FAULT LATCH (Bitmask: 0x{val_r28:04X})"
        key = "RE_0028"
        cfg = custom_mappings.get(key, DEFAULT_SENSOR_MAPPINGS.get(key, {}))
        fields.append({
            "key": key,
            "frame": "RE:0028",
            "index": 0,
            "raw_hex": r28_clean,
            "raw_dec": val_r28,
            "raw_bin": val_bin_spaced,
            "name": cfg.get("name", "Hardware Fault Latch Register"),
            "category": "Safety",
            "unit": "bitmask",
            "scale": 1.0,
            "scaled_val": val_r28,
            "formatted": f"0x{val_r28:04X} ({'NOMINAL' if not fault_active else 'FAULT'})",
            "desc": cfg.get("desc", "16-bit non-volatile hardware safety lockout latch"),
            "notes": fault_notes,
            "is_custom": key in custom_mappings and custom_mappings[key] != DEFAULT_SENSOR_MAPPINGS.get(key)
        })

    # 4. CS: Component Status
    cs_clean = cs_raw.strip()
    if cs_clean.lower().startswith("cs:"):
        cs_clean = cs_clean[3:].strip()
    if cs_clean:
        try:
            val_cs = int(cs_clean, 16)
            val_bin = f"{val_cs:016b}"
            val_bin_spaced = " ".join([val_bin[i:i+4] for i in range(0, 16, 4)])
        except ValueError:
            val_cs = 0
            val_bin_spaced = ""
        key = "CS_0"
        cfg = custom_mappings.get(key, DEFAULT_SENSOR_MAPPINGS.get(key, {}))
        fields.append({
            "key": key,
            "frame": "CS",
            "index": 0,
            "raw_hex": cs_clean,
            "raw_dec": val_cs,
            "raw_bin": val_bin_spaced,
            "name": cfg.get("name", "Component Triac & Actuator State"),
            "category": "Actuators",
            "unit": "bitmask",
            "scale": 1.0,
            "scaled_val": val_cs,
            "formatted": f"0x{val_cs:04X}",
            "desc": cfg.get("desc", "Pump, heater triacs, and valve line states"),
            "notes": f"Actuator bitfield: 0x{val_cs:04X}",
            "is_custom": key in custom_mappings and custom_mappings[key] != DEFAULT_SENSOR_MAPPINGS.get(key)
        })

    # 5. IC: Input Bus State
    ic_clean = ic_raw.strip()
    if ic_clean.lower().startswith("ic:"):
        ic_clean = ic_clean[3:].strip()
    if ic_clean:
        try:
            val_ic = int(ic_clean, 16)
            val_bin = f"{val_ic:016b}"
            val_bin_spaced = " ".join([val_bin[i:i+4] for i in range(0, 16, 4)])
        except ValueError:
            val_ic = 0
            val_bin_spaced = ""
        key = "IC_0"
        cfg = custom_mappings.get(key, DEFAULT_SENSOR_MAPPINGS.get(key, {}))
        fields.append({
            "key": key,
            "frame": "IC",
            "index": 0,
            "raw_hex": ic_clean,
            "raw_dec": val_ic,
            "raw_bin": val_bin_spaced,
            "name": cfg.get("name", "MCU Input Bus Line State"),
            "category": "Hardware",
            "unit": "bitmask",
            "scale": 1.0,
            "scaled_val": val_ic,
            "formatted": f"0x{val_ic:04X}",
            "desc": cfg.get("desc", "Microcontroller digital input line status"),
            "notes": f"Input line states: 0x{val_ic:04X}",
            "is_custom": key in custom_mappings and custom_mappings[key] != DEFAULT_SENSOR_MAPPINGS.get(key)
        })

    return {
        "timestamp": time.strftime("%H:%M:%S"),
        "frames": {
            "HZ": hz_raw,
            "AS": as_raw,
            "CS": cs_raw,
            "IC": ic_raw,
            "RE_0028": r28_raw
        },
        "fields": fields,
        "custom_mappings": custom_mappings
    }


def compute_advisor_health(summary: Dict[str, Any], live_sensors: Optional[Dict[str, Any]] = None) -> Tuple[int, List[Dict[str, str]]]:
    """Runs automated heuristic health analysis matching SPECTRA diagnostic engine."""
    score = 95
    cards: List[Dict[str, str]] = []
    alerts = summary.get("alerts", [])
    maint = summary.get("maintenance", [])
    telem = summary.get("telemetry") if isinstance(summary.get("telemetry"), dict) else {}
    live_src = live_sensors if isinstance(live_sensors, dict) and live_sensors else (
        summary.get("live_sensors") if isinstance(summary.get("live_sensors"), dict) else {}
    )
    sum_errors = summary.get("error_counters") if isinstance(summary.get("error_counters"), dict) else {}
    live_errors = live_src.get("error_counters") if isinstance(live_src.get("error_counters"), dict) else {}
    error_counters: Dict[str, Any] = {**sum_errors, **live_errors}

    vendor_str = str(summary.get("vendor") or summary.get("manufacturer") or "Jura").strip()
    vendor_low = vendor_str.lower()
    is_jura = vendor_low == "jura"
    is_nivona = vendor_low == "nivona"

    def _read_int_metric(*keys: str) -> int:
        for k in keys:
            for src in (error_counters, telem):
                if k in src and src[k] is not None:
                    try:
                        return int(src[k])
                    except (TypeError, ValueError):
                        pass
        return 0

    # 1. Descaling
    decalc_due = False
    decalc_pct = None
    for m in maint:
        lbl = str(m.get("label") or m.get("name") or "").lower()
        if "decalc" in lbl or "descal" in lbl:
            decalc_pct = m.get("percentage")
            if decalc_pct is None:
                decalc_pct = m.get("percent")
            if decalc_pct is not None and decalc_pct > 80:
                decalc_due = True

    decalc_counter = _read_int_metric("decalc_counter")
    descaling_action = (
        "Action: Run complete descaling procedure using Jura 3-phase descaling tablets."
        if is_jura
        else (
            "Action: Run complete descaling procedure using manufacturer-approved Nivona liquid descaler."
            if is_nivona
            else "Action: Run complete descaling procedure using manufacturer-approved descaling agent."
        )
    )

    if decalc_due or (decalc_pct is not None and decalc_pct > 75):
        score -= 10
        cards.append({
            "icon": "⚠️",
            "title": "Thermoblock Descaling Recommended",
            "desc": f"Descaling cycle life progress is at {decalc_pct}%. Heatup efficiency is impacted by calcification.",
            "action": descaling_action,
            "severity": "warn"
        })
    else:
        progress_note = (
            f"Progress: {decalc_pct}%."
            if decalc_pct is not None
            else (f"Raw decalc counter: {decalc_counter:,}." if decalc_counter > 0 else "Progress: 0%.")
        )
        cards.append({
            "icon": "✓",
            "title": "Hydraulic Calcification Within Margin",
            "desc": f"Thermoblock fluid channel resistance is optimal. {progress_note}",
            "action": "Status: Descaling not required at this time.",
            "severity": "ok"
        })

    # 2. Drip Tray Microswitch Bouncing
    tray_trips = _read_int_metric("Drip Tray Missing Trips")
    if tray_trips > 10:
        score -= 5
        cards.append({
            "icon": "🔧",
            "title": f"Drip Tray Microswitch Bouncing ({tray_trips} events)",
            "desc": "High switch trip frequency detected. Potential contact oxidation or loose seating springs.",
            "action": "Action: Inspect metal contact leaf springs on tray backplate; clean with isopropyl alcohol.",
            "severity": "info"
        })

    # 3. Active Blocking Alerts
    for a in alerts:
        if a.get("blocking", False):
            score -= 25
            cards.append({
                "icon": "🔴",
                "title": f"Critical Alert: {a.get('name', 'Machine Error')}",
                "desc": "Appliance is in a lockout state preventing beverage preparation.",
                "action": "Action: Review error code resolution guide before clearing EEPROM faults.",
                "severity": "error"
            })

    # 4. Brew Unit Health (Jura timeout trips + Nivona brew_unit_faults)
    bu_trips = _read_int_metric("Brew Unit Timeout Trips", "brew_unit_faults")
    if bu_trips > 0:
        score -= 8
        cards.append({
            "icon": "⚠️",
            "title": f"Brew Unit Motor Drive Hesitation ({bu_trips} {'events' if is_nivona else 'trips'})",
            "desc": "Motor current peaks or travel timeouts exceeded threshold during mechanical stroke.",
            "action": (
                "Action: Remove and clean brew unit, inspect drive gear & guide rails, and replace worn silicone O-rings."
                if is_nivona
                else "Action: Disassemble brew unit, clean guide rails, and replace silicone O-rings."
            ),
            "severity": "warn"
        })
    else:
        cards.append({
            "icon": "✓",
            "title": "Brew Unit Mechanics in Optimal Tolerance",
            "desc": "Zero encoder jitter recorded. Motor drive torque is within factory specification.",
            "action": "Status: Standard maintenance interval active.",
            "severity": "ok"
        })

    # 5. Additional Vendor Fault Counters (Nivona Serial / Multi-Manufacturer)
    ntc_faults = _read_int_metric("ntc_faults")
    if ntc_faults > 0:
        score -= 10
        cards.append({
            "icon": "🌡️",
            "title": f"Thermoblock NTC Sensor Fault History ({ntc_faults} events)",
            "desc": "Historical NTC thermistor open/short or out-of-range temperature events logged in EEPROM.",
            "action": "Action: Inspect thermoblock NTC resistance curve and connector harness.",
            "severity": "warn",
        })

    no_heat_faults = _read_int_metric("no_heat_faults")
    if no_heat_faults > 0:
        score -= 12
        cards.append({
            "icon": "🔥",
            "title": f"Thermoblock Heating Timeout Faults ({no_heat_faults} events)",
            "desc": "Primary heater failed to reach operating temperature within expected warm-up window.",
            "action": "Action: Verify heater element resistance, thermal cutoff fuses (0.1 Ω), and triac drive.",
            "severity": "error" if no_heat_faults >= 5 else "warn",
        })

    motor_valve_faults = _read_int_metric("motor_valve_faults")
    if motor_valve_faults > 0:
        score -= 8
        cards.append({
            "icon": "⚙️",
            "title": f"Ceramic Multi-Way Valve Faults ({motor_valve_faults} events)",
            "desc": "Multi-way drainage/steam valve indexing errors or encoder timeouts recorded.",
            "action": "Action: Clean ceramic valve rotor, verify home microswitch, and inspect 24V drive.",
            "severity": "warn",
        })

    system_errors = _read_int_metric("system_errors")
    if system_errors > 0:
        score -= 10
        cards.append({
            "icon": "⚠️",
            "title": f"Mainboard System Error Events ({system_errors} logged)",
            "desc": "Internal MCU or bus diagnostic errors recorded in non-volatile memory.",
            "action": "Action: Inspect 5V/24V supply rails, internal bus wiring, and service fault log.",
            "severity": "warn",
        })

    # 6. Mainboard <-> Display Board Interlock Verification
    board_interlock = summary.get("board_interlock") or telem.get("board_interlock")
    if isinstance(board_interlock, dict):
        bi_status = str(board_interlock.get("status") or "").lower()
        bi_msg = str(board_interlock.get("message") or "")
        if bi_status == "mismatch":
            score -= 20
            cards.append({
                "icon": "🔴",
                "title": "Board Interlock Mismatch (Mainboard ↔ Display)",
                "desc": bi_msg or "Mainboard and display sub-MCU belong to different hardware families.",
                "action": "Action: Verify board part numbers before powering actuators; replace incompatible board.",
                "severity": "error",
            })
        elif bi_status == "warning":
            score -= 8
            cards.append({
                "icon": "⚠️",
                "title": "Board Interlock Firmware Revision Warning",
                "desc": bi_msg or "Mainboard and display firmware pairing is outside the factory interlock matrix.",
                "action": "Action: Verify display/mainboard firmware compatibility if UI or bus timeouts occur.",
                "severity": "warn",
            })

    # 7. Extended Mechanical Wear Telemetry (Brew Unit Inits & Grinder Runtime)
    bu_inits = _read_int_metric("bu_initializations")
    switch_ons = _read_int_metric("switch_ons")
    total_cups = int(summary.get("total_cups") or telem.get("total_cups") or 0)
    if bu_inits > 0 and total_cups >= 200:
        if bu_inits > int(total_cups * 1.8) and bu_inits > (total_cups + switch_ons * 2 + 500):
            score -= 5
            ratio = round((bu_inits / float(total_cups)) * 100.0, 1)
            cards.append({
                "icon": "🔧",
                "title": f"Elevated Brew Unit Initializations ({bu_inits:,} cycles)",
                "desc": f"Brew unit initialized {ratio} times per 100 cups ({total_cups:,} total cups), suggesting frequent re-homing or sticky travel.",
                "action": "Action: Inspect brew unit encoder, motor current, and silicone O-ring drag during bench service.",
                "severity": "warn",
            })

    grinder_sec = _read_int_metric("grinder_seconds")
    if grinder_sec >= 36000:
        g_hrs = round(grinder_sec / 3600.0, 1)
        cards.append({
            "icon": "⚙️",
            "title": f"High Grinder Cumulative Runtime ({g_hrs} h)",
            "desc": f"Grinder motor has logged {grinder_sec:,} seconds ({g_hrs} hours) of cumulative milling.",
            "action": "Action: Inspect conical burr sharpness and grind fineness calibration.",
            "severity": "info",
        })

    final_score = max(20, min(100, score))
    return final_score, cards

