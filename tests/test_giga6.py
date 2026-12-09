"""GIGA 6 (EF566M) AS: reply must not be judged as an NTC shunt self-test."""
import unittest

import serial_io
from spectra_stats import live_sensors as sc


def _all_items(res):
    for v in res.values():
        if isinstance(v, list):
            for item in v:
                if isinstance(item, dict):
                    yield item


class TestGiga6AsLayout(unittest.TestCase):
    def _poll(self, as_reply, port):
        conn = serial_io.JuraSerialConnection("DEMO / SIMULATION (Jura S8)")
        orig = conn.query_ascii

        def fake(cmd, timeout=1.0):
            if cmd.strip() == "AS:":
                return as_reply
            return orig(cmd, timeout=timeout)

        conn.query_ascii = fake
        self.addCleanup(sc._last_bu_samples.pop, port, None)
        self.addCleanup(sc._last_flowmeter_samples.pop, port, None)
        return sc.query_live_sensors(port, conn=conn, fast_poll=False)

    def test_giga6_reply_gives_no_false_fault(self):
        res = self._poll("as:037B2D882DDC,03792D352E77", "mock_giga6_as")
        ntc = [i for i in _all_items(res) if i.get("id") == "heater_ntc_diagnostic_sensor"]
        self.assertFalse(any(i.get("ok") is False for i in ntc))

    def test_reversed_flag_order_not_judged(self):
        # Jura J9.2 One Touch (EF631M): flags come as 0001 then 0000
        res = self._poll("as:078F05DA0001,078F064C0000", "mock_ef631m_as")
        ntc = [i for i in _all_items(res) if i.get("id") == "heater_ntc_diagnostic_sensor"]
        self.assertTrue(ntc)
        self.assertEqual(ntc[0]["badge"], "N/A")
        self.assertIsNot(ntc[0]["ok"], False)
        # OFF (0000 -> 0x064C=1612) and ON (0001 -> 0x05DA=1498) must map by flag, without P518 ratio judgment
        self.assertEqual(res["telemetry"]["bean_adcs"], (1612, 1498))
        self.assertIsNone(res["telemetry"]["heater_ntc_shunt_ratio"])
        self.assertIsNone(res["telemetry"]["heater_ntc_self_test_ok"])

    def test_classic_shunt_reply_still_evaluated(self):
        res = self._poll("as:077206450000,077206A50001", "mock_classic_as")
        ntc = [i for i in _all_items(res) if i.get("id") == "heater_ntc_diagnostic_sensor"]
        self.assertTrue(ntc and ntc[0]["ok"])



class TestBeverageCategories(unittest.TestCase):
    def test_categories_for_chart_colours(self):
        from spectra_stats.session import classify_beverage
        self.assertEqual(classify_beverage("2 Coffees"), "Coffee")
        self.assertEqual(classify_beverage("Coffee on the Rocks"), "Coffee")
        self.assertEqual(classify_beverage("Latte Macchiato"), "Milk")
        self.assertEqual(classify_beverage("Milk Foam Portion"), "Milk")
        self.assertEqual(classify_beverage("Hot Water (Green Tea)"), "Water")
        self.assertEqual(classify_beverage("Thé vert"), "Water")



