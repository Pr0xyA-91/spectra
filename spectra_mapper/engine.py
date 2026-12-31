#!/usr/bin/env python3
"""SPECTRA Memory Mapper core EEPROM sweep, classification, and differential engine."""

import os
import re
import json
import time
import datetime
from typing import Dict, List, Tuple, Optional, Any, Set

import serial_io
import profiles_db
from spectra_stats.decoders import decode_hw_article

try:
    from version import __version__, __build__
except ImportError:
    __build__ = "20261112.1820"
    __version__ = f"Build {__build__}"

# Native Rust Core Acceleration Bridge (spectra_py)
try:
    import spectra_py as _rust_core
    HAS_RUST_CORE = True
except ImportError:
    _rust_core = None
    HAS_RUST_CORE = False

from spectra_mapper.models import (
    STATUS_MAPPED,
    STATUS_THEORETICAL,
    STATUS_UNKNOWN,
    STATUS_BLANK,
    SAFE_READ_PREFIXES,
    FORBIDDEN_WRITE_COMMANDS,
    TWO_DIGIT_ADDRESS_EFS,
    UNIVERSAL_REGISTERS,
    THEORETICAL_REGISTERS,
    RegisterEntry,
    MemorySnapshot,
)

SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Verified Nivona EF573 (Nivona Serial Block 1: 0x0164..0x01E8 -> word addresses 0x00B2..0x00F4)
NIVONA_EF573_REGISTERS: Dict[int, Dict[str, Any]] = {
    0x00B2: {"name": "EF573_Grinding_Corr_S1_S12", "desc": "Grinding time correction sector 1 (low byte, %) & sector 1+2 (high byte, %)", "category": "calibration", "unit": "%"},
    0x00B3: {"name": "EF573_Grinding_S3_Water_Hardness", "desc": "Grinding time correction sector 3 (low byte, %) & water hardness (high byte)", "category": "settings", "unit": "cfg"},
    0x00B6: {"name": "EF573_Espresso_Low", "desc": "Espresso counter (uint32 LE low word, 0x016C)", "category": "counters", "unit": "cups"},
    0x00B7: {"name": "EF573_Espresso_High", "desc": "Espresso counter (uint32 LE high word, 0x016E)", "category": "counters", "unit": "cups"},
    0x00B8: {"name": "EF573_White_Coffee_Low", "desc": "White Coffee counter (uint32 LE low word, 0x0170)", "category": "counters", "unit": "cups"},
    0x00B9: {"name": "EF573_White_Coffee_High", "desc": "White Coffee counter (uint32 LE high word, 0x0172)", "category": "counters", "unit": "cups"},
    0x00BA: {"name": "EF573_Coffee_Lungo_Low", "desc": "Coffee Lungo counter (uint32 LE low word, 0x0174)", "category": "counters", "unit": "cups"},
    0x00BB: {"name": "EF573_Coffee_Lungo_High", "desc": "Coffee Lungo counter (uint32 LE high word, 0x0176)", "category": "counters", "unit": "cups"},
    0x00BC: {"name": "EF573_Americano_Low", "desc": "Americano counter (uint32 LE low word, 0x0178)", "category": "counters", "unit": "cups"},
    0x00BD: {"name": "EF573_Americano_High", "desc": "Americano counter (uint32 LE high word, 0x017A)", "category": "counters", "unit": "cups"},
    0x00BE: {"name": "EF573_Cappuccino_Low", "desc": "Cappuccino counter (uint32 LE low word, 0x017C)", "category": "counters", "unit": "cups"},
    0x00BF: {"name": "EF573_Cappuccino_High", "desc": "Cappuccino counter (uint32 LE high word, 0x017E)", "category": "counters", "unit": "cups"},
    0x00C0: {"name": "EF573_Latte_Macchiato_Low", "desc": "Latte Macchiato counter (uint32 LE low word, 0x0180)", "category": "counters", "unit": "cups"},
    0x00C1: {"name": "EF573_Latte_Macchiato_High", "desc": "Latte Macchiato counter (uint32 LE high word, 0x0182)", "category": "counters", "unit": "cups"},
    0x00C2: {"name": "EF573_Warm_Milk_Low", "desc": "Warm Milk counter (uint32 LE low word, 0x0184)", "category": "counters", "unit": "preps"},
    0x00C3: {"name": "EF573_Warm_Milk_High", "desc": "Warm Milk counter (uint32 LE high word, 0x0186)", "category": "counters", "unit": "preps"},
    0x00C4: {"name": "EF573_Hot_Water_Low", "desc": "Hot Water counter (uint32 LE low word, 0x0188)", "category": "counters", "unit": "preps"},
    0x00C5: {"name": "EF573_Hot_Water_High", "desc": "Hot Water counter (uint32 LE high word, 0x018A)", "category": "counters", "unit": "preps"},
    0x00C6: {"name": "EF573_My_Coffee_Low", "desc": "My Coffee counter (uint32 LE low word, 0x018C)", "category": "counters", "unit": "cups"},
    0x00C7: {"name": "EF573_My_Coffee_High", "desc": "My Coffee counter (uint32 LE high word, 0x018E)", "category": "counters", "unit": "cups"},
    0x00C8: {"name": "EF573_Steam_Low", "desc": "Steam counter (uint32 LE low word, 0x0190)", "category": "counters", "unit": "preps"},
    0x00C9: {"name": "EF573_Steam_High", "desc": "Steam counter (uint32 LE high word, 0x0192)", "category": "counters", "unit": "preps"},
    0x00CA: {"name": "EF573_Ground_Coffee_Low", "desc": "Powdered / Ground Coffee counter (uint32 LE low word, 0x0194)", "category": "counters", "unit": "cups"},
    0x00CB: {"name": "EF573_Ground_Coffee_High", "desc": "Powdered / Ground Coffee counter (uint32 LE high word, 0x0196)", "category": "counters", "unit": "cups"},
    0x00CC: {"name": "EF573_Intakes_1_Cup_Low", "desc": "Intakes 1 Cup counter (uint32 LE low word, 0x0198)", "category": "counters", "unit": "cups"},
    0x00CD: {"name": "EF573_Intakes_1_Cup_High", "desc": "Intakes 1 Cup counter (uint32 LE high word, 0x019A)", "category": "counters", "unit": "cups"},
    0x00CE: {"name": "EF573_Intakes_2_Cups_Low", "desc": "Intakes 2 Cups counter (uint32 LE low word, 0x019C)", "category": "counters", "unit": "cups"},
    0x00CF: {"name": "EF573_Intakes_2_Cups_High", "desc": "Intakes 2 Cups counter (uint32 LE high word, 0x019E)", "category": "counters", "unit": "cups"},
    0x00D0: {"name": "EF573_Intakes_Total_Low", "desc": "Total Intakes counter (uint32 LE low word, 0x01A0)", "category": "counters", "unit": "preps"},
    0x00D1: {"name": "EF573_Intakes_Total_High", "desc": "Total Intakes counter (uint32 LE high word, 0x01A2)", "category": "counters", "unit": "preps"},
    0x00D2: {"name": "EF573_Times_Cleaned_Low", "desc": "Times Cleaned counter (uint32 LE low word, 0x01A4)", "category": "maintenance", "unit": "cycles"},
    0x00D3: {"name": "EF573_Times_Cleaned_High", "desc": "Times Cleaned counter (uint32 LE high word, 0x01A6)", "category": "maintenance", "unit": "cycles"},
    0x00D4: {"name": "EF573_Frother_Cleanings_Low", "desc": "Milk Frother Cleanings counter (uint32 LE low word, 0x01A8)", "category": "maintenance", "unit": "cycles"},
    0x00D5: {"name": "EF573_Frother_Cleanings_High", "desc": "Milk Frother Cleanings counter (uint32 LE high word, 0x01AA)", "category": "maintenance", "unit": "cycles"},
    0x00D6: {"name": "EF573_Times_Flushed_Low", "desc": "Times Flushed counter (uint32 LE low word, 0x01AC)", "category": "maintenance", "unit": "cycles"},
    0x00D7: {"name": "EF573_Times_Flushed_High", "desc": "Times Flushed counter (uint32 LE high word, 0x01AE)", "category": "maintenance", "unit": "cycles"},
    0x00D8: {"name": "EF573_Frother_Rinses_Low", "desc": "Milk Frother Rinses counter (uint32 LE low word, 0x01B0)", "category": "maintenance", "unit": "cycles"},
    0x00D9: {"name": "EF573_Frother_Rinses_High", "desc": "Milk Frother Rinses counter (uint32 LE high word, 0x01B2)", "category": "maintenance", "unit": "cycles"},
    0x00DA: {"name": "EF573_Filter_Rinses_Low", "desc": "Filter Rinses counter (uint32 LE low word, 0x01B4)", "category": "maintenance", "unit": "cycles"},
    0x00DB: {"name": "EF573_Filter_Rinses_High", "desc": "Filter Rinses counter (uint32 LE high word, 0x01B6)", "category": "maintenance", "unit": "cycles"},
    0x00DC: {"name": "EF573_Filter_Replacements_Low", "desc": "Filter Replacements counter (uint32 LE low word, 0x01B8)", "category": "maintenance", "unit": "cycles"},
    0x00DD: {"name": "EF573_Filter_Replacements_High", "desc": "Filter Replacements counter (uint32 LE high word, 0x01BA)", "category": "maintenance", "unit": "cycles"},
    0x00DE: {"name": "EF573_Times_Decalcified_Low", "desc": "Times Decalcified counter (uint32 LE low word, 0x01BC)", "category": "maintenance", "unit": "cycles"},
    0x00DF: {"name": "EF573_Times_Decalcified_High", "desc": "Times Decalcified counter (uint32 LE high word, 0x01BE)", "category": "maintenance", "unit": "cycles"},
    0x00E0: {"name": "EF573_App_Deliveries_Low", "desc": "App Deliveries counter (uint32 LE low word, 0x01C0)", "category": "counters", "unit": "preps"},
    0x00E1: {"name": "EF573_App_Deliveries_High", "desc": "App Deliveries counter (uint32 LE high word, 0x01C2)", "category": "counters", "unit": "preps"},
    0x00E2: {"name": "EF573_Faults_NoHeat_NTC", "desc": "Fault counters: NoHeat (low byte) & NTC (high byte) (0x01C4)", "category": "faults", "unit": "errors"},
    0x00E3: {"name": "EF573_Faults_BrewUnit_Valve", "desc": "Fault counters: Brew Unit (low byte) & Motor Valve (high byte) (0x01C6)", "category": "faults", "unit": "errors"},
    0x00E4: {"name": "EF573_Faults_System", "desc": "System error counter (low byte, 0x01C8)", "category": "faults", "unit": "errors"},
    0x00E6: {"name": "EF573_Decalc_Counter_Low", "desc": "Active decalcification counter (uint32 LE low word, 0x01CC)", "category": "maintenance", "unit": "units"},
    0x00E7: {"name": "EF573_Decalc_Counter_High", "desc": "Active decalcification counter (uint32 LE high word, 0x01CE)", "category": "maintenance", "unit": "units"},
    0x00E8: {"name": "EF573_Since_Descale_Msg_Low", "desc": "Quantity since descale message (uint32 LE low word, 0x01D0)", "category": "maintenance", "unit": "units"},
    0x00E9: {"name": "EF573_Since_Descale_Msg_High", "desc": "Quantity since descale message (uint32 LE high word, 0x01D2)", "category": "maintenance", "unit": "units"},
    0x00EB: {"name": "EF573_Cleaning_Counter_BU", "desc": "Active Brew Unit cleaning counter (uint16 LE, 0x01D6)", "category": "maintenance", "unit": "cycles"},
    0x00EE: {"name": "EF573_Cleaning_Counter_Foamer", "desc": "Active Milk Foamer cleaning counter (uint16 LE, 0x01DC)", "category": "maintenance", "unit": "cycles"},
    0x00F2: {"name": "EF573_Filter_Qty_Low", "desc": "Filter quantity since replacement (uint32 LE low word, 0x01E4)", "category": "maintenance", "unit": "ml"},
    0x00F3: {"name": "EF573_Filter_Qty_High", "desc": "Filter quantity since replacement (uint32 LE high word, 0x01E6)", "category": "maintenance", "unit": "ml"},
    0x00F4: {"name": "EF573_Filter_Last_Change_Tail", "desc": "Filter last-change / active counter block tail (0x01E8)", "category": "maintenance", "unit": "ml"},
}

