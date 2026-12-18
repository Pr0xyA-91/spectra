#!/usr/bin/env python3
"""
SPECTRA — Jura Bluetooth Smart Connect (BlueFrog / TT214H) BLE Transport
Supports wireless read-only diagnostics on Jura coffee machines equipped with
a Jura Smart Connect BLE dongle (service 5a401523-ab2e-2548-c435-08c300000710).

Protocol summary:
  - Encryption: Self-inverse per-nibble permutation cipher (BLE S-boxes N1/N2),
    keyed by the 1-byte session key in byte 0 of manufacturer data / ABOUT_MACHINE.
    Decoded payloads always begin with the key byte; encoded writes set byte 0 = key.
  - Heartbeat: Writes encoded (key, 0x7F, 0x80) to P_MODE (5a401529) every 8 s
    to prevent the Smart Connect 20-second idle disconnect.
  - Read-only telemetry:
      * ABOUT_MACHINE (5a401531, plain)  -> article/machine/serial/dates/EF version
      * MACHINE_STATUS (5a401524, enc)   -> live status & maintenance alert bitmask
      * STATISTICS_CMD (5a401533, enc) + STATISTICS_DATA (5a401534, enc) -> 3-byte
        big-endian product counters (block 0 = total, blocks 1..N = per-product)
      * UART_TX / UART_RX (5a401624 / 5a401625) -> optional read-only diagnostic probe

Strictly read-only by design: START_PRODUCT (1525) and BARISTA_MODE (1530) are
never written.
"""

from __future__ import annotations

import asyncio
import re
import struct
import threading
from typing import Any, Dict, List, Optional, Tuple

try:
    from bleak import BleakClient, BleakScanner
    HAS_BLEAK = True
except ImportError:
    BleakClient = None  # type: ignore[assignment]
    BleakScanner = None  # type: ignore[assignment]
    HAS_BLEAK = False


# ---------------------------------------------------------------------------
# Jura Smart Connect BLE GATT UUIDs
# ---------------------------------------------------------------------------
JURA_BLE_SERVICE_DEFAULT = "5a401523-ab2e-2548-c435-08c300000710"
JURA_BLE_SERVICE_UART = "5a401623-ab2e-2548-c435-08c300000710"
JURA_BLE_ADV_SERVICE_SHORT = "00001523-0000-1000-8000-00805f9b34fb"
JURA_BLE_ADV_UART_SHORT = "00001623-0000-1000-8000-00805f9b34fb"
JURA_BLE_MANUFACTURER_ID = 0x00AB  # Ingics / BlueFrog (171)

JURA_BLE_CHAR_MACHINE_STATUS = "5a401524-ab2e-2548-c435-08c300000710"
JURA_BLE_CHAR_PRODUCT_PROGRESS = "5a401527-ab2e-2548-c435-08c300000710"
JURA_BLE_CHAR_P_MODE = "5a401529-ab2e-2548-c435-08c300000710"
JURA_BLE_CHAR_ABOUT_MACHINE = "5a401531-ab2e-2548-c435-08c300000710"
JURA_BLE_CHAR_STATS_CMD = "5a401533-ab2e-2548-c435-08c300000710"
JURA_BLE_CHAR_STATS_DATA = "5a401534-ab2e-2548-c435-08c300000710"
JURA_BLE_CHAR_UART_RX = "5a401624-ab2e-2548-c435-08c300000710"  # read-only RX buffer
JURA_BLE_CHAR_UART_TX = "5a401625-ab2e-2548-c435-08c300000710"  # write-only TX

# BLE BlueFrog nibble-permutation S-boxes (distinct from wired UART '@'-protocol S-boxes)
BLE_SBOX_N1: Tuple[int, ...] = (14, 4, 3, 2, 1, 13, 8, 11, 6, 15, 12, 7, 10, 5, 0, 9)
BLE_SBOX_N2: Tuple[int, ...] = (10, 6, 13, 12, 14, 11, 1, 9, 15, 7, 0, 5, 3, 2, 4, 8)

# Common Jura Smart Connect MACHINE_STATUS bit labels (machine-family dependent;
# raw active bit indices are always preserved for exact model-specific mapping).
JURA_BLE_STATUS_BITS: Dict[int, str] = {
    0: "Insert Drip Tray",
    1: "Fill Water Tank",
    2: "Empty Coffee Grounds Container",
    3: "Empty Drip Tray",
    4: "Fill Coffee Beans",
    5: "Clean Machine",
    6: "Descale Machine",
    7: "Change Water Filter",
    8: "Clean Milk System",
    9: "Close Powder Chute",
    10: "Machine Heating / Busy",
    11: "System Error / Service Required",
}

# Sentinel values used by Jura STATISTICS_DATA for unused/unimplemented product slots
_STAT_SENTINELS = frozenset({0x00FFFF, 0xFFFFFF})

_JURA_BLE_PORT_RE = re.compile(r"^ble://jura:([^\s(]+)", re.IGNORECASE)


