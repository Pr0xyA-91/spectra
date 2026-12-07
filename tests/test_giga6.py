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


if __name__ == "__main__":
    unittest.main()
