#!/usr/bin/env python3
"""
Universal EEPROM Register CSV Exporter (SPECTRA Contrib)
Part of SPECTRA — Universal Hardware Telemetry & Logic Board Diagnostics

Combines any offline EEPROM memory dump (SPECTRA capture bundle JSON, offset
patch JSON, or plain-text `ADDR: WORD ...` hex dump) with register metadata
from the matching `docs/models/*.json` machine specification and universal
platform registers, producing an annotated CSV ready for spreadsheet analysis.

Works across any connected or captured machine without hardcoded model files:
  - Auto-resolves the machine specification from `--spec`, `--ef`, `--article`,
    capture JSON `identity`, or directly from EEPROM words `0x007E`/`0x007F`
    (hardware article number).
  - Masks machine-identifying registers (`0x0030`–`0x0032`: machine number,
    serial batch, production date) to `----` / blank decimal by default so
    exported CSVs are safe to share publicly (pass `--include-identity` to
    retain raw values locally).

Usage:
    python3 contrib/export_register_csv.py dump.txt
    python3 contrib/export_register_csv.py spectra_capture_GIGA_6.json -o registers.csv
    python3 contrib/export_register_csv.py dump.txt --ef EF631M --delimiter ","
"""

import argparse
import csv
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import profiles_db
from drivers.nivona.driver import parse_nivona_ef573_eeprom_block1
from spectra_stats import decoders as _decoders


def _decode_article_from_words(hi_w: int, lo_w: int) -> Optional[str]:
    fn = getattr(_decoders, "decode_hw_article", None)
    if callable(fn):
        return fn({0x7E: hi_w, 0x7F: lo_w})
    if hi_w in (0, 0xFFFF) or lo_w == 0xFFFF:
        return None
    hi_b = (hi_w >> 8) if (hi_w & 0xFF00) else (hi_w & 0xFF)
    lo_b = (lo_w >> 8) if (lo_w & 0xFF00) else (lo_w & 0xFF)
    if hi_b <= 0:
        return None
    cand = (hi_b << 8) | lo_b
    return str(cand) if 10000 <= cand <= 99999 else None

IDENTITY_REGISTERS: Dict[int, str] = {
    0x0030: "Machine number (redacted)",
    0x0031: "Serial batch (redacted)",
    0x0032: "Production date (redacted)",
}

# Non-beverage platform registers shared across 4-digit Jura logic boards
PLATFORM_FALLBACK_REGISTERS: Dict[int, Tuple[str, str, str, str]] = {
    0x0028: ("Fault_Latch_Bitmask", "diagnostics", "bitmask", "Non-volatile hardware fault latch bitfield"),
    0x0029: ("Machine_Options", "config", "bitmask", "Non-volatile machine feature and filter flags"),
    0x0040: ("BU_Upper_Limit", "calibration", "ticks", "Brew Unit mechanical top travel limit encoder ticks"),
    0x0041: ("BU_Mill_Target", "calibration", "ticks", "Brew Unit ground coffee intake / grinder target ticks"),
    0x007E: ("Article_Word_High", "identity", "ascii", "Hardware article number ASCII high word"),
    0x007F: ("Article_Word_Low", "identity", "ascii", "Hardware article number ASCII low word"),
    0x00C3: ("Water_Hardness", "config", "dH", "Configured water hardness (high byte)"),
    0x00DA: ("SPDL_Country", "identity", "ascii", "Destination market ISO country code"),
    0x00DB: ("SPDL_Date_Download", "identity", "date", "Firmware flash download date bitfield"),
    0x00DC: ("SPDL_Date_Language", "identity", "date", "Language string table flash date bitfield"),
    0x0103: ("Ceramic_Valve_Sensor_Errors", "diagnostics", "errors", "Lifetime ceramic valve sensor error count"),
    0x01B0: ("Error_Counters_01B0", "diagnostics", "errors", "Encoder & thermoblock NTC error counters"),
    0x01B1: ("Error_Counters_01B1", "diagnostics", "errors", "NTC open-circuit & brew unit position error counters"),
    0x01B2: ("Error_Counters_01B2", "diagnostics", "errors", "Brew unit init & descaling interruption counters"),
    0x01B3: ("Error_Counters_01B3", "diagnostics", "errors", "Secondary heater / relay & thermal cutoff counters"),
    0x01B4: ("Error_Counters_01B4", "diagnostics", "errors", "Flowmeter intake & rinse timeout counters"),
    0x01B5: ("Error_Counters_01B5", "diagnostics", "errors", "Heater element & ceramic valve timeout counters"),
    0x01B6: ("Error_Counters_01B6", "diagnostics", "errors", "Multiway valve init & position fault counters"),
}