def parse_jura_ble_address(port_name: str) -> Optional[str]:
    """Extract BLE address/identifier from a 'ble://jura:<addr> ...' port label."""
    if not isinstance(port_name, str):
        return None
    m = _JURA_BLE_PORT_RE.match(port_name.strip())
    return m.group(1) if m else None


# ---------------------------------------------------------------------------
# Pure-Python BLE Cipher & Payload Decoders
# ---------------------------------------------------------------------------

def _ble_shuffle(data_nib: int, nib_count: int, key_hi: int, key_lo: int) -> int:
    i5 = (nib_count >> 4) & 0xFF
    t1 = BLE_SBOX_N1[((data_nib + nib_count + key_hi) & 0xFF) % 16]
    t2 = BLE_SBOX_N2[((t1 + key_lo + i5 - nib_count - key_hi) & 0xFF) % 16]
    t3 = BLE_SBOX_N1[((t2 + key_hi + nib_count - key_lo - i5) & 0xFF) % 16]
    return ((t3 - nib_count - key_hi) & 0xFF) % 16


def jura_ble_crypt(data: bytes, key: int) -> bytes:
    """Self-inverse per-nibble cipher used by Jura Smart Connect BLE characteristics."""
    key = key & 0xFF
    key_hi = key >> 4
    key_lo = key & 0x0F
    out = bytearray(len(data))
    nib_count = 0
    for idx, b in enumerate(data):
        hi = _ble_shuffle(b >> 4, nib_count, key_hi, key_lo)
        nib_count += 1
        lo = _ble_shuffle(b & 0x0F, nib_count, key_hi, key_lo)
        nib_count += 1
        out[idx] = (hi << 4) | lo
    return bytes(out)


def encode_jura_ble_payload(payload: bytes, key: int, inject_key_byte: bool = True) -> bytes:
    """
    Encode a payload for writing to an encrypted Jura Smart Connect BLE characteristic.
    When inject_key_byte=True (default), byte 0 is set to `key` before encrypting.
    """
    if not payload:
        return b""
    buf = bytearray(payload)
    if inject_key_byte:
        buf[0] = key & 0xFF
    return jura_ble_crypt(bytes(buf), key)


def decode_jura_ble_payload(encrypted: bytes, key: int, verify_key_byte: bool = True) -> Optional[bytes]:
    """
    Decode bytes read from an encrypted Jura Smart Connect BLE characteristic.
    If verify_key_byte=True, returns None when decoded[0] != (key & 0xFF).
    """
    if not encrypted:
        return None
    dec = jura_ble_crypt(encrypted, key)
    if verify_key_byte and dec[0] != (key & 0xFF):
        return None
    return dec


def build_heartbeat_payload(key: int) -> bytes:
    """Build the 3-byte encoded P_MODE heartbeat payload: enc(key || 7F 80)."""
    return encode_jura_ble_payload(b"\x00\x7f\x80", key, inject_key_byte=True)


