#!/usr/bin/env python3
"""
Unit Tests for Jura IMPRESSA XS9 Classic (EF516M / 13725) Memory Mapping & Statistics Extraction
Validates:
- Model & device name resolution for EF516M + Article 13725 (IMPRESSA XS9 Classic)
- Hardware article decoding at 0x007E/0x007F (0x3500 / 0x9D00 -> 0x359D = 13725)
- Verified beverage counter offsets (singles 0x0000..0x0006, 0x0013..0x0014, doubles 0x00E0/0x00E2)
- Maintenance counters: Cleaning (0x0008), Descaling (0x0009), Coffee System Rinsing (0x0007),
  Filter Change (0x0022), Milk System Rinsing (0x0020), Milk System Cleaning (0x0021)
- GS1 EAN-14 calculation with synthetic serial word
"""

import os
import sys
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import profiles_db
import stats_collector as sc


class _MockXS9Connection:
    """Offline mock serial connection seeded with verified EF516M / 13725 EEPROM words."""

    def __init__(self, use_block_0180: bool = True):
        self.is_open = True
        self.is_demo = True
        self.eeprom = {
            # Lower / mirrored product counters
            0x0000: 15950,  # 1 Espresso
            0x0001: 2616,   # 1 Coffee a la Carte
            0x0002: 49480,  # 1 Coffee
            0x0004: 320,    # 1 Cappuccino
            0x0005: 123,    # 1 Latte Macchiato
            0x0006: 13,     # Ground Coffee
            0x0013: 98,     # Milk / Frothed Milk
            0x0014: 15242,  # Hot Water (NOT Filter Change!)
            0x00E0: 1264,   # 2 Espressi
            0x00E2: 6317,   # 2 Coffees
            # Maintenance & operational telemetry
            0x0007: 7757,   # Coffee System Rinses
            0x0008: 199,    # Cleanings
            0x0009: 196,    # Descalings
            0x000A: 3729,   # Grinder seconds
            0x0010: 32383,  # Total coffee water incl. rinses (dl)
            0x0012: 2147,   # Descaling agent (dl)
            0x0015: 3235,   # Service counter
            0x001F: 1357,   # Coffee water until previous descaling (dl)
            0x0020: 258,    # Milk system rinses
            0x0021: 1,      # Milk system cleanings
            0x0022: 2,      # Filter changes
            0x0028: 0x0329, # Fault latch
            0x0030: 1234,   # Synthetic appliance number
            0x0031: 100,    # Synthetic serial word
            0x0032: 0x30C1, # Synthetic production date 01.06.2014
            0x0036: 536,    # Amount through filter (dl)
            0x0056: 353,    # BU initializations
            0x007D: 5042,   # Switch-on count
            0x007E: 0x3500, # Article high byte 0x35
            0x007F: 0x9D00, # Article low byte 0x9D -> 0x359D = 13725
            0x00C3: 0x1432, # Water hardness 20 dH
        }
        if use_block_0180:
            self.eeprom.update({
                0x0180: 15950,
                0x0181: 2616,
                0x0182: 49480,
                0x0184: 320,
                0x0185: 123,
                0x0186: 1264,
                0x0188: 6317,
                0x018C: 98,
                0x018D: 15242,
                0x018E: 13,
            })

    def query_ascii(self, cmd: str, timeout: float = 1.0):
        c = cmd.strip().upper()
        if c == "TY:":
            return "ty:EF516M V01.25"
        if c == "TY$:":
            return "ty$:EF516D V01.07"
        if c == "IC:":
            return "ic:621838"
        if c == "TL:":
            return "tl:R8Cx Loader V2.00"
        if c == "HZ:":
            return "hz:0110101000010,028B,00E9,0000,00D6,00D5,3,001000,0000,10"
        if c == "AS:":
            return "as:074A3222322A,074A33F233F8"
        if c.startswith("RT:"):
            base = int(c[3:], 16)
            words = "".join(f"{self.eeprom.get(base + i, 0):04X}" for i in range(16))
            return f"rt:{words}"
        if c.startswith("RE:"):
            addr = int(c[3:], 16)
            return f"re:{self.eeprom.get(addr, 0):04X}"
        return None

    def close(self):
        self.is_open = False


