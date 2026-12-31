#!/usr/bin/env python3
"""Tests for universal 21-family Nivona Serial catalog, live IO-Map telemetry, and error-log decoding."""

import struct
import unittest
from typing import Dict, Optional

import drivers.nivona.driver as niv_mod
from drivers.nivona.driver import (
    NivonaDriver,
    build_nivona_telegram,
    get_nivona_family_profile,
    normalize_nivona_family_id,
    parse_nivona_error_log_struct,
)


class MockNivonaSerialBenchConn:
    """In-memory Nivona Serial binary wire responder for multi-family Nivona tests (zero real serials)."""

    def __init__(
        self,
        program_version: bytes,
        ident_str: bytes,
        serial_str: bytes,
        eeprom_pages: Dict[int, bytes],
        analog_map: Optional[Dict[int, int]] = None,
        digital_map: Optional[Dict[int, int]] = None,
    ) -> None:
        self.baudrate = 9600
        self.program_version = program_version
        self.ident_str = ident_str
        self.serial_str = serial_str
        self.eeprom_pages = eeprom_pages
        self.analog_map = analog_map or {}
        self.digital_map = digital_map or {}
        self._rx = bytearray()

    def drain_rx(self) -> None:
        self._rx.clear()

    def write(self, data: bytes) -> int:
        self._rx.clear()
        if data == b"SVE":
            self._rx.extend(self.program_version)
            return len(data)
        if len(data) < 4 or data[0] != 0x53 or data[-1] != 0x45:
            return len(data)
        cmd = data[1]
        if cmd == ord("F"):
            payload = self.ident_str.ljust(16, b"\x00")[:16]
            self._rx.extend(build_nivona_telegram(ord("F"), data=payload))
        elif cmd == ord("E") and len(data) >= 5:
            sub = data[2]
            if sub == ord("L"):
                payload = self.serial_str.ljust(20, b"-")[:20]
                self._rx.extend(build_nivona_telegram(ord("E"), ord("L"), payload))
            elif sub == ord("R") and len(data) >= 6:
                blk = data[3]
                if blk in self.eeprom_pages:
                    self._rx.extend(
                        build_nivona_telegram(ord("E"), ord("R"), bytes([blk]) + self.eeprom_pages[blk])
                    )
                else:
                    self._rx.extend(build_nivona_telegram(ord("N")))
        elif cmd == ord("M") and len(data) >= 6:
            sub = data[2]
            ch = data[3]
            if sub == ord("A") and ch in self.analog_map:
                val = self.analog_map[ch]
                self._rx.extend(build_nivona_telegram(ord("M"), ord("A"), struct.pack(">BH", ch, val)))
            elif sub == ord("I") and ch in self.digital_map:
                val = self.digital_map[ch]
                self._rx.extend(build_nivona_telegram(ord("M"), ord("I"), bytes([ch, val & 0xFF])))
            else:
                self._rx.extend(build_nivona_telegram(ord("N")))
        else:
            self._rx.extend(build_nivona_telegram(ord("N")))
        return len(data)

    def read(self, size: int, timeout_sec: float = 0.1) -> bytes:
        out = bytes(self._rx[:size])
        del self._rx[:size]
        return out


def _make_nicr820_eeprom_pages() -> Dict[int, bytes]:
    """Build synthetic 5-page EF709 EEPROM matching verified NICR-820 offsets (redacted serial)."""
    buf = bytearray(5 * 256)
    struct.pack_into("<I", buf, 0x01CC, 618)   # espresso
    struct.pack_into("<I", buf, 0x01D0, 1786)  # coffee
    struct.pack_into("<I", buf, 0x01D4, 105)   # americano
    struct.pack_into("<I", buf, 0x01D8, 541)   # cappuccino
    struct.pack_into("<I", buf, 0x01DC, 208)   # latte_macchiato
    struct.pack_into("<I", buf, 0x01E0, 260)   # warm_milk
    struct.pack_into("<I", buf, 0x01E4, 25)    # hot_water
    struct.pack_into("<I", buf, 0x01E8, 1360)  # my_coffee
    struct.pack_into("<I", buf, 0x01EC, 992)   # steam
    struct.pack_into("<I", buf, 0x01F0, 22)    # ground_coffee
    struct.pack_into("<I", buf, 0x01F4, 3205)  # 1-cup
    struct.pack_into("<I", buf, 0x01F8, 19)    # 2-cup
    struct.pack_into("<I", buf, 0x01FC, 3265)  # total
    struct.pack_into("<I", buf, 0x0200, 21)    # times_cleaned
    struct.pack_into("<I", buf, 0x0204, 18)    # frother_cleanings
    struct.pack_into("<I", buf, 0x0208, 2717)  # times_flushed
    struct.pack_into("<I", buf, 0x020C, 3130)  # frother_rinses
    struct.pack_into("<I", buf, 0x0210, 0)     # filter_rinses
    struct.pack_into("<I", buf, 0x0214, 4)     # filter_replacements
    struct.pack_into("<I", buf, 0x0218, 14)    # times_decalcified
    buf[0x021C] = 0   # no_heat
    buf[0x021D] = 0   # ntc
    buf[0x021E] = 17  # brew_unit
    buf[0x021F] = 0   # motor_valve
    buf[0x0220] = 0   # system
    buf[0x0222] = 0   # Entkalken_Notwendig
    struct.pack_into("<I", buf, 0x0224, 23485)  # ~15.25% of 154000
    buf[0x022C] = 0   # Reinigen_Notwendig
    struct.pack_into("<H", buf, 0x022E, 7)      # 7 * 0.5 = 3.5%
    return {p: bytes(buf[p * 256 : (p + 1) * 256]) for p in range(5)}