def parse_jura_ble_date(raw_u16: int) -> Optional[str]:
    """Decode packed 16-bit Jura production date -> 'YYYY-MM-DD' or None if zero/invalid."""
    if raw_u16 == 0:
        return None
    year = ((raw_u16 & 0xFE00) >> 9) + 1990
    month = (raw_u16 & 0x01E0) >> 5
    day = raw_u16 & 0x001F
    if not (1990 <= year <= 2117 and 1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def parse_about_machine(raw: bytes) -> Dict[str, Any]:
    """
    Parse unencoded ABOUT_MACHINE (5a401531) or BLE manufacturer advertisement data.
    Base 16-byte header + optional extended version strings starting at byte 27.
    """
    if not raw or len(raw) < 16:
        return {}
    key = raw[0]
    bf_maj = raw[1]
    bf_min = raw[2]
    article_num, machine_num, serial_num, prod_raw, uchi_raw = struct.unpack_from("<HHHHH", raw, 4)
    status_bits = raw[15]

    bf_ver_str = ""
    machine_ver_str = ""
    last_tablet_id: Optional[int] = None

    # Live TT214H BlueFrog firmware (56-byte ABOUT_MACHINE) places ASCII version
    # strings at offsets 28..36 (bf_version) and 36..52 (machine_version), with
    # byte 27 == 0x00 and last_tablet_id at 52..56. Older 55-byte layouts start
    # at offsets 27..35 and 35..51.
    str_offset = 28 if (len(raw) >= 36 and raw[27] == 0 and raw[28] != 0) else 27
    mach_offset = str_offset + 8
    tablet_offset = 52 if len(raw) >= 56 else 51

    if len(raw) >= str_offset + 8:
        bf_ver_str = raw[str_offset:str_offset + 8].split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
    if len(raw) >= mach_offset + 16:
        machine_ver_str = raw[mach_offset:mach_offset + 16].split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
    elif len(raw) > mach_offset:
        machine_ver_str = raw[mach_offset:].split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
    if len(raw) >= tablet_offset + 4:
        last_tablet_id = struct.unpack_from("<I", raw, tablet_offset)[0]

    return {
        "key": key,
        "bf_major": bf_maj,
        "bf_minor": bf_min,
        "bf_version": bf_ver_str or f"{bf_maj}.{bf_min}",
        "article_number": article_num,
        "machine_number": machine_num,
        "serial_number": serial_num,
        "production_date": parse_jura_ble_date(prod_raw),
        "uchi_production_date": parse_jura_ble_date(uchi_raw),
        "status_bits": status_bits,
        "machine_version": machine_ver_str,
        "last_tablet_id": last_tablet_id,
    }


def _gs1_check_digit(digits: str) -> int:
    """Compute GS1 GTIN check digit (standard 3/1 weights from rightmost digit)."""
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        total += int(ch) * (3 if idx % 2 == 0 else 1)
    return (10 - (total % 10)) % 10


def format_jura_ble_identity(about: Dict[str, Any]) -> Dict[str, Any]:
    """
    Derive standard Jura 14-digit GS1 AI(21) serial number and EAN-Code from
    parsed ABOUT_MACHINE metadata, matching wired Jura EEPROM decoding:
      - serial_number: YYYYMMDD + 6-digit zero-padded machine_number (appliance number)
      - serial_number_word: raw 16-bit internal series/batch word (bytes 8..9)
      - ean_code: (01)07610917{article:05d}{chk}(21){serial_number}
    """
    art_num = about.get("article_number")
    machine_num = about.get("machine_number")
    serial_word = about.get("serial_number")
    prod_date = about.get("production_date")

    valid_art = isinstance(art_num, int) and 0 < art_num < 0xFFFF
    valid_machine_num = isinstance(machine_num, int) and 0 < machine_num < 0xFFFF

    date_prefix = ""
    if (
        isinstance(prod_date, str)
        and len(prod_date) == 10
        and prod_date[4] == "-"
        and prod_date[7] == "-"
    ):
        compact = prod_date.replace("-", "")
        if compact.isdigit():
            date_prefix = compact

    if date_prefix and valid_machine_num:
        full_serial = f"{date_prefix}{machine_num:06d}"
        serial_read_status = "ok"
    elif valid_machine_num:
        full_serial = f"{machine_num:06d}"
        serial_read_status = "partial"
    else:
        full_serial = "N/A"
        serial_read_status = "failed"

    ean_code = "N/A"
    if valid_art and full_serial != "N/A":
        base_ean = f"07610917{art_num:05d}"
        gtin14 = f"{base_ean}{_gs1_check_digit(base_ean)}"
        ean_code = f"(01){gtin14}(21){full_serial}"

    return {
        "article_number": str(art_num) if valid_art else None,
        "machine_number": machine_num if valid_machine_num else None,
        "serial_number": full_serial,
        "serial_read_status": serial_read_status,
        "serial_number_word": serial_word if isinstance(serial_word, int) else None,
        "ean_code": ean_code,
        "production_date": prod_date,
        "uchi_production_date": about.get("uchi_production_date"),
    }


def parse_machine_status(
    decrypted: bytes,
    profile_alerts: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Parse decrypted MACHINE_STATUS (5a401524) bytes.
    Byte 0 is the verified key byte; bytes 1..8 (bits 0..63) hold machine alert
    bitflags matching profiles_db alert bit definitions. Trailing bytes beyond
    byte 8 (e.g., byte 19 = 0x08/0x09 on BlueFrog TT214H) are dongle/link state
    flags and are preserved separately without triggering false warnings.
    """
    if not decrypted or len(decrypted) < 2:
        return {
            "active_bits": [],
            "alerts": [],
            "readiness": "Unknown",
            "raw_status_hex": "",
            "dongle_state_byte": None,
        }
    status_bytes = decrypted[1:]
    # Only bytes 0..7 of status_bytes (bits 0..63) are machine alert bits.
    alert_bytes = status_bytes[:8]
    dongle_state_byte = status_bytes[-1] if len(status_bytes) > 8 else None

    profile_map: Dict[int, Dict[str, Any]] = {}
    if isinstance(profile_alerts, list):
        for entry in profile_alerts:
            if isinstance(entry, dict) and entry.get("bit") is not None:
                try:
                    profile_map[int(entry["bit"])] = entry
                except (ValueError, TypeError):
                    pass

    active_bits: List[int] = []
    for byte_idx, val in enumerate(alert_bytes):
        for bit in range(8):
            if val & (1 << bit):
                active_bits.append(byte_idx * 8 + bit)

    alerts: List[Dict[str, Any]] = []
    for bit_idx in active_bits:
        p_entry = profile_map.get(bit_idx)
        if p_entry:
            label = str(p_entry.get("name") or f"Status Bit {bit_idx}")
            blocking = bool(p_entry.get("blocking", False))
        else:
            label = JURA_BLE_STATUS_BITS.get(bit_idx, f"Status Bit {bit_idx}")
            blocking = bit_idx in (0, 1, 2, 3, 4, 9, 11)
        alerts.append({
            "name": label,
            "bit": bit_idx,
            "details": f"Jura BLE MACHINE_STATUS bit {bit_idx} active",
            "blocking": blocking,
            "level": "WARNING" if blocking else "INFO",
        })

    blocking_alerts = [a for a in alerts if a.get("blocking")]
    if blocking_alerts:
        readiness = blocking_alerts[0]["name"]
    elif alerts:
        readiness = alerts[0]["name"]
    else:
        readiness = "Ready"
    return {
        "active_bits": active_bits,
        "alerts": alerts,
        "readiness": readiness,
        "raw_status_hex": status_bytes.hex().upper(),
        "dongle_state_byte": dongle_state_byte,
    }


def parse_maintenance_counters(decrypted: bytes, names: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """
    Parse decrypted STATISTICS_DATA for mode 0x0004 (maintenance cycle counters).
    Each slot is a 2-byte big-endian unsigned integer (>H), ordered according to
    the machine profile's `maintenance_counters` list.
    """
    if not decrypted or len(decrypted) < 2:
        return []
    default_names = ["Cleaning", "FilterChange", "Decalc", "CappuRinse", "CoffeeRinse", "CappuClean"]
    labels = list(names) if names else default_names
    out: List[Dict[str, Any]] = []
    for idx, label in enumerate(labels):
        off = idx * 2
        if off + 2 > len(decrypted):
            break
        val = struct.unpack_from(">H", decrypted, off)[0]
        if val == 0xFFFF:
            continue
        out.append({"name": label, "count": int(val)})
    return out


def parse_maintenance_percentages(decrypted: bytes, names: Optional[List[str]] = None) -> Dict[str, Optional[int]]:
    """
    Parse decrypted STATISTICS_DATA for mode 0x0008 (maintenance wear percentages).
    Each slot is a 1-byte unsigned integer (0..100, where 0=fresh and 100=due/red;
    0xFF = inactive/N/A).
    """
    if not decrypted:
        return {}
    default_names = ["Cleaning", "FilterChange", "Decalc"]
    labels = list(names) if names else default_names
    out: Dict[str, Optional[int]] = {}
    for idx, label in enumerate(labels):
        if idx >= len(decrypted):
            break
        val = decrypted[idx]
        out[label] = None if val == 0xFF else int(val)
    return out


def parse_statistics_data(decrypted: bytes) -> Dict[str, Any]:
    """
    Parse decrypted STATISTICS_DATA (5a401534) payload into 3-byte big-endian counters.
    Block 0 is the total product counter; blocks 1..N map product_code -> count.
    Sentinel values (0x00FFFF / 0xFFFFFF) indicate unused product slots and are skipped.
    """
    if not decrypted or len(decrypted) < 3:
        return {"total_products": 0, "product_counts": {}, "raw_blocks": []}

    blocks: List[int] = []
    for offset in range(0, len(decrypted) - (len(decrypted) % 3), 3):
        val = (decrypted[offset] << 16) | (decrypted[offset + 1] << 8) | decrypted[offset + 2]
        blocks.append(val)

    total = blocks[0] if blocks and blocks[0] not in _STAT_SENTINELS else 0
    product_counts: Dict[int, int] = {}
    for code_idx in range(1, len(blocks)):
        v = blocks[code_idx]
        if v not in _STAT_SENTINELS:
            product_counts[code_idx] = v

    return {
        "total_products": total,
        "product_counts": product_counts,
        "raw_blocks": blocks,
    }


def scan_jura_ble_devices(timeout: float = 4.0) -> List[Dict[str, str]]:
    """
    Scan for nearby Jura Smart Connect / BlueFrog BLE dongles advertising
    service 5a401523-ab2e-2548-c435-08c300000710 or BlueFrog/TT214H name.
    Returns [] gracefully if bleak or Bluetooth is unavailable.
    """
    if not HAS_BLEAK or BleakScanner is None:
        return []

    async def _scan() -> List[Dict[str, str]]:
        found: List[Dict[str, str]] = []
        devices = await BleakScanner.discover(timeout=timeout, return_adv=True)
        for addr, (dev, adv) in devices.items():
            uuids = [u.lower() for u in (adv.service_uuids or [])]
            mfr_data = adv.manufacturer_data or {}
            name = (dev.name or adv.local_name or "").strip()
            name_low = name.lower()
            is_jura = (
                JURA_BLE_SERVICE_DEFAULT in uuids
                or JURA_BLE_ADV_SERVICE_SHORT in uuids
                or JURA_BLE_MANUFACTURER_ID in mfr_data
                or "bluefrog" in name_low
                or "tt214h" in name_low
                or "smart connect" in name_low
            )
            if not is_jura:
                continue
            label = name or "Jura Smart Connect"
            found.append({
                "address": addr,
                "name": label,
                "port": f"ble://jura:{addr} ({label})",
                "rssi": str(getattr(adv, "rssi", "")),
            })
        return found

    try:
        return asyncio.run(_scan())
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Synchronous Bleak-backed Jura Smart Connect BLE Connection
# ---------------------------------------------------------------------------

class JuraBleConnection:
    """
    Synchronous wrapper over bleak for Jura Smart Connect BLE diagnostics.
    Maintains a private asyncio event loop thread and an 8-second P_MODE
    heartbeat task so the dongle stays connected past its 20-second idle timeout.
    """

    def __init__(self, address: str, timeout: float = 10.0, heartbeat_interval: float = 5.0):
        self.address = address.strip()
        self.port_name = f"ble://jura:{self.address}"
        self.timeout = timeout
        self.heartbeat_interval = heartbeat_interval
        self.is_ble = True
        self.is_jura_ble = True
        self.is_demo = False
        self.is_open = False
        self.vendor = "jura"
        self.adapter_type = "Jura Smart Connect (BLE)"
        self.wire_mode = "jura_ble"
        self.session_key: Optional[int] = None
        self.about_info: Dict[str, Any] = {}

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._client: Any = None
        self._hb_task: Any = None
        self._gatt_lock: Optional[asyncio.Lock] = None
        self._last_heartbeat_ts: float = 0.0
        self._io_lock = threading.Lock()

        self._connect()

    def _run_coro(self, coro: Any, timeout: Optional[float] = None) -> Any:
        if self._loop is None or self._loop.is_closed():
            raise RuntimeError("Jura BLE event loop is closed")
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result(timeout=timeout or (self.timeout + 5.0))

    def _connect(self) -> None:
        if not HAS_BLEAK or BleakClient is None or BleakScanner is None:
            raise RuntimeError(
                "Jura BLE transport requires 'bleak'. Install it with: pip install bleak"
            )

        self._loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _loop_runner() -> None:
            assert self._loop is not None
            asyncio.set_event_loop(self._loop)
            ready.set()
            self._loop.run_forever()

        self._thread = threading.Thread(target=_loop_runner, name="spectra-jura-ble", daemon=True)
        self._thread.start()
        ready.wait(timeout=3.0)

        try:
            self._run_coro(self._async_connect(), timeout=self.timeout * 2.0 + 15.0)
            self.is_open = True
        except Exception:
            self.close()
            raise

    async def _async_connect(self) -> None:
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            dev = await BleakScanner.find_device_by_address(self.address, timeout=min(self.timeout, 6.0))
            target = dev if dev is not None else self.address
            client = BleakClient(target, timeout=self.timeout)
            try:
                await client.connect()
                await asyncio.sleep(0.25)
                # Read ABOUT_MACHINE (plain, unencoded) to extract session key & machine metadata.
                # BlueFrog TT214H can transiently return GATT UNLIKELY_ERROR (14) right after a
                # previous disconnect; retry the GATT read before reconnecting.
                raw_about = None
                for read_try in range(3):
                    try:
                        raw_about = await client.read_gatt_char(JURA_BLE_CHAR_ABOUT_MACHINE)
                        break
                    except Exception as read_err:
                        if read_try == 2:
                            raise read_err
                        await asyncio.sleep(0.6)
                assert raw_about is not None
                self._client = client
                self.about_info = parse_about_machine(bytes(raw_about))
                if "key" in self.about_info:
                    self.session_key = int(self.about_info["key"]) & 0xFF
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                try:
                    if client.is_connected:
                        await client.disconnect()
                except Exception:
                    pass
                if attempt < 2:
                    await asyncio.sleep(1.5)
        if last_exc is not None:
            raise last_exc

        # Send immediate heartbeat & start periodic keepalive task
        self._gatt_lock = asyncio.Lock()
        if self.session_key is not None:
            try:
                await self._client.write_gatt_char(
                    JURA_BLE_CHAR_P_MODE,
                    build_heartbeat_payload(self.session_key),
                    response=True,
                )
                self._last_heartbeat_ts = asyncio.get_running_loop().time()
            except Exception:
                pass
            self._hb_task = asyncio.create_task(self._heartbeat_loop())

    async def _send_heartbeat_unlocked(self) -> None:
        if self._client is None or not self._client.is_connected or self.session_key is None:
            return
        try:
            await self._client.write_gatt_char(
                JURA_BLE_CHAR_P_MODE,
                build_heartbeat_payload(self.session_key),
                response=True,
            )
            self._last_heartbeat_ts = asyncio.get_running_loop().time()
        except Exception:
            pass

    async def _heartbeat_loop(self) -> None:
        try:
            while self._client is not None and self._client.is_connected and self.session_key is not None:
                await asyncio.sleep(self.heartbeat_interval)
                if self._client is None or not self._client.is_connected:
                    break
                # Serialize with active GATT stats transactions so P_MODE writes
                # never interrupt an in-flight BlueFrog UART STATISTICS_CMD read.
                if self._gatt_lock is not None:
                    async with self._gatt_lock:
                        now = asyncio.get_running_loop().time()
                        if now - self._last_heartbeat_ts >= max(self.heartbeat_interval - 1.0, 2.0):
                            await self._send_heartbeat_unlocked()
                else:
                    await self._send_heartbeat_unlocked()
        except asyncio.CancelledError:
            pass

    def jura_ble_read_about(self) -> Dict[str, Any]:
        """Read and parse unencoded ABOUT_MACHINE characteristic (5a401531)."""
        with self._io_lock:
            async def _read() -> Dict[str, Any]:
                if self._gatt_lock is not None:
                    async with self._gatt_lock:
                        raw = await self._client.read_gatt_char(JURA_BLE_CHAR_ABOUT_MACHINE)
                else:
                    raw = await self._client.read_gatt_char(JURA_BLE_CHAR_ABOUT_MACHINE)
                info = parse_about_machine(bytes(raw))
                if "key" in info:
                    self.session_key = int(info["key"]) & 0xFF
                self.about_info = info
                return info
            return self._run_coro(_read(), timeout=8.0)

    def jura_ble_read_status(
        self,
        profile_alerts: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Read and decrypt MACHINE_STATUS characteristic (5a401524)."""
        if self.session_key is None:
            self.jura_ble_read_about()
        if self.session_key is None:
            return None
        key = self.session_key
        with self._io_lock:
            async def _read() -> Optional[Dict[str, Any]]:
                if self._gatt_lock is not None:
                    async with self._gatt_lock:
                        raw = await self._client.read_gatt_char(JURA_BLE_CHAR_MACHINE_STATUS)
                else:
                    raw = await self._client.read_gatt_char(JURA_BLE_CHAR_MACHINE_STATUS)
                dec = decode_jura_ble_payload(bytes(raw), key, verify_key_byte=True)
                return parse_machine_status(dec, profile_alerts=profile_alerts) if dec is not None else None
            return self._run_coro(_read(), timeout=8.0)

    def jura_ble_read_statistics_raw(
        self,
        mode: int = 0x0001,
        product_mask: int = 0xFFFF,
        timeout: float = 24.0,
        poll_interval: float = 0.35,
        retries: int = 2,
    ) -> Optional[bytes]:
        """
        Request a statistics block via STATISTICS_CMD (5a401533), poll until the
        Smart Connect dongle signals completion (ack_dec[0] == 0x0E) or error
        (0x0F), and return the decrypted STATISTICS_DATA (5a401534) bytes.
          mode=0x0001 -> lifetime product counters (3-byte BE blocks)
          mode=0x0004 -> maintenance cycle counters (2-byte BE u16)
          mode=0x0008 -> maintenance remaining percentages (1-byte u8, 0xFF=N/A)
          mode=0x0010 -> daily counters (model-dependent; returns 0x0F if unsupported)
        """
        if self.session_key is None:
            self.jura_ble_read_about()
        if self.session_key is None:
            return None
        key = self.session_key
        expected_mode = mode & 0xFF
        cmd_plain = struct.pack(">BHH", 0x00, mode & 0xFFFF, product_mask & 0xFFFF)
        cmd_enc = encode_jura_ble_payload(cmd_plain, key, inject_key_byte=True)
        max_attempts = max(1, int(retries))

        with self._io_lock:
            async def _read_once() -> Optional[bytes]:
                # Refresh P_MODE keepalive right before starting STATISTICS_CMD so
                # the BlueFrog idle watchdog never expires while _gatt_lock is held.
                if hasattr(self, "_send_heartbeat_unlocked"):
                    await self._send_heartbeat_unlocked()
                    await asyncio.sleep(0.1)
                await self._client.write_gatt_char(JURA_BLE_CHAR_STATS_CMD, cmd_enc, response=True)
                loop = asyncio.get_running_loop()
                deadline = loop.time() + max(timeout, 1.0)
                consecutive_read_errs = 0
                while loop.time() < deadline:
                    await asyncio.sleep(max(poll_interval, 0.1))
                    # Keep the 10-second BlueFrog P_MODE watchdog alive if a stats read
                    # takes longer than ~4s (e.g. older Jura mainboards like WE6 take 12-16s).
                    if (
                        hasattr(self, "_send_heartbeat_unlocked")
                        and loop.time() - getattr(self, "_last_heartbeat_ts", 0.0) >= 4.0
                    ):
                        await self._send_heartbeat_unlocked()
                    try:
                        ack_raw = await self._client.read_gatt_char(JURA_BLE_CHAR_STATS_CMD)
                        consecutive_read_errs = 0
                    except Exception:
                        consecutive_read_errs += 1
                        if consecutive_read_errs >= 3:
                            return None
                        await asyncio.sleep(0.3)
                        continue
                    ack_dec = decode_jura_ble_payload(bytes(ack_raw), key, verify_key_byte=False)
                    if not ack_dec:
                        continue
                    # Ignore stale completion/error ACKs left over from a previous mode
                    if ack_dec[0] in (0x0E, 0x0F) and len(ack_dec) >= 2 and ack_dec[1] != expected_mode:
                        continue
                    if ack_dec[0] == 0x0F:
                        return None
                    if ack_dec[0] == 0x0E:
                        break
                    if ack_dec[0] != key:
                        break
                else:
                    return None

                # Refresh keepalive before reading the 200-byte STATS_DATA buffer
                # (which itself takes ~2.5s over BLE) and allow a brief settle pause
                # so BlueFrog TT214H doesn't return transient ATT UNLIKELY_ERROR (14).
                if (
                    hasattr(self, "_send_heartbeat_unlocked")
                    and loop.time() - getattr(self, "_last_heartbeat_ts", 0.0) >= 4.0
                ):
                    await self._send_heartbeat_unlocked()
                await asyncio.sleep(0.15)
                for data_try in range(3):
                    try:
                        data_raw = await self._client.read_gatt_char(JURA_BLE_CHAR_STATS_DATA)
                        return decode_jura_ble_payload(bytes(data_raw), key, verify_key_byte=False)
                    except Exception:
                        if data_try == 2:
                            return None
                        await asyncio.sleep(0.3)
                return None

            async def _read_with_retries() -> Optional[bytes]:
                for attempt in range(max_attempts):
                    if attempt > 0:
                        await asyncio.sleep(0.4)
                    try:
                        if self._gatt_lock is not None:
                            async with self._gatt_lock:
                                res = await _read_once()
                        else:
                            res = await _read_once()
                    except Exception:
                        res = None
                    if res is not None:
                        return res
                return None

            return self._run_coro(
                _read_with_retries(),
                timeout=(max(timeout, 1.0) + 4.0) * max_attempts + 4.0,
            )

    def jura_ble_read_statistics(
        self,
        mode: int = 0x0001,
        product_mask: int = 0xFFFF,
        wait_sec: float = 24.0,
    ) -> Optional[Dict[str, Any]]:
        """Request and parse product statistics (mode 0x0001 lifetime or 0x0010 daily)."""
        data_dec = self.jura_ble_read_statistics_raw(
            mode=mode,
            product_mask=product_mask,
            timeout=max(wait_sec, 2.0),
        )
        return parse_statistics_data(data_dec) if data_dec is not None else None

    def jura_ble_read_maintenance(
        self,
        counter_names: Optional[List[str]] = None,
        percent_names: Optional[List[str]] = None,
        timeout: float = 24.0,
    ) -> List[Dict[str, Any]]:
        """
        Read maintenance cycle counters (mode 0x0004) and remaining percentages
        (mode 0x0008), merged into [{name, count, percent}] entries.
        """
        cnt_dec = self.jura_ble_read_statistics_raw(mode=0x0004, product_mask=0xFFFF, timeout=timeout)
        counters = parse_maintenance_counters(cnt_dec, names=counter_names) if cnt_dec else []
        pct_dec = self.jura_ble_read_statistics_raw(mode=0x0008, product_mask=0xFFFF, timeout=timeout)
        pcts = parse_maintenance_percentages(pct_dec, names=percent_names) if pct_dec else {}

        merged: List[Dict[str, Any]] = []
        seen = set()
        for item in counters:
            name = item["name"]
            seen.add(name)
            merged.append({
                "name": name,
                "count": item["count"],
                "percent": pcts.get(name),
            })
        for name, pct in pcts.items():
            if name not in seen and pct is not None:
                merged.append({"name": name, "count": 0, "percent": pct})
        return merged

    def jura_ble_uart_probe(self, ascii_cmd: str, timeout: float = 2.0) -> Optional[bytes]:
        """
        Optional read-only diagnostic probe over UART_TX (5a401625) / UART_RX (5a401624).
        Refuses any write/destructive command prefix. Returns None if the dongle
        does not permit UART_TX writes.
        """
        cmd_up = (ascii_cmd or "").strip().upper()
        if not cmd_up or any(cmd_up.startswith(p) for p in ("WE:", "WT:", "DA:", "FA:", "AN:", "@TW:")):
            return None
        if self.session_key is None:
            return None
        key = self.session_key
        payload = bytes([key]) + (ascii_cmd.strip() + "\r\n").encode("ascii", errors="ignore")
        enc = jura_ble_crypt(payload, key)

        with self._io_lock:
            async def _probe() -> Optional[bytes]:
                try:
                    await self._client.write_gatt_char(JURA_BLE_CHAR_UART_TX, enc, response=True)
                    await asyncio.sleep(min(max(timeout, 0.2), 1.0))
                    rx_raw = await self._client.read_gatt_char(JURA_BLE_CHAR_UART_RX)
                    return jura_ble_crypt(bytes(rx_raw), key) if rx_raw else None
                except Exception:
                    return None
            return self._run_coro(_probe(), timeout=timeout + 4.0)

    def close(self) -> None:
        self.is_open = False
        if self._hb_task is not None and self._loop is not None and not self._loop.is_closed():
            try:
                self._loop.call_soon_threadsafe(self._hb_task.cancel)
            except Exception:
                pass
        self._hb_task = None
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
# Mock Jura Smart Connect BLE Connection (Offline Demo & Unit Tests)
# ---------------------------------------------------------------------------

class MockJuraBleConnection:
    """
    Wire-accurate offline simulator of a Jura Smart Connect (BlueFrog) BLE dongle.
    Uses clearly marked SIM-RANDOM placeholder values (never real serials).
    """

    def __init__(self, address: str = "DEMO", key: int = 0x2A):
        self.address = address
        self.port_name = f"ble://jura:{address}"
        self.is_ble = True
        self.is_jura_ble = True
        self.is_demo = True
        self.is_open = True
        self.vendor = "jura"
        self.adapter_type = "Jura Smart Connect (BLE Demo)"
        self.wire_mode = "jura_ble"
        self.session_key: int = key & 0xFF
        self._about_raw = self._build_mock_about(self.session_key)
        self.about_info = parse_about_machine(self._about_raw)

    @staticmethod
    def _build_mock_about(key: int) -> bytes:
        # 56-byte ABOUT_MACHINE payload matching live TT214H BlueFrog layout
        buf = bytearray(56)
        buf[0] = key & 0xFF
        buf[1] = 5  # bfMajVer
        buf[2] = 8  # bfMinVer
        # prod_date: 2023-06-15 -> ((33 << 9) | (6 << 5) | 15) = 0x42CF
        prod_date = ((2023 - 1990) << 9) | (6 << 5) | 15
        struct.pack_into("<HHHHH", buf, 4, 15382, 536, 9999, prod_date, prod_date)
        buf[15] = 0xC0
        bf_ver = b"V05.08F\x00"
        mach_ver = b"EF536M V02.01".ljust(16, b"\x00")
        buf[28:36] = bf_ver[:8]
        buf[36:52] = mach_ver[:16]
        return bytes(buf)

    def jura_ble_read_about(self) -> Dict[str, Any]:
        self.about_info = parse_about_machine(self._about_raw)
        return dict(self.about_info)

    def jura_ble_read_status(
        self,
        profile_alerts: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        # Simulate encrypted 20-byte MACHINE_STATUS round-trip (ready + trailing dongle state 0x08)
        payload = bytearray(20)
        payload[19] = 0x08
        enc = encode_jura_ble_payload(bytes(payload), self.session_key)
        dec = decode_jura_ble_payload(enc, self.session_key)
        assert dec is not None
        return parse_machine_status(dec, profile_alerts=profile_alerts)

    def jura_ble_read_statistics(
        self,
        mode: int = 0x0001,
        product_mask: int = 0xFFFF,
        wait_sec: float = 0.0,
    ) -> Dict[str, Any]:
        # Simulate encrypted STATISTICS_DATA round-trip (3-byte big-endian blocks)
        blocks = [
            1248,     # 0: total products
            410,      # 1: espresso
            520,      # 2: coffee
            195,      # 3: cappuccino
            0x00FFFF, # 4: unused sentinel
            88,       # 5: latte macchiato
            35,       # 6: hot water
        ]
        raw_plain = b"".join(
            bytes([(v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF]) for v in blocks
        )
        enc = jura_ble_crypt(raw_plain, self.session_key)
        dec = decode_jura_ble_payload(enc, self.session_key, verify_key_byte=False)
        assert dec is not None
        return parse_statistics_data(dec)

    def jura_ble_read_maintenance(
        self,
        counter_names: Optional[List[str]] = None,
        percent_names: Optional[List[str]] = None,
        timeout: float = 0.0,
    ) -> List[Dict[str, Any]]:
        cnt_raw = struct.pack(">6H", 12, 8, 3, 210, 1450, 19)
        pct_raw = bytes([85, 0xFF, 60])
        counters = parse_maintenance_counters(cnt_raw, names=counter_names)
        pcts = parse_maintenance_percentages(pct_raw, names=percent_names)
        return [
            {"name": c["name"], "count": c["count"], "percent": pcts.get(c["name"])}
            for c in counters
        ]

    def jura_ble_uart_probe(self, ascii_cmd: str, timeout: float = 1.0) -> Optional[bytes]:
        cmd_up = (ascii_cmd or "").strip().upper()
        if not cmd_up or any(cmd_up.startswith(p) for p in ("WE:", "WT:", "DA:", "FA:", "AN:", "@TW:")):
            return None
        if cmd_up == "TY:":
            return b"ty:EF536M V02.01\r\n"
        return None

    def close(self) -> None:
        self.is_open = False
