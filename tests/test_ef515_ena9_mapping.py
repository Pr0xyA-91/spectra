#!/usr/bin/env python3
"""
Unit Tests for Jura ENA 9 One Touch Metallic (EF515 V01.33 / Article 13526)
Model Spec and Article-First Spec Matching in Stats & Memory Mapper.
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import profiles_db
import stats_collector
from spectra_mapper.engine import MemoryMapperEngine


class MockEF515SerialConnection:
    """Offline mock serial connection seeded with synthetic EF515 / 13526 EEPROM words."""

    def __init__(self, ty_resp="ty:EF515 V01.33", article_hi=0x3400, article_lo=0xD600):
        self.port_name = "MOCK_EF515"
        self.is_open = True
        self.is_demo = False
        self.wire_mode = "encoded"
        self.ty_resp = ty_resp
        self.eeprom = {
            0x0000: 23,     # 1 Cup Aroma-Boost
            0x0001: 2,      # 2 Cups Espressi (double)
            0x0002: 4372,   # 1 Cup Coffee
            0x0003: 159,    # 2 Cups Coffees (double)
            0x0004: 863,    # 1 Cup Cappuccino
            0x0005: 165,    # 1 Cup Latte Macchiato
            0x0006: 5,      # Ground coffee
            0x0007: 8261,   # Rinses
            0x0008: 32,     # Cleanings
            0x0009: 9,      # Descalings
            0x000A: 36432,  # Grinder sec
            0x0015: 5589,   # Total Coffee preparations
            0x0052: 21,     # Filter changes
            0x007E: article_hi,
            0x007F: article_lo,
        }

    def query_ascii(self, cmd: str, timeout: float = 1.0):
        c = cmd.strip().upper()
        if c == "TY:":
            return self.ty_resp
        if c == "IC:":
            return "ic:D700"
        if c.startswith("RE:"):
            addr = int(c.split(":")[1], 16)
            val = self.eeprom.get(addr, 0)
            return f"re:{val:04X}"
        if c.startswith("RT:"):
            base = int(c.split(":")[1], 16)
            words = "".join(f"{self.eeprom.get(base + i, 0):04X}" for i in range(16))
            return f"rt:{words}"
        return None


class TestEF515AndArticleSpecMatching(unittest.TestCase):
    def test_ef515_13526_spec_lookup_by_article_and_ef(self):
        spec = profiles_db.get_model_spec("EF515 V01.33", article_number="13526")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.get("article_number"), "13526")
        self.assertEqual(spec.get("model_family"), "ENA 9 One Touch Metallic")

        vo = spec.get("verified_offsets") or {}
        prods = {p["name"]: p for p in vo.get("products", [])}
        self.assertEqual(prods["1 Cup Aroma-Boost"]["addr"], 0x0000)
        self.assertEqual(prods["2 Cups Espressi"]["addr"], 0x0001)
        self.assertTrue(prods["2 Cups Espressi"]["is_double"])
        self.assertEqual(prods["1 Cup Coffee"]["addr"], 0x0002)
        self.assertEqual(prods["2 Cups Coffees"]["addr"], 0x0003)
        self.assertTrue(prods["2 Cups Coffees"]["is_double"])
        self.assertEqual(prods["1 Cup Cappuccino"]["addr"], 0x0004)
        self.assertEqual(prods["1 Cup Latte Macchiato"]["addr"], 0x0005)
        self.assertEqual(prods["Ground coffee"]["addr"], 0x0006)

        maint = {m["name"]: m["addr"] for m in vo.get("maintenance", [])}
        self.assertEqual(maint, {"Rinses": 0x0007, "Cleanings": 0x0008, "Descalings": 0x0009, "Filter": 0x0052})

    def test_ef515_stats_session_uses_bundled_spec_without_local_override(self):
        with tempfile.TemporaryDirectory() as td:
            fake_overrides = os.path.join(td, "eeprom_overrides.json")
            with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", fake_overrides):
                conn = MockEF515SerialConnection()
                sess = stats_collector.JuraStatsSession(port_name="MOCK_EF515")
                sess.conn = conn
                ok = sess.run_interrogation()
                self.assertTrue(ok)
                summary = sess.get_structured_summary()

                self.assertEqual(summary["article_number"], "13526")
                self.assertEqual(summary["machine_model"], "ENA 9 One Touch Metallic")
                bevs = {b["name"]: b["count"] for b in summary["beverages"]}
                self.assertEqual(bevs["1 Cup Aroma-Boost"], 23)
                self.assertEqual(bevs["2 Cups Espressi"], 2)
                self.assertEqual(bevs["1 Cup Coffee"], 4372)
                self.assertEqual(bevs["2 Cups Coffees"], 159)
                self.assertEqual(bevs["1 Cup Cappuccino"], 863)
                self.assertEqual(bevs["1 Cup Latte Macchiato"], 165)
                self.assertEqual(bevs["Ground coffee"], 5)
                self.assertEqual(summary["total_preparations"], 23 + 2 + 4372 + 159 + 863 + 165 + 5)
                self.assertEqual(summary["total_cups"], 23 + 4 + 4372 + 318 + 863 + 165 + 5)

    def test_memory_mapper_matches_spec_by_hardware_article_number(self):
        # 1. EF515 + Article 13526 (0x34D6) -> EF515_V01_33_ENA_9_OT.json
        conn_ena9 = MockEF515SerialConnection(ty_resp="ty:EF515 V01.33", article_hi=0x3400, article_lo=0xD600)
        mapper_ena9 = MemoryMapperEngine(conn_ena9)
        self.assertEqual(mapper_ena9.article_number, "13526")
        self.assertEqual(os.path.basename(mapper_ena9.spec_file_path or ""), "EF515_V01_33_ENA_9_OT.json")
        self.assertEqual(mapper_ena9.model_family, "ENA 9 One Touch Metallic")

        # 2. Shared EF532M disambiguated by hardware article number:
        #    15058 (0x3AD2) -> E6, 15417 (0x3C39) -> WE6 (EA)
        conn_e6 = MockEF515SerialConnection(ty_resp="ty:EF532M V01.31", article_hi=0x3A00, article_lo=0xD200)
        mapper_e6 = MemoryMapperEngine(conn_e6)
        self.assertEqual(mapper_e6.article_number, "15058")
        self.assertEqual(os.path.basename(mapper_e6.spec_file_path or ""), "EF532M_V01_31_E6.json")

        conn_we6 = MockEF515SerialConnection(ty_resp="ty:EF532M V02.03", article_hi=0x3C00, article_lo=0x3900)
        mapper_we6 = MemoryMapperEngine(conn_we6)
        self.assertEqual(mapper_we6.article_number, "15417")
        self.assertEqual(os.path.basename(mapper_we6.spec_file_path or ""), "EF532M_V02_03_WE6_EA.json")

    def test_offsets_tied_to_model_number_with_software_version_fallback(self):
        import machine_library

        with tempfile.TemporaryDirectory() as td:
            ov_path = os.path.join(td, "overrides.json")
            with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", ov_path):
                # 1. Saving with a model number ties the key to the model number, not the software version
                s_13526 = profiles_db.save_eeprom_offset_override({
                    "ef_code": "EF515 V01.33",
                    "article_number": "13526",
                    "model_name": "ENA 9 One Touch Metallic",
                    "products": [{"name": "1 Cup Latte Macchiato", "addr": 0x0005}],
                })
                s_19017 = profiles_db.save_eeprom_offset_override({
                    "ef_code": "EF515 V01.33",
                    "article_number": "19017",
                    "model_name": "ENA 9 OT Roger Federer Edition",
                    "products": [{"name": "1 Cup Espresso", "addr": 0x0000}],
                })
                self.assertEqual(s_13526["override_key"], "13526")
                self.assertEqual(s_19017["override_key"], "19017")

                # 2. Each model resolves its own offsets cleanly
                ov_13526 = profiles_db.get_eeprom_offset_override("EF515 V01.33", article_number="13526")
                ov_19017 = profiles_db.get_eeprom_offset_override("EF515 V01.33", article_number="19017")
                self.assertEqual(ov_13526["model_name"], "ENA 9 One Touch Metallic")
                self.assertEqual(ov_19017["model_name"], "ENA 9 OT Roger Federer Edition")

                # 3. When no model number is provided on save, it falls back to software version (ef_code)
                s_sw = profiles_db.save_eeprom_offset_override({
                    "ef_code": "EF998 V01.00",
                    "model_name": "Generic EF998",
                    "products": [{"name": "1 Coffee", "addr": 0x0002}],
                })
                self.assertEqual(s_sw["override_key"], "EF998")
                # And a machine with an unknown model number falls back to the software-version entry
                ov_fb = profiles_db.get_eeprom_offset_override("EF998 V01.00", article_number="99888")
                self.assertIsNotNone(ov_fb)
                self.assertEqual(ov_fb["override_key"], "EF998")

                # 4. Machine library keeps sibling models on the same software version distinct
                machine_library.invalidate_machine_library_cache()
                cat = machine_library.list_machines(detected_ef="EF515 V01.33", detected_art="13526")
                rows_13526 = [m for m in cat["machines"] if "13526" in (m.get("article_numbers") or [])]
                rows_19017 = [m for m in cat["machines"] if "19017" in (m.get("article_numbers") or [])]
                self.assertEqual(len(rows_13526), 1)
                self.assertEqual(len(rows_19017), 1)
                self.assertNotEqual(rows_13526[0]["id"], rows_19017[0]["id"])
                self.assertEqual(cat["connected_match"]["override_key"], "13526")


if __name__ == "__main__":
    unittest.main()
