#!/usr/bin/env python3
"""
SPECTRA — Nivona / Eugster-Frismag BLE H* Binary Transport
Supports Bluetooth Low Energy diagnostics on Nivona CafeRomatica & NIVO
machines exposing Eugster/Frismag GATT service 0000ad00-b35c-11e4-9813-0002a5d5c51b
(EF573, EF253, EF698, EF1040, EF1109, EF1187, EF1190).

Wire framing (verified live on NICR 758 / EF573):
  Request:  0x53 ('S') | cmd2 | RC4([session_key2] + payload + chk) | 0x45 ('E')
  Response: 0x53 ('S') | cmd2 | RC4(body + chk) | 0x45 ('E')
            or 4-byte ACK/NACK: 53 41 BE 45 / 53 4E B1 45
  Checksum: chk = (~sum(cmd2 + [session_key2] + payload)) & 0xFF
  Exception: 'Hp' ping is sent and received unencrypted (plain body + chk).

Read-only by design: only HU (session setup), HV (version), HX (process status),
Hp (ping), HR (numeric register read), and HA (string register read) are exposed.
"""

from __future__ import annotations

import asyncio
import os
import re
import struct
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    from bleak import BleakClient, BleakScanner
    HAS_BLEAK = True
except ImportError:
    BleakClient = None  # type: ignore[assignment]
    BleakScanner = None  # type: ignore[assignment]
    HAS_BLEAK = False


# ---------------------------------------------------------------------------
# GATT Service & Characteristic UUIDs (Eugster/Frismag AG)
# ---------------------------------------------------------------------------
NIVONA_BLE_SERVICE_UUID = "0000ad00-b35c-11e4-9813-0002a5d5c51b"
NIVONA_BLE_CHAR_CONTROL = "0000ad01-b35c-11e4-9813-0002a5d5c51b"
NIVONA_BLE_CHAR_NOTIFY = "0000ad02-b35c-11e4-9813-0002a5d5c51b"
NIVONA_BLE_CHAR_WRITE = "0000ad03-b35c-11e4-9813-0002a5d5c51b"
NIVONA_BLE_CHAR_DEVNAME = "0000ad06-b35c-11e4-9813-0002a5d5c51b"

NIVONA_BLE_DIS_MANUFACTURER = "00002a29-0000-1000-8000-00805f9b34fb"
NIVONA_BLE_DIS_MODEL = "00002a24-0000-1000-8000-00805f9b34fb"
NIVONA_BLE_DIS_FW_REV = "00002a26-0000-1000-8000-00805f9b34fb"
NIVONA_BLE_DIS_SW_REV = "00002a28-0000-1000-8000-00805f9b34fb"

NIVONA_BLE_MANUFACTURER_ID = 0x0319  # Eugster / Frismag AG

# Runtime RC4 working key for Nivona BLE H* frame cipher
NIVONA_BLE_RC4_KEY = b"NIV_060616_V10_1*9#3!4$6+4res-?3"

# Lookup table for HU session-setup 2-byte verifier
HU_VERIFIER_TABLE = bytes.fromhex(
    "62065596241770A487CFA9051A40A5DB"
    "3D144459823F346618E584F550D8C373"
    "5AA89CCBB17802BEBC0764B9AEF3A20A"
    "ED12FDE108D0ACF4FF7E654F91EBE479"
    "7BFB43FAA1006B61F16FB552F9214537"
    "3B991D09D5A7545D1E2E5E4B977249DE"
    "C560D22D10E3F8CA3398FC7D51CED7BA"
    "279EB2BB8388013132118D5B2F813C63"
    "9A2356AB692226C8933A4D76ADF64CFE"
    "85E8C490C67C35046C4ADFEA86E69D8B"
    "BDCDC780B013D3EC7FC0E746E958922C"
    "B7C916530DD6746D9F205FE28CDC390C"
    "DD1FD1B68F5C95B8943E7141251B6AA6"
    "030ECC48152938421CC128D91936B375"
    "EE57F09BB4AAF2D4BFA34EDA89C2AF6E"
    "2B77E0477A8E2AA06830F7670F0B8AEF"
)

