#!/usr/bin/env python3
"""
SPECTRA - Nivona Serial Multi-Family Catalog & EEPROM Decoders
Handles optional 21-family Nivona serial catalog loading (nivona_serial_catalog.json, dev-only),
EF family ID normalization, EEPROM page selection, error-log decoding, and
EF573 fallback block decoding.
"""

import json
from pathlib import Path
import re
import struct
import sys
from typing import Any, Dict, List, Optional


# Known Nivona CafeRomatica Model Codes
NIVONA_MODEL_CATALOG = {
    "0253": "Nivona CafeRomatica 79x Series (EF253)",
    "0254": "Nivona CafeRomatica 920 / 930 (EF254)",
    "0500": "Nivona CafeRomatica 520 / 530",
    "0507": "Nivona CafeRomatica 506 / 507 / 508 (EF507)",
    "0520": "Nivona CafeRomatica 520",
    "0530": "Nivona CafeRomatica 530",
    "0550": "Nivona CafeRomatica 550",
    "0560": "Nivona CafeRomatica 560",
    "0568": "Nivona CafeRomatica 1030 / 1040 (EF568)",
    "0571": "Nivona CafeRomatica 520 / 626 / 646 (EF571)",
    "0573": "Nivona CafeRomatica 7xx Series (EF573)",
    "0646": "Nivona CafeRomatica 646",
    "0656": "Nivona CafeRomatica 656",
    "0660": "Nivona CafeRomatica 660",
    "0666": "Nivona CafeRomatica 730 / 750 / 770 (EF666)",
    "0670": "Nivona CafeRomatica 670",
    "0680": "Nivona CafeRomatica 680",
    "0691": "Nivona CafeRomatica 830 / 845 / 855 / 877 (EF691)",
    "0692": "Nivona CafeRomatica 838 / 848 / 858 (EF692)",
    "0697": "Nivona CafeRomatica 660 / 670 / 680 (EF697)",
    "0698": "Nivona CafeRomatica 960 / 970 (EF698)",
    "0709": "Nivona CafeRomatica 820 / 821 / 823 / 825 (EF709)",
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
    "0820": "Nivona CafeRomatica 820",
    "0821": "Nivona CafeRomatica 821",
    "0823": "Nivona CafeRomatica 823",
    "0825": "Nivona CafeRomatica 825",
    "0830": "Nivona CafeRomatica 830",
    "0831": "Nivona CafeRomatica 831",
    "0841": "Nivona CafeRomatica 841",
    "0842": "Nivona CafeRomatica 842",
    "0845": "Nivona CafeRomatica 845",
    "0858": "Nivona CafeRomatica 858",
    "0859": "Nivona CafeRomatica 859",
    "0877": "Nivona CafeRomatica 877",
    "0920": "Nivona CafeRomatica 920",
    "0930": "Nivona CafeRomatica 930",
    "0960": "Nivona CafeRomatica 960",
    "0970": "Nivona CafeRomatica 970",
    "1030": "Nivona CafeRomatica 1030",
    "1040": "Nivona NIVO 810x / 811x (EF1040)",
    "1085": "Nivona CafeRomatica 550 / 560 (EF1085)",
    "1086": "Nivona CafeRomatica 690 / 695 (EF1086)",
    "1101": "Nivona CUBE 401 (EF1101)",
    "1109": "Nivona NIVO 9101 / 9103 (EF1109)",
    "1187": "Nivona NIVO 8x01 / 8111 Pro (EF1187)",
    "1190": "Nivona NIVO 7000 / 710x (EF1190)",
    "EF1040": "Nivona NIVO 8101 / 8103 (EF1040)",
    "8101": "Nivona NIVO 8101",
    "8103": "Nivona NIVO 8103",
}

# Nivona Error Codes (OEM specification)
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


def parse_nivona_ef573_eeprom_block1(block1: bytes) -> Dict[str, Any]:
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
            "coffee": u32(0x70),           # Nivona: "white coffee"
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


# ============================================================================
# Dynamic Multi-Family Nivona Serial Catalog (21 EF Families, optional dev-only JSON)
# ============================================================================

_NIVONA_SERIAL_CATALOG_CACHE: Optional[Dict[str, Any]] = None
_LAST_SYNCED_CACHE: Optional[Dict[str, Any]] = None
_NIVONA_SERIAL_CATALOG_PATH = Path(__file__).resolve().with_name("nivona_serial_catalog.json")