class TestGiga6DisplayTotal(unittest.TestCase):
    def test_total_matches_machine_display(self):
        import tempfile
        from unittest.mock import patch
        from spectra_stats.session import JuraStatsSession
        # Product table from a real GIGA 6 (display total 12829)
        table = {0x0282: 19, 0x0283: 3041, 0x0285: 5, 0x0286: 8, 0x0287: 61, 0x0288: 12,
                 0x0289: 1, 0x028A: 2, 0x028C: 1, 0x028D: 3, 0x028E: 1, 0x0290: 55,
                 0x0292: 136, 0x0294: 7, 0x0295: 4730, 0x0298: 1, 0x0299: 4}

        class Conn:
            is_open = True
            _is_smart_connect = False

            def query_ascii(self, cmd, timeout=1.0):
                if cmd.startswith("RE:"):
                    return "re:%04X" % table.get(int(cmd[3:], 16), 0)
                return None

        with tempfile.TemporaryDirectory() as home, patch.dict("os.environ", {"HOME": home, "USERPROFILE": home}):
            s = JuraStatsSession("COM_TEST")
            s.conn = Conn()
            s.is_legacy_cleartext = True
            s.address_width = 4
            s.ef_code = "EF566M V01.14"
            s.telemetry["article_number"] = "15310"
            mem = {a: 0 for a in range(0x40)}
            self.assertTrue(s.apply_local_offset_override(mem, article_num="15310"))
            self.assertEqual(s.total_cups, 12829)
            self.assertEqual(s.total_preparations, 12829)
            shown = {b["name"]: b["count"] for b in s.get_structured_summary()["beverages"]}
            # Same numbers as the machine's statistics screen
            self.assertEqual(shown["Espresso"], 33)
            self.assertEqual(shown["Coffee"], 12501)
            self.assertEqual(shown["Lungo Barista"], 10)
            self.assertEqual(shown["Cappuccino"], 69)
            self.assertEqual(shown["Cortado"], 0)
            self.assertNotIn("2 Coffees", shown)



class TestGiga6Switches(unittest.TestCase):
    """HZ: lines captured on a real GIGA 6 while pulling each part."""

    def _switches(self, hz):
        conn = serial_io.JuraSerialConnection("DEMO / SIMULATION (Jura S8)")
        orig = conn.query_ascii

        def fake(cmd, timeout=1.0):
            if cmd.strip() == "HZ:":
                return hz
            return orig(cmd, timeout=timeout)

        conn.query_ascii = fake
        port_key = "mock_giga6_sw"
        self.addCleanup(sc._last_bu_samples.pop, port_key, None)
        self.addCleanup(sc._last_flowmeter_samples.pop, port_key, None)
        res = sc.query_live_sensors(port_key, conn=conn, fast_poll=False)
        return {s["id"]: s for s in res["switches"]}, [a["name"] for a in res["alerts"]]

    def test_all_in(self):
        sw, alerts = self._switches("hz:01010110001100,0289,00EE,005F,0122,03BE,0291,3,7,0025,100100,12")
        self.assertTrue(sw["front_door"]["ok"])
        self.assertTrue(sw["drip_tray"]["ok"])
        self.assertTrue(sw["water_tank"]["ok"])
        self.assertEqual(sw["bean_hopper"]["badge"], "N/A")
        self.assertFalse(sw["claris_filter"]["active"])
        self.assertNotIn("Drip Tray Missing", alerts)

    def test_door_open_tray_out(self):
        sw, alerts = self._switches("hz:01010110000100,0289,00EE,00EF,0157,03E8,0253,3,7,0021,000010,12")
        self.assertFalse(sw["front_door"]["ok"])
        self.assertFalse(sw["drip_tray"]["ok"])
        self.assertIn("Front Door Open", alerts)
        self.assertIn("Drip Tray Missing", alerts)

    def test_door_open_tray_in(self):
        sw, alerts = self._switches("hz:01010110000100,0289,00EE,00EF,0157,03DB,024E,3,7,0021,000100,12")
        self.assertFalse(sw["front_door"]["ok"])
        # Tray is in, but only counts once the door is closed
        self.assertFalse(sw["drip_tray"]["ok"])
        self.assertEqual(sw["drip_tray"]["status"], "Tray In / Door Open")
        self.assertTrue(sw["drip_tray"]["door_open"])
        self.assertIn("Front Door Open", alerts)
        self.assertNotIn("Drip Tray Missing", alerts)

    def test_water_tank_out(self):
        sw, alerts = self._switches("hz:01010110001100,0289,00EE,00EF,0157,03B5,0243,3,7,0021,110100,12")
        self.assertFalse(sw["water_tank"]["ok"])
        self.assertTrue(sw["drip_tray"]["ok"])
        self.assertIn("Water Tank Low / Empty", alerts)

    def test_claris_filter_active_persists_across_fast_poll(self):
        conn = serial_io.JuraSerialConnection("DEMO / SIMULATION (Jura S8)")
        orig = conn.query_ascii

        def fake(cmd, timeout=1.0):
            if cmd.strip() == "RE:0029":
                return "re:0010"  # CLARIS filter active bit
            return orig(cmd, timeout=timeout)

        conn.query_ascii = fake
        port_key = "mock_claris_fast_poll"
        self.addCleanup(sc._last_bu_samples.pop, port_key, None)
        self.addCleanup(sc._last_flowmeter_samples.pop, port_key, None)
        res_initial = sc.query_live_sensors(port_key, conn=conn, fast_poll=False)
        sw_initial = {s["id"]: s for s in res_initial["switches"]}
        self.assertTrue(sw_initial["claris_filter"]["active"])
        self.assertEqual(sw_initial["claris_filter"]["badge"], "ACTIVE")

        res_fast = sc.query_live_sensors(port_key, conn=conn, fast_poll=True)
        sw_fast = {s["id"]: s for s in res_fast["switches"]}
        self.assertTrue(sw_fast["claris_filter"]["active"])
        self.assertEqual(sw_fast["claris_filter"]["badge"], "ACTIVE")



