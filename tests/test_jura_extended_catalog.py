import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import profiles_db


class TestJuraExtendedCatalog(unittest.TestCase):
    def setUp(self):
        profiles_db.invalidate_model_specs_cache()

    def test_catalog_loads_gracefully_when_absent(self):
        orig = profiles_db.LEGACY_CATALOG_FILE
        try:
            profiles_db.LEGACY_CATALOG_FILE = "/nonexistent/path/jura_extended_catalog.json"
            profiles_db.invalidate_model_specs_cache()
            self.assertEqual(profiles_db.load_legacy_catalog(), {})
            self.assertIsNone(profiles_db.lookup_legacy_catalog_entry("EF513 V01.18", "13554"))
        finally:
            profiles_db.LEGACY_CATALOG_FILE = orig
            profiles_db.invalidate_model_specs_cache()

    @unittest.skipUnless(
        os.path.exists(profiles_db.LEGACY_CATALOG_FILE),
        "Dev-only jura_extended_catalog.json not present in sanitized public tree",
    )
    def test_legacy_catalog_resolves_previously_unmapped_articles_and_tcr_offsets(self):
        # 1. Previously unmapped EF513 article 13554 (IMPRESSA F505 EuP Fust)
        prof = profiles_db.find_profile("EF513 V01.18", article_number="13554")
        self.assertEqual(prof.get("article_number"), "13554")
        self.assertIn("F505", prof.get("model_family", ""))
        self.assertEqual(prof.get("address_width"), 4)
        self.assertTrue(prof.get("_legacy_catalog_match"))
        self.assertFalse(prof.get("_software_fallback_spec", False))
        self.assertIn("verified_offsets", prof)

        # 2. Hand-verified docs/models/*.json still wins over legacy catalog for 13661
        f50 = profiles_db.find_profile("EF513 V01.18", article_number="13661")
        self.assertEqual(f50.get("model_family"), "IMPRESSA F50 EUP Classic")
        self.assertFalse(f50.get("_legacy_catalog_match", False))

        # 3. Unknown article 19999 still respects software-fallback guard
        unk = profiles_db.find_profile("EF515 V01.33", article_number="19999")
        self.assertTrue(unk.get("_software_fallback_spec"))
        self.assertFalse(unk.get("_legacy_catalog_match", False))

        # 4. Verified spec (F50 13661) still inherits dynamic error_history from f513.tcr
        self.assertTrue(f50.get("error_history"))
        from spectra_stats.session import decode_error_history_from_eeprom
        eeprom_f50 = {
            0x0028: 0x0229,  # bits 0x0001 | 0x0008 | 0x0020 | 0x0200
            0x01B0: 0x000D,  # low byte = 13 (Encoder ERROR 0)
            0x01B1: 0x0C00,  # high byte = 12 (BU Init/pos ERROR 7/8)
            0x01B2: 0x0600,  # high byte = 6 (Descaling interrupted)
            0x01B4: 0x0700,  # high byte = 7 (Flowmeter Rinse timeout)
            0x01B5: 0x0000,
            0x01B7: 0x0000,
        }
        err_counters, err_history = decode_error_history_from_eeprom(f50, eeprom_f50)
        self.assertEqual(err_counters.get("Check encoder/cable (ERROR 0)"), 13)
        self.assertEqual(err_counters.get("BU Initialization/position not possible (ERROR 7/8) (GIGA ERROR 17)"), 12)
        self.assertEqual(err_counters.get("Descaling process interrupted"), 6)
        self.assertEqual(err_counters.get("Flowmeter Rinse timeout despite of full water tank"), 7)
        self.assertEqual(len(err_counters), 4)
        self.assertGreaterEqual(len(err_history), 10)

        # 5. Catalog v2 classifier fixes (Hot Water on t516/p631, Aroma-Boost on ef515)
        cat = profiles_db.load_legacy_catalog()
        t516_prods = {p["name"] for p in cat["tcr_maps"]["t516.tcr"]["products"]}
        self.assertIn("Hot water", t516_prods)
        ef515_prods = {p["name"] for p in cat["tcr_maps"]["ef515.tcr"]["products"]}
        self.assertTrue(any("aroma-boost" in p.lower() for p in ef515_prods))

        # 6. Base-EF fallback maps newer firmware versions (e.g. EF533M V02.09 -> ef533.tcr)
        we8_v2 = profiles_db.find_profile("EF533M V02.09", article_number="15420")
        self.assertTrue(we8_v2.get("error_history"))

    def test_decode_error_history_all_four_patterns(self):
        from spectra_stats.session import decode_error_history_from_eeprom

        synthetic_profile = {
            "error_history": [
                # Pattern 1: bitmask-only latch
                {"label": "Latched NTC Fault", "mode": "bit", "guard_addr": 0x0072, "guard_mask": 0x0004, "guard_expected": 0x0004},
                # Pattern 2: 8-bit high byte counter gated by 0x0028
                {"label": "BU Position Fault", "mode": "counter", "addr": 0x01B1, "mask": 0xFF00, "shift": 8, "guard_addr": 0x0028, "guard_mask": 0x0008, "guard_expected": 0x0008},
                # Pattern 3: 4-bit nibble counter (VAL)
                {"label": "Nibble Flowmeter Fault", "mode": "counter", "addr": 0x0053, "mask": 0x00F0, "shift": 4, "guard_addr": 0x0028, "guard_mask": 0x0100, "guard_expected": 0x0100},
                # Pattern 4: math_sum with guard_nonzero (0x4800)
                {"label": "Controller Timeout", "mode": "math_sum", "terms": [{"addr": 0x01B5, "mask": 0xFF00, "shift": 8}, {"addr": 0x01B7, "mask": 0x00FF, "shift": 0}], "guard_addr": 0x0028, "guard_mask": 0x4800, "guard_nonzero": True},
                # Untripped counter must stay 0 even if raw byte is nonzero
                {"label": "Untripped Fault", "mode": "counter", "addr": 0x01B0, "mask": 0x00FF, "shift": 0, "guard_addr": 0x0028, "guard_mask": 0x0001, "guard_expected": 0x0001},
            ]
        }
        eeprom = {
            0x0072: 0x0004,
            0x0028: 0x0908,  # 0x0008 | 0x0100 | 0x0800 (note 0x0001 NOT set)
            0x0053: 0x00A0,  # nibble >> 4 = 10
            0x01B0: 0x0099,  # untripped -> must NOT appear
            0x01B1: 0x0500,  # high byte = 5
            0x01B5: 0x0200,  # high byte = 2
            0x01B7: 0x0003,  # low byte = 3 -> math_sum = 5
        }
        counters, history = decode_error_history_from_eeprom(synthetic_profile, eeprom)
        self.assertEqual(counters, {
            "Latched NTC Fault": 1,
            "BU Position Fault": 5,
            "Nibble Flowmeter Fault": 10,
            "Controller Timeout": 5,
        })
        self.assertEqual(len(history), 5)

    def test_article_model_map_conflicts_resolved(self):
        from spectra_stats.calibration import ARTICLE_MODEL_MAP
        self.assertIn("XJ9", ARTICLE_MODEL_MAP["13636"][0])
        self.assertIn("XS9", ARTICLE_MODEL_MAP["13735"][0])
        self.assertEqual(ARTICLE_MODEL_MAP["15125"][0], "A7")
        self.assertIn("Aroma+ Rot", ARTICLE_MODEL_MAP["13760"][1])

    def test_verify_board_interlock_matrix_and_universal_mismatch(self):
        cat = profiles_db.load_legacy_catalog()
        if not cat:
            self.skipTest("Legacy catalog not present (sanitized public tree)")
        self.assertGreaterEqual(len(cat.get("board_interlocks", [])), 50)

        # 1. Verified factory pairing from interlock.txt
        ok = profiles_db.verify_board_interlock("EF632M V01.24", "EF632D V01.22")
        self.assertEqual(ok["status"], "verified")
        self.assertEqual(ok["severity"], "ok")

        # 2. Known mainboard with unlisted display firmware revision -> warning
        warn = profiles_db.verify_board_interlock("EF632M V01.24", "EF632D V09.99")
        self.assertEqual(warn["status"], "warning")
        self.assertEqual(warn["severity"], "warn")
        self.assertIn("EF632D V01.22", warn["expected_displays"])

        # 3. Universal hardware family mismatch (even for models not in interlock.txt)
        bad = profiles_db.verify_board_interlock("EF533M V02.09", "EF520D V01.04")
        self.assertEqual(bad["status"], "mismatch")
        self.assertEqual(bad["severity"], "error")
        self.assertEqual(bad["mainboard_family"], "EF533")
        self.assertEqual(bad["display_family"], "EF520")

        # 4. Matching family not in legacy matrix -> family_match
        fam = profiles_db.verify_board_interlock("EF533M V02.09", "EF533D V02.01")
        self.assertEqual(fam["status"], "family_match")
        self.assertEqual(fam["severity"], "ok")

        # 5. Single-board / symbol display -> not_applicable
        na = profiles_db.verify_board_interlock("EF509M V01.04", "N/A (Symbol Display)")
        self.assertEqual(na["status"], "not_applicable")

    def test_decode_wear_telemetry_and_advisor_cards(self):
        from spectra_stats.session import decode_wear_telemetry_from_eeprom
        from spectra_web.sensors import compute_advisor_health

        profile = {
            "telemetry_registers": {
                "bu_initializations": {"addr": 0x0056, "scale": 1.0, "unit": "cycles"},
                "operating_hours": {"addr": 0x007C, "scale": 0.5, "unit": "h"},
                "switch_ons": {"addr": 0x007D, "scale": 1.0, "unit": "cycles"},
                "grinder_seconds": {"addr": 0x000A, "scale": 1.0, "unit": "s"},
                "coffee_water_dl": {"addr": 0x0010, "scale": 1.0, "unit": "dl"},
                "water_hardness_dh": {"addr": 0x00C3, "scale": 1.0, "unit": "dH"},
                "filter_water_dl": {"addr": 0x0024, "scale": 1.0, "unit": "dl"},
            }
        }
        eeprom = {
            0x0056: 2500,   # 2500 BU inits on 1000 cups -> 250.0 / 100 cups
            0x007C: 1200,   # * 0.5 = 600.0 h
            0x007D: 300,    # switch-ons
            0x000A: 40000,  # 11h 6m 40s grinder runtime
            0x0010: 1500,   # 150.0 L
            0x00C3: 12,     # 12 dH
            0x0024: 0xFFFF, # unprogrammed -> must be ignored
        }
        wear = decode_wear_telemetry_from_eeprom(profile, eeprom, total_cups=1000, total_preps=950)
        self.assertEqual(wear["bu_initializations"], 2500)
        self.assertEqual(wear["bu_inits_per_100_cups"], 250.0)
        self.assertEqual(wear["operating_hours"], 600.0)
        self.assertEqual(wear["switch_ons"], 300)
        self.assertEqual(wear["grinder_seconds"], 40000)
        self.assertEqual(wear["grinder_formatted"], "11h 6m 40s")
        self.assertEqual(wear["coffee_water_liters"], 150.0)
        self.assertEqual(wear["water_hardness_dh"], 12)
        self.assertNotIn("filter_water_liters", wear)

        # Advisor should flag board mismatch, elevated BU inits, and high grinder runtime
        summary = {
            "vendor": "Jura",
            "total_cups": 1000,
            "alerts": [],
            "maintenance": [],
            "telemetry": wear,
            "board_interlock": {
                "status": "mismatch",
                "severity": "error",
                "message": "Incompatible hardware family pairing: Mainboard EF533 paired with Display EF520.",
            },
        }
        score, cards = compute_advisor_health(summary, {})
        titles = [c["title"] for c in cards]
        self.assertTrue(any("Board Interlock Mismatch" in t for t in titles))
        self.assertTrue(any("Elevated Brew Unit Initializations" in t for t in titles))
        self.assertTrue(any("High Grinder Cumulative Runtime" in t for t in titles))
        self.assertLessEqual(score, 70)

    def test_decode_machine_settings_snapshot(self):
        from spectra_stats.session import decode_machine_settings_from_eeprom

        cat = profiles_db.load_legacy_catalog()
        if not cat:
            self.skipTest("Legacy catalog not present (sanitized public tree)")
        prof = profiles_db.find_profile("EF533M V02.09", article_number="15420")
        self.assertIn("settings_registers", prof)
        self.assertIn("claris_filter_active", prof["settings_registers"])
        self.assertIn("language", prof["settings_registers"])

        # Synthetic EF533 EEPROM matching real register layout
        eeprom = {
            0x0038: 0x0001,  # CLARIS Filter Active
            0x00C3: 0x1000,  # high byte = 16 °dH
            0x0053: 0x0008,  # low byte = 8 * 0.25 = 2 h
            0x0049: 0x4000,  # bit 0x0040 clear -> ML; bit 0x4000 set -> Automatic after 10 min
            0x0024: 0x0100,  # high byte = 1 -> English
        }
        settings = decode_machine_settings_from_eeprom(prof, eeprom)
        self.assertEqual(settings["claris_filter_active"]["value"], "Active")
        self.assertTrue(settings["claris_filter_active"]["active"])
        self.assertEqual(settings["water_hardness_dh"]["value"], "16 °dH")
        self.assertEqual(settings["auto_switch_off_h"]["value"], "2 h")
        self.assertEqual(settings["volume_unit"]["value"], "ML")
        self.assertEqual(settings["milk_rinse_mode"]["value"], "Automatic after 10 min")
        self.assertEqual(settings["language"]["value"], "English")


if __name__ == "__main__":
    unittest.main()
