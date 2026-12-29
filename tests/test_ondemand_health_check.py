import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spectra_stats.session import JuraStatsSession
from tests.test_contracts import _rust_gateway_is_long_route


class TestOnDemandHealthCheck(unittest.TestCase):
    def _make_mock_conn(self):
        conn = MagicMock()
        conn.is_open = True
        conn.is_demo = False
        conn.query_ascii.side_effect = lambda cmd, timeout=1.0: {
            "TY:": "ty:EF513 V01.18",
            "RE:007E": "re:3500",
            "RE:007F": "re:5D00",
            "RT:0000": "rt:00000C072EB7000008A603F4000118D6004A0025355800000000010C00000057",
            "RT:0010": "rt:694C001101190018008B47590000000000000000002500050018000000000273",
            "RT:0020": "rt:00000000000100290828500A00040C50022900000C0E1014140607082D64141E",
            "RT:0030": "rt:AC00000430D02EF80000031602191E0500321E76046E1450160F0014012C0276",
            "RE:0100": "re:435A",
            "RE:0101": "re:1AD5",
            "RE:0102": "re:2887",
        }.get(cmd, None)
        return conn

    def test_fast_data_pull_skips_live_sensors_by_default(self):
        sess = JuraStatsSession(port_name="/dev/ttyUSB0")
        sess.conn = self._make_mock_conn()
        with patch.object(sess, "query_live_sensors", return_value={"ok": True}) as mock_live:
            ok = sess.run_interrogation()
        self.assertTrue(ok)
        mock_live.assert_not_called()
        self.assertEqual(sess.live_sensors, {})
        self.assertEqual(sess.model_family, "IMPRESSA F50 EUP Classic")
        self.assertEqual(sess.telemetry.get("spdl_country_code"), "CZ")
        self.assertEqual(sess.telemetry.get("spdl_download_date"), "21.6.2003")

    def test_opt_in_include_live_sensors_runs_health_check(self):
        sess = JuraStatsSession(port_name="/dev/ttyUSB0")
        sess.conn = self._make_mock_conn()
        with patch.object(sess, "query_live_sensors", return_value={"alerts": [], "sensors": []}) as mock_live:
            ok = sess.run_interrogation(include_live_sensors=True)
        self.assertTrue(ok)
        mock_live.assert_called_once()
        self.assertEqual(sess.live_sensors, {"alerts": [], "sensors": []})

    def test_on_demand_health_endpoint_has_long_gateway_timeout(self):
        self.assertTrue(_rust_gateway_is_long_route("/api/stats/health"))


if __name__ == "__main__":
    unittest.main()
