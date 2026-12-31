#!/usr/bin/env python3
"""
Unit and Integration Tests for SPECTRA Multi-Manufacturer Architecture
Validates Jura, Nivona, Lamanti-KL (Kalerm), and Lamanti-JN (Jetinno) drivers.
"""

import struct
import tempfile
import unittest
from typing import List

from drivers.base import (
    ApplianceCapabilities,
    ApplianceIdentification,
    BeverageCounter,
    MaintenanceMetric,
    ApplianceTelemetry
)
from drivers.jura.driver import JuraDriver
from drivers.nivona.driver import (
    NivonaDriver,
    NIVONA_MODEL_CATALOG,
    NIVONA_ERROR_CODES,
    build_nivona_telegram,
    verify_nivona_checksum,
    parse_nivona_program_version,
    parse_nivona_ef573_eeprom_block1,
)
from drivers.lamanti_kl.driver import (
    LamantiKLDriver,
    calculate_modbus_crc,
    verify_modbus_crc,
    KALERM_MODEL_CATALOG,
    KALERM_FAULT_CODES
)
from drivers.lamanti_jn.driver import (
    LamantiJNDriver,
    calculate_jetinno_crc,
    verify_jetinno_crc,
    JETINNO_MODEL_CATALOG,
    JETINNO_FAULT_CODES
)
from drivers import list_drivers, get_driver, detect_driver
from spectra_engine import SpectraSession, WRATSession
import serial_io


class MockSerialPort:
    """Mock serial connection simulating wire transactions for tests."""

    def __init__(self, vendor_profile: str = "jura"):
        self.vendor_profile = vendor_profile
        self.port_name = f"mock_{vendor_profile}"
        self.baudrate = 9600
        self.is_open = True
        self.is_demo = True
        self.tx_buffer = b""
        self.rx_buffer = b""

    def write(self, data: bytes) -> int:
        self.tx_buffer += data
        if self.vendor_profile == "jura":
            if b"TY:" in data:
                self.rx_buffer += b"ty:EF536M V02.01\r\n"
            elif b"HZ:" in data:
                self.rx_buffer += b"hz:010001000000,027E,00E2,0000,03AE,0546,4,000000,0000,00\r\n"
            elif b"RE:0030" in data:
                self.rx_buffer += b"re:4660\r\n"
        elif self.vendor_profile == "nivona":
            if b"TY:" in data:
                self.rx_buffer += b"ty:NICR 0698 V01.04\r\n"
            elif b"HZ:" in data:
                self.rx_buffer += b"hz:000000000000,0280,0000,0000,0000,0000,0,000000,0000,00\r\n"
            elif b"RT:0002" in data:
                self.rx_buffer += b"rt:01720000\r\n"
        elif self.vendor_profile == "lamanti-kl":
            # Modbus RTU simulation
            if len(data) >= 8 and data[1] == 0x04:
                # Modbus Read Input Registers
                reg_count = struct.unpack(">H", data[4:6])[0]
                byte_count = reg_count * 2
                # Payload: state=3 (ready), boiler=93, steam=125, flow=150, switches=0x00FF (all OK), etc.
                payload = struct.pack(">HHHHH", 3, 93, 125, 150, 0x00FF)
                payload += b"\x00" * (byte_count - len(payload))
                hdr = struct.pack(">BBB", 0x01, 0x04, byte_count) + payload
                self.rx_buffer += hdr + calculate_modbus_crc(hdr)
        elif self.vendor_profile == "lamanti-jn":
            # Jetinno packet simulation
            if len(data) >= 6 and data[0] == 0xFE and data[3] == 0x14:
                # Jetinno heartbeat response: FE 01 00 14 [flags] [t1] [t2] [CRC]
                body = struct.pack(">BBBBBBBB", 0xFE, 0x01, 0x00, 0x14, 0x00, 0x04, 0x02, 0x00) + bytes([93, 88])
                self.rx_buffer += body + calculate_jetinno_crc(body)
        return len(data)

    def read(self, max_bytes: int = 1024, timeout_sec: float = 0.5) -> bytes:
        data = self.rx_buffer[:max_bytes]
        self.rx_buffer = self.rx_buffer[max_bytes:]
        return data

    def query_ascii(self, cmd: str, timeout: float = 0.5) -> str:
        self.write((cmd.strip() + "\r\n").encode("ascii"))
        rx = self.read(256)
        return rx.decode("ascii", errors="replace").strip()

    def close(self):
        pass


