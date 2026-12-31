#!/usr/bin/env python3
"""
SPECTRA - Nivona Appliance Driver
Supports Nivona CafeRomatica (NICR 5xx, 6xx, 7xx, 8xx, 9xx, 10xx, NIVO 810x) series.
Engineered for Nivona electronic architecture:
- Primary wired RJ12 protocol: Nivona Serial Binary Framing (`S` 0x53 .. `E` 0x45, ~sum checksum, 9600 8N1)
  verified live on Nivona NICR 758 (Type 0573 / EF573, ATmega324PA) via RJ12 UART service adapter.
- Legacy / Demo fallback: Cleartext ASCII (`TY:`, `RE:`, `HZ:`).
"""

from typing import Dict, List, Any, Optional, Callable, Tuple
import re

from drivers.base import (
    BaseApplianceDriver,
    ApplianceCapabilities,
    ApplianceIdentification,
    ApplianceTelemetry,
    BeverageCounter,
    MaintenanceMetric,
)
from .ble_transport import (
    NIVONA_BLE_BEVERAGE_REGISTERS,
    NIVONA_BLE_INTAKE_REGISTERS,
    NIVONA_BLE_MAINTENANCE_REGISTERS,
    NIVONA_BLE_CARE_REGISTERS,
    NIVONA_BLE_SETTINGS_REGISTERS,
    NIVONA_BLE_FAULT_REGISTERS,
    ble_query_readonly as _ble_query_readonly,
)
from .serial_catalog import (
    NIVONA_ERROR_CODES,
    NIVONA_MODEL_CATALOG,
    _NIVONA_SERIAL_CATALOG_CACHE,
    _NIVONA_SERIAL_CATALOG_PATH,
    _load_nivona_serial_catalog,
    _read_int_field,
    nivona_required_eeprom_pages,
    get_nivona_family_profile,
    normalize_nivona_family_id,
    parse_nivona_eeprom_with_profile,
    parse_nivona_ef573_eeprom_block1,
    parse_nivona_error_log_struct,
)
from .serial_protocol import (
    NSP_ACK,
    NSP_END,
    NSP_NACK,
    NSP_START,
    NivonaSerialProtocolMixin,
    build_nivona_telegram,
    parse_nivona_program_version,
    verify_nivona_checksum,
)


