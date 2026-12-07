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
        return sc.query_live_sensors(port, conn=conn, fast_poll=False)

    def test_giga6_reply_gives_no_false_fault(self):
        res = self._poll("as:037B2D882DDC,03792D352E77", "mock_giga6_as")
        ntc = [i for i in _all_items(res) if i.get("id") == "heater_ntc_diagnostic_sensor"]
        self.assertFalse(any(i.get("ok") is False for i in ntc))

    def test_classic_shunt_reply_still_evaluated(self):
        res = self._poll("as:077206450000,077206A50001", "mock_classic_as")
        ntc = [i for i in _all_items(res) if i.get("id") == "heater_ntc_diagnostic_sensor"]
        self.assertTrue(ntc and ntc[0]["ok"])



class TestBeverageCategories(unittest.TestCase):
    def test_categories_for_chart_colours(self):
        from spectra_stats.session import classify_beverage
        self.assertEqual(classify_beverage("2 Coffees"), "Coffee")
        self.assertEqual(classify_beverage("Latte Macchiato"), "Milk")
        self.assertEqual(classify_beverage("Milk Foam Portion"), "Milk")
        self.assertEqual(classify_beverage("Hot Water (Green Tea)"), "Water")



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


if __name__ == "__main__":
    unittest.main()