class TestMultiManufacturerDrivers(unittest.TestCase):

    def test_driver_registry(self):
        drivers = list_drivers()
        keys = [d[0] for d in drivers]
        self.assertIn("jura", keys)
        self.assertIn("nivona", keys)
        self.assertIn("lamanti-kl", keys)
        self.assertIn("lamanti-jn", keys)

        # Ensure factory instantiation
        self.assertIsInstance(get_driver("jura"), JuraDriver)
        self.assertIsInstance(get_driver("nivona"), NivonaDriver)
        self.assertIsInstance(get_driver("lamanti-kl"), LamantiKLDriver)
        self.assertIsInstance(get_driver("lamanti-jn"), LamantiJNDriver)

    def test_jura_driver_on_mock(self):
        conn = MockSerialPort(vendor_profile="jura")
        driver = JuraDriver()
        ident = driver.probe(conn)
        self.assertIsNotNone(ident)
        self.assertEqual(ident.vendor, "Jura")
        self.assertIn("S8", ident.model)

        sensors = driver.read_live_sensors(conn)
        self.assertIn("switches", sensors)
        self.assertIn("sensors", sensors)

    def test_nivona_driver(self):
        conn = MockSerialPort(vendor_profile="nivona")
        driver = NivonaDriver()
        ident = driver.probe(conn)
        self.assertIsNotNone(ident)
        self.assertEqual(ident.vendor, "Nivona")
        self.assertIn("CafeRomatica", ident.model)

        sensors = driver.read_live_sensors(conn)
        self.assertEqual(sensors["readiness"], "Ready")
        switches = {s["id"]: s for s in sensors["switches"]}
        self.assertTrue(switches["water_tank"]["ok"])
        self.assertTrue(switches["drip_tray"]["ok"])
        self.assertTrue(switches["brew_group"]["ok"])

        # Test full telemetry
        telem = driver.read_telemetry(conn)
        self.assertEqual(telem.vendor, "Nivona")
        self.assertTrue(len(telem.beverages) > 0)
        self.assertTrue(len(telem.maintenance) > 0)

    def test_lamanti_kl_modbus(self):
        # Test Modbus CRC calculation and verification
        test_data = bytes.fromhex("01 04 00 00 00 15")
        crc = calculate_modbus_crc(test_data)
        self.assertEqual(len(crc), 2)
        full_frame = test_data + crc
        self.assertTrue(verify_modbus_crc(full_frame))

        # Test driver probing
        conn = MockSerialPort(vendor_profile="lamanti-kl")
        driver = LamantiKLDriver()
        ident = driver.probe(conn)
        self.assertIsNotNone(ident)
        self.assertEqual(ident.vendor, "Lamanti-KL")

        # Test live sensor reading
        sensors = driver.read_live_sensors(conn)
        self.assertEqual(sensors["readiness"], "Ready")
        switches = {s["id"]: s for s in sensors["switches"]}
        self.assertTrue(switches["water_tank"]["ok"])
        self.assertTrue(switches["door_switch"]["ok"])

        # Test telemetry
        telem = driver.read_telemetry(conn)
        self.assertEqual(telem.vendor, "Lamanti-KL")
        self.assertGreater(telem.total_cups, 10000)

    def test_lamanti_jn_jetinno(self):
        # Test Jetinno CRC calculation and verification
        test_data = bytes.fromhex("FE 01 00 14 00 00")
        crc = calculate_jetinno_crc(test_data)
        self.assertEqual(len(crc), 2)
        full_frame = test_data + crc
        self.assertTrue(verify_jetinno_crc(full_frame))

        # Test driver probing
        conn = MockSerialPort(vendor_profile="lamanti-jn")
        driver = LamantiJNDriver()
        ident = driver.probe(conn)
        self.assertIsNotNone(ident)
        self.assertEqual(ident.vendor, "Lamanti-JN")

        # Test live sensors
        sensors = driver.read_live_sensors(conn)
        self.assertEqual(sensors["readiness"], "Ready")
        switches = {s["id"]: s for s in sensors["switches"]}
        self.assertTrue(switches["cabinet_door"]["ok"])
        self.assertTrue(switches["water_inlet"]["ok"])

        # Test telemetry
        telem = driver.read_telemetry(conn)
        self.assertEqual(telem.vendor, "Lamanti-JN")
        self.assertGreater(telem.total_cups, 50000)

    def test_auto_detection_engine(self):
        # Test detect_driver on Nivona
        conn_niv = MockSerialPort(vendor_profile="nivona")
        drv_niv, id_niv = detect_driver(conn_niv)
        self.assertEqual(drv_niv.vendor, "Nivona")
        self.assertEqual(id_niv.vendor, "Nivona")

        # Test detect_driver on Lamanti-KL
        conn_kl = MockSerialPort(vendor_profile="lamanti-kl")
        drv_kl, id_kl = detect_driver(conn_kl)
        self.assertEqual(drv_kl.vendor, "Lamanti-KL")
        self.assertEqual(id_kl.vendor, "Lamanti-KL")

        # Test detect_driver on Lamanti-JN
        conn_jn = MockSerialPort(vendor_profile="lamanti-jn")
        drv_jn, id_jn = detect_driver(conn_jn)
        self.assertEqual(drv_jn.vendor, "Lamanti-JN")
        self.assertEqual(id_jn.vendor, "Lamanti-JN")

    def test_spectra_session_coordinator(self):
        self.assertIs(WRATSession, SpectraSession)
        conn_kl = MockSerialPort(vendor_profile="lamanti-kl")
        session = SpectraSession(manufacturer="auto", conn=conn_kl)
        session.initialize_driver()
        self.assertEqual(session.driver.vendor, "Lamanti-KL")

        success = session.run_interrogation()
        self.assertTrue(success)
        summary = session.get_structured_summary()
        self.assertEqual(summary["vendor"], "Lamanti-KL")
        self.assertIn("beverages", summary)
        self.assertIn("maintenance", summary)

    def test_demo_ports_multi_vendor_autodetect(self):
        """Verify built-in DEMO / SIMULATION ports auto-detect to their respective manufacturer."""
        cases = [
            ("DEMO / SIMULATION (Jura S8)", "Jura"),
            ("DEMO / SIMULATION (Nivona NICR768)", "Nivona"),
            ("DEMO / SIMULATION (Lamanti-KL X680C)", "Lamanti-KL"),
            ("DEMO / SIMULATION (Lamanti-JN JL300)", "Lamanti-JN"),
        ]
        for port_label, expected_vendor in cases:
            with WRATSession(port_name=port_label, manufacturer="auto") as session:
                sensors = session.query_live_sensors()
                self.assertEqual(session.driver.vendor, expected_vendor)
                self.assertIn("switches", sensors)
                self.assertIn("telemetry", sensors)

                ok = session.run_interrogation()
                self.assertTrue(ok)
                summary = session.get_structured_summary()
                self.assertEqual(summary["vendor"], expected_vendor)
                self.assertTrue(len(summary["maintenance"]) > 0)
                self.assertNotEqual(summary["maintenance"][0]["name"], "Maintenance")
                if expected_vendor == "Jura":
                    names = [m["name"] for m in summary["maintenance"]]
                    self.assertIn("Cleaning", names)
                    self.assertIn("Descaling", names)
                    self.assertIn("Rinsing", names)

    def test_nivona_serial_binary_protocol(self):
        """Verify Nivona Serial binary framing, checksums, and EF573 EEPROM Block 1 decoding."""
        # 1. Framing & checksum vectors for Nivona RJ12 binary protocol
        self.assertEqual(build_nivona_telegram(ord("V"), has_checksum=False), b"SVE")
        self.assertEqual(build_nivona_telegram(ord("F")), bytes.fromhex("53 46 B9 45"))
        self.assertEqual(build_nivona_telegram(ord("E"), ord("L")), bytes.fromhex("53 45 4C 6E 45"))
        self.assertEqual(build_nivona_telegram(ord("E"), ord("R"), b"\x00"), bytes.fromhex("53 45 52 00 68 45"))
        self.assertTrue(verify_nivona_checksum(bytes.fromhex("53 46 B9 45")))
        self.assertFalse(verify_nivona_checksum(bytes.fromhex("53 46 BA 45")))

        # 2. ProgramVersion parser
        self.assertEqual(parse_nivona_program_version(b"0573D022D12"), ("0573", "D022D12"))
        self.assertIsNone(parse_nivona_program_version(b"bad"))

        # 3. Synthetic Nivona Serial NICR 758 (EF573) end-to-end mock
        block1 = bytearray(256)
        block1[0x64:0x68] = bytes([100, 80, 85, 2])
        struct.pack_into("<I", block1, 0x6C, 7362)   # espresso
        struct.pack_into("<I", block1, 0x70, 478)    # coffee
        struct.pack_into("<I", block1, 0x90, 1136)   # steam
        struct.pack_into("<I", block1, 0xA0, 9449)   # total intakes
        struct.pack_into("<I", block1, 0xA4, 27)     # times cleaned
        struct.pack_into("<I", block1, 0xAC, 16683)  # times flushed
        block1[0xC5] = 28                            # NTC faults
        block1[0xC6] = 109                           # BU faults

        parsed = parse_nivona_ef573_eeprom_block1(bytes(block1))
        self.assertEqual(parsed["beverages"]["espresso"], 7362)
        self.assertEqual(parsed["maintenance"]["times_flushed"], 16683)
        self.assertEqual(parsed["faults"]["brew_unit"], 109)

        class MockNivonaSerialPort:
            is_demo = False
            is_open = True

            def __init__(self):
                self._rx = b""

            def drain_rx(self):
                self._rx = b""

            def write(self, data: bytes) -> int:
                if data == b"SVE":
                    self._rx = b"0573D022D12"
                elif data == build_nivona_telegram(ord("F")):
                    self._rx = build_nivona_telegram(ord("F"), data=b"NICR-788-CE----\x00")
                elif data == build_nivona_telegram(ord("E"), ord("L")):
                    self._rx = build_nivona_telegram(ord("E"), ord("L"), data=b"758573000000000-----")
                elif data == build_nivona_telegram(ord("E"), ord("R"), b"\x01"):
                    self._rx = build_nivona_telegram(ord("E"), ord("R"), data=b"\x01" + bytes(block1))
                elif data == build_nivona_telegram(ord("M"), ord("A"), b"\x01"):
                    self._rx = build_nivona_telegram(ord("M"), ord("A"), data=bytes([1, 0x02, 0x9B]))  # 66.7 C
                elif data == build_nivona_telegram(ord("M"), ord("A"), b"\x0A"):
                    self._rx = build_nivona_telegram(ord("M"), ord("A"), data=bytes([10, 0x13, 0x7B]))  # 4.99 V
                elif data == build_nivona_telegram(ord("M"), ord("A"), b"\x0B"):
                    self._rx = build_nivona_telegram(ord("M"), ord("A"), data=bytes([11, 0x62, 0xF5]))  # 25.33 V
                elif data == build_nivona_telegram(ord("M"), ord("A"), b"\x0C"):
                    self._rx = build_nivona_telegram(ord("M"), ord("A"), data=bytes([12, 0x00, 0xE4]))  # 228 V
                elif data == build_nivona_telegram(ord("M"), ord("I"), b"\x0B"):
                    self._rx = build_nivona_telegram(ord("M"), ord("I"), data=bytes([11, 1]))  # Tank OK
                elif data == build_nivona_telegram(ord("M"), ord("I"), b"\x07"):
                    self._rx = build_nivona_telegram(ord("M"), ord("I"), data=bytes([7, 1]))   # Tray OK
                elif data == build_nivona_telegram(ord("M"), ord("I"), b"\x03"):
                    self._rx = build_nivona_telegram(ord("M"), ord("I"), data=bytes([3, 1]))   # Brew Group OK
                elif data == build_nivona_telegram(ord("M"), ord("I"), b"\x09"):
                    self._rx = build_nivona_telegram(ord("M"), ord("I"), data=bytes([9, 0]))   # Chute Open
                else:
                    self._rx = build_nivona_telegram(ord("N"))  # NACK
                return len(data)

            def read(self, max_bytes: int = 1024, timeout_sec: float = 0.5) -> bytes:
                out, self._rx = self._rx[:max_bytes], self._rx[max_bytes:]
                return out

        conn = MockNivonaSerialPort()
        drv = NivonaDriver()
        ident = drv.probe(conn)
        self.assertIsNotNone(ident)
        self.assertEqual(ident.model, "Nivona CafeRomatica 758")
        self.assertIn("Nivona Serial Binary", ident.protocol_name)

        telem = drv.read_telemetry(conn)
        bev = {b.code: b.count for b in telem.beverages}
        mnt = {m.name: m.count for m in telem.maintenance}
        sw = {s["id"]: s for s in telem.switches}
        self.assertEqual(bev["espresso"], 7362)
        self.assertEqual(mnt["Flushing Cycles"], 16683)
        self.assertEqual(telem.operational_metrics["intakes_total"], 9449)
        self.assertEqual(telem.operational_metrics["brew_unit_faults"], 109)
        self.assertTrue(sw["water_tank"]["ok"])
        self.assertTrue(sw["drip_tray"]["ok"])
        self.assertTrue(sw["brew_group"]["ok"])
        self.assertFalse(sw["powder_chute"]["ok"])
        self.assertEqual(sw["powder_chute"]["badge"], "OPEN")
        self.assertFalse(sw["machine_ready"]["ok"])

        # Auto-detection via query_live_sensors(manufacturer="auto") on a hardware-like conn
        import stats_collector as sc
        conn.demo_vendor = "hardware"
        conn.is_open = True
        live_auto = sc.query_live_sensors("/dev/ttyUSB0", conn=conn, manufacturer="auto")
        self.assertEqual(getattr(conn, "_detected_vendor", None), "nivona")
        self.assertEqual(live_auto["telemetry"]["heater_coffee_c"], 66.7)

        # SpectraSession summary & export compatibility for web/CLI
        sess = SpectraSession(port_name="/dev/ttyUSB0", manufacturer="nivona", conn=conn)
        sess.run_interrogation()
        summary = sess.get_structured_summary()
        self.assertEqual(summary["vendor"], "Nivona")
        self.assertEqual(summary["machine_model"], "Nivona CafeRomatica 758")
        self.assertIn("spectra_build", summary)
        self.assertEqual(summary["live_sensors"]["telemetry"]["heater_coffee_c"], 66.7)
        self.assertIn("Nivona CafeRomatica 758", sess.export_text_report())
        self.assertIn("Espresso", sess.export_csv())
        self.assertIn("Nivona CafeRomatica 758", sess.export_json())

    def test_demo_nivona_serial_end_to_end(self):
        """Verify DEMO / SIMULATION (Nivona NICR768) runs Nivona Serial binary end-to-end across all SPECTRA engines."""
        import spectra_probe
        import stats_collector as sc
        from spectra_mapper.engine import MemoryMapperEngine

        conn = serial_io.JuraSerialConnection("DEMO / SIMULATION (Nivona NICR768)")
        try:
            self.assertTrue(conn.is_demo)
            self.assertEqual(conn.demo_vendor, "nivona")
            self.assertIsNone(conn.mock_machine)
            self.assertIsNotNone(conn._nivona_mock)
            self.assertTrue(conn.set_baudrate(38400))
            self.assertEqual(conn.baudrate, 38400)
            self.assertTrue(conn.set_baudrate(9600))
            self.assertEqual(conn.baudrate, 9600)

            drv, ident = detect_driver(conn)
            self.assertIsInstance(drv, NivonaDriver)
            self.assertIsNotNone(ident)
            self.assertEqual(ident.vendor, "Nivona")
            self.assertEqual(ident.model, "Nivona CafeRomatica 768")
            self.assertIn("Nivona Serial", ident.protocol_name)
            self.assertIsNotNone(ident.serial_number)
            self.assertTrue(ident.serial_number.startswith("768"))
            self.assertIn("SIM-RANDOM", ident.serial_number)

            sess = SpectraSession(
                port_name="DEMO / SIMULATION (Nivona NICR768)",
                manufacturer="auto",
                conn=conn,
            )
            self.assertTrue(sess.run_interrogation())
            summary = sess.get_structured_summary()
            self.assertEqual(summary["vendor"], "Nivona")
            self.assertEqual(summary["machine_model"], "Nivona CafeRomatica 768")
            self.assertGreater(summary["total_cups"], 0)
            self.assertEqual(len(summary["beverages"]), 11)
            self.assertGreater(len(summary["maintenance"]), 0)

            live = sc.query_live_sensors(
                "DEMO / SIMULATION (Nivona NICR768)",
                conn=conn,
                manufacturer="auto",
            )
            self.assertEqual(live["capabilities"]["topology"], "nivona_single")
            self.assertEqual(live["telemetry"]["heater_coffee_c"], 92.5)
            self.assertEqual(live["readiness"], "Ready")

            sve = NivonaDriver().nivona_query_readonly(conn, "SVE")
            self.assertTrue(sve["ok"])
            self.assertEqual(sve["program_version"], "0573D022D12")
            sel = NivonaDriver().nivona_query_readonly(conn, "SEL")
            self.assertTrue(sel["ok"])
            self.assertIn("SIM-RANDOM", sel["serial_number"])
            seq = NivonaDriver().nivona_query_readonly(conn, "SEQ")
            self.assertTrue(seq["ok"])
            self.assertIn("SIM-PCB-RANDOM", seq["pcb_serial"])

            with tempfile.TemporaryDirectory() as tmp_models_dir:
                mapper = MemoryMapperEngine(conn, models_dir=tmp_models_dir)
                self.assertEqual(mapper.protocol_mode, "nivona_serial")
                self.assertIn("SIM-RANDOM", mapper.serial_number)
                eeprom = mapper.sweep_eeprom()
                self.assertEqual(len(eeprom), 2048)
                self.assertEqual(len(mapper.raw_nivona_blocks), 16)

            bundle = spectra_probe.capture_machine_bundle(conn)
            self.assertEqual(bundle["manufacturer"], "Nivona")
            self.assertEqual(bundle["protocol"], "nivona_serial")
            self.assertEqual(len(bundle["eeprom_blocks_hex"]), 16)
            self.assertEqual(len(bundle["eeprom_words"]), 2048)
            self.assertIn("SIM-RANDOM", bundle["identity"]["serial_number"])
        finally:
            conn.close()

    def test_detect_driver_38400_baud_fallback(self):
        """Verify detect_driver sweeps 38400 baud on miss and restores 9600 if nothing responds."""

        class MockBaudHardwarePort:
            def __init__(self, respond_at_baud: int = 0) -> None:
                self.port_name = "/dev/ttyUSB0"
                self.baudrate = 9600
                self.is_demo = False
                self.is_open = True
                self.respond_at_baud = respond_at_baud
                self.baud_history: List[int] = []
                self._rx = b""
                self._mock = serial_io.MockNivonaSerialMachine()

            def set_baudrate(self, baudrate: int) -> bool:
                self.baudrate = int(baudrate)
                self.baud_history.append(self.baudrate)
                self._rx = b""
                self._mock.reset_rx()
                return True

            def drain_rx(self) -> None:
                self._rx = b""

            def write(self, data: bytes) -> int:
                if self.respond_at_baud and self.baudrate == self.respond_at_baud:
                    self._rx += self._mock.process_bytes(data)
                return len(data)

            def read(self, max_bytes: int = 1024, timeout_sec: float = 0.5) -> bytes:
                out = self._rx[:max_bytes]
                self._rx = self._rx[max_bytes:]
                return out

            def query_ascii(self, cmd: str, timeout: float = 0.5):
                return None

        # 1. Miss at all baudrates restores original 9600 baudrate and returns (None, None)
        silent_conn = MockBaudHardwarePort(respond_at_baud=0)
        drv_miss, ident_miss = detect_driver(silent_conn)
        self.assertIsNone(drv_miss)
        self.assertIsNone(ident_miss)
        self.assertIn(38400, silent_conn.baud_history)
        self.assertEqual(silent_conn.baudrate, 9600)

        # 2. Responder active only at 38400 baud succeeds and keeps connection at 38400
        fast_conn = MockBaudHardwarePort(respond_at_baud=38400)
        drv_hit, ident_hit = detect_driver(fast_conn)
        self.assertIsInstance(drv_hit, NivonaDriver)
        self.assertIsNotNone(ident_hit)
        self.assertEqual(ident_hit.vendor, "Nivona")
        self.assertEqual(ident_hit.model, "Nivona CafeRomatica 768")
        self.assertEqual(fast_conn.baudrate, 38400)
        self.assertIn(38400, fast_conn.baud_history)
        self.assertEqual(fast_conn.baud_history[-1], 38400)

    def test_nivona_ble_protocol_vectors_and_framing(self):
        """Verify Nivona BLE H* RC4 cipher, HU verifier, frame builder/parser, and HX decoder."""
        from drivers.nivona.ble_transport import (
            build_ble_frame,
            decode_hx_status,
            derive_hu_verifier,
            parse_ble_frame,
            parse_ble_address,
        )

        # Verified HU request vector: seed FA 48 D1 7B -> verifier 7E 6E
        seed = bytes.fromhex("FA48D17B")
        self.assertEqual(derive_hu_verifier(seed, 0, 4), bytes.fromhex("7E6E"))
        hu_payload = seed + bytes.fromhex("7E6E")
        self.assertEqual(
            build_ble_frame(b"HU", hu_payload, session_key=b"", encrypt=True),
            bytes.fromhex("534855E580D0367981BC45"),
        )
        self.assertEqual(
            build_ble_frame(b"HU", hu_payload, session_key=b"", encrypt=False),
            bytes.fromhex("534855FA48D17B7E6EE845"),
        )

        # Parse round-trip + ACK/NACK
        cmd, body, ok = parse_ble_frame(bytes.fromhex("534855E580D0367981BC45"), encrypted=True)
        self.assertTrue(ok)
        self.assertEqual(cmd, b"HU")
        self.assertEqual(body, hu_payload)
        self.assertEqual(parse_ble_frame(b"SA\xbeE"), (b"A", b"", True))
        self.assertEqual(parse_ble_frame(b"SN\xb1E"), (b"N", b"", True))

        # HX decoding (Ready vs Alert bitmask)
        hx_ready = decode_hx_status(struct.pack(">hhhh", 8, 0, 0, 0))
        self.assertEqual(hx_ready["readiness"], "Ready")
        self.assertEqual(hx_ready["active_messages"], [])
        hx_alert = decode_hx_status(struct.pack(">hhhh", 11, 0, 1 | 8, 0))
        self.assertIn("Fill Water Tank", hx_alert["active_messages"])
        self.assertIn("Insert Brew Unit", hx_alert["active_messages"])

        # Port normalization for ble:// labels
        self.assertEqual(
            serial_io.normalize_port_name("ble://AA:BB:CC:DD:EE:FF (758573SIMRANDOM-----)"),
            "ble://AA:BB:CC:DD:EE:FF",
        )
        self.assertEqual(
            parse_ble_address("ble://AA:BB:CC:DD:EE:FF (Nivona)"),
            "AA:BB:CC:DD:EE:FF",
        )

    def test_nivona_ble_demo_driver_end_to_end(self):
        """Verify ble://demo connects, auto-detects NivonaDriver, reads telemetry/live sensors, and guards writes."""
        conn = serial_io.JuraSerialConnection("ble://demo")
        try:
            self.assertTrue(conn.is_ble)
            self.assertTrue(conn.is_demo)
            self.assertTrue(conn.is_open)
            self.assertEqual(conn.vendor, "nivona")

            drv, ident = detect_driver(conn)
            self.assertIsInstance(drv, NivonaDriver)
            self.assertIsNotNone(ident)
            self.assertEqual(ident.vendor, "Nivona")
            self.assertEqual(ident.model, "Nivona CafeRomatica 758")
            self.assertIn("BLE H*", ident.protocol_name)
            self.assertIn("SIMRANDOM", ident.serial_number or "")

            telem = drv.read_telemetry(conn)
            bev = {b.code: b.count for b in telem.beverages}
            mnt = {m.name: m.count for m in telem.maintenance}
            self.assertEqual(bev["espresso"], 1420)
            self.assertEqual(bev["cappuccino"], 412)
            self.assertEqual(mnt["Times Cleaned"], 14)
            self.assertEqual(mnt["Decalcified (Descalings)"], 11)
            self.assertEqual(telem.operational_metrics["intakes_total"], 2764)
            self.assertEqual(telem.operational_metrics["water_hardness"], 2)
            self.assertEqual(telem.operational_metrics["descale_pct"], 42)
            # System fault counters via BLE HR 500..504 (parity with Nivona Serial EEPROM 0x01C4..0x01C8)
            self.assertEqual(telem.error_counters["No-Heat Faults"], 0)
            self.assertEqual(telem.error_counters["NTC Sensor Faults"], 2)
            self.assertEqual(telem.error_counters["Brew Unit Faults"], 5)
            self.assertEqual(telem.error_counters["Motor Valve Faults"], 0)
            self.assertEqual(telem.error_counters["System Errors"], 0)
            self.assertEqual(telem.operational_metrics["ntc_faults"], 2)
            self.assertEqual(telem.operational_metrics["brew_unit_faults"], 5)
            alert_names = [a["name"] for a in telem.active_alerts]
            self.assertIn("NTC Sensor Faults: 2", alert_names)
            self.assertIn("Brew Unit Faults: 5", alert_names)

            live = drv.read_live_sensors(conn)
            self.assertTrue(live["online"])
            self.assertEqual(live["readiness"], "Ready")
            self.assertEqual(live["hx_status"]["process"], 8)
            self.assertEqual(live["telemetry"]["machine_state_badge"], "READY")
            self.assertEqual(live["capabilities"]["ef_code"], "EF573")
            self.assertTrue(len(live["switches"]) >= 5)

            # Safe read-only BLE command injector + strict refusal of writes/brew
            hv = drv.ble_query_readonly(conn, "HV")
            self.assertTrue(hv["ok"])
            self.assertEqual(hv["value"], "0573D022D12")
            hr = drv.ble_query_readonly(conn, "HR 200")
            self.assertTrue(hr["ok"])
            self.assertEqual(hr["value"], 1420)
            for forbidden in ("HW 101 2", "HE 00", "HB 1 test", "HN 1", "HZ 0"):
                res = drv.ble_query_readonly(conn, forbidden)
                self.assertFalse(res["ok"])
                self.assertIn("Refused", res["error"])
        finally:
            conn.close()
            self.assertFalse(conn.is_open)

    def test_jura_ble_protocol_vectors_and_parsers(self):
        """Verify Jura Smart Connect BLE S-box cipher, heartbeat vector, date/status/stats parsers."""
        from drivers.jura.ble_transport import (
            build_heartbeat_payload,
            decode_jura_ble_payload,
            encode_jura_ble_payload,
            format_jura_ble_identity,
            jura_ble_crypt,
            parse_about_machine,
            parse_jura_ble_address,
            parse_jura_ble_date,
            parse_machine_status,
            parse_maintenance_counters,
            parse_maintenance_percentages,
            parse_statistics_data,
        )

        # Verified Jutta-Proto heartbeat vector: key=0x2A, 0x007F80 -> 0x2A7F80 -> 0x77656D
        hb = build_heartbeat_payload(0x2A)
        self.assertEqual(hb, bytes.fromhex("77656D"))
        self.assertEqual(jura_ble_crypt(hb, 0x2A), bytes.fromhex("2A7F80"))

        # Encode/decode key verification
        enc = encode_jura_ble_payload(bytes.fromhex("000001FFFF"), 0x5C)
        dec = decode_jura_ble_payload(enc, 0x5C, verify_key_byte=True)
        self.assertEqual(dec, bytes.fromhex("5C0001FFFF"))
        self.assertIsNone(decode_jura_ble_payload(enc, 0x2A, verify_key_byte=True))

        # Packed 16-bit date decoder
        prod_raw = ((2023 - 1990) << 9) | (6 << 5) | 15
        self.assertEqual(parse_jura_ble_date(prod_raw), "2023-06-15")
        self.assertIsNone(parse_jura_ble_date(0))

        # Machine status bitmask decoder (ignores trailing dongle state byte at index 19)
        raw_ready_20 = bytearray(20)
        raw_ready_20[0] = 0x2A
        raw_ready_20[19] = 0x08
        st_ok = parse_machine_status(bytes(raw_ready_20))
        self.assertEqual(st_ok["readiness"], "Ready")
        self.assertEqual(st_ok["active_bits"], [])
        self.assertEqual(st_ok["dongle_state_byte"], 0x08)
        st_alert = parse_machine_status(bytes([0x2A, 0x03, 0x00]))
        self.assertEqual(st_alert["active_bits"], [0, 1])
        self.assertEqual(st_alert["alerts"][0]["name"], "Insert Drip Tray")
        self.assertEqual(st_alert["alerts"][1]["name"], "Fill Water Tank")

        # 56-byte ABOUT_MACHINE parser (live TT214H BlueFrog offset 28/36 layout)
        about_buf = bytearray(56)
        about_buf[0] = 0x2A
        about_buf[1] = 5
        about_buf[2] = 8
        struct.pack_into("<HHHHH", about_buf, 4, 15585, 12345, 9999, prod_raw, prod_raw)
        about_buf[28:36] = b"V05.08F\x00"
        about_buf[36:52] = b"EF1092M V01.07\x00\x00"
        parsed_about = parse_about_machine(bytes(about_buf))
        self.assertEqual(parsed_about["bf_version"], "V05.08F")
        self.assertEqual(parsed_about["machine_version"], "EF1092M V01.07")
        self.assertEqual(parsed_about["article_number"], 15585)

        # Standard 14-digit GS1 AI(21) serial & EAN assembly from ABOUT_MACHINE
        id_full = format_jura_ble_identity(parsed_about)
        self.assertEqual(id_full["serial_number"], "20230615012345")
        self.assertEqual(id_full["serial_read_status"], "ok")
        self.assertEqual(id_full["article_number"], "15585")
        self.assertEqual(id_full["serial_number_word"], 9999)
        self.assertEqual(id_full["ean_code"], "(01)07610917155859(21)20230615012345")

        id_partial = format_jura_ble_identity({"article_number": 15585, "machine_number": 12345, "production_date": None})
        self.assertEqual(id_partial["serial_number"], "012345")
        self.assertEqual(id_partial["serial_read_status"], "partial")

        id_failed = format_jura_ble_identity({"article_number": 0, "machine_number": 0, "production_date": "2023-06-15"})
        self.assertEqual(id_failed["serial_number"], "N/A")
        self.assertEqual(id_failed["serial_read_status"], "failed")
        self.assertEqual(id_failed["ean_code"], "N/A")

        # Maintenance counters (mode 0x0004) & percentages (mode 0x0008)
        mc = parse_maintenance_counters(struct.pack(">6H", 1, 10, 0, 536, 5029, 14))
        self.assertEqual([m["count"] for m in mc], [1, 10, 0, 536, 5029, 14])
        mp = parse_maintenance_percentages(bytes([100, 0xFF, 100]))
        self.assertEqual(mp, {"Cleaning": 100, "FilterChange": None, "Decalc": 100})

        # 3-byte big-endian STATISTICS_DATA parser with 0x00FFFF sentinel skipping
        sample_stats = bytes.fromhex("00014E00000000002700009800FFFF000003")
        parsed_stats = parse_statistics_data(sample_stats)
        self.assertEqual(parsed_stats["total_products"], 0x14E)
        self.assertEqual(parsed_stats["product_counts"], {1: 0, 2: 0x27, 3: 0x98, 5: 3})
        self.assertNotIn(4, parsed_stats["product_counts"])

        # Port normalization for ble://jura:<addr>
        self.assertEqual(
            serial_io.normalize_port_name("ble://jura:AA:BB:CC:DD:EE:FF (TT214H BlueFrog)"),
            "ble://jura:AA:BB:CC:DD:EE:FF",
        )
        self.assertEqual(
            parse_jura_ble_address("ble://jura:AA:BB:CC:DD:EE:FF (BlueFrog)"),
            "AA:BB:CC:DD:EE:FF",
        )

    def test_jura_ble_demo_driver_end_to_end(self):
        """Verify ble://jura:demo routes to JuraDriver, reads telemetry/status, and guards UART writes."""
        conn = serial_io.JuraSerialConnection("ble://jura:demo")
        try:
            self.assertTrue(conn.is_ble)
            self.assertTrue(conn.is_jura_ble)
            self.assertTrue(conn.is_demo)
            self.assertEqual(conn.vendor, "jura")

            drv, ident = detect_driver(conn)
            self.assertIsInstance(drv, JuraDriver)
            self.assertIsNotNone(ident)
            self.assertEqual(ident.vendor, "Jura")
            self.assertIn("Smart Connect BLE", ident.protocol_name)
            self.assertEqual(ident.production_date, "2023-06-15")
            self.assertEqual(ident.article_number, "15382")
            self.assertEqual(ident.serial_number, "20230615000536")

            telem = drv.read_telemetry(conn)
            self.assertEqual(telem.vendor, "Jura")
            self.assertEqual(telem.total_cups, 1248)
            self.assertEqual(telem.operational_metrics.get("serial_number"), "20230615000536")
            self.assertEqual(telem.operational_metrics.get("serial_read_status"), "ok")
            self.assertEqual(telem.operational_metrics.get("serial_number_word"), 9999)
            self.assertTrue(str(telem.operational_metrics.get("ean_code", "")).startswith("(01)0761091715382"))
            self.assertTrue(str(telem.operational_metrics.get("ean_code", "")).endswith("(21)20230615000536"))

            # Verify SpectraSession.get_structured_summary() preserves article_number & 14-digit serial
            from spectra_engine import SpectraSession
            sess = SpectraSession(port_name="ble://jura:demo", manufacturer="jura", conn=conn)
            sess.driver = drv
            sess.identification = ident
            sess.telemetry = telem
            summary = sess.get_structured_summary()
            self.assertEqual(summary["serial_number"], "20230615000536")
            self.assertEqual(summary["serial_read_status"], "ok")
            self.assertEqual(summary["article_number"], "15382")
            self.assertEqual(summary["production_date"], "2023-06-15")
            self.assertTrue(summary["ean_code"].endswith("(21)20230615000536"))

            # Verify BLE MAC redaction across JSON/TXT/CSV exports & HTML service report
            from spectra_engine import redact_ble_mac
            import gui_widgets

            self.assertEqual(
                redact_ble_mac("ble://jura:AA:BB:CC:DD:EE:FF at 09:41:45"),
                "ble://jura:XX:XX:XX:XX:XX:XX at 09:41:45",
            )
            self.assertEqual(
                redact_ble_mac("ble://nivona:11-22-33-44-55-66"),
                "ble://nivona:XX:XX:XX:XX:XX:XX",
            )
            self.assertEqual(
                redact_ble_mac("ble://jura:11223344-5566-7788-99aa-bbccddeeff00"),
                "ble://jura:REDACTED",
            )
            self.assertEqual(redact_ble_mac("ble://jura:demo"), "ble://jura:demo")

            sess_mac = SpectraSession(port_name="ble://jura:AA:BB:CC:DD:EE:FF", manufacturer="jura", conn=conn)
            sess_mac.driver = drv
            sess_mac.identification = ident
            sess_mac.telemetry = telem
            for exported in (sess_mac.export_json(), sess_mac.export_text_report(), sess_mac.export_csv()):
                self.assertNotIn("AA:BB:CC:DD:EE:FF", exported)
            txt_rep = sess_mac.export_text_report()
            self.assertIn("SPECTRA Diagnostics Suite (Build ", txt_rep)
            self.assertIn("Date of diagnosis:", txt_rep)
            self.assertIn("Connection Port:   ble://jura:XX:XX:XX:XX:XX:XX", txt_rep)
            self.assertIn("Article Number:    15382", txt_rep)
            csv_rep = sess_mac.export_csv()
            self.assertIn("SPECTRA Version", csv_rep)
            self.assertIn("Date of Diagnosis", csv_rep)
            self.assertIn("ble://jura:XX:XX:XX:XX:XX:XX", csv_rep)
            self.assertIn("XX:XX:XX:XX:XX:XX", sess_mac.export_json())

            html_rep = gui_widgets.generate_service_report_html(
                {**sess_mac.get_structured_summary(), "timestamp": "2026-12-17 09:41:45"},
                95,
                [("Check ble://jura:AA:BB:CC:DD:EE:FF", True)],
            )
            self.assertNotIn("AA:BB:CC:DD:EE:FF", html_rep)
            self.assertIn("09:41:45", html_rep)
            self.assertIn("XX:XX:XX:XX:XX:XX", html_rep)
            counts_by_code = {b.code: b.count for b in telem.beverages}
            self.assertEqual(counts_by_code["01"], 410)
            self.assertEqual(counts_by_code["02"], 520)
            self.assertNotIn("04", counts_by_code)
            maint_by_name = {m.name: (m.count, m.percent) for m in telem.maintenance}
            self.assertEqual(maint_by_name["Cleaning"], (12, 85))
            self.assertEqual(maint_by_name["FilterChange"], (8, None))
            self.assertEqual(maint_by_name["Decalc"], (3, 60))

            live = drv.read_live_sensors(conn)
            self.assertTrue(live["online"])
            self.assertEqual(live["readiness"], "Ready")
            self.assertEqual(live["alerts"], [])

            # UART read-only probe works for TY: and refuses destructive writes
            self.assertEqual(conn.jura_ble_uart_probe("TY:"), b"ty:EF536M V02.01\r\n")
            for forbidden in ("WE:0000,0000", "FA:01", "AN:20", "@TW:00"):
                self.assertIsNone(conn.jura_ble_uart_probe(forbidden))
        finally:
            conn.close()
            self.assertFalse(conn.is_open)

    def test_nivona_serial_tier1_telegrams_transport_and_usb_vid_pids(self):
        """Verify Nivona Serial Tier 1 read-only telegrams (SMS/SMF/SEA/SEG/SRE), SER 0..255, SetBaudrate, NACKs, retries, and VID/PIDs."""
        from drivers.nivona.driver import build_nivona_telegram

        drv = NivonaDriver()
        self.assertEqual(drv.supported_baudrates, [9600, 38400, 460800])

        # 1. Demo Nivona Serial round-trip for all new Tier 1 read-only telegrams
        conn = serial_io.JuraSerialConnection("DEMO / SIMULATION (Nivona NICR768)")
        try:
            sms = drv.nivona_query_readonly(conn, "SMS 0")
            self.assertTrue(sms["ok"])
            self.assertEqual(sms["text"], "READY")

            smf_on = drv.nivona_query_readonly(conn, "SMF 1")
            self.assertTrue(smf_on["ok"])
            self.assertEqual(smf_on["state"], 1)
            smf_off = drv.nivona_query_readonly(conn, "SMF 2")
            self.assertTrue(smf_off["ok"])
            self.assertEqual(smf_off["state"], 0)

            sea = drv.nivona_query_readonly(conn, "SEA 0")
            self.assertTrue(sea["ok"])
            self.assertEqual(sea["id_type"], 0)
            self.assertIn("SIM-GUID", sea["identification_ascii"])

            seg = drv.nivona_query_readonly(conn, "SEG")
            self.assertTrue(seg["ok"])
            self.assertEqual((seg["d0"], seg["d1"]), (0x01, 0x00))

            sre = drv.nivona_query_readonly(conn, "SRE")
            self.assertTrue(sre["ok"])
            self.assertTrue(sre["legacy"])
            self.assertEqual(sre["byte_count"], 256)

            # SER cap lifted from 0..15 to 0..255 (block 20 valid; 256 rejected)
            conn._nivona_mock.blocks[20] = bytes([0xA5]) * 256
            ser20 = drv.nivona_query_readonly(conn, "SER 20")
            self.assertTrue(ser20["ok"])
            self.assertEqual(ser20["block"], 20)
            self.assertEqual(ser20["byte_count"], 256)
            with self.assertRaises(ValueError):
                drv.nivona_query_readonly(conn, "SER 256")

            # Write/actuator commands remain strictly refused
            for forbidden in ("SEW 0", "SMO 1", "SEY 1", "STR", "STS"):
                with self.assertRaises(ValueError):
                    drv.nivona_query_readonly(conn, forbidden)

            # SetBaudrate negotiation ('S' 'R' <u32 BE baud> <u16 BE opt> <chk> 'E')
            self.assertTrue(drv.nivona_set_baudrate(conn, 460800))
            self.assertEqual(conn.baudrate, 460800)
            with self.assertRaises(ValueError):
                drv.nivona_set_baudrate(conn, 115200)
        finally:
            conn.close()

        # 2. Fast-exit on 3-byte ('SNE') and 4-byte ('SN\xb1E') NACK without retrying,
        #    and retry recovery on transient checksum corruption
        class ScriptedNivonaSerialConn:
            def __init__(self, responses):
                self._responses = list(responses)
                self.writes = 0

            def write(self, data: bytes) -> int:
                self.writes += 1
                return len(data)

            def read(self, max_bytes: int = 1024, timeout_sec: float = 0.5) -> bytes:
                return self._responses.pop(0) if self._responses else b""

        pkt = build_nivona_telegram(ord("E"), ord("G"))
        nack3 = ScriptedNivonaSerialConn([b"SNE", build_nivona_telegram(ord("E"), ord("G"), b"\x01\x02")])
        self.assertIsNone(drv._nsp_xfer(nack3, pkt, expected_len=7, timeout=0.15, retries=3, retry_delay=0.0))
        self.assertEqual(nack3.writes, 1)

        nack4 = ScriptedNivonaSerialConn([b"SN\xb1E", build_nivona_telegram(ord("E"), ord("G"), b"\x01\x02")])
        self.assertIsNone(drv._nsp_xfer(nack4, pkt, expected_len=7, timeout=0.15, retries=3, retry_delay=0.0))
        self.assertEqual(nack4.writes, 1)

        good_seg = build_nivona_telegram(ord("E"), ord("G"), b"\x05\x0A")
        bad_seg = bytearray(good_seg)
        bad_seg[-2] ^= 0xFF
        flaky = ScriptedNivonaSerialConn([bytes(bad_seg), good_seg])
        res = drv._nsp_xfer(flaky, pkt, expected_len=7, timeout=0.15, retries=3, retry_delay=0.0)
        self.assertEqual(res, good_seg)
        self.assertEqual(flaky.writes, 2)

        # 3. USB VID/PID adapter discovery for FCS4040 & EF651
        self.assertEqual(serial_io.identify_known_usb_adapter(0x0483, 0xA115), "Franke FCS4040 Serial Adapter")
        self.assertEqual(serial_io.identify_known_usb_adapter(0x152A, 0x85A0), "EF651 USBIO Service Interface")
        self.assertEqual(serial_io.identify_known_usb_adapter(0x1FC9, 0x000C), "EF651 LPC DFU Interface")
        self.assertIsNone(serial_io.identify_known_usb_adapter(0x1234, 0x5678))
        self.assertEqual(serial_io._windows_port_rank("COM5 (Franke FCS4040 Serial Adapter)"), 0)

    def test_jura_ble_statistics_stale_ack_and_retry(self):
        """Verify JuraBleConnection ignores stale previous-mode ACKs and retries transient 0x0F / ATT 0x0e errors."""
        import asyncio
        import threading
        from drivers.jura.ble_transport import (
            JuraBleConnection,
            JURA_BLE_CHAR_STATS_CMD,
            JURA_BLE_CHAR_STATS_DATA,
            jura_ble_crypt,
            parse_maintenance_counters,
        )

        key = 0x0A
        # Expected maintenance payload: Cleaning=1, FilterChange=10, Decalc=0, CappuRinse=536, CoffeeRinse=5030, CappuClean=14
        maint_plain = struct.pack(">6H", 1, 10, 0, 536, 5030, 14)
        maint_enc = jura_ble_crypt(maint_plain, key)

        class FakeBleClient:
            def __init__(self):
                self.is_connected = True
                self.writes = 0
                self.cmd_reads = [
                    # Attempt 1: stale mode-0x01 completion ACK (must be ignored), then transient 0x0F error
                    jura_ble_crypt(bytes([0x0E, 0x01, 0xFF, 0xFF, 0xFF]), key),
                    jura_ble_crypt(bytes([0x0F, 0x04, 0xFF, 0xFF, 0xFF]), key),
                    # Attempt 2: in-progress echo, then valid mode-0x04 completion ACK
                    jura_ble_crypt(bytes([key, 0x00, 0x04, 0xFF, 0xFF]), key),
                    jura_ble_crypt(bytes([0x0E, 0x04, 0xFF, 0xFF, 0xFF]), key),
                ]
                self.data_reads_left_to_fail = 1

            async def write_gatt_char(self, uuid, data, response=True):
                if uuid == JURA_BLE_CHAR_STATS_CMD:
                    self.writes += 1

            async def read_gatt_char(self, uuid):
                if uuid == JURA_BLE_CHAR_STATS_CMD:
                    return self.cmd_reads.pop(0)
                if uuid == JURA_BLE_CHAR_STATS_DATA:
                    if self.data_reads_left_to_fail > 0:
                        self.data_reads_left_to_fail -= 1
                        raise RuntimeError("Operation failed with ATT error: 0x0e")
                    return maint_enc
                raise AssertionError(f"Unexpected UUID {uuid}")

        conn = JuraBleConnection.__new__(JuraBleConnection)
        conn.session_key = key
        conn.timeout = 5.0
        conn._io_lock = threading.Lock()
        conn._client = FakeBleClient()
        conn._loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _runner():
            asyncio.set_event_loop(conn._loop)
            conn._gatt_lock = asyncio.Lock()
            ready.set()
            conn._loop.run_forever()

        conn._thread = threading.Thread(target=_runner, daemon=True)
        conn._thread.start()
        ready.wait(timeout=2.0)

        try:
            raw = conn.jura_ble_read_statistics_raw(mode=0x0004, timeout=4.0, poll_interval=0.1, retries=2)
            self.assertIsNotNone(raw)
            parsed = parse_maintenance_counters(raw)
            by_name = {item["name"]: item["count"] for item in parsed}
            self.assertEqual(by_name["Cleaning"], 1)
            self.assertEqual(by_name["FilterChange"], 10)
            self.assertEqual(by_name["Decalc"], 0)
            self.assertEqual(by_name["CappuRinse"], 536)
            self.assertEqual(by_name["CoffeeRinse"], 5030)
            self.assertEqual(by_name["CappuClean"], 14)
            self.assertEqual(conn._client.writes, 2)
        finally:
            conn._loop.call_soon_threadsafe(conn._loop.stop)
            conn._thread.join(timeout=2.0)
            conn._loop.close()

    def test_jura_ble_canonical_maintenance_slots_on_coffee_only_profile(self):
        """BlueFrog mode 0x0004/0x0008 always uses canonical 6-slot wire order even on legacy profiles (e.g. WE6/EF534M)."""
        from drivers.jura.ble_transport import parse_maintenance_counters, parse_maintenance_percentages
        from drivers.jura.driver import JuraDriver

        class FakeWe6BleConn:
            is_jura_ble = True
            port_name = "ble://jura:SIM-RANDOM"

            def jura_ble_read_about(self):
                return {
                    "key": 0x2A,
                    "bf_version": "V05.08F",
                    "machine_version": "EF534M V01.03",
                    "article_number": 15114,
                    "machine_number": 1234,
                    "serial_number": 55,
                    "production_date": "2016-05-06",
                    "uchi_production_date": "2016-05-05",
                    "status_bits": 0,
                }

            def jura_ble_read_status(self, profile_alerts=None):
                return {"active_bits": [], "alerts": [], "readiness": "Ready", "raw_status_hex": "00"}

            def jura_ble_read_statistics(self, mode=0x0001):
                # 1=Ristretto(40), 2=Espresso(60), 13=Hotwater(25, non-coffee), 18=2 Espressi(10, double)
                return {"total_products": 135, "product_counts": {1: 40, 2: 60, 13: 25, 18: 10}}

            def jura_ble_read_maintenance(self, counter_names=None, percent_names=None, timeout=24.0):
                # Must be called without overriding canonical BlueFrog wire slot order
                assert counter_names is None
                assert percent_names is None
                cnt_raw = struct.pack(">6H", 142, 1, 108, 0, 4940, 0)
                pct_raw = bytes([40, 0xFF, 30])
                counters = parse_maintenance_counters(cnt_raw)
                pcts = parse_maintenance_percentages(pct_raw)
                return [
                    {"name": c["name"], "count": c["count"], "percent": pcts.get(c["name"])}
                    for c in counters
                ]

        tel = JuraDriver().read_telemetry(FakeWe6BleConn())
        # total_preparations = 135 (all cycles including hot water)
        # total_cups = 40 + 60 + (10 * 2) = 120 (doubles counted 2x, hot water excluded)
        self.assertEqual(tel.total_preparations, 135)
        self.assertEqual(tel.total_cups, 120)
        bev_by_code = {b.code: b for b in tel.beverages}
        self.assertEqual(bev_by_code["0D"].category, "Water")
        self.assertTrue(bev_by_code["12"].is_double)
        maint = {m.name: (m.count, m.percent) for m in tel.maintenance}
        self.assertEqual(
            maint,
            {
                "Cleaning": (142, 40),
                "FilterChange": (1, None),
                "Decalc": (108, 30),
                "CoffeeRinse": (4940, None),
            },
        )


if __name__ == "__main__":
    unittest.main()
