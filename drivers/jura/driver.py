#!/usr/bin/env python3
"""
SPECTRA - Jura Appliance Driver
Implements native Plain-ASCII Optical Transceiver Protocol & Smart Connect @-Protocol.
Supports 170+ Jura models across all generations.
"""

from typing import Dict, List, Any, Optional, Callable, Tuple

from drivers.base import (
    BaseApplianceDriver,
    ApplianceCapabilities,
    ApplianceIdentification,
    ApplianceTelemetry,
    BeverageCounter,
    MaintenanceMetric
)

import profiles_db
import stats_collector as sc


class JuraDriver(BaseApplianceDriver):
    """Native Jura appliance driver for SPECTRA."""

    vendor: str = "Jura"
    name: str = "Jura Diagnostics Module"
    supported_baudrates: List[int] = [9600]
    capabilities: ApplianceCapabilities = ApplianceCapabilities(
        has_live_sensors=True,
        has_thermal_sensors=True,
        has_dual_heaters=True,
        has_flowmeter=True,
        has_beverage_counters=True,
        has_maintenance_counters=True,
        has_lifetime_metrics=True,
        has_active_alerts=True,
        has_actuator_tests=True
    )

    @staticmethod
    def _is_jura_ble(conn: Any) -> bool:
        return bool(getattr(conn, "is_jura_ble", False) and hasattr(conn, "jura_ble_read_about"))

    def _ble_probe(
        self,
        conn: Any,
        about: Optional[Dict[str, Any]] = None,
    ) -> Optional[ApplianceIdentification]:
        """Probe Jura Smart Connect BLE dongle via unencoded ABOUT_MACHINE (5a401531)."""
        if not self._is_jura_ble(conn):
            return None
        if not about:
            about = getattr(conn, "_cached_ble_about", None) or conn.jura_ble_read_about() or {}
        if not about:
            return None
        try:
            setattr(conn, "_cached_ble_about", about)
        except Exception:
            pass
        from drivers.jura.ble_transport import format_jura_ble_identity

        mach_ver = (about.get("machine_version") or "").strip()
        id_meta = format_jura_ble_identity(about)
        art_str = id_meta.get("article_number")
        full_serial = id_meta.get("serial_number") or "N/A"
        prod_date = id_meta.get("production_date")

        profile = (
            profiles_db.find_profile(mach_ver, article_number=art_str)
            if (mach_ver or art_str)
            else {}
        )
        model_name = (
            profile.get("model_family")
            or (f"Jura ({mach_ver})" if mach_ver else None)
            or (f"Jura Smart Connect (Art. {art_str})" if art_str else "Jura Smart Connect BLE")
        )
        ident = ApplianceIdentification(
            vendor="Jura",
            model=model_name,
            serial_number=full_serial,
            article_number=art_str or "N/A",
            firmware_version=mach_ver or f"BlueFrog {about.get('bf_version', '')}".strip(),
            production_date=prod_date or "N/A",
            protocol_name="Jura Smart Connect BLE (BlueFrog)",
            raw_ident=mach_ver or (f"Art.{art_str}" if art_str else ""),
        )
        try:
            setattr(conn, "_cached_jura_ble_ident", ident)
            setattr(conn, "_detected_vendor", "jura")
        except Exception:
            pass
        return ident

    def _read_live_sensors_ble(self, conn: Any) -> Dict[str, Any]:
        """Read live MACHINE_STATUS bitmask over Jura Smart Connect BLE."""
        ident = getattr(conn, "_cached_jura_ble_ident", None) or self._ble_probe(conn)
        profile = (
            profiles_db.find_profile(ident.raw_ident or "", article_number=ident.article_number)
            if (ident and (ident.raw_ident or ident.article_number))
            else {}
        )
        profile_alerts = profile.get("alerts") if isinstance(profile, dict) else None
        try:
            st = conn.jura_ble_read_status(profile_alerts=profile_alerts)
        except TypeError:
            st = conn.jura_ble_read_status()
        st = st or {
            "active_bits": [],
            "alerts": [],
            "readiness": "Unknown",
            "raw_status_hex": "",
        }
        readiness = st.get("readiness", "Ready")
        is_ready = readiness == "Ready"
        from datetime import datetime
        return {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "port": getattr(conn, "port_name", "ble://jura"),
            "online": True,
            "vendor": "Jura",
            "model": ident.model if ident else "Jura Smart Connect BLE",
            "protocol": "Jura Smart Connect BLE (BlueFrog)",
            "readiness": readiness,
            "status": "READY" if is_ready else "ATTENTION",
            "switches": [
                {
                    "id": "machine_ready",
                    "name": "Machine Ready",
                    "ok": is_ready,
                    "status": "Ready" if is_ready else readiness,
                    "badge": "READY" if is_ready else "ATTENTION",
                }
            ],
            "sensors": [
                {
                    "id": "ble_machine_status",
                    "name": "Smart Connect Machine Status",
                    "value": len(st.get("active_bits", [])),
                    "unit": "alerts",
                    "status": readiness,
                    "ok": len(st.get("active_bits", [])) == 0,
                    "details": f"raw=0x{st.get('raw_status_hex', '')} active_bits={st.get('active_bits', [])}",
                }
            ],
            "telemetry": {
                "machine_state_badge": "READY" if is_ready else "ATTENTION",
                "readiness": readiness,
            },
            "alerts": list(st.get("alerts", [])),
            "ble_status": st,
            "has_as_shunt": False,
        }

    def probe(self, conn: Any) -> Optional[ApplianceIdentification]:
        """Probe for Jura BLE Smart Connect, cleartext (TY:), or wired Smart Connect (@T0)."""
        try:
            # 0. Jura Smart Connect BLE (BlueFrog / TT214H)
            if self._is_jura_ble(conn):
                return self._ble_probe(conn)

            # 1. Plain ASCII optical probe (skip if connection is already known Smart Connect)
            if not getattr(conn, "_is_smart_connect", False):
                ty_resp = conn.query_ascii("TY:", timeout=1.0)
                if ty_resp and ty_resp.lower().startswith("ty:"):
                    try:
                        setattr(conn, "_cached_ty_resp", ty_resp)
                    except Exception:
                        pass
                    raw_ident = ty_resp[3:].strip()
                    profile = profiles_db.find_profile(raw_ident)
                    model_name = profile.get("model_family", f"Jura ({raw_ident})")
                    return ApplianceIdentification(
                        vendor="Jura",
                        model=model_name,
                        firmware_version=raw_ident,
                        protocol_name="ASCII Optical (Jura USB Scanner / Direct Serial)",
                        raw_ident=raw_ident
                    )

            # 2. Smart Connect @-protocol probe
            if hasattr(conn, "query_encrypted"):
                import jura_protocol as jp
                t0_pt = conn.query_encrypted("@T0\r\n", key=0x20, timeout=0.8)
                if t0_pt and jp.is_valid_smart_connect_reply("@T0", t0_pt):
                    setattr(conn, "_is_smart_connect", True)
                    return ApplianceIdentification(
                        vendor="Jura",
                        model="Jura Smart Connect Appliance",
                        protocol_name="Encrypted Smart Connect (@-Protocol)",
                        raw_ident="Smart Connect Detected"
                    )
            else:
                import time
                import jura_protocol as jp
                if hasattr(conn, "drain_rx"):
                    conn.drain_rx()
                t0_raw = jp.encode_wire(jp.build_encrypted_frame("@T0\r\n", 0x20), getattr(conn, "wire_carrier", None))
                conn.write(t0_raw)
                rx = bytearray()
                deadline = time.time() + 0.8
                echo_stripped = False
                while time.time() < deadline:
                    chunk = conn.read(256, timeout_sec=0.05)
                    if chunk:
                        rx.extend(chunk)
                        if len(rx) > 4096:
                            break
                        if not echo_stripped:
                            echo_idx = rx.find(t0_raw)
                            if echo_idx != -1:
                                del rx[:echo_idx + len(t0_raw)]
                                echo_stripped = True
                        aligned_len = (len(rx) // 4) * 4
                        if aligned_len >= 4:
                            decoded, _ = jp.decode_wire(bytes(rx[:aligned_len]))
                            search_idx = 0
                            while True:
                                amp = decoded.find(b"&", search_idx)
                                if amp == -1:
                                    break
                                end = decoded.find(b"\r\n", amp)
                                if end == -1:
                                    break
                                next_amp = decoded.find(b"&", amp + 1, end)
                                if next_amp != -1:
                                    search_idx = next_amp
                                    continue
                                pt = jp.decode_encrypted_frame(decoded[amp:end + 2])
                                if pt is None:
                                    search_idx = amp + 1
                                    continue
                                search_idx = end + 2
                                if pt.strip() == "@T0":
                                    continue
                                setattr(conn, "_is_smart_connect", True)
                                return ApplianceIdentification(
                                    vendor="Jura",
                                    model="Jura Smart Connect Appliance",
                                    protocol_name="Encrypted Smart Connect (@-Protocol)",
                                    raw_ident="Smart Connect Detected"
                                )
        except Exception:
            pass

        return None

    def read_live_sensors(self, conn: Any, fast_poll: bool = False) -> Dict[str, Any]:
        """Query live hardware sensors using the verified Jura engine (BLE or serial)."""
        if self._is_jura_ble(conn):
            return self._read_live_sensors_ble(conn)
        res = sc.query_live_sensors(
            port_name=conn.port_name if hasattr(conn, "port_name") else "unknown",
            conn=conn,
            fast_poll=fast_poll
        )
        ready_sw = next((s for s in res.get("switches", []) if s.get("id") == "machine_ready"), None)
        if ready_sw:
            res["readiness"] = ready_sw.get("status", "Nominal")
        return res

    def read_telemetry(
        self,
        conn: Any,
        progress_cb: Optional[Callable[[float, str], None]] = None
    ) -> ApplianceTelemetry:
        """Perform full machine statistics extraction via Jura Smart Connect BLE or JuraStatsSession."""
        if self._is_jura_ble(conn):
            if progress_cb:
                progress_cb(0.15, "Reading Jura Smart Connect ABOUT_MACHINE...")
            about = getattr(conn, "_cached_ble_about", None) or conn.jura_ble_read_about() or {}
            if about:
                try:
                    setattr(conn, "_cached_ble_about", about)
                except Exception:
                    pass
            ident = self._ble_probe(conn, about=about) or ApplianceIdentification(
                vendor="Jura",
                model="Jura Smart Connect BLE",
                protocol_name="Jura Smart Connect BLE (BlueFrog)",
            )
            if progress_cb:
                progress_cb(0.35, "Requesting Jura BLE lifetime product statistics...")
            stats = conn.jura_ble_read_statistics(mode=0x0001) or {
                "total_products": 0,
                "product_counts": {},
            }

            profile = (
                profiles_db.find_profile(ident.raw_ident or "", article_number=ident.article_number)
                if (ident.raw_ident or ident.article_number)
                else {}
            )
            maint_entries: List[MaintenanceMetric] = []
            if hasattr(conn, "jura_ble_read_maintenance"):
                if progress_cb:
                    progress_cb(0.65, "Requesting Jura BLE maintenance counters & percentages...")
                # BlueFrog mode 0x0004/0x0008 always uses the canonical 6-slot wire order
                # (Cleaning, FilterChange, Decalc, CappuRinse, CoffeeRinse, CappuClean).
                # Do NOT override slot positions with legacy wired-EEPROM profile labels.
                raw_maint = conn.jura_ble_read_maintenance() or []
                profile_mc = profile.get("maintenance_counters") if isinstance(profile, dict) else None
                profile_mc_low = {str(x).lower() for x in profile_mc} if isinstance(profile_mc, list) else set()
                for m in raw_maint:
                    m_name = str(m.get("name", "Maintenance"))
                    m_count = int(m.get("count", 0))
                    m_pct = m.get("percent")
                    # Hide zero-count milk-system slots on coffee-only machines (e.g. WE6)
                    if (
                        m_name in ("CappuRinse", "CappuClean")
                        and m_count == 0
                        and m_pct is None
                        and profile_mc_low
                        and m_name.lower() not in profile_mc_low
                        and not any("milk" in x or "cappu" in x for x in profile_mc_low)
                    ):
                        continue
                    maint_entries.append(
                        MaintenanceMetric(
                            name=m_name,
                            count=m_count,
                            percent=m_pct,
                        )
                    )

            if progress_cb:
                progress_cb(0.88, "Reading Jura BLE live machine status...")
            ls = self._read_live_sensors_ble(conn)

            raw_prods = profile.get("products", []) if isinstance(profile, dict) else []
            prod_by_code: Dict[int, Dict[str, Any]] = {}
            if isinstance(raw_prods, list):
                for item in raw_prods:
                    if isinstance(item, dict) and item.get("code") is not None:
                        try:
                            c_int = int(item["code"], 16) if isinstance(item["code"], str) else int(item["code"])
                            prod_by_code[c_int] = item
                        except (ValueError, TypeError):
                            pass
            elif isinstance(raw_prods, dict):
                for k, v in raw_prods.items():
                    try:
                        c_int = int(k, 16) if isinstance(k, str) else int(k)
                        prod_by_code[c_int] = v if isinstance(v, dict) else {"name": str(v)}
                    except (ValueError, TypeError):
                        pass

            from spectra_stats.calibration import is_non_coffee_product
            from spectra_stats.session import classify_beverage

            beverages: List[BeverageCounter] = []
            coffee_cups = 0
            for code_idx, count in sorted(stats.get("product_counts", {}).items()):
                # Skip zero-count slots that aren't defined in the machine profile
                if count == 0 and code_idx not in prod_by_code:
                    continue
                hex_code = f"{code_idx:02X}"
                p_info = prod_by_code.get(code_idx, {})
                label = p_info.get("name") or f"Product 0x{hex_code}"
                is_dbl = bool(p_info.get("is_double", False))
                cnt_int = int(count)
                if not is_non_coffee_product(label, code_idx):
                    coffee_cups += (cnt_int * 2) if is_dbl else cnt_int
                beverages.append(
                    BeverageCounter(
                        code=hex_code,
                        name=label,
                        count=cnt_int,
                        is_double=is_dbl,
                        category=classify_beverage(label),
                    )
                )

            from drivers.jura.ble_transport import format_jura_ble_identity
            id_meta = format_jura_ble_identity(about)

            total_products = int(stats.get("total_products", 0))
            total_preps = total_products if total_products > 0 else sum(b.count for b in beverages)
            total_cups = coffee_cups if beverages else total_preps
            if progress_cb:
                progress_cb(1.0, "Jura Smart Connect BLE extraction complete.")
            return ApplianceTelemetry(
                vendor="Jura",
                model=ident.model,
                identification=ident,
                total_cups=total_cups,
                total_preparations=total_preps,
                beverages=beverages,
                maintenance=maint_entries,
                switches=ls.get("switches", []),
                sensors=ls.get("sensors", []),
                error_counters={},
                operational_metrics={
                    "protocol": ident.protocol_name,
                    "bf_version": about.get("bf_version", ""),
                    "article_number": id_meta.get("article_number") or ident.article_number,
                    "machine_number": id_meta.get("machine_number"),
                    "appliance_number": id_meta.get("machine_number"),
                    "serial_number": id_meta.get("serial_number", "N/A"),
                    "serial_read_status": id_meta.get("serial_read_status", "failed"),
                    "serial_number_word": id_meta.get("serial_number_word"),
                    "ean_code": id_meta.get("ean_code", "N/A"),
                    "production_date": id_meta.get("production_date"),
                    "uchi_production_date": id_meta.get("uchi_production_date"),
                    "readiness": ls.get("readiness", "Ready"),
                },
                active_alerts=ls.get("alerts", []),
                raw_telemetry={"about": about, "statistics": stats, "live_sensors": ls},
            )

        session = sc.JuraStatsSession(
            port_name=conn.port_name if hasattr(conn, "port_name") else "/dev/ttyUSB0",
            baudrate=conn.baudrate if hasattr(conn, "baudrate") else 9600
        )
        # Reuse existing connection
        session.conn = conn

        success = session.run_interrogation(progress_cb=progress_cb)
        if not success:
            raise IOError("Jura interrogation failed to complete or machine refused read.")

        summary = session.get_structured_summary()
        ident = ApplianceIdentification(
            vendor="Jura",
            model=summary.get("machine_model", "Jura Appliance"),
            serial_number=str(summary.get("serial_number", "N/A")),
            article_number=str(summary.get("telemetry", {}).get("article_number", "N/A")),
            firmware_version=str(summary.get("firmware_string", "N/A")),
            display_version=str(summary.get("telemetry", {}).get("software_version_display", "N/A")),
            production_date=str(summary.get("production_date", "N/A")),
            voltage_spec=str(summary.get("power_spec", "N/A")),
            protocol_name=str(summary.get("protocol_mode", "N/A")),
            raw_ident=str(summary.get("ef_code", ""))
        )

        beverages = [
            BeverageCounter(
                code=b.get("code"),
                name=b.get("name", "Product"),
                count=b.get("count", 0),
                is_double=b.get("is_double", False)
            )
            for b in summary.get("beverages", [])
        ]

        maintenance = [
            MaintenanceMetric(
                name=m.get("name") or m.get("label", "Maintenance"),
                count=m.get("count", 0),
                percent=m.get("percent") if m.get("percent") is not None else m.get("percentage")
            )
            for m in summary.get("maintenance", [])
        ]

        ls = summary.get("live_sensors", {})
        return ApplianceTelemetry(
            vendor="Jura",
            model=summary.get("machine_model", "Jura Appliance"),
            identification=ident,
            total_cups=summary.get("total_cups", 0),
            total_preparations=summary.get("total_preparations", 0),
            beverages=beverages,
            maintenance=maintenance,
            switches=ls.get("switches", []),
            sensors=ls.get("sensors", []),
            error_counters=ls.get("error_counters", {}),
            operational_metrics=summary.get("telemetry", {}),
            active_alerts=summary.get("alerts", []),
            raw_telemetry=summary
        )

    def test_actuator(
        self,
        conn: Any,
        actuator_id: str,
        param: Any = None,
        *,
        confirm_lab_test: bool = False,
    ) -> bool:
        """Send explicitly confirmed technician bench test commands (AN:20, AN:21, FA:08)."""
        if not confirm_lab_test:
            return False
        cmd_map = {
            "enter_test_mode": "AN:20",
            "exit_test_mode": "AN:21",
            "pulse_pump": "FA:08",
        }
        cmd = cmd_map.get(actuator_id)
        if not cmd:
            return False
        try:
            import serial_io
            if hasattr(conn, "query_unsafe_lab_command"):
                resp = conn.query_unsafe_lab_command(
                    cmd,
                    confirm_token=serial_io.LAB_WRITE_CONFIRM_TOKEN,
                    timeout=1.0,
                )
                return bool(resp and "ok" in resp.lower())
        except Exception:
            pass
        return False

    def list_supported_models(self) -> List[Tuple[str, str]]:
        return profiles_db.list_supported_models()
