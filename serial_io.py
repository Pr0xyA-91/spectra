#!/usr/bin/env python3
"""
Serial Communication Layer for Jura Coffee Machines
Supports:
- Auto-detection of USB-serial diagnostic adapters (/dev/ttyUSB*, /dev/ttyACM*)
- Native POSIX termios serial driver (zero external pip/pacman dependencies)
- Seamless fallback to pyserial if installed
- Direct plain-ASCII interrogation with optical loopback echo handling (Jura USB Scanner N 010)
- Built-in Mock / Demo device transceiver for offline testing
- Non-blocking select-based reads with accurate timeout management
- Precise inter-frame buffer draining and microcontroller settling delays
"""

import os
import re
import sys
import glob
import time
import random
import select
import struct
from typing import Dict, List, Optional

try:
    import termios
    import fcntl
    HAS_TERMIOS = True
except ImportError:
    HAS_TERMIOS = False

try:
    import serial
    import serial.tools.list_ports
    HAS_PYSERIAL = True
except ImportError:
    HAS_PYSERIAL = False

# Native Rust Core Acceleration Bridge (spectra_py)
try:
    import spectra_py as _rust_core
    HAS_RUST_CORE = True
except ImportError:
    _rust_core = None
    HAS_RUST_CORE = False

from jura_protocol import MockJuraMachine


class SerialPortLockedError(IOError):
    """Raised when a serial port is already locked exclusively by another SPECTRA process."""


# Upper bound for a single pyserial write (seconds). Jura traffic writes at most a few
# hundred bytes per call at 9600 baud (< 0.3 s), so this only trips on stalled ports.
SERIAL_WRITE_TIMEOUT = 2.0

# Windows port descriptions that are never a coffee-machine adapter and whose writes can
# block indefinitely; listed after real USB adapters so UIs don't auto-select them first.
_UNLIKELY_PORT_MARKERS = (
    "BLUETOOTH",
    "ACTIVE MANAGEMENT TECHNOLOGY",
    " SOL ",
    "(SOL",
    "MODEM",
)


# Known commercial/service appliance USB VID:PID adapters (Franke / OEM Serial)
KNOWN_APPLIANCE_USB_VID_PIDS: Dict[tuple, str] = {
    (0x0483, 0xA115): "Franke FCS4040 Serial Adapter",
    (0x152A, 0x85A0): "EF651 USBIO Service Interface",
    (0x1FC9, 0x000C): "EF651 LPC DFU Interface",
}


def identify_known_usb_adapter(vid: Optional[int], pid: Optional[int]) -> Optional[str]:
    """Return a human-readable adapter label if (vid, pid) matches a known appliance service interface."""
    if vid is None or pid is None:
        return None
    try:
        return KNOWN_APPLIANCE_USB_VID_PIDS.get((int(vid) & 0xFFFF, int(pid) & 0xFFFF))
    except (TypeError, ValueError):
        return None


def _linux_tty_vid_pid(port_path: str) -> tuple:
    """Best-effort read of (vid, pid) integers from Linux sysfs for /dev/ttyUSB* or /dev/ttyACM*."""
    if not port_path.startswith("/dev/tty"):
        return (None, None)
    dev_name = os.path.basename(port_path)
    if not re.fullmatch(r"tty(?:USB|ACM)\d+", dev_name):
        return (None, None)
    base = f"/sys/class/tty/{dev_name}/device"
    for rel in ("../..", "..", "../../.."):
        cand = os.path.realpath(os.path.join(base, rel))
        vid_p = os.path.join(cand, "idVendor")
        pid_p = os.path.join(cand, "idProduct")
        if os.path.isfile(vid_p) and os.path.isfile(pid_p):
            try:
                vid = int(open(vid_p, "r", encoding="ascii").read().strip(), 16)
                pid = int(open(pid_p, "r", encoding="ascii").read().strip(), 16)
                return (vid, pid)
            except Exception:
                return (None, None)
    return (None, None)


def _tune_ftdi_low_latency(port_path: str) -> bool:
    """
    Best-effort FTDI low-latency tuning on Linux (sysfs latency_timer -> 0/1 ms instead of default 16 ms).
    Silently returns False on non-FTDI ports, non-Linux hosts, or insufficient permissions.
    """
    if os.name != "posix" or not isinstance(port_path, str):
        return False
    dev_name = os.path.basename(port_path)
    if not re.fullmatch(r"ttyUSB\d+", dev_name):
        return False
    sysfs_path = f"/sys/bus/usb-serial/devices/{dev_name}/latency_timer"
    if not os.path.isfile(sysfs_path):
        return False
    for target in ("0", "1"):
        try:
            with open(sysfs_path, "w", encoding="ascii") as fh:
                fh.write(target)
            return True
        except OSError:
            continue
    return False


def _windows_port_rank(label: str) -> int:
    """0 = likely USB adapter, 1 = other, 2 = known unlikely (Bluetooth, AMT SOL, modem)."""
    up = f" {label.upper()} "
    if any(m in up for m in _UNLIKELY_PORT_MARKERS):
        return 2
    if any(
        m in up
        for m in (
            "USB",
            "FTDI",
            "CH340",
            "CH341",
            "CP210",
            "PL2303",
            "UART",
            "FRANKE",
            "FCS4040",
            "EF651",
            "NIVONA",
        )
    ):
        return 0
    return 1


def list_serial_ports() -> List[str]:
    """Discover available physical and virtual serial ports on Linux and Windows."""
    ports = []

    # Windows COM ports
    if sys.platform.startswith("win"):
        if HAS_PYSERIAL:
            try:
                for p in serial.tools.list_ports.comports():
                    known_lbl = identify_known_usb_adapter(getattr(p, "vid", None), getattr(p, "pid", None))
                    raw_desc = p.description if (p.description and p.description != "n/a") else ""
                    if known_lbl and raw_desc and known_lbl.lower() not in raw_desc.lower():
                        desc = f" ({known_lbl} — {raw_desc})"
                    elif known_lbl:
                        desc = f" ({known_lbl})"
                    elif raw_desc:
                        desc = f" ({raw_desc})"
                    else:
                        desc = ""
                    ports.append(f"{p.device}{desc}")
            except Exception:
                pass
        if not ports:
            # Fallback scan via Windows Registry HKLM\HARDWARE\DEVICEMAP\SERIALCOMM
            try:
                import winreg
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                    i = 0
                    while True:
                        try:
                            _, port_val, _ = winreg.EnumValue(key, i)
                            if port_val and str(port_val) not in ports:
                                ports.append(str(port_val))
                            i += 1
                        except OSError:
                            break
                ports.sort()
            except Exception:
                pass
        if HAS_RUST_CORE and _rust_core is not None:
            try:
                existing_bases = {p.split()[0].upper() for p in ports}
                for r_port in _rust_core.list_serial_ports():
                    base = r_port.split()[0].upper()
                    if base.startswith("COM") and base not in existing_bases:
                        ports.append(r_port)
                        existing_bases.add(base)
            except Exception:
                pass
    else:
        # Linux / POSIX ports
        # High priority: USB adapters commonly used for Jura diagnostics (FTDI, CH340, CP210x)
        # Never enumerate /dev/pts/* (active user terminal PTYs) or phantom motherboard /dev/ttyS*
        for pattern in ["/dev/ttyUSB*", "/dev/ttyACM*"]:
            ports.extend(sorted(glob.glob(pattern)))

        # Query native Rust hardware discovery if active (strictly USB/ACM adapters)
        if HAS_RUST_CORE and _rust_core is not None:
            try:
                for r_port in _rust_core.list_serial_ports():
                    if r_port not in ports and (r_port.startswith("/dev/ttyUSB") or r_port.startswith("/dev/ttyACM")):
                        ports.append(r_port)
            except Exception:
                pass

        # Prioritize known appliance VID/PID adapters first on Linux while keeping bare /dev/tty* paths
        ports.sort(key=lambda p: 0 if identify_known_usb_adapter(*_linux_tty_vid_pid(p)) else 1)

    if sys.platform.startswith("win"):
        # Stable sort: USB adapters first, Bluetooth / AMT SOL / modems last.
        ports.sort(key=_windows_port_rank)

    # Always provide Demo / Simulation option
    ports.append("DEMO / SIMULATION (Jura Impressa XJ5)")
    ports.append("DEMO / SIMULATION (Jura Z6)")
    ports.append("DEMO / SIMULATION (Jura S8)")
    ports.append("DEMO / SIMULATION (Jura S8 Smart Connect)")
    ports.append("DEMO / SIMULATION (Jura WE8)")
    ports.append("DEMO / SIMULATION (Jura E8)")
    ports.append("DEMO / SIMULATION (Jura ENA 7)")
    ports.append("DEMO / SIMULATION (Jura Z10)")
    ports.append("DEMO / SIMULATION (Nivona NICR768)")
    ports.append("DEMO / SIMULATION (Lamanti-KL X680C)")
    ports.append("DEMO / SIMULATION (Lamanti-JN JL300)")
    return ports


_COM_PORT_PREFIX_RE = re.compile(r"^((?:\\\\\.\\)?COM\d{1,3})(?=\s|$)", re.IGNORECASE)
_BLE_PORT_PREFIX_RE = re.compile(r"^(ble://[^\s(]+)", re.IGNORECASE)


def normalize_port_name(port_name: str) -> str:
    """Normalize a port label by stripping descriptive suffixes from Windows COM or ble:// ports."""
    if not isinstance(port_name, str):
        return ""
    stripped = port_name.strip()
    m_ble = _BLE_PORT_PREFIX_RE.match(stripped)
    if m_ble:
        return m_ble.group(1)
    m = _COM_PORT_PREFIX_RE.match(stripped)
    if m:
        return m.group(1)
    return stripped


SAFE_READ_PREFIXES = (
    "TY:", "IC:", "HZ:", "CS:", "AS:", "RT:", "RE:", "TL:",
    "TY$:", "TL$:", "CS$:", "IC$:", "HZ$:", "AS$:", "ST$:",
    "TP$:", "T1$:", "T2$:", "T3$:", "RE$:", "RT$:",
    "@T0", "@T1", "@T2:", "@T3", "@TR:", "@TG:", "@TF:", "@TM:",
)

FORBIDDEN_COMMAND_PREFIXES = (
    "WE:", "WT:", "DA:", "FA:", "AN:", "@TW:",
)

_EXACT_SAFE_READ_COMMANDS = frozenset({
    "TY:", "IC:", "HZ:", "CS:", "AS:", "TL:",
    "TY$:", "TL$:", "CS$:", "IC$:", "HZ$:", "AS$:", "ST$:",
    "T1$:", "T2$:", "T3$:",
    "@T0", "@T1", "@T3", "@TF:", "@TM:",
})

