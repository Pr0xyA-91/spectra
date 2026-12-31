#!/usr/bin/env python3
"""
Tests for Sprint 2 model confirmation API (`POST /api/session/confirm_model`),
`machine_model` propagation in `/api/machines`, and shared `decode_hw_article()` parity.
"""

import json
import os
import tempfile
import unittest
from io import BytesIO
from unittest.mock import patch

import profiles_db
import spectra_probe
import stats_collector
from spectra_stats.decoders import decode_hw_article
from spectra_web import state as _wstate
from spectra_web.routes_post_hw import PostHardwareRoutesMixin


class _DummyHandler(PostHardwareRoutesMixin):
    def __init__(self, path: str, body: dict = None):
        self.path = path
        self.headers = {"Content-Type": "application/json"}
        self.rfile = BytesIO(json.dumps(body or {}).encode("utf-8"))
        self.sent_status = 200
        self.sent_json = None

    def _send_json(self, obj, status=200):
        self.sent_status = status
        self.sent_json = obj


class TestModelConfirmationFlow(unittest.TestCase):
    def setUp(self):
        profiles_db.invalidate_model_specs_cache()
        self._orig_sess = _wstate._active_session
        self._orig_cache = _wstate._last_stats_cache

    def tearDown(self):
        _wstate._active_session = self._orig_sess
        _wstate._last_stats_cache = self._orig_cache
        profiles_db.invalidate_model_specs_cache()

    def test_shared_decode_hw_article_parity_between_session_and_probe(self):
        ee = {0x007E: 0x3A00, 0x007F: 0xD200, 0x0030: 48587, 0x0032: 0x378D}
        self.assertEqual(decode_hw_article(ee), "15058")
        ident = spectra_probe.decode_machine_identity(ee, {"TY:": "EF532M V01.31", "TL:": "BL_RL78 V01.31"})
        self.assertEqual(ident["article_number"], "15058")

        # Low byte 0x00 article (15104 = 0x3B00)
        ee_zero_lo = {0x007E: 0x3B00, 0x007F: 0x0000}
        self.assertEqual(decode_hw_article(ee_zero_lo), "15104")
        ident_zero = spectra_probe.decode_machine_identity(ee_zero_lo, {"TY:": "EF532M V01.31", "TL:": ""})
        self.assertEqual(ident_zero["article_number"], "15104")

    def test_confirm_model_endpoint_redecodes_cached_eeprom_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            fake_ov = os.path.join(td, "overrides.json")
            with patch.object(profiles_db, "EEPROM_OVERRIDES_FILE", fake_ov):
                sess = stats_collector.JuraStatsSession(port_name="DEMO:EF532M")
                sess.raw_model_str = "EF532M V01.31"
                sess.ef_code = "EF532M V01.31"
                sess.profile = profiles_db.find_profile("EF532M V01.31")  # Ambiguous -> E60
                sess.model_family = "E60"
                sess.detection_source = "exact_firmware_ef"
                sess.detection_confidence = "medium"
                sess.telemetry = {"article_number": "15082", "serial_number": "20171213048587"}
                sess.last_eeprom = {
                    0x0180: 7068,
                    0x0182: 33339,
                    0x0184: 28,
                    0x0187: 44,
                    0x0188: 53,
                    0x0189: 623,
                    0x018B: 4812,
                    0x0007: 37627,
                    0x0008: 7,
                    0x0009: 5,
                    0x0020: 18,
                    0x0021: 1,
                    0x0022: 1,
                }
                _wstate._active_session = sess
                _wstate._last_stats_cache = sess.get_structured_summary()

                from urllib.parse import urlparse
                h = _DummyHandler("/api/session/confirm_model")
                handled = h._post_hw_and_mapper(
                    urlparse("/api/session/confirm_model"),
                    {"article_number": "15058", "ef_code": "EF532M V01.31", "model_family": "E6"},
                )
                self.assertTrue(handled)
                self.assertIsNotNone(h.sent_json)
                self.assertTrue(h.sent_json.get("success"))
                upd = h.sent_json["updated_stats"]
                self.assertEqual(upd["machine_model"], "E6")
                self.assertEqual(upd["article_number"], "15058")
                self.assertEqual(upd["detection_source"], "user_confirmed")
                self.assertEqual(upd["detection_confidence"], "high")
                self.assertEqual(upd["total_preparations"], 45967)

    def test_disconnect_keep_cache_closes_session_and_preserves_stats_cache(self):
        from urllib.parse import urlparse
        closed = []

        class _FakeSession:
            def close(self):
                closed.append(True)

        _wstate._active_session = _FakeSession()
        _wstate._current_port = "/dev/ttyUSB0"
        _wstate._last_stats_cache = {"machine_model": "E6", "total_preparations": 45967}
        _wstate._last_sensor_payload = {"telemetry": {"heater_coffee_c": 92.0}}
        _wstate._consecutive_sensor_errors = 2

        h = _DummyHandler("/api/session/disconnect")
        handled = h._post_hw_and_mapper(
            urlparse("/api/session/disconnect"),
            {"clear_cache": False},
        )
        self.assertTrue(handled)
        self.assertTrue(h.sent_json.get("success"))
        self.assertTrue(h.sent_json.get("disconnected"))
        self.assertFalse(h.sent_json.get("cache_cleared"))
        self.assertEqual(h.sent_json.get("previous_port"), "/dev/ttyUSB0")
        self.assertEqual(closed, [True])
        self.assertIsNone(_wstate._active_session)
        self.assertEqual(_wstate._current_port, "")
        self.assertIsNone(_wstate._last_sensor_payload)
        self.assertEqual(_wstate._consecutive_sensor_errors, 0)
        self.assertEqual(_wstate._last_stats_cache, {"machine_model": "E6", "total_preparations": 45967})

    def test_disconnect_clear_cache_closes_session_and_wipes_stats_cache(self):
        from urllib.parse import urlparse
        closed = []

        class _FakeSession:
            def close(self):
                closed.append(True)

        _wstate._active_session = _FakeSession()
        _wstate._current_port = "/dev/ttyUSB0"
        _wstate._last_stats_cache = {"machine_model": "E6", "total_preparations": 45967}
        _wstate._last_sensor_payload = {"telemetry": {"heater_coffee_c": 92.0}}

        h = _DummyHandler("/api/session/disconnect")
        handled = h._post_hw_and_mapper(
            urlparse("/api/session/disconnect"),
            {"clear_cache": True},
        )
        self.assertTrue(handled)
        self.assertTrue(h.sent_json.get("success"))
        self.assertTrue(h.sent_json.get("cache_cleared"))
        self.assertEqual(closed, [True])
        self.assertIsNone(_wstate._active_session)
        self.assertEqual(_wstate._current_port, "")
        self.assertIsNone(_wstate._last_stats_cache)
        self.assertIsNone(_wstate._last_sensor_payload)

    def test_disconnect_does_not_deadlock_when_session_lock_is_held(self):
        from urllib.parse import urlparse
        import threading
        closed = []

        class _WedgedSession:
            def close(self):
                closed.append(True)

        _wstate._active_session = _WedgedSession()
        _wstate._current_port = "/dev/ttyUSB1"
        _wstate._last_stats_cache = {"machine_model": "IMPRESSA C5"}

        # Hold _session_lock on another thread to simulate a wedged USB serial read
        locked = threading.Event()
        release = threading.Event()

        def _holder():
            with _wstate._session_lock:
                locked.set()
                release.wait(timeout=5.0)

        t = threading.Thread(target=_holder, daemon=True)
        t.start()
        locked.wait(timeout=2.0)
        try:
            h = _DummyHandler("/api/session/disconnect")
            handled = h._post_hw_and_mapper(
                urlparse("/api/session/disconnect"),
                {"clear_cache": True},
            )
            self.assertTrue(handled)
            self.assertFalse(h.sent_json.get("success"))
            self.assertEqual(getattr(h, "sent_status", None), 409)
            self.assertTrue(len(closed) >= 1)
            # Must NOT mutate shared globals without holding _session_lock
            self.assertIsNotNone(_wstate._active_session)
        finally:
            release.set()
            t.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