class TestNivonaSerialCatalog(unittest.TestCase):
    def test_normalize_nivona_family_id(self) -> None:
        self.assertEqual(normalize_nivona_family_id("EF709"), "0709")
        self.assertEqual(normalize_nivona_family_id("709"), "0709")
        self.assertEqual(normalize_nivona_family_id("0709"), "0709")
        self.assertEqual(normalize_nivona_family_id("EF1187"), "1187")
        self.assertEqual(normalize_nivona_family_id(""), "")

    def test_parse_nivona_error_log_struct(self) -> None:
        rec_old = struct.pack("<HHBBBBBB", 8, 42, 10, 5, 25, 9, 15, 0)
        rec_new = struct.pack("<HHBBBBBB", 5, 110, 30, 12, 26, 14, 42, 5)
        sentinel = struct.pack("<HHBBBBBB", 0, 0, 0, 0, 0, 0, 0, 0)
        entries = parse_nivona_error_log_struct(rec_old + rec_new + sentinel)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["error_id"], 5)
        self.assertEqual(entries[0]["timestamp"], "2026-12-30 14:42:05")
        self.assertEqual(entries[1]["error_id"], 8)
        self.assertEqual(entries[1]["timestamp"], "2025-05-10 09:15:00")

    def test_nivona_serial_readonly_blocks_mode_and_write_commands(self) -> None:
        drv = NivonaDriver()
        conn = MockNivonaSerialBenchConn(b"0709A014A06", b"NICR-820-CE----", b"SIM-RANDOM-000000000", {})
        for forbidden in ("STS", "STR", "STD 1", "STK 1", "STF 1", "STO 1", "SMO 1 1", "SMT 900", "SEW 0", "SEY", "SB"):
            with self.assertRaises(ValueError):
                drv.nivona_query_readonly(conn, forbidden)

    def test_nicr820_ef709_catalog_telemetry_and_live_sensors(self) -> None:
        profile = get_nivona_family_profile("0709", "A014A06")
        if profile is None:
            self.skipTest("Dev-only nivona_serial_catalog.json absent in sanitized public tree")

        pages = _make_nicr820_eeprom_pages()
        conn = MockNivonaSerialBenchConn(
            program_version=b"0709A014A06",
            ident_str=b"NICR-820-CE----",
            serial_str=b"SIM-RANDOM-820000000",
            eeprom_pages=pages,
            analog_map={
                1: 983,    # 98.3 °C NTC
                3: 937,    # 937 mA brew unit motor current
                5: 64,     # 64 ml live flow volume
                7: 180,    # 180 ml/min -> 3.0 ml/s
                10: 5010,  # 5.01 V
                11: 22100, # 22.10 V
                12: 4990,  # 4.99 V Power Board 5V (NOT Mains AC on EF709!)
            },
            digital_map={
                3: 1,
                7: 1,
                8: 1,
                9: 1,
                10: 1,
                11: 1,
                12: 1,
                16: 1,
                17: 1,
                18: 0,
            },
        )
        drv = NivonaDriver()
        tel = drv.read_telemetry(conn)

        self.assertEqual(tel.vendor, "Nivona")
        self.assertIn("820", tel.model)
        bev_by_code = {b.code: b.count for b in tel.beverages}
        self.assertEqual(bev_by_code["espresso"], 618)
        self.assertEqual(bev_by_code["coffee"], 1786)
        self.assertEqual(bev_by_code["cappuccino"], 541)
        self.assertEqual(bev_by_code["my_coffee"], 1360)
        self.assertEqual(tel.error_counters["Brew Unit Faults"], 17)
        self.assertAlmostEqual(tel.operational_metrics["descale_pct"], 15.2, delta=0.1)
        self.assertAlmostEqual(tel.operational_metrics["clean_bu_pct"], 3.5, delta=0.1)

        sensors_by_id = {s["id"]: s for s in tel.sensors}
        self.assertEqual(sensors_by_id["heater_coffee"]["value"], 98.3)
        self.assertEqual(sensors_by_id["bu_current"]["value"], 937)
        self.assertEqual(sensors_by_id["flow_volume"]["value"], 64)
        self.assertIn("rail_niso_5v", sensors_by_id)
        self.assertNotIn("mains_ac", sensors_by_id)
        self.assertTrue(tel.raw_telemetry["capabilities"]["has_flowmeter"])
        self.assertEqual(tel.raw_telemetry["telemetry"]["flow_volume_ml"], 64.0)

    def test_nicr790c_live_sensors_and_tristate_tray(self) -> None:
        """Verify EF253 (NICR-790C) live sensors (tb_power, dual 3.3V rails, flow) and SMI(7)=2."""
        profile = get_nivona_family_profile("0253C025A25")
        if profile is None:
            self.skipTest("Dev-only nivona_serial_catalog.json absent in sanitized public tree")

        conn = MockNivonaSerialBenchConn(
            program_version=b"0253C025A25",
            ident_str=b"NICR-790C-CE---",
            serial_str=b"SIM-RANDOM-790000000",
            eeprom_pages={p: bytes(256) for p in range(6)},
            analog_map={
                1: 961,     # 96.1 °C Coffee Thermoblock
                3: 966,     # 966 mA Brew Unit motor current
                5: 80,      # 80 ml live flow volume
                7: 344,     # 344 ml/min -> 5.73 ml/s
                8: 3270,    # 3.27 V Display 3.3V rail
                9: 3297,    # 3.30 V Mainboard 3.3V rail
                10: 5021,   # 5.02 V Logic 5V rail
                11: 23001,  # 23.00 V Actuator 24V bus
                12: 226,    # 226 V Mains AC
                20: 100,    # 100 % Thermoblock Heater Power
            },
            digital_map={
                3: 1,       # BU safety OK
                7: 2,       # Drip tray non-zero multi-state value observed live during brew
                8: 1,       # Tray not full
                9: 1,       # Powder lid closed
                11: 1,      # Water tank OK
                17: 1,      # Pump active
                18: 0,      # Grinder idle
            },
        )
        drv = NivonaDriver()
        drv.probe(conn)
        live = drv.read_live_sensors(conn, fast_poll=False)
        self.assertEqual(live["readiness"], "Ready")
        sensors_by_id = {s["id"]: s for s in live["sensors"]}
        self.assertEqual(sensors_by_id["heater_coffee"]["value"], 96.1)
        self.assertEqual(sensors_by_id["tb_power"]["value"], 100)
        self.assertEqual(sensors_by_id["tb_power"]["unit"], "%")
        self.assertEqual(sensors_by_id["bu_current"]["value"], 966)
        self.assertEqual(sensors_by_id["flow_volume"]["value"], 80)
        self.assertAlmostEqual(live["telemetry"]["flow_rate_ml_s"], 5.73, delta=0.02)
        self.assertIn("rail_display_3v", sensors_by_id)
        self.assertIn("rail_main_3v", sensors_by_id)
        self.assertTrue(sensors_by_id["rail_display_3v"]["ok"])
        self.assertTrue(sensors_by_id["rail_main_3v"]["ok"])
        self.assertEqual(sensors_by_id["mains_ac"]["value"], 226)
        switches_by_id = {sw["id"]: sw for sw in live["switches"]}
        self.assertTrue(switches_by_id["drip_tray"]["ok"])
        self.assertEqual(switches_by_id["drip_tray"]["badge"], "OK")

    def test_nivona_serial_catalog_public_fallback_without_json(self) -> None:
        """Verify NivonaDriver still probes and reads EF573 cleanly when nivona_serial_catalog.json is absent."""
        prev = niv_mod._NIVONA_SERIAL_CATALOG_CACHE
        try:
            niv_mod._NIVONA_SERIAL_CATALOG_CACHE = {}
            block1 = bytearray(256)
            struct.pack_into("<I", block1, 0x6C, 123)  # EF573 espresso
            conn = MockNivonaSerialBenchConn(
                program_version=b"0573D022D12",
                ident_str=b"NICR-758-CE----",
                serial_str=b"SIM-RANDOM-758000000",
                eeprom_pages={1: bytes(block1)},
                analog_map={1: 915, 10: 5000, 11: 24000, 12: 230},
                digital_map={3: 1, 7: 1, 9: 1, 11: 1},
            )
            drv = NivonaDriver()
            tel = drv.read_telemetry(conn)
            bev_by_code = {b.code: b.count for b in tel.beverages}
            self.assertEqual(bev_by_code["espresso"], 123)
            sensors_by_id = {s["id"]: s for s in tel.sensors}
            self.assertEqual(sensors_by_id["heater_coffee"]["value"], 91.5)
            self.assertEqual(sensors_by_id["mains_ac"]["value"], 230)
        finally:
            niv_mod._NIVONA_SERIAL_CATALOG_CACHE = prev


if __name__ == "__main__":
    unittest.main()
