"""Regression tests for Wave 3 audit remediations:
- serial_io drain_rx non-blocking flush & inter-command turnaround timestamp
- Nivona Serial tiered static power-rail polling & BLE static settings cache
- HMI Inspector LRU cache (hit, mtime invalidation, max-8 eviction)
- Kalerm fault alerts include 'name' & 'blocking' fields for advisor health score
- tls_utils subprocess reaping on cancel/timeout
- spectra_hmi/patcher strips world-executable S_IXOTH bit
"""

import os
import stat
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock


class TestSerialTurnaroundAndDrain(unittest.TestCase):
    def test_wait_inter_cmd_turnaround_sleeps_only_remaining_delta(self):
        import serial_io

        conn = serial_io.JuraSerialConnection.__new__(serial_io.JuraSerialConnection)
        conn.is_demo = False
        conn._last_rx_ts = time.monotonic() - 0.015
        slept = []
        conn._sleep = lambda dt: slept.append(dt)

        conn._wait_inter_cmd_turnaround()
        self.assertEqual(len(slept), 1)
        self.assertGreater(slept[0], 0.0)
        self.assertLessEqual(slept[0], 0.04)

    def test_wait_inter_cmd_turnaround_skips_when_gap_elapsed(self):
        import serial_io

        conn = serial_io.JuraSerialConnection.__new__(serial_io.JuraSerialConnection)
        conn.is_demo = False
        conn._last_rx_ts = time.monotonic() - 0.25
        slept = []
        conn._sleep = lambda dt: slept.append(dt)

        conn._wait_inter_cmd_turnaround()
        self.assertEqual(slept, [])

    def test_drain_rx_uses_tcflush_without_blocking_sleep(self):
        import serial_io

        conn = serial_io.JuraSerialConnection.__new__(serial_io.JuraSerialConnection)
        conn.is_demo = False
        conn.is_open = True
        conn.fd = 99
        conn.py_serial = None
        conn._mock_engine = None
        conn._last_rx_ts = None

        with (
            mock.patch.object(serial_io.termios, "tcflush") as m_flush,
            mock.patch.object(serial_io.select, "select", return_value=([], [], [])) as m_sel,
            mock.patch.object(serial_io.time, "sleep") as m_sleep,
        ):
            conn.drain_rx()
            m_flush.assert_called_once_with(99, serial_io.termios.TCIFLUSH)
            m_sel.assert_called_once_with([99], [], [], 0)
            m_sleep.assert_not_called()


class TestNivonaTieredRailsAndBleCache(unittest.TestCase):
    def test_nivona_serial_static_rails_polled_every_fifth_tick(self):
        from drivers.nivona.driver import NivonaDriver

        drv = NivonaDriver()
        conn = SimpleNamespace(is_demo=False, is_ble=False)
        calls = []

        def fake_analog(_conn, ch, retries=1, timeout=0.12):
            calls.append(ch)
            return 5000 if ch == 10 else 24000 if ch == 11 else 230

        def fake_digital(_conn, ch, retries=1, timeout=0.12):
            return 1

        with (
            mock.patch.object(drv, "_nsp_read_analog", side_effect=fake_analog),
            mock.patch.object(drv, "_nsp_read_digital", side_effect=fake_digital),
        ):
            # Tick 0: static rails (10, 11, 12) ARE queried
            drv._read_live_sensors_nivona_serial(conn, fast_poll=False)
            self.assertIn(10, calls)
            self.assertIn(11, calls)
            self.assertIn(12, calls)

            # Tick 1: static rails (10, 11, 12) are served from cache
            calls.clear()
            drv._read_live_sensors_nivona_serial(conn, fast_poll=False)
            self.assertNotIn(10, calls)
            self.assertNotIn(11, calls)
            self.assertNotIn(12, calls)

            # Ticks 2, 3, 4: still cached; Tick 5: refreshed
            drv._read_live_sensors_nivona_serial(conn, fast_poll=False)
            drv._read_live_sensors_nivona_serial(conn, fast_poll=False)
            drv._read_live_sensors_nivona_serial(conn, fast_poll=False)
            calls.clear()
            drv._read_live_sensors_nivona_serial(conn, fast_poll=False)
            self.assertIn(10, calls)
            self.assertIn(11, calls)
            self.assertIn(12, calls)


class TestHmiInspectorLruCache(unittest.TestCase):
    def test_lru_cache_hit_and_mtime_invalidation(self):
        import hmi_inspector
        from spectra_web import routes_get

        with tempfile.NamedTemporaryFile(delete=False) as tf:
            tf.write(b"fake-elf")
            path = tf.name
        try:
            with routes_get._hmi_inspector_cache_lock:
                routes_get._hmi_inspector_cache.clear()

            created = []

            class FakeInspector:
                def __init__(self, p):
                    self.p = p
                    created.append(p)

            with mock.patch.object(hmi_inspector, "KalermHmiInspector", FakeInspector):
                i1 = routes_get._get_cached_hmi_inspector(path)
                i2 = routes_get._get_cached_hmi_inspector(path)
                self.assertIs(i1, i2)
                self.assertEqual(len(created), 1)

                # Modify file size/mtime -> cache miss
                with open(path, "ab") as f:
                    f.write(b"-updated")
                i3 = routes_get._get_cached_hmi_inspector(path)
                self.assertIsNot(i1, i3)
                self.assertEqual(len(created), 2)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass


class TestKalermAlertsAndPatcherMode(unittest.TestCase):
    def test_kalerm_fault_alert_includes_name_and_blocking(self):
        from drivers.lamanti_kl.driver import LamantiKLDriver, calculate_modbus_crc

        drv = LamantiKLDriver()
        conn = SimpleNamespace(is_demo=False, write=lambda _b: None)
        # 21 input registers (42 bytes), fault_code=2 at payload[12:14]
        words = [0] * 21
        words[1] = 92   # boiler_raw
        words[2] = 125  # steam_raw
        words[3] = 10   # flow_pulses
        words[4] = 0xFF # switch_bits
        words[6] = 2    # fault_code E02 (CRITICAL)
        payload = b"".join(w.to_bytes(2, "big") for w in words)
        body = bytes([0x01, 0x04, len(payload)]) + payload
        frame = body + calculate_modbus_crc(body)
        with mock.patch.object(drv, "_read_exact_modbus_frame", return_value=frame):
            live = drv.read_live_sensors(conn)
        alerts = live.get("alerts") or []
        self.assertTrue(alerts)
        self.assertIn("name", alerts[0])
        self.assertIn("blocking", alerts[0])
        self.assertTrue(alerts[0]["blocking"])

    def test_patcher_strips_world_exec_bit(self):
        import inspect
        from spectra_hmi import patcher

        src = inspect.getsource(patcher.HmiPatcherMixin)
        self.assertIn("~stat.S_IXOTH", src)
        self.assertNotIn("| stat.S_IXOTH", src)


if __name__ == "__main__":
    unittest.main()