class TestJ92Counters(unittest.TestCase):
    """IMPRESSA J9.2 One Touch (EF631M): counters from a real machine (display total 18403)."""

    def test_total_and_drinks_match_display(self):
        import tempfile
        from unittest.mock import patch
        from spectra_stats.session import JuraStatsSession
        table = {0x0000: 113, 0x0001: 120, 0x0002: 15883, 0x0004: 606, 0x0005: 313, 0x0006: 66,
                 0x0008: 80, 0x0009: 28, 0x0013: 467, 0x0014: 305, 0x0021: 11, 0x00E2: 1302}

        class Conn:
            is_open = True
            _is_smart_connect = False

            def query_ascii(self, cmd, timeout=1.0):
                if cmd.startswith("RE:"):
                    return "re:%04X" % table.get(int(cmd[3:], 16), 0)
                return None

        with tempfile.TemporaryDirectory() as home, patch.dict("os.environ", {"HOME": home, "USERPROFILE": home}):
            s = JuraStatsSession("COM_TEST_J9")
            s.conn = Conn()
            s.is_legacy_cleartext = True
            s.address_width = 4
            s.ef_code = "EF631M"
            s.telemetry["article_number"] = "13765"
            mem = {a: table.get(a, 0) for a in range(0x40)}
            self.assertTrue(s.apply_local_offset_override(mem, article_num="13765"))
            self.assertEqual(s.total_preparations, 18403)
            shown = {b["name"]: b["count"] for b in s.get_structured_summary()["beverages"]}
            self.assertEqual(shown["Coffee"], 15883)
            self.assertEqual(shown["2 Coffees"], 1302)
            self.assertEqual(shown["Hot Water"], 305)
            self.assertEqual(shown["Milk Portion"], 467)


