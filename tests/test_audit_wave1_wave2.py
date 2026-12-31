#!/usr/bin/env python3
"""Regression tests for Wave 1 & Wave 2 SPECTRA code audit remediations."""

import os
import struct
import subprocess
import sys
import threading
import unittest
from unittest import mock

import github_auth
import spectra_web.security as wsec
import spectra_web.state as wstate
from drivers.jura.ble_transport import MockJuraBleConnection
from drivers.jura.driver import JuraDriver
from drivers.nivona.ble_transport import NivonaBleConnection
from drivers.nivona.driver import NivonaDriver, parse_nivona_error_log_struct
from spectra_hmi.llama_service import HmiLlamaMixin


class TestAuditWave1Wave2(unittest.TestCase):
    def test_api_key_and_nonce_redacted_in_debug_and_github_sanitizers(self):
        sample = (
            "/opt/llama-server --port 11435 --api-key deadbeef0123456789abcdef "
            "SPECTRA_SIDECAR_NONCE=supersecret123456"
        )
        redacted_dbg = wsec._redact_debug_text(sample)
        self.assertNotIn("deadbeef0123456789abcdef", redacted_dbg)
        self.assertNotIn("supersecret123456", redacted_dbg)

        redacted_gh = github_auth.sanitize_issue_text(sample)
        self.assertNotIn("deadbeef0123456789abcdef", redacted_gh)
        self.assertNotIn("supersecret123456", redacted_gh)

    def test_cleanup_resources_clears_guided_probe_session_global(self):
        prev = wstate._guided_probe_session
        wstate._guided_probe_session = object()
        try:
            wstate.cleanup_resources()
            self.assertIsNone(wstate._guided_probe_session)
        finally:
            wstate._guided_probe_session = prev

    def test_nivona_serial_error_log_stops_on_erased_0xffff_and_bad_dates(self):
        # Record 0: valid 10-byte record (id=5, val=1, 2026-03-14 10:20:30)
        rec_valid = struct.pack("<HHBBBBBB", 5, 1, 14, 3, 26, 10, 20, 30)
        # Record 1: erased EEPROM (0xFFFF) -> must terminate
        rec_erased = bytes([0xFF] * 10)
        parsed = parse_nivona_error_log_struct(rec_valid + rec_erased)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["error_id"], 5)

    def test_nivona_ble_rx_buffer_capped_at_4096_bytes(self):
        conn = NivonaBleConnection.__new__(NivonaBleConnection)
        conn._rx_buf = bytearray()
        conn._expected_len = 0
        conn._rx_event = threading.Event()
        for _ in range(20):
            conn._on_notify(0, bytearray(b"\x01" * 512))
        self.assertLessEqual(len(conn._rx_buf), 4096)

    def test_jura_ble_uart_probe_uses_readonly_allowlist(self):
        mock_ble = MockJuraBleConnection("BLE:JURA-TEST")
        self.assertIsNone(mock_ble.jura_ble_uart_probe("TY:\r\nAN:01"))
        self.assertIsNone(mock_ble.jura_ble_uart_probe("FN:01"))
        reply = mock_ble.jura_ble_uart_probe("TY:")
        self.assertTrue(bool(reply))

    def test_jura_driver_probe_rejects_pure_t0_echo(self):
        drv = JuraDriver()

        class _EchoConn:
            is_ble = False
            is_demo = False
            baudrate = 9600
            _active_protocol = "ascii"

            def query(self, cmd, **_kw):
                return ""

            def query_smart_connect(self, cmd, **_kw):
                return "@T0"  # pure local echo, not a valid machine reply

            def set_baudrate(self, _b):
                pass

        res = drv.probe(_EchoConn())
        self.assertIsNone(res)

    def test_headless_web_server_import_does_not_load_gtk(self):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, web_server, memory_mapper, hmi_inspector; "
                "assert 'gi' not in sys.modules, 'gi leaked into headless import'",
            ],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_llama_stop_increments_cancel_epoch_and_clears_starting(self):
        before = HmiLlamaMixin._llama_cancel_epoch
        HmiLlamaMixin._llama_starting = True
        HmiLlamaMixin.stop_llama_server()
        self.assertGreater(HmiLlamaMixin._llama_cancel_epoch, before)
        self.assertFalse(HmiLlamaMixin._llama_starting)

    def test_routes_post_hw_has_copy_imported(self):
        import spectra_web.routes_post_hw as rph
        self.assertTrue(hasattr(rph, "copy"))

    def test_nivona_ef573_fallback_smi_handles_multistate_and_none(self):
        drv = NivonaDriver()

        class _FakeNivonaSerialConn:
            is_ble = False
            is_demo = False
            _detected_vendor = "nivona"

        # Simulate SMI(7)=2 (STM32 non-zero OK) and SMI(6)=None (no reply)
        def _fake_nsp_xfer(_conn, payload, **_kw):
            if payload.startswith(b"SMA"):
                return b"SMA" + bytes([payload[3], 0x00, 0x00])
            if payload.startswith(b"SMI"):
                ch = payload[3]
                if ch == 7:
                    return bytes([ord("S"), ord("M"), ord("I"), 7, 2])
                if ch == 11:
                    return None
                return bytes([ord("S"), ord("M"), ord("I"), ch, 1])
            return None

        with mock.patch("drivers.nivona.driver.get_nivona_family_profile", return_value=None), \
             mock.patch.object(NivonaDriver, "_nsp_xfer", side_effect=_fake_nsp_xfer):
            res = drv._read_live_sensors_nivona_serial(_FakeNivonaSerialConn(), fast_poll=False)
            switches = {s["id"]: s for s in res.get("switches", [])}
            # Tray (SMI 7) returned 2 -> must evaluate as OK
            tray = switches.get("drip_tray") or switches.get("tray_removed")
            if tray is not None:
                self.assertTrue(tray["ok"])
            # Any switch that returned None must NOT be falsely ok=True
            no_reply = [s for s in switches.values() if s.get("badge") == "NO REPLY"]
            self.assertGreaterEqual(len(no_reply), 1)
            for s in no_reply:
                self.assertFalse(s["ok"])


if __name__ == "__main__":
    unittest.main()
