#!/usr/bin/env python3
"""
Unit tests for J.O.E. CSV parsing and EEPROM correlation in spectra_probe.py.
Verifies robust handling of non-numeric product values, thousands separators,
and mixed delimiters.
"""

import os
import sys
import unittest

import spectra_probe


class TestSpectraProbeJoe(unittest.TestCase):
    """Test parse_joe_csv_lines and correlate_with_joe resilience."""

    def test_parse_joe_csv_lines_with_formatting_and_non_numeric(self):
        csv_data = [
            "Model Name: Jura ENA 8",
            "Article Number: 15493",
            "",
            "Cockpit",
            "Water Filter,Inserted",
            "Descaling,Not Required",
            "",
            "Maintenance Counter",
            "Filter Change,12",
            "Descaling,1 050",
            "Cleaning,1,234",
            "Rinse Cycle,N/A",
            "",
            "Product Counter",
            "Total Number of Products,5,678",
            "1 Espresso,240",
            "2 Espressi,1 234",
            "1 Coffee,1,500",
            "1 Cappuccino,N/A",
            "1 Flat White,---",
            "1 Hot Water,Unknown",
        ]

        parsed = spectra_probe.parse_joe_csv_lines(csv_data)
        self.assertEqual(parsed["model_name"], "Jura ENA 8")
        self.assertEqual(parsed["article_number"], "15493")
        self.assertEqual(parsed["cockpit"]["Water Filter"], "Inserted")

        # Maintenance items
        self.assertEqual(parsed["maintenance"]["Filter Change"], 12)
        self.assertEqual(parsed["maintenance"]["Descaling"], 1050)
        self.assertEqual(parsed["maintenance"]["Cleaning"], 1234)
        self.assertEqual(parsed["maintenance"]["Rinse Cycle"], "N/A")

        # Products items
        self.assertEqual(parsed["total_products"], 5678)
        self.assertEqual(parsed["products"]["1 Espresso"], 240)
        self.assertEqual(parsed["products"]["2 Espressi"], 1234)
        self.assertEqual(parsed["products"]["1 Coffee"], 1500)
        self.assertEqual(parsed["products"]["1 Cappuccino"], "N/A")
        self.assertEqual(parsed["products"]["1 Flat White"], "---")
        self.assertEqual(parsed["products"]["1 Hot Water"], "Unknown")

    def test_correlate_with_joe_non_numeric_product_values_do_not_crash(self):
        # Simulated EEPROM mapping with words
        eeprom = {
            0x0180: 240,   # 1 Espresso
            0x0181: 1234,  # 2 Espressi
            0x0007: 12,    # Filter Change
        }

        joe_data = {
            "products": {
                "1 Espresso": 240,
                "2 Espressi": 1234,
                "1 Cappuccino": "N/A",         # Non-numeric string value
                "1 Flat White": "Unavailable", # Non-numeric string value
                "1 Hot Water": 0,
            },
            "maintenance": {
                "Filter Change": 12,
                "Descaling": "N/A",
            }
        }

        # Should complete successfully without raising TypeError
        correlations = spectra_probe.correlate_with_joe(eeprom, joe_data)

        # 1 Espresso and 2 Espressi counted, string entries skipped
        summary = correlations["summary"]
        self.assertEqual(summary["total_products_checked"], 3)  # 240, 1234, 0
        self.assertEqual(summary["matched_products"], 2)        # 240 at 0x0180, 1234 at 0x0181

        self.assertEqual(summary["total_maint_checked"], 1)     # 12 counted, 'N/A' skipped
        self.assertEqual(summary["matched_maint"], 1)

        # Check matched products list
        matched_names = [p["name"] for p in correlations["products"] if p["matched"]]
        self.assertIn("1 Espresso", matched_names)
        self.assertIn("2 Espressi", matched_names)

    def test_correlate_with_joe_dual_spout_parallel_banks_and_disambiguation(self):
        """
        Verify universal dual-spout (1x + 2 * 2x) pair discovery across arbitrary
        parallel banks, dominant-stride precedence over isolated coincidental exact
        matches, overflow pair detection, and anchor-proximity disambiguation.
        """
        # Arbitrary non-standard bank addresses (proving zero address hardcoding):
        # 1x bank: 0x0040..0x0044, 2x bank: 0x0120..0x0123 (stride +0x00E0)
        # Overflow 2x + extended single: 0x01C0 (2x Milk), 0x01C1 (Green Tea), 0x01C2 (Pot)
        # Coincidental noise: 0x00AC == 5121 (matches Special Coffee total),
        #                     0x0189 == 91 (daily counter colliding with Green Tea)
        eeprom = {
            0x0040: 4299,   # 1x Ristretto
            0x0041: 11841,  # 1x Espresso
            0x0042: 5095,   # 1x Special coffee
            0x0043: 4628,   # 1x Portion of milk (overflow 2x at 0x01C0)
            0x0044: 1301,   # Hot water (single-only)
            0x0120: 219,    # 2x Ristretto  (4299 + 2*219 = 4737)
            0x0121: 3281,   # 2x Espresso   (11841 + 2*3281 = 18403)
            0x0122: 13,     # 2x Special    (5095 + 2*13 = 5121)
            0x01C0: 41,     # 2x Milk       (4628 + 2*41 = 4710)
            0x01C1: 91,     # Green tea     (exact, adjacent to 0x01C0 & 0x01C2)
            0x01C2: 78,     # Pot of coffee (unique exact anchor)
            0x00AC: 5121,   # Isolated config word colliding with Special coffee total
            0x0189: 91,     # Unrelated register colliding with Green tea
            0x0050: 357,    # Cleaning (unique maint anchor)
            0x0051: 10,     # Descaling (adjacent to Cleaning)
            0x0199: 10,     # Unrelated register colliding with Descaling
        }
        joe_data = {
            "products": {
                "Ristretto": 4737,
                "Espresso": 18403,
                "Special coffee": 5121,
                "Portion of milk": 4710,
                "Hot water": 1301,
                "Hot water for green tea": 91,
                "Pot of coffee": 78,
            },
            "maintenance": {
                "Cleaning operations": 357,
                "Descaling operations": 10,
            },
        }

        corr = spectra_probe.correlate_with_joe(eeprom, joe_data, use_ollama=False)
        self.assertEqual(corr["summary"]["matched_products"], 7)
        self.assertEqual(corr["summary"]["matched_maint"], 2)

        by_name = {p["name"]: p for p in corr["products"]}
        self.assertEqual(by_name["Ristretto"]["dual_spout_pair"]["single_addr"], "0x0040")
        self.assertEqual(by_name["Ristretto"]["dual_spout_pair"]["double_addr"], "0x0120")
        self.assertEqual(by_name["Espresso"]["dual_spout_pair"]["single_addr"], "0x0041")
        self.assertEqual(by_name["Espresso"]["dual_spout_pair"]["double_addr"], "0x0121")
        # Dominant stride must beat isolated exact collision 0x00AC
        self.assertTrue(by_name["Special coffee"]["dual_spout_pair"]["prefer_over_exact"])
        self.assertEqual(by_name["Special coffee"]["dual_spout_pair"]["single_addr"], "0x0042")
        self.assertEqual(by_name["Special coffee"]["dual_spout_pair"]["double_addr"], "0x0122")
        # Overflow pair adjacent to 1x bank + secondary anchor 0x01C2
        self.assertEqual(by_name["Portion of milk"]["dual_spout_pair"]["single_addr"], "0x0043")
        self.assertEqual(by_name["Portion of milk"]["dual_spout_pair"]["double_addr"], "0x01C0")
        # Bank proximity must prefer 0x01C1 over 0x0189 for Green tea
        self.assertEqual(by_name["Hot water for green tea"]["suggested_address"], "0x01C1")
        self.assertEqual(by_name["Hot water"]["suggested_address"], "0x0044")
        self.assertEqual(by_name["Pot of coffee"]["suggested_address"], "0x01C2")

        m_by_name = {m["name"]: m for m in corr["maintenance"]}
        self.assertEqual(m_by_name["Descaling operations"]["suggested_address"], "0x0051")

    def test_calibrate_eeprom_offsets_from_joe_emits_dual_spout_entries(self):
        """AI calibration expands verified dual-spout pairs into both 1x and 2x entries."""
        from unittest.mock import patch
        import spectra_ai

        eeprom = {
            0x0010: 1000,
            0x0011: 2000,
            0x0090: 150,   # 1000 + 2*150 = 1300
            0x0091: 250,   # 2000 + 2*250 = 2500
            0x0012: 50,    # Single-only Hot water
        }
        bundle = {
            "identity": {"model_name": "DualTest", "article_number": "99999"},
            "gateways": {"TY:": "EF999M V01.00"},
            "eeprom_words": {f"0x{a:04X}": v for a, v in eeprom.items()},
            "joe_ground_truth": {
                "products": {
                    "Espresso": 1300,
                    "Coffee": 2500,
                    "Hot water": 50,
                },
                "maintenance": {},
                "cockpit": {},
            },
        }
        with patch.object(spectra_ai, "_resolve_active_model", return_value=(True, "mock-model", "")), \
             patch.object(spectra_ai, "is_cancel_requested", return_value=False), \
             patch.object(spectra_ai, "_query_ollama_json", return_value=(None, "timeout")):
            res = spectra_ai.calibrate_eeprom_offsets_from_joe(bundle)

        self.assertTrue(res["success"])
        prods = res["override"]["products"]
        self.assertEqual(len(prods), 5)
        by_name = {p["name"]: p for p in prods}
        self.assertEqual(by_name["Espresso"]["addr"], 0x0010)
        self.assertFalse(by_name["Espresso"]["is_double"])
        self.assertEqual(by_name["2 x Espresso"]["addr"], 0x0090)
        self.assertTrue(by_name["2 x Espresso"]["is_double"])
        self.assertEqual(by_name["Coffee"]["addr"], 0x0011)
        self.assertEqual(by_name["2 x Coffee"]["addr"], 0x0091)
        self.assertEqual(by_name["Hot water"]["addr"], 0x0012)
        self.assertFalse(by_name["Hot water"]["is_double"])


if __name__ == "__main__":
    unittest.main()
