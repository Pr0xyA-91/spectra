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


if __name__ == "__main__":
    unittest.main()
