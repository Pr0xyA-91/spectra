#!/usr/bin/env python3
"""
Shared-EF isolation, EF-scoped article resolution, and Machine Library catalog matrix tests.
Covers:
  - EF532M shared-chip isolation (E6 15058 vs E60 15082 vs WE6 15417)
  - UI/AI save_eeprom_offset_override() without explicit model_key never clobbering sibling articles
  - Un-articled legacy bare-EF override blocked from hijacking shared-EF articled machines
  - Cross-EF article reuse (13636 on EF509M A1/ENA Micro 1 vs EF518M XJ5)
  - Distinct Machine Library catalog rows for E6 (15058) and E60 (15082)
"""

import os
import tempfile
import unittest
from unittest.mock import patch

import machine_library
import profiles_db


class TestSharedEfOverrideMatrix(unittest.TestCase):
    def setUp(self):
        profiles_db.invalidate_model_specs_cache()
        machine_library.invalidate_machine_library_cache()

    def tearDown(self):
        profiles_db.invalidate_model_specs_cache()
        machine_library.invalidate_machine_library_cache()

    def test_saving_two_shared_ef_articles_without_model_key_does_not_clobber(self):
        with tempfile.TemporaryDirectory() as td:
            ov_path = os.path.join(td, "overrides.json")
            with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", ov_path):
                s_we6 = profiles_db.save_eeprom_offset_override({
                    "ef_code": "EF532M V02.03",
                    "article_number": "15417",
                    "model_name": "WE6 (EA)",
                    "products": [{"name": "Ristretto", "addr": 0x0001}],
                })
                s_e6 = profiles_db.save_eeprom_offset_override({
                    "ef_code": "EF532M V01.31",
                    "article_number": "15058",
                    "model_name": "E6",
                    "products": [{"name": "Cappuccino", "addr": 0x0184}],
                })

                self.assertEqual(s_we6["override_key"], "EF532M:15417")
                self.assertEqual(s_e6["override_key"], "EF532M:15058")

                ov_we6 = profiles_db.get_eeprom_offset_override("EF532M V02.03", article_number="15417")
                ov_e6 = profiles_db.get_eeprom_offset_override("EF532M V01.31", article_number="15058")
                ov_e60 = profiles_db.get_eeprom_offset_override("EF532M V01.31", article_number="15082")

                self.assertEqual(ov_we6["model_name"], "WE6 (EA)")
                self.assertEqual(ov_e6["model_name"], "E6")
                self.assertIsNone(ov_e60)

    def test_unarticled_legacy_bare_ef_override_blocked_on_shared_ef(self):
        with tempfile.TemporaryDirectory() as td:
            ov_path = os.path.join(td, "overrides.json")
            with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", ov_path):
                # Simulate an old un-articled bare-EF offset map saved under "EF532M"
                profiles_db.save_eeprom_offset_override({
                    "ef_code": "EF532M",
                    "model_name": "Old Generic EF532M",
                    "products": [{"name": "Ristretto", "addr": 0x0001}],
                }, model_key="EF532M")

                # Must NOT hijack an articled E6 (15058) or WE6 (15417)
                self.assertIsNone(
                    profiles_db.get_eeprom_offset_override("EF532M V01.31", article_number="15058")
                )
                self.assertIsNone(
                    profiles_db.get_eeprom_offset_override("EF532M V02.03", article_number="15417")
                )

    def test_cross_ef_article_13636_scoped_by_ef_family(self):
        spec_a1 = profiles_db.get_model_spec("EF509M V01.00", article_number="13636")
        spec_xj5 = profiles_db.get_model_spec("EF518M V02.04", article_number="13636")
        self.assertIsNotNone(spec_a1)
        self.assertIsNotNone(spec_xj5)
        self.assertIn("EF509", str(spec_a1.get("ef_code") or "").upper())
        self.assertIn("EF518", str(spec_xj5.get("ef_code") or "").upper())

    def test_machine_library_keeps_e6_and_e60_distinct_rows(self):
        with tempfile.TemporaryDirectory() as td:
            ov_path = os.path.join(td, "overrides.json")
            with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", ov_path):
                cat = machine_library.list_machines(
                    detected_ef="EF532M V01.31",
                    detected_art="15058",
                    detected_model="E6",
                )
        e6_rows = [m for m in cat["machines"] if "15058" in (m.get("article_numbers") or [])]
        e60_rows = [m for m in cat["machines"] if "15082" in (m.get("article_numbers") or [])]
        self.assertEqual(len(e6_rows), 1)
        self.assertEqual(len(e60_rows), 1)
        self.assertNotEqual(e6_rows[0]["id"], e60_rows[0]["id"])
        self.assertIsNotNone(cat["connected_match"])
        self.assertEqual(cat["connected_match"]["model_family"], "E6")
        self.assertIn("15058", cat["connected_match"]["article_numbers"])


if __name__ == "__main__":
    unittest.main()
