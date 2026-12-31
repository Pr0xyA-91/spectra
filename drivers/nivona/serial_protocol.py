#!/usr/bin/env python3
"""
SPECTRA - Nivona Serial Binary Wire Protocol Helpers
Nivona Serial Protocol (NSP) framing, checksum verification,
low-level read-only UART transfers, and read-only command allowlist execution.
"""

import re
import struct
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .serial_catalog import get_nivona_family_profile

# ============================================================================
# Nivona Serial Binary Framing Constants & Helpers
# ============================================================================

NSP_START = 0x53  # 'S'
NSP_END = 0x45    # 'E'
NSP_ACK = 0x41    # 'A'
NSP_NACK = 0x4E   # 'N'


def build_nivona_telegram(
    cmd: int,
    subcmd: int = 0,
    data: bytes = b"",
    has_checksum: bool = True,
) -> bytes:
    """Serialize a Nivona serial binary telegram: 'S' + cmd + [subcmd] + data + [~sum] + 'E'."""
    body = bytearray([cmd & 0xFF])
    if subcmd:
        body.append(subcmd & 0xFF)
    if data:
        body.extend(data)
    if has_checksum:
        chk = (~sum(body)) & 0xFF
        return bytes([NSP_START]) + bytes(body) + bytes([chk, NSP_END])
    return bytes([NSP_START]) + bytes(body) + bytes([NSP_END])


def verify_nivona_checksum(frame: bytes) -> bool:
    """Verify Nivona serial frame framing ('S'..'E') and one's-complement byte sum checksum."""
    if not frame or len(frame) < 4:
        return False
    if frame[0] != NSP_START or frame[-1] != NSP_END:
        return False
    calc = (~sum(frame[1:-2])) & 0xFF
    return calc == frame[-2]


def parse_nivona_program_version(raw: bytes) -> Optional[Tuple[str, str]]:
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