_HEX_WORD_RE = re.compile(r"^[0-9A-Fa-f]{1,4}$")

# Verified Nivona EF573 (Type 0573) EEPROM Block 1 (abs 0x0100..0x01FF) decoded fields.
# Tuple: (rel_offset, width_label, width_bytes, dotted_key, category, unit, description)
_EF573_BLOCK1_FIELDS: List[Tuple[int, str, int, str, str, str, str]] = [
    (0x64, "u8", 1, "grinding_corr_s1_pct", "config", "%", "Grinding correction S1"),
    (0x65, "u8", 1, "grinding_corr_s12_pct", "config", "%", "Grinding correction S1/S2"),
    (0x66, "u8", 1, "grinding_corr_s3_pct", "config", "%", "Grinding correction S3"),
    (0x67, "u8", 1, "water_hardness", "config", "level", "Configured water hardness level"),
    (0x6C, "u32_le", 4, "beverages.espresso", "counters", "preparations", "Espresso counter"),
    (0x70, "u32_le", 4, "beverages.coffee", "counters", "preparations", "Coffee (white coffee) counter"),
    (0x74, "u32_le", 4, "beverages.coffee_lungo", "counters", "preparations", "Coffee Lungo counter"),
    (0x78, "u32_le", 4, "beverages.americano", "counters", "preparations", "Americano counter"),
    (0x7C, "u32_le", 4, "beverages.cappuccino", "counters", "preparations", "Cappuccino counter"),
    (0x80, "u32_le", 4, "beverages.latte_macchiato", "counters", "preparations", "Latte Macchiato counter"),
    (0x84, "u32_le", 4, "beverages.warm_milk", "counters", "preparations", "Warm Milk counter"),
    (0x88, "u32_le", 4, "beverages.hot_water", "counters", "preparations", "Hot Water counter"),
    (0x8C, "u32_le", 4, "beverages.my_coffee", "counters", "preparations", "My Coffee counter"),
    (0x90, "u32_le", 4, "beverages.steam", "counters", "preparations", "Steam counter"),
    (0x94, "u32_le", 4, "beverages.ground_coffee", "counters", "preparations", "Ground Coffee counter"),
    (0x98, "u32_le", 4, "intakes_1_cup", "counters", "preparations", "1-cup beverage intakes"),
    (0x9C, "u32_le", 4, "intakes_2_cups", "counters", "preparations", "2-cup beverage intakes"),
    (0xA0, "u32_le", 4, "intakes_total", "counters", "preparations", "Total beverage intakes"),
    (0xA4, "u32_le", 4, "maintenance.times_cleaned", "maintenance", "cycles", "System cleanings performed"),
    (0xA8, "u32_le", 4, "maintenance.frother_cleanings", "maintenance", "cycles", "Milk frother cleanings performed"),
    (0xAC, "u32_le", 4, "maintenance.times_flushed", "maintenance", "cycles", "System flushes / rinses performed"),
    (0xB0, "u32_le", 4, "maintenance.frother_rinses", "maintenance", "cycles", "Milk frother rinses performed"),
    (0xB4, "u32_le", 4, "maintenance.filter_rinses", "maintenance", "cycles", "Filter rinses performed"),
    (0xB8, "u32_le", 4, "maintenance.filter_replacements", "maintenance", "cycles", "Water filter replacements"),
    (0xBC, "u32_le", 4, "maintenance.times_decalcified", "maintenance", "cycles", "Descaling cycles performed"),
    (0xC0, "u32_le", 4, "maintenance.app_deliveries", "counters", "preparations", "Bluetooth / app-triggered deliveries"),
    (0xC4, "u8", 1, "faults.no_heat", "diagnostics", "errors", "No-heat fault counter"),
    (0xC5, "u8", 1, "faults.ntc", "diagnostics", "errors", "NTC sensor fault counter"),
    (0xC6, "u8", 1, "faults.brew_unit", "diagnostics", "errors", "Brew unit fault counter"),
    (0xC7, "u8", 1, "faults.motor_valve", "diagnostics", "errors", "Motor / ceramic valve fault counter"),
    (0xC8, "u8", 1, "faults.system", "diagnostics", "errors", "System fault counter"),
    (0xCC, "u32_le", 4, "decalc_counter", "maintenance", "cycles", "Descaling progress counter"),
    (0xD0, "u32_le", 4, "since_descale_msg", "maintenance", "cycles", "Cycles since descaling prompt"),
    (0xD6, "u16_le", 2, "cleaning_counter_bu", "maintenance", "cycles", "Brew unit cleaning counter"),
    (0xDC, "u16_le", 2, "cleaning_counter_foamer", "maintenance", "cycles", "Foamer cleaning counter"),
    (0xE4, "u32_le", 4, "filter_qty_ml", "maintenance", "ml", "Filter water quantity processed"),
]


