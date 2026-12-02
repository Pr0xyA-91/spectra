#!/usr/bin/env python3
"""
Regression tests for Jura GIGA 6 (EF566M V01.14) support:
- 0x5B 4:1 wire carrier (EF566M silently drops 0xDB carrier frames)
- Probe order: 4:1 wire before raw ASCII, carrier auto-negotiation
- Per-character (4-byte group) pacing
- 12-column dual-thermoblock HZ: layout
"""

import unittest
from unittest import mock

import jura_protocol as jp
import serial_io
import stats_collector as sc
from spectra_stats import live_sensors
from spectra_stats.live_sensors import hz_column_map

# Verified on a GIGA 6 (EF566M V01.14): "TY:\r\n" encoded with carrier 0x5B.
EF566M_TY_WIRE = bytes.fromhex(
    "5b5f5f5f5f7b5f5f7b7b7f5b5f7f5b5b7b7b5b5b"
)
EF566M_HZ = "hz:00101010000100,028A,00EE,0000,0000,00C5,00C7,3,7,0000,100100,12"
CLASSIC_HZ = "hz:010001100000,0287,00E3,0078,03DE,0802,3,000100,0000,00"


class TestWireCarrier(unittest.TestCase):

    def test_5b_carrier_matches_hardware_capture(self):
        self.assertEqual(jp.encode_wire(b"TY:\r\n", jp.WIRE_CARRIER_5B), EF566M_TY_WIRE)

    def test_default_carrier_is_0x5b(self):
        enc = jp.encode_wire(b"TY:\r\n")
        self.assertTrue(all(b & ~0x24 == 0x5B for b in enc))
        self.assertEqual(enc, EF566M_TY_WIRE)

    def test_decode_is_carrier_independent(self):
        for carrier in (jp.WIRE_CARRIER_DB, jp.WIRE_CARRIER_5B):
            dec, rem = jp.decode_wire(jp.encode_wire(b"ty:EF566M V01.14\r\n", carrier))
            self.assertEqual(dec, b"ty:EF566M V01.14\r\n")
            self.assertEqual(rem, b"")

    def test_stale_native_encoder_is_not_used_for_5b(self):
        """An old spectra_py build only knows 0xDB; it must not hijack 0x5B encoding."""
        stale = mock.Mock(spec=["encode_jura_wire_bytes"])
        stale.encode_jura_wire_bytes.return_value = b"\xdb" * 4
        with mock.patch.object(jp, "_rust_core", stale), mock.patch.object(jp, "HAS_RUST_CORE", True):
            self.assertEqual(jp.encode_wire(b"TY:\r\n", 0x5B), EF566M_TY_WIRE)
            stale.encode_jura_wire_bytes.assert_not_called()

    def test_normalize_carrier_clears_payload_bits(self):
        self.assertEqual(jp.normalize_wire_carrier(0xFF), 0xDB)
        self.assertEqual(jp.normalize_wire_carrier("0x5B"), 0x5B)
        self.assertEqual(jp.normalize_wire_carrier(None), 0x5B)