def _load_nivona_serial_catalog() -> Dict[str, Any]:
    """Load optional 21-family Nivona serial catalog JSON; returns {} if absent."""
    global _NIVONA_SERIAL_CATALOG_CACHE, _LAST_SYNCED_CACHE
    # Preserve compatibility with callers/tests that override drivers.nivona.driver._NIVONA_SERIAL_CATALOG_CACHE
    drv_mod = sys.modules.get("drivers.nivona.driver")
    if drv_mod is not None and hasattr(drv_mod, "_NIVONA_SERIAL_CATALOG_CACHE"):
        drv_cache = getattr(drv_mod, "_NIVONA_SERIAL_CATALOG_CACHE")
        if drv_cache is not _LAST_SYNCED_CACHE:
            if drv_cache is not None:
                return drv_cache
            _NIVONA_SERIAL_CATALOG_CACHE = None

    if _NIVONA_SERIAL_CATALOG_CACHE is not None:
        return _NIVONA_SERIAL_CATALOG_CACHE

    loaded: Dict[str, Any] = {}
    try:
        if _NIVONA_SERIAL_CATALOG_PATH.is_file():
            data = json.loads(_NIVONA_SERIAL_CATALOG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("families"), dict):
                loaded = data
    except Exception:
        pass

    _NIVONA_SERIAL_CATALOG_CACHE = loaded
    _LAST_SYNCED_CACHE = loaded
    if drv_mod is not None and hasattr(drv_mod, "_NIVONA_SERIAL_CATALOG_CACHE"):
        setattr(drv_mod, "_NIVONA_SERIAL_CATALOG_CACHE", loaded)
    return _NIVONA_SERIAL_CATALOG_CACHE


def normalize_nivona_family_id(machine_type: str) -> str:
    """Normalize 'EF709', '709', '0709', or full SVE '0253C025A25' to 4-digit key '0709'."""
    s = str(machine_type or "").strip().upper()
    m = re.match(r"^(?:EF)?(\d{3,4})", s)
    if not m:
        return ""
    return m.group(1).zfill(4)


def get_nivona_family_profile(machine_type: str, sw_pkg: str = "") -> Optional[Dict[str, Any]]:
    """Return Nivona serial catalog profile for a 4-digit EF family (with optional SW override)."""
    cat = _load_nivona_serial_catalog()
    families = cat.get("families") or {}
    ef_id = normalize_nivona_family_id(machine_type)
    if not ef_id or ef_id not in families:
        return None
    base = families[ef_id]
    sw_overrides = base.get("sw_overrides") or {}
    if sw_pkg and sw_pkg in sw_overrides:
        merged = dict(base)
        merged["eeprom"] = sw_overrides[sw_pkg]
        return merged
    return base


def _read_int_field(buf: bytes, offset: int, size: int, endian: str = "le") -> Optional[int]:
    """Read an unsigned 1/2/4-byte integer from buf at offset, or None if out of bounds."""
    if offset < 0 or size not in (1, 2, 4) or offset + size > len(buf):
        return None
    if size == 1:
        return buf[offset]
    fmt = ("<" if endian != "be" else ">") + ("H" if size == 2 else "I")
    return struct.unpack_from(fmt, buf, offset)[0]