def _parse_word_token(tok: Any) -> Optional[str]:
    """Normalize an EEPROM word (int, hex string, or '----' placeholder) to 4-char uppercase hex or '----'."""
    if tok is None or isinstance(tok, bool):
        return None
    if isinstance(tok, int):
        return f"{tok & 0xFFFF:04X}" if 0 <= tok <= 0xFFFF else None
    s = str(tok).strip()
    if s == "----":
        return "----"
    if s.lower().startswith("0x"):
        s = s[2:]
    if _HEX_WORD_RE.fullmatch(s):
        return f"{int(s, 16):04X}"
    return None


def _parse_addr_key(raw_key: Any) -> Optional[int]:
    if raw_key is None or isinstance(raw_key, bool):
        return None
    if isinstance(raw_key, int):
        return raw_key if 0 <= raw_key <= 0xFFFF else None
    s = str(raw_key).strip()
    if not s:
        return None
    try:
        val = int(s, 16) if (s.lower().startswith("0x") or any(c in "abcdefABCDEF" for c in s) or len(s) in (2, 4)) else int(s, 10)
        return val if 0 <= val <= 0xFFFF else None
    except ValueError:
        return None


def _detect_manufacturer_and_protocol(data: Dict[str, Any]) -> Tuple[str, str, bool]:
    """Detect normalized manufacturer, protocol, and Nivona serial block presence from dump JSON."""
    ident = data.get("identity") if isinstance(data.get("identity"), dict) else {}
    raw_mfr = data.get("manufacturer") or ident.get("manufacturer") or ""
    raw_proto = data.get("protocol") or ident.get("protocol") or ""
    has_nivona_blocks = isinstance(data.get("eeprom_blocks_hex"), dict) and bool(data.get("eeprom_blocks_hex"))

    protocol = str(raw_proto).strip().lower()
    mfr_str = str(raw_mfr).strip()
    if mfr_str and mfr_str.lower() not in ("unknown", "n/a", "none"):
        manufacturer = mfr_str.lower()
    elif protocol == "nivona_serial" or has_nivona_blocks:
        manufacturer = "nivona"
    else:
        manufacturer = "jura"
    return manufacturer, protocol, has_nivona_blocks