class TestUniversalSpecSchemaAndRegisterCsv(unittest.TestCase):
    """Verify bundled model specs pass Offset DB validation, patch round-trip, and universal register CSV export."""

    def test_giga6_and_j92_specs_validate_in_offset_db_and_patch_roundtrip(self):
        import json
        import os
        import tempfile
        from unittest.mock import patch
        import machine_library
        import offset_db_sync

        repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        for fname, flag_key in (
            ("EF566M_GIGA6.json", "match_machine_display"),
            ("EF631M_J9_2.json", "preparations_coffee_only"),
        ):
            spec_path = os.path.join(repo_root, "docs", "models", fname)
            with open(spec_path, "r", encoding="utf-8") as f:
                spec = json.load(f)
            entry = {
                k: v
                for k, v in spec.items()
                if k in (
                    "ef_code",
                    "model_family",
                    "appliance_type",
                    "article_number",
                    "article_numbers",
                    "address_width",
                    "max_words",
                    "notes",
                    "verified_offsets",
                )
            }
            ok, err = offset_db_sync.validate_machine_entry(spec["ef_code"], entry)
            self.assertTrue(ok, f"{fname} failed Offset DB validation: {err}")

            vo = dict(spec["verified_offsets"])
            vo["ef_code"] = spec["ef_code"]
            vo["article_number"] = spec["article_number"]
            vo["model_name"] = spec["model_family"]
            payload = machine_library.build_offset_patch_payload(vo)
            self.assertTrue(payload["override"][flag_key])
            with tempfile.TemporaryDirectory() as tmpdir:
                ov_file = os.path.join(tmpdir, "eeprom_overrides.json")
                with patch("profiles_db.EEPROM_OVERRIDES_FILE", ov_file):
                    ok_imp, msg, saved = machine_library.import_offset_patch(payload)
                    self.assertTrue(ok_imp, msg)
                    self.assertTrue(saved[flag_key])

    def test_universal_register_csv_redacts_identity_and_autodetects_model(self):
        import csv
        import os
        import tempfile
        from contrib.export_register_csv import export_register_csv

        # 0x007E/0x007F for article 13765 (0x35C5) -> auto-detects EF631M_J9_2.json!
        # Wait: decode_hw_article uses ASCII digits in 0x007E/0x007F or BCD/binary depending on model;
        # test both explicit raw hex dump with raw 0x0030-0x0032 secrets and article hint / JSON capture.
        with tempfile.TemporaryDirectory() as tmpdir:
            dump_txt = os.path.join(tmpdir, "sample_dump.txt")
            out_csv = os.path.join(tmpdir, "sample_registers.csv")
            with open(dump_txt, "w", encoding="utf-8") as f:
                f.write("0000: 0071 0078 3E0B 0000\n")
                f.write("0030: 4660 0033 34BF 0000\n")
                f.write("007E: 0035 00C5\n")  # 0x35C5 = 13765 -> auto-resolves EF631M_J9_2.json without CLI flags!

            _, count, matched = export_register_csv(dump_txt, output_path=out_csv)
            self.assertEqual(count, 10)
            self.assertIsNotNone(matched)
            self.assertEqual(matched["ef_code"], "EF631M")

            with open(out_csv, "r", encoding="utf-8-sig") as f:
                rows = {r["Address"]: r for r in csv.DictReader(f, delimiter=";")}
            self.assertEqual(rows["0x0002"]["Name"], "Coffee")
            self.assertEqual(rows["0x0002"]["Decimal"], "15883")
            # 0x0030-0x0032 must NOT leak raw hex or decimal values by default
            for id_addr in ("0x0030", "0x0031", "0x0032"):
                self.assertEqual(rows[id_addr]["Hex"], "----")
                self.assertEqual(rows[id_addr]["Decimal"], "")
                self.assertEqual(rows[id_addr]["Status"], "redacted")

    def test_shared_ef_does_not_hijack_unknown_article_while_single_family_ef_shares_layout(self):
        import profiles_db

        profiles_db.invalidate_model_specs_cache()
        # EF532M is shared across distinct models (E6 15058, E60 15082, WE6 15417):
        # an uncatalogued article must NOT fall back to E6's spec.
        self.assertIsNone(profiles_db.get_model_spec("EF532M V01.31", article_number="15999"))
        # EF631M is a single model family (IMPRESSA J9.2 One Touch): regional/color
        # article variants still inherit the verified EF631M counter layout.
        spec_j92 = profiles_db.get_model_spec("EF631M", article_number="13587")
        self.assertIsNotNone(spec_j92)
        self.assertEqual(spec_j92["ef_code"], "EF631M")


if __name__ == "__main__":
    unittest.main()
