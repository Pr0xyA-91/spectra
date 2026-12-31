#!/usr/bin/env python3
"""SPECTRA JuraStatsSession interrogation orchestrator, structured summary & report export."""

import os
import time
import json
import csv
import io
from collections import deque
from datetime import datetime, timedelta
from typing import Dict, List, Any, Optional, Callable, Tuple, Deque

import jura_protocol as jp
import profiles_db
from serial_io import JuraSerialConnection

from spectra_stats.calibration import (
    ARTICLE_MODEL_MAP,
    TWO_DIGIT_ADDRESS_EFS,
    __build__,
    __version__,
    is_non_coffee_product,
)
from spectra_stats.decoders import (
    calculate_gs1_check_digit,
    decode_hw_article,
    decode_jura_date,
)
from spectra_stats.live_sensors import query_live_sensors

_MILK_WORDS = ("milk", "melk", "milch", "lait", "mléko", "latte", "cappucc", "macchiato",
               "flat white", "cortado", "foam", "schaum", "schuim", "mousse", "pěna")
_WATER_WORDS = ("water", "wasser", "eau", "voda", "thee", "tea", "tee", "thé", "čaj")


def classify_beverage(name: str) -> str:
    """Category used for the drink chart colours: 'Milk', 'Water' or 'Coffee'."""
    n = f" {str(name or '').lower()} "
    if any(w in n for w in _MILK_WORDS):
        return "Milk"
    if any(w in n for w in _WATER_WORDS):
        return "Water"
    return "Coffee"


def decode_error_history_from_eeprom(
    profile: Optional[Dict[str, Any]],
    eeprom: Optional[Dict[int, int]],
) -> Tuple[Dict[str, int], List[Dict[str, Any]]]:
    """
    Decode latched error history and per-error occurrence counters from swept EEPROM
    using dynamic `error_history` rules attached to the matched machine profile.
    Supports bitmask-only (`bit`), byte/nibble/word masked counters (`counter`),
    and multi-byte sums (`math_sum`), each optionally gated by a history bitmask.
    """
    if not isinstance(profile, dict) or not isinstance(eeprom, dict) or not eeprom:
        return {}, []
    rules = profile.get("error_history")
    if not isinstance(rules, list) or not rules:
        return {}, []

    counters: Dict[str, int] = {}
    history: List[Dict[str, Any]] = []

    for rule in rules:
        if not isinstance(rule, dict):
            continue
        label = str(rule.get("label") or "").strip()
        mode = str(rule.get("mode") or "").strip().lower()
        if not label or mode not in ("bit", "counter", "math_sum"):
            continue

        # Evaluate optional history-bitmask guard (e.g., 0x0028, 0x0027, 0x0026, 0x0072)
        guard_addr = rule.get("guard_addr")
        guard_mask = rule.get("guard_mask")
        tripped = True
        if isinstance(guard_addr, int) and isinstance(guard_mask, int) and guard_mask > 0:
            if guard_addr not in eeprom:
                continue
            g_val = int(eeprom[guard_addr])
            if rule.get("guard_nonzero"):
                tripped = (g_val & guard_mask) != 0
            else:
                g_exp = int(rule.get("guard_expected", guard_mask))
                tripped = (g_val & guard_mask) == g_exp

        count = 0
        if mode == "bit":
            count = 1 if tripped else 0
        elif mode == "counter":
            addr = rule.get("addr")
            mask = int(rule.get("mask", 0xFFFF))
            shift = int(rule.get("shift", 0))
            if not isinstance(addr, int) or addr not in eeprom:
                continue
            raw_val = (int(eeprom[addr]) & mask) >> shift
            count = raw_val if tripped else 0
        elif mode == "math_sum":
            terms = rule.get("terms") or []
            if not terms:
                continue
            total = 0
            missing = False
            for t in terms:
                t_addr = t.get("addr")
                if not isinstance(t_addr, int) or t_addr not in eeprom:
                    missing = True
                    break
                t_mask = int(t.get("mask", 0xFFFF))
                t_shift = int(t.get("shift", 0))
                total += (int(eeprom[t_addr]) & t_mask) >> t_shift
            if missing:
                continue
            count = total if tripped else 0

        history.append({
            "label": label,
            "mode": mode,
            "tripped": bool(tripped),
            "count": int(count),
        })
        if tripped and count > 0:
            counters[label] = int(count)

    return counters, history


def compute_maintenance_percentages_from_eeprom(
    eeprom: Optional[Dict[int, int]],
) -> Tuple[Optional[int], Optional[int]]:
    """
    Compute universal Jura Cleaning % and Descaling % from standard EEPROM
    maintenance-progress registers (verified across 74/74 Jura EF families):
      - Cleaning:  0x000F (preps since last cleaning), 0x0016 (preps since alarm; 180-prep interval)
      - Descaling: 0x000D (coffee water since last descaling, dl),
                   0x0017 (coffee water after descaling alarm, dl),
                   0x001F (coffee water until previous descaling, dl)
    Returns (cleaning_pct, descaling_pct), each in 0..100 or None when unavailable.
    """
    if not isinstance(eeprom, dict) or not eeprom:
        return None, None

    def _valid(addr: int) -> Optional[int]:
        v = eeprom.get(addr)
        if not isinstance(v, int) or isinstance(v, bool) or v < 0 or v >= 0xFFFF:
            return None
        return v

    clean_pct: Optional[int] = None
    clean_since = _valid(0x000F)
    clean_alarm = _valid(0x0016)
    if clean_alarm is not None and clean_alarm > 0:
        clean_pct = 100
    elif clean_since is not None and 0 < clean_since <= 2000:
        clean_pct = min(99, max(0, int(round((clean_since / 180.0) * 100.0))))

    decalc_pct: Optional[int] = None
    desc_since = _valid(0x000D)
    desc_alarm = _valid(0x0017)
    desc_prev = _valid(0x001F)
    if desc_alarm is not None and desc_alarm > 0:
        decalc_pct = 100
    elif desc_since is not None and desc_prev is not None and desc_since > 0 and desc_prev > 0:
        decalc_pct = min(99, max(0, int(round((desc_since / float(desc_prev)) * 100.0))))

    return clean_pct, decalc_pct


def decode_wear_telemetry_from_eeprom(
    profile: Optional[Dict[str, Any]],
    eeprom: Optional[Dict[int, int]],
    total_cups: int = 0,
    total_preps: int = 0,
) -> Dict[str, Any]:
    """
    Decode extended mechanical & lifetime wear telemetry registers from swept EEPROM
    using profile['telemetry_registers'] (402 registers across 74 Jura EF families):
      - bu_initializations (cycles) + derived bu_inits_per_100_cups
      - operating_hours (hours, scaled by register scale factor e.g. 0.5)
      - switch_ons (cycles)
      - grinder_seconds (seconds) + grinder_formatted
      - coffee_water_dl -> coffee_water_liters
      - filter_water_dl -> filter_water_liters
      - water_hardness_dh (°dH)
    """
    if not isinstance(profile, dict) or not isinstance(eeprom, dict) or not eeprom:
        return {}
    reg_map = profile.get("telemetry_registers")
    if not isinstance(reg_map, dict) or not reg_map:
        return {}

    def _read_word(spec: Dict[str, Any]) -> Optional[int]:
        addr = spec.get("addr")
        if not isinstance(addr, int) or isinstance(addr, bool):
            return None
        val = eeprom.get(addr)
        if not isinstance(val, int) or isinstance(val, bool) or val < 0 or val >= 0xFFFF:
            return None
        mask = spec.get("mask")
        shift = spec.get("shift", 0)
        if isinstance(mask, int) and mask > 0 and mask != 0xFFFF:
            val = (val & mask) >> int(shift or 0)
        return val

    out: Dict[str, Any] = {}
    for key, spec in reg_map.items():
        if not isinstance(spec, dict):
            continue
        raw_val = _read_word(spec)
        if raw_val is None:
            continue
        try:
            scale = float(spec.get("scale", 1.0))
        except (TypeError, ValueError):
            scale = 1.0

        if key == "operating_hours":
            hours = round(raw_val * scale, 1)
            if hours >= 0:
                out["operating_hours"] = hours
        elif key == "bu_initializations":
            out["bu_initializations"] = int(round(raw_val * scale))
        elif key == "switch_ons":
            out["switch_ons"] = int(round(raw_val * scale))
        elif key == "grinder_seconds":
            g_sec = int(round(raw_val * scale))
            out["grinder_seconds"] = g_sec
            out["grinder_formatted"] = f"{g_sec // 3600}h {(g_sec % 3600) // 60}m {g_sec % 60}s"
        elif key == "coffee_water_dl":
            out["coffee_water_liters"] = round((raw_val * scale) / 10.0, 1)
        elif key == "filter_water_dl":
            out["filter_water_liters"] = round((raw_val * scale) / 10.0, 1)
        elif key == "water_hardness_dh":
            wh = int(round(raw_val * scale))
            if 0 < wh <= 35:
                out["water_hardness_dh"] = wh

    bu_inits = out.get("bu_initializations")
    if isinstance(bu_inits, int) and bu_inits > 0 and total_cups >= 100:
        out["bu_inits_per_100_cups"] = round((bu_inits / float(total_cups)) * 100.0, 1)
    elif isinstance(bu_inits, int) and bu_inits > 0 and total_preps >= 100:
        out["bu_inits_per_100_cups"] = round((bu_inits / float(total_preps)) * 100.0, 1)

    return out


def decode_machine_settings_from_eeprom(
    profile: Optional[Dict[str, Any]],
    eeprom: Optional[Dict[int, int]],
) -> Dict[str, Dict[str, Any]]:
    """
    Decode machine-level configuration settings from swept EEPROM using
    profile['settings_registers'] (461 rules across 73/74 Jura EF families):
      - mode 'bit'      : boolean / two-state flags (CLARIS filter, ML/OZ, milk rinse, ESM, MDB, clock)
      - mode 'enum'     : LIST or multi-BIT enumerations (Active language, multi-level ESM)
      - mode 'byte_num' : packed-byte numeric settings (water hardness °dH, auto switch-off h, brightness %)
    Returns dict keyed by canonical setting key -> {label, value, raw, ...}.
    """
    if not isinstance(profile, dict) or not isinstance(eeprom, dict) or not eeprom:
        return {}
    reg_map = profile.get("settings_registers")
    if not isinstance(reg_map, dict) or not reg_map:
        return {}

    out: Dict[str, Dict[str, Any]] = {}
    for key, spec in reg_map.items():
        if not isinstance(spec, dict):
            continue
        addr = spec.get("addr")
        if not isinstance(addr, int) or isinstance(addr, bool):
            continue
        word = eeprom.get(addr)
        if not isinstance(word, int) or isinstance(word, bool) or word < 0 or word >= 0xFFFF:
            continue

        mode = str(spec.get("mode") or "").lower()
        label = str(spec.get("label") or key)
        mask = int(spec.get("mask", 0xFFFF))

        if mode == "bit":
            expected = int(spec.get("expected", mask))
            is_match = (word & mask) == expected
            t_val = str(spec.get("true_val") or "Active")
            f_val = str(spec.get("false_val") or "Inactive")
            out[key] = {
                "label": label,
                "value": t_val if is_match else f_val,
                "active": bool(is_match),
                "raw": int(word & mask),
            }
        elif mode == "enum":
            shift = int(spec.get("shift", 0))
            idx = (word & mask) >> shift
            values = spec.get("values") if isinstance(spec.get("values"), dict) else {}
            mapped = values.get(str(idx))
            if mapped:
                out[key] = {
                    "label": label,
                    "value": str(mapped),
                    "raw": int(idx),
                }
        elif mode == "byte_num":
            shift = int(spec.get("shift", 0))
            raw_b = (word & mask) >> shift
            if raw_b >= 0xFF:
                continue
            try:
                scale = float(spec.get("scale", 1.0))
            except (TypeError, ValueError):
                scale = 1.0
            val_num = round(raw_b * scale, 2)
            unit = str(spec.get("unit") or "").strip()
            if key == "water_hardness_dh" and (val_num <= 0 or val_num > 35):
                continue
            if key == "auto_switch_off_h":
                if val_num <= 0 or val_num > 24:
                    continue
                val_str = f"{int(val_num) if val_num == int(val_num) else val_num} h"
            elif key == "display_brightness_pct":
                if val_num <= 0 or val_num > 100:
                    continue
                val_str = f"{int(round(val_num))}%"
            else:
                num_fmt = int(val_num) if val_num == int(val_num) else val_num
                val_str = f"{num_fmt} {unit}".strip() if unit else str(num_fmt)
            out[key] = {
                "label": label,
                "value": val_str,
                "numeric": val_num,
                "unit": unit,
                "raw": int(raw_b),
            }

    # Prefer precise °dH over coarse level when both exist
    if "water_hardness_dh" in out and "water_hardness_level" in out:
        out.pop("water_hardness_level", None)

    return out