# Verified HR numeric register IDs (Family 700 / EF573 & compatible families)
NIVONA_BLE_BEVERAGE_REGISTERS: List[Tuple[int, str, str, str]] = [
    (200, "espresso", "Espresso", "Coffee"),
    (201, "coffee", "Coffee (White Coffee)", "Coffee"),
    (202, "coffee_lungo", "Coffee Lungo", "Coffee"),
    (203, "americano", "Americano", "Coffee"),
    (204, "cappuccino", "Cappuccino", "Milk"),
    (205, "latte_macchiato", "Latte Macchiato", "Milk"),
    (206, "warm_milk", "Warm Milk", "Milk"),
    (207, "hot_water", "Hot Water", "Water"),
    (208, "my_coffee", "My Coffee (Custom Profiles)", "Coffee"),
    (209, "steam", "Steam Intakes", "Milk"),
    (210, "ground_coffee", "Pre-ground Powder Deliveries", "Coffee"),
]

NIVONA_BLE_INTAKE_REGISTERS: Dict[int, str] = {
    211: "intakes_1_cup",
    212: "intakes_2_cups",
    213: "intakes_total",
}

NIVONA_BLE_MAINTENANCE_REGISTERS: List[Tuple[int, str, str]] = [
    (214, "times_cleaned", "Times Cleaned"),
    (215, "frother_cleanings", "Milk Frother Cleanings"),
    (216, "times_flushed", "Flushing Cycles"),
    (217, "frother_rinses", "Milk Frother Rinses"),
    (218, "filter_rinses", "Filter Rinses"),
    (219, "filter_replacements", "Filter Replacements"),
    (220, "times_decalcified", "Decalcified (Descalings)"),
    (221, "app_deliveries", "App-Initiated Deliveries"),
]

NIVONA_BLE_CARE_REGISTERS: Dict[int, str] = {
    600: "descale_pct",
    601: "descale_warn",
    610: "clean_bu_pct",
    611: "clean_bu_warn",
    620: "clean_frother_pct",
    621: "clean_frother_warn",
    640: "filter_pct",
    641: "filter_warn",
}

NIVONA_BLE_SETTINGS_REGISTERS: Dict[int, str] = {
    101: "water_hardness",
    102: "temperature_profile",
    103: "power_on_rinse",
    104: "auto_off",
    105: "filter_installed",
    106: "eco_mode",
}

# Verified HR system fault counters (live-matched 1:1 with EF573 EEPROM 0x01C4..0x01C8)
NIVONA_BLE_FAULT_REGISTERS: List[Tuple[int, str, str]] = [
    (500, "no_heat", "No-Heat Faults"),
    (501, "ntc", "NTC Sensor Faults"),
    (502, "brew_unit", "Brew Unit Faults"),
    (503, "motor_valve", "Motor Valve Faults"),
    (504, "system", "System Errors"),
]

# HX process state labels (Eugster/Nivona common codes)
HX_PROCESS_NAMES: Dict[int, str] = {
    0: "Off / Standby",
    1: "Powering On",
    2: "Heating Up",
    3: "Rinsing",
    4: "Brewing / Dispensing",
    5: "Cleaning",
    6: "Descaling",
    7: "Filter Change",
    8: "Ready",
    9: "Powering Off",
    11: "Waiting / User Prompt",
    20: "Error / Blocked",
}

# HX message bitmask / code alerts (non-zero indicates an active prompt/alert)
HX_MESSAGE_LABELS: Dict[int, str] = {
    1: "Fill Water Tank",
    2: "Empty Drip Tray / Grounds Container",
    4: "Insert Drip Tray",
    8: "Insert Brew Unit",
    16: "Fill Coffee Beans",
    32: "Close Pre-Ground Coffee Lid",
    64: "System Needs Cleaning",
    128: "System Needs Descaling",
    256: "Replace Water Filter",
}

# Read-only BLE command allowlist for safe interactive queries
_SAFE_BLE_CMDS = frozenset({"HV", "HX", "HP", "HR", "HA"})
_FORBIDDEN_BLE_CMDS = frozenset({"HW", "HB", "HE", "HN", "HZ", "HI", "HF", "HQ"})