def _decode_nivona_blocks(eeprom_blocks_hex: Dict[str, Any]) -> Tuple[Dict[int, str], Optional[bytes]]:
    """Decode 256-byte Nivona serial hex blocks into 16-bit LE words and return Block 1 bytes if present."""
    words: Dict[int, str] = {}
    block1_bytes: Optional[bytes] = None
    for raw_blk_key, raw_hex in eeprom_blocks_hex.items():
        blk_idx = _parse_addr_key(raw_blk_key)
        if blk_idx is None or not isinstance(raw_hex, str):
            continue
        cleaned_hex = "".join(raw_hex.split())
        if len(cleaned_hex) < 2 or len(cleaned_hex) % 2 != 0:
            continue
        try:
            blk_bytes = bytes.fromhex(cleaned_hex)
        except ValueError:
            continue
        if blk_idx == 1:
            block1_bytes = blk_bytes
        usable_len = len(blk_bytes) - (len(blk_bytes) % 2)
        for offset in range(0, usable_len, 2):
            word_addr = (blk_idx * 256 + offset) // 2
            if 0 <= word_addr <= 0xFFFF:
                word_val = blk_bytes[offset] | (blk_bytes[offset + 1] << 8)
                words[word_addr] = f"{word_val:04X}"
    return words, block1_bytes


def _reconstruct_block1_from_words(words: Dict[int, str]) -> Optional[bytes]:
    """Reconstruct Block 1 (abs bytes 0x0100..0x01FF, words 0x0080..0x00FF) from LE words."""
    if not any(0x0080 <= addr <= 0x00FF for addr in words):
        return None
    buf = bytearray(256)
    for word_off in range(128):
        hx = words.get(0x0080 + word_off)
        if not hx or hx == "----":
            continue
        val = int(hx, 16)
        buf[word_off * 2] = val & 0xFF
        buf[word_off * 2 + 1] = (val >> 8) & 0xFF
    return bytes(buf)


def _lookup_nested(mapping: Dict[str, Any], dotted_key: str) -> Any:
    """Resolve a dotted field key (e.g. 'beverages.espresso') from a nested dict."""
    cur: Any = mapping
    for part in dotted_key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _extract_ef573_block1_rows(block1_bytes: bytes) -> List[List[Any]]:
    """Parse Nivona Serial Block 1 via `parse_nivona_ef573_eeprom_block1` into annotated CSV rows."""
    parsed = parse_nivona_ef573_eeprom_block1(block1_bytes)
    if not parsed:
        return []
    rows: List[List[Any]] = []
    for rel_off, width_label, width_bytes, field_key, category, unit, desc in _EF573_BLOCK1_FIELDS:
        val = _lookup_nested(parsed, field_key)
        if val is None or isinstance(val, dict):
            continue
        abs_off = 0x0100 + rel_off
        hex_val = f"{int(val):0{width_bytes * 2}X}"
        rows.append([
            f"B01:0x{rel_off:02X}",
            f"0x{abs_off:04X}",
            width_label,
            hex_val,
            int(val),
            field_key,
            "mapped",
            category,
            unit,
            f"{desc} (Nivona Block 1 +0x{rel_off:02X}, {width_label})",
        ])
    return rows