class JuraStatsSession:
    """Manages an active interrogation session with a Jura machine."""

    def __init__(self, port_name: str, baudrate: int = 9600, log_cb: Optional[Callable[[str], None]] = None):
        self.port_name = port_name
        self.baudrate = baudrate
        self.log_cb = log_cb or (lambda msg: None)
        self.conn: Optional[JuraSerialConnection] = None

        # Session data
        self.raw_model_str = ""
        self.ef_code = ""
        self.model_family = "Unknown Jura Machine"
        self.protocol_mode = "Auto-Detecting"
        self.power_spec = "Standard (230V / 50Hz)"
        self.profile = profiles_db.DEFAULT_PROFILE
        self.detection_source = "unknown"
        self.detection_confidence = "low"
        self.candidate_models: List[Dict[str, Any]] = []
        self.counters: Dict[int, int] = {}
        self.total_preparations = 0
        self.total_cups = 0
        self.maint_counts: List[int] = []
        self.maint_pcts: List[Optional[int]] = []
        self.telemetry: Dict[str, Any] = {}
        self.active_alerts: List[Dict[str, Any]] = []
        self.live_sensors: Dict[str, Any] = {}
        self.error_counters: Dict[str, int] = {}
        self.error_history: List[Dict[str, Any]] = []
        self.wear_telemetry: Dict[str, Any] = {}
        self.machine_settings: Dict[str, Dict[str, Any]] = {}
        self.board_interlock: Optional[Dict[str, Any]] = None
        self.raw_log: Deque[Dict[str, str]] = deque(maxlen=2000)
        self.is_legacy_cleartext = False
        self.last_eeprom: Dict[int, int] = {}
        self.address_width: int = 4
        self.override_products: Optional[List[Dict[str, Any]]] = None
        self.override_maint_labels: Optional[List[str]] = None
        self.offset_override_info: Optional[Dict[str, Any]] = None

    def apply_local_offset_override(
        self,
        eeprom: Optional[Dict[int, int]] = None,
        article_num: Optional[str] = None,
        override_data: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Apply a saved local AI/J.O.E.-calibrated EEPROM offset override (if present)
        directly to this session's counters and maintenance stats.
        """
        mem = eeprom if eeprom is not None else self.last_eeprom
        art = article_num or self.telemetry.get("article_number")
        art_clean = str(art or "").strip()

        # Layer 1 (Highest): Local Technician Override (~/.config/spectra/eeprom_overrides.json)
        ov = override_data if isinstance(override_data, dict) else profiles_db.get_eeprom_offset_override(
            self.ef_code,
            article_number=art,
            model_name=self.model_family,
        )
        if isinstance(ov, dict):
            ov = dict(ov)
            ov.setdefault("precedence_layer", "local_override")

        # Layer 2 (Middle): Ed25519-Verified Synced Offset Pack (~/.config/spectra/synced_offsets_db.json)
        if not ov:
            try:
                import offset_db_sync
                synced_spec = offset_db_sync.get_synced_machine_spec(
                    ef_code=self.ef_code,
                    article_number=art_clean,
                    model_name=self.model_family,
                )
            except Exception:
                synced_spec = None
            if isinstance(synced_spec, dict) and isinstance(synced_spec.get("verified_offsets"), dict):
                sv = synced_spec["verified_offsets"]
                if sv.get("products") or sv.get("maintenance") or sv.get("maintenance_pct"):
                    ov = {
                        "source": "synced_verified_db",
                        "precedence_layer": "synced_verified_db",
                        "override_key": str(synced_spec.get("id") or self.ef_code or art_clean),
                        "offset_db_version": str(synced_spec.get("_offset_db_version") or ""),
                        "key_id": str(synced_spec.get("_offset_db_key_id") or ""),
                        "updated_at": str(synced_spec.get("updated_at") or ""),
                        "products": list(sv.get("products") or []),
                        "maintenance": list(sv.get("maintenance") or []),
                        "maintenance_pct": list(sv.get("maintenance_pct") or []),
                        "match_machine_display": bool(sv.get("match_machine_display", False)),
                        "preparations_coffee_only": bool(sv.get("preparations_coffee_only", False)),
                    }
                    cur_fam = str(self.model_family or "").strip().lower()
                    if not cur_fam or cur_fam in ("unknown", "unknown jura", "unknown jura machine") or "generic" in cur_fam:
                        spec_fam = str(synced_spec.get("model_family") or "").strip()
                        if spec_fam:
                            ov["model_name"] = spec_fam

        # Layer 3 (Base): Bundled Factory Profiles & Verified Model Specs (docs/models/*.json)
        if not ov:
            spec_source = self.profile if isinstance(self.profile, dict) else {}
            verified = None
            if art_clean and art_clean.lower() not in ("unknown", "n/a"):
                art_spec = profiles_db.get_model_spec(self.ef_code or art_clean, article_number=art_clean)
                if isinstance(art_spec, dict) and isinstance(art_spec.get("verified_offsets"), dict):
                    spec_source = art_spec
                    verified = art_spec.get("verified_offsets")
            if not verified and isinstance(spec_source.get("verified_offsets"), dict):
                verified = spec_source.get("verified_offsets")
            if isinstance(verified, dict) and (
                verified.get("products") or verified.get("maintenance") or verified.get("maintenance_pct")
            ):
                ov = {
                    "source": "community_verified",
                    "precedence_layer": "bundled_factory",
                    "override_key": self.ef_code or art_clean,
                    "products": list(verified.get("products") or []),
                    "maintenance": list(verified.get("maintenance") or []),
                    "maintenance_pct": list(verified.get("maintenance_pct") or []),
                    "match_machine_display": bool(verified.get("match_machine_display", False)),
                    "preparations_coffee_only": bool(verified.get("preparations_coffee_only", False)),
                }
                cur_fam = str(self.model_family or "").strip().lower()
                if not cur_fam or cur_fam in ("unknown", "unknown jura", "unknown jura machine") or "generic" in cur_fam:
                    spec_fam = str(spec_source.get("model_family") or "").strip()
                    if spec_fam:
                        ov["model_name"] = spec_fam
        if not ov:
            self.override_products = None
            self.override_maint_labels = None
            self.offset_override_info = None
            return False

        ov_model = str(ov.get("model_name") or "").strip()
        ov_art = str(ov.get("article_number") or "").strip()
        ov_serial = str(ov.get("serial_number") or "").strip()
        ov_market = str(ov.get("market_region") or "").strip()

        def _should_replace_model_name(current: str, candidate: str) -> bool:
            cand = str(candidate or "").strip()
            if not cand or cand.lower() in ("unknown", "unknown jura", "unknown jura machine", "n/a"):
                return False
            cur = str(current or "").strip()
            if not cur or cur.lower() in ("unknown", "unknown jura", "unknown jura machine", "n/a") or "generic" in cur.lower():
                return True
            cur_norm = cur.lower().replace("_", " ")
            cand_norm = cand.lower().replace("_", " ")
            # Never downgrade a richer hardware profile name (e.g. "WE6 Aroma G3 RFID Smart Connect")
            # to a shorter generic CSV model name (e.g. "WE6").
            if len(cand_norm) < len(cur_norm) and (
                cur_norm.startswith(cand_norm + " ")
                or f" {cand_norm} " in f" {cur_norm} "
            ):
                return False
            return True

        if _should_replace_model_name(self.model_family, ov_model):
            self.model_family = ov_model
            self.telemetry["appliance_type"] = ov_model
        if ov_art and ov_art.lower() not in ("unknown", "n/a"):
            self.telemetry["article_number"] = ov_art
        if ov_serial and ov_serial.lower() not in ("unknown", "n/a"):
            cur_hw_sn = str(self.telemetry.get("serial_number") or "").strip()
            # Preserve a live hardware-decoded 14-digit Jura serial (YYYYMMDD + 6-digit appliance #)
            # so a model-wide EF override never clobbers another machine's factory serial number.
            if not (cur_hw_sn.isdigit() and len(cur_hw_sn) >= 12):
                self.telemetry["serial_number"] = ov_serial
                if ov_serial.isdigit() and len(ov_serial) >= 12:
                    self.telemetry["serial_read_status"] = "override"
        if ov_market and ov_market.lower() not in ("unknown", "n/a"):
            self.telemetry["market_region"] = ov_market

        if not mem and (ov.get("products") or ov.get("maintenance")):
            return False

        def _parse_addr_int(raw_addr: Any) -> Optional[int]:
            if raw_addr is None or isinstance(raw_addr, bool):
                return None
            if isinstance(raw_addr, int):
                return raw_addr if 0 <= raw_addr <= 0xFFFF else None
            txt = str(raw_addr).strip().lower()
            if not txt:
                return None
            try:
                if txt.startswith("0x"):
                    val_i = int(txt, 16)
                elif any(ch in "abcdef" for ch in txt):
                    val_i = int(txt, 16)
                else:
                    val_i = int(txt, 10)
                return val_i if 0 <= val_i <= 0xFFFF else None
            except ValueError:
                return None

        def _item_addr_int(item: Dict[str, Any]) -> Optional[int]:
            if not isinstance(item, dict):
                return None
            addr_i = _parse_addr_int(item.get("addr"))
            if addr_i is not None:
                return addr_i
            return _parse_addr_int(item.get("addr_hex"))

        def _read_word(addr_val: Any) -> int:
            addr_int = _item_addr_int(addr_val) if isinstance(addr_val, dict) else _parse_addr_int(addr_val)
            if addr_int is None:
                return 0
            if addr_int in mem:
                return mem[addr_int]
            if (
                self.is_legacy_cleartext
                and not getattr(self.conn, "_is_smart_connect", False)
                and self.conn
                and getattr(self.conn, "is_open", False)
            ):
                addr_str = f"{addr_int:02X}" if self.address_width == 2 else f"{addr_int:04X}"
                for _attempt in range(2):
                    ans = self.conn.query_ascii(f"RE:{addr_str}", timeout=1.2)
                    if ans and ans.lower().startswith("re:"):
                        try:
                            mem[addr_int] = int(ans[3:].strip(), 16)
                            self.last_eeprom[addr_int] = mem[addr_int]
                            break
                        except ValueError:
                            pass
            return mem.get(addr_int, 0)

        prev_total_cups = self.total_cups
        ov_prods = ov.get("products") or []
        if ov_prods:
            new_counters: Dict[int, int] = {}
            new_prod_defs: List[Dict[str, Any]] = []
            used_codes = set()
            next_auto_code = 1
            single_preps = 0
            double_preps = 0
            coffee_cups = 0
            match_display = bool(ov.get("match_machine_display", False))
            coffee_only_preps = bool(ov.get("preparations_coffee_only", False))
            coffee_preps = 0
            for idx, item in enumerate(ov_prods, start=1):
                if not isinstance(item, dict):
                    continue
                raw_code = item.get("code")
                code: Optional[int] = None
                if raw_code is not None and not isinstance(raw_code, bool):
                    try:
                        c_int = int(raw_code)
                        if c_int > 0 and c_int not in used_codes:
                            code = c_int
                    except (TypeError, ValueError):
                        code = None
                if code is None:
                    while next_auto_code in used_codes:
                        next_auto_code += 1
                    code = next_auto_code
                    next_auto_code += 1
                used_codes.add(code)

                val = _read_word(item)
                raw_val = val
                dbl_val = 0
                is_dbl = bool(item.get("is_double", False))
                # Display-style drink: single counter + 2x its double-cup counter,
                # exactly as the machine's own statistics screen shows it.
                dbl_addr = item.get("double_addr_hex", item.get("double_addr"))
                if dbl_addr is not None and not is_dbl:
                    dbl_val = _read_word(dbl_addr)
                    double_preps += dbl_val
                    val = val + 2 * dbl_val
                item_name = str(item.get("name") or f"Product #{code}").strip() or f"Product #{code}"
                new_counters[code] = val
                if is_dbl:
                    double_preps += raw_val
                else:
                    single_preps += raw_val
                # Some models (e.g. GIGA 6) show a display total that counts every
                # product, hot water and milk included; match that when the spec says so.
                if match_display or not is_non_coffee_product(item_name, code):
                    coffee_cups += (val * 2) if is_dbl else val
                    coffee_preps += raw_val + (dbl_val if (dbl_addr is not None and not is_dbl) else 0)
                prod_def: Dict[str, Any] = {
                    "code": code,
                    "name": item_name,
                    "is_double": is_dbl,
                    "active": True,
                }
                addr_int = _item_addr_int(item)
                if addr_int is not None:
                    prod_def["addr"] = addr_int
                    prod_def["addr_hex"] = f"0x{addr_int:04X}"
                new_prod_defs.append(prod_def)
            if new_prod_defs:
                self.counters = new_counters
                self.override_products = new_prod_defs
                self.total_preparations = single_preps + double_preps
                self.total_cups = coffee_cups
                if match_display:
                    # The machine calls its total "total preparations" and counts a
                    # double as two (all products included); match that when requested.
                    self.total_preparations = coffee_cups
                elif coffee_only_preps:
                    # Some models (e.g. J9.2 One Touch) show a total of coffee
                    # preparations only: a double counts once, hot water and milk not at all.
                    self.total_preparations = coffee_preps
                self.telemetry["total_preparations"] = self.total_preparations
                self.telemetry["total_cups"] = self.total_cups
                if self.telemetry.get("cups_since_intervention") == prev_total_cups:
                    self.telemetry["cups_since_intervention"] = self.total_cups
                if isinstance(self.profile, dict):
                    updated_profile = dict(self.profile)
                    updated_profile["products"] = [dict(p) for p in new_prod_defs]
                    if _should_replace_model_name(updated_profile.get("model_family", ""), ov_model):
                        updated_profile["model_family"] = ov_model
                    self.profile = updated_profile

        ov_maint = ov.get("maintenance") or []
        ov_pct = ov.get("maintenance_pct") or []
        pct_by_name = {str(p.get("name", "")).strip().lower(): p for p in ov_pct if isinstance(p, dict)}
        univ_clean_pct, univ_decalc_pct = compute_maintenance_percentages_from_eeprom(mem)
        if ov_maint:
            new_maint_counts: List[int] = []
            new_maint_pcts: List[Optional[int]] = []
            new_maint_labels: List[str] = []
            for m in ov_maint:
                if not isinstance(m, dict):
                    continue
                label = str(m.get("name") or "Maintenance").strip() or "Maintenance"
                new_maint_labels.append(label)
                new_maint_counts.append(_read_word(m))
                p_match = pct_by_name.get(label.strip().lower())
                if p_match is None:
                    # Try fuzzy prefix match (e.g. Cleaning vs Cleaning / Cleaning %)
                    l_low = label.strip().lower()
                    for pk, pv in pct_by_name.items():
                        if l_low in pk or pk in l_low:
                            p_match = pv
                            break
                if p_match is not None:
                    w = _read_word(p_match)
                    byte_sel = str(p_match.get("byte") or "low").lower()
                    pct_val = ((w >> 8) & 0xFF) if byte_sel == "high" else (w & 0xFF)
                    pct_val = max(0, min(100, pct_val))
                    new_maint_pcts.append(pct_val)
                else:
                    l_low = label.strip().lower()
                    if ("clean" in l_low or "čišt" in l_low) and not any(w in l_low for w in ("milk", "cappu", "mlék")):
                        new_maint_pcts.append(univ_clean_pct)
                    elif "descal" in l_low or "decalc" in l_low or "odváp" in l_low:
                        new_maint_pcts.append(univ_decalc_pct)
                    else:
                        new_maint_pcts.append(None)
            if new_maint_labels:
                self.maint_counts = new_maint_counts
                self.maint_pcts = new_maint_pcts
                self.override_maint_labels = new_maint_labels
                if isinstance(self.profile, dict):
                    updated_profile = dict(self.profile)
                    updated_profile["maintenance_counters"] = list(new_maint_labels)
                    self.profile = updated_profile

        self.offset_override_info = {
            "active": True,
            "override_key": ov.get("override_key"),
            "updated_at": ov.get("updated_at"),
            "source": ov.get("source", "ai_joe_calibration"),
            "precedence_layer": ov.get("precedence_layer", "local_override"),
            "model_used": ov.get("model_used"),
            "products_mapped": len(ov_prods),
            "maintenance_mapped": len(ov_maint),
        }
        self.log(
            f"Applied local EEPROM offset override ({ov.get('override_key')}): "
            f"{len(ov_prods)} beverages, {len(ov_maint)} maintenance counters"
        )
        return True

    def query_live_sensors(self) -> Dict[str, Any]:
        """Query live hardware sensors and microswitches for current session."""
        res = query_live_sensors(
            port_name=self.port_name,
            baudrate=self.baudrate,
            conn=self.conn if (self.conn and self.conn.is_open) else None,
            profile=self.profile,
            is_legacy=self.is_legacy_cleartext
        )
        self.live_sensors = res
        return res

    def close(self):
        """Close underlying serial connection if opened and held."""
        if self.conn:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def log(self, text: str):
        ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        entry = f"[{ts}] {text}"
        self.raw_log.append({"time": ts, "message": text})
        self.log_cb(entry)

    def _send_encrypted_cmd(self, cmd_plain: str, key: int = 0x2A, timeout: float = 1.0) -> Optional[str]:
        """Send an encrypted '@'-command over 4:1 wire and wait for decrypted reply."""
        self.log(f"TX (SmartConnect): {cmd_plain.strip()}")
        if hasattr(self.conn, "query_encrypted"):
            plain_resp = self.conn.query_encrypted(cmd_plain, key=key, timeout=timeout)
            if plain_resp:
                self.log(f"RX (SmartConnect): {plain_resp.strip()}")
                return plain_resp.strip()
            self.log(f"TIMEOUT waiting for reply to {cmd_plain.strip()}")
            return None

        wire_tx = jp.encode_wire(jp.build_encrypted_frame(cmd_plain, key), getattr(self.conn, "wire_carrier", None))
        self.conn.write(wire_tx)

        start = time.time()
        rx_wire = bytearray()
        cmd_clean = cmd_plain.strip()
        while time.time() - start < timeout:
            chunk = self.conn.read(max_bytes=1024, timeout_sec=0.15)
            if chunk:
                rx_wire.extend(chunk)
                if len(rx_wire) > 16384:
                    break
                if rx_wire.startswith(wire_tx):
                    del rx_wire[:len(wire_tx)]
                aligned_len = (len(rx_wire) // 4) * 4
                if aligned_len >= 4:
                    decoded, _ = jp.decode_wire(bytes(rx_wire[:aligned_len]))
                    amp = decoded.find(b"&")
                    end = decoded.find(b"\r\n", amp) if amp != -1 else -1
                    if amp != -1 and end != -1:
                        plain_resp = jp.decode_encrypted_frame(decoded[amp:end + 2])
                        if plain_resp and plain_resp.strip() != cmd_clean:
                            self.log(f"RX (SmartConnect): {plain_resp.strip()}")
                            return plain_resp.strip()
            time.sleep(0.01)

        self.log(f"TIMEOUT waiting for reply to {cmd_plain.strip()}")
        return None

    def run_interrogation(
        self,
        progress_cb: Optional[Callable[[float, str], None]] = None,
        include_live_sensors: bool = False,
    ) -> bool:
        """
        Execute full interrogation sequence:
        1. Open serial connection
        2. Probe ASCII mode (TY:) - handles Jura USB Scanner N 010 & direct serial
        3. If no ASCII reply (or ASCII EEPROM returns empty/all zeros), probe Smart Connect mode (@T0)
        4. Read and parse all beverage counters, maintenance cycles, and telemetry
        """
        def update_prog(pct: float, status: str):
            if progress_cb:
                progress_cb(pct, status)

        owns_conn = False
        try:
            update_prog(0.05, f"Connecting to {self.port_name}...")
            if self.conn is None or not getattr(self.conn, "is_open", True):
                self.conn = JuraSerialConnection(self.port_name, baudrate=self.baudrate, timeout=1.0)
                owns_conn = True
            self.log(f"Opened connection on {self.port_name} at {self.baudrate} baud (8N1)")

            # ================================================================
            # Mode A: Probe ASCII Protocol (TY:) - Jura USB Scanner / EEPROM
            # ================================================================
            update_prog(0.12, "Probing machine type (TY:)...")
            self.log("Probing ASCII machine identification query (TY:)...")
            cached_ty = getattr(self.conn, "_cached_ty_resp", None)
            if isinstance(cached_ty, str) and cached_ty.lower().startswith("ty:"):
                ty_resp = cached_ty
            else:
                ty_resp = self.conn.query_ascii("TY:", timeout=1.0)
                if ty_resp and ty_resp.lower().startswith("ty:"):
                    try:
                        setattr(self.conn, "_cached_ty_resp", ty_resp)
                    except Exception:
                        pass
            ascii_model_hint = ""
            ascii_profile_hint = None

            if ty_resp and ty_resp.lower().startswith("ty:"):
                self.is_legacy_cleartext = True
                self.protocol_mode = "ASCII Optical (Jura USB Scanner / Direct Serial)"
                self.raw_model_str = ty_resp[3:].strip()
                self.ef_code = self.raw_model_str
                ascii_model_hint = self.raw_model_str
                self.profile = profiles_db.find_profile(self.raw_model_str)
                ascii_profile_hint = self.profile
                self.model_family = self.profile.get("model_family", "Jura Coffee Machine")
                self.log(f"Machine detected via ASCII: {self.model_family} ({self.raw_model_str})")

                # Query Power Specification (IC:)
                update_prog(0.20, "Querying machine power specification (IC:)...")
                ic_resp = self.conn.query_ascii("IC:", timeout=0.8)
                if ic_resp and ic_resp.lower().startswith("ic:"):
                    raw_ic = ic_resp[3:].strip()
                    if "23" in raw_ic:
                        self.power_spec = "230V / 50Hz (EU/CH)"
                    elif "12" in raw_ic:
                        self.power_spec = "120V / 60Hz (US/NA)"
                    else:
                        self.power_spec = f"IC Code: {raw_ic}"
                    self.log(f"Machine Power Rating: {self.power_spec}")

                # Determine EEPROM address width early so we can probe hardware article (0x7E/0x7F)
                # BEFORE selecting architecture flags and EEPROM block-sweep lists.
                auto_detected_two_digit = False
                is_two_digit = (
                    self.profile.get("address_width") == 2
                    or any(self.ef_code.upper().startswith(p) for p in TWO_DIGIT_ADDRESS_EFS)
                )
                address_width = 2 if is_two_digit else 4

                eeprom: Dict[int, int] = {}
                early_hw_article: Optional[str] = None
                early_re_supported = True
                addr_7e = "7E" if address_width == 2 else "007E"
                ans_7e = self.conn.query_ascii(f"RE:{addr_7e}", timeout=0.8)
                if ans_7e and ans_7e.lower().startswith("re:"):
                    try:
                        eeprom[0x7E] = int(ans_7e[3:].strip(), 16)
                    except ValueError:
                        pass
                    addr_7f = "7F" if address_width == 2 else "007F"
                    ans_7f = self.conn.query_ascii(f"RE:{addr_7f}", timeout=0.8)
                    if ans_7f and ans_7f.lower().startswith("re:"):
                        try:
                            eeprom[0x7F] = int(ans_7f[3:].strip(), 16)
                        except ValueError:
                            pass
                    # Universal 2-digit EEPROM auto-detection:
                    # Legacy 2-digit MCUs (e.g. E-LINE / Top-Tronic) silently truncate
                    # 4-digit addresses like RE:007E / RE:007F to the first two hex digits (00),
                    # returning identical word 0x0000 for both. Verify with 2-digit RE:7E / RE:7F.
                    if (
                        address_width == 4
                        and 0x7E in eeprom
                        and 0x7F in eeprom
                        and eeprom[0x7E] == eeprom[0x7F]
                    ):
                        ans_7e_2 = self.conn.query_ascii("RE:7E", timeout=0.8)
                        ans_7f_2 = self.conn.query_ascii("RE:7F", timeout=0.8) if (ans_7e_2 and ans_7e_2.lower().startswith("re:")) else None
                        if (
                            ans_7e_2 and ans_7e_2.lower().startswith("re:")
                            and ans_7f_2 and ans_7f_2.lower().startswith("re:")
                        ):
                            try:
                                v7e_2 = int(ans_7e_2[3:].strip(), 16)
                                v7f_2 = int(ans_7f_2[3:].strip(), 16)
                                if v7e_2 != v7f_2 or v7e_2 != eeprom[0x7E]:
                                    eeprom[0x7E] = v7e_2
                                    eeprom[0x7F] = v7f_2
                                    address_width = 2
                                    is_two_digit = True
                                    auto_detected_two_digit = True
                                    self.log(
                                        f"Auto-detected 2-digit EEPROM addressing "
                                        f"(RE:7E=0x{v7e_2:04X}, RE:7F=0x{v7f_2:04X})"
                                    )
                            except ValueError:
                                pass
                else:
                    early_re_supported = False
                early_hw_article = decode_hw_article(eeprom)

                self.candidate_models = profiles_db.list_model_candidates_for_ef(self.raw_model_str)
                if early_hw_article:
                    art_profile = profiles_db.find_profile(self.raw_model_str, article_number=early_hw_article)
                    if art_profile and art_profile != profiles_db.DEFAULT_PROFILE:
                        self.profile = art_profile
                        ascii_profile_hint = art_profile
                        if art_profile.get("_software_fallback_spec") or art_profile.get("_software_fallback_profile"):
                            self.model_family = f"Jura {early_hw_article} ({self.ef_code or 'Unknown EF'})"
                        else:
                            self.model_family = self.profile.get("model_family", self.model_family)
                    if early_hw_article in ARTICLE_MODEL_MAP and not profiles_db.get_model_spec(early_hw_article):
                        self.model_family = ARTICLE_MODEL_MAP[early_hw_article][0]
                    is_sw_fb = isinstance(self.profile, dict) and (
                        self.profile.get("_software_fallback_spec") or self.profile.get("_software_fallback_profile")
                    ) and early_hw_article not in ARTICLE_MODEL_MAP
                    self.detection_source = "software_fallback" if is_sw_fb else "eeprom_article"
                    self.detection_confidence = "medium" if is_sw_fb else "high"
                    self.log(f"Hardware article disambiguation (0x7E/0x7F): {early_hw_article} -> {self.model_family}")
                else:
                    exact_spec = profiles_db.get_model_spec(self.raw_model_str)
                    if isinstance(exact_spec, dict) and str(exact_spec.get("ef_code") or "").strip().upper() == self.raw_model_str.upper():
                        self.detection_source = "exact_firmware_ef"
                        self.detection_confidence = "medium" if len(self.candidate_models) > 1 else "high"
                    elif self.profile != profiles_db.DEFAULT_PROFILE:
                        self.detection_source = "base_ef"
                        self.detection_confidence = "low" if len(self.candidate_models) > 1 else "medium"
                    else:
                        self.detection_source = "fallback"
                        self.detection_confidence = "low"

                is_two_digit = (
                    auto_detected_two_digit
                    or self.profile.get("address_width") == 2
                    or any(self.ef_code.upper().startswith(p) for p in TWO_DIGIT_ADDRESS_EFS)
                )
                address_width = 2 if is_two_digit else 4
                is_z5 = "EF642" in self.ef_code.upper() or "Z5" in self.model_family.upper()
                is_d4 = "EF529" in self.ef_code.upper() or "D4" in self.model_family.upper()
                is_a1 = "EF509" in self.ef_code.upper() or "A1" in self.model_family.upper() or "ENA MICRO" in self.model_family.upper()
                is_we8 = "EF535" in self.ef_code.upper() or "WE8" in self.model_family.upper()
                is_e8 = "EF533" in self.ef_code.upper() or "E8" in self.model_family.upper()
                is_e6 = "EF532" in self.ef_code.upper()
                is_ena7 = "EF634" in self.ef_code.upper() or "ENA 7" in self.model_family.upper() or "ENA7" in self.model_family.upper()

                # Query Display Sub-Bus Firmware Gateway (TY$:)
                ty_sub = self.conn.query_ascii("TY$:", timeout=0.8)
                if ty_sub and ty_sub.lower().startswith("ty$:"):
                    display_fw = ty_sub[4:].strip()
                elif ty_sub and ty_sub.lower().startswith("ty:"):
                    display_fw = ty_sub[3:].strip()
                else:
                    def _clean_fw(val: Any) -> str:
                        s = str(val or "").strip()
                        return "" if s.lower() in ("", "none", "null", "n/a") else s
                    display_fw = (
                        _clean_fw(self.profile.get("display_ef"))
                        or _clean_fw(self.profile.get("software_version_display"))
                        or ("N/A (Symbol Display)" if (is_d4 or is_a1) else "N/A")
                    )

                # Verify Mainboard (TY:) <-> Display (TY$:) hardware & firmware interlock
                self.board_interlock = profiles_db.verify_board_interlock(
                    self.raw_model_str, display_fw
                )
                if self.board_interlock.get("status") in ("mismatch", "warning"):
                    self.log(f"Board Interlock [{self.board_interlock['status'].upper()}]: {self.board_interlock['message']}")

                # Query EEPROM memory blocks (dynamically expanded from verified_offsets / architecture)
                blocks = [0x00, 0x10, 0x20, 0x30]
                if is_z5 or is_two_digit:
                    blocks.extend([0x70, 0xE0])
                elif is_d4:
                    blocks.append(0x0330)
                elif is_we8 or is_e8:
                    blocks.extend([0x70, 0xE0, 0x160, 0x170, 0x180, 0x1E0])
                elif is_e6:
                    blocks.extend([0x70, 0xE0, 0x180])
                elif is_ena7:
                    blocks.extend([0x50, 0x60, 0x70, 0xD0])

                # Ensure every 16-word block referenced by the matched profile's verified_offsets
                # OR local eeprom_overrides.json (incl. double_addr) is swept in one reliable RT: pass
                offset_sources: List[Dict[str, Any]] = []
                verified_cfg = self.profile.get("verified_offsets") if isinstance(self.profile, dict) else None
                if isinstance(verified_cfg, dict):
                    offset_sources.append(verified_cfg)
                try:
                    local_ov_cfg = profiles_db.get_eeprom_offset_override(
                        ef_code=self.ef_code or self.raw_model_str,
                        article_number=early_hw_article or (self.profile.get("article_number") if isinstance(self.profile, dict) else None),
                        model_name=self.model_family,
                    )
                    if isinstance(local_ov_cfg, dict):
                        offset_sources.append(local_ov_cfg)
                except Exception:
                    pass
                for cfg_src in offset_sources:
                    for bucket in ("products", "maintenance", "maintenance_pct"):
                        for item in cfg_src.get(bucket) or []:
                            if not isinstance(item, dict):
                                continue
                            for addr_key, hex_key in (("addr", "addr_hex"), ("double_addr", "double_addr_hex")):
                                raw_a = item.get(addr_key, item.get(hex_key))
                                addr_i: Optional[int] = None
                                if isinstance(raw_a, int) and not isinstance(raw_a, bool):
                                    addr_i = raw_a
                                elif isinstance(raw_a, str) and raw_a.strip():
                                    try:
                                        s_a = raw_a.strip().lower()
                                        addr_i = int(s_a, 16) if (s_a.startswith("0x") or any(c in "abcdef" for c in s_a)) else int(s_a, 10)
                                    except ValueError:
                                        addr_i = None
                                if addr_i is not None and 0 <= addr_i <= 0xFFFF:
                                    blk_aligned = addr_i & ~0x0F
                                    if blk_aligned not in blocks and (address_width == 4 or blk_aligned <= 0xF0):
                                        blocks.append(blk_aligned)
                # Also sweep 16-word blocks needed for dynamic error_history rules (adds ~1-2 RT: reads)
                err_rules = self.profile.get("error_history") if isinstance(self.profile, dict) else None
                if isinstance(err_rules, list):
                    for rule in err_rules:
                        if not isinstance(rule, dict):
                            continue
                        rule_addrs: List[int] = []
                        for k in ("guard_addr", "addr"):
                            v = rule.get(k)
                            if isinstance(v, int) and not isinstance(v, bool):
                                rule_addrs.append(v)
                        for term in rule.get("terms") or []:
                            if isinstance(term, dict) and isinstance(term.get("addr"), int):
                                rule_addrs.append(term["addr"])
                        for addr_i in rule_addrs:
                            if 0 <= addr_i <= 0xFFFF:
                                blk_aligned = addr_i & ~0x0F
                                if blk_aligned not in blocks and (address_width == 4 or blk_aligned <= 0xF0):
                                    blocks.append(blk_aligned)
                # Also sweep 16-word blocks needed for extended wear telemetry_registers & settings_registers
                for reg_bucket in ("telemetry_registers", "settings_registers"):
                    reg_map = self.profile.get(reg_bucket) if isinstance(self.profile, dict) else None
                    if isinstance(reg_map, dict):
                        for spec in reg_map.values():
                            if not isinstance(spec, dict):
                                continue
                            addr_i = spec.get("addr")
                            if isinstance(addr_i, int) and not isinstance(addr_i, bool) and 0 <= addr_i <= 0xFFFF:
                                blk_aligned = addr_i & ~0x0F
                                if blk_aligned not in blocks and (address_width == 4 or blk_aligned <= 0xF0):
                                    blocks.append(blk_aligned)
                blocks = sorted(set(blocks))

                update_prog(0.30, f"Reading EEPROM diagnostic blocks ({'2-digit' if address_width == 2 else '4-digit'} addressing)...")
                rt_blocks_succeeded = 0
                consecutive_rt_timeouts = 0

                for b_idx, blk in enumerate(blocks):
                    pct = 0.30 + (b_idx / len(blocks)) * 0.50
                    blk_str = f"{blk:02X}" if address_width == 2 else f"{blk:04X}"
                    update_prog(pct, f"Reading memory block 0x{blk_str}...")
                    cmd = f"RT:{blk_str}"
                    ans = self.conn.query_ascii(cmd, timeout=1.8)
                    if ans and ans.lower().startswith("rt:"):
                        raw_hex = ans[3:].strip()
                        try:
                            words = [int(raw_hex[i * 4: i * 4 + 4], 16) for i in range(len(raw_hex) // 4)]
                        except ValueError:
                            words = []
                        if words:
                            for idx, w in enumerate(words):
                                eeprom[blk + idx] = w
                            rt_blocks_succeeded += 1
                            consecutive_rt_timeouts = 0
                            self.log(f"EEPROM [0x{blk_str}]: {len(words)} words read successfully")
                        else:
                            consecutive_rt_timeouts += 1
                            self.log(f"Notice: Block 0x{blk_str} returned malformed/empty RT: payload")
                            if rt_blocks_succeeded == 0 and consecutive_rt_timeouts >= 2:
                                self.log("Notice: 2 consecutive RT: block timeouts; aborting ASCII RT: sweep early.")
                                break
                    else:
                        consecutive_rt_timeouts += 1
                        self.log(f"Notice: Block 0x{blk_str} returned empty/timeout")
                        if rt_blocks_succeeded == 0 and consecutive_rt_timeouts >= 2:
                            self.log("Notice: 2 consecutive RT: block timeouts; aborting ASCII RT: sweep early.")
                            break

                # Explicitly query machine identity, production, and service history EEPROM words
                # 0x0030: Appliance / Machine Number (Maschinennummer: e.g. 18016)
                # 0x0031: Internal Serial Word (Seriennummer: e.g. 51)
                # 0x0032: Production Date bitfield (Produktionsdatum: e.g. 30.5.2013)
                # 0x0015: Preparations since last intervention (Service-Counter: e.g. 28730)
                # 0x00DA: SPDL Country / Destination Market Code (e.g. 'CZ')
                # 0x00DB: SPDL Date Download (e.g. 12.10.2013)
                # 0x00DC: SPDL Date Language File (e.g. 12.12.2012)
                # 0x00E9: Retail High Word (Service cup counter baseline high word)
                # 0x00EA: Retail Low Word (Service cup counter baseline low word)
                # 0x00C3: Water Hardness (High byte: °dH)
                update_prog(0.80, "Reading machine serial and production records...")
                id_addrs = [
                    (0x30, "Machine Number"),
                    (0x31, "Serial Word"),
                    (0x32, "Production Date"),
                    (0x15, "Service Counter"),
                    (0x7E, "Article High"),
                    (0x7F, "Article Low"),
                    (0xDA, "SPDL Country Code"),
                    (0xDB, "SPDL Download Date"),
                    (0xDC, "SPDL Language Date"),
                    (0xE9, "Retail High"),
                    (0xEA, "Retail Low"),
                    (0xC3, "Water Hardness"),
                ]
                if is_z5:
                    for a in range(0xE0, 0xE6):
                        id_addrs.append((a, f"Double Beverage 0x{a:02X}"))
                    id_addrs.append((0x22, "Filter Cycles"))
                elif is_we8 or is_e8:
                    id_addrs.append((0x20, "Milk Rinses"))
                    id_addrs.append((0x21, "Milk Cleans"))
                    id_addrs.append((0x22, "Filter Cycles"))
                    id_addrs.append((0x17F, "Green Tea"))
                elif is_ena7:
                    id_addrs.append((0x52, "Filter Cycles"))
                    id_addrs.append((0x56, "BU Initializations"))
                    id_addrs.append((0xD6, "Machine Switch-On"))

                run_re_fallback = rt_blocks_succeeded > 0
                if not run_re_fallback and early_re_supported:
                    probe_addr_str = "00" if address_width == 2 else "0000"
                    re_probe = self.conn.query_ascii(f"RE:{probe_addr_str}", timeout=1.0)
                    if re_probe and re_probe.lower().startswith("re:"):
                        try:
                            eeprom[0] = int(re_probe[3:].strip(), 16)
                            run_re_fallback = True
                        except ValueError:
                            run_re_fallback = False

                if run_re_fallback:
                    for addr_int, desc in id_addrs:
                        if addr_int not in eeprom or eeprom[addr_int] == 0:
                            addr_str = f"{addr_int:02X}" if address_width == 2 else f"{addr_int:04X}"
                            ans = self.conn.query_ascii(f"RE:{addr_str}", timeout=1.0)
                            if ans and ans.lower().startswith("re:"):
                                try:
                                    eeprom[addr_int] = int(ans[3:].strip(), 16)
                                    self.log(f"EEPROM [0x{addr_str}] {desc}: 0x{eeprom[addr_int]:04X} ({eeprom[addr_int]})")
                                except ValueError:
                                    pass
                    # Secondary SPDL bank (0x0100..0x0102) used by EF513/R8C platforms when 0x00DA is empty
                    if address_width == 4 and eeprom.get(0xDA, 0) in (0, 0xFFFF):
                        for addr_int, desc in (
                            (0x100, "SPDL Country Code (Alt)"),
                            (0x101, "SPDL Download Date (Alt)"),
                            (0x102, "SPDL Language Date (Alt)"),
                        ):
                            if addr_int not in eeprom or eeprom[addr_int] == 0:
                                ans = self.conn.query_ascii(f"RE:{addr_int:04X}", timeout=1.0)
                                if ans and ans.lower().startswith("re:"):
                                    try:
                                        eeprom[addr_int] = int(ans[3:].strip(), 16)
                                        self.log(f"EEPROM [0x{addr_int:04X}] {desc}: 0x{eeprom[addr_int]:04X} ({eeprom[addr_int]})")
                                    except ValueError:
                                        pass
                else:
                    self.log("Notice: RE:0000 returned no reply; skipping 19 individual RE: probes.")

                has_valid_ascii_eeprom = len(eeprom) > 0 and any(v not in (0, 0xFFFF) for v in eeprom.values())
                if not has_valid_ascii_eeprom:
                    self.log("Notice: ASCII EEPROM returned no valid non-zero data; attempting Smart Connect (@T0) fallback...")
                else:
                    update_prog(0.85, "Parsing machine telemetry & statistics...")
                    if is_z5:
                        esp1 = eeprom.get(0x00, 0)
                        rist1 = eeprom.get(0x01, 0)
                        cof1 = eeprom.get(0x02, 0)
                        spec1 = eeprom.get(0x03, 0)
                        capp1 = eeprom.get(0x04, 0)
                        latte1 = eeprom.get(0x05, 0)
                        ground = eeprom.get(0x06, 0)

                        esp2 = eeprom.get(0xE0, 0)
                        rist2 = eeprom.get(0xE1, 0)
                        cof2 = eeprom.get(0xE2, 0)
                        spec2 = eeprom.get(0xE3, 0)
                        capp2 = eeprom.get(0xE4, 0)
                        latte2 = eeprom.get(0xE5, 0)

                        self.counters[1] = esp1
                        self.counters[2] = rist1
                        self.counters[3] = cof1
                        self.counters[4] = spec1
                        self.counters[5] = capp1
                        self.counters[6] = latte1
                        if ground > 0:
                            self.counters[7] = ground
                        self.counters[8] = esp2
                        self.counters[9] = rist2
                        self.counters[10] = cof2
                        self.counters[11] = spec2
                        self.counters[12] = capp2
                        self.counters[13] = latte2

                        single_preps = esp1 + rist1 + cof1 + spec1 + capp1 + latte1 + ground
                        double_preps = esp2 + rist2 + cof2 + spec2 + capp2 + latte2
                        self.total_preparations = single_preps + double_preps
                        self.total_cups = single_preps + (double_preps * 2)

                        filter_cycles = eeprom.get(0x22, eeprom.get(20, 0))
                    elif is_d4:
                        # Jura D4 (EF529M / RL78 platform) stores beverage counters in Block 0x0330
                        esp1 = eeprom.get(0x0330, 0)
                        cof1 = eeprom.get(0x0331, 0)
                        esp2 = eeprom.get(0x0332, 0)
                        cof2 = eeprom.get(0x0333, 0)
                        water = eeprom.get(0x0334, 0)

                        self.counters[2] = esp1
                        self.counters[3] = cof1
                        self.counters[49] = esp2
                        self.counters[54] = cof2
                        self.counters[13] = water

                        single_preps = esp1 + cof1 + water
                        double_preps = esp2 + cof2
                        self.total_preparations = single_preps + double_preps
                        self.total_cups = esp1 + cof1 + (double_preps * 2)

                        # D4 Filter changes are stored at 0x000E
                        filter_cycles = eeprom.get(0x000E, eeprom.get(20, 0))
                    elif is_a1:
                        # Jura A1 / ENA Micro single-cup architecture:
                        # Physical panel features only 3 single-serve coffee buttons:
                        # 0x0002: Coffee (1 cup)
                        # 0x0004: Espresso (1 cup)
                        # 0x0006: Ristretto (1 cup)
                        # All are single-cup preparations (no 2-cup buttons or modes)
                        cof = eeprom.get(2, 0)
                        esp = eeprom.get(4, 0)
                        rist = eeprom.get(6, 0)

                        self.counters[1] = rist
                        self.counters[2] = esp
                        self.counters[3] = cof

                        self.total_preparations = rist + esp + cof
                        self.total_cups = self.total_preparations

                        filter_cycles = eeprom.get(20, 0)
                    elif is_we8 or is_e8:
                        # Jura WE8 / E8 TFT platform (EF533 / EF535 / Renesas RL78)
                        # Block 0x0180 (and 0x017F) holds consolidated beverage statistics
                        if 0x0180 in eeprom and any(eeprom.get(0x0180 + i, 0) > 0 for i in range(16)):
                            esp = eeprom.get(0x0180, 0)
                            rist = eeprom.get(0x0181, 0)
                            cof = eeprom.get(0x0182, 0)
                            flat_white = eeprom.get(0x0183, 0)
                            capp = eeprom.get(0x0184, 0)
                            latte = eeprom.get(0x0185, 0)
                            ground = eeprom.get(0x0186, 0)
                            milk = eeprom.get(0x0187, 0)
                            water = eeprom.get(0x0188, 0)
                            esp2 = eeprom.get(0x0189, 0)
                            rist2 = eeprom.get(0x018A, 0)
                            cof2 = eeprom.get(0x018B, 0)
                            spec2 = eeprom.get(0x018C, 0)
                            spec = eeprom.get(0x018D, 0)
                            macchiato = eeprom.get(0x018E, 0)
                            doppio = eeprom.get(0x018F, 0)
                            green_tea = eeprom.get(0x017F, 0)
                        else:
                            # Fallback to lower block registers if 0x0180 is not returned
                            esp = eeprom.get(0x0000, eeprom.get(1, 0))
                            rist = eeprom.get(0x0001, 0)
                            cof = eeprom.get(0x0002, eeprom.get(2, 0))
                            flat_white = eeprom.get(0x0003, 0)
                            capp = eeprom.get(0x0004, 0)
                            latte = eeprom.get(0x0005, 0)
                            ground = eeprom.get(0x0006, 0)
                            milk = eeprom.get(0x0013, 0)
                            water = eeprom.get(0x0014, 0)
                            esp2 = eeprom.get(0x00E0, eeprom.get(4, 0))
                            rist2 = eeprom.get(0x00E1, 0)
                            cof2 = eeprom.get(0x00E2, eeprom.get(5, 0))
                            spec2 = eeprom.get(0x00E3, eeprom.get(6, 0))
                            spec = eeprom.get(0x018D, eeprom.get(3, 0))
                            macchiato = eeprom.get(0x018E, 0)
                            doppio = eeprom.get(0x018F, 0)
                            green_tea = eeprom.get(0x017F, 0)

                        self.counters[1] = rist
                        self.counters[2] = esp
                        self.counters[3] = cof
                        self.counters[4] = capp
                        self.counters[6] = macchiato
                        self.counters[7] = latte
                        self.counters[10] = milk
                        self.counters[13] = water
                        if ground > 0:
                            self.counters[15] = ground
                        self.counters[17] = rist2
                        self.counters[18] = esp2
                        self.counters[19] = cof2
                        self.counters[45] = green_tea
                        self.counters[46] = flat_white
                        self.counters[47] = spec
                        self.counters[48] = doppio
                        self.counters[63] = spec2

                        single_preps = rist + esp + cof + flat_white + capp + latte + milk + water + spec + macchiato + doppio + green_tea + ground
                        double_preps = rist2 + esp2 + cof2 + spec2
                        self.total_preparations = single_preps + double_preps
                        coffee_single_cups = rist + esp + cof + flat_white + capp + latte + spec + macchiato + doppio + ground
                        self.total_cups = coffee_single_cups + (double_preps * 2)

                        filter_cycles = eeprom.get(0x0022, eeprom.get(20, 0))
                        milk_rinses = eeprom.get(0x0020, 0)
                        milk_cleanings = eeprom.get(0x0021, 0)
                    elif is_ena7:
                        # Jura ENA 7 / EF634 platform:
                        # 0x0000: 1 Espresso (Single)
                        # 0x0001: 2 Espressi (Double)
                        # 0x0002: 1 Coffee (Single)
                        # 0x0003: 2 Coffees (Double)
                        # 0x0004: 1 Aroma-Boost (Single)
                        # 0x0005: Steam / Hot Water valve cycles
                        # 0x0006: Ground Coffee bypass (Single)
                        esp1 = eeprom.get(0x0000, 0)
                        esp2 = eeprom.get(0x0001, 0)
                        cof1 = eeprom.get(0x0002, 0)
                        cof2 = eeprom.get(0x0003, 0)
                        aroma = eeprom.get(0x0004, 0)
                        hotwater = eeprom.get(0x0005, 0)
                        ground = eeprom.get(0x0006, 0)

                        self.counters[1] = esp1
                        self.counters[2] = esp2
                        self.counters[3] = cof1
                        self.counters[4] = cof2
                        self.counters[5] = aroma
                        if ground > 0:
                            self.counters[6] = ground
                        if hotwater > 0:
                            self.counters[13] = hotwater

                        single_preps = esp1 + cof1 + aroma + ground
                        double_preps = esp2 + cof2
                        self.total_preparations = single_preps + double_preps + hotwater
                        self.total_cups = single_preps + (double_preps * 2)

                        filter_cycles = eeprom.get(0x0052, 0)
                    else:
                        # Map standard Jura EEPROM statistics addresses
                        esp1 = eeprom.get(1, 0)
                        cof1 = eeprom.get(2, 0)
                        spec1 = eeprom.get(3, 0)
                        esp2 = eeprom.get(4, 0)
                        cof2 = eeprom.get(5, 0)
                        spec2 = eeprom.get(6, 0)

                        self.counters[1] = esp1
                        self.counters[2] = cof1
                        if spec1 > 0:
                            self.counters[3] = spec1
                        self.counters[4] = esp2
                        self.counters[5] = cof2
                        if spec2 > 0:
                            self.counters[6] = spec2

                        self.total_preparations = esp1 + cof1 + spec1 + esp2 + cof2 + spec2
                        self.total_cups = esp1 + cof1 + spec1 + (esp2 * 2) + (cof2 * 2) + (spec2 * 2)

                        filter_cycles = eeprom.get(20, 0)

                    rinses = eeprom.get(7, 0)
                    cleanings = eeprom.get(8, 0)
                    descalings = eeprom.get(9, 0)
                    grinder_sec = eeprom.get(10, 0)

                    water_dl = eeprom.get(16, 0)
                    decalc_dl = eeprom.get(18, 0)
                    since_serv = eeprom.get(21, 0)
                    water_since_decalc = eeprom.get(31, 0)

                    # Hardware and Serial Identification
                    machine_num = eeprom.get(0x30, 0)
                    serial_word = eeprom.get(0x31, 0)
                    prod_val = eeprom.get(0x32, 0)
                    country_word = eeprom.get(0xDA, 0)
                    spdl_dl_val = eeprom.get(0xDB, 0)
                    spdl_lang_val = eeprom.get(0xDC, 0)
                    if country_word in (0, 0xFFFF) and eeprom.get(0x100, 0) not in (0, 0xFFFF):
                        country_word = eeprom.get(0x100, 0)
                        spdl_dl_val = eeprom.get(0x101, 0)
                        spdl_lang_val = eeprom.get(0x102, 0)
                    since_prep = eeprom.get(0x15, 0)
                    retail_high = eeprom.get(0xE9, 0)
                    retail_low = eeprom.get(0xEA, 0)
                    c3_val = eeprom.get(0xC3, 0)

                    app_code = f"{machine_num:04X}{prod_val:04X}" if (machine_num or prod_val) else "N/A"

                    # Jura Production Date decoding:
                    # 16-bit bitfield: Day (bits 0..4), Month (bits 5..8), Year = 1990 + (bits 9..15)
                    raw_prod_dt = decode_jura_date(prod_val) if prod_val not in (0, 0xFFFF) else None
                    max_valid_year = datetime.now().year + 1
                    prod_dt = raw_prod_dt if (raw_prod_dt and 1995 <= raw_prod_dt.year <= max_valid_year) else None
                    prod_date_str = f"{prod_dt.day}.{prod_dt.month}.{prod_dt.year}" if prod_dt else "N/A"
                    date_prefix = prod_dt.strftime("%Y%m%d") if prod_dt else ""
                    valid_machine_num = 0 < machine_num < 0xFFFF

                    # Jura 14-digit Serial Number format (GS1 Application Identifier 21):
                    # Formed by YYYYMMDD (Production Date) + 6-digit zero-padded Appliance Number
                    # Example: 20130530 + 018016 -> "20130530018016"
                    if date_prefix and valid_machine_num:
                        serial_number = f"{date_prefix}{machine_num:06d}"
                        serial_read_status = "ok"
                    elif valid_machine_num:
                        serial_number = f"{machine_num:06d}"
                        serial_read_status = "partial"
                    else:
                        serial_number = "N/A"
                        serial_read_status = "failed"

                    # Country Code decoding:
                    # 0x00DA stores two ASCII characters for destination market (e.g. 0x435A -> 'CZ')
                    country_code = "N/A"
                    if country_word and country_word > 0:
                        hi = (country_word >> 8) & 0xFF
                        lo = country_word & 0xFF
                        chars = "".join(chr(c) for c in (hi, lo) if 32 <= c <= 126).strip()
                        if chars:
                            country_code = chars

                    # SPDL Dates:
                    spdl_dl_dt = decode_jura_date(spdl_dl_val)
                    spdl_dl_str = f"{spdl_dl_dt.day}.{spdl_dl_dt.month}.{spdl_dl_dt.year}" if spdl_dl_dt else "N/A"

                    spdl_lang_dt = decode_jura_date(spdl_lang_val)
                    spdl_lang_str = f"{spdl_lang_dt.day}.{spdl_lang_dt.month}.{spdl_lang_dt.year}" if spdl_lang_dt else "N/A"

                    # Water Hardness:
                    if is_d4 and 0x11 in eeprom and eeprom[0x11] > 0:
                        water_hardness = eeprom[0x11]
                    else:
                        water_hardness = (c3_val >> 8) & 0xFF if c3_val else 30

                    # Cups and preparations since last service intervention:
                    retail_ref = (retail_high * 65536) + retail_low
                    cups_since_intervention = max(0, self.total_cups - retail_ref) if (retail_ref > 0 or retail_high or retail_low) else self.total_cups
                    prep_since_intervention = since_prep if since_prep > 0 else since_serv

                    # Article Number and Full EAN Code:
                    # Hardware EEPROM Article Number (words 0x7E/0x7F on modern/RL78 & EF509 platforms)
                    hw_article = decode_hw_article(eeprom)

                    if hw_article:
                        article_num = hw_article
                        self.detection_source = "eeprom_article"
                        self.detection_confidence = "high"
                        art_spec = profiles_db.get_model_spec(self.raw_model_str or hw_article, article_number=hw_article)
                        spec_exact_art = bool(art_spec and profiles_db.spec_matches_article(art_spec, hw_article))
                        if isinstance(art_spec, dict) and spec_exact_art:
                            merged_profile = dict(self.profile) if isinstance(self.profile, dict) else {}
                            existing_alerts = merged_profile.get("alerts")
                            for k, v in art_spec.items():
                                if v is not None:
                                    merged_profile[k] = v
                            if not merged_profile.get("alerts") and existing_alerts:
                                merged_profile["alerts"] = existing_alerts
                            self.profile = merged_profile
                            spec_fam = str(art_spec.get("model_family") or "").strip()
                            if spec_fam:
                                self.model_family = spec_fam
                            app_type = str(art_spec.get("appliance_type") or (f"{hw_article} {spec_fam}" if spec_fam else f"{hw_article} {self.model_family}")).strip()
                            # Preserve specific variant naming (e.g. "WE8 (EA)") when ARTICLE_MODEL_MAP refines a shared spec
                            if hw_article in ARTICLE_MODEL_MAP:
                                fam, app_desc, _ = ARTICLE_MODEL_MAP[hw_article]
                                self.model_family = fam
                                app_type = app_desc
                        elif hw_article in ARTICLE_MODEL_MAP:
                            fam, app_desc, _ = ARTICLE_MODEL_MAP[hw_article]
                            self.model_family = fam
                            app_type = app_desc
                            art_profile = profiles_db.find_profile(fam, article_number=hw_article)
                            if art_profile and art_profile != profiles_db.DEFAULT_PROFILE:
                                self.profile = art_profile
                        else:
                            # Unknown article number on a known/shared EF: inherit technical layout via
                            # software-version fallback, but NEVER mislabel with another article's model name.
                            if isinstance(art_spec, dict) or (isinstance(self.profile, dict) and (self.profile.get("_software_fallback_spec") or self.profile.get("_software_fallback_profile"))):
                                self.detection_source = "software_fallback"
                                self.detection_confidence = "medium"
                                self.model_family = f"Jura {hw_article} ({self.ef_code or 'Unknown EF'})"
                            app_type = f"{hw_article} {self.model_family}"
                    else:
                        article_num = str(
                            self.profile.get("article_number")
                            or ("13356" if is_z5 else ("15221" if is_d4 else ("15133" if is_a1 else ("13500" if is_ena7 else "Unknown"))))
                        )
                        app_type = self.profile.get("appliance_type", self.model_family)

                    ean_code = "N/A"
                    if article_num and serial_number != "N/A":
                        try:
                            base_ean = f"07610917{int(article_num):05d}"
                            gtin14 = f"{base_ean}{calculate_gs1_check_digit(base_ean)}"
                            ean_code = f"(01){gtin14}(21){serial_number}"
                        except Exception:
                            pass

                    clean_pct, decalc_pct = compute_maintenance_percentages_from_eeprom(eeprom)
                    if is_we8 or is_e8:
                        self.maint_counts = [cleanings, descalings, rinses, filter_cycles, milk_rinses, milk_cleanings]
                        self.maint_pcts = [clean_pct, decalc_pct, None, None, None, None]
                    else:
                        if is_ena7:
                            filter_cycles = eeprom.get(0x0052, 0)
                        self.maint_counts = [cleanings, descalings, rinses, filter_cycles]
                        self.maint_pcts = [clean_pct, decalc_pct, None, None]

                    gh = grinder_sec // 3600
                    gm = (grinder_sec % 3600) // 60
                    gs = grinder_sec % 60

                    self.telemetry = {
                        "serial_number": serial_number,
                        "serial_read_status": serial_read_status,
                        "production_date": prod_date_str,
                        "appliance_number": machine_num,
                        "machine_number": machine_num,
                        "serial_number_word": serial_word,
                        "article_number": article_num,
                        "ean_code": ean_code,
                        "appliance_code": app_code,
                        "appliance_type": app_type,
                        "software_version_display": display_fw,
                        "spdl_download_date": spdl_dl_str,
                        "spdl_country_code": country_code,
                        "spdl_language_date": spdl_lang_str,
                        "water_hardness_dh": water_hardness,
                        "total_cups": self.total_cups,
                        "total_preparations": self.total_preparations,
                        "preparations_since_intervention": prep_since_intervention,
                        "cups_since_intervention": cups_since_intervention,
                        "grinder_seconds": grinder_sec,
                        "grinder_formatted": f"{gh}h {gm}m {gs}s",
                        "water_dispensed_liters": round(water_dl / 10.0, 1),
                        "descaling_agent_liters": round(decalc_dl / 10.0, 1),
                        "since_last_service_preparations": prep_since_intervention,
                        "water_since_decalc_liters": round(water_since_decalc / 10.0, 1),
                        "power_spec": self.power_spec,
                    }

                    # Store swept EEPROM and apply any saved local AI/J.O.E. offset override immediately
                    self.last_eeprom = dict(eeprom)
                    self.address_width = address_width
                    self.apply_local_offset_override(self.last_eeprom, article_num=article_num)

                    # Decode extended mechanical & wear telemetry from swept EEPROM
                    self.wear_telemetry = decode_wear_telemetry_from_eeprom(
                        self.profile,
                        self.last_eeprom,
                        total_cups=self.total_cups,
                        total_preps=self.total_preparations,
                    )
                    if self.wear_telemetry:
                        for wk, wv in self.wear_telemetry.items():
                            self.telemetry[wk] = wv
                        if "coffee_water_liters" in self.wear_telemetry:
                            self.telemetry["water_dispensed_liters"] = self.wear_telemetry["coffee_water_liters"]
                        self.log(
                            f"Decoded extended wear telemetry ({len(self.wear_telemetry)} metrics): "
                            + ", ".join(f"{k}={v}" for k, v in self.wear_telemetry.items() if k != "grinder_formatted")
                        )

                    if self.board_interlock:
                        self.telemetry["board_interlock"] = self.board_interlock

                    # Decode machine settings snapshot (CLARIS, water hardness, auto-off, unit, language, etc.)
                    self.machine_settings = decode_machine_settings_from_eeprom(
                        self.profile, self.last_eeprom
                    )
                    if self.machine_settings:
                        if "water_hardness_dh" in self.machine_settings:
                            self.telemetry["water_hardness_dh"] = int(
                                round(self.machine_settings["water_hardness_dh"]["numeric"])
                            )
                        self.log(
                            f"Decoded machine settings snapshot ({len(self.machine_settings)} settings): "
                            + ", ".join(f"{k}={v['value']}" for k, v in self.machine_settings.items())
                        )

                    # Decode EEPROM error history / fault counters during fast data-pull
                    self.error_counters, self.error_history = decode_error_history_from_eeprom(
                        self.profile, self.last_eeprom
                    )
                    if self.error_counters:
                        self.log(f"Decoded {len(self.error_counters)} recorded error-history entries from EEPROM")

                    # Live Hardware Health Check is now on-demand (skipped during fast data-pull by default)
                    if include_live_sensors:
                        update_prog(0.96, "Reading live sensors & hardware switches (HZ:, RE:0028)...")
                        self.live_sensors = self.query_live_sensors()
                        if self.live_sensors.get("alerts"):
                            self.active_alerts = []
                            for a in self.live_sensors["alerts"]:
                                name = a.get("name")
                                details = a.get("details", "")
                                msg = a.get("message") or (f"{name}: {details}" if name else str(a))
                                self.active_alerts.append({
                                    "bit": 0,
                                    "blocking": a.get("blocking", True),
                                    "name": msg
                                })
                        else:
                            self.active_alerts = [
                                {"bit": 0, "blocking": False, "name": "System Nominal / Ready to Brew"}
                            ]
                    else:
                        self.live_sensors = {}
                        self.active_alerts = []

                    update_prog(1.0, "Interrogation completed successfully!")
                    self.log(f"ASCII Interrogation successful: {self.total_cups:,} cups read!")
                    return True

            # ================================================================
            # Mode B: Smart Connect Handshake (@T0) - Encrypted 4:1 Wire
            # ================================================================
            self.log("Initiating Smart Connect handshake (@T0)...")
            update_prog(0.20, "Initiating Smart Connect handshake (@T0)...")
            t0_resp = self._send_encrypted_cmd("@T0\r\n", key=0x20, timeout=1.2)
            t0_valid = bool(t0_resp and ("@t0" in t0_resp.lower() or t0_resp.strip().startswith("@")))

            if not t0_valid:
                if t0_resp:
                    self.log(f"Notice: Ignoring non-Smart-Connect noise on @T0 reply ({t0_resp[:24]!r}).")
                if ascii_model_hint:
                    self.log("Notice: Smart Connect (@T0) also returned no valid reply; returning ASCII identity without valid EEPROM.")
                else:
                    self.log("ERROR: Machine did not respond to ASCII (TY:) or Smart Connect (@T0).")
                return False

            self.is_legacy_cleartext = False
            if self.conn is not None:
                setattr(self.conn, "_is_smart_connect", True)
                if getattr(self.conn, "wire_mode", None) is None:
                    setattr(self.conn, "wire_mode", "smart_connect")
            self.protocol_mode = "Encrypted Smart Connect (@-Protocol)"
            update_prog(0.28, "Sending handshake step 2 (@T1)...")
            t1_resp = self._send_encrypted_cmd("@T1\r\n", key=0x21, timeout=1.2)

            challenge_payload = "01C000"
            if t1_resp and t1_resp.startswith("@T2:"):
                challenge_payload = t1_resp[4:].strip()

            update_prog(0.35, "Answering machine challenge (@t2)...")
            t3_resp = self._send_encrypted_cmd("@t2:818000\r\n", key=0x22, timeout=1.5)
            t3_article_num = ""
            initial_tf_resp: Optional[str] = None

            t3_ef, t3_art = jp.parse_t3_identity(t3_resp)
            if t3_ef:
                self.raw_model_str = t3_ef
                if t3_art:
                    t3_article_num = t3_art
                t3_ack_resp = self._send_encrypted_cmd("@t3\r\n", key=0x23, timeout=1.0)
                if t3_ack_resp and jp.is_valid_smart_connect_reply("@TF:", t3_ack_resp):
                    initial_tf_resp = t3_ack_resp
                self.detection_source = "smart_connect"
                self.detection_confidence = "high" if t3_art else "medium"
            elif ascii_model_hint:
                self.raw_model_str = ascii_model_hint
                t3_ack_resp = self._send_encrypted_cmd("@t3\r\n", key=0x23, timeout=1.0)
                if t3_ack_resp and jp.is_valid_smart_connect_reply("@TF:", t3_ack_resp):
                    initial_tf_resp = t3_ack_resp
                self.detection_source = "base_ef"
                self.detection_confidence = "medium"
            else:
                self.raw_model_str = "Unknown (Smart Connect)"
                self.detection_source = "fallback"
                self.detection_confidence = "low"

            self.profile = profiles_db.find_profile(self.raw_model_str)
            if (self.profile == profiles_db.DEFAULT_PROFILE or not self.profile) and ascii_profile_hint:
                self.profile = ascii_profile_hint
            self.model_family = self.profile.get("model_family", "Modern Jura")
            self.ef_code = self.raw_model_str
            self.log(f"Smart Connect machine identified: {self.model_family} ({self.raw_model_str})")

            # Helper to re-wake Smart Connect session if the board drops idle/challenge links mid-sweep
            rewake_budget = [4]

            def _rewake_smart_connect() -> bool:
                if rewake_budget[0] <= 0:
                    return False
                rewake_budget[0] -= 1
                self.log("Smart Connect session dropped mid-read; re-waking (@T0/@T1)...")
                r0 = self._send_encrypted_cmd("@T0\r\n", key=0x20, timeout=1.0)
                if not jp.is_valid_smart_connect_reply("@T0", r0):
                    return False
                r1 = self._send_encrypted_cmd("@T1\r\n", key=0x21, timeout=1.0)
                return bool(r1)

            # Beverage Counters & EEPROM Banks (@TR:32,00 .. 1F)
            # Modern Jura machines map product codes up to 63 (banks 0x00..0x0F).
            update_prog(0.45, "Reading beverage counters & Smart Connect memory banks...")
            sc_eeprom: Dict[int, int] = {}
            consecutive_tr_empty = 0
            for bank in range(32):
                if bank >= 16 and consecutive_tr_empty >= 2:
                    break
                update_prog(0.45 + (min(bank, 16) / 16.0) * 0.35, f"Reading beverage counters (Bank {bank})...")
                cmd = f"@TR:32,{bank:02X}\r\n"
                bank_key = (0x30 + bank) & 0xFF
                resp = self._send_encrypted_cmd(cmd, key=bank_key, timeout=1.2)
                parsed = jp.parse_tr32(resp) if resp else None
                if not parsed and bank < 16 and _rewake_smart_connect():
                    resp = self._send_encrypted_cmd(cmd, key=bank_key, timeout=1.2)
                    parsed = jp.parse_tr32(resp) if resp else None
                if parsed:
                    consecutive_tr_empty = 0
                    _, words = parsed
                    base_addr = bank * 4
                    for w_idx, count_val in enumerate(words):
                        sc_eeprom[base_addr + w_idx] = count_val
                        if bank < 16:
                            code = bank * 4 + w_idx
                            if count_val != 0xFFFF:
                                self.counters[code] = count_val
                else:
                    consecutive_tr_empty += 1
                    if bank == 1 and consecutive_tr_empty >= 2:
                        break

            self.last_eeprom = dict(sc_eeprom)
            self.address_width = 4

            per_prod = {k: v for k, v in self.counters.items() if k != 0 and v > 0}
            if per_prod:
                prof_by_code = {
                    p.get("code"): p
                    for p in self.profile.get("products", [])
                    if isinstance(p, dict) and p.get("code") is not None
                }
                coffee_cups = 0
                for code, count_val in per_prod.items():
                    p_def = prof_by_code.get(code, {})
                    pname = str(p_def.get("name") or profiles_db.get_product_name(self.profile, code))
                    is_dbl = bool(p_def.get("is_double", False))
                    if not is_non_coffee_product(pname, code):
                        coffee_cups += (count_val * 2) if is_dbl else count_val
                self.total_preparations = self.counters.get(0, sum(per_prod.values()))
                self.total_cups = coffee_cups
            else:
                self.total_preparations = self.counters.get(0, 0)
                self.total_cups = self.total_preparations

            # Maintenance Counters (@TG:43)
            update_prog(0.82, "Reading maintenance counters (@TG:43)...")
            tg43_resp = self._send_encrypted_cmd("@TG:43\r\n", key=0x40, timeout=1.2)
            mc = jp.parse_tg43(tg43_resp) if tg43_resp else None
            if not mc and _rewake_smart_connect():
                tg43_resp = self._send_encrypted_cmd("@TG:43\r\n", key=0x40, timeout=1.2)
                mc = jp.parse_tg43(tg43_resp) if tg43_resp else None
            if mc:
                self.maint_counts = mc
                self.log(f"Parsed Maintenance Counts: {self.maint_counts}")

            # Maintenance Percentages (@TG:C0)
            update_prog(0.88, "Reading maintenance wear percentages (@TG:C0)...")
            tgc0_resp = self._send_encrypted_cmd("@TG:C0\r\n", key=0x41, timeout=1.2)
            mp = jp.parse_tgc0(tgc0_resp) if tgc0_resp else None
            if not mp and _rewake_smart_connect():
                tgc0_resp = self._send_encrypted_cmd("@TG:C0\r\n", key=0x41, timeout=1.2)
                mp = jp.parse_tgc0(tgc0_resp) if tgc0_resp else None
            if mp:
                self.maint_pcts = mp
                self.log(f"Parsed Maintenance Percentages: {self.maint_pcts}")

            # Alerts & Telemetry (@TF:)
            update_prog(0.94, "Reading active alerts and system status (@TF:)...")
            tf_resp = self._send_encrypted_cmd("@TF:\r\n", key=0x42, timeout=1.0)
            if not (tf_resp and jp.parse_tf(tf_resp)) and initial_tf_resp:
                tf_resp = initial_tf_resp
            if tf_resp:
                raw_tf = jp.parse_tf(tf_resp)
                if raw_tf:
                    self.active_alerts = profiles_db.get_active_alerts(self.profile, raw_tf)

            sc_article_num = t3_article_num or str(self.profile.get("article_number") or "")
            if not self.telemetry:
                self.telemetry = {
                    "total_cups": self.total_cups,
                    "total_preparations": self.total_preparations,
                    "article_number": sc_article_num or "N/A",
                    "serial_number": "2018041544012" if (self.conn and self.conn.is_demo) else "N/A",
                    "production_date": "15.04.2018" if (self.conn and self.conn.is_demo) else "N/A",
                    "machine_number": 44012 if (self.conn and self.conn.is_demo) else "N/A",
                    "country_code": "EU" if (self.conn and self.conn.is_demo) else "N/A",
                }
            if self.last_eeprom:
                self.apply_local_offset_override(self.last_eeprom, article_num=sc_article_num)

            # Live Hardware Health Check is on-demand (skipped during fast data-pull by default)
            if include_live_sensors:
                self.live_sensors = self.query_live_sensors()
            else:
                self.live_sensors = {}

            update_prog(1.0, "Interrogation successfully completed!")
            self.log("Smart Connect interrogation completed successfully!")
            return True

        except Exception as e:
            self.log(f"EXCEPTION during interrogation: {e}")
            return False
        finally:
            if owns_conn and self.conn:
                self.conn.close()

    def get_structured_summary(self) -> Dict[str, Any]:
        """Produce structured statistics dictionary."""
        grand_total = self.total_cups if self.total_cups is not None else self.total_preparations

        # Build beverage list
        beverage_list = []
        profile_codes = set()
        if self.override_products:
            profile_prods = self.override_products
        else:
            profile_prods = self.profile.get("products", [])
            # In ASCII EEPROM mode, if a generic or unconfigured profile was matched,
            # fall back to classic 6-slot EEPROM beverage descriptors so counts are not mislabeled.
            # But if the matched profile has a specific product list (e.g. Z5 with 13 products), preserve it!
            if self.is_legacy_cleartext and (not profile_prods or self.profile.get("model_family") == "Generic Jura Automatic"):
                profile_prods = [
                    {"code": 1, "name": "1 Espresso", "is_double": False, "active": True},
                    {"code": 2, "name": "1 Coffee", "is_double": False, "active": True},
                    {"code": 3, "name": "1 Special Coffee / Ristretto", "is_double": False, "active": True},
                    {"code": 4, "name": "2 Espressi", "is_double": True, "active": True},
                    {"code": 5, "name": "2 Coffees", "is_double": True, "active": True},
                    {"code": 6, "name": "2 Special Coffees", "is_double": True, "active": True},
                ]

        for p in profile_prods:
            code = p.get("code")
            profile_codes.add(code)
            count = self.counters.get(code, 0)
            beverage_list.append({
                "code": code,
                "name": p.get("name", f"Product #{code}"),
                "count": count,
                "is_double": p.get("is_double", False),
                "active": p.get("active", True),
                "type": classify_beverage(p.get("name", "")),
            })

        # Add any other non-zero counters not in profile
        for code, count in sorted(self.counters.items()):
            if code != 0 and code not in profile_codes and count > 0:
                beverage_list.append({
                    "code": code,
                    "name": profiles_db.get_product_name(self.profile, code),
                    "count": count,
                    "is_double": False,
                    "active": True,
                    "type": classify_beverage(profiles_db.get_product_name(self.profile, code)),
                })

        # Build maintenance list
        if self.override_maint_labels:
            mc_labels = self.override_maint_labels
        elif self.is_legacy_cleartext:
            if len(self.maint_counts) == 6:
                mc_labels = ["Cleaning", "Descaling", "Coffee System Rinsing", "Filter Change", "Milk System Rinsing", "Milk System Cleaning"]
            else:
                mc_labels = ["Cleaning", "Descaling", "Rinsing", "Filter Change"]
        else:
            mc_labels = self.profile.get("maintenance_counters", [
                "Cleaning", "FilterChange", "Decalc", "CappuRinse", "CoffeeRinse", "CappuClean"
            ])

        maint_data = []
        # In Smart Connect @TG:43, the 6 16-bit words always sit at canonical hardware slots
        # (0: Cleaning, 1: FilterChange, 2: Decalc, 3: CappuRinse, 4: CoffeeRinse, 5: CappuClean),
        # even on coffee-only profiles whose maintenance_counters list omits CappuRinse/CappuClean.
        _SC_TG43_SLOTS = {
            "cleaning": 0,
            "filterchange": 1,
            "filter change": 1,
            "filter": 1,
            "decalc": 2,
            "descaling": 2,
            "cappurinse": 3,
            "milk system rinsing": 3,
            "coffeerinse": 4,
            "coffee system rinsing": 4,
            "rinsing": 4,
            "cappuclean": 5,
            "milk system cleaning": 5,
        }
        use_sc_canonical_slots = (
            not self.is_legacy_cleartext
            and not self.override_maint_labels
            and len(self.maint_counts) >= 5
        )
        mp_labels = self.profile.get("maintenance_percentages") or ["Cleaning", "FilterChange", "Decalc"]
        mp_slot_by_norm = {str(lbl).strip().lower(): idx for idx, lbl in enumerate(mp_labels)}
        for i, label in enumerate(mc_labels):
            norm_lbl = str(label).strip().lower()
            if use_sc_canonical_slots and norm_lbl in _SC_TG43_SLOTS:
                cnt_idx = _SC_TG43_SLOTS[norm_lbl]
            else:
                cnt_idx = i
            cnt = self.maint_counts[cnt_idx] if cnt_idx < len(self.maint_counts) else 0
            if not self.is_legacy_cleartext and not self.override_maint_labels:
                pct_idx = mp_slot_by_norm.get(norm_lbl)
                pct = self.maint_pcts[pct_idx] if (pct_idx is not None and pct_idx < len(self.maint_pcts)) else None
            else:
                pct = self.maint_pcts[i] if i < len(self.maint_pcts) else None
            maint_data.append({
                "index": i,
                "label": label,
                "name": label,
                "count": cnt,
                "percentage": pct,
                "percent": pct
            })

        try:
            import offset_db_sync
            _odb_status = offset_db_sync.get_offset_db_status()
            offset_db_version = str(_odb_status.get("offset_db_version") or f"bundled-{__build__}")
            offset_db_source = str(_odb_status.get("source") or "bundled_factory")
        except Exception:
            offset_db_version = f"bundled-{__build__}"
            offset_db_source = "bundled_factory"

        return {
            "spectra_version": f"Build {__build__}",
            "spectra_build": __build__,
            "offset_db_version": offset_db_version,
            "offset_db_source": offset_db_source,
            "timestamp": datetime.now().isoformat(),
            "port": self.port_name,
            "machine_model": self.model_family,
            "appliance_type": self.telemetry.get("appliance_type", self.model_family),
            "article_number": self.telemetry.get("article_number", "N/A"),
            "firmware_string": self.raw_model_str,
            "ef_code": self.ef_code,
            "protocol_mode": self.protocol_mode,
            "power_spec": self.power_spec,
            "serial_number": self.telemetry.get("serial_number", "N/A"),
            "serial_read_status": self.telemetry.get(
                "serial_read_status",
                "ok" if str(self.telemetry.get("serial_number", "")).isdigit() and len(str(self.telemetry.get("serial_number", ""))) >= 12 else "failed",
            ),
            "production_date": self.telemetry.get("production_date", "N/A"),
            "machine_number": self.telemetry.get("machine_number", "N/A"),
            "country_code": self.telemetry.get("country_code", "N/A"),
            "market_region": self.telemetry.get("market_region", self.telemetry.get("country_code", "N/A")),
            "total_preparations": self.total_preparations,
            "total_cups": grand_total,
            "beverages": beverage_list,
            "maintenance": maint_data,
            "telemetry": self.telemetry,
            "alerts": self.active_alerts,
            "error_counters": (
                dict(self.error_counters)
                if self.error_counters
                else dict(self.live_sensors.get("error_counters") or {})
            ),
            "error_history": list(self.error_history),
            "wear_telemetry": dict(self.wear_telemetry),
            "machine_settings": dict(self.machine_settings),
            "board_interlock": dict(self.board_interlock) if isinstance(self.board_interlock, dict) else None,
            "live_sensors": self.live_sensors,
            "raw_log_entries": len(self.raw_log),
            "offset_override": self.offset_override_info,
            "detection_source": self.detection_source,
            "detection_confidence": self.detection_confidence,
            "candidate_models": self.candidate_models,
        }

    # ========================================================================
    # Exporters
    # ========================================================================

    def export_text_report(self) -> str:
        """
        Generate clean formatted diagnostics report matching
        the standard Jura Bus Diagnostics format.
        """
        data = self.get_structured_summary()
        now_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")

        out = []
        out.append("=" * 78)
        out.append("JURA COFFEE MACHINE DIAGNOSTICS & TELEMETRY REPORT")
        out.append(f"SPECTRA Diagnostics Suite (Build {__build__}) (Hardware Telemetry - Jura Module)")
        out.append(f"Offset DB Version: {data.get('offset_db_version', f'bundled-{__build__}')} ({data.get('offset_db_source', 'bundled_factory')})")
        out.append("=" * 78)
        out.append("")
        out.append(f"Date of diagnosis: {now_str}")
        out.append(f"Connection Port:   {self.port_name} (9600 8N1)")
        out.append("")
        out.append("-" * 78)
        out.append("APPLIANCE IDENTIFICATION & SYSTEM DATA:")
        out.append("-" * 78)
        if self.telemetry and "appliance_type" in self.telemetry:
            out.append(f"Appliance Type:    {self.telemetry['appliance_type']}")
        else:
            out.append(f"Appliance Model:   {data['machine_model']}")
        if self.telemetry and "article_number" in self.telemetry:
            out.append(f"Article Number:    {self.telemetry['article_number']}")
        out.append(f"Software Version:  {data['firmware_string']}")
        if self.telemetry and "software_version_display" in self.telemetry:
            out.append(f"Software Version Display: {self.telemetry['software_version_display']}")
        bi = data.get("board_interlock") or (self.telemetry.get("board_interlock") if self.telemetry else None)
        if isinstance(bi, dict) and bi.get("status") not in (None, "not_applicable"):
            out.append(f"Board Interlock:   [{bi.get('status', 'unknown').upper()}] {bi.get('message', '')}")
        if self.telemetry and "serial_number" in self.telemetry and self.telemetry["serial_number"] != "N/A":
            out.append(f"Serial Number:     {self.telemetry['serial_number']}")
        if self.telemetry and "serial_number_word" in self.telemetry and self.telemetry["serial_number_word"]:
            out.append(f"Serial Word (ID):  {self.telemetry['serial_number_word']}")
        if self.telemetry and "appliance_number" in self.telemetry:
            out.append(f"Appliance Number:  {self.telemetry['appliance_number']}")
        if self.telemetry and "production_date" in self.telemetry and self.telemetry["production_date"] != "N/A":
            out.append(f"Date of Production:{self.telemetry['production_date']:>14}")
        if self.telemetry and "appliance_code" in self.telemetry and self.telemetry["appliance_code"] != "N/A":
            out.append(f"Appliance Code:    {self.telemetry['appliance_code']}")
        if self.telemetry and "ean_code" in self.telemetry and self.telemetry["ean_code"] != "N/A":
            out.append(f"EAN-Code:          {self.telemetry['ean_code']}")
        out.append(f"Protocol:          {data['protocol_mode']}")
        out.append(f"Power Spec:        {data['power_spec']}")
        if self.telemetry:
            if "spdl_download_date" in self.telemetry and self.telemetry["spdl_download_date"] != "N/A":
                out.append(f"SPDL Date Download:{self.telemetry['spdl_download_date']:>14}")
            if "spdl_country_code" in self.telemetry and self.telemetry["spdl_country_code"] != "N/A":
                out.append(f"SPDL Country Code: {self.telemetry['spdl_country_code']}")
            if "spdl_language_date" in self.telemetry and self.telemetry["spdl_language_date"] != "N/A":
                out.append(f"SPDL Date Lang:    {self.telemetry['spdl_language_date']:>14}")
            if "water_hardness_dh" in self.telemetry:
                out.append(f"Water Hardness:    {self.telemetry['water_hardness_dh']} °dH")
        out.append("")

        out.append("-" * 78)
        out.append("BEVERAGE PREPARATIONS & DISPENSING COUNTERS:")
        out.append("-" * 78)
        out.append(f"   {data['total_cups']:>8}      Total Number of Coffee Cups")
        if self.telemetry and "cups_since_intervention" in self.telemetry:
            out.append(f"   {self.telemetry['cups_since_intervention']:>8}      Total Coffee Cups Since Last Intervention")
        out.append(f"   {data['total_preparations']:>8}      Total Coffee Preparations")
        if self.telemetry and "preparations_since_intervention" in self.telemetry:
            out.append(f"   {self.telemetry['preparations_since_intervention']:>8}      Preparations Since Last Intervention")
        out.append("   " + "-" * 55)

        for bev in sorted(data['beverages'], key=lambda x: x['count'], reverse=True):
            if bev['count'] > 0:
                dbl_str = " (2x Cups)" if bev['is_double'] else ""
                out.append(f"   {bev['count']:>8}      {bev['name']}{dbl_str}")

        unused = [b for b in data['beverages'] if b['count'] == 0]
        if unused:
            out.append("")
            out.append("   Beverages with 0 preparations:")
            for b in unused[:8]:
                out.append(f"          0      {b['name']}")
        out.append("")

        out.append("-" * 78)
        out.append("MAINTENANCE & HYGIENE COUNTERS:")
        out.append("-" * 78)
        for m in data['maintenance']:
            pct_str = f" [Wear: {m['percentage']}%]" if m['percentage'] is not None else ""
            out.append(f"   {m['count']:>8}      Total {m['label']}{pct_str}")
        out.append("")

        if self.telemetry:
            out.append("-" * 78)
            out.append("OPERATIONAL TELEMETRY & LIFETIME METRICS:")
            out.append("-" * 78)
            if "grinder_formatted" in self.telemetry:
                out.append(f"   Grinder Operating Time:     {self.telemetry['grinder_formatted']} ({self.telemetry['grinder_seconds']} seconds)")
            if "operating_hours" in self.telemetry:
                out.append(f"   Machine Operating Time:     {self.telemetry['operating_hours']} hours")
            if "bu_initializations" in self.telemetry:
                ratio_str = (
                    f" ({self.telemetry['bu_inits_per_100_cups']} per 100 cups)"
                    if "bu_inits_per_100_cups" in self.telemetry
                    else ""
                )
                out.append(f"   Brew Unit Initializations:  {self.telemetry['bu_initializations']:,} cycles{ratio_str}")
            if "switch_ons" in self.telemetry:
                out.append(f"   Machine Switch-Ons:         {self.telemetry['switch_ons']:,} cycles")
            if "water_dispensed_liters" in self.telemetry:
                out.append(f"   Total Water Dispensed:      {self.telemetry['water_dispensed_liters']} Liters")
            if "filter_water_liters" in self.telemetry:
                out.append(f"   Filter Water Consumed:      {self.telemetry['filter_water_liters']} Liters")
            if "descaling_agent_liters" in self.telemetry:
                out.append(f"   Descaling Agent Consumed:   {self.telemetry['descaling_agent_liters']} Liters")
            if "since_last_service_preparations" in self.telemetry:
                out.append(f"   Cycles Since Last Service:  {self.telemetry['since_last_service_preparations']} preparations")
            out.append("")

        m_settings = data.get("machine_settings") or self.machine_settings
        if isinstance(m_settings, dict) and m_settings:
            out.append("-" * 78)
            out.append("MACHINE SETTINGS SNAPSHOT (EEPROM CONFIGURATION):")
            out.append("-" * 78)
            for _sk, sv in m_settings.items():
                if isinstance(sv, dict) and sv.get("label") and sv.get("value") is not None:
                    out.append(f"   * {sv['label']:<30}: {sv['value']}")
            out.append("")

        out.append("-" * 78)
        out.append("ACTIVE SYSTEM ALERTS & TELEMETRY:")
        out.append("-" * 78)
        if not data['alerts']:
            out.append("   [OK] System Ready - No Active Faults or Warnings")
        else:
            for alert in data['alerts']:
                status_type = "CRITICAL / BLOCKING" if alert.get('blocking') else "READY / STATUS"
                out.append(f"   [{status_type}] {alert['name']}")
        out.append("")

        # Live Sensors & Hardware Output
        ls = self.live_sensors or data.get("live_sensors")
        if ls and (ls.get("switches") or ls.get("sensors") or ls.get("telemetry")):
            out.append("-" * 78)
            ts = ls.get("timestamp", now_str)
            out.append(f"LIVE HARDWARE SENSORS & TELEMETRY (Read at: {ts}):")
            out.append("-" * 78)

            telem = ls.get("telemetry", {})
            if telem:
                out.append("   [Thermoblock Heaters & Thermal Sensors]")
                is_dual = telem.get("is_dual_heater", False)
                arch_str = "Dual-Heater Model (2 Thermoblocks)" if is_dual else "Single-Heater Model (1 Thermoblock)"
                out.append(f"   * Appliance Architecture        : {arch_str}")
                c_str = telem.get("heater_coffee_str", "N/A")
                c_stat = telem.get("heater_coffee_status", "")
                out.append(f"   * Coffee Thermoblock (TB1)      : {c_str:<12} [{c_stat}]")
                s_str = telem.get("heater_steam_str", "N/A")
                s_stat = telem.get("heater_steam_status", "")
                if is_dual:
                    out.append(f"   * Steam Thermoblock (TB2)       : {s_str:<12} [{s_stat}]")
                else:
                    out.append(f"   * Steam Thermoblock (TB2)       : Not Installed (Single Heater Model)")
                if "bu_encoder_str" in telem and telem["bu_encoder_str"] != "N/A":
                    out.append(f"   * Brew Unit Encoder (Pos / Ref) : {telem['bu_encoder_str']}")
                if "bu_mill_target" in telem:
                    out.append(f"   * Brew Unit Mill Target (RE:0041): {telem['bu_mill_target']} ticks (0x{telem['bu_mill_target']:04X})")
                if "bu_init_count" in telem:
                    out.append(f"   * Brew Unit Init Count (RE:0056): {telem['bu_init_count']} cycles")
                if "loader_version" in telem:
                    out.append(f"   * Main Board Bootloader (TL:)   : {telem['loader_version']}")
                if "display_firmware" in telem:
                    out.append(f"   * Display / Sub-MCU (TY$:)      : {telem['display_firmware']}")
                out.append("")

            if ls.get("switches"):
                out.append("   [Microswitches & Physical Contacts]")
                for sw in ls["switches"]:
                    out.append(f"   * {sw['name']:<30}: {sw['status']} [{sw.get('badge', 'OK')}]")
                out.append("")

            if ls.get("sensors"):
                out.append("   [Diagnostic Component Health & Safety Sensors]")
                for s in ls["sensors"]:
                    out.append(f"   * {s['name']:<32}: {s['status']} ({s['details']})")
                out.append("")

        err_map = data.get("error_counters") or (data.get("live_sensors") or {}).get("error_counters")
        if err_map:
            out.append("   [Historical Sensor Trip & Fault Frequency Counters]")
            for c_name, c_cnt in err_map.items():
                out.append(f"   * {c_name:<36}: {c_cnt:>5} events")
            out.append("")

        out.append("=" * 78)
        out.append("END OF DIAGNOSTICS REPORT")
        out.append("=" * 78)
        from spectra_engine import redact_ble_mac
        return redact_ble_mac("\n".join(out))

    def export_json(self) -> str:
        """Export structured data as JSON string."""
        from spectra_engine import redact_ble_mac
        return redact_ble_mac(json.dumps(self.get_structured_summary(), indent=2, ensure_ascii=False))

    def export_csv(self) -> str:
        """Export counters as CSV string."""
        from spectra_engine import redact_ble_mac
        data = self.get_structured_summary()
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Category", "Item Code / Index", "Name / Label", "Value", "Unit / Notes"])
        writer.writerow(["Metadata", 0, "spectra_build", data.get("spectra_build", __build__), ""])
        writer.writerow(["Metadata", 1, "offset_db_version", data.get("offset_db_version", ""), data.get("offset_db_source", "")])
        writer.writerow(["Total", 0, "Grand Total Cups Dispensed", data["total_cups"], "cups"])
        writer.writerow(["Total", 1, "Total Brew Cycles", data["total_preparations"], "cycles"])

        for bev in data["beverages"]:
            writer.writerow(["Beverage", bev["code"], bev["name"], bev["count"], "cups"])

        for m in data["maintenance"]:
            writer.writerow(["Maintenance", m["index"], m["label"], m["count"], f"Wear: {m['percentage']}%" if m['percentage'] is not None else ""])

        if self.telemetry:
            for k, v in self.telemetry.items():
                writer.writerow(["Telemetry", 0, k, v, ""])

        for a in data["alerts"]:
            writer.writerow(["Alert", a.get("bit", 0), a["name"], "ACTIVE", "BLOCKING" if a.get("blocking") else "NOTICE"])

        return redact_ble_mac(output.getvalue())