# ============================================================================
# Memory Mapper Engine
# ============================================================================

class MemoryMapperEngine:
    """
    Core engine managing EEPROM sweeps, baseline differentials,
    register classification, and model specification persistence.
    """

    def __init__(self, conn: serial_io.JuraSerialConnection, models_dir: Optional[str] = None):
        self.conn = conn
        self.models_dir = models_dir or os.path.join(SCRIPT_DIR, "docs", "models")
        os.makedirs(self.models_dir, exist_ok=True)

        self.vendor: str = "Jura"
        self.protocol_mode: str = "smart_connect" if getattr(self.conn, "_is_smart_connect", False) else "ascii_optical"
        self.gateways: Dict[str, str] = {}
        self.ef_code: str = "UNKNOWN"
        self.article_number: str = ""
        self.model_family: str = "Jura Appliance"
        self.firmware: str = ""
        self.serial_number: str = ""
        self.is_two_digit: bool = False
        self.address_width: int = 4
        self.max_words: int = 512
        self.model_spec: Dict[str, Any] = {}
        self.spec_file_path: Optional[str] = None
        self.raw_nivona_blocks: Dict[int, bytes] = {}

        self.registers: Dict[int, int] = {i: 0 for i in range(512)}
        self.current_eeprom: Dict[int, int] = self.registers
        self.baseline_snapshot: Optional[MemorySnapshot] = None
        self.classified_registers: List[RegisterEntry] = []
        self._consecutive_failed_blocks: int = 0
        self._any_block_succeeded: bool = False

        # Interrogate machine identity on start
        self.refresh_identity()

    def _assert_safe_command(self, cmd: str) -> str:
        """Enforce strict read-only safety invariant via central serial_io validator."""
        return serial_io.validate_readonly_command(cmd)

    def query_safe(self, cmd: str, timeout: float = 1.5) -> Optional[str]:
        """Execute query verifying read-only safety invariant."""
        clean_cmd = self._assert_safe_command(cmd)
        return self.conn.query_ascii(clean_cmd, timeout=timeout)

    def _populate_nivona_serial_identity(self, nivona_drv: Any, ident: Any, build_nivona_telegram: Any) -> None:
        """Populate Nivona serial identity, gateways (SVE/SF/SEL/SEQ), and 2048-word layout."""
        raw_ident = str(getattr(ident, "raw_ident", "") or "").strip()
        sve_str = raw_ident.split(" (", 1)[0].strip() if raw_ident else ""
        sf_str = ""
        if " (" in raw_ident:
            sf_str = raw_ident.split(" (", 1)[1].rstrip(")").strip()
        sel_str = str(getattr(ident, "serial_number", "") or "").strip()

        seq_str = ""
        if hasattr(self.conn, "write") and hasattr(self.conn, "read"):
            try:
                seq_raw = nivona_drv._nsp_xfer(
                    self.conn,
                    build_nivona_telegram(ord("E"), ord("Q")),
                    expected_len=20,
                    timeout=0.6,
                )
                if seq_raw and len(seq_raw) >= 18 and seq_raw[1] == ord("E") and seq_raw[2] == ord("Q"):
                    seq_str = seq_raw[3:18].decode("ascii", errors="replace").strip("\x00 ")
            except Exception:
                pass

        fw_ver = str(getattr(ident, "firmware_version", "") or "").strip()
        m_ef = re.search(r"(EF[A-Z0-9_]+)", fw_ver.upper())
        if m_ef:
            self.ef_code = m_ef.group(1)
        elif len(sve_str) >= 4 and sve_str[:4].isdigit():
            self.ef_code = f"EF{sve_str[:4].lstrip('0') or sve_str[:4]}"
        else:
            self.ef_code = "EF573"

        self.firmware = fw_ver or sve_str
        self.serial_number = sel_str
        self.model_family = str(getattr(ident, "model", "") or f"Nivona CafeRomatica ({self.ef_code})")
        self.gateways = {
            "SVE": sve_str,
            "SF": sf_str,
            "SEL": sel_str,
            "SEQ": seq_str,
        }
        self.is_two_digit = False
        self.address_width = 4
        self.max_words = 2048
        self.raw_nivona_blocks = {}
        self.registers = {i: 0 for i in range(2048)}
        self.current_eeprom = self.registers

    def refresh_identity(self):
        """Interrogate identification gateways and load/create model specification."""
        self.vendor = "Jura"
        self.protocol_mode = "smart_connect" if getattr(self.conn, "_is_smart_connect", False) else "ascii_optical"
        self.firmware = ""
        self.serial_number = ""
        self.raw_nivona_blocks = {}

        # Detect Nivona serial before sending any Jura ASCII / 4:1 wire commands
        detected_vendor = str(getattr(self.conn, "_detected_vendor", "") or "").strip().lower()
        wire_mode = getattr(self.conn, "wire_mode", None)
        is_sc = bool(getattr(self.conn, "_is_smart_connect", False))
        is_demo = bool(getattr(self.conn, "is_demo", False))
        demo_vendor = str(getattr(self.conn, "demo_vendor", "jura") or "jura").strip().lower()

        if detected_vendor == "nivona" or (
            wire_mode is None and not is_sc and not (is_demo and demo_vendor != "nivona")
        ):
            try:
                from drivers.nivona.driver import NivonaDriver, build_nivona_telegram
                nivona_drv = NivonaDriver()
                nsp_ident = nivona_drv._nsp_probe(self.conn)
                if nsp_ident is None and wire_mode is None and detected_vendor != "nivona":
                    nsp_ident = nivona_drv.probe(self.conn)
                elif nsp_ident is None and detected_vendor == "nivona":
                    nsp_ident = nivona_drv.probe(self.conn)
                if nsp_ident is not None and getattr(nsp_ident, "vendor", "") == "Nivona":
                    proto_up = str(getattr(nsp_ident, "protocol_name", "") or "").upper()
                    if "NIVONA SERIAL" in proto_up or (detected_vendor == "nivona" and not is_demo):
                        self.protocol_mode = "nivona_serial"
                        self.vendor = "Nivona"
                        self._populate_nivona_serial_identity(nivona_drv, nsp_ident, build_nivona_telegram)
                        self._load_or_init_model_spec()
                        return
                    self.vendor = "Nivona"
            except Exception:
                pass

        if not getattr(self.conn, "_is_smart_connect", False):
            gateways_to_probe = ["TY:", "TL:", "TY$:", "TL$:", "CS$:", "IC:", "HZ:", "AS:"]
            for idx, g in enumerate(gateways_to_probe):
                try:
                    ans = self.query_safe(g, timeout=1.2)
                    if ans:
                        self.gateways[g] = ans.strip()
                    elif idx == 0 and getattr(self.conn, "wire_mode", None) is None:
                        # TY: failed with wire_mode still None — try Smart Connect immediately instead of stalling on 7 gateways
                        sc_model = self._smart_connect_handshake()
                        if sc_model:
                            self.gateways["@T3:"] = sc_model
                            self.protocol_mode = "smart_connect"
                        break
                except Exception:
                    pass

        if getattr(self.conn, "_is_smart_connect", False):
            self.protocol_mode = "smart_connect"

        ty = self.gateways.get("TY:", "") or self.gateways.get("@T3:", "")
        self.firmware = ty.replace("ty:", "").replace("TY:", "").strip()
        m = re.search(r'(EF[A-Z0-9_]+)', ty.upper())
        if m:
            self.ef_code = m.group(1)
        elif self.conn.is_demo and "XJ5" in self.conn.port_name.upper():
            self.ef_code = "EF518M"
        else:
            self.ef_code = "UNKNOWN"

        profile = profiles_db.find_profile(self.ef_code)
        self.is_two_digit = (
            profile.get("address_width") == 2
            or any(self.ef_code.upper().startswith(p) for p in TWO_DIGIT_ADDRESS_EFS)
        )
        self.address_width = 2 if self.is_two_digit else 4
        self.article_number = self._probe_hw_article_number()
        if self.article_number:
            profile = profiles_db.find_profile(self.ef_code, article_number=self.article_number)
            self.is_two_digit = (
                profile.get("address_width") == 2
                or any(self.ef_code.upper().startswith(p) for p in TWO_DIGIT_ADDRESS_EFS)
            )
            self.address_width = 2 if self.is_two_digit else 4
        self.max_words = profile.get("max_words", 256 if self.is_two_digit else 512)
        self.registers = {i: 0 for i in range(self.max_words)}
        self.current_eeprom = self.registers

        self._load_or_init_model_spec()

    def _probe_hw_article_number(self) -> str:
        """Read hardware article/model number from EEPROM words 0x7E/0x7F when available."""
        if getattr(self.conn, "_is_smart_connect", False):
            return ""
        art_words: Dict[int, int] = {}
        addrs = ("7E", "7F") if self.is_two_digit else ("007E", "007F")
        for idx, hex_addr in enumerate(addrs):
            try:
                ans = self.query_safe(f"RE:{hex_addr}", timeout=0.8)
                if ans:
                    m = re.search(r"re:\s*([0-9A-Fa-f]{4})", ans, re.IGNORECASE)
                    if m:
                        art_words[0x7E + idx] = int(m.group(1), 16)
            except Exception:
                pass
        return decode_hw_article(art_words) or ""

    def _load_or_init_model_spec(self):
        """Find or initialize model specification file in docs/models/ (article-first disambiguation)."""
        found_spec = None
        found_path = None
        ef_up = self.ef_code.upper()
        art_clean = str(self.article_number or "").strip()

        ef_art_match = None
        art_only_match = None
        ef_only_matches: List[Tuple[Dict[str, Any], str]] = []

        if os.path.exists(self.models_dir):
            for fname in sorted(os.listdir(self.models_dir)):
                if not fname.endswith(".json"):
                    continue
                fpath = os.path.join(self.models_dir, fname)
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        data = json.load(f)
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue

                spec_ef_raw = str(data.get("ef_code") or "").strip().upper()
                m_spec_ef = re.search(r"(EF[A-Z0-9_]+)", spec_ef_raw)
                spec_base_ef = m_spec_ef.group(1) if m_spec_ef else ""
                ef_matches = bool(
                    ef_up != "UNKNOWN"
                    and (
                        spec_base_ef == ef_up
                        or fname.upper().startswith(f"{ef_up}_")
                        or fname.upper() == f"{ef_up}.JSON"
                    )
                )

                spec_arts: Set[str] = set()
                art_single = str(data.get("article_number") or "").strip()
                if art_single and art_single.lower() not in ("unknown", "n/a"):
                    spec_arts.add(art_single)
                for a in data.get("article_numbers", []) or []:
                    a_s = str(a).strip()
                    if a_s and a_s.lower() not in ("unknown", "n/a"):
                        spec_arts.add(a_s)

                art_matches = bool(art_clean and art_clean in spec_arts)
                if ef_matches and art_matches and ef_art_match is None:
                    ef_art_match = (data, fpath)
                elif art_matches and art_only_match is None:
                    art_only_match = (data, fpath)
                if ef_matches:
                    ef_only_matches.append((data, fpath))

        if ef_art_match is not None:
            found_spec, found_path = ef_art_match
        elif art_only_match is not None:
            found_spec, found_path = art_only_match
        elif ef_only_matches and not art_clean:
            found_spec, found_path = ef_only_matches[0]
        elif ef_only_matches and art_clean and len(ef_only_matches) == 1:
            # Only attach to a single EF-only spec if it doesn't explicitly belong to a DIFFERENT article number
            cand_spec, cand_path = ef_only_matches[0]
            if profiles_db.spec_matches_article(cand_spec, art_clean):
                found_spec, found_path = cand_spec, cand_path

        if found_spec:
            self.model_spec = found_spec
            self.spec_file_path = found_path
            self.model_family = found_spec.get("model_family", self.model_family)
        else:
            # Try profiles database
            profile = profiles_db.find_profile(self.ef_code, article_number=art_clean or None)
            if self.protocol_mode == "nivona_serial" or self.vendor == "Nivona":
                if not self.model_family or self.model_family == "Jura Appliance":
                    self.model_family = f"Nivona CafeRomatica ({self.ef_code})"
                clean_name = re.sub(r'[^A-Za-z0-9_]+', '_', self.model_family).strip('_')
                fname = f"{self.ef_code}_{clean_name}.json"
            elif art_clean and (profile.get("_software_fallback_spec") or profile.get("_software_fallback_profile")):
                self.model_family = f"Jura {art_clean} ({self.ef_code})"
                fname = f"{self.ef_code}_{art_clean}_Model.json"
            else:
                self.model_family = profile.get("model_family", f"Jura Appliance ({self.ef_code})")
                clean_name = re.sub(r'[^A-Za-z0-9_]+', '_', self.model_family).strip('_')
                fname = f"{self.ef_code}_{clean_name}.json"
            self.spec_file_path = os.path.join(self.models_dir, fname)

            art_list = [str(a) for a in profile.get("articles", []) if str(a).strip()]
            if art_clean and art_clean not in art_list:
                art_list.insert(0, art_clean)
            self.model_spec = {
                "manufacturer": self.vendor,
                "protocol_mode": self.protocol_mode,
                "model_family": self.model_family,
                "ef_code": self.ef_code,
                "display_ef": self.gateways.get("TY$:", "").replace("ty$:", ""),
                "series": "Nivona CafeRomatica" if self.vendor == "Nivona" else profile.get("series", "Jura Appliance"),
                "address_width": self.address_width,
                "max_words": self.max_words,
                "article_number": art_clean,
                "article_numbers": art_list,
                "hardware": {
                    "thermoblocks": 1,
                    "has_steam_heater": False,
                    "has_optical_hopper": bool("AS:" in self.gateways and "as:" in self.gateways["AS:"].lower()),
                    "has_sub_bus": bool("TY$:" in self.gateways),
                    "has_external_plumbing": False,
                    "flowmeter_pulses_per_ml": 2.366
                },
                "custom_registers": {}
            }

    def _smart_connect_handshake(self) -> Optional[str]:
        """Run Smart Connect @T0..@t3 handshake via conn.query_encrypted and return model string if detected."""
        if not hasattr(self.conn, "query_encrypted"):
            return None
        t0 = self.conn.query_encrypted("@T0\r\n", key=0x20, timeout=1.0)
        if not t0:
            return None
        setattr(self.conn, "_is_smart_connect", True)
        self.conn.query_encrypted("@T1\r\n", key=0x21, timeout=0.8)
        t3 = self.conn.query_encrypted("@t2:818000\r\n", key=0x22, timeout=1.0)
        model_str = None
        if t3 and "@T3:" in t3:
            model_str = t3[t3.find("@T3:") + 4:].strip()
            self.conn.query_encrypted("@t3\r\n", key=0x23, timeout=0.6)
        return model_str or "Smart Connect"

    def _smart_connect_sweep_eeprom(self, progress_callback=None) -> bool:
        """Sweep Smart Connect memory banks via @TR:32,00..1F into self.current_eeprom."""
        import jura_protocol as jp
        if not hasattr(self.conn, "query_encrypted"):
            return False

        cached_bank0_resp: Optional[str] = None
        if not getattr(self.conn, "_is_smart_connect", False):
            if not self._smart_connect_handshake():
                return False
        else:
            # Ensure session is active; reuse bank 0 reply if valid so @TR:32,00 is not queried twice
            test_r = self.conn.query_encrypted("@TR:32,00\r\n", key=0x30, timeout=0.8)
            if test_r and jp.parse_tr32(test_r):
                cached_bank0_resp = test_r
            elif not self._smart_connect_handshake():
                return False

        any_bank = False
        consecutive_empty = 0
        for page in range(32):
            if not getattr(self.conn, "is_open", True):
                raise IOError("Serial port disconnected during Smart Connect EEPROM sweep.")
            if progress_callback:
                progress_callback(page + 1, 32, f"Reading Smart Connect Bank 0x{page:02X}...")
            if page == 0 and cached_bank0_resp is not None:
                resp = cached_bank0_resp
            else:
                resp = self.conn.query_encrypted(f"@TR:32,{page:02X}\r\n", key=(0x30 + page) & 0xFF, timeout=0.8)
            if resp:
                parsed = jp.parse_tr32(resp)
                if parsed:
                    any_bank = True
                    consecutive_empty = 0
                    _, words = parsed
                    base = page * 4
                    for idx, w in enumerate(words):
                        self.current_eeprom[base + idx] = w
                    continue
            consecutive_empty += 1
            if page >= 12 and consecutive_empty >= 2:
                break
            if page == 1 and not any_bank and consecutive_empty >= 2:
                break
        return any_bank

    def _nsp_read_block(self, nivona_drv: Any, nsp_blk: int) -> bool:
        """Read one 256-byte Nivona serial EEPROM block and unpack 128 16-bit LE words into self.registers."""
        if not getattr(self.conn, "is_open", True):
            raise IOError("Serial port disconnected during Nivona serial EEPROM sweep.")
        try:
            raw_blk = nivona_drv._nsp_read_eeprom_block(self.conn, nsp_blk)
        except (IOError, OSError) as exc:
            if not getattr(self.conn, "is_open", True):
                raise IOError(f"Serial port disconnected at Nivona serial block {nsp_blk}: {exc}") from exc
            raw_blk = None

        if raw_blk and len(raw_blk) >= 256:
            blk_bytes = bytes(raw_blk[:256])
            self.raw_nivona_blocks[nsp_blk] = blk_bytes
            for offset in range(0, 256, 2):
                word_addr = (nsp_blk * 256 + offset) // 2
                word_val = blk_bytes[offset] | (blk_bytes[offset + 1] << 8)
                self.registers[word_addr] = word_val
                self.current_eeprom[word_addr] = word_val
            return True

        base_word = nsp_blk * 128
        for idx in range(128):
            self.registers[base_word + idx] = 0x0000
            self.current_eeprom[base_word + idx] = 0x0000
        return False

    def sweep_eeprom(self, progress_callback=None) -> Dict[int, int]:
        """
        Perform complete EEPROM sweep (16 blocks for 2-digit models, 32/64 blocks for 4-digit models,
        or 16x256B = 2048 words for Nivona serial), probing first word before 16-word RE: fallback
        and falling back to Smart Connect @TR:32 if needed.
        """
        if self.protocol_mode == "nivona_serial":
            from drivers.nivona.driver import NivonaDriver
            nivona_drv = NivonaDriver()
            for nsp_blk in range(16):
                if progress_callback:
                    progress_callback(nsp_blk + 1, 16, f"Reading Nivona Serial Block {nsp_blk}/15 (0x{nsp_blk * 256:04X})...")
                self._nsp_read_block(nivona_drv, nsp_blk)
            self.classify_all()
            return dict(self.current_eeprom)

        if getattr(self.conn, "_is_smart_connect", False):
            if self._smart_connect_sweep_eeprom(progress_callback=progress_callback):
                self.classify_all()
                return dict(self.current_eeprom)

        total_blocks = max(1, self.max_words // 16)
        consecutive_failed_blocks = 0
        any_block_succeeded = False

        for b_idx in range(total_blocks):
            if not getattr(self.conn, "is_open", True):
                raise IOError("Serial port disconnected during EEPROM sweep.")
            blk = b_idx * 16
            blk_str = f"{blk:02X}" if self.address_width == 2 else f"{blk:04X}"
            if progress_callback:
                progress_callback(b_idx + 1, total_blocks, f"Reading Block 0x{blk_str}...")

            cmd = f"RT:{blk_str}"
            try:
                ans = self.query_safe(cmd, timeout=1.5)
            except (IOError, OSError) as exc:
                if not getattr(self.conn, "is_open", True):
                    raise IOError(f"Serial port disconnected at block 0x{blk_str}: {exc}") from exc
                ans = None

            block_success = False
            if ans and ans.lower().startswith("rt:"):
                raw_hex = ans[3:].strip()
                if len(raw_hex) >= 64:
                    if HAS_RUST_CORE and _rust_core is not None:
                        try:
                            words = _rust_core.parse_rt_block(ans)
                            if len(words) == 16:
                                for i, w in enumerate(words):
                                    self.current_eeprom[blk + i] = w
                                block_success = True
                        except Exception:
                            pass
                    if not block_success:
                        parsed_ok = True
                        for i in range(16):
                            w_hex = raw_hex[i * 4: i * 4 + 4]
                            try:
                                self.current_eeprom[blk + i] = int(w_hex, 16)
                            except ValueError:
                                parsed_ok = False
                                break
                        if parsed_ok:
                            block_success = True

            if block_success:
                any_block_succeeded = True
                consecutive_failed_blocks = 0
            else:
                # Probe first word RE:{blk} before looping across remaining 15 words
                first_addr_str = f"{blk:02X}" if self.address_width == 2 else f"{blk:04X}"
                try:
                    first_ans = self.query_safe(f"RE:{first_addr_str}", timeout=1.0)
                except (IOError, OSError) as exc:
                    if not getattr(self.conn, "is_open", True):
                        raise IOError(f"Serial port disconnected at word 0x{first_addr_str}: {exc}") from exc
                    first_ans = None

                if first_ans and first_ans.lower().startswith("re:"):
                    try:
                        self.current_eeprom[blk] = int(first_ans[3:].strip()[:4], 16)
                    except ValueError:
                        self.current_eeprom[blk] = 0x0000
                    consecutive_failed_blocks = 0
                    any_block_succeeded = True
                    for i in range(1, 16):
                        if not getattr(self.conn, "is_open", True):
                            raise IOError("Serial port disconnected during EEPROM sweep.")
                        addr = blk + i
                        addr_str = f"{addr:02X}" if self.address_width == 2 else f"{addr:04X}"
                        try:
                            w_ans = self.query_safe(f"RE:{addr_str}", timeout=1.0)
                        except (IOError, OSError) as exc:
                            if not getattr(self.conn, "is_open", True):
                                raise IOError(f"Serial port disconnected at word 0x{addr_str}: {exc}") from exc
                            w_ans = None
                        if w_ans and w_ans.lower().startswith("re:"):
                            try:
                                self.current_eeprom[addr] = int(w_ans[3:].strip()[:4], 16)
                            except ValueError:
                                self.current_eeprom[addr] = 0x0000
                        else:
                            self.current_eeprom[addr] = 0x0000
                else:
                    for i in range(16):
                        self.current_eeprom[blk + i] = 0x0000
                    consecutive_failed_blocks += 1
                    if (not any_block_succeeded and consecutive_failed_blocks >= 2) or consecutive_failed_blocks >= 3:
                        break

        # Fall back to Smart Connect @TR:32 if initial ASCII blocks failed or returned all zeros
        has_nonzero = any(v not in (0, 0xFFFF) for v in self.current_eeprom.values())
        if (not any_block_succeeded and consecutive_failed_blocks >= 2) or not has_nonzero:
            self._smart_connect_sweep_eeprom(progress_callback=progress_callback)

        self.classify_all()
        return dict(self.current_eeprom)

    def _sweep_block_smart_connect(self, b_idx: int) -> Tuple[List[RegisterEntry], bool, bool]:
        """Sweep 4 consecutive 4-word Smart Connect banks (16 words) for block b_idx.
        Returns (entries, any_bank_succeeded, end_of_table).
        """
        import jura_protocol as jp
        blk = b_idx * 16
        any_bank_ok = False
        consec_sub_fail = 0
        all_sub_failed = True
        for sub in range(4):
            if not getattr(self.conn, "is_open", True):
                raise IOError("Serial port disconnected during block sweep.")
            bank = b_idx * 4 + sub
            resp = self.conn.query_encrypted(f"@TR:32,{bank:02X}\r\n", key=(0x30 + bank) & 0xFF, timeout=0.8)
            parsed = jp.parse_tr32(resp) if resp else None
            if parsed:
                _, words = parsed
                base = blk + sub * 4
                for idx, w in enumerate(words):
                    self.current_eeprom[base + idx] = w
                any_bank_ok = True
                all_sub_failed = False
                consec_sub_fail = 0
            else:
                consec_sub_fail += 1
                if consec_sub_fail >= 2:
                    break
        self.classify_all()
        entries = [r for r in self.classified_registers if blk <= r.addr < blk + 16]
        end_of_table = (b_idx > 0 and all_sub_failed)
        return entries, any_bank_ok, end_of_table

    def sweep_block(self, b_idx: int) -> Dict[str, Any]:
        """Sweep a single 16-word block and return updated registers plus abort_sweep metadata."""
        total_blocks = max(1, self.max_words // 16)
        if b_idx < 0 or b_idx >= total_blocks:
            return {"registers": [], "abort_sweep": False}
        if not getattr(self.conn, "is_open", True):
            raise IOError("Serial port disconnected during block sweep.")

        if b_idx == 0:
            self._consecutive_failed_blocks = 0
            self._any_block_succeeded = False

        if self.protocol_mode == "nivona_serial":
            from drivers.nivona.driver import NivonaDriver
            nsp_blk = b_idx // 8
            if b_idx % 8 == 0 or nsp_blk not in self.raw_nivona_blocks:
                ok_nsp = self._nsp_read_block(NivonaDriver(), nsp_blk)
                if ok_nsp:
                    self._any_block_succeeded = True
                    self._consecutive_failed_blocks = 0
                else:
                    self._consecutive_failed_blocks += 1
            self.classify_all()
            blk = b_idx * 16
            entries = [r for r in self.classified_registers if blk <= r.addr < blk + 16]
            if (not self._any_block_succeeded and self._consecutive_failed_blocks >= 2) or self._consecutive_failed_blocks >= 3:
                return {
                    "registers": entries,
                    "abort_sweep": True,
                    "abort_reason": "No SER response from Nivona appliance — verify RJ12 connection",
                }
            return {"registers": entries, "abort_sweep": False}

        if (getattr(self.conn, "_is_smart_connect", False) or getattr(self.conn, "wire_mode", None) == "smart_connect") and hasattr(self.conn, "query_encrypted"):
            entries, ok_sc, end_of_table = self._sweep_block_smart_connect(b_idx)
            if ok_sc:
                self._any_block_succeeded = True
                self._consecutive_failed_blocks = 0
            else:
                self._consecutive_failed_blocks += 1
            if end_of_table:
                return {
                    "registers": entries,
                    "abort_sweep": True,
                    "abort_reason": "Reached end of Smart Connect counter table",
                    "end_of_table": True,
                }
            if not self._any_block_succeeded and self._consecutive_failed_blocks >= 2:
                return {
                    "registers": entries,
                    "abort_sweep": True,
                    "abort_reason": "No ASCII or Smart Connect response from machine — verify probe compatibility/connection",
                }
            return {"registers": entries, "abort_sweep": False}

        blk = b_idx * 16
        blk_str = f"{blk:02X}" if self.address_width == 2 else f"{blk:04X}"
        cmd = f"RT:{blk_str}"
        try:
            ans = self.query_safe(cmd, timeout=1.5)
        except (IOError, OSError) as exc:
            if not getattr(self.conn, "is_open", True):
                raise IOError(f"Serial port disconnected at block 0x{blk_str}: {exc}") from exc
            ans = None

        block_success = False
        if ans and ans.lower().startswith("rt:"):
            raw_hex = ans[3:].strip()
            if len(raw_hex) >= 64:
                parsed_ok = True
                for i in range(16):
                    w_hex = raw_hex[i * 4: i * 4 + 4]
                    try:
                        self.current_eeprom[blk + i] = int(w_hex, 16)
                    except ValueError:
                        parsed_ok = False
                        break
                if parsed_ok:
                    block_success = True

        if not block_success:
            first_addr_str = f"{blk:02X}" if self.address_width == 2 else f"{blk:04X}"
            try:
                first_ans = self.query_safe(f"RE:{first_addr_str}", timeout=1.0)
            except (IOError, OSError) as exc:
                if not getattr(self.conn, "is_open", True):
                    raise IOError(f"Serial port disconnected at word 0x{first_addr_str}: {exc}") from exc
                first_ans = None

            if first_ans and first_ans.lower().startswith("re:"):
                try:
                    self.current_eeprom[blk] = int(first_ans[3:].strip()[:4], 16)
                except ValueError:
                    self.current_eeprom[blk] = 0x0000
                block_success = True
                for i in range(1, 16):
                    if not getattr(self.conn, "is_open", True):
                        raise IOError("Serial port disconnected during block sweep.")
                    addr = blk + i
                    addr_str = f"{addr:02X}" if self.address_width == 2 else f"{addr:04X}"
                    try:
                        w_ans = self.query_safe(f"RE:{addr_str}", timeout=1.0)
                    except (IOError, OSError) as exc:
                        if not getattr(self.conn, "is_open", True):
                            raise IOError(f"Serial port disconnected at word 0x{addr_str}: {exc}") from exc
                        w_ans = None
                    if w_ans and w_ans.lower().startswith("re:"):
                        try:
                            self.current_eeprom[addr] = int(w_ans[3:].strip()[:4], 16)
                        except ValueError:
                            self.current_eeprom[addr] = 0x0000
                    else:
                        self.current_eeprom[addr] = 0x0000
            else:
                for i in range(16):
                    self.current_eeprom[blk + i] = 0x0000

                # On block 0, if ASCII RT: + first RE: both failed, immediately try Smart Connect handshake
                if b_idx == 0 and hasattr(self.conn, "query_encrypted"):
                    sc_model = self._smart_connect_handshake()
                    if sc_model:
                        entries, ok_sc, _ = self._sweep_block_smart_connect(0)
                        if ok_sc:
                            self._any_block_succeeded = True
                            self._consecutive_failed_blocks = 0
                            return {"registers": entries, "abort_sweep": False}

        if block_success:
            self._any_block_succeeded = True
            self._consecutive_failed_blocks = 0
        else:
            self._consecutive_failed_blocks += 1

        self.classify_all()
        entries = [r for r in self.classified_registers if blk <= r.addr < blk + 16]
        if (not self._any_block_succeeded and self._consecutive_failed_blocks >= 2) or self._consecutive_failed_blocks >= 3:
            reason = (
                "No ASCII or Smart Connect response from machine — verify probe compatibility/connection"
                if not self._any_block_succeeded
                else "3 consecutive EEPROM blocks failed — aborting sweep"
            )
            return {
                "registers": entries,
                "abort_sweep": True,
                "abort_reason": reason,
            }
        return {"registers": entries, "abort_sweep": False}

    def capture_baseline(self) -> MemorySnapshot:
        """Capture current EEPROM and volatile telemetry as baseline reference."""
        if self.protocol_mode == "nivona_serial":
            from drivers.nivona.driver import NivonaDriver
            nivona_drv = NivonaDriver()
            sma_parts: List[str] = []
            for ch in (1, 10, 11, 12):
                val = nivona_drv._nsp_read_analog(self.conn, ch)
                sma_parts.append(f"A{ch:02d}={val if val is not None else 'N/A'}")
            smi_parts: List[str] = []
            for ch in (3, 7, 9, 11):
                val = nivona_drv._nsp_read_digital(self.conn, ch)
                smi_parts.append(f"D{ch:02d}={val if val is not None else 'N/A'}")
            hz = "NSP:SMI " + " ".join(smi_parts)
            as_ans = "NSP:SMA " + " ".join(sma_parts)
        else:
            hz = self.query_safe("HZ:", timeout=1.0)
            as_ans = self.query_safe("AS:", timeout=1.0)
        self.baseline_snapshot = MemorySnapshot(
            timestamp=time.time(),
            eeprom=dict(self.current_eeprom),
            gateways=dict(self.gateways),
            hz_raw=hz,
            as_raw=as_ans
        )
        self.classify_all()
        return self.baseline_snapshot

    def classify_all(self) -> List[RegisterEntry]:
        """Classify all registers according to model spec, universal, theoretical, and unknown tables."""
        custom_regs = self.model_spec.get("custom_registers", {})
        baseline = self.baseline_snapshot.eeprom if self.baseline_snapshot else self.current_eeprom
        is_nivona_serial = self.protocol_mode == "nivona_serial"

        entries: List[RegisterEntry] = []
        max_words = getattr(self, "max_words", 512)
        addr_w = getattr(self, "address_width", 4)
        for addr in range(max_words):
            val = self.current_eeprom.get(addr, 0)
            base_val = baseline.get(addr, val)
            hex_addr = f"{addr:02X}" if addr_w == 2 else f"{addr:04X}"
            hex_addr_alt = f"{addr:04X}" if addr_w == 2 else f"{addr:02X}"

            # 1. Check Model Specification custom_registers
            reg_def = custom_regs.get(hex_addr) or custom_regs.get(hex_addr_alt)
            if reg_def:
                c = reg_def
                name = c.get("name", f"Reg_0x{hex_addr}")
                # If name starts with Unmapped_0x, treat as unknown
                if name.startswith("Unmapped_0x"):
                    status = STATUS_UNKNOWN if val != 0 else STATUS_BLANK
                    category = "unmapped" if val != 0 else "blank"
                else:
                    status = c.get("status", STATUS_MAPPED)
                    category = c.get("category", "settings")

                entry = RegisterEntry(
                    addr=addr,
                    val=val,
                    status=status,
                    name=name,
                    desc=c.get("description", ""),
                    category=category,
                    unit=c.get("unit", ""),
                    baseline_val=base_val
                )
            # 2a. Nivona Serial Block 1 verified EF573 layout (skip Jura universal heuristics)
            elif is_nivona_serial and addr in NIVONA_EF573_REGISTERS:
                nsp_meta = NIVONA_EF573_REGISTERS[addr]
                entry = RegisterEntry(
                    addr=addr,
                    val=val,
                    status=STATUS_MAPPED,
                    name=nsp_meta["name"],
                    desc=nsp_meta["desc"],
                    category=nsp_meta["category"],
                    unit=nsp_meta["unit"],
                    baseline_val=base_val
                )
            # 2b. Universal platform register (Jura only)
            elif not is_nivona_serial and addr in UNIVERSAL_REGISTERS:
                u = UNIVERSAL_REGISTERS[addr]
                entry = RegisterEntry(
                    addr=addr,
                    val=val,
                    status=STATUS_MAPPED,
                    name=u["name"],
                    desc=u["desc"],
                    category=u["category"],
                    unit=u["unit"],
                    baseline_val=base_val
                )
            # 3. Theoretical register (Jura only)
            elif not is_nivona_serial and addr in THEORETICAL_REGISTERS:
                t = THEORETICAL_REGISTERS[addr]
                entry = RegisterEntry(
                    addr=addr,
                    val=val,
                    status=STATUS_THEORETICAL,
                    name=t["name"],
                    desc=t["desc"],
                    category=t["category"],
                    unit=t["unit"],
                    baseline_val=base_val
                )
            # 4. Unknown active or blank zero
            else:
                if val != 0:
                    entry = RegisterEntry(
                        addr=addr,
                        val=val,
                        status=STATUS_UNKNOWN,
                        name=f"Unmapped_0x{hex_addr}",
                        desc=f"Model-specific active register (0x{val:04X} / {val})",
                        category="unmapped",
                        unit="",
                        baseline_val=base_val
                    )
                else:
                    entry = RegisterEntry(
                        addr=addr,
                        val=0,
                        status=STATUS_BLANK,
                        name=f"Blank_0x{hex_addr}",
                        desc="Unwritten or zero register (0x0000)",
                        category="blank",
                        unit="",
                        baseline_val=base_val
                    )

            entries.append(entry)

        self.classified_registers = entries
        return entries

    def compute_diff(self, mask_noise: bool = True) -> Dict[str, Any]:
        """
        Compare current snapshot with baseline.
        If mask_noise is enabled, suppresses known jitter offsets (e.g., volatile clock noise).
        """
        if not self.baseline_snapshot:
            self.capture_baseline()

        self.classify_all()
        changed: List[RegisterEntry] = []
        total_bit_flips = 0

        for r in self.classified_registers:
            if r.is_changed:
                changed.append(r)
                total_bit_flips += len(r.bits_flipped)

        return {
            "changed_registers": changed,
            "total_changed_words": len(changed),
            "total_bit_flips": total_bit_flips,
            "timestamp": time.time()
        }

    def get_summary_stats(self) -> Dict[str, Any]:
        """Calculate mapping coverage metrics."""
        if not self.classified_registers:
            self.classify_all()

        mapped = sum(1 for r in self.classified_registers if r.status == STATUS_MAPPED)
        theoretical = sum(1 for r in self.classified_registers if r.status == STATUS_THEORETICAL)
        unknown = sum(1 for r in self.classified_registers if r.status == STATUS_UNKNOWN)
        blank = sum(1 for r in self.classified_registers if r.status == STATUS_BLANK)
        nonzero = mapped + theoretical + unknown
        coverage_pct = (mapped / nonzero * 100.0) if nonzero > 0 else 100.0

        changed = sum(1 for r in self.classified_registers if r.is_changed)

        total_words = len(self.registers) if getattr(self, "registers", None) else getattr(self, "max_words", 512)
        return {
            "vendor": getattr(self, "vendor", "Jura"),
            "protocol_mode": getattr(self, "protocol_mode", "ascii_optical"),
            "total_words": total_words,
            "mapped": mapped,
            "theoretical": theoretical,
            "unknown": unknown,
            "blank": blank,
            "nonzero": nonzero,
            "changed": changed,
            "coverage_pct": round(coverage_pct, 1)
        }

    def get_summary(self) -> Dict[str, Any]:
        """Return summary statistics and protocol metadata for this mapper engine."""
        return self.get_summary_stats()

    def map_register(
        self,
        addr: int,
        name: str,
        desc: str,
        category: str = "settings",
        unit: str = "",
        status: str = STATUS_MAPPED
    ) -> Tuple[bool, str]:
        """
        Map a register and persist immediately into docs/models/<EF>_*.json.
        Returns (success, message).
        """
        hex_addr = f"{addr:02X}" if getattr(self, "address_width", 4) == 2 else f"{addr:04X}"
        name = name.strip()
        desc = desc.strip()
        category = category.strip() or "settings"
        unit = unit.strip()

        if not name:
            return False, "Register name cannot be empty."

        if "custom_registers" not in self.model_spec:
            self.model_spec["custom_registers"] = {}

        self.model_spec["custom_registers"][hex_addr] = {
            "name": name,
            "description": desc,
            "category": category,
            "unit": unit,
            "status": status,
            "current_hex": f"0x{self.current_eeprom.get(addr, 0):04X}",
            "current_dec": self.current_eeprom.get(addr, 0),
            "last_updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
        }

        # Atomically write to file
        target_path = self.spec_file_path or os.path.join(self.models_dir, f"{self.ef_code}_Model.json")
        tmp_path = target_path + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self.model_spec, f, indent=2)
            os.replace(tmp_path, target_path)
            self.spec_file_path = target_path

            # Invalidate profiles database cache so SPECTRA main app refreshes
            profiles_db.invalidate_model_specs_cache()

            # Refresh local classifications
            self.classify_all()
            return True, f"Saved 0x{hex_addr} ({name}) to {os.path.basename(target_path)}"
        except Exception as e:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
            return False, f"Failed to save specification: {e}"

    def save_sensor_map_entry(
        self,
        component_id: str,
        entry: Dict[str, Any],
        article_number: Optional[str] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Dual-persist a verified (or not_tracked) sensor_map entry:
          1. Always save to ~/.config/spectra/sensor_overrides.json via profiles_db.
          2. Also write into docs/models/<EF>_*.json when the spec directory is writable.
        Returns (success, message, effective_sensor_map).
        """
        comp_id = str(component_id or "").strip()
        if not comp_id:
            return False, "Component ID cannot be empty.", {}

        ef_code = str(getattr(self, "ef_code", "") or "").strip() or "UNKNOWN"
        model_name = str(self.model_spec.get("model_family") or self.model_name or "").strip()
        art = article_number or str(self.model_spec.get("article_number") or "").strip() or None

        # 1. Always persist local user override
        profiles_db.save_sensor_map_override(
            ef_code=ef_code,
            component_id=comp_id,
            entry=entry,
            article_number=art,
            model_name=model_name,
        )

        # 2. Also persist into docs/models/<EF>_*.json if writable
        spec_saved_name = ""
        try:
            if not isinstance(self.model_spec.get("sensor_map"), dict):
                self.model_spec["sensor_map"] = {}
            self.model_spec["sensor_map"][comp_id] = dict(entry)

            # Keep declarative capabilities aligned when tracked/not_tracked is verified
            if not isinstance(self.model_spec.get("capabilities"), dict):
                self.model_spec["capabilities"] = {}
            cap_key_map = {
                "drip_tray": "has_drip_tray_sensor",
                "grounds_container": "has_grounds_sensor",
                "water_tank": "has_water_tank_sensor",
                "water_tank_lid": "has_water_tank_lid_sensor",
                "bean_hopper_lid": "has_bean_hopper_lid_sensor",
                "bypass_chute_lid": "has_bypass_chute_sensor",
                "service_door": "has_door_sensor",
                "milk_system": "has_milk_system_sensor",
                "bean_sensor_optical": "has_optical_hopper",
            }
            if comp_id in cap_key_map:
                self.model_spec["capabilities"][cap_key_map[comp_id]] = bool(entry.get("tracked", False))

            target_path = self.spec_file_path or os.path.join(self.models_dir, f"{ef_code}_Model.json")
            if os.path.isdir(os.path.dirname(target_path)):
                tmp_path = target_path + ".tmp"
                try:
                    with open(tmp_path, "w", encoding="utf-8") as f:
                        json.dump(self.model_spec, f, indent=2)
                    os.replace(tmp_path, target_path)
                    self.spec_file_path = target_path
                    spec_saved_name = os.path.basename(target_path)
                    profiles_db.invalidate_model_specs_cache()
                except OSError:
                    if os.path.exists(tmp_path):
                        try:
                            os.remove(tmp_path)
                        except OSError:
                            pass
        except Exception:
            pass

        effective = profiles_db.get_effective_sensor_map(
            ef_code=ef_code,
            article_number=art,
            model_name=model_name,
        )
        label = entry.get("label") or comp_id
        status_txt = "verified" if entry.get("tracked", False) else "not tracked"
        if spec_saved_name:
            msg = f"Saved '{label}' ({status_txt}) to local overrides & {spec_saved_name}"
        else:
            msg = f"Saved '{label}' ({status_txt}) to local sensor overrides"
        return True, msg, effective