def _load_dump_payload(dump_path: str) -> Dict[str, Any]:
    """Load EEPROM words, identity hints, manufacturer, protocol, and Nivona serial block data."""
    with open(dump_path, "r", encoding="utf-8-sig") as f:
        raw_text = f.read()

    words: Dict[int, str] = {}
    hints: Dict[str, str] = {}
    manufacturer = "jura"
    protocol = ""
    is_nivona_serial = False
    block1_bytes: Optional[bytes] = None
    stripped = raw_text.lstrip()

    if stripped.startswith("{"):
        data = json.loads(raw_text)
        if isinstance(data, dict):
            manufacturer, protocol, has_nivona_blocks = _detect_manufacturer_and_protocol(data)
            is_nivona_serial = has_nivona_blocks or protocol == "nivona_serial"

            ident = data.get("identity") if isinstance(data.get("identity"), dict) else data
            for k_src, k_dst in (
                ("ef_code", "ef_code"),
                ("article_number", "article_number"),
                ("model_name", "model_name"),
                ("model_family", "model_name"),
            ):
                val = str(ident.get(k_src) or data.get(k_src) or "").strip()
                if val and val.lower() not in ("unknown", "n/a", "none") and k_dst not in hints:
                    hints[k_dst] = val

            raw_map: Optional[Dict[str, Any]] = None
            if isinstance(data.get("eeprom_words"), dict):
                raw_map = data["eeprom_words"]
            elif isinstance(data.get("non_zero_eeprom"), dict):
                raw_map = data["non_zero_eeprom"]
            elif not is_nivona_serial:
                raw_map = data

            if isinstance(raw_map, dict):
                for k, v in raw_map.items():
                    addr = _parse_addr_key(k)
                    word = _parse_word_token(v)
                    if addr is not None and word is not None:
                        words[addr] = word

            if has_nivona_blocks:
                blk_words, block1_bytes = _decode_nivona_blocks(data["eeprom_blocks_hex"])
                for addr, word in blk_words.items():
                    words.setdefault(addr, word)
            elif is_nivona_serial and words:
                block1_bytes = _reconstruct_block1_from_words(words)

        return {
            "words": words,
            "hints": hints,
            "manufacturer": manufacturer,
            "protocol": protocol,
            "is_nivona_serial": is_nivona_serial,
            "block1_bytes": block1_bytes,
        }

    for line in raw_text.splitlines():
        clean = line.strip()
        if not clean or clean.startswith("#"):
            continue
        if ":" not in clean:
            continue
        addr_part, _, rest = clean.partition(":")
        addr_s = addr_part.strip()
        if addr_s.lower().startswith("rt") or not re.fullmatch(r"(?:0x)?[0-9A-Fa-f]{1,4}", addr_s):
            continue
        base_addr = int(addr_s, 16)
        for offset, tok in enumerate(rest.split()):
            word = _parse_word_token(tok)
            if word is not None and 0 <= base_addr + offset <= 0xFFFF:
                words[base_addr + offset] = word

    return {
        "words": words,
        "hints": hints,
        "manufacturer": manufacturer,
        "protocol": protocol,
        "is_nivona_serial": is_nivona_serial,
        "block1_bytes": block1_bytes,
    }


def load_dump_words(dump_path: str) -> Tuple[Dict[int, str], Dict[str, str]]:
    """
    Parse EEPROM words and optional identity hints (`ef_code`, `article_number`, `model_name`)
    from a JSON capture/patch bundle or plain-text hex dump.
    """
    payload = _load_dump_payload(dump_path)
    return payload["words"], payload["hints"]