_SAFE_READ_PATTERNS = (
    re.compile(r"^(?:RT|RT\$):(?:[0-9A-F]{2}|[0-9A-F]{4})?$"),
    re.compile(r"^(?:RE|RE\$):(?:[0-9A-F]{2}|[0-9A-F]{4})$"),
    re.compile(r"^TP\$:[1-4]?$"),
    re.compile(r"^@T2:[0-9A-F]{2,16}$"),
    re.compile(r"^@TR:[0-9A-F]{2}(?:,[0-9A-F]{2}){0,2}$"),
    re.compile(r"^@TG:[0-9A-F]{2,4}$"),
)


def validate_readonly_command(cmd: str) -> str:
    """
    Strictly validate that a hardware command is a single-line, printable ASCII
    read-only diagnostic query matching the anchored read-only grammar.
    Raises PermissionError on any violation.
    """
    if not isinstance(cmd, str):
        raise PermissionError("SAFETY VIOLATION: Command must be a string.")

    # Strip at most one trailing CRLF / CR / LF (for internal callers), then trim outer spaces
    stripped = cmd
    if stripped.endswith("\r\n"):
        stripped = stripped[:-2]
    elif stripped.endswith("\r") or stripped.endswith("\n"):
        stripped = stripped[:-1]
    stripped = stripped.strip(" ")

    if not stripped:
        raise PermissionError("SAFETY VIOLATION: Empty command is not permitted.")
    if len(stripped) > 64:
        raise PermissionError(f"SAFETY VIOLATION: Command exceeds 64-byte limit ({len(stripped)} bytes).")

    for ch in stripped:
        code = ord(ch)
        if code < 0x20 or code >= 0x7F:
            raise PermissionError(
                f"SAFETY VIOLATION: Non-printable or control byte (0x{code:02X}) forbidden in hardware command."
            )

    if "&" in stripped or ";" in stripped:
        raise PermissionError(
            "SAFETY VIOLATION: Multi-command delimiter ('&' or ';') is strictly forbidden in hardware command."
        )

    upper = stripped.upper()
    # Reject explicit destructive/mutating prefixes (including bare 'FA' or 'AN')
    if upper in ("FA", "AN") or any(upper.startswith(p) for p in FORBIDDEN_COMMAND_PREFIXES):
        raise PermissionError(f"SAFETY VIOLATION: Destructive/mutating command '{stripped}' is strictly forbidden.")

    if upper not in _EXACT_SAFE_READ_COMMANDS and not any(pat.match(upper) for pat in _SAFE_READ_PATTERNS):
        raise PermissionError(
            f"SAFETY VIOLATION: Command '{stripped}' is not in the strict read-only allowlist."
        )

    return stripped


LAB_WRITE_CONFIRM_TOKEN = "SPECTRA_LAB_WRITE"

_LAB_WRITE_PATTERNS = (
    re.compile(r"^WE:[0-9A-F]{4},[0-9A-F]{4}$"),
    re.compile(r"^AN:(?:0B|20|21)$"),
    re.compile(r"^FA:(?:01|08)$"),
)


def validate_lab_command(cmd: str) -> str:
    """
    Validate an explicit bench/lab mutating command (`WE:<4HEX>,<4HEX>`,
    `AN:0B`, `AN:20`, `AN:21`, `FA:01`, `FA:08`).
    Still forbids bare `AN:` standby power-off, `DA:`, `WT:`, and CRLF injection.
    """
    if not isinstance(cmd, str):
        raise PermissionError("SAFETY VIOLATION: Lab command must be a string.")

    stripped = cmd
    if stripped.endswith("\r\n"):
        stripped = stripped[:-2]
    elif stripped.endswith("\r") or stripped.endswith("\n"):
        stripped = stripped[:-1]
    stripped = stripped.strip(" ")

    if not stripped or len(stripped) > 64:
        raise PermissionError("SAFETY VIOLATION: Lab command length out of bounds (1..64).")

    for ch in stripped:
        code = ord(ch)
        if code < 0x20 or code >= 0x7F:
            raise PermissionError(
                f"SAFETY VIOLATION: Non-printable or control byte (0x{code:02X}) forbidden in lab command."
            )

    upper = stripped.upper()
    if not any(pat.match(upper) for pat in _LAB_WRITE_PATTERNS):
        raise PermissionError(
            f"SAFETY VIOLATION: Lab command '{stripped}' is not in the approved bench write allowlist."
        )
    return upper


# Wire pacing: Jura UARTs expect the 4 carrier bytes of one character back-to-back,
# with a gap *between characters* (not between every wire byte).
WIRE_GROUP_SIZE = 4
WIRE_GROUP_DELAY = 0.008
# First TY: probe needs headroom: 20 wire bytes + pacing + reply of ~80 wire bytes.
WIRE_FIRST_PROBE_TIMEOUT = 1.5


def _wire_carrier_from_env() -> Optional[int]:
    """Optional override, e.g. SPECTRA_JURA_CARRIER=0x5B. Empty/'auto' = negotiate."""
    raw = os.environ.get("SPECTRA_JURA_CARRIER", "").strip().lower()
    if not raw or raw == "auto":
        return None
    try:
        import jura_protocol as jp
        return jp.normalize_wire_carrier(int(raw, 0))
    except (ValueError, ImportError):
        return None


class MockNivonaSerialMachine:
    """
    Offline simulator for the Nivona serial binary RJ12 protocol
    (Nivona CafeRomatica NICR 768 / Type EF573).
    """

    NSP_START = 0x53  # 'S'
    NSP_END = 0x45    # 'E'
    NSP_NACK = 0x4E   # 'N'

    def __init__(self) -> None:
        self._rx_buf: bytearray = bytearray()
        rand4 = "".join(random.choices("ABCDEFGHJKLMNPQRSTUVWXYZ", k=4))
        # 20-char simulated EF serial starting with '768' so NIVONA_MODEL_CATALOG resolves 0768
        self.serial_number: str = f"768{rand4}SIM-RANDOM---"
        self.program_version: bytes = b"0573D022D12"      # 11B raw ASCII
        self.ident_payload: bytes = b"768--SIM-RANDOM-"    # 16B payload -> 20B SF frame
        self.pcb_serial: bytes = b"SIM-PCB-RANDOM-"         # 15B payload -> 20B SEQ frame
        self.analog_channels: Dict[int, int] = {
            1: 925,     # 92.5 °C Coffee Thermoblock NTC (0.1 °C/LSB)
            10: 5000,   # 5000 mV Logic 5V Rail
            11: 24150,  # 24150 mV Actuator 24V Bus
            12: 230,    # 230 V Mains AC
        }
        self.digital_ok_channels = frozenset({3, 7, 9, 11})
        self.digital_feedback_channels = frozenset({1, 3})
        self.ascii_strings: Dict[int, str] = {
            0: "READY",
            1: "NICR768-SIM",
        }
        self.identification_numbers: Dict[int, bytes] = {
            0: b"SIM-GUID-0000-EF573".ljust(32, b"\x00"),
            1: b"SIM-MOD-MAINBOARD-01".ljust(32, b"\x00"),
        }
        self.production_flags: tuple = (0x01, 0x00)
        self.blocks: Dict[int, bytes] = self._build_initial_blocks()

    @classmethod
    def _build_frame(cls, cmd: int, subcmd: int = 0, data: bytes = b"", has_checksum: bool = True) -> bytes:
        body = bytearray([cmd & 0xFF])
        if subcmd:
            body.append(subcmd & 0xFF)
        if data:
            body.extend(data)
        if has_checksum:
            chk = (~sum(body)) & 0xFF
            return bytes([cls.NSP_START]) + bytes(body) + bytes([chk, cls.NSP_END])
        return bytes([cls.NSP_START]) + bytes(body) + bytes([cls.NSP_END])

    @classmethod
    def _verify_checksum(cls, frame: bytes) -> bool:
        if len(frame) < 4 or frame[0] != cls.NSP_START or frame[-1] != cls.NSP_END:
            return False
        return ((~sum(frame[1:-2])) & 0xFF) == frame[-2]

    @staticmethod
    def _build_initial_blocks() -> Dict[int, bytes]:
        blocks: Dict[int, bytes] = {blk: bytes(256) for blk in range(16)}
        block1 = bytearray(256)
        # Grinding time corrections (%) & water hardness (0x0164..0x0167)
        block1[0x64] = 100
        block1[0x65] = 90
        block1[0x66] = 95
        block1[0x67] = 2
        # 11 beverage counters (uint32 LE, 0x016C..0x0194)
        struct.pack_into("<I", block1, 0x6C, 1420)  # espresso
        struct.pack_into("<I", block1, 0x70, 615)   # coffee (white coffee)
        struct.pack_into("<I", block1, 0x74, 210)   # coffee_lungo
        struct.pack_into("<I", block1, 0x78, 45)    # americano
        struct.pack_into("<I", block1, 0x7C, 380)   # cappuccino
        struct.pack_into("<I", block1, 0x80, 195)   # latte_macchiato
        struct.pack_into("<I", block1, 0x84, 64)    # warm_milk
        struct.pack_into("<I", block1, 0x88, 92)    # hot_water
        struct.pack_into("<I", block1, 0x8C, 18)    # my_coffee
        struct.pack_into("<I", block1, 0x90, 110)   # steam
        struct.pack_into("<I", block1, 0x94, 12)    # ground_coffee
        # Intakes totals (0x0198..0x01A0): 3135 + 2*7 + 12 = 3161
        struct.pack_into("<I", block1, 0x98, 3135)
        struct.pack_into("<I", block1, 0x9C, 7)
        struct.pack_into("<I", block1, 0xA0, 3161)
        # Maintenance counters (uint32 LE, 0x01A4..0x01C0)
        struct.pack_into("<I", block1, 0xA4, 14)    # times_cleaned
        struct.pack_into("<I", block1, 0xA8, 8)     # frother_cleanings
        struct.pack_into("<I", block1, 0xAC, 4280)  # times_flushed
        struct.pack_into("<I", block1, 0xB0, 412)   # frother_rinses
        struct.pack_into("<I", block1, 0xB4, 6)     # filter_rinses
        struct.pack_into("<I", block1, 0xB8, 6)     # filter_replacements
        struct.pack_into("<I", block1, 0xBC, 9)     # times_decalcified
        struct.pack_into("<I", block1, 0xC0, 37)    # app_deliveries
        # Fault counters (uint8, 0x01C4..0x01C8)
        block1[0xC4] = 0  # no_heat
        block1[0xC5] = 1  # ntc
        block1[0xC6] = 2  # brew_unit
        block1[0xC7] = 0  # motor_valve
        block1[0xC8] = 0  # system
        # Active decalc / cleaning / filter counters (0x01CC..0x01E8)
        struct.pack_into("<I", block1, 0xCC, 18500)
        struct.pack_into("<I", block1, 0xD0, 0)
        struct.pack_into("<H", block1, 0xD6, 24)
        struct.pack_into("<H", block1, 0xDC, 11)
        struct.pack_into("<I", block1, 0xE4, 1250)
        blocks[1] = bytes(block1)
        return blocks

    def reset_rx(self) -> None:
        self._rx_buf.clear()

    def _dispatch_frame(self, frame: bytes) -> bytes:
        if frame == b"SVE":
            return self.program_version
        if frame == b"SRE":
            # Legacy ReadEepromBlockTelegramOld: 'S' 'R' <256B block0> <0x00> 'E' (260B, no checksum)
            return bytes([self.NSP_START, ord("R")]) + self.blocks[0] + bytes([0x00, self.NSP_END])
        cmd = frame[1]
        if cmd == ord("F") and len(frame) == 4:
            return self._build_frame(ord("F"), data=self.ident_payload)
        if cmd == ord("R") and len(frame) == 10:
            # SetBaudrateTelegram: 'S' 'R' <u32 BE baud> <u16 BE opt> <chk> 'E' -> 4B ACK
            baud = struct.unpack_from(">I", frame, 2)[0]
            if baud in (9600, 38400, 460800):
                return self._build_frame(0x41)  # 'A' ACK
            return self._build_frame(self.NSP_NACK)
        if cmd == ord("E") and len(frame) >= 5:
            sub = frame[2]
            if sub == ord("L") and len(frame) == 5:
                return self._build_frame(ord("E"), ord("L"), data=self.serial_number.encode("ascii"))
            if sub == ord("Q") and len(frame) == 5:
                return self._build_frame(ord("E"), ord("Q"), data=self.pcb_serial)
            if sub == ord("G") and len(frame) == 5:
                return self._build_frame(ord("E"), ord("G"), data=bytes(self.production_flags))
            if sub == ord("A") and len(frame) == 7:
                id_type = struct.unpack_from(">H", frame, 3)[0]
                payload = self.identification_numbers.get(id_type, f"SIM-ID-{id_type:04X}".encode("ascii").ljust(32, b"\x00"))
                return self._build_frame(ord("E"), ord("A"), data=frame[3:5] + payload[:32].ljust(32, b"\x00"))
            if sub == ord("R") and len(frame) == 6:
                blk = frame[3]
                if blk in self.blocks:
                    return self._build_frame(ord("E"), ord("R"), data=bytes([blk]) + self.blocks[blk])
                return self._build_frame(self.NSP_NACK)
        if cmd == ord("M") and len(frame) == 6:
            sub = frame[2]
            ch = frame[3]
            if sub == ord("A"):
                val = self.analog_channels.get(ch, 0)
                return self._build_frame(ord("M"), ord("A"), data=bytes([ch, (val >> 8) & 0xFF, val & 0xFF]))
            if sub == ord("I"):
                state = 1 if ch in self.digital_ok_channels else 0
                return self._build_frame(ord("M"), ord("I"), data=bytes([ch, state]))
            if sub == ord("F"):
                state = 1 if ch in self.digital_feedback_channels else 0
                return self._build_frame(ord("M"), ord("F"), data=bytes([ch, state]))
            if sub == ord("S"):
                txt = self.ascii_strings.get(ch, f"CH{ch}-OK").encode("ascii", errors="ignore")[:32].ljust(32, b"\x00")
                return self._build_frame(ord("M"), ord("S"), data=bytes([ch]) + txt)
        return self._build_frame(self.NSP_NACK)

    def process_bytes(self, data: bytes) -> bytes:
        """Feed TX wire bytes and return Nivona serial response bytes."""
        if not data:
            return b""
        if len(self._rx_buf) > 4096:
            self._rx_buf = self._rx_buf[-512:]
        self._rx_buf.extend(data)

        out = bytearray()
        while self._rx_buf:
            if self._rx_buf[0] != self.NSP_START:
                try:
                    start_idx = self._rx_buf.index(self.NSP_START)
                    del self._rx_buf[:start_idx]
                except ValueError:
                    self._rx_buf.clear()
                    break

            if len(self._rx_buf) < 3:
                break

            if bytes(self._rx_buf[:3]) in (b"SVE", b"SRE"):
                cmd3 = bytes(self._rx_buf[:3])
                del self._rx_buf[:3]
                out.extend(self._dispatch_frame(cmd3))
                continue

            cmd = self._rx_buf[1]
            expected_len: Optional[int] = None
            if cmd == ord("F"):
                expected_len = 4
            elif cmd == ord("R"):
                expected_len = 10
            elif cmd == ord("E") and self._rx_buf[2] in (ord("L"), ord("Q"), ord("G")):
                expected_len = 5
            elif cmd == ord("E") and self._rx_buf[2] == ord("R"):
                expected_len = 6
            elif cmd == ord("E") and self._rx_buf[2] == ord("A"):
                expected_len = 7
            elif cmd == ord("M") and self._rx_buf[2] in (ord("A"), ord("I"), ord("F"), ord("S")):
                expected_len = 6

            if expected_len is not None:
                if len(self._rx_buf) < expected_len:
                    break
                cand = bytes(self._rx_buf[:expected_len])
                if cand[-1] == self.NSP_END and self._verify_checksum(cand):
                    del self._rx_buf[:expected_len]
                    out.extend(self._dispatch_frame(cand))
                    continue
                del self._rx_buf[:1]
                continue

            # Unknown frame: scan for valid checksummed 'S...<chk>E'
            matched = False
            for end_idx in range(3, min(len(self._rx_buf), 32)):
                if self._rx_buf[end_idx] == self.NSP_END:
                    cand = bytes(self._rx_buf[:end_idx + 1])
                    if self._verify_checksum(cand):
                        del self._rx_buf[:end_idx + 1]
                        out.extend(self._dispatch_frame(cand))
                        matched = True
                        break
            if matched:
                continue
            if len(self._rx_buf) >= 32:
                del self._rx_buf[:1]
                continue
            break

        return bytes(out)


