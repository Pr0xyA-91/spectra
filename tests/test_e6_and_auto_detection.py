#!/usr/bin/env python3
"""
Regression tests for:
  1. Jura E6 (EF532M V01.31, Article 15058) verified EEPROM offsets.
  2. Automatic machine detection improvements:
     - Hardware article-first disambiguation (0x7E/0x7F, including low-byte 0x00 articles)
     - Local override article-compatibility guard (shared EF chips never cross-hijack)
     - Token-bounded model matching (E6 never matches E60/WE6)
     - Candidate model enumeration for shared EF codes
"""

import os
import tempfile
import unittest
from unittest.mock import patch

import machine_library
import profiles_db
import stats_collector
from spectra_stats.session import decode_hw_article


class TestE6AndAutoDetection(unittest.TestCase):
    def setUp(self):
        profiles_db.invalidate_model_specs_cache()
        machine_library.invalidate_machine_library_cache()

    def tearDown(self):
        profiles_db.invalidate_model_specs_cache()
        machine_library.invalidate_machine_library_cache()

    def test_decode_hw_article_handles_zero_low_byte_and_rejects_unprogrammed(self):
        # 15058 = 0x3AD2 (Jura E6)
        self.assertEqual(decode_hw_article({0x7E: 0x3A00, 0x7F: 0xD200}), "15058")
        # 15104 = 0x3B00 (low byte is 0x00 — previously rejected!)
        self.assertEqual(decode_hw_article({0x7E: 0x3B00, 0x7F: 0x0000}), "15104")
        # 15360 = 0x3C00
        self.assertEqual(decode_hw_article({0x7E: 0x3C00, 0x7F: 0x0000}), "15360")
        # Unprogrammed / invalid
        self.assertIsNone(decode_hw_article({0x7E: 0xFFFF, 0x7F: 0xFFFF}))
        self.assertIsNone(decode_hw_article({0x7E: 0x0000, 0x7F: 0x0000}))

    def test_article_first_profile_disambiguation_for_shared_ef532m(self):
        p_e6 = profiles_db.find_profile("EF532M V01.31", article_number="15058")
        p_e60 = profiles_db.find_profile("EF532M V01.31", article_number="15082")
        p_we6 = profiles_db.find_profile("EF532M V02.03", article_number="15417")

        self.assertEqual(p_e6.get("model_family"), "E6")
        self.assertEqual(p_e6.get("article_number"), "15058")
        self.assertEqual(p_e60.get("model_family"), "E60")
        self.assertEqual(p_e60.get("article_number"), "15082")
        self.assertEqual(p_we6.get("model_family"), "WE6 (EA)")
        self.assertEqual(p_we6.get("article_number"), "15417")

        cands = profiles_db.list_model_candidates_for_ef("EF532M V01.31")
        arts = {c["article_number"] for c in cands}
        self.assertTrue({"15058", "15082", "15417"}.issubset(arts))

    def test_e6_15058_verified_offsets_and_override_isolation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_overrides = os.path.join(tmpdir, "eeprom_overrides.json")
            with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", fake_overrides):
                # Save a broad EF532M local override for WE6 (15417) — must NOT hijack E6 (15058)!
                profiles_db.save_eeprom_offset_override({
                    "ef_code": "EF532M V02.03",
                    "article_number": "15417",
                    "model_name": "WE6 (EA)",
                    "products": [{"name": "Ristretto", "addr": 0x0001}],
                    "maintenance": [{"name": "Cleaning operations", "addr": 0x0008}],
                }, model_key="EF532M")

                self.assertIsNone(
                    profiles_db.get_eeprom_offset_override("EF532M V01.31", article_number="15058", model_name="E6")
                )
                self.assertIsNotNone(
                    profiles_db.get_eeprom_offset_override("EF532M V02.03", article_number="15417", model_name="WE6 (EA)")
                )

                session = stats_collector.JuraStatsSession(port_name="DEMO:E6")
                session.ef_code = "EF532M V01.31"
                session.profile = profiles_db.find_profile(session.ef_code, article_number="15058")
                session.model_family = session.profile.get("model_family", "E6")
                session.telemetry = {
                    "serial_number": "20171213048587",
                    "article_number": "15058",
                }

                e6_eeprom = {
                    0x0180: 7068,   # Espresso
                    0x0182: 33339,  # Coffee
                    0x0184: 28,     # Cappuccino
                    0x0187: 44,     # Portion of milk foam
                    0x0188: 53,     # Hot water
                    0x0189: 623,    # 2 x Espresso
                    0x018B: 4812,   # 2 x Coffee
                    0x0007: 37627,  # Coffee system rinsing operations
                    0x0008: 7,      # Cleaning operations
                    0x0009: 5,      # Descaling operations
                    0x0020: 18,     # Milk system rinsing operations
                    0x0021: 1,      # Milk system cleaning operations
                    0x0022: 1,      # Filter change
                }

                applied = session.apply_local_offset_override(e6_eeprom, article_num="15058")
                self.assertTrue(applied)
                self.assertEqual(session.model_family, "E6")
                self.assertEqual(session.offset_override_info.get("source"), "community_verified")
                self.assertEqual(session.total_preparations, 45967)
                # Coffee cups: 7068 + 33339 + 28 + 2*(623 + 4812) = 51305 (excludes milk foam 44 & hot water 53)
                self.assertEqual(session.total_cups, 51305)
                self.assertEqual(session.maint_counts, [7, 1, 5, 37627, 18, 1])

    def test_machine_library_prevents_short_name_and_article_collisions(self):
        e60_entry = {"ef_code": "EF532M", "article_numbers": ["15082"], "model_family": "E60"}
        e6_entry = {"ef_code": "EF532M", "article_numbers": ["15058"], "model_family": "E6"}
        we6_no_art = {"ef_code": "EF532M", "article_numbers": [], "model_family": "WE6 (EA)"}

        self.assertTrue(machine_library._matches_connected(e6_entry, "EF532M V01.31", "15058", "E6"))
        self.assertFalse(machine_library._matches_connected(e60_entry, "EF532M V01.31", "15058", "E6"))
        self.assertFalse(machine_library._matches_connected(we6_no_art, "", "", "E6"))

    def test_eline_uses_two_digit_addressing_for_full_serial_and_article(self):
        class _TwoDigitElineConn:
            is_demo = False
            is_open = True
            wire_mode = "ascii"

            def __init__(self, ty_resp):
                self._ty = ty_resp
                self.cmds = []
                # Synthetic 2-digit EEPROM words:
                # 0x00..0x02 beverage counters; 0x30=12345 (0x3039), 0x31=6, 0x32=2009-06-25 (0x26D9)
                # 0x7E=0x3300, 0x7F=0xF900 -> article 13305
                self._words = {
                    0x00: 0x1001, 0x01: 0x0050, 0x02: 0x2002,
                    0x30: 0x3039, 0x31: 0x0006, 0x32: 0x26D9,
                    0x7E: 0x3300, 0x7F: 0xF900,
                }

            def query_ascii(self, cmd, timeout=1.0):
                self.cmds.append(cmd)
                up = cmd.upper()
                if up == "TY:":
                    return self._ty
                if up.startswith("RE:"):
                    # Simulate 2-digit MCU truncating any 4-digit address to its first 2 hex chars
                    addr = int(up[3:5], 16)
                    return f"re:{self._words.get(addr, 0):04X}"
                if up.startswith("RT:"):
                    base = int(up[3:5], 16)
                    return "rt:" + "".join(f"{self._words.get(base + i, 0):04X}" for i in range(16))
                return None

            def close(self):
                self.is_open = False

        # 1. Known E-LINE V02.08 uses 2-digit addressing immediately
        conn_eline = _TwoDigitElineConn("ty:E-LINE V02.08")
        sess = stats_collector.JuraStatsSession(port_name="/dev/ttyUSB99")
        sess.conn = conn_eline
        sess.run_interrogation()
        summary = sess.get_structured_summary()
        self.assertEqual(sess.address_width, 2)
        self.assertEqual(summary["article_number"], "13305")
        self.assertEqual(summary["serial_number"], "20090625012345")
        self.assertEqual(summary["serial_read_status"], "ok")
        self.assertEqual(summary["production_date"], "25.6.2009")

        # 2. Unknown legacy 2-digit EF auto-detects 2-digit addressing when RE:007E/007F truncate to 0x00
        conn_unknown = _TwoDigitElineConn("ty:LEGACY99 V01.00")
        sess2 = stats_collector.JuraStatsSession(port_name="/dev/ttyUSB99")
        sess2.conn = conn_unknown
        sess2.run_interrogation()
        summary2 = sess2.get_structured_summary()
        self.assertEqual(sess2.address_width, 2)
        self.assertEqual(summary2["article_number"], "13305")
        self.assertEqual(summary2["serial_number"], "20090625012345")
        self.assertEqual(summary2["serial_read_status"], "ok")


if __name__ == "__main__":
    unittest.main()