def resolve_spec_for_words(
    words: Dict[int, str],
    hints: Dict[str, str],
    spec_path: Optional[str] = None,
    ef_code: Optional[str] = None,
    article_number: Optional[str] = None,
    manufacturer: str = "jura",
) -> Optional[Dict[str, Any]]:
    """Resolve the best matching `docs/models/*.json` specification without hardcoding any model."""
    if spec_path:
        with open(spec_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
            return loaded if isinstance(loaded, dict) else None

    # Gate Jura 0x007E/0x007F article decoding and Jura model-spec fallback strictly to Jura dumps.
    if manufacturer.strip().lower() != "jura":
        return None

    ef = str(ef_code or hints.get("ef_code") or "").strip()
    art = str(article_number or hints.get("article_number") or "").strip()

    if not art:
        w7e = words.get(0x007E)
        w7f = words.get(0x007F)
        if w7e and w7f and w7e != "----" and w7f != "----":
            hw_art = _decode_article_from_words(int(w7e, 16), int(w7f, 16))
            if hw_art:
                art = hw_art

    if ef or art:
        try:
            spec = profiles_db.get_model_spec(ef or art, article_number=art or None)
        except TypeError:
            spec = (profiles_db.get_model_spec(art) if art else None) or (profiles_db.get_model_spec(ef) if ef else None)
        if isinstance(spec, dict):
            return spec
    if art:
        spec = profiles_db.get_model_spec(art)
        if isinstance(spec, dict):
            return spec
    model_hint = str(hints.get("model_name") or "").strip()
    if model_hint:
        try:
            prof = profiles_db.find_profile(model_hint, article_number=art or None)
        except TypeError:
            prof = profiles_db.find_profile(model_hint)
        if isinstance(prof, dict) and (prof.get("custom_registers") or prof.get("verified_offsets")):
            return prof
    return None


def _build_register_annotations(
    spec: Optional[Dict[str, Any]],
    manufacturer: str = "jura",
) -> Dict[int, Dict[str, str]]:
    """Merge `custom_registers`, `verified_offsets`, and Jura platform fallback registers."""
    annotations: Dict[int, Dict[str, str]] = {}
    if isinstance(spec, dict):
        vo = spec.get("verified_offsets")
        if isinstance(vo, dict):
            for p in vo.get("products") or []:
                if not isinstance(p, dict):
                    continue
                addr = _parse_addr_key(p.get("addr") if "addr" in p else p.get("addr_hex"))
                name = str(p.get("name") or "").strip()
                if addr is not None and name:
                    annotations[addr] = {
                        "name": name,
                        "status": "mapped",
                        "category": "counters",
                        "unit": "preparations",
                        "description": f"Verified product counter ({name})",
                    }
                dbl_addr = _parse_addr_key(p.get("double_addr") if "double_addr" in p else p.get("double_addr_hex"))
                if dbl_addr is not None and name:
                    annotations[dbl_addr] = {
                        "name": f"2x {name}",
                        "status": "mapped",
                        "category": "counters",
                        "unit": "preparations",
                        "description": f"Verified double-cup product counter (2x {name})",
                    }
            for m in vo.get("maintenance") or []:
                if not isinstance(m, dict):
                    continue
                addr = _parse_addr_key(m.get("addr") if "addr" in m else m.get("addr_hex"))
                name = str(m.get("name") or "").strip()
                if addr is not None and name:
                    annotations[addr] = {
                        "name": name,
                        "status": "mapped",
                        "category": "maintenance",
                        "unit": "cycles",
                        "description": f"Verified maintenance counter ({name})",
                    }
            for mp in vo.get("maintenance_pct") or []:
                if not isinstance(mp, dict):
                    continue
                addr = _parse_addr_key(mp.get("addr") if "addr" in mp else mp.get("addr_hex"))
                name = str(mp.get("name") or "").strip()
                byte_pos = str(mp.get("byte") or "word").strip()
                if addr is not None and name and addr not in annotations:
                    annotations[addr] = {
                        "name": f"{name} (%)",
                        "status": "mapped",
                        "category": "maintenance",
                        "unit": "%",
                        "description": f"Verified maintenance status percentage ({byte_pos})",
                    }

        custom_regs = spec.get("custom_registers")
        if isinstance(custom_regs, dict):
            for raw_k, meta in custom_regs.items():
                addr = _parse_addr_key(raw_k)
                if addr is None or not isinstance(meta, dict):
                    continue
                raw_name = str(meta.get("name") or "").strip()
                if raw_name.startswith("Unmapped_0x"):
                    continue
                existing = annotations.get(addr, {})
                annotations[addr] = {
                    "name": raw_name or existing.get("name", ""),
                    "status": str(meta.get("status") or existing.get("status") or ("mapped" if raw_name else "")).strip(),
                    "category": str(meta.get("category") or existing.get("category") or "").strip(),
                    "unit": str(meta.get("unit") or existing.get("unit") or "").strip(),
                    "description": str(meta.get("description") or existing.get("description") or "").strip(),
                }

    if manufacturer.strip().lower() == "jura":
        for addr, (fb_name, fb_cat, fb_unit, fb_desc) in PLATFORM_FALLBACK_REGISTERS.items():
            if addr not in annotations:
                annotations[addr] = {
                    "name": fb_name,
                    "status": "platform",
                    "category": fb_cat,
                    "unit": fb_unit,
                    "description": fb_desc,
                }

    return annotations


def export_register_csv(
    dump_path: str,
    output_path: Optional[str] = None,
    spec_path: Optional[str] = None,
    ef_code: Optional[str] = None,
    article_number: Optional[str] = None,
    include_identity: bool = False,
    delimiter: str = ";",
) -> Tuple[str, int, Optional[Dict[str, Any]]]:
    """Export an annotated EEPROM register CSV from `dump_path` and return `(output_path, word_count, matched_spec)`."""
    payload = _load_dump_payload(dump_path)
    words: Dict[int, str] = payload["words"]
    hints: Dict[str, str] = payload["hints"]
    manufacturer: str = payload["manufacturer"]
    is_nivona_serial: bool = bool(payload["is_nivona_serial"])
    block1_bytes: Optional[bytes] = payload["block1_bytes"]
    is_jura = manufacturer.strip().lower() == "jura"

    if not words and not (is_nivona_serial and block1_bytes):
        raise ValueError(f"No EEPROM words found in {dump_path}")

    spec = resolve_spec_for_words(
        words,
        hints,
        spec_path=spec_path,
        ef_code=ef_code,
        article_number=article_number,
        manufacturer=manufacturer,
    )
    annotations = _build_register_annotations(spec, manufacturer=manufacturer)

    if not output_path:
        stem, _ = os.path.splitext(dump_path)
        output_path = f"{stem}_registers.csv"

    with open(output_path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=delimiter)
        if is_nivona_serial:
            writer.writerow(["Address", "ByteOffset", "Width", "Hex", "Decimal", "Name", "Status", "Category", "Unit", "Description"])
            if block1_bytes is not None:
                for row in _extract_ef573_block1_rows(block1_bytes):
                    writer.writerow(row)
        else:
            writer.writerow(["Address", "Hex", "Decimal", "Name", "Status", "Category", "Unit", "Description"])

        for addr in sorted(words):
            hx = words[addr]
            is_identity = is_jura and (addr in IDENTITY_REGISTERS)
            if is_identity and not include_identity:
                hx = "----"
                dec: Any = ""
            else:
                dec = "" if hx == "----" else int(hx, 16)

            meta = annotations.get(addr, {})
            if is_identity and not include_identity:
                name = IDENTITY_REGISTERS[addr]
                status = "redacted"
                category = "identity"
                unit = ""
                desc = "Redacted machine-specific serial / production identifier"
            else:
                name = meta.get("name", "")
                status = meta.get("status", "")
                if not status:
                    status = "blank" if dec == 0 else "unknown"
                category = meta.get("category", "") or (status if status in ("unknown", "blank") else "")
                unit = meta.get("unit", "")
                desc = meta.get("description", "")

            if is_nivona_serial:
                writer.writerow([f"0x{addr:04X}", f"0x{addr * 2:04X}", "u16_le", hx, dec, name, status, category, unit, desc])
            else:
                writer.writerow([f"0x{addr:04X}", hx, dec, name, status, category, unit, desc])

    return output_path, len(words), spec


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export any SPECTRA EEPROM dump or capture bundle to an annotated register CSV."
    )
    parser.add_argument("dump", help="Path to EEPROM hex dump (.txt) or SPECTRA capture/patch (.json)")
    parser.add_argument("-o", "--output", help="Output CSV file path (default: <dump>_registers.csv)")
    parser.add_argument("--spec", help="Optional explicit docs/models/*.json specification path")
    parser.add_argument("--ef", help="Optional EF firmware code hint (e.g. EF566M, EF631M)")
    parser.add_argument("--article", help="Optional 5-digit hardware article number hint (e.g. 15310, 13765)")
    parser.add_argument(
        "--include-identity",
        action="store_true",
        help="Include raw 0x0030-0x0032 machine number / serial / production date words instead of masking them",
    )
    parser.add_argument(
        "--delimiter",
        default=";",
        help="CSV column delimiter (default ';' for European Excel compatibility; pass ',' for standard CSV)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    out_path, count, spec = export_register_csv(
        args.dump,
        output_path=args.output,
        spec_path=args.spec,
        ef_code=args.ef,
        article_number=args.article,
        include_identity=args.include_identity,
        delimiter=args.delimiter,
    )
    model_label = (
        f"{spec.get('model_family', 'Unknown')} ({spec.get('ef_code', '')})"
        if isinstance(spec, dict)
        else "platform registers only (no matching model spec)"
    )
    print(f"Exported {count} registers ({model_label}) -> {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