_BLE_PORT_RE = re.compile(r"^ble://([^\s(]+)", re.IGNORECASE)


def parse_ble_address(port_name: str) -> Optional[str]:
    """Extract BLE address/identifier from a 'ble://<addr> ...' port label."""
    if not isinstance(port_name, str):
        return None
    m = _BLE_PORT_RE.match(port_name.strip())
    return m.group(1) if m else None


# ---------------------------------------------------------------------------
# Pure-Python Wire Framing & Cipher Primitives
# ---------------------------------------------------------------------------

def rc4_crypt(data: bytes, key: bytes = NIVONA_BLE_RC4_KEY) -> bytes:
    """Stateless RC4 stream cipher transform used by Eugster BLE H* frames."""
    if not data:
        return b""
    s = list(range(256))
    j = 0
    klen = len(key)
    for i in range(256):
        j = (j + s[i] + key[i % klen]) & 0xFF
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray(len(data))
    for idx, b in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out[idx] = b ^ s[(s[i] + s[j]) & 0xFF]
    return bytes(out)


def derive_hu_verifier(buf: bytes, start: int = 0, count: int = 4) -> bytes:
    """Derive the 2-byte HU session-setup verifier using HU_VERIFIER_TABLE."""
    if count < 1 or start + count > len(buf):
        raise ValueError("Invalid buffer slice for HU verifier")
    s = HU_VERIFIER_TABLE[buf[start]]
    for i in range(start + 1, start + count):
        s = HU_VERIFIER_TABLE[s ^ buf[i]]
    out0 = (s + 0x5D) & 0xFF

    s = HU_VERIFIER_TABLE[(buf[start] + 1) & 0xFF]
    for i in range(start + 1, start + count):
        s = HU_VERIFIER_TABLE[s ^ buf[i]]
    out1 = (s + 0xA7) & 0xFF
    return bytes([out0, out1])


def build_ble_frame(
    cmd: bytes,
    payload: bytes = b"",
    session_key: bytes = b"",
    encrypt: bool = True,
) -> bytes:
    """Build an Eugster BLE H* telegram: 'S' + cmd2 + [RC4](session_key + payload + chk) + 'E'."""
    if len(cmd) != 2:
        raise ValueError(f"BLE H* command must be 2 bytes, got {cmd!r}")
    body = session_key + payload
    chk = (~sum(cmd + body)) & 0xFF
    inner = body + bytes([chk])
    wire_inner = rc4_crypt(inner) if encrypt else inner
    return b"S" + cmd + wire_inner + b"E"


def parse_ble_frame(
    raw: bytes,
    encrypted: bool = True,
) -> Tuple[Optional[bytes], Optional[bytes], bool]:
    """
    Parse an Eugster BLE H* reply frame.
    Returns (cmd_bytes, body_bytes, checksum_ok).
    Handles 4-byte ACK ('S','A',0xBE,'E') / NACK ('S','N',0xB1,'E') frames as well.
    """
    if not raw or len(raw) < 4 or raw[0] != 0x53 or raw[-1] != 0x45:
        return None, None, False
    if len(raw) == 4 and raw[1:2] in (b"A", b"N"):
        return raw[1:2], b"", ((~raw[1]) & 0xFF) == raw[2]
    if len(raw) < 5:
        return None, None, False
    cmd = raw[1:3]
    inner = rc4_crypt(raw[3:-1]) if encrypted else raw[3:-1]
    if not inner:
        return cmd, b"", False
    body, chk = inner[:-1], inner[-1]
    expected_chk = (~sum(cmd + body)) & 0xFF
    return cmd, body, (chk == expected_chk)