def nivona_required_eeprom_pages(profile: Dict[str, Any]) -> List[int]:
    """Return sorted unique 256-byte EEPROM page indices required to decode a family profile."""
    ee = profile.get("eeprom") or {}
    pages = set()

    def _add_span(off: int, sz: int) -> None:
        if off >= 0 and sz > 0:
            for p in range(off // 256, (off + sz - 1) // 256 + 1):
                pages.add(p)

    for list_key in ("beverages", "maintenance", "maintenance_progress", "faults"):
        for item in ee.get(list_key) or []:
            _add_span(int(item.get("offset", -1)), int(item.get("size", 0)))
    for dict_key in ("intakes", "settings"):
        for item in (ee.get(dict_key) or {}).values():
            _add_span(int(item.get("offset", -1)), int(item.get("size", 0)))
    err_log = ee.get("error_log")
    if isinstance(err_log, dict):
        _add_span(int(err_log.get("offset", -1)), int(err_log.get("length", 0)))

    return sorted(pages)


def parse_nivona_error_log_struct(
    raw: bytes,
    error_map: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Decode Nivona serial `keyError_Strukt` 10-byte timestamped error records:
    u16 LE error_id, u16 LE value, u8 day, u8 month, u8 year-2000, u8 hour, u8 minute, u8 second.
    Stops at error_id == 0 and returns entries sorted newest-first.
    """
    if not raw or len(raw) < 10:
        return []
    entries: List[Dict[str, Any]] = []
    emap = error_map or {}
    for off in range(0, len(raw) - (len(raw) % 10), 10):
        err_id, val, day, month, yr, hour, minute, sec = struct.unpack_from("<HHBBBBBB", raw, off)
        if err_id == 0 or err_id == 0xFFFF:
            break
        if month == 0 or month > 12 or day == 0 or day > 31 or hour > 23 or minute > 59 or sec > 59:
            continue
        meta = emap.get(str(err_id)) or NIVONA_ERROR_CODES.get(err_id) or {}
        name = meta.get("name") or f"Nivona Error {err_id}"
        factor = float(meta.get("factor", 1.0) or 1.0)
        scaled_val = round(val * factor, 2) if factor != 1.0 else val
        year = 2000 + yr
        ts = f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{sec:02d}"
        entries.append({
            "error_id": err_id,
            "name": name,
            "value": scaled_val,
            "raw_value": val,
            "timestamp": ts,
            "sort_key": (year, month, day, hour, minute, sec),
        })
    entries.sort(key=lambda e: e["sort_key"], reverse=True)
    for e in entries:
        e.pop("sort_key", None)
    return entries


def parse_nivona_eeprom_with_profile(
    eeprom_bytes: bytes,
    profile: Dict[str, Any],
) -> Dict[str, Any]:
    """Decode multi-page Nivona serial EEPROM bytes using a catalog family profile."""
    ee = profile.get("eeprom") or {}
    beverages: List[Dict[str, Any]] = []
    for item in ee.get("beverages") or []:
        val = _read_int_field(eeprom_bytes, int(item["offset"]), int(item["size"]), item.get("endian", "le"))
        if val is not None:
            beverages.append({
                "key": item["key"],
                "label": item["label"],
                "category": item.get("category", "Coffee"),
                "count": val,
            })

    intakes: Dict[str, int] = {}
    for key, spec in (ee.get("intakes") or {}).items():
        val = _read_int_field(eeprom_bytes, int(spec["offset"]), int(spec["size"]), spec.get("endian", "le"))
        if val is not None:
            intakes[key] = val

    maintenance: List[Dict[str, Any]] = []
    for item in ee.get("maintenance") or []:
        val = _read_int_field(eeprom_bytes, int(item["offset"]), int(item["size"]), item.get("endian", "le"))
        if val is not None:
            maintenance.append({"key": item["key"], "label": item["label"], "count": val})

    progress: Dict[str, Any] = {}
    for item in ee.get("maintenance_progress") or []:
        raw_val = _read_int_field(eeprom_bytes, int(item["offset"]), int(item["size"]), item.get("endian", "le"))
        if raw_val is None:
            continue
        unit = item.get("unit", "raw")
        factor = float(item.get("factor", 1.0) or 1.0)
        if unit == "%":
            # Scaling factors on raw counters yield either 0..1 fraction (e.g. 1/154000) or 0..100% (e.g. 0.5)
            scaled = raw_val * factor
            pct = scaled * 100.0 if factor < 0.01 else scaled
            progress[item["key"]] = round(min(max(pct, 0.0), 100.0), 1)
        elif unit == "flag":
            progress[item["key"]] = bool(raw_val)
        else:
            progress[item["key"]] = round(raw_val * factor, 1) if factor != 1.0 else raw_val

    faults: Dict[str, int] = {}
    fault_labels: Dict[str, str] = {}
    for item in ee.get("faults") or []:
        val = _read_int_field(eeprom_bytes, int(item["offset"]), int(item["size"]), item.get("endian", "le"))
        if val is not None:
            faults[item["key"]] = val
            fault_labels[item["key"]] = item["label"]

    settings: Dict[str, int] = {}
    for key, spec in (ee.get("settings") or {}).items():
        val = _read_int_field(eeprom_bytes, int(spec["offset"]), int(spec["size"]), spec.get("endian", "le"))
        if val is not None:
            settings[key] = val

    error_log: List[Dict[str, Any]] = []
    el_spec = ee.get("error_log")
    if isinstance(el_spec, dict):
        el_off = int(el_spec.get("offset", -1))
        el_len = int(el_spec.get("length", 0))
        if 0 <= el_off and el_len >= 10 and el_off + el_len <= len(eeprom_bytes):
            error_log = parse_nivona_error_log_struct(
                eeprom_bytes[el_off : el_off + el_len],
                profile.get("error_map"),
            )

    return {
        "beverages": beverages,
        "intakes": intakes,
        "maintenance": maintenance,
        "maintenance_progress": progress,
        "faults": faults,
        "fault_labels": fault_labels,
        "settings": settings,
        "error_log": error_log,
    }