class NivonaDriver(NivonaSerialProtocolMixin, BaseApplianceDriver):
    """Nivona CafeRomatica appliance driver for SPECTRA (Nivona serial binary RJ12 + ASCII fallback)."""

    vendor: str = "Nivona"
    name: str = "Nivona CafeRomatica Module"
    supported_baudrates: List[int] = [9600, 38400, 460800]
    capabilities: ApplianceCapabilities = ApplianceCapabilities(
        has_live_sensors=True,
        has_thermal_sensors=True,
        has_dual_heaters=False,
        has_flowmeter=True,
        has_beverage_counters=True,
        has_maintenance_counters=True,
        has_lifetime_metrics=True,
        has_active_alerts=True,
        has_actuator_tests=False,
    )

    # ------------------------------------------------------------------
    # Nivona Serial Binary Probe
    # ------------------------------------------------------------------

    def _nsp_probe(self, conn: Any) -> Optional[ApplianceIdentification]:
        """Probe via authentic Nivona serial ReadProgramVersion ('SVE') + Ident ('SF') + Serial ('SEL')."""
        ver_raw = self._nsp_xfer(
            conn,
            build_nivona_telegram(ord("V"), has_checksum=False),
            expected_len=11,
            timeout=0.15,
            check_crc=False,
            retries=2,
            retry_delay=0.02,
        )
        parsed = parse_nivona_program_version(ver_raw) if ver_raw else None
        if not parsed:
            return None

        machine_type, sw_pkg = parsed

        # ReadIdentification ('SF<chk>E' -> 20B)
        ident_str = ""
        id_raw = self._nsp_xfer(conn, build_nivona_telegram(ord("F")), expected_len=20, timeout=0.6, retries=3)
        if id_raw and id_raw[1] == ord("F"):
            ident_str = id_raw[2:18].split(b"\x00", 1)[0].decode("ascii", errors="replace").rstrip("-").strip()

        # ReadSerialNumber ('SEL<chk>E' -> 25B)
        serial_str = ""
        sn_raw = self._nsp_xfer(conn, build_nivona_telegram(ord("E"), ord("L")), expected_len=25, timeout=0.6, retries=3)
        if sn_raw and sn_raw[1] == ord("E") and sn_raw[2] == ord("L"):
            serial_str = sn_raw[3:23].decode("ascii", errors="replace").strip("\x00 ")

        # Resolve exact model: serial 3-digit prefix (e.g. '758573...' -> '0758') > catalog article > ident > machine_type
        profile = get_nivona_family_profile(machine_type, sw_pkg)
        matched_model: Optional[str] = None
        if len(serial_str) >= 3 and serial_str[:3].isdigit():
            matched_model = NIVONA_MODEL_CATALOG.get(f"0{serial_str[:3]}")
        if not matched_model and profile and ident_str:
            cat_models = profile.get("models") or {}
            for art_key, art_name in cat_models.items():
                if art_key.rstrip("-").strip().upper() == ident_str.upper():
                    matched_model = art_name
                    break
        if not matched_model and ident_str:
            for code, title in NIVONA_MODEL_CATALOG.items():
                if code.lstrip("0") and code.lstrip("0") in ident_str:
                    matched_model = title
                    break
        if not matched_model:
            matched_model = NIVONA_MODEL_CATALOG.get(machine_type)

        ef_code = f"EF{machine_type.lstrip('0') or machine_type}"
        model_label = matched_model or f"Nivona CafeRomatica ({ident_str or ef_code})"
        raw_ident = f"{machine_type}{sw_pkg}" + (f" ({ident_str})" if ident_str else "")
        active_baud = int(getattr(conn, "baudrate", 9600) or 9600)

        ident = ApplianceIdentification(
            vendor="Nivona",
            model=model_label,
            serial_number=serial_str or None,
            firmware_version=f"{ef_code} {sw_pkg}".strip(),
            protocol_name=f"Nivona Serial Binary ({active_baud} 8N1)",
            raw_ident=raw_ident,
        )
        try:
            setattr(conn, "_cached_nsp_ident", ident)
            setattr(conn, "_cached_ef", ef_code)
            setattr(conn, "_cached_nsp_mtype", machine_type)
            setattr(conn, "_cached_nsp_sw_pkg", sw_pkg)
            setattr(conn, "_detected_vendor", "nivona")
        except Exception:
            pass
        io_analog = ((profile or {}).get("io") or {}).get("analog") or {}
        has_flow = any(v.get("kind") == "flow" for v in io_analog.values())
        has_dual = any(v.get("id") in ("heater_steam", "heater_milk") for v in io_analog.values())
        self.capabilities = ApplianceCapabilities(
            has_live_sensors=True,
            has_thermal_sensors=True,
            has_dual_heaters=has_dual,
            has_flowmeter=has_flow,
            has_beverage_counters=True,
            has_maintenance_counters=True,
            has_lifetime_metrics=True,
            has_active_alerts=True,
            has_actuator_tests=False,
        )
        return ident

    # ------------------------------------------------------------------
    # BLE H* Binary Transport Helpers (AD00 / AD03 TX / AD02 Notify)
    # ------------------------------------------------------------------

    @staticmethod
    def _is_ble_conn(conn: Any) -> bool:
        return bool(
            getattr(conn, "is_ble", False)
            and not getattr(conn, "is_jura_ble", False)
            and hasattr(conn, "ble_session_setup")
        )

    def ble_query_readonly(self, conn: Any, raw_cmd: str) -> Dict[str, Any]:
        """Execute a strictly read-only Nivona BLE H* diagnostic command."""
        if not self._is_ble_conn(conn):
            return {"ok": False, "error": "Active connection is not a Nivona BLE H* transport."}
        return _ble_query_readonly(conn, raw_cmd)

    def _ble_probe(self, conn: Any) -> Optional[ApplianceIdentification]:
        """Probe Nivona BLE H* peripheral via HU -> HV + HA(2/3/4)."""
        if not self._is_ble_conn(conn):
            return None
        if not conn.ble_session_setup():
            return None

        ver_str = conn.ble_read_version() or ""
        parsed = parse_nivona_program_version(ver_str.encode("ascii", errors="ignore")) if ver_str else None
        machine_type = parsed[0] if parsed else ""
        sw_pkg = parsed[1] if parsed else ver_str

        ident_str = (conn.ble_read_string(2) or "").rstrip("-").strip()
        serial_str = (conn.ble_read_string(3) or "").strip()

        matched_model: Optional[str] = None
        if len(serial_str) >= 4 and serial_str[:4].isdigit():
            matched_model = NIVONA_MODEL_CATALOG.get(serial_str[:4])
        if not matched_model and len(serial_str) >= 3 and serial_str[:3].isdigit():
            matched_model = NIVONA_MODEL_CATALOG.get(f"0{serial_str[:3]}")
        if not matched_model and ident_str:
            for code, title in NIVONA_MODEL_CATALOG.items():
                if code.lstrip("0") and code.lstrip("0") in ident_str:
                    matched_model = title
                    break
        if not matched_model and machine_type:
            matched_model = NIVONA_MODEL_CATALOG.get(machine_type)

        ef_code = f"EF{machine_type.lstrip('0') or machine_type}" if machine_type else "EF-BLE"
        model_label = matched_model or f"Nivona CafeRomatica ({ident_str or ef_code})"
        raw_ident = f"{ver_str}" + (f" ({ident_str})" if ident_str else "")

        ident = ApplianceIdentification(
            vendor="Nivona",
            model=model_label,
            serial_number=serial_str or None,
            firmware_version=f"{ef_code} {sw_pkg}".strip(),
            protocol_name="Nivona BLE H* Protocol",
            raw_ident=raw_ident or ef_code,
        )
        try:
            setattr(conn, "_cached_nsp_ident", ident)
            setattr(conn, "_cached_ef", ef_code)
            setattr(conn, "_detected_vendor", "nivona")
        except Exception:
            pass
        self.capabilities = ApplianceCapabilities(
            has_live_sensors=True,
            has_thermal_sensors=False,
            has_dual_heaters=False,
            has_flowmeter=False,
            has_beverage_counters=True,
            has_maintenance_counters=True,
            has_lifetime_metrics=True,
            has_active_alerts=True,
            has_actuator_tests=False,
        )
        return ident

    def _read_live_sensors_ble(
        self,
        conn: Any,
        fast_poll: bool = False,
        ident: Optional[ApplianceIdentification] = None,
    ) -> Optional[Dict[str, Any]]:
        """Read live process status (HX) and care progress (HR 600..641) over BLE H*."""
        if not self._is_ble_conn(conn):
            return None
        cached_ident = ident or getattr(conn, "_cached_nsp_ident", None)
        if cached_ident is None:
            cached_ident = self._ble_probe(conn)
        if cached_ident is None:
            return None

        hx = conn.ble_read_process_status() or {
            "process": -1,
            "sub_process": 0,
            "message": 0,
            "progress": 0,
            "process_name": "Unknown",
            "readiness": "Unknown",
            "active_messages": [],
        }

        care: Dict[str, int] = {}
        if not fast_poll:
            for reg_id, key in NIVONA_BLE_CARE_REGISTERS.items():
                val = conn.ble_read_register(reg_id)
                if val is not None:
                    care[key] = val

        sensors: List[Dict[str, Any]] = [
            {
                "id": "ble_process",
                "name": "Machine Process State (HX)",
                "value": hx["process"],
                "unit": "",
                "status": hx["process_name"],
                "ok": hx["process"] >= 0 and hx["message"] == 0,
                "details": f"process={hx['process']}, sub={hx['sub_process']}, msg={hx['message']}, progress={hx['progress']}%",
            }
        ]
        for key, label in (
            ("descale_pct", "Descale Progress"),
            ("clean_bu_pct", "Brew Unit Cleaning Progress"),
            ("clean_frother_pct", "Frother Cleaning Progress"),
            ("filter_pct", "Filter Progress"),
        ):
            if key in care:
                warn_key = key.replace("_pct", "_warn")
                warn_val = care.get(warn_key, 0)
                sensors.append({
                    "id": key,
                    "name": label,
                    "value": care[key],
                    "unit": "%",
                    "status": "Due" if warn_val else "OK",
                    "ok": warn_val == 0,
                    "details": f"BLE HR care metric ({care[key]}%, warn={warn_val})",
                })

        alerts: List[Dict[str, Any]] = []
        for msg_text in hx.get("active_messages", []):
            alerts.append({
                "name": msg_text,
                "details": f"Active BLE HX alert (code {hx.get('message')})",
                "blocking": True,
                "level": "WARNING",
            })
        for warn_key, label in (
            ("descale_warn", "Descaling Required"),
            ("clean_bu_warn", "Brew Unit Cleaning Required"),
            ("clean_frother_warn", "Frother Cleaning Required"),
            ("filter_warn", "Filter Replacement Required"),
        ):
            if care.get(warn_key, 0):
                alerts.append({
                    "name": label,
                    "details": "Active BLE maintenance warning flag",
                    "blocking": False,
                    "level": "WARNING",
                })

        readiness = hx.get("readiness", "Ready")
        msg_mask = int(hx.get("message", 0) or 0)
        hx_ok = hx["process"] >= 0
        tank_ok = not bool(msg_mask & 1)
        tray_ok = not bool(msg_mask & (2 | 4))
        brew_ok = not bool(msg_mask & 8)
        beans_ok = not bool(msg_mask & 16)
        chute_ok = not bool(msg_mask & 32)
        switches: List[Dict[str, Any]] = [
            {
                "id": "water_tank",
                "name": "Water Tank (BLE HX)",
                "status": ("OK / Seated" if tank_ok else "Refill / Missing") if hx_ok else "No HX Frame",
                "ok": tank_ok if hx_ok else False,
                "badge": ("OK" if tank_ok else "REFILL") if hx_ok else "NO FRAME",
                "details": f"Derived from BLE HX message mask (0x{msg_mask:04X})",
                "icon": "💧",
            },
            {
                "id": "drip_tray",
                "name": "Drip Tray / Grounds (BLE HX)",
                "status": ("OK / Inserted" if tray_ok else "Empty / Insert Tray") if hx_ok else "No HX Frame",
                "ok": tray_ok if hx_ok else False,
                "badge": ("OK" if tray_ok else "CHECK") if hx_ok else "NO FRAME",
                "details": f"Derived from BLE HX message mask (0x{msg_mask:04X})",
                "icon": "📥",
            },
            {
                "id": "brew_group",
                "name": "Brew Group (BLE HX)",
                "status": ("Locked / Seated" if brew_ok else "Insert Brew Unit") if hx_ok else "No HX Frame",
                "ok": brew_ok if hx_ok else False,
                "badge": ("OK" if brew_ok else "MISSING") if hx_ok else "NO FRAME",
                "details": f"Derived from BLE HX message mask (0x{msg_mask:04X})",
                "icon": "⚙️",
            },
            {
                "id": "coffee_beans",
                "name": "Coffee Bean Hopper (BLE HX)",
                "status": ("OK" if beans_ok else "Fill Coffee Beans") if hx_ok else "No HX Frame",
                "ok": beans_ok if hx_ok else False,
                "badge": ("OK" if beans_ok else "REFILL") if hx_ok else "NO FRAME",
                "details": f"Derived from BLE HX message mask (0x{msg_mask:04X})",
                "icon": "🫘",
            },
            {
                "id": "preground_chute",
                "name": "Pre-Ground Chute Lid (BLE HX)",
                "status": ("Closed" if chute_ok else "Close Lid") if hx_ok else "No HX Frame",
                "ok": chute_ok if hx_ok else False,
                "badge": ("CLOSED" if chute_ok else "OPEN") if hx_ok else "NO FRAME",
                "details": f"Derived from BLE HX message mask (0x{msg_mask:04X})",
                "icon": "🚪",
            },
        ]

        ef_code = ""
        m_ef = re.search(r"\b(EF\d+)\b", str(cached_ident.firmware_version or cached_ident.raw_ident or ""), re.IGNORECASE)
        if m_ef:
            ef_code = m_ef.group(1).upper()
        else:
            m_d = re.match(r"^(\d{4})", str(cached_ident.firmware_version or ""))
            if m_d:
                d = m_d.group(1)
                ef_code = f"EF{d.lstrip('0') or d}"

        return {
            "online": True,
            "vendor": "Nivona",
            "model": cached_ident.model,
            "protocol": cached_ident.protocol_name,
            "readiness": readiness,
            "status": "READY" if readiness == "Ready" else "ATTENTION",
            "switches": switches,
            "sensors": sensors,
            "alerts": alerts,
            "telemetry": {
                "is_dual_heater": False,
                "heater_count": 1,
                "heater_coffee_c": None,
                "heater_coffee_str": "Not Exposed over BLE",
                "heater_coffee_status": hx["process_name"],
                "heater_steam_str": "Not Installed (Single Heater)",
                "heater_steam_status": "Not Installed",
                "machine_state_badge": "READY" if readiness == "Ready" else hx["process_name"].upper(),
                "machine_state_status": readiness,
                "flow_pulses": 0,
                "flow_rate_ml_s": 0.0,
                "flow_volume_ml": 0.0,
            },
            "capabilities": {
                "vendor": "Nivona",
                "topology": "nivona_single",
                "protocol": cached_ident.protocol_name,
                "ef_code": ef_code,
                "has_live_frame": hx_ok,
                "has_coffee_temp": False,
                "has_steam_temp": False,
                "has_flowmeter": False,
                "has_bu_encoder": False,
                "has_valve_state": False,
                "has_as_shunt": False,
                "has_bean_sensor": True,
                "has_grounds_sensor": True,
                "has_door_sensor": False,
                "has_cup_sensor": False,
                "has_pressure_sensor": False,
                "has_filter_sensor": False,
            },
            "raw_frames": {
                "primary_cmd": "BLE:HX",
                "primary_raw": f"proc={hx['process']} sub={hx['sub_process']} msg=0x{msg_mask:04X} prog={hx['progress']}%",
                "tokens": [f"HR{k}={v}" for k, v in sorted(care.items())],
                "cs": "",
                "ic": "",
                "as": "",
            },
            "hx_status": hx,
            "care_progress": care,
            "has_as_shunt": False,
            "raw_hz": "",
        }

    # ------------------------------------------------------------------
    # BaseApplianceDriver Implementation
    # ------------------------------------------------------------------

    def probe(self, conn: Any) -> Optional[ApplianceIdentification]:
        """
        Probe interface for Nivona identification.
        1. Nivona BLE H* binary protocol (when connected over ble://).
        2. Authentic Nivona serial binary ReadProgramVersion ('SVE') over RJ12.
        3. Legacy / Demo cleartext ASCII fallback ('TY:' / 'RE:0000').
        """
        try:
            if self._is_ble_conn(conn):
                ble_ident = self._ble_probe(conn)
                if ble_ident is not None:
                    try:
                        setattr(conn, "_cached_ident", ble_ident)
                    except Exception:
                        pass
                    return ble_ident
                return None

            nsp_ident = self._nsp_probe(conn)
            if nsp_ident is not None:
                try:
                    setattr(conn, "_cached_ident", nsp_ident)
                except Exception:
                    pass
                return nsp_ident

            # Legacy / Demo ASCII check: TY: command
            resp = self._query_ascii(conn, "TY:", timeout=1.0)
            if resp and resp.lower().startswith("ty:"):
                raw_ident = resp[3:].strip()
                is_nivona = False
                matched_model = None

                for code, model_title in NIVONA_MODEL_CATALOG.items():
                    if code.lower() in raw_ident.lower():
                        is_nivona = True
                        matched_model = model_title
                        break

                if "nicr" in raw_ident.lower() or "nivo" in raw_ident.lower():
                    is_nivona = True

                if is_nivona:
                    ascii_ident = ApplianceIdentification(
                        vendor="Nivona",
                        model=matched_model or f"Nivona CafeRomatica ({raw_ident})",
                        firmware_version=raw_ident,
                        protocol_name="Nivona Cleartext ASCII",
                        raw_ident=raw_ident,
                    )
                    try:
                        setattr(conn, "_cached_ident", ascii_ident)
                    except Exception:
                        pass
                    return ascii_ident
                # Valid TY: response from a non-Nivona machine (e.g. Jura optical) — don't waste 0.8s on RE:0000
                return None

            # Secondary ASCII check: RE:0000
            re_sn = self._query_ascii(conn, "RE:0000", timeout=0.8)
            if re_sn and re_sn.lower().startswith("re:"):
                val = re_sn[3:].strip()
                for code, model_title in NIVONA_MODEL_CATALOG.items():
                    if code in val:
                        return ApplianceIdentification(
                            vendor="Nivona",
                            model=model_title,
                            serial_number=val,
                            firmware_version=code,
                            protocol_name="Nivona EEPROM Mode",
                            raw_ident=val,
                        )
        except Exception:
            pass

        return None

    def _read_live_sensors_nivona_serial(
        self,
        conn: Any,
        fast_poll: bool = False,
        ident: Optional[ApplianceIdentification] = None,
    ) -> Optional[Dict[str, Any]]:
        """Read live analog/digital sensors via Nivona serial Monitoring ('SMA' / 'SMI'), catalog-driven per EF family."""
        ef_code = ""
        sw_pkg = str(getattr(conn, "_cached_nsp_sw_pkg", "") or "")
        cached_ident = ident or getattr(conn, "_cached_nsp_ident", None)
        if cached_ident is not None:
            for cand_txt in (
                getattr(cached_ident, "ef_code", ""),
                getattr(cached_ident, "firmware_version", ""),
                getattr(cached_ident, "raw_ident", ""),
            ):
                txt = str(cand_txt or "").strip()
                if not txt:
                    continue
                m_ef = re.search(r"\b(EF\d+)\b", txt, re.IGNORECASE)
                if m_ef:
                    ef_code = m_ef.group(1).upper()
                    break
                m_digits = re.match(r"^(\d{4})", txt)
                if m_digits:
                    d = m_digits.group(1)
                    ef_code = f"EF{d.lstrip('0') or d}"
                    break
        if not ef_code:
            cached_ef = str(getattr(conn, "_cached_ef", "") or "").strip()
            if cached_ef:
                ef_code = cached_ef.upper() if cached_ef.upper().startswith("EF") else f"EF{cached_ef.lstrip('0') or cached_ef}"
        if not ef_code and not getattr(conn, "_nsp_sve_probed", False):
            try:
                setattr(conn, "_nsp_sve_probed", True)
            except Exception:
                pass
            ver_raw = self._nsp_xfer(
                conn,
                build_nivona_telegram(ord("V"), has_checksum=False),
                expected_len=11,
                timeout=0.3,
                check_crc=False,
            )
            parsed_ver = parse_nivona_program_version(ver_raw) if ver_raw else None
            if parsed_ver:
                mtype, sw_pkg = parsed_ver
                ef_code = f"EF{mtype.lstrip('0') or mtype}"
                try:
                    setattr(conn, "_cached_ef", ef_code)
                    setattr(conn, "_cached_nsp_mtype", mtype)
                    setattr(conn, "_cached_nsp_sw_pkg", sw_pkg)
                except Exception:
                    pass
        if not ef_code:
            ef_code = "EF573"

        profile = get_nivona_family_profile(ef_code, sw_pkg)
        io_analog: Dict[str, Dict[str, Any]] = ((profile or {}).get("io") or {}).get("analog") or {}
        io_digital: Dict[str, Dict[str, Any]] = ((profile or {}).get("io") or {}).get("digital") or {}

        # Primary NTC channel (ch 0 on classic AVR 0507/0571/0691; ch 1 on STM32/NIVO)
        ntc_ch = 1
        for ch_s, meta in io_analog.items():
            if meta.get("id") == "heater_coffee":
                ntc_ch = int(ch_s)
                break

        tb_raw = self._nsp_read_analog(conn, ntc_ch)
        if tb_raw is None:
            return None

        has_flow_cap = any(m.get("kind") == "flow" for m in io_analog.values())
        has_dual_cap = any(m.get("id") in ("heater_steam", "heater_milk") for m in io_analog.values())
        has_bean_cap = any(m.get("id") in ("bean_hopper", "bean_level") for m in io_digital.values())
        has_valve_cap = any(m.get("id") == "valve_pos" for m in io_analog.values())
        has_bu_pos_cap = any(m.get("id") == "bu_pos" for m in io_analog.values())

        self.capabilities = ApplianceCapabilities(
            has_live_sensors=True,
            has_thermal_sensors=True,
            has_dual_heaters=has_dual_cap,
            has_flowmeter=has_flow_cap,
            has_beverage_counters=True,
            has_maintenance_counters=True,
            has_lifetime_metrics=True,
            has_active_alerts=True,
            has_actuator_tests=False,
        )

        # Coffee Thermoblock NTC (0.1 °C/LSB on STM32/NIVO; verify range 0..2000)
        temp_c = round(tb_raw / 10.0, 1) if 0 < tb_raw < 2000 else None
        temp_ok = (15.0 <= temp_c <= 130.0) if temp_c is not None else False

        sensors: List[Dict[str, Any]] = [
            {
                "id": "heater_coffee",
                "name": "Coffee Thermoblock",
                "status": f"{temp_c:.1f} °C" if temp_c is not None else "No Reply",
                "ok": temp_ok,
                "badge": f"{temp_c:.1f} °C" if temp_c is not None else "NO FRAME",
                "details": f"Nivona Serial ReadAnalogIO({ntc_ch}) raw={tb_raw} (0.1 °C/LSB)",
                "icon": "☕",
                "value": temp_c,
                "unit": "°C",
            }
        ]

        analog_raw_tokens: List[str] = [f"A{ntc_ch}={tb_raw}"]
        flow_volume_ml = 0.0
        flow_rate_ml_s = 0.0
        steam_temp_c: Optional[float] = None

        # Tier slow-changing power rails (3.3V / 5V / 24V / mains AC): query on tick 0
        # and every 5th poll tick, reusing cached values on intermediate ticks while
        # keeping all dynamic sensors (NTC, flow, brew unit, switches) polled every tick.
        _static_rail_ids = frozenset({
            "rail_3v", "rail_display_3v", "rail_main_3v",
            "rail_5v", "rail_niso_5v", "rail_display_5v", "rail_power_5v",
            "rail_24v", "mains_ac",
        })
        poll_tick = int(getattr(conn, "_nsp_live_poll_tick", 0))
        try:
            setattr(conn, "_nsp_live_poll_tick", poll_tick + 1)
        except Exception:
            pass
        poll_static_rails = (poll_tick % 5 == 0)
        rail_cache = getattr(conn, "_nsp_static_rail_cache", None)
        if not isinstance(rail_cache, dict):
            rail_cache = {}
            try:
                setattr(conn, "_nsp_static_rail_cache", rail_cache)
            except Exception:
                pass

        if io_analog:
            # Poll family-accurate analog channels from IO-Map
            for ch_s, meta in sorted(io_analog.items(), key=lambda kv: int(kv[0])):
                ch = int(ch_s)
                if ch == ntc_ch:
                    continue
                sid = meta.get("id", f"analog_{ch}")
                kind = meta.get("kind", "")
                # In fast_poll, only read dynamic brew channels (current/flow/secondary NTC/power)
                if fast_poll and kind not in ("current", "flow", "ntc", "power"):
                    continue
                # Skip pulse-length and redundant load-only mains channel in normal live view
                if sid in ("flow_pulse_len", "mains_ac_load", "heater_milk_dt", "ntc_2_dt"):
                    continue
                is_static_rail = (sid in _static_rail_ids or kind == "voltage")
                if is_static_rail and not poll_static_rails and ch in rail_cache:
                    val = rail_cache[ch]
                else:
                    val = self._nsp_read_analog(conn, ch, retries=1, timeout=0.12)
                    if is_static_rail and val is not None:
                        rail_cache[ch] = val
                if val is None:
                    continue
                analog_raw_tokens.append(f"A{ch}={val}")
                fac = float(meta.get("factor", 1.0) or 1.0)
                unit = meta.get("unit", "")
                scaled = round(val * fac, 2 if fac < 0.1 else 1) if fac != 1.0 else val
                if sid == "flow_volume":
                    flow_volume_ml = float(scaled)
                elif sid == "flow_rate":
                    flow_rate_ml_s = round(float(scaled) / 60.0, 2) if unit == "ml/min" else float(scaled)
                elif sid in ("heater_steam", "heater_milk") and 0 < val < 2000:
                    steam_temp_c = round(val / 10.0, 1)
                    scaled = steam_temp_c

                ok = True
                icon = "📊"
                if kind == "ntc":
                    ok = 10.0 <= float(scaled) <= 160.0
                    icon = "🔥"
                elif kind == "current":
                    ok = int(val) < 3500
                    icon = "⚙️"
                elif kind == "flow":
                    icon = "🌊"
                elif kind == "power":
                    ok = 0 <= float(scaled) <= 100
                    icon = "🔥"
                elif sid in ("rail_display_3v", "rail_main_3v", "rail_3v"):
                    ok = 2.9 <= float(scaled) <= 3.6
                    icon = "⚡"
                elif sid in ("rail_5v", "rail_niso_5v", "rail_display_5v", "rail_power_5v"):
                    ok = 4.5 <= float(scaled) <= 5.5
                    icon = "⚡"
                elif sid == "rail_24v":
                    ok = 18.0 <= float(scaled) <= 30.0
                    icon = "🔋"
                elif sid == "mains_ac":
                    ok = 100 <= float(scaled) <= 255
                    icon = "🔌"
                elif kind == "position":
                    icon = "🧭"

                status_txt = f"{scaled} {unit}".strip()
                sensors.append({
                    "id": sid,
                    "name": meta.get("name", f"Analog Channel {ch}"),
                    "status": status_txt,
                    "ok": ok,
                    "badge": status_txt,
                    "details": f"Nivona Serial ReadAnalogIO({ch}) raw={val} ({meta.get('keyword', '')})",
                    "icon": icon,
                    "value": scaled,
                    "unit": unit,
                })
        else:
            # Fallback EF573 analog channels (used when nivona_serial_catalog.json is absent)
            def _read_static_rail(ch_num: int) -> Optional[int]:
                if fast_poll:
                    return None
                if not poll_static_rails and ch_num in rail_cache:
                    return rail_cache[ch_num]
                v = self._nsp_read_analog(conn, ch_num)
                if v is not None:
                    rail_cache[ch_num] = v
                return v

            v5_mv = _read_static_rail(10)
            v24_mv = _read_static_rail(11)
            mains_v = _read_static_rail(12)
            analog_raw_tokens.extend([f"A10={v5_mv}", f"A11={v24_mv}", f"A12={mains_v}"])
            if v5_mv is not None:
                sensors.append({
                    "id": "rail_5v",
                    "name": "Logic 5V Rail",
                    "status": f"{v5_mv / 1000.0:.2f} V",
                    "ok": 4500 <= v5_mv <= 5500,
                    "badge": f"{v5_mv / 1000.0:.2f} V",
                    "details": f"Nivona Serial ReadAnalogIO(10) raw={v5_mv} mV",
                    "icon": "⚡",
                    "value": round(v5_mv / 1000.0, 2),
                    "unit": "V",
                })
            if v24_mv is not None:
                sensors.append({
                    "id": "rail_24v",
                    "name": "Actuator 24V Bus",
                    "status": f"{v24_mv / 1000.0:.2f} V",
                    "ok": 18000 <= v24_mv <= 30000,
                    "badge": f"{v24_mv / 1000.0:.2f} V",
                    "details": f"Nivona Serial ReadAnalogIO(11) raw={v24_mv} mV",
                    "icon": "🔋",
                    "value": round(v24_mv / 1000.0, 2),
                    "unit": "V",
                })
            if mains_v is not None:
                sensors.append({
                    "id": "mains_ac",
                    "name": "Mains AC Voltage",
                    "status": f"{mains_v} V AC",
                    "ok": 100 <= mains_v <= 255,
                    "badge": f"{mains_v} V",
                    "details": f"Nivona Serial ReadAnalogIO(12) raw={mains_v} V",
                    "icon": "🔌",
                    "value": mains_v,
                    "unit": "V",
                })

        # Digital IO switches (SMI) — catalog-driven per EF family with EF573 fallback
        switches: List[Dict[str, Any]] = []
        alerts: List[Dict[str, Any]] = []
        digital_states: Dict[int, int] = {}
        switches_ok = True

        if io_digital:
            for ch_s, meta in sorted(io_digital.items(), key=lambda kv: int(kv[0])):
                ch = int(ch_s)
                grp = meta.get("group", "safety")
                if fast_poll and grp == "actuator":
                    continue
                d_val = self._nsp_read_digital(conn, ch, retries=1, timeout=0.12)
                if d_val is None:
                    continue
                digital_states[ch] = d_val
                sid = meta.get("id", f"digital_{ch}")
                name = meta.get("name", f"Digital Channel {ch}")
                icon = meta.get("icon", "🔘")
                ok_when = int(meta.get("ok_when", 1))
                if grp == "actuator":
                    active = bool(d_val)
                    switches.append({
                        "id": sid,
                        "name": name,
                        "status": "Active / ON" if active else "Idle / OFF",
                        "ok": True,
                        "badge": "ON" if active else "OFF",
                        "details": f"Nivona Serial ReadDigitalIO({ch}) = {d_val} ({meta.get('keyword', '')})",
                        "icon": icon,
                    })
                else:
                    # Nivona STM32 boards (verified live on NICR-790C SMI(7)) may return
                    # non-zero multi-state values (e.g. 1 or 2) when a switch is OK/present.
                    is_ok = (d_val != 0) if ok_when == 1 else (d_val == 0)
                    is_blocking = sid in ("water_tank", "drip_tray", "brew_group", "powder_chute")
                    fail_badges = {
                        "water_tank": ("Full / Seated", "Empty / Removed", "REFILL"),
                        "drip_tray": ("Inserted", "Tray Missing / Out", "MISSING"),
                        "drip_tray_full": ("OK / Not Full", "Tray Full", "FULL"),
                        "brew_group": ("Locked in Place", "Brew Group Unlocked / Out", "MISSING"),
                        "powder_chute": ("Closed", "Lid Open", "OPEN"),
                        "bean_hopper": ("Closed", "Hopper Lid Open", "OPEN"),
                        "bean_level": ("OK / Beans Present", "Refill Beans", "REFILL"),
                    }
                    ok_txt, fail_txt, fail_badge = fail_badges.get(sid, ("OK / Nominal", "Triggered / Open", "CHECK"))
                    if not is_ok:
                        if is_blocking:
                            switches_ok = False
                        alerts.append({
                            "name": f"{name}: {fail_txt}",
                            "details": f"Nivona Serial ReadDigitalIO({ch}) = {d_val} (expected {ok_when})",
                            "blocking": is_blocking,
                        })
                    switches.append({
                        "id": sid,
                        "name": name,
                        "status": ok_txt if is_ok else fail_txt,
                        "ok": is_ok,
                        "badge": "OK" if is_ok else fail_badge,
                        "details": f"Nivona Serial ReadDigitalIO({ch}) = {d_val} ({meta.get('keyword', '')})",
                        "icon": icon,
                    })
        else:
            d_tank = self._nsp_read_digital(conn, 11)
            d_tray = self._nsp_read_digital(conn, 7)
            d_brew = self._nsp_read_digital(conn, 3)
            d_chute = self._nsp_read_digital(conn, 9)
            for ch, val in ((3, d_brew), (7, d_tray), (9, d_chute), (11, d_tank)):
                if val is not None:
                    digital_states[ch] = val
            tank_ok = (d_tank != 0) if d_tank is not None else False
            tray_ok = (d_tray != 0) if d_tray is not None else False
            brew_ok = (d_brew != 0) if d_brew is not None else False
            chute_closed = (d_chute != 0) if d_chute is not None else False
            switches_ok = tank_ok and tray_ok and brew_ok and chute_closed
            switches.extend([
                {
                    "id": "water_tank",
                    "name": "Water Tank Float Switch",
                    "status": "No Reply" if d_tank is None else ("Full / Seated" if tank_ok else "Empty / Removed"),
                    "ok": tank_ok,
                    "badge": "NO REPLY" if d_tank is None else ("OK" if tank_ok else "REFILL"),
                    "details": f"Nivona Serial ReadDigitalIO(11) = {d_tank}",
                    "icon": "💧",
                },
                {
                    "id": "drip_tray",
                    "name": "Drip Tray Sensor",
                    "status": "No Reply" if d_tray is None else ("Inserted" if tray_ok else "Tray Missing / Out"),
                    "ok": tray_ok,
                    "badge": "NO REPLY" if d_tray is None else ("OK" if tray_ok else "MISSING"),
                    "details": f"Nivona Serial ReadDigitalIO(7) = {d_tray}",
                    "icon": "📥",
                },
                {
                    "id": "brew_group",
                    "name": "Brew Group Presence Switch",
                    "status": "No Reply" if d_brew is None else ("Locked in Place" if brew_ok else "Brew Group Unlocked / Out"),
                    "ok": brew_ok,
                    "badge": "NO REPLY" if d_brew is None else ("OK" if brew_ok else "MISSING"),
                    "details": f"Nivona Serial ReadDigitalIO(3) = {d_brew}",
                    "icon": "⚙️",
                },
                {
                    "id": "powder_chute",
                    "name": "Pre-Ground Coffee Chute",
                    "status": "No Reply" if d_chute is None else ("Closed" if chute_closed else "Lid Open"),
                    "ok": chute_closed,
                    "badge": "NO REPLY" if d_chute is None else ("OK" if chute_closed else "OPEN"),
                    "details": f"Nivona Serial ReadDigitalIO(9) = {d_chute}",
                    "icon": "🥄",
                },
            ])
            if d_tank is not None and not tank_ok:
                alerts.append({"name": "Water Tank Empty / Removed", "details": "Refill or seat water tank", "blocking": True})
            if d_tray is not None and not tray_ok:
                alerts.append({"name": "Drip Tray Missing / Out", "details": "Insert drip tray", "blocking": True})
            if d_brew is not None and not brew_ok:
                alerts.append({"name": "Brew Group Unlocked / Out", "details": "Seat and lock brew group", "blocking": True})
            if d_chute is not None and not chute_closed:
                alerts.append({"name": "Pre-Ground Coffee Chute Open", "details": "Close pre-ground coffee lid", "blocking": True})

        ready_ok = temp_ok and (temp_c is not None and temp_c >= 60.0) and switches_ok
        if not switches_ok:
            readiness = "Service Required"
        elif ready_ok:
            readiness = "Ready"
        elif temp_ok:
            readiness = "Heating"
        else:
            readiness = "Check Sensor"

        switches.append({
            "id": "machine_ready",
            "name": "Appliance Operating State",
            "status": (
                "Ready / Nominal (Nivona Serial Live)"
                if ready_ok
                else ("Not Ready (Check Contacts)" if not switches_ok else f"Heating / Standby ({temp_c} °C)")
            ),
            "ok": ready_ok,
            "badge": "READY" if ready_ok else ("CHECK" if not switches_ok else "HEATING"),
            "details": f"Nivona Serial Analog[{ntc_ch}]={tb_raw} ({temp_c} °C), digital={digital_states}",
            "icon": "☕",
        })

        return {
            "protocol": "Nivona Serial Binary",
            "readiness": readiness,
            "switches": switches,
            "sensors": sensors,
            "alerts": alerts,
            "telemetry": {
                "is_dual_heater": has_dual_cap,
                "heater_count": 2 if has_dual_cap else 1,
                "heater_coffee_c": temp_c,
                "heater_coffee_str": f"{temp_c:.1f} °C" if temp_c is not None else "No Frame",
                "heater_coffee_status": "Ready to Brew" if ready_ok else "Heating",
                "heater_steam_c": steam_temp_c,
                "heater_steam_str": (
                    f"{steam_temp_c:.1f} °C"
                    if steam_temp_c is not None
                    else ("No Frame" if has_dual_cap else "Not Installed (Single Heater)")
                ),
                "heater_steam_status": "Active" if steam_temp_c is not None else "Not Installed",
                "machine_state_badge": "READY" if ready_ok else "HEATING",
                "machine_state_status": readiness,
                "flow_pulses": 0,
                "flow_rate_ml_s": flow_rate_ml_s,
                "flow_volume_ml": flow_volume_ml,
            },
            "capabilities": {
                "vendor": "Nivona",
                "topology": "nivona_dual" if has_dual_cap else "nivona_single",
                "protocol": "Nivona Serial Binary",
                "ef_code": ef_code,
                "has_live_frame": True,
                "has_coffee_temp": temp_c is not None,
                "has_steam_temp": steam_temp_c is not None,
                "has_flowmeter": has_flow_cap,
                "has_bu_encoder": has_bu_pos_cap,
                "has_valve_state": has_valve_cap,
                "has_as_shunt": False,
                "has_bean_sensor": has_bean_cap,
                "has_grounds_sensor": any(m.get("id") == "drip_tray_full" for m in io_digital.values()),
                "has_door_sensor": False,
                "has_cup_sensor": False,
                "has_pressure_sensor": False,
                "has_filter_sensor": False,
            },
            "raw_frames": {
                "primary_cmd": f"NSP:SMA({ntc_ch})",
                "primary_raw": " ".join(analog_raw_tokens),
                "tokens": [f"D{k}={v}" for k, v in sorted(digital_states.items())],
                "cs": "",
                "ic": "",
                "as": "",
            },
            "raw_hz": "",
        }

    def read_live_sensors(self, conn: Any, fast_poll: bool = False) -> Dict[str, Any]:
        """
        Query real-time hardware microswitches and thermal status.
        Prefers Nivona serial binary monitoring ('SMA'/'SMI') on real hardware; falls back to ASCII 'HZ:'.
        """
        switches: List[Dict[str, Any]] = []
        sensors: List[Dict[str, Any]] = []
        alerts: List[Dict[str, Any]] = []

        try:
            # 0. BLE H* live status path
            if self._is_ble_conn(conn):
                ble_live = self._read_live_sensors_ble(conn, fast_poll=fast_poll)
                if ble_live is not None:
                    return ble_live

            # 1. Try authentic Nivona serial binary monitoring first
            nsp_live = self._read_live_sensors_nivona_serial(conn, fast_poll=fast_poll)
            if nsp_live is not None:
                return nsp_live

            # 2. Fallback: ASCII HZ: (Hardware Zustand — Demo / Legacy)
            hz_raw = self._query_ascii(conn, "HZ:", timeout=1.0)
            got_frame = bool(hz_raw and hz_raw.startswith("hz:"))
            if got_frame:
                payload_str = hz_raw[3:].strip()
                parts = [p.strip() for p in payload_str.split(",")] if "," in payload_str else payload_str.split()
            else:
                parts = []

            is_demo_conn = bool(getattr(conn, "is_demo", False))
            has_valid = got_frame or is_demo_conn

            tank_ok = True
            tray_ok = True
            brew_unit_in = True
            grounds_ok = True

            if len(parts) >= 8:
                try:
                    w0 = int(parts[0], 16)
                    tank_ok = not bool(w0 & 0x01)
                    tray_ok = not bool(w0 & 0x02)
                    brew_unit_in = not bool(w0 & 0x04)
                    grounds_ok = not bool(w0 & 0x08)
                except Exception:
                    pass

            switches.append({
                "id": "water_tank",
                "name": "Water Tank Float Switch",
                "status": ("Full / Seated" if tank_ok else "Empty / Missing") if has_valid else "No HZ: Reply",
                "ok": tank_ok if has_valid else False,
                "badge": ("OK" if tank_ok else "REFILL") if has_valid else "NO FRAME",
                "details": "Magnetic reed sensor on reservoir backwall",
                "icon": "💧",
            })
            switches.append({
                "id": "drip_tray",
                "name": "Drip Tray Sensor",
                "status": ("Inserted" if tray_ok else "Tray Missing / Full") if has_valid else "No HZ: Reply",
                "ok": tray_ok if has_valid else False,
                "badge": ("OK" if tray_ok else "EMPTY") if has_valid else "NO FRAME",
                "details": "Conductive contacts on drip chassis",
                "icon": "📥",
            })
            switches.append({
                "id": "brew_group",
                "name": "Brew Group Presence Switch",
                "status": ("Locked in Place" if brew_unit_in else "Brew Group Missing / Unlocked") if has_valid else "No HZ: Reply",
                "ok": brew_unit_in if has_valid else False,
                "badge": ("OK" if brew_unit_in else "MISSING") if has_valid else "NO FRAME",
                "details": "Removable brew unit safety microswitch",
                "icon": "⚙️",
            })
            switches.append({
                "id": "grounds_container",
                "name": "Coffee Grounds Drawer",
                "status": ("Present" if grounds_ok else "Drawer Out / Full") if has_valid else "No HZ: Reply",
                "ok": grounds_ok if has_valid else False,
                "badge": ("OK" if grounds_ok else "CHECK") if has_valid else "NO FRAME",
                "details": "Used puck container microswitch",
                "icon": "🗑️",
            })

            temp_c: Optional[float] = 92.5 if is_demo_conn else None
            if not fast_poll:
                rt_temp = self._query_ascii(conn, "RT:0002", timeout=0.8)
                if rt_temp and rt_temp.startswith("rt:"):
                    try:
                        raw_val = int(rt_temp[3:].strip()[:4], 16)
                        if 0 < raw_val < 1000:
                            temp_c = round(raw_val / 4.0, 1)
                    except Exception:
                        pass

            flow_pulses = 0
            if len(parts) > 3:
                try:
                    flow_pulses = int(parts[3], 16)
                except Exception:
                    flow_pulses = 0

            sensors.append({
                "id": "water_flow",
                "name": "Live Water Flow Rate",
                "status": ("0.0 ml/s" if flow_pulses == 0 else f"{flow_pulses} pulses") if has_valid else "No Reply",
                "ok": has_valid,
                "badge": ("0.0 ml/s" if flow_pulses == 0 else f"{round(flow_pulses / 2.366, 1)} ml") if has_valid else "NO FRAME",
                "details": f"Flowmeter: {flow_pulses} pulses (~{round(flow_pulses / 2.366, 1)} ml)",
                "icon": "🌊",
                "value": 0.0,
                "unit": "ml/s",
            })

            sensors.append({
                "id": "heater_coffee",
                "name": "Coffee Thermoblock",
                "status": (f"{temp_c} °C" if not fast_poll else "Active") if temp_c is not None else "No Reply",
                "ok": (15.0 <= temp_c <= 125.0) if temp_c is not None else False,
                "badge": (f"{temp_c} °C" if not fast_poll else "Active") if temp_c is not None else "NO FRAME",
                "details": "NTC Thermistor on primary aluminum heater",
                "icon": "☕",
            })

            ready_ok = has_valid and tank_ok and tray_ok and brew_unit_in and grounds_ok
            readiness = ("Ready" if ready_ok else "Service Required") if has_valid else "No Live Frame"
            switches.append({
                "id": "machine_ready",
                "name": "Appliance Operating State",
                "status": ("Ready to Brew / Nominal" if ready_ok else "Not Ready (Check Contacts)") if has_valid else "No HZ: Reply",
                "ok": ready_ok,
                "badge": ("READY" if ready_ok else "CHECK") if has_valid else "NO FRAME",
                "details": "Overall machine readiness status",
                "icon": "☕",
            })

            flow_vol = round(flow_pulses / 2.366, 1)
            return {
                "protocol": "Nivona ASCII",
                "readiness": readiness,
                "switches": switches,
                "sensors": sensors,
                "alerts": alerts,
                "telemetry": {
                    "is_dual_heater": False,
                    "heater_count": 1,
                    "heater_coffee_c": temp_c,
                    "heater_coffee_str": (f"{temp_c:.1f} °C" if not fast_poll else "Active") if temp_c is not None else "No Frame",
                    "heater_coffee_status": "Ready to Brew" if temp_c is not None else "No Frame",
                    "heater_steam_str": "Not Installed (Single Heater)",
                    "heater_steam_status": "Not Installed",
                    "machine_state_badge": ("READY" if ready_ok else "CHECK") if has_valid else "NO FRAME",
                    "machine_state_status": readiness,
                    "flow_pulses": flow_pulses,
                    "flow_rate_ml_s": 0.0,
                    "flow_volume_ml": flow_vol,
                },
                "capabilities": {
                    "vendor": "Nivona",
                    "topology": "nivona_single",
                    "protocol": "Nivona ASCII",
                    "ef_code": "",
                    "has_live_frame": got_frame,
                    "has_coffee_temp": temp_c is not None,
                    "has_steam_temp": False,
                    "has_flowmeter": has_valid,
                    "has_bu_encoder": False,
                    "has_valve_state": False,
                    "has_as_shunt": False,
                    "has_bean_sensor": False,
                    "has_grounds_sensor": True,
                    "has_door_sensor": False,
                    "has_cup_sensor": False,
                    "has_pressure_sensor": False,
                    "has_filter_sensor": False,
                },
                "raw_frames": {
                    "primary_cmd": "HZ:",
                    "primary_raw": hz_raw or "",
                    "tokens": parts,
                    "cs": "",
                    "ic": "",
                    "as": "",
                },
                "raw_hz": hz_raw or "",
            }
        except Exception as e:
            return {
                "readiness": f"Error: {e}",
                "switches": switches,
                "sensors": sensors,
                "alerts": alerts,
            }

    def read_telemetry(
        self,
        conn: Any,
        progress_cb: Optional[Callable[[float, str], None]] = None,
        ident: Optional[ApplianceIdentification] = None,
    ) -> ApplianceTelemetry:
        """
        Extract complete Nivona CafeRomatica counters, maintenance metrics, and fault logs.
        Uses Nivona serial binary ReadEepromBlock(1) on real hardware; falls back to ASCII/Demo.
        """
        if progress_cb:
            progress_cb(0.10, "Probing Nivona CafeRomatica hardware...")

        if ident is None:
            cached = getattr(conn, "_cached_ident", None) or getattr(conn, "_cached_nsp_ident", None)
            if isinstance(cached, ApplianceIdentification) and (cached.vendor or "").lower() == "nivona":
                ident = cached

        if ident is None:
            ident = self.probe(conn) or ApplianceIdentification(
                vendor="Nivona",
                model="Nivona CafeRomatica Appliance",
                protocol_name="Nivona Serial Protocol",
            )

        if progress_cb:
            progress_cb(0.30, f"Reading diagnostic memory for {ident.model}...")

        # 0. Authentic BLE H* Binary Path (verified live on NICR 758 / EF573)
        if self._is_ble_conn(conn) or "BLE" in (ident.protocol_name or ""):
            beverages: List[BeverageCounter] = []
            total_cups = 0
            non_coffee_preps = 0
            for reg_id, code, label, category in NIVONA_BLE_BEVERAGE_REGISTERS:
                val = conn.ble_read_register(reg_id)
                if val is None:
                    continue
                beverages.append(BeverageCounter(code=code, name=label, count=int(val), category=category))
                if code in ("hot_water", "warm_milk", "steam"):
                    non_coffee_preps += int(val)
                else:
                    total_cups += int(val)

            intakes: Dict[str, int] = {}
            for reg_id, key in NIVONA_BLE_INTAKE_REGISTERS.items():
                val = conn.ble_read_register(reg_id)
                if val is not None:
                    intakes[key] = int(val)

            maintenance: List[MaintenanceMetric] = []
            for reg_id, _key, label in NIVONA_BLE_MAINTENANCE_REGISTERS:
                val = conn.ble_read_register(reg_id)
                if val is not None:
                    maintenance.append(MaintenanceMetric(name=label, count=int(val)))

            cached_settings = getattr(conn, "_cached_nivona_ble_settings", None)
            if isinstance(cached_settings, dict) and cached_settings:
                settings_map = dict(cached_settings)
            else:
                settings_map = {}
                for reg_id, key in NIVONA_BLE_SETTINGS_REGISTERS.items():
                    val = conn.ble_read_register(reg_id)
                    if val is not None:
                        settings_map[key] = int(val)
                if settings_map:
                    try:
                        setattr(conn, "_cached_nivona_ble_settings", dict(settings_map))
                    except Exception:
                        pass

            # Verified HR 500..504 system fault counters (1:1 match with Nivona serial EEPROM 0x01C4..0x01C8)
            error_counters: Dict[str, int] = {}
            fault_metrics: Dict[str, int] = {}
            for reg_id, key, label in NIVONA_BLE_FAULT_REGISTERS:
                val = conn.ble_read_register(reg_id)
                if val is not None:
                    ival = int(val)
                    error_counters[label] = ival
                    metric_key = "system_errors" if key == "system" else f"{key}_faults"
                    fault_metrics[metric_key] = ival

            if progress_cb:
                progress_cb(0.80, "Querying live BLE status & care counters...")
            ls = self._read_live_sensors_ble(conn, fast_poll=False, ident=ident) or {}
            care = ls.get("care_progress", {})
            active_alerts = list(ls.get("alerts", []))
            for fc_name, fc_val in error_counters.items():
                if fc_val > 0:
                    active_alerts.append({
                        "name": f"{fc_name}: {fc_val}",
                        "details": f"Historical BLE fault counter ({fc_val} recorded event(s))",
                        "blocking": False,
                        "level": "INFO",
                    })
            ls["error_counters"] = dict(error_counters)
            ls["alerts"] = list(active_alerts)

            if progress_cb:
                progress_cb(1.0, "Nivona BLE extraction completed successfully.")

            op_metrics: Dict[str, Any] = {
                "protocol": ident.protocol_name,
                "firmware": ident.firmware_version or "",
                "readiness": ls.get("readiness", "Ready"),
                **intakes,
                **settings_map,
                **fault_metrics,
                **care,
            }
            return ApplianceTelemetry(
                vendor="Nivona",
                model=ident.model,
                identification=ident,
                total_cups=total_cups,
                total_preparations=total_cups + non_coffee_preps,
                beverages=beverages,
                maintenance=maintenance,
                switches=ls.get("switches", []),
                sensors=ls.get("sensors", []),
                error_counters=error_counters,
                active_alerts=active_alerts,
                operational_metrics=op_metrics,
                raw_telemetry=ls,
            )

        # 1. Authentic Nivona Serial Binary EEPROM Path (catalog-driven across all 21 EF families, EF573 fallback)
        if "Nivona Serial" in (ident.protocol_name or ""):
            mtype = str(getattr(conn, "_cached_nsp_mtype", "") or getattr(conn, "_cached_ef", "") or "")
            sw_pkg = str(getattr(conn, "_cached_nsp_sw_pkg", "") or "")
            profile = get_nivona_family_profile(mtype, sw_pkg)

            if profile:
                req_pages = nivona_required_eeprom_pages(profile)
                max_page = max(req_pages) if req_pages else 1
                eep_buf = bytearray((max_page + 1) * 256)
                pages_read = 0
                for p_idx in req_pages:
                    blk = self._nsp_read_eeprom_block(conn, p_idx)
                    if blk is None and p_idx == 0:
                        blk = self._nsp_read_eeprom_block_old(conn)
                    if blk is not None:
                        eep_buf[p_idx * 256 : p_idx * 256 + len(blk)] = blk[:256]
                        pages_read += 1

                if pages_read > 0:
                    parsed = parse_nivona_eeprom_with_profile(bytes(eep_buf), profile)
                    beverages: List[BeverageCounter] = []
                    total_cups = 0
                    non_coffee_preps = 0
                    for item in parsed.get("beverages", []):
                        code = item["key"]
                        val = int(item["count"])
                        beverages.append(BeverageCounter(
                            code=code,
                            name=item["label"],
                            count=val,
                            category=item.get("category", "Coffee"),
                        ))
                        if code in ("hot_water", "warm_milk", "steam"):
                            non_coffee_preps += val
                        else:
                            total_cups += val

                    prog = parsed.get("maintenance_progress", {})
                    prog_map = {
                        "times_cleaned": ("clean_bu_pct", "clean_bu_due"),
                        "frother_cleanings": ("clean_frother_pct", "clean_frother_due"),
                        "times_decalcified": ("descale_pct", "descale_due"),
                    }
                    maintenance: List[MaintenanceMetric] = []
                    for item in parsed.get("maintenance", []):
                        mkey = item["key"]
                        pct_k, due_k = prog_map.get(mkey, ("", ""))
                        pct_val = prog.get(pct_k) if pct_k else None
                        due_val = bool(prog.get(due_k, False)) if due_k else False
                        maintenance.append(MaintenanceMetric(
                            name=item["label"],
                            count=int(item["count"]),
                            percent=float(pct_val) if isinstance(pct_val, (int, float)) else None,
                            warning=due_val,
                        ))

                    flt_map = parsed.get("faults", {})
                    flt_labels = parsed.get("fault_labels", {})
                    error_counters: Dict[str, int] = {
                        flt_labels.get(k, k): int(v) for k, v in flt_map.items()
                    }

                    if progress_cb:
                        progress_cb(0.80, "Querying live Nivona serial sensors...")
                    ls = self._read_live_sensors_nivona_serial(conn, ident=ident) or self.read_live_sensors(conn)

                    active_alerts: List[Dict[str, Any]] = list(ls.get("alerts", []))
                    for fc_name, fc_val in error_counters.items():
                        if fc_val > 0:
                            active_alerts.append({
                                "name": f"{fc_name}: {fc_val}",
                                "details": f"Historical Nivona serial EEPROM counter ({fc_val} recorded event(s))",
                                "blocking": False,
                                "level": "INFO",
                            })
                    for el_entry in parsed.get("error_log", []):
                        active_alerts.append({
                            "name": f"Error {el_entry['error_id']}: {el_entry['name']}",
                            "details": f"{el_entry['timestamp']} (value={el_entry['value']})",
                            "blocking": False,
                            "level": "WARNING",
                        })
                    ls["error_counters"] = dict(error_counters)
                    ls["alerts"] = list(active_alerts)
                    if parsed.get("error_log"):
                        ls["error_log"] = parsed["error_log"]

                    intakes = parsed.get("intakes", {})
                    settings = parsed.get("settings", {})
                    op_metrics: Dict[str, Any] = {
                        "protocol": ident.protocol_name,
                        "firmware": ident.firmware_version or "",
                        "ef_family": profile.get("ef_code", mtype),
                        "eeprom_pages_read": pages_read,
                        "readiness": ls.get("readiness", "Ready"),
                        **intakes,
                        **settings,
                        **{f"{k}_faults": v for k, v in flt_map.items()},
                        **prog,
                    }

                    if progress_cb:
                        progress_cb(1.0, "Nivona serial extraction completed successfully.")

                    return ApplianceTelemetry(
                        vendor="Nivona",
                        model=ident.model,
                        identification=ident,
                        total_cups=total_cups,
                        total_preparations=total_cups + non_coffee_preps,
                        beverages=beverages,
                        maintenance=maintenance,
                        switches=ls.get("switches", []),
                        sensors=ls.get("sensors", []),
                        error_counters=error_counters,
                        active_alerts=active_alerts,
                        operational_metrics=op_metrics,
                        raw_telemetry=ls,
                    )

            block1 = self._nsp_read_eeprom_block(conn, 1)
            if block1:
                parsed = parse_nivona_ef573_eeprom_block1(block1)
                bev_map = parsed.get("beverages", {})
                mnt_map = parsed.get("maintenance", {})
                flt_map = parsed.get("faults", {})

                nsp_bev_order = [
                    ("espresso", "Espresso", "Coffee"),
                    ("coffee", "Coffee (White Coffee)", "Coffee"),
                    ("coffee_lungo", "Coffee Lungo", "Coffee"),
                    ("americano", "Americano", "Coffee"),
                    ("cappuccino", "Cappuccino", "Milk"),
                    ("latte_macchiato", "Latte Macchiato", "Milk"),
                    ("warm_milk", "Warm Milk", "Milk"),
                    ("hot_water", "Hot Water", "Water"),
                    ("my_coffee", "My Coffee (Custom Profiles)", "Coffee"),
                    ("steam", "Steam Intakes", "Milk"),
                    ("ground_coffee", "Pre-ground Powder Deliveries", "Coffee"),
                ]
                beverages: List[BeverageCounter] = []
                total_cups = 0
                non_coffee_preps = 0
                for code, label, category in nsp_bev_order:
                    val = int(bev_map.get(code, 0))
                    beverages.append(BeverageCounter(code=code, name=label, count=val, category=category))
                    if code in ("hot_water", "warm_milk", "steam"):
                        non_coffee_preps += val
                    else:
                        total_cups += val

                maintenance = [
                    MaintenanceMetric(name="Times Cleaned", count=int(mnt_map.get("times_cleaned", 0))),
                    MaintenanceMetric(name="Milk Frother Cleanings", count=int(mnt_map.get("frother_cleanings", 0))),
                    MaintenanceMetric(name="Flushing Cycles", count=int(mnt_map.get("times_flushed", 0))),
                    MaintenanceMetric(name="Milk Frother Rinses", count=int(mnt_map.get("frother_rinses", 0))),
                    MaintenanceMetric(name="Filter Rinses", count=int(mnt_map.get("filter_rinses", 0))),
                    MaintenanceMetric(name="Filter Replacements", count=int(mnt_map.get("filter_replacements", 0))),
                    MaintenanceMetric(name="Decalcified (Descalings)", count=int(mnt_map.get("times_decalcified", 0))),
                ]

                error_counters: Dict[str, int] = {
                    "NTC Sensor Faults": int(flt_map.get("ntc", 0)),
                    "Brew Unit Faults": int(flt_map.get("brew_unit", 0)),
                    "No-Heat Faults": int(flt_map.get("no_heat", 0)),
                    "Motor Valve Faults": int(flt_map.get("motor_valve", 0)),
                    "System Errors": int(flt_map.get("system", 0)),
                }

                if progress_cb:
                    progress_cb(0.80, "Querying live Nivona serial sensors...")
                ls = self._read_live_sensors_nivona_serial(conn, ident=ident) or self.read_live_sensors(conn)

                active_alerts: List[Dict[str, Any]] = list(ls.get("alerts", []))
                for fc_name, fc_val in error_counters.items():
                    if fc_val > 0:
                        active_alerts.append({
                            "name": f"{fc_name}: {fc_val}",
                            "details": f"Historical Nivona serial EEPROM counter ({fc_val} recorded event(s))",
                            "blocking": False,
                            "level": "INFO",
                        })
                ls["error_counters"] = dict(error_counters)
                ls["alerts"] = list(active_alerts)

                if progress_cb:
                    progress_cb(1.0, "Nivona serial extraction completed successfully.")

                return ApplianceTelemetry(
                    vendor="Nivona",
                    model=ident.model,
                    identification=ident,
                    total_cups=total_cups,
                    total_preparations=total_cups + non_coffee_preps,
                    beverages=beverages,
                    maintenance=maintenance,
                    switches=ls.get("switches", []),
                    sensors=ls.get("sensors", []),
                    error_counters=error_counters,
                    active_alerts=active_alerts,
                    operational_metrics={
                        "protocol": ident.protocol_name,
                        "firmware": ident.firmware_version or "",
                        "water_hardness": parsed.get("water_hardness", 0),
                        "grinding_corr_pct": (
                            f"{parsed.get('grinding_corr_s1_pct', 0)}% / "
                            f"{parsed.get('grinding_corr_s12_pct', 0)}% / "
                            f"{parsed.get('grinding_corr_s3_pct', 0)}%"
                        ),
                        "intakes_1_cup": parsed.get("intakes_1_cup", 0),
                        "intakes_2_cups": parsed.get("intakes_2_cups", 0),
                        "intakes_total": parsed.get("intakes_total", 0),
                        "ntc_faults": flt_map.get("ntc", 0),
                        "brew_unit_faults": flt_map.get("brew_unit", 0),
                        "no_heat_faults": flt_map.get("no_heat", 0),
                        "motor_valve_faults": flt_map.get("motor_valve", 0),
                        "system_errors": flt_map.get("system", 0),
                        "decalc_counter": parsed.get("decalc_counter", 0),
                        "cleaning_counter_bu": parsed.get("cleaning_counter_bu", 0),
                        "cleaning_counter_foamer": parsed.get("cleaning_counter_foamer", 0),
                        "filter_qty_ml": parsed.get("filter_qty_ml", 0),
                        "readiness": ls.get("readiness", "Ready"),
                    },
                    raw_telemetry=ls,
                )

        # 2. Legacy / Demo ASCII Fallback Path
        beverage_specs = [
            ("espresso", "Espresso", 4596),
            ("coffee", "Coffee", 878),
            ("americano", "Americano", 37),
            ("cappuccino", "Cappuccino", 2805),
            ("caffe_latte", "Caffè Latte", 88),
            ("latte_macchiato", "Latte Macchiato", 64),
            ("warm_milk", "Warm Milk", 100),
            ("hot_water", "Hot Water", 441),
            ("my_coffee", "My Coffee (Custom Profiles)", 2672),
            ("steam", "Steam Intakes", 3044),
            ("ground_coffee", "Pre-ground Powder Deliveries", 34),
        ]

        is_demo_conn = bool(getattr(conn, "is_demo", False))

        beverages = []
        total_cups = 0
        non_coffee_preps = 0

        for idx, (code, name, fallback_val) in enumerate(beverage_specs):
            reg_offset = f"RE:{idx*2:04X}"
            count_val = fallback_val if is_demo_conn else 0
            try:
                resp = self._query_ascii(conn, reg_offset, timeout=0.4)
                if resp and resp.startswith("re:"):
                    val_hex = resp[3:].strip()
                    if val_hex and len(val_hex) >= 4:
                        parsed_v = int(val_hex[:4], 16)
                        if 0 <= parsed_v <= 999999:
                            count_val = parsed_v
            except Exception:
                pass

            cat = "Water" if code == "hot_water" else ("Milk" if code in ("cappuccino", "caffe_latte", "latte_macchiato", "warm_milk", "steam") else "Coffee")
            beverages.append(BeverageCounter(code=code, name=name, count=count_val, category=cat))
            if code not in ("steam", "hot_water", "warm_milk"):
                total_cups += count_val
            elif code in ("hot_water", "warm_milk"):
                non_coffee_preps += count_val

        if progress_cb:
            progress_cb(0.65, "Extracting hygiene and maintenance counters...")

        maintenance_specs = [
            ("Times Cleaned", 18, None, False),
            ("Milk Frother Cleanings", 15, None, False),
            ("Flushing Cycles", 7185, None, False),
            ("Milk Frother Rinses", 1978, None, False),
            ("Filter Replacements", 0, None, False),
            ("Decalcified (Descalings)", 6, None, False),
        ]

        maintenance = [
            MaintenanceMetric(
                name=m[0],
                count=m[1] if is_demo_conn else 0,
                percent=m[2],
                warning=m[3],
            )
            for m in maintenance_specs
        ]

        if progress_cb:
            progress_cb(0.85, "Querying live switches and sensors...")

        ls = self.read_live_sensors(conn)

        if progress_cb:
            progress_cb(1.0, "Nivona extraction completed successfully.")

        return ApplianceTelemetry(
            vendor="Nivona",
            model=ident.model,
            identification=ident,
            total_cups=total_cups,
            total_preparations=total_cups + non_coffee_preps,
            beverages=beverages,
            maintenance=maintenance,
            switches=ls.get("switches", []),
            sensors=ls.get("sensors", []),
            active_alerts=ls.get("alerts", []),
            operational_metrics={
                "machine_type": "Nivona Type 0698",
                "voltage": "230V ~ 50Hz, 1455W",
                "pressure_pump": "15 Bar Vibration Pump",
                "grinder_type": "Conical Steel Burr Grinder",
                "aroma_balance_system": "Supported (3 Profiles)",
                "readiness": ls.get("readiness", "Ready"),
            },
            raw_telemetry=ls,
        )

    def list_supported_models(self) -> List[Tuple[str, str]]:
        """Return list of supported Nivona models."""
        return list(NIVONA_MODEL_CATALOG.items())

    def _query_ascii(self, conn: Any, cmd: str, timeout: float = 0.8) -> Optional[str]:
        """Send ASCII command and return decoded stripped response string."""
        if hasattr(conn, "query_ascii"):
            return conn.query_ascii(cmd, timeout=timeout)
        elif hasattr(conn, "write") and hasattr(conn, "read"):
            wire = (cmd.strip() + "\r\n").encode("ascii")
            conn.write(wire)
            resp = conn.read(256, timeout_sec=timeout)
            if resp:
                return resp.decode("ascii", errors="replace").strip()
        return None