def decode_hx_status(body: bytes) -> Dict[str, Any]:
    """Decode an 8-byte HX response payload into process/sub_process/message/progress."""
    if not body or len(body) < 8:
        return {
            "process": -1,
            "sub_process": 0,
            "message": 0,
            "progress": 0,
            "process_name": "Unknown",
            "readiness": "Unknown",
            "active_messages": [],
        }
    proc, sub_proc, msg, prog = struct.unpack(">hhhh", body[:8])
    proc_name = HX_PROCESS_NAMES.get(proc, f"Process {proc}")
    active_msgs: List[str] = []
    if msg > 0:
        for bit, label in HX_MESSAGE_LABELS.items():
            if msg & bit:
                active_msgs.append(label)
        if not active_msgs:
            active_msgs.append(f"Machine Alert Code {msg}")
    if proc == 8 and msg == 0:
        readiness = "Ready"
    elif msg != 0:
        readiness = active_msgs[0]
    else:
        readiness = proc_name
    return {
        "process": proc,
        "sub_process": sub_proc,
        "message": msg,
        "progress": prog,
        "process_name": proc_name,
        "readiness": readiness,
        "active_messages": active_msgs,
    }


def scan_nivona_ble_devices(timeout: float = 4.0) -> List[Dict[str, str]]:
    """
    Scan for nearby Nivona / Eugster BLE coffee machines advertising service AD00
    or Eugster manufacturer ID 0x0319. Returns [] gracefully if bleak or BT is unavailable.
    """
    if not HAS_BLEAK or BleakScanner is None:
        return []

    async def _scan() -> List[Dict[str, str]]:
        found: List[Dict[str, str]] = []
        devices = await BleakScanner.discover(timeout=timeout, return_adv=True)
        for addr, (dev, adv) in devices.items():
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            mfr_data = adv.manufacturer_data or {}
            is_nivona = (
                NIVONA_BLE_SERVICE_UUID in uuids
                or NIVONA_BLE_MANUFACTURER_ID in mfr_data
            )
            if not is_nivona:
                continue
            name = (dev.name or adv.local_name or "Nivona BLE").strip()
            found.append({
                "address": addr,
                "name": name,
                "port": f"ble://{addr} ({name})",
                "rssi": str(getattr(adv, "rssi", "")),
            })
        return found

    try:
        return asyncio.run(_scan())
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Synchronous Bleak-backed BLE Connection (Background Event Loop Thread)
# ---------------------------------------------------------------------------

