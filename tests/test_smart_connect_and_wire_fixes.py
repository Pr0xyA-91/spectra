#!/usr/bin/env python3
"""
Regression unit tests for Jura Smart Connect & 4:1 Wire Carrier fixes:
1. Smart Connect Poll #1 and Poll #2+ in query_live_sensors() (no NameError, no _cached_ef="" flip).
2. Mode A -> Mode B fallback when TY: responds or times out and RT: times out or returns all zeros,
   populating session.last_eeprom from @TR:32 without 45s of cascading timeouts.
3. Optical loopback echo stripping in query_encrypted() / _send_encrypted_cmd().
4. 4:1 wire carrier auto-detection in query_ascii().
5. MemoryMapperEngine & spectra_probe.sweep_eeprom RE: fast-fail and Smart Connect fallback.
"""

import os
import sys
import unittest
from unittest.mock import patch

import jura_protocol as jp
import memory_mapper
import serial_io
import spectra_probe
import stats_collector as sc
from drivers.jura.driver import JuraDriver


class FakeSmartConnectWireTransport(serial_io.JuraSerialConnection):
    """Simulates a physical Smart Connect port with optional optical TX echo and TY: behavior."""

    def __init__(self, ty_reply=None, rt_zero=False, echo_tx=True, wire_4to1_ascii=False):
        self.port_name = "/dev/ttyUSB0"
        self.raw_port_label = "/dev/ttyUSB0"
        self.baudrate = 9600
        self.timeout = 0.2
        self._applied_timeout = 0.2
        self.is_demo = False
        self.mock_machine = jp.MockJuraMachine(model_ef="EF536M V02.01", model_name="S8")
        self.fd = None
        self.py_serial = None
        self.is_open = True
        self.wire_mode = None
        self._is_smart_connect = False
        self.vendor = "jura"
        self.demo_vendor = "hardware"
        self._rx_queue = bytearray()
        self._ty_reply = ty_reply
        self._rt_zero = rt_zero
        self._echo_tx = echo_tx
        self._wire_4to1_ascii = wire_4to1_ascii
        self.ascii_cmds = []

    def drain_rx(self):
        self._rx_queue.clear()

    def write(self, data: bytes) -> int:
        # Optical loopback echo prepended before machine reply
        if self._echo_tx:
            self._rx_queue.extend(data)

        # Check plain ASCII commands (when not wire-encoded)
        try:
            text = data.decode("ascii")
        except UnicodeDecodeError:
            text = ""
        if text.endswith("\r\n") and not self._wire_4to1_ascii:
            cmd = text.strip()
            self.ascii_cmds.append(cmd)
            if cmd == "TY:" and self._ty_reply is not None:
                self._rx_queue.extend((self._ty_reply + "\r\n").encode("ascii"))
            elif self._rt_zero and cmd.startswith("RT:"):
                self._rx_queue.extend(("rt:" + ("0000" * 16) + "\r\n").encode("ascii"))
            elif self._rt_zero and cmd.startswith("RE:"):
                self._rx_queue.extend(b"re:0000\r\n")
            return len(data)

        # Check 4:1 wire-encoded payload
        aligned = (len(data) // 4) * 4
        if aligned >= 4:
            decoded, _ = jp.decode_wire(data[:aligned])
            if self._wire_4to1_ascii and not decoded.startswith(b"&"):
                cmd = decoded.decode("ascii", errors="ignore").strip()
                self.ascii_cmds.append(f"4to1:{cmd}")
                if cmd == "TY:":
                    self._rx_queue.extend(jp.encode_wire(b"ty:EF533M V02.09\r\n"))
                elif cmd == "HZ:":
                    self._rx_queue.extend(jp.encode_wire(b"hz:010101100000,027E,00E2,0000,03B6,0802,3,000000,0000,00\r\n"))
                return len(data)

            if decoded.startswith(b"&"):
                reply = self.mock_machine.process_input(data)
                if reply:
                    self._rx_queue.extend(reply)
        return len(data)

    def read(self, max_bytes: int = 2048, timeout_sec=None) -> bytes:
        if not self._rx_queue:
            return b""
        chunk = bytes(self._rx_queue[:max_bytes])
        del self._rx_queue[:max_bytes]
        return chunk


class TestSmartConnectAndWireFixes(unittest.TestCase):
    def setUp(self):
        # Virtual clock for mock serial transports: each serial_io.time.time() poll
        # advances 50ms (matching read(timeout_sec=0.05)), and sleeps are instant,
        # so real timeout/retry loops execute identically without wall-clock spinning.
        self._vclock = [1000.0]

        def _fake_time():
            self._vclock[0] += 0.05
            return self._vclock[0]

        def _fake_sleep(dt=0.0):
            self._vclock[0] += max(0.0, float(dt))

        self._p_time = patch("serial_io.time.time", side_effect=_fake_time)
        self._p_sleep = patch("serial_io.time.sleep", side_effect=_fake_sleep)
        self._p_time.start()
        self._p_sleep.start()

    def tearDown(self):
        self._p_sleep.stop()
        self._p_time.stop()

    def test_smart_connect_live_sensors_poll1_and_poll2(self):
        """Poll #1 and Poll #2+ must never raise NameError or flip back to ASCII via _cached_ef=''."""
        conn = serial_io.JuraSerialConnection("DEMO / SIMULATION (Jura S8 Smart Connect)")
        try:
            with patch("time.sleep", return_value=None):
                res1 = sc.query_live_sensors(conn.port_name, conn=conn, fast_poll=True)
                self.assertEqual(res1["protocol"], "Encrypted Smart Connect (@-Protocol)")
                self.assertNotIn("error", res1)
                self.assertTrue(len(res1["switches"]) >= 4)
                self.assertNotEqual(getattr(conn, "_cached_ef", None), "")

                # Poll #2+
                res2 = sc.query_live_sensors(conn.port_name, conn=conn, fast_poll=True)
                self.assertEqual(res2["protocol"], "Encrypted Smart Connect (@-Protocol)")
                self.assertNotIn("error", res2)

            # Also test hardware-like port where _cached_ef wasn't set yet and TY:/HZ: time out
            hw_conn = FakeSmartConnectWireTransport(ty_reply=None, echo_tx=True)
            with patch("time.sleep", return_value=None):
                # Shorten _query_raw_ascii / _query_wire_4to1_ascii timeouts for fast unit test
                orig_q = hw_conn.query_ascii
                hw_conn.query_ascii = lambda cmd, timeout=1.0: orig_q(cmd, timeout=0.05)
                p1 = sc.query_live_sensors("/dev/ttyUSB0", conn=hw_conn, fast_poll=True)
                self.assertEqual(p1["protocol"], "Encrypted Smart Connect (@-Protocol)")
                self.assertNotIn("error", p1)
                self.assertTrue(hw_conn._is_smart_connect)
                self.assertNotIn("_cached_ef", hw_conn.__dict__)

                hw_conn.ascii_cmds.clear()
                p2 = sc.query_live_sensors("/dev/ttyUSB0", conn=hw_conn, fast_poll=True)
                self.assertEqual(p2["protocol"], "Encrypted Smart Connect (@-Protocol)")
                self.assertNotIn("error", p2)
                self.assertEqual(hw_conn.ascii_cmds, [])
        finally:
            conn.close()

    def test_optical_loopback_echo_stripping_in_query_encrypted(self):
        """query_encrypted() must strip TX optical loopback echo and return decrypted reply."""
        conn = FakeSmartConnectWireTransport(echo_tx=True)
        with patch("time.sleep", return_value=None):
            t0 = conn.query_encrypted("@T0\r\n", key=0x20, timeout=0.4)
            self.assertIsNotNone(t0)
            self.assertIn("@t0", t0.lower())

            conn.query_encrypted("@T1\r\n", key=0x21, timeout=0.4)
            t3 = conn.query_encrypted("@t2:818000\r\n", key=0x22, timeout=0.4)
            self.assertIsNotNone(t3)
            self.assertIn("@T3:", t3)
            conn.query_encrypted("@t3\r\n", key=0x23, timeout=0.4)

            tr0 = conn.query_encrypted("@TR:32,00\r\n", key=0x30, timeout=0.4)
            self.assertIsNotNone(tr0)
            parsed = jp.parse_tr32(tr0)
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed[1][0], 8420)

            # Test JuraDriver.probe() does not falsely match TX echo when machine is silent
            silent_echo_conn = FakeSmartConnectWireTransport(echo_tx=True)
            silent_echo_conn.mock_machine.process_input = lambda _b: b""
            orig_qa = silent_echo_conn.query_ascii
            silent_echo_conn.query_ascii = lambda cmd, timeout=1.0: orig_qa(cmd, timeout=0.02)
            self.assertIsNone(JuraDriver().probe(silent_echo_conn))

    def test_4to1_wire_carrier_auto_detection_in_query_ascii(self):
        """query_ascii() falls back to 4:1 wire carrier on raw timeout and locks wire_mode."""
        conn = FakeSmartConnectWireTransport(wire_4to1_ascii=True, echo_tx=True)
        with patch("time.sleep", return_value=None):
            # Override raw ASCII helper timeout so test runs instantaneously
            orig_raw = conn._query_raw_ascii
            conn._query_raw_ascii = lambda cmd, timeout=1.0: orig_raw(cmd, timeout=0.02)
            ty = conn.query_ascii("TY:", timeout=0.3)
            self.assertEqual(ty, "ty:EF533M V02.09")
            self.assertEqual(conn.wire_mode, "wire_4to1_ascii")

            hz = conn.query_ascii("HZ:", timeout=0.3)
            self.assertIsNotNone(hz)
            self.assertTrue(hz.startswith("hz:"))
            self.assertIn("4to1:HZ:", conn.ascii_cmds)

    def test_mode_a_to_mode_b_fallback_on_rt_timeout_and_all_zero_rt(self):
        """Mode A falls through to Mode B when TY: answers but RT: times out or returns all 0000s."""
        for rt_zero in (False, True):
            conn = FakeSmartConnectWireTransport(ty_reply="ty:EF536M V02.01", rt_zero=rt_zero, echo_tx=True)
            orig_qa = conn.query_ascii
            conn.query_ascii = lambda cmd, timeout=1.0: orig_qa(cmd, timeout=0.02)

            sess = sc.JuraStatsSession("/dev/ttyUSB0")
            sess.conn = conn
            with patch("time.sleep", return_value=None):
                ok = sess.run_interrogation()

            self.assertTrue(ok)
            self.assertIn("Smart Connect", sess.protocol_mode)
            self.assertGreater(len(sess.last_eeprom), 0)
            self.assertTrue(any(v > 0 for v in sess.last_eeprom.values()))
            self.assertGreater(sess.total_preparations, 0)
            self.assertGreater(sess.total_cups, 0)
            # Fast-fail should avoid 19 individual RE: queries on RT timeout
            if not rt_zero:
                re_cmds = [c for c in conn.ascii_cmds if c.startswith("RE:")]
                self.assertLessEqual(len(re_cmds), 1)

    def test_memory_mapper_and_probe_fast_fail_and_smart_connect_sweep(self):
        """MemoryMapperEngine and spectra_probe.sweep_eeprom avoid 16x RE: cascades and fall back to @TR:32."""
        conn = FakeSmartConnectWireTransport(ty_reply=None, echo_tx=True)
        orig_qa = conn.query_ascii
        conn.query_ascii = lambda cmd, timeout=1.0: orig_qa(cmd, timeout=0.02)

        with patch("time.sleep", return_value=None):
            engine = memory_mapper.MemoryMapperEngine(conn)
            conn.ascii_cmds.clear()
            eeprom = engine.sweep_eeprom()

        re_cmds = [c for c in conn.ascii_cmds if c.startswith("RE:")]
        # Only 1 RE: probe per failed block across first 2 blocks before aborting
        self.assertLessEqual(len(re_cmds), 2)
        self.assertGreater(eeprom.get(0x0000, 0), 0)

        # Also verify spectra_probe.sweep_eeprom
        conn2 = FakeSmartConnectWireTransport(ty_reply=None, echo_tx=True)
        orig_qa2 = conn2.query_ascii
        conn2.query_ascii = lambda cmd, timeout=1.0: orig_qa2(cmd, timeout=0.02)
        with patch("time.sleep", return_value=None):
            probe_map = spectra_probe.sweep_eeprom(conn2, max_words=512)
        re_cmds2 = [c for c in conn2.ascii_cmds if c.startswith("RE:")]
        self.assertLessEqual(len(re_cmds2), 2)
        self.assertGreater(probe_map.get(0x0000, 0), 0)

    def test_web_api_command_routes_smart_connect_at_commands(self):
        """/api/command must allow safe '@' prefixes and route them through query_encrypted()."""
        import json
        import urllib.request
        import spectra_app
        import web_server

        prev_tok = web_server._state._session_api_token
        httpd, port, url = spectra_app.start_inprocess_server()
        try:
            tok = web_server._state._session_api_token
            demo_port = "DEMO / SIMULATION (Jura S8 Smart Connect)"

            def post_cmd(cmd_str: str):
                body = json.dumps({"port": demo_port, "cmd": cmd_str}).encode("utf-8")
                req = urllib.request.Request(
                    f"{url}/api/command",
                    data=body,
                    headers={"Content-Type": "application/json", "X-Spectra-Token": tok},
                )
                with urllib.request.urlopen(req, timeout=3.0) as resp:
                    return json.loads(resp.read().decode("utf-8"))

            r_t0 = post_cmd("@T0")
            self.assertTrue(r_t0.get("success"))
            self.assertIn("@t0", r_t0.get("response", "").lower())

            r_tf = post_cmd("@TF:")
            self.assertTrue(r_tf.get("success"))
            self.assertIn("@tf:", r_tf.get("response", "").lower())

            # Unsafe write command @tw: must still be refused
            r_tw = post_cmd("@tw:0000")
            self.assertFalse(r_tw.get("success"))
            self.assertIn("Refusing command", r_tw.get("error", ""))
        finally:
            web_server.cleanup_resources()
            spectra_app.shutdown_spectra_cleanly(httpd)
            web_server._state._session_api_token = prev_tok

    def test_official_usb_service_interface_raw_frame_autodetection(self):
        """Official Jura USB Service Interface box accepts raw '&'-frames without double 4:1 encoding."""
        class RawFrameBridgeTransport(serial_io.JuraSerialConnection):
            def __init__(self):
                self.port_name = "/dev/ttyUSB0"
                self.raw_port_label = "/dev/ttyUSB0"
                self.baudrate = 9600
                self.timeout = 0.2
                self._applied_timeout = 0.2
                self.is_demo = False
                self.mock_machine = jp.MockJuraMachine(model_ef="EF536M V02.01", model_name="S8")
                self.fd = None
                self.py_serial = None
                self.is_open = True
                self.wire_mode = None
                self.encrypted_wire_mode = None
                self._is_smart_connect = False
                self.vendor = "jura"
                self.demo_vendor = "hardware"
                self._rx_queue = bytearray()
                self.written_frames = []

            def drain_rx(self):
                self._rx_queue.clear()

            def write(self, data: bytes, inter_byte_delay: float = 0.0) -> int:
                self.written_frames.append(data)
                # Only respond to raw '&'-frames (not 4:1 encoded carrier bytes starting with 0xDB/0xDF/etc.)
                if data.startswith(b"&") and data.endswith(b"\r\n"):
                    # Echo raw frame first, then feed into MockJuraMachine by encoding to wire and unwrapping
                    self._rx_queue.extend(data)
                    reply_wire = self.mock_machine.process_input(jp.encode_wire(data))
                    if reply_wire:
                        reply_raw, _ = jp.decode_wire(reply_wire)
                        self._rx_queue.extend(reply_raw)
                return len(data)

            def read(self, max_bytes: int = 2048, timeout_sec=None) -> bytes:
                if not self._rx_queue:
                    return b""
                chunk = bytes(self._rx_queue[:max_bytes])
                del self._rx_queue[:max_bytes]
                return chunk

        conn = RawFrameBridgeTransport()
        # Shorten 4:1 fallback timeout so auto-negotiation is fast in unit tests
        orig_w41 = conn._query_encrypted_wire_4to1
        conn._query_encrypted_wire_4to1 = lambda cmd_str, key=0x20, timeout=1.2: orig_w41(cmd_str, key=key, timeout=0.02)

        with patch("time.sleep", return_value=None):
            t0 = conn.query_encrypted("@T0\r\n", key=0x20, timeout=0.4)
            self.assertIsNotNone(t0)
            self.assertIn("@t0", t0.lower())
            self.assertEqual(conn.encrypted_wire_mode, "raw_frame")
            self.assertTrue(conn._is_smart_connect)

            # Subsequent commands go straight to raw_frame without probing wire_4to1_frame
            conn.written_frames.clear()
            conn.query_encrypted("@T1\r\n", key=0x21, timeout=0.4)
            t3 = conn.query_encrypted("@t2:818000\r\n", key=0x22, timeout=0.4)
            self.assertIn("@T3:", t3)
            self.assertTrue(all(f.startswith(b"&") for f in conn.written_frames))

    def test_sweep_block_smart_connect_4_banks_and_dead_bus_abort(self):
        """sweep_block() reads 4 banks (16 words) on Smart Connect and aborts after 2 failed blocks on dead bus."""
        conn = FakeSmartConnectWireTransport(ty_reply=None, echo_tx=True)
        orig_qa = conn.query_ascii
        conn.query_ascii = lambda cmd, timeout=1.0: orig_qa(cmd, timeout=0.02)

        with patch("time.sleep", return_value=None):
            engine = memory_mapper.MemoryMapperEngine(conn)
            res0 = engine.sweep_block(0)
            self.assertIsInstance(res0, dict)
            self.assertFalse(res0.get("abort_sweep"))
            self.assertEqual(len(res0["registers"]), 16)
            # 4 banks * 4 words = 16 words populated in block 0 (addrs 0..15)
            # Mock counters: 0->8420, 1->14, 2->320, 3->6810, 4->215, 5->84, 6->62, 7->490, 8->55, 10->22, 13->130
            self.assertEqual(engine.current_eeprom[0], 8420)
            self.assertEqual(engine.current_eeprom[4], 215)
            self.assertEqual(engine.current_eeprom[8], 55)
            self.assertEqual(engine.current_eeprom[13], 130)

        # Dead bus: silent on both ASCII and Smart Connect
        dead_conn = FakeSmartConnectWireTransport(ty_reply=None, echo_tx=True)
        dead_conn.mock_machine.process_input = lambda _b: b""
        orig_qa_dead = dead_conn.query_ascii
        dead_conn.query_ascii = lambda cmd, timeout=1.0: orig_qa_dead(cmd, timeout=0.02)
        orig_qe_dead = dead_conn.query_encrypted
        dead_conn.query_encrypted = lambda cmd, key=0x20, timeout=1.2: orig_qe_dead(cmd, key=key, timeout=0.02)

        with patch("time.sleep", return_value=None):
            dead_engine = memory_mapper.MemoryMapperEngine(dead_conn)
            r0 = dead_engine.sweep_block(0)
            self.assertFalse(r0.get("abort_sweep"))
            r1 = dead_engine.sweep_block(1)
            self.assertTrue(r1.get("abort_sweep"))
            self.assertIn("abort_reason", r1)

    def test_query_live_sensors_hz_none_after_ty_no_unbound_local_error(self):
        """query_live_sensors() must not raise UnboundLocalError on 'parts' when TY: succeeds and HZ: returns None."""
        conn = FakeSmartConnectWireTransport(ty_reply="ty:EF518M V02.20", echo_tx=False)
        orig_qa = conn.query_ascii

        def mock_qa(cmd, timeout=1.0):
            if cmd == "TY:":
                return "ty:EF518M V02.20"
            return None

        conn.query_ascii = mock_qa
        with patch("time.sleep", return_value=None):
            res = sc.query_live_sensors("/dev/ttyUSB0", conn=conn, fast_poll=True)
        self.assertNotIn("error", res)
        self.assertEqual(res.get("raw_status"), "N/A")
        self.assertTrue(len(res.get("switches", [])) > 0)

    def test_run_interrogation_uppercase_rt_corrupt_hex_and_bank4_stride(self):
        """run_interrogation handles uppercase RT: with corrupt hex cleanly and uses bank * 4 stride in Mode B."""
        # 1. Uppercase RT: + corrupt hex falls through cleanly without crashing
        conn = FakeSmartConnectWireTransport(ty_reply="ty:EF536M V02.01", echo_tx=True)
        orig_qa = conn.query_ascii

        def custom_qa(cmd, timeout=1.0):
            if cmd == "TY:":
                return "ty:EF536M V02.01"
            if cmd.startswith("RT:"):
                return "RT:" + ("ZZZZ" * 16)
            return orig_qa(cmd, timeout=0.02)

        conn.query_ascii = custom_qa
        sess = sc.JuraStatsSession("/dev/ttyUSB0")
        sess.conn = conn
        with patch("time.sleep", return_value=None):
            ok = sess.run_interrogation()
        self.assertTrue(ok)
        # Mode B bank * 4 stride: bank 0 -> addr 0..3, bank 1 -> addr 4..7, bank 2 -> addr 8..11, bank 3 -> addr 12..15
        self.assertEqual(sess.last_eeprom.get(0), 8420)
        self.assertEqual(sess.last_eeprom.get(4), 215)
        self.assertEqual(sess.last_eeprom.get(8), 55)
        self.assertEqual(sess.last_eeprom.get(13), 130)

    def test_profiles_db_find_profile_preserves_base_fields_with_model_spec(self):
        """find_profile() resolves base profiles_data.json first and preserves fields when docs/models spec exists."""
        import profiles_db
        profiles_db.invalidate_model_specs_cache()
        prof = profiles_db.find_profile("EF518M V02.20")
        # Spec fields from docs/models/EF518M_*.json are merged on top
        self.assertIn("custom_registers", prof)
        # Base fields from profiles_data.json (e.g. alerts / maintenance_counters) are preserved
        self.assertIn("alerts", prof)
        self.assertTrue(len(prof["alerts"]) > 0)
        # Returned dict is a deep copy; mutating it must not pollute cached profile
        prof["alerts"].append({"bit": 999, "blocking": False, "name": "polluted"})
        prof2 = profiles_db.find_profile("EF518M V02.20")
        self.assertFalse(any(a.get("bit") == 999 for a in prof2["alerts"]))

    def test_0x5b_carrier_mask_4byte_chunk_pacing_and_4to1_first_probe(self):
        """4:1 wire encoding uses 0x5B carrier (bit 7 = 0), paces per 4-byte group, and probes 4:1 before raw ASCII."""
        payload = b"TY:\r\n"
        with patch.object(jp, "HAS_RUST_CORE", False):
            wire_py = jp.encode_wire(payload)
        self.assertEqual(len(wire_py), len(payload) * 4)
        for b in wire_py:
            self.assertEqual(b & ~((1 << 2) | (1 << 5)), 0x5B)
            self.assertEqual(b & 0x80, 0)

        # Verify 4-byte chunk pacing writes 4-byte character groups with 8ms sleep between groups
        chunks_written = []
        sleeps = []

        class FakePySerial:
            timeout = 0.2
            def write(self, data):
                chunks_written.append(bytes(data))
                return len(data)
            def flush(self):
                pass

        conn = serial_io.JuraSerialConnection("DEMO / SIMULATION (Jura S8)")
        conn.is_demo = False
        conn.is_open = True
        conn.fd = None
        conn.py_serial = FakePySerial()

        with patch("time.sleep", side_effect=lambda s: sleeps.append(s)):
            written = conn._write_paced(wire_py, inter_byte_delay=0.008)
        self.assertEqual(written, len(wire_py))
        self.assertEqual(len(chunks_written), len(payload))
        self.assertTrue(all(len(c) == 4 for c in chunks_written))
        self.assertEqual(len(sleeps), len(payload) - 1)

        # Verify _query_hardware_ascii tries 4:1 wire BEFORE raw ASCII for Jura (no raw ASCII desync on direct TTL)
        probe_order = []
        conn2 = FakeSmartConnectWireTransport(wire_4to1_ascii=True, echo_tx=True)
        orig_raw = conn2._query_raw_ascii
        orig_wire = conn2._query_wire_4to1_ascii

        def track_raw(cmd, timeout=1.0):
            probe_order.append("raw")
            return orig_raw(cmd, timeout=0.02)

        def track_wire(cmd, timeout=0.8, carrier=None):
            probe_order.append("wire_4to1")
            return orig_wire(cmd, timeout=timeout, carrier=carrier)

        conn2._query_raw_ascii = track_raw
        conn2._query_wire_4to1_ascii = track_wire
        with patch("time.sleep", return_value=None):
            ty = conn2.query_ascii("TY:", timeout=0.3)
        self.assertEqual(ty, "ty:EF533M V02.09")
        self.assertEqual(probe_order, ["wire_4to1"])
        self.assertEqual(conn2.wire_mode, "wire_4to1_ascii")

    def test_strict_readonly_grammar_and_low_level_tx_guards(self):
        """Anchored grammar rejects &/argument smuggling & unverified $: opcodes; low-level _query_* enforce guard."""
        valid_cmds = (
            "TY:", "IC:", "HZ:", "CS:", "AS:", "TL:",
            "TY$:", "TL$:", "CS$:", "IC$:", "HZ$:", "AS$:", "ST$:",
            "TP$:", "TP$:1", "TP$:4", "T1$:", "T2$:", "T3$:",
            "RT:", "RT:70", "RT:0180", "RT$:", "RT$:00", "RT$:0180",
            "RE:7E", "RE:0028", "RE$:00", "RE$:0010",
            "@T0", "@T1", "@T3", "@TF:", "@TM:",
            "@t2:818000", "@TR:32", "@TR:32,00", "@TR:32,00,01", "@TG:43", "@TG:C0",
        )
        for cmd in valid_cmds:
            self.assertTrue(len(serial_io.validate_readonly_command(cmd)) > 0, msg=f"Should accept {cmd!r}")

        invalid_cmds = (
            "@TR:00&@tw:00,0000",
            "@T0&@tw:00,0000",
            "TY:;WE:0000,0000",
            "TY:WE:0000,0000",
            "RT:0000,WE:0000,0000",
            "@T0WE:0000,0000",
            "TX$:01",
            "TZ$:",
            "EX$:",
            "DS$:",
            "GS$:",
            "SS$:",
            "RR$:",
            "TS$:4,01",
            "RE:",
            "RE:123",
            "RT:123",
            "TP$:5",
            "@TR:32,00,01,02",
            "@TG:43001",
        )
        for bad in invalid_cmds:
            with self.assertRaises(PermissionError, msg=f"Should reject {bad!r}"):
                serial_io.validate_readonly_command(bad)

        conn = serial_io.JuraSerialConnection("DEMO / SIMULATION (Jura S8)")
        try:
            conn.is_demo = False
            conn.is_open = True
            conn.write = lambda data, inter_byte_delay=0.0, group_size=1: len(data)
            conn.read = lambda max_bytes=256, timeout_sec=0.05: b""
            conn.drain_rx = lambda: None
            for fn in (
                lambda: conn._query_raw_ascii("WE:0000,0000", timeout=0.02),
                lambda: conn._query_wire_4to1_ascii("WE:0000,0000", timeout=0.02),
                lambda: conn._query_hardware_ascii("WE:0000,0000", timeout=0.02),
                lambda: conn._query_encrypted_raw_frame("@tw:00,0000", timeout=0.02),
                lambda: conn._query_encrypted_wire_4to1("@tw:00,0000", timeout=0.02),
            ):
                with self.assertRaises(PermissionError):
                    fn()
        finally:
            conn.is_demo = True
            conn.close()

    def test_decode_encrypted_frame_rejects_truncated_escape_and_degenerate_frames(self):
        """decode_encrypted_frame returns None for b'&\\x1B\\r\\n' and truncated trailing 0x1B."""
        self.assertIsNone(jp.decode_encrypted_frame(b"&\x1B\r\n"))
        self.assertIsNone(jp.decode_encrypted_frame(b"& \x1B\r\n"))
        self.assertIsNone(jp.decode_encrypted_frame(b"&\x20\r\n"))  # key only, 0 payload bytes

    def test_encrypted_wire_4to1_carrier_fallback_and_phase_resync(self):
        """_query_encrypted_wire_4to1 falls back 0x5B->0xDB and resyncs 1..3 leading glitch bytes."""
        # Part A: 0x5B ignored, 0xDB accepted
        conn = FakeSmartConnectWireTransport(echo_tx=True)
        conn.wire_carrier = None
        orig_mock_proc = conn.mock_machine.process_input

        def db_only_write(data: bytes, inter_byte_delay: float = 0.0, group_size: int = 1) -> int:
            if data and (data[0] & 0x80) == 0:
                return len(data)  # silently ignore 0x5B carrier
            if conn._echo_tx:
                conn._rx_queue.extend(data)
            reply = orig_mock_proc(data)
            if reply:
                conn._rx_queue.extend(reply)
            return len(data)

        conn.write = db_only_write
        with patch("time.sleep", return_value=None):
            res = conn._query_encrypted_wire_4to1("@T0\r\n", key=0x20, timeout=0.15)
        self.assertIsNotNone(res)
        self.assertIn("@t0", res.lower())
        self.assertEqual(conn.wire_carrier, jp.WIRE_CARRIER_DB)

        # Part B: 1..3 leading UART glitch bytes before valid 4:1 reply (echo_tx=False)
        for glitch_len in (1, 2, 3):
            conn_g = serial_io.JuraSerialConnection("DEMO / SIMULATION (Jura S8)")
            conn_g.is_demo = False
            conn_g.is_open = True
            conn_g.wire_carrier = jp.WIRE_CARRIER_5B
            reply_wire = jp.encode_wire(jp.build_encrypted_frame("@t0\r\n", 0x30), jp.WIRE_CARRIER_5B)
            rx_stream = bytearray(b"\xFF" * glitch_len) + reply_wire
            conn_g.drain_rx = lambda: None
            conn_g.write = lambda data, inter_byte_delay=0.0, group_size=1: len(data)
            conn_g.read = lambda max_bytes=512, timeout_sec=0.05, buf=rx_stream: (
                bytes(buf[:max_bytes]), buf.__delitem__(slice(0, max_bytes))
            )[0]
            with patch("time.sleep", return_value=None):
                pt = conn_g._query_encrypted_wire_4to1("@T0\r\n", key=0x20, timeout=0.15)
            self.assertIsNotNone(pt, msg=f"Failed phase resync for glitch_len={glitch_len}")
            self.assertIn("@t0", pt.lower())

    def test_live_sensors_sets_wire_mode_and_probe_progress_word_count(self):
        """live_sensors fallback sets wire_mode='smart_connect' and spectra_probe reports page*4."""
        conn = FakeSmartConnectWireTransport(ty_reply=None, echo_tx=True)
        orig_qa = conn.query_ascii
        conn.query_ascii = lambda cmd, timeout=1.0: orig_qa(cmd, timeout=0.02)
        with patch("time.sleep", return_value=None):
            sc.query_live_sensors("/dev/ttyUSB0", conn=conn, fast_poll=True)
        self.assertEqual(conn.wire_mode, "smart_connect")

        conn2 = FakeSmartConnectWireTransport(ty_reply=None, echo_tx=True)
        prog_events = []
        with patch("time.sleep", return_value=None):
            spectra_probe._smart_connect_probe_sweep(conn2, on_progress=lambda pct, wc: prog_events.append((pct, wc)))
        self.assertIn((0, 0), prog_events)
        self.assertIn((int((1 / 32) * 100), 4), prog_events)

    def test_publish_release_excludes_restore_eeprom(self):
        """publish_release.sh must exclude contrib/restore_eeprom.py from public releases."""
        repo_root = os.path.dirname(os.path.dirname(__file__))
        pub_path = os.path.join(repo_root, "publish_release.sh")
        if not os.path.isfile(pub_path):
            # In sanitized public distributions both publish_release.sh and contrib/restore_eeprom.py are stripped.
            restore_path = os.path.join(repo_root, "contrib", "restore_eeprom.py")
            self.assertFalse(os.path.exists(restore_path), "contrib/restore_eeprom.py must not exist in public releases")
            return
        with open(pub_path, "r", encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn('"contrib/restore_eeprom.py"', text)
        self.assertIn("contrib/restore_eeprom", text.split("Security Verification", 1)[1])

    def test_smart_connect_reply_validation_and_parsers(self):
        """Reject unsolicited @T2:/@t0 frames, parse @T3 article prefix, and decode @TG:C0 wear% (0xFF -> None)."""
        # Prefix-strict matching rejects unsolicited @T2: challenge or @t0 disconnect
        self.assertFalse(jp.is_valid_smart_connect_reply("@TR:32,03", "@T2:01C041B628"))
        self.assertFalse(jp.is_valid_smart_connect_reply("@TR:32,03", "@t0"))
        self.assertFalse(jp.is_valid_smart_connect_reply("@TR:32,03", "@tr:32,00,0001000200030004"))
        self.assertTrue(jp.is_valid_smart_connect_reply("@TR:32,03", "@tr:32,03,FFFF004EFFFFFFFF"))
        self.assertFalse(jp.is_valid_smart_connect_reply("@TG:43", "@T2:01C041B628"))
        self.assertTrue(jp.is_valid_smart_connect_reply("@TG:43", "@tg:43000D000100040000112E0000"))
        self.assertFalse(jp.is_valid_smart_connect_reply("@TG:C0", "@t0"))
        self.assertTrue(jp.is_valid_smart_connect_reply("@TG:C0", "@tg:C032FF64"))
        self.assertFalse(jp.is_valid_smart_connect_reply("@t2:818000", "@T2:01C041B628"))
        self.assertTrue(jp.is_valid_smart_connect_reply("@t2:818000", "@T3:3CB8EF1105M V01.02"))
        self.assertTrue(jp.is_valid_smart_connect_reply("@t3", "@TF:0024000040000000"))

        # @T3 article number + EF extraction
        self.assertEqual(jp.parse_t3_identity("@T3:3CB8EF1105M V01.02"), ("EF1105M V01.02", "15544"))
        self.assertEqual(jp.parse_t3_identity("@T3:EF536M V02.01"), ("EF536M V02.01", None))

        # @TG:C0 uses identical wear% semantics to BLE mode 0x0008 (0..100 wear%, 0xFF -> None/N/A)
        self.assertEqual(jp.parse_tgc0("@tg:C032FF64"), [50, None, 100])
        self.assertEqual(jp.parse_tgc0("@tg:C00A5AFF"), [10, 90, None])

    def test_smart_connect_canonical_tg43_slots_and_bank12_to_15(self):
        """Coffee-only profiles (e.g. X4/EF1105) map CoffeeRinse to @TG:43 word 4 and read product codes 48..63."""
        import profiles_db
        sess = sc.JuraStatsSession("DEMO / SIMULATION (Jura S8)")
        sess.is_legacy_cleartext = False
        sess.profile = profiles_db.find_profile("EF1105M V01.02")
        sess.ef_code = "EF1105M V01.02"
        sess.raw_model_str = "EF1105M V01.02"
        sess.model_family = sess.profile.get("model_family", "X4")
        sess.maint_counts = [10, 2, 3, 0, 1234, 0]
        sess.maint_pcts = [50, 0, 100]
        sess.counters = {0: 500, 2: 100, 48: 50, 49: 25, 54: 100}
        summary = sess.get_structured_summary()
        maint_by_label = {m["label"]: m for m in summary["maintenance"]}
        self.assertEqual(maint_by_label["Cleaning"]["count"], 10)
        self.assertEqual(maint_by_label["Cleaning"]["percentage"], 50)
        self.assertEqual(maint_by_label["FilterChange"]["count"], 2)
        self.assertEqual(maint_by_label["FilterChange"]["percentage"], 0)
        self.assertEqual(maint_by_label["Decalc"]["count"], 3)
        self.assertEqual(maint_by_label["Decalc"]["percentage"], 100)
        self.assertEqual(maint_by_label["CoffeeRinse"]["count"], 1234)
        self.assertIsNone(maint_by_label["CoffeeRinse"]["percentage"])
        bev_by_code = {b["code"]: b for b in summary["beverages"]}
        self.assertEqual(bev_by_code[48]["count"], 50)
        self.assertEqual(bev_by_code[49]["count"], 25)
        self.assertTrue(bev_by_code[49]["is_double"])
        self.assertEqual(bev_by_code[54]["count"], 100)
        self.assertTrue(bev_by_code[54]["is_double"])


if __name__ == "__main__":
    unittest.main()