class FakeEf566mSerial:
    """pyserial stand-in behaving like the EF566M UART: answers only 4:1 frames whose
    carrier has bit 7 clear; raw ASCII and 0xDB frames get no reply."""

    def __init__(self):
        self.timeout = None
        self.writes = []
        self._rx_wire = bytearray()
        self._reply = bytearray()

    def write(self, data):
        self.writes.append(bytes(data))
        self._rx_wire.extend(data)
        aligned = (len(self._rx_wire) // 4) * 4
        decoded, _ = jp.decode_wire(bytes(self._rx_wire[:aligned]))
        if decoded.endswith(b"\r\n"):
            if all(b & 0x80 == 0 for b in self._rx_wire) and decoded == b"TY:\r\n":
                self._reply.extend(jp.encode_wire(b"ty:EF566M V01.14\r\n", 0x5B))
            self._rx_wire.clear()
        return len(data)

    def flush(self):
        pass

    def reset_input_buffer(self):
        # Like real hardware, a reply already "on the wire" is not lost by a drain
        # issued before the command; this fake only queues replies after writes.
        pass

    def read(self, n):
        chunk = bytes(self._reply[:n])
        del self._reply[:n]
        return chunk

    def close(self):
        pass


def _make_conn(fake):
    conn = serial_io.JuraSerialConnection.__new__(serial_io.JuraSerialConnection)
    conn.port_name = "COM3"
    conn.raw_port_label = "COM3"
    conn.timeout = 1.5
    conn._applied_timeout = None
    conn.is_demo = False
    conn.mock_machine = None
    conn.fd = None
    conn.py_serial = fake
    conn.is_open = True
    conn.wire_mode = None
    conn.encrypted_wire_mode = None
    conn.wire_carrier = None
    conn._is_smart_connect = False
    conn.vendor = "jura"
    conn.demo_vendor = "hardware"
    return conn


class TestProbeNegotiation(unittest.TestCase):

    def setUp(self):
        # Keep the test fast: shrink sleeps and probe timeouts.
        patches = [
            mock.patch.object(serial_io, "WIRE_FIRST_PROBE_TIMEOUT", 0.3),
            mock.patch.object(serial_io, "WIRE_GROUP_DELAY", 0.0005),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_negotiates_5b_and_never_sends_raw_ascii_first(self):
        fake = FakeEf566mSerial()
        conn = _make_conn(fake)
        ans = conn.query_ascii("TY:", timeout=0.3)
        self.assertEqual(ans, "ty:EF566M V01.14")
        self.assertEqual(conn.wire_mode, "wire_4to1_ascii")
        self.assertEqual(conn.wire_carrier, 0x5B)
        # Unencoded "TY:\r\n" must never reach the UART before the wire probe succeeds.
        self.assertNotIn(b"TY:\r\n", b"".join(fake.writes))

    def test_writes_one_character_per_chunk(self):
        fake = FakeEf566mSerial()
        conn = _make_conn(fake)
        conn.query_ascii("TY:", timeout=0.3)
        self.assertTrue(fake.writes)
        self.assertTrue(all(len(w) == 4 for w in fake.writes), [len(w) for w in fake.writes])

    def test_pinned_carrier_skips_0xdb_attempt(self):
        fake = FakeEf566mSerial()
        conn = _make_conn(fake)
        conn.wire_carrier = 0x5B
        self.assertEqual(conn.query_ascii("TY:", timeout=0.3), "ty:EF566M V01.14")
        self.assertEqual(len(fake.writes), 5)  # T, Y, :, \r, \n - sent once

    def test_env_override(self):
        with mock.patch.dict("os.environ", {"SPECTRA_JURA_CARRIER": "0x5B"}):
            self.assertEqual(serial_io._wire_carrier_from_env(), 0x5B)
        with mock.patch.dict("os.environ", {"SPECTRA_JURA_CARRIER": "auto"}):
            self.assertIsNone(serial_io._wire_carrier_from_env())

    def test_raw_ascii_fallback_flushes_bridge_line_buffer_after_wire_probes(self):
        """Official Jura USB Service Interface buffers raw bytes until CRLF; without a
        CRLF flush after failed 4:1 probes, '<40 wire bytes>TY:\\r\\n' is rejected."""

        class FakeJuraUsbServiceInterface:
            def __init__(self):
                self.timeout = None
                self._line_buf = bytearray()
                self._reply = bytearray()

            def write(self, data):
                self._line_buf.extend(data)
                while b"\r\n" in self._line_buf:
                    idx = self._line_buf.find(b"\r\n")
                    line = bytes(self._line_buf[:idx])
                    del self._line_buf[:idx + 2]
                    if line == b"TY:":
                        self._reply.extend(b"ty:EF560M V01.00\r\n")
                return len(data)

            def flush(self):
                pass

            def reset_input_buffer(self):
                self._reply.clear()

            def read(self, n):
                chunk = bytes(self._reply[:n])
                del self._reply[:n]
                return chunk

            def close(self):
                pass

        fake = FakeJuraUsbServiceInterface()
        conn = _make_conn(fake)
        ans = conn.query_ascii("TY:", timeout=0.3)
        self.assertEqual(ans, "ty:EF560M V01.00")
        self.assertEqual(conn.wire_mode, "raw_ascii")


class TestHzLayout(unittest.TestCase):

    def test_classic_layout_unchanged(self):
        cols = hz_column_map(CLASSIC_HZ[3:].split(","))
        self.assertEqual((cols["heater"], cols["steam"], cols["switches"]), (4, 5, 7))

    def test_ef566m_layout_detected(self):
        parts = EF566M_HZ[3:].split(",")
        cols = hz_column_map(parts)
        self.assertEqual(parts[cols["heater"]], "00C5")
        self.assertEqual(parts[cols["steam"]], "00C7")
        self.assertEqual(parts[cols["rotary"]], "3")
        self.assertIsNone(cols["switches"])  # unverified semantics -> not interpreted

    def test_twelve_columns_with_classic_bitfield_stays_classic(self):
        parts = "010001100000,0287,00E3,0078,03DE,0802,3,000100,0000,00,0000,00".split(",")
        self.assertEqual(hz_column_map(parts)["heater"], 4)

    def test_live_sensors_reads_both_thermoblocks_on_giga6(self):
        conn = serial_io.JuraSerialConnection("DEMO / SIMULATION (Jura S8)")
        orig = conn.query_ascii

        def fake_query(cmd, timeout=1.0):
            if cmd.strip() == "HZ:":
                return EF566M_HZ
            return orig(cmd, timeout=timeout)

        conn.query_ascii = fake_query
        # Own port key + cleanup: live_sensors keeps per-port brew-unit / flowmeter samples
        # for motion detection, which would otherwise leak into other tests using "mock".
        port_key = "mock-ef566m-giga6"
        self.addCleanup(live_sensors._last_bu_samples.pop, port_key, None)
        self.addCleanup(live_sensors._last_flowmeter_samples.pop, port_key, None)
        res = sc.query_live_sensors(port_key, conn=conn)
        tel = res["telemetry"]
        self.assertEqual(tel["heater_coffee_c"], 19.7)
        self.assertEqual(tel["heater_steam_c"], 19.9)
        switches = {s["id"]: s for s in res["switches"]}
        # 100100 in the unverified bitfield must not raise a false "tray missing".
        self.assertTrue(switches["drip_tray"]["ok"])


if __name__ == "__main__":
    unittest.main()