class NivonaBleConnection:
    """
    Synchronous wrapper over bleak for Eugster/Nivona BLE H* communication.
    Runs a private asyncio event loop on a daemon thread so SPECTRA's synchronous
    drivers, CLI, and HTTP handlers can call it cleanly without event-loop conflicts.
    """

    def __init__(self, address: str, timeout: float = 10.0):
        self.address = address.strip()
        self.port_name = f"ble://{self.address}"
        self.timeout = timeout
        self.is_ble = True
        self.is_demo = False
        self.is_open = False
        self.vendor = "nivona"
        self.adapter_type = "Bluetooth Low Energy (BLE)"
        self.wire_mode = "nivona_ble"
        self.session_key: Optional[bytes] = None
        self.device_info: Dict[str, str] = {}

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._client: Any = None
        self._rx_buf = bytearray()
        self._rx_event: Optional[asyncio.Event] = None
        self._expected_len: int = 0
        self._io_lock = threading.Lock()

        self._connect()

    def _run_coro(self, coro: Any, timeout: Optional[float] = None) -> Any:
        if self._loop is None or self._loop.is_closed():
            raise RuntimeError("BLE event loop is closed")
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout or (self.timeout + 5.0))

    def _connect(self) -> None:
        if not HAS_BLEAK or BleakClient is None or BleakScanner is None:
            raise RuntimeError(
                "BLE transport requires 'bleak'. Install it with: pip install bleak"
            )

        self._loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _loop_runner() -> None:
            assert self._loop is not None
            asyncio.set_event_loop(self._loop)
            ready.set()
            self._loop.run_forever()

        self._thread = threading.Thread(target=_loop_runner, name="spectra-nivona-ble", daemon=True)
        self._thread.start()
        ready.wait(timeout=3.0)

        try:
            self._run_coro(self._async_connect(), timeout=self.timeout + 12.0)
            self.is_open = True
        except Exception:
            self.close()
            raise

    def _on_notify(self, _sender: Any, data: bytearray) -> None:
        self._rx_buf.extend(data)
        if self._rx_event is None:
            return
        if self._expected_len > 0:
            if len(self._rx_buf) >= self._expected_len or (
                len(self._rx_buf) == 4 and self._rx_buf[1:2] in (b"A", b"N")
            ):
                self._rx_event.set()
        elif self._rx_buf.endswith(b"E") and len(self._rx_buf) >= 4:
            self._rx_event.set()

    async def _async_connect(self) -> None:
        self._rx_event = asyncio.Event()
        dev = await BleakScanner.find_device_by_address(self.address, timeout=min(self.timeout, 6.0))
        target = dev if dev is not None else self.address
        self._client = BleakClient(target, timeout=self.timeout)
        await self._client.connect()

        # Best-effort read of standard Device Information Service (180A)
        for key, uuid in (
            ("manufacturer", NIVONA_BLE_DIS_MANUFACTURER),
            ("model", NIVONA_BLE_DIS_MODEL),
            ("firmware_rev", NIVONA_BLE_DIS_FW_REV),
            ("software_rev", NIVONA_BLE_DIS_SW_REV),
        ):
            try:
                raw = await self._client.read_gatt_char(uuid)
                self.device_info[key] = raw.decode("ascii", errors="ignore").strip("\x00 ")
            except Exception:
                pass

        # Subscribe to AD02 notifications; auto-pair (Just-Works) if authentication is required
        try:
            await asyncio.wait_for(
                self._client.start_notify(NIVONA_BLE_CHAR_NOTIFY, self._on_notify),
                timeout=4.0,
            )
        except Exception:
            try:
                await asyncio.wait_for(self._client.pair(), timeout=10.0)
            except Exception:
                pass
            await asyncio.wait_for(
                self._client.start_notify(NIVONA_BLE_CHAR_NOTIFY, self._on_notify),
                timeout=5.0,
            )

    async def _async_xfer(
        self,
        cmd: bytes,
        payload: bytes = b"",
        use_session: bool = True,
        encrypt: bool = True,
        expected_len: int = 0,
        timeout: float = 2.5,
    ) -> Tuple[Optional[bytes], Optional[bytes], bool]:
        if self._client is None or not self._client.is_connected:
            return None, None, False
        assert self._rx_event is not None
        sk = (self.session_key or b"") if use_session else b""
        frame = build_ble_frame(cmd, payload, session_key=sk, encrypt=encrypt)
        self._rx_buf.clear()
        self._rx_event.clear()
        self._expected_len = expected_len
        await self._client.write_gatt_char(NIVONA_BLE_CHAR_WRITE, frame, response=True)
        try:
            await asyncio.wait_for(self._rx_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return None, bytes(self._rx_buf) if self._rx_buf else None, False
        return parse_ble_frame(bytes(self._rx_buf), encrypted=encrypt)

    def xfer(
        self,
        cmd: bytes,
        payload: bytes = b"",
        use_session: bool = True,
        encrypt: bool = True,
        expected_len: int = 0,
        timeout: float = 2.5,
    ) -> Tuple[Optional[bytes], Optional[bytes], bool]:
        """Thread-safe synchronous BLE H* request/response exchange."""
        with self._io_lock:
            return self._run_coro(
                self._async_xfer(
                    cmd=cmd,
                    payload=payload,
                    use_session=use_session,
                    encrypt=encrypt,
                    expected_len=expected_len,
                    timeout=timeout,
                ),
                timeout=timeout + 2.0,
            )

    def ble_session_setup(self, force: bool = False) -> Optional[bytes]:
        """Perform encrypted HU session setup and cache the 2-byte session key."""
        if self.session_key and not force:
            return self.session_key
        seed = os.urandom(4)
        payload = seed + derive_hu_verifier(seed, 0, 4)
        cmd, body, ok = self.xfer(
            b"HU", payload, use_session=False, encrypt=True, expected_len=13, timeout=3.0
        )
        if not ok or cmd != b"HU" or not body or len(body) != 8:
            return None
        if body[0:4] != seed:
            return None
        expected_verifier = derive_hu_verifier(body, 0, 6)
        if body[6:8] != expected_verifier:
            return None
        self.session_key = bytes(body[4:6])
        return self.session_key

    def ble_read_version(self) -> Optional[str]:
        """Read 11-byte software/platform version via HV (e.g. '0573D022D12')."""
        if not self.ble_session_setup():
            return None
        cmd, body, ok = self.xfer(b"HV", b"", use_session=True, encrypt=True, expected_len=16)
        if ok and cmd == b"HV" and body:
            return body.decode("ascii", errors="ignore").strip("\x00 ")
        return None

    def ble_read_process_status(self) -> Optional[Dict[str, Any]]:
        """Read live machine process state via HX."""
        if not self.ble_session_setup():
            return None
        cmd, body, ok = self.xfer(b"HX", b"", use_session=True, encrypt=True, expected_len=13)
        if ok and cmd == b"HX" and body and len(body) >= 8:
            return decode_hx_status(body)
        return None

    def ble_ping(self) -> Optional[bytes]:
        """Send plain Hp liveness ping (returns 24-byte payload)."""
        cmd, body, ok = self.xfer(b"Hp", b"\x00\x00", use_session=False, encrypt=False, expected_len=29)
        if ok and cmd == b"Hp" and body:
            return body
        return None

    def ble_read_register(self, reg_id: int) -> Optional[int]:
        """Read a signed 32-bit numeric register via HR."""
        if not self.ble_session_setup():
            return None
        cmd, body, ok = self.xfer(
            b"HR", struct.pack(">H", reg_id), use_session=True, encrypt=True, expected_len=11
        )
        if ok and cmd == b"HR" and body and len(body) == 6:
            r_echo, val = struct.unpack(">Hi", body)
            if r_echo == reg_id:
                return val
        return None

    def ble_read_string(self, reg_id: int) -> Optional[str]:
        """Read a 64-byte string register via HA."""
        if not self.ble_session_setup():
            return None
        cmd, body, ok = self.xfer(
            b"HA", struct.pack(">H", reg_id), use_session=True, encrypt=True, expected_len=71
        )
        if ok and cmd == b"HA" and body and len(body) >= 2:
            r_echo = struct.unpack(">H", body[:2])[0]
            if r_echo == reg_id:
                return body[2:].rstrip(b"\x00").decode("ascii", errors="ignore").strip()
        return None

    def close(self) -> None:
        self.is_open = False
        self.session_key = None
        if self._client is not None and self._loop is not None and not self._loop.is_closed():
            try:
                async def _disc() -> None:
                    if self._client.is_connected:
                        await self._client.disconnect()
                self._run_coro(_disc(), timeout=4.0)
            except Exception:
                pass
        self._client = None
        if self._loop is not None and not self._loop.is_closed():
            try:
                self._loop.call_soon_threadsafe(self._loop.stop)
            except Exception:
                pass
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        if self._loop is not None and not self._loop.is_closed():
            try:
                self._loop.close()
            except Exception:
                pass
        self._loop = None
        self._thread = None


# ---------------------------------------------------------------------------
# Mock BLE Connection (Offline Demo & Unit Tests — SIM-RANDOM serial only)
# ---------------------------------------------------------------------------

class MockNivonaBleConnection:
    """
    Wire-accurate offline simulator of a Nivona EF573 BLE H* peripheral.
    Uses clearly marked SIM-RANDOM placeholder identifiers (never real serials).
    """

    def __init__(self, address: str = "DEMO"):
        self.address = address
        self.port_name = f"ble://{address}"
        self.is_ble = True
        self.is_demo = True
        self.is_open = True
        self.vendor = "nivona"
        self.adapter_type = "Bluetooth Low Energy (BLE Demo)"
        self.wire_mode = "nivona_ble"
        self.session_key: Optional[bytes] = None
        self.device_info = {
            "manufacturer": "EF",
            "model": "EF-BTLE",
            "firmware_rev": "386",
            "software_rev": "EF_1.00R4__386",
        }
        self._registers: Dict[int, int] = {
            # Beverages
            200: 1420,  # espresso
            201: 310,   # coffee
            202: 245,   # lungo
            203: 18,    # americano
            204: 412,   # cappuccino
            205: 289,   # latte macchiato
            206: 64,    # warm milk
            207: 41,    # hot water
            208: 12,    # my coffee
            209: 155,   # steam
            210: 9,     # ground coffee
            # Intakes
            211: 2715,  # 1 cup
            212: 20,    # 2 cups
            213: 2764,  # total
            # Maintenance
            214: 14,    # times cleaned
            215: 8,     # frother cleanings
            216: 4120,  # flushed
            217: 340,   # frother rinses
            218: 4,     # filter rinses
            219: 6,     # filter replacements
            220: 11,    # descalings
            221: 3,     # app deliveries
            # Care progress
            600: 42, 601: 0,
            610: 18, 611: 0,
            620: 55, 621: 0,
            640: 25, 641: 0,
            # Settings
            101: 2, 102: 1, 103: 1, 104: 9, 105: 1, 106: 1,
            # System fault counters (HR 500..504 == EF573 EEPROM 0x01C4..0x01C8)
            500: 0, 501: 2, 502: 5, 503: 0, 504: 0,
        }
        self._strings: Dict[int, str] = {
            1: "0573D022D12",
            2: "NICR-758-SIM---",
            3: "758573SIMRANDOM-----",
            4: "SIM-RANDOM-PCB",
        }

    def handle_wire_frame(self, raw_tx: bytes, encrypted: bool = True) -> bytes:
        """Process a raw BLE H* request frame and return the exact wire reply frame."""
        cmd, body, ok = parse_ble_frame(raw_tx, encrypted=encrypted)
        if not ok or cmd is None or body is None:
            return b"SN\xb1E"
        if cmd == b"HU":
            if len(body) != 6 or body[4:6] != derive_hu_verifier(body, 0, 4):
                return b"SN\xb1E"
            sk = b"\x27\xb7"
            resp_prefix = body[0:4] + sk
            resp_body = resp_prefix + derive_hu_verifier(resp_prefix, 0, 6)
            return build_ble_frame(b"HU", resp_body, session_key=b"", encrypt=True)
        if cmd == b"Hp":
            return build_ble_frame(
                b"Hp", b"12345678901234567890\x01\x02\x03\x04", session_key=b"", encrypt=False
            )
        # All post-HU frames carry a 2-byte session key prefix
        if len(body) < 2:
            return b"SN\xb1E"
        payload = body[2:]
        if cmd == b"HV":
            return build_ble_frame(b"HV", self._strings[1].encode("ascii"), encrypt=True)
        if cmd == b"HX":
            return build_ble_frame(b"HX", struct.pack(">hhhh", 8, 0, 0, 0), encrypt=True)
        if cmd == b"HR" and len(payload) == 2:
            reg = struct.unpack(">H", payload)[0]
            if reg not in self._registers:
                return b"SN\xb1E"
            return build_ble_frame(b"HR", struct.pack(">Hi", reg, self._registers[reg]), encrypt=True)
        if cmd == b"HA" and len(payload) == 2:
            reg = struct.unpack(">H", payload)[0]
            if reg not in self._strings:
                return b"SN\xb1E"
            s_bytes = self._strings[reg].encode("ascii")[:64].ljust(64, b"\x00")
            return build_ble_frame(b"HA", struct.pack(">H", reg) + s_bytes, encrypt=True)
        return b"SN\xb1E"

    def xfer(
        self,
        cmd: bytes,
        payload: bytes = b"",
        use_session: bool = True,
        encrypt: bool = True,
        expected_len: int = 0,
        timeout: float = 2.5,
    ) -> Tuple[Optional[bytes], Optional[bytes], bool]:
        sk = (self.session_key or b"") if use_session else b""
        tx = build_ble_frame(cmd, payload, session_key=sk, encrypt=encrypt)
        rx = self.handle_wire_frame(tx, encrypted=encrypt)
        return parse_ble_frame(rx, encrypted=encrypt)

    def ble_session_setup(self, force: bool = False) -> Optional[bytes]:
        if self.session_key and not force:
            return self.session_key
        seed = b"\xFA\x48\xD1\x7B"
        cmd, body, ok = self.xfer(
            b"HU", seed + derive_hu_verifier(seed, 0, 4), use_session=False, encrypt=True
        )
        if ok and cmd == b"HU" and body and len(body) == 8:
            if body[0:4] == seed and body[6:8] == derive_hu_verifier(body, 0, 6):
                self.session_key = bytes(body[4:6])
                return self.session_key
        return None

    def ble_read_version(self) -> Optional[str]:
        if not self.ble_session_setup():
            return None
        cmd, body, ok = self.xfer(b"HV", b"", use_session=True, encrypt=True)
        return body.decode("ascii", errors="ignore").strip("\x00 ") if (ok and cmd == b"HV" and body) else None

    def ble_read_process_status(self) -> Optional[Dict[str, Any]]:
        if not self.ble_session_setup():
            return None
        cmd, body, ok = self.xfer(b"HX", b"", use_session=True, encrypt=True)
        return decode_hx_status(body) if (ok and cmd == b"HX" and body) else None

    def ble_ping(self) -> Optional[bytes]:
        cmd, body, ok = self.xfer(b"Hp", b"\x00\x00", use_session=False, encrypt=False)
        return body if (ok and cmd == b"Hp" and body) else None

    def ble_read_register(self, reg_id: int) -> Optional[int]:
        if not self.ble_session_setup():
            return None
        cmd, body, ok = self.xfer(b"HR", struct.pack(">H", reg_id), use_session=True, encrypt=True)
        if ok and cmd == b"HR" and body and len(body) == 6:
            r_echo, val = struct.unpack(">Hi", body)
            if r_echo == reg_id:
                return val
        return None

    def ble_read_string(self, reg_id: int) -> Optional[str]:
        if not self.ble_session_setup():
            return None
        cmd, body, ok = self.xfer(b"HA", struct.pack(">H", reg_id), use_session=True, encrypt=True)
        if ok and cmd == b"HA" and body and len(body) >= 2:
            r_echo = struct.unpack(">H", body[:2])[0]
            if r_echo == reg_id:
                return body[2:].rstrip(b"\x00").decode("ascii", errors="ignore").strip()
        return None

    def close(self) -> None:
        self.is_open = False
        self.session_key = None


def ble_query_readonly(conn: Any, raw_cmd: str) -> Dict[str, Any]:
    """
    Execute a strictly read-only Eugster BLE H* diagnostic command:
      HV | HX | Hp | HR <reg_id> | HA <reg_id>
    Refuses all write/brew/reset commands (HW, HB, HE, HN, HZ).
    """
    text = (raw_cmd or "").strip()
    if not text:
        return {"ok": False, "error": "Empty BLE command"}
    parts = text.split()
    verb = parts[0].upper()
    if verb in _FORBIDDEN_BLE_CMDS:
        return {
            "ok": False,
            "error": f"Refused write/action BLE command '{verb}'. Only read-only H* commands (HV, HX, Hp, HR, HA) are permitted.",
        }
    if verb not in _SAFE_BLE_CMDS:
        return {
            "ok": False,
            "error": f"Unsupported BLE command '{verb}'. Allowed read-only commands: HV, HX, Hp, HR <reg>, HA <reg>.",
        }

    if verb == "HV":
        val = conn.ble_read_version()
        return {"ok": val is not None, "cmd": "HV", "value": val}
    if verb == "HX":
        st = conn.ble_read_process_status()
        return {"ok": st is not None, "cmd": "HX", "value": st}
    if verb == "HP":
        raw = conn.ble_ping()
        return {"ok": raw is not None, "cmd": "Hp", "value": raw.hex().upper() if raw else None}
    if verb in ("HR", "HA"):
        if len(parts) < 2:
            return {"ok": False, "error": f"{verb} requires a numeric register ID (e.g. '{verb} 200')."}
        try:
            reg_id = int(parts[1], 0)
        except ValueError:
            return {"ok": False, "error": f"Invalid register ID '{parts[1]}'."}
        if not (0 <= reg_id <= 65535):
            return {"ok": False, "error": "Register ID must be in range 0..65535."}
        val = conn.ble_read_register(reg_id) if verb == "HR" else conn.ble_read_string(reg_id)
        return {"ok": val is not None, "cmd": f"{verb} {reg_id}", "register": reg_id, "value": val}
    return {"ok": False, "error": "Unhandled BLE command"}