class TestXS9Mapping(unittest.TestCase):
    """Test suite for Jura IMPRESSA XS9 Classic (EF516M / 13725) mapping."""

    def test_xs9_profile_and_spec_lookup(self):
        """Verify EF516M and article 13725 resolve to IMPRESSA XS9 Classic."""
        profiles_db._MODEL_SPECS_CACHE = None
        profiles_db._MODEL_SPEC_LOOKUP_CACHE.clear()
        profiles_db._PROFILE_LOOKUP_CACHE.clear()

        spec = profiles_db.get_model_spec("13725")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.get("model_family"), "IMPRESSA XS9 Classic")
        self.assertEqual(spec.get("ef_code"), "EF516M")
        self.assertEqual(spec.get("article_number"), "13725")

        prof = profiles_db.find_profile("EF516M V01.25")
        self.assertEqual(prof.get("model_family"), "IMPRESSA XS9 Classic")
        self.assertIn("0180", prof.get("custom_registers", {}))
        self.assertIn("0022", prof.get("custom_registers", {}))

    def test_xs9_interrogation_exact_parity_without_local_override(self):
        """Verify native stats_collector decoding matches verified EF516M layout."""
        for use_0180 in (True, False):
            with self.subTest(use_block_0180=use_0180):
                mock_conn = _MockXS9Connection(use_block_0180=use_0180)
                with patch.object(profiles_db, "get_eeprom_offset_override", return_value=None):
                    session = sc.JuraStatsSession("MOCK-XS9")
                    session.conn = mock_conn
                    ok = session.run_interrogation()
                    self.assertTrue(ok)

                self.assertEqual(session.model_family, "IMPRESSA XS9 Classic")
                self.assertEqual(session.telemetry["article_number"], "13725")
                self.assertEqual(
                    session.telemetry["appliance_type"],
                    "13725 IMPRESSA XS9 Professional OT LOW Aroma+ Sysko Classic EU 230V/50Hz",
                )
                self.assertEqual(session.telemetry["software_version_display"], "EF516D V01.07")
                self.assertEqual(session.telemetry["serial_number"], "20140601001234")
                self.assertEqual(session.telemetry["ean_code"], "(01)07610917137251(21)20140601001234")

                # Verified beverage counts
                self.assertEqual(session.counters[1], 15950)  # 1 Espresso
                self.assertEqual(session.counters[2], 1264)   # 2 Espressi
                self.assertEqual(session.counters[3], 49480)  # 1 Coffee
                self.assertEqual(session.counters[4], 6317)   # 2 Coffees
                self.assertEqual(session.counters[5], 2616)   # 1 Coffee a la Carte
                self.assertEqual(session.counters[6], 320)    # 1 Cappuccino
                self.assertEqual(session.counters[7], 123)    # 1 Latte Macchiato
                self.assertEqual(session.counters[8], 13)     # Ground Coffee
                self.assertEqual(session.counters[10], 98)    # Milk / Frothed Milk
                self.assertEqual(session.counters[13], 15242) # Hot Water

                # Total preps: 76083 coffee + 98 milk + 15242 hot water = 91423; coffee-only cups: 76083 + 1264 + 6317 = 83664
                self.assertEqual(session.total_preparations, 91423)
                self.assertEqual(session.total_cups, 83664)

                # Maintenance counters (Filter Change = 2 at 0x0022, NOT 15242 at 0x0014!)
                self.assertEqual(session.maint_counts, [199, 196, 7757, 2, 258, 1])


if __name__ == "__main__":
    unittest.main()