class NivonaSerialProtocolMixin:
    """Low-level Nivona serial binary UART transfer and read-only query helpers for NivonaDriver."""

    supported_baudrates: List[int] = [9600, 38400, 460800]

    def _nsp_xfer(
        self,
        conn: Any,
        pkt: bytes,
        expected_len: int,
        timeout: float = 0.6,
        check_crc: bool = True,
        retries: int = 1,
        retry_delay: float = 0.1,
    ) -> Optional[bytes]:
        """Transmit a Nivona serial binary telegram and read the fixed-length response."""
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
                        and buf[0] == NSP_START
                        and buf[1] == NSP_NACK
                        and buf[2] == NSP_END
                    ) or (
                        len(buf) == 4
                        and buf[0] == NSP_START
                        and buf[1] == NSP_NACK
                        and buf[3] == NSP_END
                    ):
                        got_nack = True
                        break
                if got_nack:
                    return None
                raw = bytes(buf)
                if len(raw) >= expected_len:
                    raw = raw[:expected_len]
                    if not check_crc or verify_nivona_checksum(raw):
                        return raw
            except Exception:
                pass
            if attempt + 1 < attempts and retry_delay > 0:
                time.sleep(retry_delay)
        return None

    def _nsp_read_eeprom_block(self, conn: Any, block_num: int) -> Optional[bytes]:
        """Read one 256-byte EEPROM block via Nivona serial ReadEepromBlock ('SER<blk><chk>E' -> 262B)."""
        raw = self._nsp_xfer(
            conn,
            build_nivona_telegram(ord("E"), ord("R"), bytes([block_num & 0xFF])),
            expected_len=262,
            timeout=1.0,
            retries=3,
        )
        if raw and raw[1] == ord("E") and raw[2] == ord("R") and raw[3] == (block_num & 0xFF):
            return raw[4:260]
        return None

    def _nsp_read_eeprom_block_old(self, conn: Any) -> Optional[bytes]:
        """Read legacy 256-byte EEPROM block via Nivona serial ReadEepromBlockTelegramOld ('SRE' -> 260B, no checksum)."""
        raw = self._nsp_xfer(
            conn,
            build_nivona_telegram(ord("R"), has_checksum=False),
            expected_len=260,
            timeout=1.0,
            check_crc=False,
            retries=3,
        )
        if raw and raw[0] == NSP_START and raw[1] == ord("R") and raw[-1] == NSP_END:
            return raw[2:258]
        return None

    def _nsp_read_analog(self, conn: Any, channel: int, retries: int = 3, timeout: float = 0.3) -> Optional[int]:
        """Read 16-bit big-endian analog channel via Nivona serial ReadAnalogIO ('SMA<ch><chk>E' -> 8B)."""
        raw = self._nsp_xfer(
            conn,
            build_nivona_telegram(ord("M"), ord("A"), bytes([channel & 0xFF])),
            expected_len=8,
            timeout=timeout,
            retries=retries,
        )
        if raw and raw[1] == ord("M") and raw[2] == ord("A") and raw[3] == (channel & 0xFF):
            return (raw[4] << 8) | raw[5]
        return None

    def _nsp_read_digital(self, conn: Any, channel: int, retries: int = 3, timeout: float = 0.25) -> Optional[int]:
        """Read digital IO channel status via Nivona serial ReadDigitalIO ('SMI<ch><chk>E' -> 7B)."""
        raw = self._nsp_xfer(
            conn,
            build_nivona_telegram(ord("M"), ord("I"), bytes([channel & 0xFF])),
            expected_len=7,
            timeout=timeout,
            retries=retries,
        )
        if raw and raw[1] == ord("M") and raw[2] == ord("I") and raw[3] == (channel & 0xFF):
            return raw[4]
        return None

    def _nsp_read_digital_feedback(self, conn: Any, channel: int) -> Optional[int]:
        """Read digital actuator feedback channel via Nivona serial ReadDigitalFeedback ('SMF<ch><chk>E' -> 7B)."""
        raw = self._nsp_xfer(
            conn,
            build_nivona_telegram(ord("M"), ord("F"), bytes([channel & 0xFF])),
            expected_len=7,
            timeout=0.25,
            retries=3,
        )
        if raw and raw[1] == ord("M") and raw[2] == ord("F") and raw[3] == (channel & 0xFF):
            return raw[4]
        return None

    def _nsp_read_ascii_string(self, conn: Any, channel: int) -> Optional[str]:
        """Read 32-byte NUL-terminated live ASCII string via Nivona serial ReadAsciiString ('SMS<ch><chk>E' -> 38B)."""
        raw = self._nsp_xfer(
            conn,
            build_nivona_telegram(ord("M"), ord("S"), bytes([channel & 0xFF])),
            expected_len=38,
            timeout=0.4,
            retries=3,
        )
        if raw and raw[1] == ord("M") and raw[2] == ord("S") and raw[3] == (channel & 0xFF):
            return raw[4:36].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
        return None

    def _nsp_read_identification_number(self, conn: Any, id_type: int) -> Optional[bytes]:
        """Read 32-byte module/GUID identification number via Nivona serial ReadIdentificationNumber ('SEA<u16 BE><chk>E' -> 39B)."""
        payload = struct.pack(">H", id_type & 0xFFFF)
        raw = self._nsp_xfer(
            conn,
            build_nivona_telegram(ord("E"), ord("A"), payload),
            expected_len=39,
            timeout=0.6,
            retries=3,
        )
        if raw and raw[1] == ord("E") and raw[2] == ord("A") and raw[3:5] == payload:
            return raw[5:37]
        return None

    def _nsp_read_production_flag(self, conn: Any) -> Optional[Tuple[int, int]]:
        """Read 2-byte production flags via Nivona serial ReadProductionFlag ('SEG<chk>E' -> 7B)."""
        raw = self._nsp_xfer(
            conn,
            build_nivona_telegram(ord("E"), ord("G")),
            expected_len=7,
            timeout=0.4,
            retries=3,
        )
        if raw and raw[1] == ord("E") and raw[2] == ord("G"):
            return raw[3], raw[4]
        return None

    def nivona_set_baudrate(self, conn: Any, baudrate: int, option: int = 0) -> bool:
        """
        Negotiate UART baudrate via Nivona serial SetBaudrateTelegram ('S' 'R' <u32 BE baud> <u16 BE opt> <chk> 'E').
        Switches the host serial port baudrate only after receiving a valid 4-byte ACK ('S' 'A' <chk> 'E').
        """
        target = int(baudrate)
        if target not in self.supported_baudrates:
            raise ValueError(f"Unsupported Nivona serial baudrate {target}; supported: {self.supported_baudrates}")
        pkt = build_nivona_telegram(ord("R"), data=struct.pack(">IH", target, int(option) & 0xFFFF))
        ack = self._nsp_xfer(conn, pkt, expected_len=4, timeout=0.4, check_crc=True, retries=2)
        if not (ack and ack[1] == NSP_ACK):
            return False
        if callable(getattr(conn, "set_baudrate", None)):
            return bool(conn.set_baudrate(target))
        return True

    def nivona_read_eeprom_blocks(
        self,
        conn: Any,
        block_indices: Optional[Iterable[int]] = None,
    ) -> Dict[int, bytes]:
        """Read specified 256-byte Nivona serial EEPROM blocks (default: blocks 0..15)."""
        indices = list(range(16)) if block_indices is None else [int(i) for i in block_indices]
        blocks: Dict[int, bytes] = {}
        for blk in indices:
            if 0 <= blk <= 255:
                data = self._nsp_read_eeprom_block(conn, blk)
                if data is not None:
                    blocks[blk] = data
        return blocks

    def nivona_query_readonly(self, conn: Any, raw_cmd: str) -> Dict[str, Any]:
        """
        Safely execute ONLY read-only Nivona serial commands:
        SVE, SF, SEL, SEQ, SEG, SRE, SER <blk>, SMA <ch>, SMI <ch>, SMF <ch>, SMS <ch>, SEA <idType>.
        Strictly rejects mode/test/actuator/write commands (including STS=SetStandbyMode,
        STR=SetRemoteMode, STD/STK/STF/STO, SMO, SMT, SEW, SEY, SB, SP, SQ, SC) with ValueError.
        """
        err_msg = (
            "Only read-only Nivona serial commands (SVE, SF, SEL, SEQ, SEG, SRE, "
            "SER <blk>, SMA <ch>, SMI <ch>, SMF <ch>, SMS <ch>, SEA <idType>) are permitted."
        )
        cmd_str = str(raw_cmd or "").strip()
        if cmd_str.upper().startswith("NSP:"):
            cmd_str = cmd_str[4:].strip()
        cmd_up = cmd_str.upper()
        if not cmd_up:
            raise ValueError(err_msg)

        if cmd_up == "SVE":
            ver_raw = self._nsp_xfer(
                conn,
                build_nivona_telegram(ord("V"), has_checksum=False),
                expected_len=11,
                timeout=0.15,
                check_crc=False,
                retries=2,
                retry_delay=0.02,
            )
            prog_str = ""
            if ver_raw:
                prog_str = ver_raw[:11].decode("ascii", errors="replace").strip("\x00\r\n ")
            parsed = parse_nivona_program_version(ver_raw) if ver_raw else None
            return {
                "cmd": "SVE",
                "ok": bool(ver_raw),
                "program_version": prog_str,
                "machine_type": parsed[0] if parsed else "",
                "software_package": parsed[1] if parsed else "",
                "raw_hex": ver_raw.hex() if ver_raw else "",
            }

        if cmd_up == "SF":
            id_raw = self._nsp_xfer(conn, build_nivona_telegram(ord("F")), expected_len=20, timeout=0.6, retries=3)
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
            sn_raw = self._nsp_xfer(conn, build_nivona_telegram(ord("E"), ord("L")), expected_len=25, timeout=0.6, retries=3)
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
            pcb_raw = self._nsp_xfer(conn, build_nivona_telegram(ord("E"), ord("Q")), expected_len=20, timeout=0.6, retries=3)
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
            flags = self._nsp_read_production_flag(conn)
            return {
                "cmd": "SEG",
                "ok": flags is not None,
                "d0": flags[0] if flags is not None else None,
                "d1": flags[1] if flags is not None else None,
                "raw_hex": bytes(flags).hex() if flags is not None else "",
            }

        if cmd_up == "SRE":
            block = self._nsp_read_eeprom_block_old(conn)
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
            block = self._nsp_read_eeprom_block(conn, idx)
            return {
                "cmd": f"SER {idx}",
                "ok": block is not None,
                "block": idx,
                "byte_count": len(block) if block is not None else 0,
                "block_hex": block.hex() if block is not None else "",
                "raw_hex": block.hex() if block is not None else "",
            }

        if op == "SEA":
            id_bytes = self._nsp_read_identification_number(conn, idx)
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
            text = self._nsp_read_ascii_string(conn, idx)
            return {
                "cmd": f"SMS {idx}",
                "ok": text is not None,
                "channel": idx,
                "text": text if text is not None else "",
                "label": f"ASCII String {idx}",
            }

        if op == "SMF":
            fb_val = self._nsp_read_digital_feedback(conn, idx)
            return {
                "cmd": f"SMF {idx}",
                "ok": fb_val is not None,
                "channel": idx,
                "state": (1 if fb_val else 0) if fb_val is not None else None,
                "raw": fb_val,
                "label": f"Digital Feedback {idx}",
            }

        if op == "SMA":
            val = self._nsp_read_analog(conn, idx)
            decoded: Any = val
            unit = "raw"
            label = f"Analog Channel {idx}"
            mtype = str(getattr(conn, "_cached_nsp_mtype", "") or getattr(conn, "_cached_ef", "") or "")
            prof = get_nivona_family_profile(mtype) if mtype else None
            a_meta = (((prof or {}).get("io") or {}).get("analog") or {}).get(str(idx))
            if val is not None:
                if a_meta:
                    fac = float(a_meta.get("factor", 1.0) or 1.0)
                    decoded = round(val * fac, 2 if fac < 0.1 else 1) if fac != 1.0 else val
                    unit = a_meta.get("unit", "raw") or "raw"
                    label = a_meta.get("name", label)
                elif idx == 1:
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
        mtype = str(getattr(conn, "_cached_nsp_mtype", "") or getattr(conn, "_cached_ef", "") or "")
        prof = get_nivona_family_profile(mtype) if mtype else None
        d_meta = (((prof or {}).get("io") or {}).get("digital") or {}).get(str(idx))
        d_val = self._nsp_read_digital(conn, idx)
        return {
            "cmd": f"SMI {idx}",
            "ok": d_val is not None,
            "channel": idx,
            "state": (1 if d_val else 0) if d_val is not None else None,
            "raw": d_val,
            "label": (d_meta.get("name") if d_meta else None) or digital_labels.get(idx, f"Digital Channel {idx}"),
        }
