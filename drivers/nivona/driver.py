#!/usr/bin/env python3
"""
SPECTRA - Nivona Appliance Driver
Supports Nivona CafeRomatica (NICR 5xx, 6xx, 7xx, 8xx, 9xx, 10xx, NIVO 810x) series.
Engineered for Eugster/Frismag AG electronic architecture:
- Primary wired RJ12 protocol: EFSP Binary Framing (`S` 0x53 .. `E` 0x45, ~sum checksum, 9600 8N1)
  verified live on Nivona NICR 758 (Type 0573 / EF573, ATmega324PA) via RJ12 UART service adapter.
- Legacy / Demo fallback: Cleartext ASCII (`TY:`, `RE:`, `HZ:`).
"""

from typing import Dict, List, Any, Optional, Callable, Tuple, Iterable
import re
import struct
import time

from drivers.base import (
    BaseApplianceDriver,
    ApplianceCapabilities,
    ApplianceIdentification,
    ApplianceTelemetry,
    BeverageCounter,
    MaintenanceMetric,
    SensorReading,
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

# ============================================================================
# EFSP Binary Framing Constants & Helpers (Eugster/Frismag Service Protocol)
# ============================================================================

EFSP_START = 0x53  # 'S'
EFSP_END = 0x45    # 'E'
EFSP_ACK = 0x41    # 'A'
EFSP_NACK = 0x4E   # 'N'


def build_efsp_telegram(
    cmd: int,
    subcmd: int = 0,
    data: bytes = b"",
    has_checksum: bool = True,
) -> bytes:
    """Serialize an EFSP binary telegram: 'S' + cmd + [subcmd] + data + [~sum] + 'E'."""
    body = bytearray([cmd & 0xFF])
    if subcmd:
        body.append(subcmd & 0xFF)
    if data:
        body.extend(data)
    if has_checksum:
        chk = (~sum(body)) & 0xFF
        return bytes([EFSP_START]) + bytes(body) + bytes([chk, EFSP_END])
    return bytes([EFSP_START]) + bytes(body) + bytes([EFSP_END])


def verify_efsp_checksum(frame: bytes) -> bool:
    """Verify EFSP frame framing ('S'..'E') and one's-complement byte sum checksum."""
    if not frame or len(frame) < 4:
        return False
    if frame[0] != EFSP_START or frame[-1] != EFSP_END:
        return False
    calc = (~sum(frame[1:-2])) & 0xFF
    return calc == frame[-2]


def parse_efsp_program_version(raw: bytes) -> Optional[Tuple[str, str]]:
    """
    Parse 11-byte ReadProgramVersion ('SVE') ASCII reply, e.g. b'0573D022D12'.
    Returns (machine_type_4char, software_package_7char) or None if invalid.
    """
    if not raw or len(raw) < 8:
        return None
    try:
        text = raw[:11].decode("ascii").strip("\x00\r\n ")
    except UnicodeDecodeError:
        return None
    if len(text) >= 8 and text[:4].isdigit() and all(32 <= ord(c) < 127 for c in text):
        return text[:4], text[4:]
    return None


def parse_efsp_ef573_eeprom_block1(block1: bytes) -> Dict[str, Any]:
    """
    Decode verified EF573 (Type 0573) statistics & settings from EEPROM Block 1 (256 bytes,
    absolute offsets 0x0100..0x01FF; relative offsets 0x64..0xE8 inside block1).
    """
    if not block1 or len(block1) < 0xEC:
        return {}

    def u8(rel: int) -> int:
        return block1[rel]

    def u16(rel: int) -> int:
        return struct.unpack_from("<H", block1, rel)[0]

    def u32(rel: int) -> int:
        return struct.unpack_from("<I", block1, rel)[0]

    return {
        "grinding_corr_s1_pct": u8(0x64),
        "grinding_corr_s12_pct": u8(0x65),
        "grinding_corr_s3_pct": u8(0x66),
        "water_hardness": u8(0x67),
        "beverages": {
            "espresso": u32(0x6C),
            "coffee": u32(0x70),           # EFSP: "white coffee"
            "coffee_lungo": u32(0x74),
            "americano": u32(0x78),
            "cappuccino": u32(0x7C),
            "latte_macchiato": u32(0x80),
            "warm_milk": u32(0x84),
            "hot_water": u32(0x88),
            "my_coffee": u32(0x8C),
            "steam": u32(0x90),
            "ground_coffee": u32(0x94),
        },
        "intakes_1_cup": u32(0x98),
        "intakes_2_cups": u32(0x9C),
        "intakes_total": u32(0xA0),
        "maintenance": {
            "times_cleaned": u32(0xA4),
            "frother_cleanings": u32(0xA8),
            "times_flushed": u32(0xAC),
            "frother_rinses": u32(0xB0),
            "filter_rinses": u32(0xB4),
            "filter_replacements": u32(0xB8),
            "times_decalcified": u32(0xBC),
            "app_deliveries": u32(0xC0),
        },
        "faults": {
            "no_heat": u8(0xC4),
            "ntc": u8(0xC5),
            "brew_unit": u8(0xC6),
            "motor_valve": u8(0xC7),
            "system": u8(0xC8),
        },
        "decalc_counter": u32(0xCC),
        "since_descale_msg": u32(0xD0),
        "cleaning_counter_bu": u16(0xD6),
        "cleaning_counter_foamer": u16(0xDC),
        "filter_qty_ml": u32(0xE4),
    }


# Known Nivona CafeRomatica Model Codes
NIVONA_MODEL_CATALOG = {
    "0500": "Nivona CafeRomatica 520 / 530",
    "0520": "Nivona CafeRomatica 520",
    "0530": "Nivona CafeRomatica 530",
    "0550": "Nivona CafeRomatica 550",
    "0560": "Nivona CafeRomatica 560",
    "0573": "Nivona CafeRomatica 7xx Series (EF573)",
    "0646": "Nivona CafeRomatica 646",
    "0656": "Nivona CafeRomatica 656",
    "0660": "Nivona CafeRomatica 660",
    "0670": "Nivona CafeRomatica 670",
    "0680": "Nivona CafeRomatica 680",
    "0698": "Nivona CafeRomatica 768 / 769 / 778 / 788",
    "0756": "Nivona CafeRomatica 756",
    "0757": "Nivona CafeRomatica 757",
    "0758": "Nivona CafeRomatica 758",
    "0759": "Nivona CafeRomatica 759",
    "0767": "Nivona CafeRomatica 767",
    "0768": "Nivona CafeRomatica 768",
    "0769": "Nivona CafeRomatica 769",
    "0777": "Nivona CafeRomatica 777",
    "0778": "Nivona CafeRomatica 778",
    "0779": "Nivona CafeRomatica 779",
    "0788": "Nivona CafeRomatica 788",
    "0789": "Nivona CafeRomatica 789",
    "0790": "Nivona CafeRomatica 790",
    "0795": "Nivona CafeRomatica 795",
    "0830": "Nivona CafeRomatica 830",
    "0831": "Nivona CafeRomatica 831",
    "0841": "Nivona CafeRomatica 841",
    "0842": "Nivona CafeRomatica 842",
    "0845": "Nivona CafeRomatica 845",
    "0858": "Nivona CafeRomatica 858",
    "0859": "Nivona CafeRomatica 859",
    "0877": "Nivona CafeRomatica 877",
    "0930": "Nivona CafeRomatica 930",
    "0960": "Nivona CafeRomatica 960",
    "0970": "Nivona CafeRomatica 970",
    "1030": "Nivona CafeRomatica 1030",
    "1040": "Nivona CafeRomatica 1040",
    "EF1040": "Nivona NIVO 8101 / 8103 (EF1040)",
    "8101": "Nivona NIVO 8101",
    "8103": "Nivona NIVO 8103",
}

# Nivona Error Codes (Eugster/Frismag AG specification)
NIVONA_ERROR_CODES = {
    1: {"name": "Thermoblock NTC Sensor Short/Open", "severity": "CRITICAL", "desc": "Temperature sensor coffee heater disconnected or defective"},
    2: {"name": "Steam Heater NTC Sensor Short/Open", "severity": "CRITICAL", "desc": "Secondary heater sensor disconnected or defective"},
    3: {"name": "Ceramic Valve NTC Sensor Defective", "severity": "WARNING", "desc": "Multiway valve temperature sensor faulty"},
    5: {"name": "Thermoblock Heating Timeout", "severity": "CRITICAL", "desc": "Coffee heater failed to reach operating temperature within timeout"},
    7: {"name": "NTC Sensor Malfunction", "severity": "WARNING", "desc": "Abnormal temperature delta or sensor curve mismatch"},
    8: {"name": "Brew Unit Blocked / Encoder Fault", "severity": "CRITICAL", "desc": "Brew group mechanical jamming or motor microswitch failure"},
    9: {"name": "Multi-way Valve Position Error", "severity": "CRITICAL", "desc": "Ceramic multi-way valve failed to index to target port"},
    10: {"name": "Main Electronic Communication Error", "severity": "CRITICAL", "desc": "UART / I2C bus communication timeout on logic board"},
    20: {"name": "Brew Unit Drive Bus Failure", "severity": "CRITICAL", "desc": "No communication with brewing unit motor controller"},
    21: {"name": "Brew Unit Travel Time Exceeded", "severity": "WARNING", "desc": "Brew group drive took too long to complete cycle (gear wear or lubrication needed)"},
}


class NivonaDriver(BaseApplianceDriver):
    """Nivona CafeRomatica appliance driver for SPECTRA (EFSP binary RJ12 + ASCII fallback)."""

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
    # EFSP Binary Wire Helpers
    # ------------------------------------------------------------------

    def _efsp_xfer(
        self,
        conn: Any,
        pkt: bytes,
        expected_len: int,
        timeout: float = 0.6,
        check_crc: bool = True,
        retries: int = 1,
        retry_delay: float = 0.1,
    ) -> Optional[bytes]:
        """Transmit an EFSP binary telegram and read the fixed-length response."""
        if not (hasattr(conn, "write") and hasattr(conn, "read")):
            return None
        attempts = max(1, int(retries))
        for attempt in range(attempts):
            try:
                if hasattr(conn, "drain_rx"):
                    try:
                        conn.drain_rx()
                    except Exception:
                        pass
                elif hasattr(conn, "flush"):
                    try:
                        conn.flush()
                    except Exception:
                        pass
                conn.write(pkt)
                buf = bytearray()
                eff_timeout = max(float(timeout), 0.12)
                deadline = time.monotonic() + eff_timeout
                first = True
                got_nack = False
                while len(buf) < expected_len:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    chunk = conn.read(
                        max(expected_len - len(buf), 64),
                        timeout_sec=min(rem, min(eff_timeout, 0.25) if first else 0.12),
                    )
                    first = False
                    if not chunk:
                        if buf:
                            # Allow one short grace wait if transfer is mid-frame
                            if deadline - time.monotonic() <= 0:
                                break
                            continue
                        break
                    buf.extend(chunk)
                    # Fast-exit on 3-byte unchecksummed NACK ('S' 'N' 'E') or
                    # 4-byte checksummed NACK ('S' 'N' 0xB1 'E')
                    if (
                        len(buf) == 3
                        and buf[0] == EFSP_START
                        and buf[1] == EFSP_NACK
                        and buf[2] == EFSP_END
                    ) or (
                        len(buf) == 4
                        and buf[0] == EFSP_START
                        and buf[1] == EFSP_NACK
                        and buf[3] == EFSP_END
                    ):
                        got_nack = True
                        break
                if got_nack:
                    return None
                raw = bytes(buf)
                if len(raw) >= expected_len:
                    raw = raw[:expected_len]
                    if not check_crc or verify_efsp_checksum(raw):
                        return raw
            except Exception:
                pass
            if attempt + 1 < attempts and retry_delay > 0:
                time.sleep(retry_delay)
        return None

    def _efsp_probe(self, conn: Any) -> Optional[ApplianceIdentification]:
        """Probe via authentic EFSP ReadProgramVersion ('SVE') + Ident ('SF') + Serial ('SEL')."""
        ver_raw = self._efsp_xfer(
            conn,
            build_efsp_telegram(ord("V"), has_checksum=False),
            expected_len=11,
            timeout=0.15,
            check_crc=False,
            retries=2,
            retry_delay=0.02,
        )
        parsed = parse_efsp_program_version(ver_raw) if ver_raw else None
        if not parsed:
            return None

        machine_type, sw_pkg = parsed

        # ReadIdentification ('SF<chk>E' -> 20B)
        ident_str = ""
        id_raw = self._efsp_xfer(conn, build_efsp_telegram(ord("F")), expected_len=20, timeout=0.6, retries=3)
        if id_raw and id_raw[1] == ord("F"):
            ident_str = id_raw[2:18].split(b"\x00", 1)[0].decode("ascii", errors="replace").rstrip("-").strip()

        # ReadSerialNumber ('SEL<chk>E' -> 25B)
        serial_str = ""
        sn_raw = self._efsp_xfer(conn, build_efsp_telegram(ord("E"), ord("L")), expected_len=25, timeout=0.6, retries=3)
        if sn_raw and sn_raw[1] == ord("E") and sn_raw[2] == ord("L"):
            serial_str = sn_raw[3:23].decode("ascii", errors="replace").strip("\x00 ")

        # Resolve exact model: serial 3-digit prefix (e.g. '758573...' -> '0758') > ident > machine_type
        matched_model: Optional[str] = None
        if len(serial_str) >= 3 and serial_str[:3].isdigit():
            matched_model = NIVONA_MODEL_CATALOG.get(f"0{serial_str[:3]}")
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
            protocol_name=f"Eugster/Frismag EFSP Binary ({active_baud} 8N1)",
            raw_ident=raw_ident,
        )
        try:
            setattr(conn, "_cached_efsp_ident", ident)
            setattr(conn, "_cached_ef", ef_code)
            setattr(conn, "_detected_vendor", "nivona")
        except Exception:
            pass
        self.capabilities = ApplianceCapabilities(
            has_live_sensors=True,
            has_thermal_sensors=True,
            has_dual_heaters=False,
            has_flowmeter=False,
            has_beverage_counters=True,
            has_maintenance_counters=True,
            has_lifetime_metrics=True,
            has_active_alerts=True,
            has_actuator_tests=False,
        )
        return ident

    def _efsp_read_eeprom_block(self, conn: Any, block_num: int) -> Optional[bytes]:
        """Read one 256-byte EEPROM block via EFSP ReadEepromBlock ('SER<blk><chk>E' -> 262B)."""
        raw = self._efsp_xfer(
            conn,
            build_efsp_telegram(ord("E"), ord("R"), bytes([block_num & 0xFF])),
            expected_len=262,
            timeout=1.0,
            retries=3,
        )
        if raw and raw[1] == ord("E") and raw[2] == ord("R") and raw[3] == (block_num & 0xFF):
            return raw[4:260]
        return None

    def _efsp_read_eeprom_block_old(self, conn: Any) -> Optional[bytes]:
        """Read legacy 256-byte EEPROM block via EFSP ReadEepromBlockTelegramOld ('SRE' -> 260B, no checksum)."""
        raw = self._efsp_xfer(
            conn,
            build_efsp_telegram(ord("R"), has_checksum=False),
            expected_len=260,
            timeout=1.0,
            check_crc=False,
            retries=3,
        )
        if raw and raw[0] == EFSP_START and raw[1] == ord("R") and raw[-1] == EFSP_END:
            return raw[2:258]
        return None

    def _efsp_read_analog(self, conn: Any, channel: int) -> Optional[int]:
        """Read 16-bit big-endian analog channel via EFSP ReadAnalogIO ('SMA<ch><chk>E' -> 8B)."""
        raw = self._efsp_xfer(
            conn,
            build_efsp_telegram(ord("M"), ord("A"), bytes([channel & 0xFF])),
            expected_len=8,
            timeout=0.3,
            retries=3,
        )
        if raw and raw[1] == ord("M") and raw[2] == ord("A") and raw[3] == (channel & 0xFF):
            return (raw[4] << 8) | raw[5]
        return None

    def _efsp_read_digital(self, conn: Any, channel: int) -> Optional[int]:
        """Read digital IO channel status via EFSP ReadDigitalIO ('SMI<ch><chk>E' -> 7B)."""
        raw = self._efsp_xfer(
            conn,
            build_efsp_telegram(ord("M"), ord("I"), bytes([channel & 0xFF])),
            expected_len=7,
            timeout=0.25,
            retries=3,
        )
        if raw and raw[1] == ord("M") and raw[2] == ord("I") and raw[3] == (channel & 0xFF):
            return raw[4]
        return None

    def _efsp_read_digital_feedback(self, conn: Any, channel: int) -> Optional[int]:
        """Read digital actuator feedback channel via EFSP ReadDigitalFeedback ('SMF<ch><chk>E' -> 7B)."""
        raw = self._efsp_xfer(
            conn,
            build_efsp_telegram(ord("M"), ord("F"), bytes([channel & 0xFF])),
            expected_len=7,
            timeout=0.25,
            retries=3,
        )
        if raw and raw[1] == ord("M") and raw[2] == ord("F") and raw[3] == (channel & 0xFF):
            return raw[4]
        return None

    def _efsp_read_ascii_string(self, conn: Any, channel: int) -> Optional[str]:
        """Read 32-byte NUL-terminated live ASCII string via EFSP ReadAsciiString ('SMS<ch><chk>E' -> 38B)."""
        raw = self._efsp_xfer(
            conn,
            build_efsp_telegram(ord("M"), ord("S"), bytes([channel & 0xFF])),
            expected_len=38,
            timeout=0.4,
            retries=3,
        )
        if raw and raw[1] == ord("M") and raw[2] == ord("S") and raw[3] == (channel & 0xFF):
            return raw[4:36].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
        return None

    def _efsp_read_identification_number(self, conn: Any, id_type: int) -> Optional[bytes]:
        """Read 32-byte module/GUID identification number via EFSP ReadIdentificationNumber ('SEA<u16 BE><chk>E' -> 39B)."""
        payload = struct.pack(">H", id_type & 0xFFFF)
        raw = self._efsp_xfer(
            conn,
            build_efsp_telegram(ord("E"), ord("A"), payload),
            expected_len=39,
            timeout=0.6,
            retries=3,
        )
        if raw and raw[1] == ord("E") and raw[2] == ord("A") and raw[3:5] == payload:
            return raw[5:37]
        return None

    def _efsp_read_production_flag(self, conn: Any) -> Optional[Tuple[int, int]]:
        """Read 2-byte production flags via EFSP ReadProductionFlag ('SEG<chk>E' -> 7B)."""
        raw = self._efsp_xfer(
            conn,
            build_efsp_telegram(ord("E"), ord("G")),
            expected_len=7,
            timeout=0.4,
            retries=3,
        )
        if raw and raw[1] == ord("E") and raw[2] == ord("G"):
            return raw[3], raw[4]
        return None

    def efsp_set_baudrate(self, conn: Any, baudrate: int, option: int = 0) -> bool:
        """
        Negotiate UART baudrate via EFSP SetBaudrateTelegram ('S' 'R' <u32 BE baud> <u16 BE opt> <chk> 'E').
        Switches the host serial port baudrate only after receiving a valid 4-byte ACK ('S' 'A' <chk> 'E').
        """
        target = int(baudrate)
        if target not in self.supported_baudrates:
            raise ValueError(f"Unsupported EFSP baudrate {target}; supported: {self.supported_baudrates}")
        pkt = build_efsp_telegram(ord("R"), data=struct.pack(">IH", target, int(option) & 0xFFFF))
        ack = self._efsp_xfer(conn, pkt, expected_len=4, timeout=0.4, check_crc=True, retries=2)
        if not (ack and ack[1] == EFSP_ACK):
            return False
        if callable(getattr(conn, "set_baudrate", None)):
            return bool(conn.set_baudrate(target))
        return True

    def efsp_read_eeprom_blocks(
        self,
        conn: Any,
        block_indices: Optional[Iterable[int]] = None,
    ) -> Dict[int, bytes]:
        """Read specified 256-byte EFSP EEPROM blocks (default: blocks 0..15)."""
        indices = list(range(16)) if block_indices is None else [int(i) for i in block_indices]
        blocks: Dict[int, bytes] = {}
        for blk in indices:
            if 0 <= blk <= 255:
                data = self._efsp_read_eeprom_block(conn, blk)
                if data is not None:
                    blocks[blk] = data
        return blocks

    def efsp_query_readonly(self, conn: Any, raw_cmd: str) -> Dict[str, Any]:
        """
        Safely execute ONLY read-only EFSP commands:
        SVE, SF, SEL, SEQ, SEG, SRE, SER <blk>, SMA <ch>, SMI <ch>, SMF <ch>, SMS <ch>, SEA <idType>.
        Rejects any write or actuator command with ValueError.
        """
        err_msg = (
            "Only read-only EFSP commands (SVE, SF, SEL, SEQ, SEG, SRE, "
            "SER <blk>, SMA <ch>, SMI <ch>, SMF <ch>, SMS <ch>, SEA <idType>) are permitted."
        )
        cmd_str = str(raw_cmd or "").strip()
        if cmd_str.upper().startswith("EFSP:"):
            cmd_str = cmd_str[5:].strip()
        cmd_up = cmd_str.upper()
        if not cmd_up:
            raise ValueError(err_msg)

        if cmd_up == "SVE":
            ver_raw = self._efsp_xfer(
                conn,
                build_efsp_telegram(ord("V"), has_checksum=False),
                expected_len=11,
                timeout=0.15,
                check_crc=False,
                retries=2,
                retry_delay=0.02,
            )
            prog_str = ""
            if ver_raw:
                prog_str = ver_raw[:11].decode("ascii", errors="replace").strip("\x00\r\n ")
            parsed = parse_efsp_program_version(ver_raw) if ver_raw else None
            return {
                "cmd": "SVE",
                "ok": bool(ver_raw),
                "program_version": prog_str,
                "machine_type": parsed[0] if parsed else "",
                "software_package": parsed[1] if parsed else "",
                "raw_hex": ver_raw.hex() if ver_raw else "",
            }

        if cmd_up == "SF":
            id_raw = self._efsp_xfer(conn, build_efsp_telegram(ord("F")), expected_len=20, timeout=0.6, retries=3)
            model_id = ""
            if id_raw and id_raw[1] == ord("F"):
                model_id = id_raw[2:18].split(b"\x00", 1)[0].decode("ascii", errors="replace").rstrip("-").strip()
            return {
                "cmd": "SF",
                "ok": bool(id_raw and id_raw[1] == ord("F")),
                "model_id": model_id,
                "raw_hex": id_raw.hex() if id_raw else "",
            }

        if cmd_up == "SEL":
            sn_raw = self._efsp_xfer(conn, build_efsp_telegram(ord("E"), ord("L")), expected_len=25, timeout=0.6, retries=3)
            serial_str = ""
            if sn_raw and sn_raw[1] == ord("E") and sn_raw[2] == ord("L"):
                serial_str = sn_raw[3:23].decode("ascii", errors="replace").strip("\x00 ")
            return {
                "cmd": "SEL",
                "ok": bool(sn_raw and sn_raw[1] == ord("E") and sn_raw[2] == ord("L")),
                "serial_number": serial_str,
                "raw_hex": sn_raw.hex() if sn_raw else "",
            }

        if cmd_up == "SEQ":
            pcb_raw = self._efsp_xfer(conn, build_efsp_telegram(ord("E"), ord("Q")), expected_len=20, timeout=0.6, retries=3)
            pcb_serial = ""
            if pcb_raw and pcb_raw[1] == ord("E") and pcb_raw[2] == ord("Q"):
                pcb_serial = pcb_raw[3:18].decode("ascii", errors="replace").strip("\x00 ")
            return {
                "cmd": "SEQ",
                "ok": bool(pcb_raw and pcb_raw[1] == ord("E") and pcb_raw[2] == ord("Q")),
                "pcb_serial": pcb_serial,
                "raw_hex": pcb_raw.hex() if pcb_raw else "",
            }

        if cmd_up == "SEG":
            flags = self._efsp_read_production_flag(conn)
            return {
                "cmd": "SEG",
                "ok": flags is not None,
                "d0": flags[0] if flags is not None else None,
                "d1": flags[1] if flags is not None else None,
                "raw_hex": bytes(flags).hex() if flags is not None else "",
            }

        if cmd_up == "SRE":
            block = self._efsp_read_eeprom_block_old(conn)
            return {
                "cmd": "SRE",
                "ok": block is not None,
                "block": 0,
                "legacy": True,
                "byte_count": len(block) if block is not None else 0,
                "block_hex": block.hex() if block is not None else "",
                "raw_hex": block.hex() if block is not None else "",
            }

        m = re.fullmatch(r"(SER|SMA|SMI|SMF|SMS|SEA)(?:[\s:]+|\()([0-9A-FX]+)\)?", cmd_up)
        if not m:
            raise ValueError(err_msg)

        op, arg = m.group(1), m.group(2)
        try:
            if arg.startswith("0X") or any(c in "ABCDEF" for c in arg):
                idx = int(arg, 16)
            else:
                idx = int(arg, 10)
        except ValueError as exc:
            raise ValueError(err_msg) from exc

        max_idx = 0xFFFF if op == "SEA" else 255
        if not (0 <= idx <= max_idx):
            raise ValueError(f"{op} index {idx} out of range (0..{max_idx}).")

        if op == "SER":
            block = self._efsp_read_eeprom_block(conn, idx)
            return {
                "cmd": f"SER {idx}",
                "ok": block is not None,
                "block": idx,
                "byte_count": len(block) if block is not None else 0,
                "block_hex": block.hex() if block is not None else "",
                "raw_hex": block.hex() if block is not None else "",
            }

        if op == "SEA":
            id_bytes = self._efsp_read_identification_number(conn, idx)
            ascii_val = ""
            if id_bytes is not None:
                ascii_val = id_bytes.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
            return {
                "cmd": f"SEA {idx}",
                "ok": id_bytes is not None,
                "id_type": idx,
                "identification_ascii": ascii_val,
                "raw_hex": id_bytes.hex() if id_bytes is not None else "",
            }

        if op == "SMS":
            text = self._efsp_read_ascii_string(conn, idx)
            return {
                "cmd": f"SMS {idx}",
                "ok": text is not None,
                "channel": idx,
                "text": text if text is not None else "",
                "label": f"ASCII String {idx}",
            }

        if op == "SMF":
            fb_val = self._efsp_read_digital_feedback(conn, idx)
            return {
                "cmd": f"SMF {idx}",
                "ok": fb_val is not None,
                "channel": idx,
                "state": (1 if fb_val else 0) if fb_val is not None else None,
                "raw": fb_val,
                "label": f"Digital Feedback {idx}",
            }

        if op == "SMA":
            val = self._efsp_read_analog(conn, idx)
            decoded: Any = val
            unit = "raw"
            label = f"Analog Channel {idx}"
            if val is not None:
                if idx == 1:
                    decoded = round(val / 10.0, 1)
                    unit = "°C"
                    label = "Coffee Thermoblock NTC"
                elif idx == 10:
                    decoded = val
                    unit = "mV"
                    label = "Logic 5V Rail"
                elif idx == 11:
                    decoded = val
                    unit = "mV"
                    label = "Actuator 24V Bus"
                elif idx == 12:
                    decoded = val
                    unit = "V"
                    label = "Mains AC Voltage"
            return {
                "cmd": f"SMA {idx}",
                "ok": val is not None,
                "channel": idx,
                "raw_u16": val,
                "decoded_value": decoded,
                "unit": unit,
                "label": label,
            }

        # SMI
        digital_labels = {
            3: "Brew Group Lock",
            7: "Drip Tray",
            9: "Pre-Ground Chute",
            11: "Water Tank",
        }
        d_val = self._efsp_read_digital(conn, idx)
        return {
            "cmd": f"SMI {idx}",
            "ok": d_val is not None,
            "channel": idx,
            "state": (1 if d_val else 0) if d_val is not None else None,
            "raw": d_val,
            "label": digital_labels.get(idx, f"Digital Channel {idx}"),
        }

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
        """Execute a strictly read-only Eugster BLE H* diagnostic command."""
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
        parsed = parse_efsp_program_version(ver_str.encode("ascii", errors="ignore")) if ver_str else None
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
            protocol_name="Eugster/Frismag BLE H* Protocol",
            raw_ident=raw_ident or ef_code,
        )
        try:
            setattr(conn, "_cached_efsp_ident", ident)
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
        cached_ident = ident or getattr(conn, "_cached_efsp_ident", None)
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
        1. Eugster/Frismag BLE H* binary protocol (when connected over ble://).
        2. Authentic EFSP binary ReadProgramVersion ('SVE') over RJ12.
        3. Legacy / Demo cleartext ASCII fallback ('TY:' / 'RE:0000').
        """
        try:
            if self._is_ble_conn(conn):
                ble_ident = self._ble_probe(conn)
                if ble_ident is not None:
                    return ble_ident
                return None

            efsp_ident = self._efsp_probe(conn)
            if efsp_ident is not None:
                return efsp_ident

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
                    return ApplianceIdentification(
                        vendor="Nivona",
                        model=matched_model or f"Nivona CafeRomatica ({raw_ident})",
                        firmware_version=raw_ident,
                        protocol_name="Eugster/Frismag AG Cleartext ASCII",
                        raw_ident=raw_ident,
                    )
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
                            protocol_name="Eugster/Frismag AG EEPROM Mode",
                            raw_ident=val,
                        )
        except Exception:
            pass

        return None

    def _read_live_sensors_efsp(
        self,
        conn: Any,
        fast_poll: bool = False,
        ident: Optional[ApplianceIdentification] = None,
    ) -> Optional[Dict[str, Any]]:
        """Read live analog/digital sensors via EFSP Monitoring ('SMA' / 'SMI')."""
        tb_raw = self._efsp_read_analog(conn, 1)
        if tb_raw is None:
            return None

        self.capabilities = ApplianceCapabilities(
            has_live_sensors=True,
            has_thermal_sensors=True,
            has_dual_heaters=False,
            has_flowmeter=False,
            has_beverage_counters=True,
            has_maintenance_counters=True,
            has_lifetime_metrics=True,
            has_active_alerts=True,
            has_actuator_tests=False,
        )

        ef_code = ""
        cached_ident = ident or getattr(conn, "_cached_efsp_ident", None)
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
        if not ef_code and not getattr(conn, "_efsp_sve_probed", False):
            try:
                setattr(conn, "_efsp_sve_probed", True)
            except Exception:
                pass
            ver_raw = self._efsp_xfer(
                conn,
                build_efsp_telegram(ord("V"), has_checksum=False),
                expected_len=11,
                timeout=0.3,
                check_crc=False,
            )
            parsed_ver = parse_efsp_program_version(ver_raw) if ver_raw else None
            if parsed_ver:
                mtype, _ = parsed_ver
                ef_code = f"EF{mtype.lstrip('0') or mtype}"
                try:
                    setattr(conn, "_cached_ef", ef_code)
                except Exception:
                    pass
        if not ef_code:
            ef_code = "EF573"

        # On EF573, Analog[1] is coffee thermoblock temperature in 0.1 °C units (e.g. 667 -> 66.7 °C)
        temp_c = round(tb_raw / 10.0, 1) if 0 < tb_raw < 2000 else None
        v5_mv = self._efsp_read_analog(conn, 10) if not fast_poll else None
        v24_mv = self._efsp_read_analog(conn, 11) if not fast_poll else None
        mains_v = self._efsp_read_analog(conn, 12) if not fast_poll else None

        # Verified EF573 Digital IO switches (SMI, active-high 1 = OK / Seated / Closed):
        #   D11 = Water Tank, D07 = Drip Tray, D03 = Brew Group Lock, D09 = Pre-Ground Chute
        d_tank = self._efsp_read_digital(conn, 11)
        d_tray = self._efsp_read_digital(conn, 7)
        d_brew = self._efsp_read_digital(conn, 3)
        d_chute = self._efsp_read_digital(conn, 9)

        digital_states: Dict[int, int] = {}
        for ch, val in ((3, d_brew), (7, d_tray), (9, d_chute), (11, d_tank)):
            if val is not None:
                digital_states[ch] = val

        tank_ok = (d_tank == 1) if d_tank is not None else True
        tray_ok = (d_tray == 1) if d_tray is not None else True
        brew_ok = (d_brew == 1) if d_brew is not None else True
        chute_closed = (d_chute == 1) if d_chute is not None else True

        temp_ok = (15.0 <= temp_c <= 130.0) if temp_c is not None else False
        switches_ok = tank_ok and tray_ok and brew_ok and chute_closed
        ready_ok = temp_ok and (temp_c is not None and temp_c >= 60.0) and switches_ok
        if not switches_ok:
            readiness = "Service Required"
        elif ready_ok:
            readiness = "Ready"
        elif temp_ok:
            readiness = "Heating"
        else:
            readiness = "Check Sensor"

        switches: List[Dict[str, Any]] = [
            {
                "id": "water_tank",
                "name": "Water Tank Float Switch",
                "status": "Full / Seated" if tank_ok else "Empty / Removed",
                "ok": tank_ok,
                "badge": "OK" if tank_ok else "REFILL",
                "details": f"EFSP ReadDigitalIO(11) = {d_tank}",
                "icon": "💧",
            },
            {
                "id": "drip_tray",
                "name": "Drip Tray Sensor",
                "status": "Inserted" if tray_ok else "Tray Missing / Out",
                "ok": tray_ok,
                "badge": "OK" if tray_ok else "MISSING",
                "details": f"EFSP ReadDigitalIO(7) = {d_tray}",
                "icon": "📥",
            },
            {
                "id": "brew_group",
                "name": "Brew Group Presence Switch",
                "status": "Locked in Place" if brew_ok else "Brew Group Unlocked / Out",
                "ok": brew_ok,
                "badge": "OK" if brew_ok else "MISSING",
                "details": f"EFSP ReadDigitalIO(3) = {d_brew}",
                "icon": "⚙️",
            },
            {
                "id": "powder_chute",
                "name": "Pre-Ground Coffee Chute",
                "status": "Closed" if chute_closed else "Lid Open",
                "ok": chute_closed,
                "badge": "OK" if chute_closed else "OPEN",
                "details": f"EFSP ReadDigitalIO(9) = {d_chute}",
                "icon": "🥄",
            },
            {
                "id": "machine_ready",
                "name": "Appliance Operating State",
                "status": (
                    "Ready / Nominal (EFSP Live)"
                    if ready_ok
                    else ("Not Ready (Check Contacts)" if not switches_ok else f"Heating / Standby ({temp_c} °C)")
                ),
                "ok": ready_ok,
                "badge": "READY" if ready_ok else ("CHECK" if not switches_ok else "HEATING"),
                "details": f"EFSP Analog[1]={tb_raw} ({temp_c} °C), D11={d_tank}, D07={d_tray}, D03={d_brew}, D09={d_chute}",
                "icon": "☕",
            },
        ]

        sensors: List[Dict[str, Any]] = [
            {
                "id": "heater_coffee",
                "name": "Coffee Thermoblock",
                "status": f"{temp_c:.1f} °C" if temp_c is not None else "No Reply",
                "ok": temp_ok,
                "badge": f"{temp_c:.1f} °C" if temp_c is not None else "NO FRAME",
                "details": f"EFSP ReadAnalogIO(1) raw={tb_raw} (0.1 °C/LSB)",
                "icon": "☕",
                "value": temp_c,
                "unit": "°C",
            }
        ]
        if v5_mv is not None:
            sensors.append({
                "id": "rail_5v",
                "name": "Logic 5V Rail",
                "status": f"{v5_mv / 1000.0:.2f} V",
                "ok": 4500 <= v5_mv <= 5500,
                "badge": f"{v5_mv / 1000.0:.2f} V",
                "details": f"EFSP ReadAnalogIO(10) raw={v5_mv} mV",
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
                "details": f"EFSP ReadAnalogIO(11) raw={v24_mv} mV",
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
                "details": f"EFSP ReadAnalogIO(12) raw={mains_v} V",
                "icon": "🔌",
                "value": mains_v,
                "unit": "V",
            })

        alerts: List[Dict[str, Any]] = []
        if not tank_ok:
            alerts.append({"name": "Water Tank Empty / Removed", "details": "Refill or seat water tank", "blocking": True})
        if not tray_ok:
            alerts.append({"name": "Drip Tray Missing / Out", "details": "Insert drip tray", "blocking": True})
        if not brew_ok:
            alerts.append({"name": "Brew Group Unlocked / Out", "details": "Seat and lock brew group", "blocking": True})
        if not chute_closed:
            alerts.append({"name": "Pre-Ground Coffee Chute Open", "details": "Close pre-ground coffee lid", "blocking": True})

        return {
            "protocol": "Eugster/Frismag EFSP Binary",
            "readiness": readiness,
            "switches": switches,
            "sensors": sensors,
            "alerts": alerts,
            "telemetry": {
                "is_dual_heater": False,
                "heater_count": 1,
                "heater_coffee_c": temp_c,
                "heater_coffee_str": f"{temp_c:.1f} °C" if temp_c is not None else "No Frame",
                "heater_coffee_status": "Ready to Brew" if ready_ok else "Heating",
                "heater_steam_str": "Not Installed (Single Heater)",
                "heater_steam_status": "Not Installed",
                "machine_state_badge": "READY" if ready_ok else "HEATING",
                "machine_state_status": readiness,
                "flow_pulses": 0,
                "flow_rate_ml_s": 0.0,
                "flow_volume_ml": 0.0,
            },
            "capabilities": {
                "vendor": "Nivona",
                "topology": "nivona_single",
                "protocol": "Eugster/Frismag EFSP Binary",
                "ef_code": ef_code,
                "has_live_frame": True,
                "has_coffee_temp": temp_c is not None,
                "has_steam_temp": False,
                "has_flowmeter": False,
                "has_bu_encoder": False,
                "has_valve_state": False,
                "has_as_shunt": False,
                "has_bean_sensor": False,
                "has_grounds_sensor": False,
                "has_door_sensor": False,
                "has_cup_sensor": False,
                "has_pressure_sensor": False,
                "has_filter_sensor": False,
            },
            "raw_frames": {
                "primary_cmd": "EFSP:SMA(1)",
                "primary_raw": f"A1={tb_raw} A10={v5_mv} A11={v24_mv} A12={mains_v}",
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
        Prefers EFSP binary monitoring ('SMA'/'SMI') on real hardware; falls back to ASCII 'HZ:'.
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

            # 1. Try authentic EFSP binary monitoring first
            efsp_live = self._read_live_sensors_efsp(conn, fast_poll=fast_poll)
            if efsp_live is not None:
                return efsp_live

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

            temp_c: Optional[float] = 92.5 if has_valid else None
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
                "protocol": "Eugster/Frismag AG ASCII",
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
                    "protocol": "Eugster/Frismag AG ASCII",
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
    ) -> ApplianceTelemetry:
        """
        Extract complete Nivona CafeRomatica counters, maintenance metrics, and fault logs.
        Uses EFSP binary ReadEepromBlock(1) on real EFSP hardware; falls back to ASCII/Demo.
        """
        if progress_cb:
            progress_cb(0.10, "Probing Nivona CafeRomatica hardware...")

        ident = self.probe(conn) or ApplianceIdentification(
            vendor="Nivona",
            model="Nivona CafeRomatica Appliance",
            protocol_name="Eugster/Frismag AG Protocol",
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

            settings_map: Dict[str, int] = {}
            for reg_id, key in NIVONA_BLE_SETTINGS_REGISTERS.items():
                val = conn.ble_read_register(reg_id)
                if val is not None:
                    settings_map[key] = int(val)

            # Verified HR 500..504 system fault counters (1:1 match with EFSP EEPROM 0x01C4..0x01C8)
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

        # 1. Authentic EFSP Binary EEPROM Path (verified on EF573 / NICR 758)
        if "EFSP" in (ident.protocol_name or ""):
            block1 = self._efsp_read_eeprom_block(conn, 1)
            if block1:
                parsed = parse_efsp_ef573_eeprom_block1(block1)
                bev_map = parsed.get("beverages", {})
                mnt_map = parsed.get("maintenance", {})
                flt_map = parsed.get("faults", {})

                efsp_bev_order = [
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
                for code, label, category in efsp_bev_order:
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
                    progress_cb(0.80, "Querying live EFSP sensors...")
                ls = self._read_live_sensors_efsp(conn, ident=ident) or self.read_live_sensors(conn)

                active_alerts: List[Dict[str, Any]] = list(ls.get("alerts", []))
                for fc_name, fc_val in error_counters.items():
                    if fc_val > 0:
                        active_alerts.append({
                            "name": f"{fc_name}: {fc_val}",
                            "details": f"Historical EFSP EEPROM counter ({fc_val} recorded event(s))",
                            "blocking": False,
                            "level": "INFO",
                        })
                ls["error_counters"] = dict(error_counters)
                ls["alerts"] = list(active_alerts)

                if progress_cb:
                    progress_cb(1.0, "Nivona EFSP extraction completed successfully.")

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
                "machine_type": "Eugster/Frismag AG Type 0698",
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