class JuraSerialConnection:
    """Universal serial transceiver interface for Jura diagnostics."""

    def __init__(self, port_name: str, baudrate: int = 9600, timeout: float = 1.5):
        raw_port = port_name if isinstance(port_name, str) else str(port_name or "")
        # Extract pure COM port if description is appended, e.g. "COM3 (USB-Serial)"
        clean_port = normalize_port_name(raw_port)
        self.port_name = clean_port
        self.raw_port_label = raw_port
        self.baudrate = baudrate
        self.timeout = timeout
        self._applied_timeout: Optional[float] = timeout
        self.is_demo = "DEMO" in raw_port.upper() or raw_port.lower() in ("mock", "demo")
        self.mock_machine: Optional[MockJuraMachine] = None
        self._nivona_mock: Optional[MockNivonaSerialMachine] = None
        self._nivona_rx_buf: bytearray = bytearray()
        self._ble_conn: Optional[object] = None
        self.is_jura_ble: bool = clean_port.lower().startswith("ble://jura:") or (
            self.is_demo and "BLE" in raw_port.upper() and "JURA" in raw_port.upper()
        )
        self.is_ble: bool = self.is_jura_ble or clean_port.lower().startswith("ble://") or (
            self.is_demo and "BLE" in raw_port.upper() and any(k in raw_port.upper() for k in ("NIVONA", "NICR", "NIVO"))
        )
        self._mock_eeprom: Dict[int, int] = {}
        self.fd: Optional[int] = None
        self.py_serial = None
        self.is_open = False
        self.bus_pirate = None
        self.bus_pirate_info = None
        self.adapter_type: str = "Direct Serial"
        self.wire_mode: Optional[str] = None
        self.encrypted_wire_mode: Optional[str] = None
        # 4:1 wire carrier base byte (0xDB / 0x5B). None = auto-negotiate on first probe.
        self.wire_carrier: Optional[int] = _wire_carrier_from_env()
        self._is_smart_connect: bool = "SMART CONNECT" in (port_name or "").upper()
        self.vendor: str = "jura"
        self._last_rx_ts: Optional[float] = None

        if self.is_demo:
            p_up = port_name.upper()
            if self.is_jura_ble:
                self.demo_vendor = "jura"
            elif self.is_ble or any(k in p_up for k in ("NIVONA", "NICR", "NIVO")):
                self.demo_vendor = "nivona"
            elif any(k in p_up for k in ("LAMANTI-KL", "X680", "KALERM", "E30", "E60", "K95")):
                self.demo_vendor = "lamanti-kl"
            elif any(k in p_up for k in ("LAMANTI-JN", "JL300", "JL500", "JETINNO", "JLTT")):
                self.demo_vendor = "lamanti-jn"
            else:
                self.demo_vendor = "jura"
            self.vendor = self.demo_vendor

            if self.demo_vendor == "nivona":
                if self.is_ble:
                    from drivers.nivona.ble_transport import MockNivonaBleConnection
                    self._ble_conn = MockNivonaBleConnection(address="DEMO")
                    self.adapter_type = "Bluetooth Low Energy (BLE Demo)"
                    self.wire_mode = "nivona_ble"
                else:
                    self._nivona_mock = MockNivonaSerialMachine()
                    self._nivona_rx_buf = bytearray()
                self.mock_machine = None
            elif self.is_jura_ble:
                from drivers.jura.ble_transport import MockJuraBleConnection
                self._ble_conn = MockJuraBleConnection(address="DEMO")
                self.adapter_type = "Jura Smart Connect (BLE Demo)"
                self.wire_mode = "jura_ble"
                self.mock_machine = None
            else:
                if "XJ5" in p_up:
                    self.mock_machine = MockJuraMachine(model_ef="EF518M V02.20", model_name="IMPRESSA XJ5")
                elif "Z6" in p_up:
                    self.mock_machine = MockJuraMachine(model_ef="EF540M V01.22", model_name="Z6")
                elif "Z10" in p_up:
                    self.mock_machine = MockJuraMachine(model_ef="EF545 V01.20", model_name="Z10")
                elif "WE8" in p_up:
                    self.mock_machine = MockJuraMachine(model_ef="EF533M V02.09", model_name="WE8")
                elif "E8" in p_up:
                    self.mock_machine = MockJuraMachine(model_ef="EF1092 V01.05", model_name="E8")
                elif "D4" in port_name.upper():
                    self.mock_machine = MockJuraMachine(model_ef="EF529M V01.02", model_name="D4")
                elif "A1" in p_up:
                    self.mock_machine = MockJuraMachine(model_ef="EF509M V01.26", model_name="A1")
                elif "ENA 7" in p_up or "ENA7" in p_up or "13500" in p_up:
                    self.mock_machine = MockJuraMachine(model_ef="EF634 V01.31", model_name="ENA 7")
                else:
                    self.mock_machine = MockJuraMachine(model_ef="EF536M V02.01", model_name="S8")
                if self._is_smart_connect:
                    self.wire_mode = "smart_connect"
                self._init_mock_eeprom()
            self.is_open = True
        elif self.is_jura_ble:
            from drivers.jura.ble_transport import (
                MockJuraBleConnection,
                JuraBleConnection,
                parse_jura_ble_address,
            )
            addr = parse_jura_ble_address(clean_port) or ""
            self.vendor = "jura"
            if addr.lower() in ("demo", "mock"):
                self.is_demo = True
                self.demo_vendor = "jura"
                self._ble_conn = MockJuraBleConnection(address=addr.upper())
                self.adapter_type = "Jura Smart Connect (BLE Demo)"
            else:
                self.demo_vendor = "hardware"
                self._ble_conn = JuraBleConnection(address=addr, timeout=max(timeout, 10.0))
                self.adapter_type = "Jura Smart Connect (BLE)"
            self.wire_mode = "jura_ble"
            self.is_open = True
        elif self.is_ble:
            from drivers.nivona.ble_transport import (
                MockNivonaBleConnection,
                NivonaBleConnection,
                parse_ble_address,
            )
            addr = parse_ble_address(clean_port) or ""
            self.vendor = "nivona"
            if addr.lower() in ("demo", "mock"):
                self.is_demo = True
                self.demo_vendor = "nivona"
                self._ble_conn = MockNivonaBleConnection(address=addr.upper())
                self.adapter_type = "Bluetooth Low Energy (BLE Demo)"
            else:
                self.demo_vendor = "hardware"
                self._ble_conn = NivonaBleConnection(address=addr, timeout=max(timeout, 10.0))
                self.adapter_type = "Bluetooth Low Energy (BLE)"
            self.wire_mode = "nivona_ble"
            self.is_open = True
        else:
            self.demo_vendor = "hardware"
            self.vendor = "jura"
            self._open_hardware_port()

    def _init_mock_eeprom(self):
        """Initialize complete simulated EEPROM for offline demo & developer differential testing."""
        if "WE8" in self.port_name.upper():
            self._mock_eeprom = {i: 0x0000 for i in range(1024)}
            # Maintenance registers
            self._mock_eeprom[0x0007] = 2268  # Coffee system rinsing
            self._mock_eeprom[0x0008] = 74    # Cleaning
            self._mock_eeprom[0x0009] = 0     # Descaling
            self._mock_eeprom[0x0020] = 775   # Milk system rinsing
            self._mock_eeprom[0x0021] = 377   # Milk system cleaning
            self._mock_eeprom[0x0022] = 29    # Filter change
            # Article number 15420 (0x3C3C)
            self._mock_eeprom[0x007E] = 0x3C00
            self._mock_eeprom[0x007F] = 0x3C00
            # Cockpit percentages
            self._mock_eeprom[0x0162] = 0x0000  # Descaling 0%
            self._mock_eeprom[0x0163] = 0x1E1E  # Cleaning 30%
            self._mock_eeprom[0x01E1] = 0x000A  # Filter 10%
            # Beverage statistics
            self._mock_eeprom[0x017F] = 75    # Hot water for green tea
            self._mock_eeprom[0x0180] = 1450  # Espresso
            self._mock_eeprom[0x0181] = 137   # Ristretto
            self._mock_eeprom[0x0182] = 7233  # Coffee
            self._mock_eeprom[0x0183] = 117   # Flat white
            self._mock_eeprom[0x0184] = 390   # Cappuccino
            self._mock_eeprom[0x0185] = 50    # Latte macchiato
            self._mock_eeprom[0x0186] = 10    # Product with ground coffee
            self._mock_eeprom[0x0187] = 72    # Portion of milk
            self._mock_eeprom[0x0188] = 183   # Hot water
            self._mock_eeprom[0x0189] = 176   # 2 x Espresso
            self._mock_eeprom[0x018A] = 4     # 2 x Ristretto
            self._mock_eeprom[0x018B] = 20    # 2 x Coffee
            self._mock_eeprom[0x018C] = 5     # 2 x Special coffee
            self._mock_eeprom[0x018D] = 901   # Special coffee
            self._mock_eeprom[0x018E] = 31    # Macchiato
            self._mock_eeprom[0x018F] = 354   # Espresso doppio
            return

        if "A1" in self.port_name.upper():
            self._mock_eeprom = {i: 0x0000 for i in range(256)}
            self._mock_eeprom[0x0002] = 1954   # Single Coffee
            self._mock_eeprom[0x0004] = 2234   # Single Espresso
            self._mock_eeprom[0x0006] = 477    # Single Ristretto
            self._mock_eeprom[0x0007] = 4618   # Rinses
            self._mock_eeprom[0x0008] = 30     # Cleanings
            self._mock_eeprom[0x0009] = 7      # Descalings
            self._mock_eeprom[0x000A] = 10590  # Grinder operating seconds (2h 56m 30s)
            self._mock_eeprom[0x0010] = 8287   # Water dispensed (828.7 dl)
            self._mock_eeprom[0x0012] = 48     # Descaling agent (4.8 dl)
            self._mock_eeprom[0x0014] = 90     # Filter changes
            self._mock_eeprom[0x0015] = 5043   # Service counter (preparations since last service)
            self._mock_eeprom[0x0030] = 1002   # Appliance Number (0x03EA)
            self._mock_eeprom[0x0031] = 100    # Serial Word (0x0064)
            self._mock_eeprom[0x0032] = 14383  # Production Date: 15.01.2018 (0x382F)
            self._mock_eeprom[0x007E] = 0x3B00 # Article Number High byte (0x3B)
            self._mock_eeprom[0x007F] = 0x1D00 # Article Number Low byte (0x1D) -> 15133
            self._mock_eeprom[0x00C3] = 0x027C # Water Hardness (40 °dH)
            return

        if "D4" in self.port_name.upper():
            self._mock_eeprom = {i: 0x0000 for i in range(1024)}
            self._mock_eeprom[0x0007] = 15105  # Rinses
            self._mock_eeprom[0x0008] = 85     # Cleanings
            self._mock_eeprom[0x0009] = 30     # Descalings
            self._mock_eeprom[0x000A] = 28672  # Grinder operating seconds
            self._mock_eeprom[0x000E] = 1      # Filter changes
            self._mock_eeprom[0x0010] = 29074  # Water dispensed (dl)
            self._mock_eeprom[0x0011] = 14     # Water hardness (°dH)
            self._mock_eeprom[0x0012] = 143    # Descaling agent (dl)
            self._mock_eeprom[0x0015] = 11851  # Service counter
            self._mock_eeprom[0x0030] = 1003   # Appliance Number
            self._mock_eeprom[0x0031] = 1      # Serial Word
            self._mock_eeprom[0x0032] = 15407  # Production Date: 15.01.2020 (0x3C2F)
            self._mock_eeprom[0x0041] = 230    # BU Mill Target
            self._mock_eeprom[0x0047] = 1296   # BU Upper Limit
            self._mock_eeprom[0x0056] = 37     # BU Init count
            self._mock_eeprom[0x0330] = 2061   # Single Espresso
            self._mock_eeprom[0x0331] = 9755   # Single Coffee
            self._mock_eeprom[0x0332] = 2      # 2 Espressi
            self._mock_eeprom[0x0333] = 3      # 2 Coffee
            self._mock_eeprom[0x0334] = 7      # Hot water
            return

        if "ENA 7" in self.port_name.upper() or "ENA7" in self.port_name.upper() or "13500" in self.port_name.upper():
            self._mock_eeprom = {i: 0x0000 for i in range(512)}
            self._mock_eeprom[0x0000] = 603     # 1 Espresso
            self._mock_eeprom[0x0001] = 0       # 2 Espressi
            self._mock_eeprom[0x0002] = 10720   # 1 Coffee
            self._mock_eeprom[0x0003] = 7       # 2 Coffees
            self._mock_eeprom[0x0004] = 2167    # 1 Aroma-Boost
            self._mock_eeprom[0x0005] = 532     # Steam / Hot water valve cycles
            self._mock_eeprom[0x0006] = 236     # Ground coffee
            self._mock_eeprom[0x0007] = 10202   # Total Rinses
            self._mock_eeprom[0x0008] = 28      # Total Cleanings
            self._mock_eeprom[0x0009] = 3       # Total Descalings
            self._mock_eeprom[0x000A] = 30855   # Operating time of grinder (sec)
            self._mock_eeprom[0x000D] = 38      # Coffee water since last descaling (dl)
            self._mock_eeprom[0x000F] = 203     # Preps since last cleaning
            self._mock_eeprom[0x0010] = 25692   # Total coffee water incl. rinses (dl)
            self._mock_eeprom[0x0011] = 112     # Rinses since last cleaning
            self._mock_eeprom[0x0012] = 22      # Descaling agent used (dl)
            self._mock_eeprom[0x0015] = 1224    # Number of preparations since last intervention
            self._mock_eeprom[0x0016] = 56      # Preparations since cleaning alarm
            self._mock_eeprom[0x001B] = 3       # Milk / froth minutes
            self._mock_eeprom[0x001C] = 79      # Hot water minutes
            self._mock_eeprom[0x001E] = 4       # Hot water until previous descaling (min)
            self._mock_eeprom[0x001F] = 4244    # Coffee water until previous descaling (dl)
            self._mock_eeprom[0x0028] = 25      # History fault bitmask (0x0019)
            self._mock_eeprom[0x0030] = 1004    # Appliance number (0x03EC)
            self._mock_eeprom[0x0031] = 1       # Serial number / word
            self._mock_eeprom[0x0032] = 11311   # Date of production (15.1.2012, 0x2C2F)
            self._mock_eeprom[0x0036] = 3       # Amount through filter (dl)
            self._mock_eeprom[0x003D] = 20      # Water hardness (°dH)
            self._mock_eeprom[0x003E] = 300     # Auto off timeout (300 min = 5.0 h)
            self._mock_eeprom[0x0052] = 23      # Total filter changes
            self._mock_eeprom[0x0056] = 44      # BU initializations
            self._mock_eeprom[0x007E] = 0x3400  # Article Number High (0x34 -> 13500)
            self._mock_eeprom[0x007F] = 0xBC00  # Article Number Low (0xBC -> 13500)
            self._mock_eeprom[0x00C3] = 0x1464  # Water hardness 20 °dH (high byte 0x14)
            self._mock_eeprom[0x00D6] = 5522    # Total machine switch-on
            self._mock_eeprom[0x00DA] = 0x435A  # Country code 'CZ'
            self._mock_eeprom[0x00DB] = 11025   # SPDL Download Date (17.8.2011)
            self._mock_eeprom[0x00DC] = 10443   # SPDL Language Date (11.6.2010)
            return

        self._mock_eeprom = {i: 0x0000 for i in range(512)}
        # Block seeds with synthetic demo machine identity
        seeds = {
            0x0000: "000010A747450000025F15F500000E1900A600266DFB00000000000000000000",
            0x0010: "B0940000018700000001703A00000000000000000000000000000000000001FB",
            0x0020: "00520640000100040414780A1E04A0280B39000C0C0E1E020A0607082D64141E",
            0x0030: "03E80001302F2996000000000000000000001E6F046E5028180F001401040276",
            0x0040: "050C00E6010A02080222006A01D105107803400ADD78050F0A1200C81455145C"
        }
        for blk, hex_str in seeds.items():
            for i in range(16):
                w_hex = hex_str[i * 4: i * 4 + 4]
                self._mock_eeprom[blk + i] = int(w_hex, 16)

        # Pre-seed other known registers
        self._mock_eeprom[0x0045] = 0x0048
        self._mock_eeprom[0x0055] = 0x2801
        self._mock_eeprom[0x00C3] = 0x1E32
        self._mock_eeprom[0x00DA] = 0x435A
        self._mock_eeprom[0x00DB] = 0x2F4C
        self._mock_eeprom[0x00DC] = 0x2D8C
        self._mock_eeprom[0x00E9] = 0x0000
        self._mock_eeprom[0x00EA] = 0x0007
        self._mock_eeprom[0x0015] = 0x703A
        self._mock_eeprom[0x00B4] = 0x050A
        self._mock_eeprom[0x00B5] = 0x040A
        self._mock_eeprom[0x00B9] = 0x0050
        self._mock_eeprom[0x00BA] = 0x0078
        self._mock_eeprom[0x00BB] = 0x0096
        self._mock_eeprom[0x00A9] = 0x0102

    def set_mock_eeprom_word(self, addr: int, val: int):
        """Developer/testing utility to update a simulated EEPROM register."""
        if hasattr(self, "_mock_eeprom"):
            self._mock_eeprom[addr & 0x03FF] = val & 0xFFFF

    def get_mock_eeprom_word(self, addr: int) -> int:
        """Developer/testing utility to inspect a simulated EEPROM register."""
        if hasattr(self, "_mock_eeprom"):
            return self._mock_eeprom.get(addr & 0x03FF, 0)
        return 0

    def _open_hardware_port(self):
        is_windows = sys.platform.startswith("win") or self.port_name.upper().startswith(("COM", "\\\\.\\COM"))
        if not is_windows and not os.path.exists(self.port_name):
            raise FileNotFoundError(f"Serial port {self.port_name} does not exist.")

        # Prefer native POSIX termios on Linux
        if HAS_TERMIOS and not is_windows:
            try:
                self.fd = os.open(self.port_name, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
                # Exclusive file lock to prevent multiple processes interleaving wire bytes
                lock_deadline = time.time() + 1.5
                locked = False
                while time.time() < lock_deadline:
                    try:
                        fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        break
                    except (BlockingIOError, IOError):
                        time.sleep(0.05)
                if not locked:
                    raise SerialPortLockedError(f"Serial port {self.port_name} is locked by another SPECTRA process.")

                attrs = termios.tcgetattr(self.fd)
                # iflag: Raw input, ignore break condition
                attrs[0] = termios.IGNBRK
                # oflag: Raw output
                attrs[1] = 0
                # cflag: CS8 (8 data bits), CREAD (enable receiver), CLOCAL (ignore modem control)
                attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
                # lflag: Non-canonical, no echo, no signals
                attrs[3] = 0

                baud_constants = {
                    9600: termios.B9600,
                    19200: termios.B19200,
                    38400: termios.B38400,
                    57600: termios.B57600,
                    115200: termios.B115200,
                }
                for extra_baud in (230400, 460800):
                    b_const = getattr(termios, f"B{extra_baud}", None)
                    if b_const is not None:
                        baud_constants[extra_baud] = b_const
                baud = baud_constants.get(self.baudrate, termios.B9600)
                attrs[4] = baud
                attrs[5] = baud
                attrs[6][termios.VMIN] = 0
                attrs[6][termios.VTIME] = 0
                termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
                _tune_ftdi_low_latency(self.port_name)
                self.is_open = True
                self._try_attach_bus_pirate()
                return
            except SerialPortLockedError:
                if self.fd is not None:
                    try:
                        os.close(self.fd)
                    except OSError:
                        pass
                    self.fd = None
                raise
            except Exception as e:
                if self.fd is not None:
                    try:
                        os.close(self.fd)
                    except OSError:
                        pass
                    self.fd = None
                if not HAS_PYSERIAL:
                    raise IOError(f"Failed to configure serial port {self.port_name}: {e}")

        # Fallback to pyserial
        if HAS_PYSERIAL:
            try:
                serial_kwargs = {
                    "port": self.port_name,
                    "baudrate": self.baudrate,
                    "bytesize": serial.EIGHTBITS,
                    "parity": serial.PARITY_NONE,
                    "stopbits": serial.STOPBITS_ONE,
                    "timeout": self.timeout,
                    # Without a write timeout, pyserial on Windows waits forever for a
                    # write to complete. Ports with nothing behind them (e.g. "Standard
                    # Serial over Bluetooth link") never complete, which froze every
                    # request queued behind the web session lock.
                    "write_timeout": SERIAL_WRITE_TIMEOUT,
                }
                try:
                    import inspect
                    if "exclusive" in inspect.signature(serial.Serial.__init__).parameters:
                        serial_kwargs["exclusive"] = True
                except Exception:
                    pass
                self.py_serial = serial.Serial(**serial_kwargs)
                if os.name == "posix" and HAS_TERMIOS:
                    try:
                        py_fd = self.py_serial.fileno()
                    except Exception:
                        py_fd = None
                    if isinstance(py_fd, int) and py_fd >= 0:
                        try:
                            fcntl.flock(py_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except (BlockingIOError, IOError):
                            try:
                                self.py_serial.close()
                            except Exception:
                                pass
                            self.py_serial = None
                            raise SerialPortLockedError(
                                f"Serial port {self.port_name} is locked by another SPECTRA process."
                            )
                self._applied_timeout = self.timeout
                _tune_ftdi_low_latency(self.port_name)
                self.is_open = True
                self._try_attach_bus_pirate()
            except SerialPortLockedError:
                raise
            except Exception as e:
                raise IOError(f"Failed to open {self.port_name} via pyserial: {e}")

    def _set_raw_baudrate(self, baudrate: int) -> bool:
        """Configure the physical host serial port baudrate (termios or pyserial)."""
        if self.is_demo:
            return True
        if self.fd is not None and HAS_TERMIOS:
            baud_constants = {
                9600: termios.B9600,
                19200: termios.B19200,
                38400: termios.B38400,
                57600: termios.B57600,
                115200: termios.B115200,
            }
            for extra_baud in (230400, 460800):
                b_const = getattr(termios, f"B{extra_baud}", None)
                if b_const is not None:
                    baud_constants[extra_baud] = b_const
            baud = baud_constants.get(baudrate)
            if baud is None:
                return False
            try:
                attrs = termios.tcgetattr(self.fd)
                attrs[4] = baud
                attrs[5] = baud
                termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
                return True
            except Exception:
                return False
        if self.py_serial is not None:
            try:
                self.py_serial.baudrate = baudrate
                return True
            except Exception:
                return False
        return False

    def set_baudrate(self, baudrate: int) -> bool:
        """Set effective target UART baudrate (routes through Bus Pirate if active)."""
        target = int(baudrate)
        if self.is_demo:
            self.baudrate = target
            return True
        if getattr(self, "bus_pirate", None) is not None:
            try:
                self.bus_pirate.set_uart_baudrate(target)
                self.baudrate = target
                return True
            except Exception:
                return False
        if self._set_raw_baudrate(target):
            self.baudrate = target
            return True
        return False

    def _raw_write_direct(self, data: bytes) -> int:
        """Write directly to the underlying physical port, bypassing Bus Pirate wrapping."""
        if self.fd is not None and HAS_TERMIOS:
            written = os.write(self.fd, data)
            termios.tcdrain(self.fd)
            return written
        if self.py_serial is not None:
            written = self.py_serial.write(data)
            self.py_serial.flush()
            return written
        return 0

    def _raw_read_direct(self, max_bytes: int = 2048, timeout_sec: float = 0.2) -> bytes:
        """Read directly from the underlying physical port, bypassing Bus Pirate wrapping."""
        if self.fd is not None:
            rlist, _, _ = select.select([self.fd], [], [], timeout_sec)
            if rlist:
                return os.read(self.fd, max_bytes)
            return b""
        if self.py_serial is not None:
            cur_to = getattr(self, "_applied_timeout", None)
            if timeout_sec != cur_to:
                self.py_serial.timeout = timeout_sec
                self._applied_timeout = timeout_sec
            return self.py_serial.read(max_bytes)
        return b""

    def _raw_drain_direct(self) -> None:
        """Flush underlying physical port RX buffer, bypassing Bus Pirate wrapping."""
        if self.fd is not None and HAS_TERMIOS:
            while select.select([self.fd], [], [], 0.02)[0]:
                try:
                    if not os.read(self.fd, 1024):
                        break
                except Exception:
                    break
        elif self.py_serial is not None:
            try:
                self.py_serial.reset_input_buffer()
            except Exception:
                pass

    def _try_attach_bus_pirate(self) -> bool:
        """
        Safely detect a Bus Pirate v3.x on a newly opened physical port.
        If detected, keeps host USB at 115200 8N1 and activates Binary UART mode
        at self.baudrate with PSU OFF and 3.3V normal output (safe for self-powered
        Kalerm boards). If not a Bus Pirate, restores self.baudrate cleanly.
        """
        if self.is_demo or os.environ.get("SPECTRA_DISABLE_BUSPIRATE", "").strip() in ("1", "true", "yes"):
            return False
        try:
            from bus_pirate import BUS_PIRATE_HOST_BAUD, BusPirateController
        except Exception:
            return False

        orig_baud = self.baudrate
        try:
            if orig_baud != BUS_PIRATE_HOST_BAUD:
                self._set_raw_baudrate(BUS_PIRATE_HOST_BAUD)
            info = BusPirateController.probe(
                self._raw_write_direct,
                self._raw_read_direct,
                self._raw_drain_direct,
                timeout_sec=0.12,
            )
            if info is None:
                if orig_baud != BUS_PIRATE_HOST_BAUD:
                    self._set_raw_baudrate(orig_baud)
                self._raw_drain_direct()
                return False

            bp = BusPirateController(
                self._raw_write_direct,
                self._raw_read_direct,
                self._raw_drain_direct,
                info=info,
            )
            bp.enter_uart(
                baudrate=orig_baud,
                power=False,
                pullups=False,
                open_drain=False,
                start_rx_echo=True,
            )
            self.bus_pirate = bp
            self.bus_pirate_info = info
            fw_tag = f" ({info.firmware})" if info.firmware else ""
            self.adapter_type = f"{info.hardware}{fw_tag}"
            return True
        except Exception:
            try:
                if orig_baud != BUS_PIRATE_HOST_BAUD:
                    self._set_raw_baudrate(orig_baud)
                self._raw_drain_direct()
            except Exception:
                pass
            return False

    _INTER_CMD_TURNAROUND_S: float = 0.04

    def _wait_inter_cmd_turnaround(self, turnaround_s: Optional[float] = None) -> None:
        """Enforce minimum UART turnaround gap since the last received response.

        Instead of blindly sleeping after every RX (wasting 40 ms after the final
        command or while Python/HTTP work already consumed that window), record
        ``_last_rx_ts`` on RX and sleep only the remaining delta before the next TX.
        """
        if getattr(self, "is_demo", False):
            return
        last_ts = getattr(self, "_last_rx_ts", None)
        if last_ts is None:
            return
        self._last_rx_ts = None
        gap = self._INTER_CMD_TURNAROUND_S if turnaround_s is None else float(turnaround_s)
        remaining = gap - (time.monotonic() - last_ts)
        if remaining > 0.0:
            sleep_fn = getattr(self, "_sleep", time.sleep)
            sleep_fn(remaining)

    def write(self, data: bytes, inter_byte_delay: float = 0.0, group_size: int = 1) -> int:
        """Write raw bytes with optional pacing and flushing.

        With ``inter_byte_delay`` > 0, data is written in chunks of ``group_size``
        bytes and the delay is inserted *between chunks*. Jura 4:1 wire traffic
        uses group_size=4 so each encoded character goes out as one burst.
        """
        group_size = max(1, int(group_size or 1))
        if not self.is_open:
            raise IOError("Serial port is not open.")
        self._wait_inter_cmd_turnaround()

        if self.is_demo:
            if getattr(self, "demo_vendor", "jura") == "nivona" and self._nivona_mock is not None:
                reply = self._nivona_mock.process_bytes(data)
                if reply:
                    self._nivona_rx_buf.extend(reply)
                return len(data)
            if getattr(self, "demo_vendor", "jura") == "lamanti-kl":
                import struct
                from drivers.lamanti_kl.driver import calculate_modbus_crc
                if len(data) >= 8 and data[1] == 0x04:
                    reg_count = struct.unpack(">H", data[4:6])[0]
                    byte_count = reg_count * 2
                    payload = struct.pack(">HHHHH", 3, 93, 125, 150, 0x00FF)
                    if byte_count > len(payload):
                        payload += b"\x00" * (byte_count - len(payload))
                    else:
                        payload = payload[:byte_count]
                    hdr = struct.pack(">BBB", 0x01, 0x04, byte_count) + payload
                    self._demo_reply_buffer = hdr + calculate_modbus_crc(hdr)
                return len(data)
            elif getattr(self, "demo_vendor", "jura") == "lamanti-jn":
                import struct
                from drivers.lamanti_jn.driver import calculate_jetinno_crc
                if len(data) >= 6 and data[0] == 0xFE and data[3] == 0x14:
                    body = struct.pack(">BBBBBBBB", 0xFE, 0x01, 0x00, 0x14, 0x00, 0x04, 0x02, 0x00) + bytes([93, 88])
                    self._demo_reply_buffer = body + calculate_jetinno_crc(body)
                return len(data)
            # Route directly to Mock Jura device
            self._demo_reply_buffer = self.mock_machine.process_input(data)
            return len(data)

        if getattr(self, "bus_pirate", None) is not None and self.bus_pirate.mode == "uart":
            try:
                if inter_byte_delay > 0.0 and len(data) > group_size:
                    written = 0
                    for idx in range(0, len(data), group_size):
                        written += self.bus_pirate.uart_write(data[idx:idx + group_size])
                        if idx + group_size < len(data):
                            time.sleep(inter_byte_delay)
                    return written
                return self.bus_pirate.uart_write(data)
            except Exception:
                self.close()
                return 0

        if self.fd is not None and HAS_TERMIOS:
            try:
                if inter_byte_delay > 0.0 and len(data) > group_size:
                    written = 0
                    for idx in range(0, len(data), group_size):
                        written += os.write(self.fd, data[idx:idx + group_size])
                        termios.tcdrain(self.fd)
                        if idx + group_size < len(data):
                            time.sleep(inter_byte_delay)
                    return written
                written = os.write(self.fd, data)
                # Drain output buffer
                termios.tcdrain(self.fd)
                return written
            except OSError:
                self.close()
                return 0

        if self.py_serial:
            try:
                if inter_byte_delay > 0.0 and len(data) > group_size:
                    written = 0
                    for idx in range(0, len(data), group_size):
                        written += self.py_serial.write(data[idx:idx + group_size])
                        self.py_serial.flush()
                        if idx + group_size < len(data):
                            time.sleep(inter_byte_delay)
                    return written
                written = self.py_serial.write(data)
                self.py_serial.flush()
                return written
            except Exception:
                self.close()
                return 0

        return 0

    def read(self, max_bytes: int = 2048, timeout_sec: Optional[float] = None) -> bytes:
        """Read incoming wire bytes with selectable timeout."""
        if not self.is_open:
            raise IOError("Serial port is not open.")

        t_out = timeout_sec if timeout_sec is not None else self.timeout

        if self.is_demo:
            if getattr(self, "demo_vendor", "jura") == "nivona":
                if not self._nivona_rx_buf:
                    return b""
                time.sleep(0.005)
                out = bytes(self._nivona_rx_buf[:max_bytes])
                del self._nivona_rx_buf[:max_bytes]
                return out
            # Simulate real UART transmission latency (~15 ms)
            time.sleep(0.015)
            buf = getattr(self, "_demo_reply_buffer", b"")
            self._demo_reply_buffer = b""
            return buf

        if getattr(self, "bus_pirate", None) is not None and self.bus_pirate.mode == "uart":
            try:
                return self.bus_pirate.uart_read(max_bytes, timeout_sec=t_out)
            except Exception:
                self.close()
                return b""

        if self.fd is not None:
            try:
                rlist, _, _ = select.select([self.fd], [], [], t_out)
                if rlist:
                    chunk = os.read(self.fd, max_bytes)
                    if not chunk:
                        # Physical EOF / USB device disconnected
                        self.close()
                        return b""
                    return chunk
            except (OSError, BlockingIOError):
                self.close()
                return b""
            return b""

        if self.py_serial:
            try:
                cur_to = getattr(self, "_applied_timeout", None)
                if cur_to is None:
                    cur_to = getattr(self.py_serial, "timeout", None)
                if t_out != cur_to:
                    self.py_serial.timeout = t_out
                    self._applied_timeout = t_out
                return self.py_serial.read(max_bytes)
            except Exception:
                self.close()
                return b""

        return b""

    def drain_rx(self):
        """Flush any pending or trailing bytes in hardware input buffers."""
        if self.is_demo:
            if getattr(self, "demo_vendor", "jura") == "nivona":
                self._nivona_rx_buf.clear()
                if self._nivona_mock is not None:
                    self._nivona_mock.reset_rx()
            self._demo_reply_buffer = b""
            return
        if getattr(self, "bus_pirate", None) is not None and self.bus_pirate.mode == "uart":
            self.bus_pirate.uart_drain_rx()
            return
        if self.fd is not None and HAS_TERMIOS:
            try:
                termios.tcflush(self.fd, termios.TCIFLUSH)
            except Exception:
                pass
            while True:
                try:
                    if not select.select([self.fd], [], [], 0)[0]:
                        break
                    if not os.read(self.fd, 1024):
                        break
                except Exception:
                    break
        elif self.py_serial is not None:
            try:
                if hasattr(self.py_serial, "reset_input_buffer"):
                    self.py_serial.reset_input_buffer()
                if getattr(self.py_serial, "in_waiting", 0) > 0:
                    cur_to = getattr(self, "_applied_timeout", None)
                    if cur_to is None:
                        cur_to = getattr(self.py_serial, "timeout", None)
                    if cur_to != 0:
                        self.py_serial.timeout = 0
                        self._applied_timeout = 0
                    while getattr(self.py_serial, "in_waiting", 0) > 0:
                        if not self.py_serial.read(1024):
                            break
            except Exception:
                self.close()

    def query_ascii(self, cmd: str, timeout: float = 1.0) -> Optional[str]:
        """
        Send plain ASCII command terminated with CRLF, handling:
        1. Transceiver local echo reflection (e.g. Jura USB Scanner N 010)
        2. Clean line separation and partial chunk buffering
        3. Inter-command microcontroller settling delay
        """
        cmd_clean = validate_readonly_command(cmd)
        if not self.is_open:
            raise IOError("Serial port is not open.")

        if self.is_demo:
            time.sleep(0.02)
            vendor = getattr(self, "demo_vendor", "jura")
            if vendor in ("nivona", "lamanti-kl", "lamanti-jn") or "SMART CONNECT" in self.port_name.upper():
                return None
            if self.mock_machine is None:
                return None
            if cmd_clean == "TY:":
                return f"ty:{self.mock_machine.model_ef}"
            elif cmd_clean == "TL:":
                if "WE8" in self.port_name.upper():
                    return "tl:BL_RL78 V01.31"
                elif "D4" in self.port_name.upper():
                    return "tl:BL_RL78 V01.30"
                elif "A1" in self.port_name.upper():
                    return "tl:R8C Loader V1.04"
                elif "ENA 7" in self.port_name.upper() or "ENA7" in self.port_name.upper() or "13500" in self.port_name.upper():
                    return "tl:LOADER V5.0"
                return "tl:R8Cx Loader V01.00"
            elif cmd_clean == "TY$:":
                if "WE8" in self.port_name.upper():
                    return "ty$:EF533D V02.04"
                if "D4" in self.port_name.upper() or "A1" in self.port_name.upper():
                    return None
                return f"ty$:{self.mock_machine.model_ef.replace('M', 'D')}"
            elif cmd_clean == "TL$:":
                if "D4" in self.port_name.upper() or "A1" in self.port_name.upper():
                    return None
                return "tl$:SubLoader V01.00"
            elif cmd_clean == "CS$:":
                if "D4" in self.port_name.upper() or "A1" in self.port_name.upper():
                    return None
                return "cs$:1A2B"
            elif cmd_clean == "CS:":
                # Checksum / Telemetry Vector: nominal covered / beans present (slice [39:43] == 0000)
                return "cs:03C0300E5000000000000000000000000000000006D00006"
            elif cmd_clean == "IC:":
                if "WE8" in self.port_name.upper():
                    return "ic:1389"
                elif "D4" in self.port_name.upper():
                    return "ic:5700"
                elif "A1" in self.port_name.upper():
                    return "ic:AC03"
                elif "ENA 7" in self.port_name.upper() or "ENA7" in self.port_name.upper() or "13500" in self.port_name.upper():
                    return "ic:DF01"
                return "ic:230A"
            elif cmd_clean == "HZ:":
                if "Z10" in self.port_name.upper():
                    # Dual heater demo model (Coffee: 94.2°C, Steam: 135.0°C)
                    return "hz:010101100000,027E,00E2,0000,03AE,0546,4,000000,0000,00"
                elif "XJ5" in self.port_name.upper() or "Z6" in self.port_name.upper():
                    # Dual heater demo model (Coffee: 92.4°C [0x039C], Steam: 135.0°C [0x0546])
                    return "hz:010101100000,027E,00E2,0000,039C,0546,4,000000,0000,00"
                else:
                    # Single heater demo model (Coffee: 95.0°C, Steam: Not Installed)
                    return "hz:010101100000,027E,00E2,0000,03B6,0802,3,000000,0000,00"
            elif cmd_clean == "AS:":
                # Coffee Heater NTC Diagnostic Sensor Test (Ambient OFF ADC: 0x0645 = 1605, Shunt ON ADC: 0x06A5 = 1701 -> Ratio 1.0598 ~ +6.0% OK)
                return "as:077206450000,077206A50001"
            elif cmd_clean.startswith("RT:"):
                try:
                    blk = int(cmd_clean[3:], 16)
                    words = [self._mock_eeprom.get(blk + i, 0) for i in range(16)]
                    return "rt:" + "".join(f"{w:04X}" for w in words)
                except Exception:
                    return "rt:" + "0000" * 16
            elif cmd_clean.startswith("RE:"):
                try:
                    addr = int(cmd_clean[3:], 16)
                    val = self._mock_eeprom.get(addr, 0)
                    return f"re:{val:04X}"
                except Exception:
                    return "re:0000"
            return None

        return self._query_hardware_ascii(cmd_clean, timeout=timeout)

    def query_unsafe_lab_command(
        self,
        cmd: str,
        *,
        confirm_token: str = "",
        timeout: float = 1.2,
    ) -> Optional[str]:
        """
        Execute an explicitly confirmed laboratory write/actuator command
        (e.g. `WE:<ADDR>,<VAL>`, `AN:0B`, `AN:20`, `AN:21`, `FA:08`).
        Never exposed to HTTP routes; requires `confirm_token == LAB_WRITE_CONFIRM_TOKEN`.
        """
        if confirm_token != LAB_WRITE_CONFIRM_TOKEN:
            raise PermissionError(
                "SAFETY VIOLATION: Lab write command rejected without explicit LAB_WRITE_CONFIRM_TOKEN."
            )
        cmd_clean = validate_lab_command(cmd)
        if not self.is_open:
            raise IOError("Serial port is not open.")

        if self.is_demo:
            time.sleep(0.02)
            if cmd_clean.startswith("WE:"):
                addr_s, val_s = cmd_clean[3:].split(",", 1)
                self._mock_eeprom[int(addr_s, 16)] = int(val_s, 16)
                return "ok:"
            if cmd_clean in ("AN:0B", "AN:20", "AN:21", "FA:01", "FA:08"):
                return "ok:"
            return None

        return self._query_hardware_ascii(cmd_clean, timeout=timeout, _lab_authorized=True)

    @staticmethod
    def _authorize_tx_command(cmd_str: str, _lab_authorized: bool = False) -> str:
        if _lab_authorized:
            return validate_lab_command(cmd_str)
        return validate_readonly_command(cmd_str)

    def _query_raw_ascii(
        self,
        cmd_clean: str,
        timeout: float = 1.0,
        *,
        _lab_authorized: bool = False,
    ) -> Optional[str]:
        """Send plain unencoded ASCII command terminated with CRLF and strip local echo."""
        cmd_clean = self._authorize_tx_command(cmd_clean, _lab_authorized=_lab_authorized)
        if not self.is_open:
            return None
        self._wait_inter_cmd_turnaround()
        self.drain_rx()
        tx_data = (cmd_clean + "\r\n").encode("ascii")
        self.write(tx_data)

        rx = bytearray()
        start = time.time()
        sent_raw = cmd_clean
        echo_stripped = False

        while time.time() - start < timeout:
            if not self.is_open:
                return None
            chunk = self.read(max_bytes=256, timeout_sec=0.05)
            if not self.is_open:
                return None
            if chunk:
                rx.extend(chunk)
                if len(rx) > 4096:
                    break
                if not echo_stripped:
                    echo_idx = rx.find(tx_data)
                    if echo_idx != -1:
                        del rx[:echo_idx + len(tx_data)]
                        echo_stripped = True
                while b"\r\n" in rx:
                    nl_idx = rx.find(b"\r\n")
                    line_bytes = bytes(rx[:nl_idx])
                    del rx[:nl_idx + 2]
                    line_str = line_bytes.strip().decode("latin1", errors="ignore")
                    if not echo_stripped and line_str == sent_raw:
                        echo_stripped = True
                        continue
                    if line_str:
                        # Record RX completion so next TX enforces the 40ms UART turnaround gap
                        self._last_rx_ts = time.monotonic()
                        return line_str

        return None

    def _write_paced(self, data: bytes, inter_byte_delay: float = WIRE_GROUP_DELAY,
                     group_size: int = WIRE_GROUP_SIZE) -> int:
        """Write 4:1 wire data one encoded character (4 bytes) at a time with a gap between
        characters. Falls back cleanly for mock/legacy write() signatures."""
        try:
            return self.write(data, inter_byte_delay=inter_byte_delay, group_size=group_size)
        except TypeError:
            pass
        try:
            return self.write(data, inter_byte_delay=inter_byte_delay)
        except TypeError:
            return self.write(data)

    def _query_wire_4to1_ascii(
        self,
        cmd_clean: str,
        timeout: float = 0.8,
        carrier: Optional[int] = None,
        *,
        _lab_authorized: bool = False,
    ) -> Optional[str]:
        """Send 4:1 wire-encoded ASCII command, strip optical loopback echo, and decode 4-byte aligned RX."""
        import jura_protocol as jp

        cmd_clean = self._authorize_tx_command(cmd_clean, _lab_authorized=_lab_authorized)
        if carrier is None:
            carrier = getattr(self, "wire_carrier", None)
        if not self.is_open:
            # A previous attempt closed the port (e.g. write timeout on a stalled port).
            return None
        self._wait_inter_cmd_turnaround()
        self.drain_rx()
        tx_ascii = (cmd_clean + "\r\n").encode("ascii")
        wire_tx = jp.encode_wire(tx_ascii, carrier)
        self._write_paced(wire_tx)

        rx_wire = bytearray()
        decoded_buf = bytearray()
        start = time.time()
        echo_stripped = False

        while time.time() - start < timeout:
            if not self.is_open:
                return None
            chunk = self.read(max_bytes=512, timeout_sec=0.05)
            if not self.is_open:
                return None
            if chunk:
                rx_wire.extend(chunk)
                if len(rx_wire) > 16384:
                    break
                if not echo_stripped:
                    echo_idx = rx_wire.find(wire_tx)
                    if echo_idx != -1:
                        del rx_wire[:echo_idx + len(wire_tx)]
                        echo_stripped = True
                aligned_len = (len(rx_wire) // 4) * 4
                if aligned_len >= 4:
                    decoded, _ = jp.decode_wire(bytes(rx_wire[:aligned_len]))
                    del rx_wire[:aligned_len]
                    decoded_buf.extend(decoded)
                    while b"\r\n" in decoded_buf:
                        nl_idx = decoded_buf.find(b"\r\n")
                        line_bytes = bytes(decoded_buf[:nl_idx])
                        del decoded_buf[:nl_idx + 2]
                        line_str = line_bytes.strip().decode("latin1", errors="ignore")
                        if not echo_stripped and line_str == cmd_clean:
                            echo_stripped = True
                            continue
                        if line_str:
                            self._last_rx_ts = time.monotonic()
                            return line_str

        return None

    def _query_hardware_ascii(
        self,
        cmd_clean: str,
        timeout: float = 1.0,
        *,
        _lab_authorized: bool = False,
    ) -> Optional[str]:
        """Dispatch physical ASCII query with 4:1 wire carrier auto-negotiation."""
        cmd_clean = self._authorize_tx_command(cmd_clean, _lab_authorized=_lab_authorized)
        wire_mode = getattr(self, "wire_mode", None)
        if wire_mode == "smart_connect" or getattr(self, "_is_smart_connect", False):
            return None
        if wire_mode == "wire_4to1_ascii":
            if _lab_authorized:
                return self._query_wire_4to1_ascii(cmd_clean, timeout=timeout, _lab_authorized=True)
            return self._query_wire_4to1_ascii(cmd_clean, timeout=timeout)
        if wire_mode == "raw_ascii":
            if _lab_authorized:
                return self._query_raw_ascii(cmd_clean, timeout=timeout, _lab_authorized=True)
            return self._query_raw_ascii(cmd_clean, timeout=timeout)

        # First probe (wire_mode is None).
        # For Jura/auto, try 4:1 wire encoding FIRST: sending unencoded ASCII to a 4:1 UART
        # leaves garbage in its receive state and makes the following wire probe fail
        # (observed on EF566M). Each carrier is tried in turn; raw ASCII (USB service
        # interface boxes that do the 4:1 conversion themselves) is tried last.
        if getattr(self, "vendor", "jura") in ("jura", "auto", None):
            ans_wire = self._negotiate_wire_4to1_ascii(
                cmd_clean, timeout=timeout, _lab_authorized=_lab_authorized
            )
            if ans_wire is not None:
                return ans_wire
            # Clear any un-terminated 4:1 wire bytes left in a hardware bridge / MCU
            # ASCII line buffer (e.g. official Jura USB Service Interface) before
            # probing raw ASCII.
            try:
                self.write(b"\r\n")
                time.sleep(0.15)
                self.drain_rx()
            except Exception:
                pass

        ans = (
            self._query_raw_ascii(cmd_clean, timeout=timeout, _lab_authorized=True)
            if _lab_authorized
            else self._query_raw_ascii(cmd_clean, timeout=timeout)
        )
        if ans is not None:
            import jura_protocol as jp
            if jp.is_valid_ascii_reply(cmd_clean, ans):
                self.wire_mode = "raw_ascii"
                return ans
            return None

        return None

    def _negotiate_wire_4to1_ascii(
        self,
        cmd_clean: str,
        timeout: float = 1.0,
        *,
        _lab_authorized: bool = False,
    ) -> Optional[str]:
        """Try 4:1 wire ASCII with each candidate carrier; lock in the first that answers."""
        import jura_protocol as jp

        known = getattr(self, "wire_carrier", None)
        candidates = [known] if known is not None else list(jp.WIRE_CARRIER_PROBE_ORDER)
        probe_timeout = max(timeout, WIRE_FIRST_PROBE_TIMEOUT)
        for idx, carrier in enumerate(candidates):
            if idx > 0:
                # Let the MCU discard a partially received / rejected frame before retrying.
                time.sleep(0.1)
            ans_wire = (
                self._query_wire_4to1_ascii(
                    cmd_clean, timeout=probe_timeout, carrier=carrier, _lab_authorized=True
                )
                if _lab_authorized
                else self._query_wire_4to1_ascii(cmd_clean, timeout=probe_timeout, carrier=carrier)
            )
            if ans_wire and jp.is_valid_ascii_reply(cmd_clean, ans_wire):
                self.wire_mode = "wire_4to1_ascii"
                self.wire_carrier = carrier
                return ans_wire
        return None

    @staticmethod
    def _scan_decrypted_frames(decoded: bytes, cmd_clean: str) -> Optional[str]:
        """Scan buffer for valid '&...\\r\\n' Smart Connect frames, skipping stray '&' and TX echo."""
        import jura_protocol as jp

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
            frame = decoded[amp:end + 2]
            pt = jp.decode_encrypted_frame(frame, strict_ascii=True)
            if pt is None:
                search_idx = amp + 1
                continue
            search_idx = end + 2
            if pt.strip() == cmd_clean:
                continue
            if not jp.is_valid_smart_connect_reply(cmd_clean, pt):
                continue
            return pt
        return None

    def _query_encrypted_raw_frame(
        self,
        cmd_str: str,
        key: int = 0x20,
        timeout: float = 1.2,
        *,
        _lab_authorized: bool = False,
    ) -> Optional[str]:
        """Send raw '&'-frame (for hardware 4:1 bridges like the Jura USB Service Interface box)."""
        import jura_protocol as jp

        cmd_clean = self._authorize_tx_command(cmd_str, _lab_authorized=_lab_authorized)
        if not self.is_open:
            return None
        cmd_line = f"{cmd_clean}\r\n"
        raw_frame = jp.build_encrypted_frame(cmd_line, key)

        self._wait_inter_cmd_turnaround()
        self.drain_rx()
        self.write(raw_frame)

        rx = bytearray()
        start = time.time()
        echo_stripped = False

        while time.time() - start < timeout:
            if not self.is_open:
                return None
            chunk = self.read(max_bytes=512, timeout_sec=0.05)
            if not self.is_open:
                return None
            if chunk:
                rx.extend(chunk)
                if len(rx) > 16384:
                    break
                if not echo_stripped:
                    echo_idx = rx.find(raw_frame)
                    if echo_idx != -1:
                        del rx[:echo_idx + len(raw_frame)]
                        echo_stripped = True
                pt = self._scan_decrypted_frames(bytes(rx), cmd_clean)
                if pt is not None:
                    self._last_rx_ts = time.monotonic()
                    return pt

        return None

    def _query_encrypted_wire_4to1_with_carrier(
        self,
        cmd_clean: str,
        key: int,
        timeout: float,
        carrier: Optional[int],
    ) -> Optional[str]:
        """Send a single 4:1 wire-encoded '&'-frame with a specific carrier and phase-resync RX."""
        import jura_protocol as jp

        if not self.is_open:
            return None
        cmd_line = f"{cmd_clean}\r\n"
        wire_tx = jp.encode_wire(jp.build_encrypted_frame(cmd_line, key), carrier)

        self._wait_inter_cmd_turnaround()
        self.drain_rx()
        self._write_paced(wire_tx)

        rx_wire = bytearray()
        start = time.time()
        echo_stripped = False

        while time.time() - start < timeout:
            if not self.is_open:
                return None
            chunk = self.read(max_bytes=512, timeout_sec=0.05)
            if not self.is_open:
                return None
            if chunk:
                rx_wire.extend(chunk)
                if len(rx_wire) > 16384:
                    break
                if not echo_stripped:
                    echo_idx = rx_wire.find(wire_tx)
                    if echo_idx != -1:
                        del rx_wire[:echo_idx + len(wire_tx)]
                        echo_stripped = True
                aligned_len = (len(rx_wire) // 4) * 4
                if aligned_len >= 4:
                    decoded, _ = jp.decode_wire(bytes(rx_wire[:aligned_len]))
                    pt = self._scan_decrypted_frames(decoded, cmd_clean)
                    if pt is not None:
                        self._last_rx_ts = time.monotonic()
                        return pt
                if not echo_stripped and len(rx_wire) >= 5:
                    for phase in (1, 2, 3):
                        aligned_p = ((len(rx_wire) - phase) // 4) * 4
                        if aligned_p < 4:
                            continue
                        decoded_p, _ = jp.decode_wire(bytes(rx_wire[phase:phase + aligned_p]))
                        pt_p = self._scan_decrypted_frames(decoded_p, cmd_clean)
                        if pt_p is not None:
                            self._last_rx_ts = time.monotonic()
                            return pt_p

        return None

    def _query_encrypted_wire_4to1(
        self,
        cmd_str: str,
        key: int = 0x20,
        timeout: float = 1.2,
        *,
        _lab_authorized: bool = False,
    ) -> Optional[str]:
        """Send 4:1 wire-encoded '&'-frame with carrier fallback (0x5B->0xDB) and phase resync."""
        import jura_protocol as jp

        cmd_clean = self._authorize_tx_command(cmd_str, _lab_authorized=_lab_authorized)
        known = getattr(self, "wire_carrier", None)
        candidates = [known] if known is not None else list(jp.WIRE_CARRIER_PROBE_ORDER)
        for idx, cand_carrier in enumerate(candidates):
            if idx > 0:
                time.sleep(0.1)
            pt = self._query_encrypted_wire_4to1_with_carrier(
                cmd_clean, key=key, timeout=timeout, carrier=cand_carrier
            )
            if pt is not None:
                if known is None:
                    self.wire_carrier = cand_carrier
                return pt
        return None

    def query_encrypted(self, cmd_str: str, key: int = 0x20, timeout: float = 1.2) -> Optional[str]:
        """
        Send an encrypted Jura Smart Connect '@'-command over 4:1 wire or raw '&'-frame
        (hardware 4:1 bridge) and return the decrypted response frame, stripping loopback
        echo and scanning '&'...CRLF frames safely.
        """
        cmd_clean = validate_readonly_command(cmd_str)
        if not self.is_open:
            raise IOError("Serial port is not open.")

        import jura_protocol as jp

        cmd_line = f"{cmd_clean}\r\n"

        if self.is_demo:
            wire_tx = jp.encode_wire(jp.build_encrypted_frame(cmd_line, key))
            self.drain_rx()
            self.write(wire_tx)
            rx = self.read(2048, timeout_sec=timeout)
            if not rx:
                return None
            aligned_len = (len(rx) // 4) * 4
            if aligned_len < 4:
                return None
            decoded, _ = jp.decode_wire(rx[:aligned_len])
            return self._scan_decrypted_frames(decoded, cmd_clean)

        enc_mode = getattr(self, "encrypted_wire_mode", None)
        if enc_mode == "raw_frame":
            return self._query_encrypted_raw_frame(cmd_clean, key=key, timeout=timeout)
        if enc_mode == "wire_4to1_frame":
            return self._query_encrypted_wire_4to1(cmd_clean, key=key, timeout=timeout)

        # Auto-negotiate encrypted wire mode:
        # If raw_ascii was previously observed (e.g. hardware 4:1 bridge like Jura USB Service Interface),
        # try raw '&'-frame first; otherwise try 4:1 wire-encoded '&'-frame first.
        if getattr(self, "wire_mode", None) == "raw_ascii":
            pt = self._query_encrypted_raw_frame(cmd_clean, key=key, timeout=timeout)
            if pt is not None:
                self.encrypted_wire_mode = "raw_frame"
                self._is_smart_connect = True
                return pt
            pt = self._query_encrypted_wire_4to1(cmd_clean, key=key, timeout=min(timeout, 0.8))
            if pt is not None:
                self.encrypted_wire_mode = "wire_4to1_frame"
                self._is_smart_connect = True
                return pt
        else:
            pt = self._query_encrypted_wire_4to1(cmd_clean, key=key, timeout=timeout)
            if pt is not None:
                self.encrypted_wire_mode = "wire_4to1_frame"
                self._is_smart_connect = True
                return pt
            pt = self._query_encrypted_raw_frame(cmd_clean, key=key, timeout=min(timeout, 0.8))
            if pt is not None:
                self.encrypted_wire_mode = "raw_frame"
                self._is_smart_connect = True
                return pt

        return None

    def ble_session_setup(self, force: bool = False):
        return self._ble_conn.ble_session_setup(force=force) if self._ble_conn is not None else None

    def ble_read_version(self):
        return self._ble_conn.ble_read_version() if self._ble_conn is not None else None

    def ble_read_process_status(self):
        return self._ble_conn.ble_read_process_status() if self._ble_conn is not None else None

    def ble_ping(self):
        return self._ble_conn.ble_ping() if self._ble_conn is not None else None

    def ble_read_register(self, reg_id: int):
        return self._ble_conn.ble_read_register(reg_id) if self._ble_conn is not None else None

    def ble_read_string(self, reg_id: int):
        return self._ble_conn.ble_read_string(reg_id) if self._ble_conn is not None else None

    def jura_ble_read_about(self):
        return self._ble_conn.jura_ble_read_about() if self._ble_conn is not None else {}

    def jura_ble_read_status(self, profile_alerts=None):
        return self._ble_conn.jura_ble_read_status(profile_alerts=profile_alerts) if self._ble_conn is not None else None

    def jura_ble_read_statistics(self, mode: int = 0x0001, product_mask: int = 0xFFFF, wait_sec: float = 24.0):
        return self._ble_conn.jura_ble_read_statistics(
            mode=mode, product_mask=product_mask, wait_sec=wait_sec
        ) if self._ble_conn is not None else None

    def jura_ble_read_maintenance(self, counter_names=None, percent_names=None, timeout: float = 24.0):
        if self._ble_conn is None or not hasattr(self._ble_conn, "jura_ble_read_maintenance"):
            return []
        return self._ble_conn.jura_ble_read_maintenance(
            counter_names=counter_names,
            percent_names=percent_names,
            timeout=timeout,
        )

    def jura_ble_uart_probe(self, ascii_cmd: str, timeout: float = 2.0):
        return self._ble_conn.jura_ble_uart_probe(ascii_cmd, timeout=timeout) if self._ble_conn is not None else None

    def close(self):
        """Close connection cleanly."""
        if getattr(self, "_ble_conn", None) is not None:
            try:
                self._ble_conn.close()
            except Exception:
                pass
            self._ble_conn = None
        if getattr(self, "bus_pirate", None) is not None:
            try:
                self.bus_pirate.exit_to_terminal()
            except Exception:
                pass
            self.bus_pirate = None
        if self.fd is not None:
            if HAS_TERMIOS:
                try:
                    fcntl.flock(self.fd, fcntl.LOCK_UN)
                except Exception:
                    pass
            try:
                os.close(self.fd)
            except Exception:
                pass
            self.fd = None
        if self.py_serial is not None:
            try:
                self.py_serial.close()
            except Exception:
                pass
            self.py_serial = None
        self._applied_timeout = None
        self._last_rx_ts = None
        self.is_open = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


# Universal Alias for multi-vendor abstraction
DirectSerialConnection = JuraSerialConnection


