#!/usr/bin/env python3
"""
Unit tests for Bus Pirate v3.6 (v3b / Firmware v5.x) auto-detection,
Binary UART / I2C / SPI modes, PSU-off safety defaults, and Kalerm Modbus
multi-baud probing over Bus Pirate.
"""

import struct
import unittest

from bus_pirate import BusPirateController, BusPirateError, UART_BAUD_CODES
from drivers.lamanti_kl.driver import LamantiKLDriver, calculate_modbus_crc


class FakeBusPirateV36:
    """In-memory Bus Pirate v3.6 (Firmware v5.10) protocol simulator."""

    def __init__(self, kalerm_baud: int = 115200):
        self.mode = "terminal"
        self.zero_count = 0
        self.rx_buf = bytearray()
        self.periph_bytes = []
        self.uart_cfg_bytes = []
        self.uart_baud = 9600
        self.uart_rx_echo = False
        self.kalerm_baud = kalerm_baud
        self.i2c_tx_log = []
        self.spi_tx_log = []
        self._pending_bulk = 0
        self._bulk_buf = bytearray()
        self._pending_i2c_hdr = bytearray()
        self._pending_spi_hdr = bytearray()

    def drain(self):
        self.rx_buf.clear()

    def read(self, n: int, timeout: float = 0.1) -> bytes:
        out = bytes(self.rx_buf[:n])
        del self.rx_buf[:n]
        return out

    def write(self, data: bytes) -> int:
        if self.mode == "terminal":
            if data == b"\r":
                self.rx_buf.extend(b"\r\nHiZ>")
                return len(data)
            if data == b"i\r":
                self.rx_buf.extend(
                    b"i\r\nBus Pirate v3b\r\n"
                    b"Firmware v5.10 (r559)  Bootloader v4.4\r\n"
                    b"DEVID:0x0447 REVID:0x3046 (24FJ64GA002 B8)\r\n"
                    b"http://dangerousprototypes.com\r\nHiZ>"
                )
                return len(data)
            for b in data:
                if b == 0x00:
                    self.zero_count += 1
                    if self.zero_count >= 20:
                        self.mode = "bbio"
                        self.zero_count = 0
                        self.rx_buf.extend(b"BBIO1")
                else:
                    self.zero_count = 0
            return len(data)

        if self.mode == "bbio":
            for b in data:
                if b == 0x00:
                    self.rx_buf.extend(b"BBIO1")
                elif b == 0x01:
                    self.mode = "spi"
                    self.rx_buf.extend(b"SPI1")
                elif b == 0x02:
                    self.mode = "i2c"
                    self.rx_buf.extend(b"I2C1")
                elif b == 0x03:
                    self.mode = "uart"
                    self.rx_buf.extend(b"ART1")
                elif b == 0x0F:
                    self.mode = "terminal"
                    self.rx_buf.extend(b"\r\nHiZ>")
            return len(data)

        if self.mode == "uart":
            idx = 0
            while idx < len(data):
                if self._pending_bulk > 0:
                    take = min(self._pending_bulk, len(data) - idx)
                    self._bulk_buf.extend(data[idx:idx + take])
                    self._pending_bulk -= take
                    idx += take
                    self.rx_buf.extend(b"\x01" * take)
                    if self._pending_bulk == 0:
                        self._handle_uart_tx(bytes(self._bulk_buf))
                        self._bulk_buf.clear()
                    continue
                b = data[idx]
                idx += 1
                if b == 0x00:
                    self.mode = "bbio"
                    self.uart_rx_echo = False
                    self.rx_buf.extend(b"BBIO1")
                elif b == 0x02:
                    self.uart_rx_echo = True
                    self.rx_buf.append(0x01)
                elif b == 0x03:
                    self.uart_rx_echo = False
                    self.rx_buf.append(0x01)
                elif 0x10 <= b <= 0x1F:
                    self._pending_bulk = (b & 0x0F) + 1
                    self.rx_buf.append(0x01)
                elif 0x40 <= b <= 0x4F:
                    self.periph_bytes.append(b)
                    self.rx_buf.append(0x01)
                elif 0x60 <= b <= 0x6F:
                    code = b & 0x0F
                    for baud, c in UART_BAUD_CODES.items():
                        if c == code:
                            self.uart_baud = baud
                            break
                    self.rx_buf.append(0x01)
                elif 0x80 <= b <= 0x9F:
                    self.uart_cfg_bytes.append(b)
                    self.rx_buf.append(0x01)
            return len(data)

        if self.mode == "i2c":
            if data == b"\x00":
                self.mode = "bbio"
                self.rx_buf.extend(b"BBIO1")
            elif len(data) == 1 and (0x40 <= data[0] <= 0x4F or 0x60 <= data[0] <= 0x6F):
                if 0x40 <= data[0] <= 0x4F:
                    self.periph_bytes.append(data[0])
                self.rx_buf.append(0x01)
            elif data[0] == 0x08 and len(data) >= 5:
                wlen = (data[1] << 8) | data[2]
                rlen = (data[3] << 8) | data[4]
                self.i2c_tx_log.append((data[5:5 + wlen], rlen))
                self.rx_buf.append(0x01)
                self.rx_buf.extend(bytes([0xA0 + (i & 0x0F) for i in range(rlen)]))
            return len(data)

        if self.mode == "spi":
            if data == b"\x00":
                self.mode = "bbio"
                self.rx_buf.extend(b"BBIO1")
            elif len(data) == 1 and (0x40 <= data[0] <= 0x4F or 0x60 <= data[0] <= 0x6F or 0x80 <= data[0] <= 0x8F):
                if 0x40 <= data[0] <= 0x4F:
                    self.periph_bytes.append(data[0])
                self.rx_buf.append(0x01)
            elif data[0] == 0x04 and len(data) >= 5:
                wlen = (data[1] << 8) | data[2]
                rlen = (data[3] << 8) | data[4]
                self.spi_tx_log.append((data[5:5 + wlen], rlen))
                self.rx_buf.append(0x01)
                self.rx_buf.extend(bytes([0x50 + (i & 0x0F) for i in range(rlen)]))
            return len(data)

        return len(data)

    def _handle_uart_tx(self, payload: bytes):
        # Simulate a Kalerm Modbus RTU slave responding only at self.kalerm_baud
        if not self.uart_rx_echo or self.uart_baud != self.kalerm_baud:
            return
        if len(payload) == 8 and payload[0] == 0x01 and payload[1] == 0x04:
            reg_count = struct.unpack(">H", payload[4:6])[0]
            body = struct.pack(">BBB", 0x01, 0x04, reg_count * 2) + (b"\x00\x03" * reg_count)
            self.rx_buf.extend(body + calculate_modbus_crc(body))


class TestBusPirateV36(unittest.TestCase):
    def test_probe_detects_v36_and_parses_banner(self):
        fake = FakeBusPirateV36()
        info = BusPirateController.probe(fake.write, fake.read, fake.drain, timeout_sec=0.1)
        self.assertIsNotNone(info)
        self.assertEqual(info.hardware, "Bus Pirate v3b")
        self.assertIn("v5.10", info.firmware)
        self.assertEqual(info.prompt, "HiZ>")

    def test_probe_rejects_non_bus_pirate_without_zero_spam(self):
        writes = []

        def w(data):
            writes.append(data)
            return len(data)

        info = BusPirateController.probe(w, lambda n, t: b"", lambda: None, timeout_sec=0.05)
        self.assertIsNone(info)
        self.assertEqual(writes, [b"\r"])

    def test_uart_defaults_psu_off_3v3_normal_and_clean_exit(self):
        fake = FakeBusPirateV36(kalerm_baud=115200)
        bp = BusPirateController(fake.write, fake.read, fake.drain)
        bp.enter_uart(baudrate=9600)
        self.assertEqual(bp.mode, "uart")
        self.assertFalse(bp.power_enabled)
        self.assertFalse(bp.pullups_enabled)
        # PSU bit (0x08) and pullup bit (0x04) must be 0
        self.assertEqual(fake.periph_bytes[-1], 0x40)
        # 3.3V normal output (bit 4 = 1), 8N1, idle 1 -> 0x90
        self.assertEqual(fake.uart_cfg_bytes[-1], 0x90)
        self.assertEqual(fake.uart_baud, 9600)

        # Dynamic baud switch to 115200 without leaving UART mode
        bp.set_uart_baudrate(115200)
        self.assertEqual(fake.uart_baud, 115200)

        # Clean exit returns to HiZ> terminal
        bp.exit_to_terminal()
        self.assertEqual(bp.mode, "terminal")
        self.assertEqual(fake.mode, "terminal")

    def test_kalerm_driver_auto_probes_baud_over_bus_pirate(self):
        fake = FakeBusPirateV36(kalerm_baud=115200)
        bp = BusPirateController(fake.write, fake.read, fake.drain)
        bp.enter_uart(baudrate=9600)

        class ConnWrapper:
            is_demo = False
            baudrate = 9600

            def set_baudrate(self, b):
                self.baudrate = b
                bp.set_uart_baudrate(b)

            def drain_rx(self):
                bp.uart_drain_rx()

            def write(self, data):
                return bp.uart_write(data)

            def read(self, n, timeout_sec=0.2):
                return bp.uart_read(n, timeout_sec)

        driver = LamantiKLDriver()
        ident = driver.probe(ConnWrapper())
        self.assertIsNotNone(ident)
        self.assertEqual(ident.vendor, "Lamanti-KL")
        self.assertIn("115200", ident.protocol_name)
        bp.exit_to_terminal()

    def test_i2c_and_spi_binary_modes_psu_off_by_default(self):
        fake = FakeBusPirateV36()
        bp = BusPirateController(fake.write, fake.read, fake.drain, allow_raw_bus=True)

        bp.enter_i2c(speed_khz=100)
        self.assertEqual(bp.mode, "i2c")
        self.assertEqual(fake.periph_bytes[-1] & 0x0C, 0x00)  # PSU OFF, pullups OFF
        rx_i2c = bp.i2c_write_read(b"\xA0\x00", read_len=4)
        self.assertEqual(rx_i2c, b"\xA0\xA1\xA2\xA3")

        bp.enter_spi(speed_khz=1000)
        self.assertEqual(bp.mode, "spi")
        self.assertEqual(fake.periph_bytes[-1] & 0x0C, 0x00)  # PSU OFF, pullups OFF
        rx_spi = bp.spi_transfer(b"\x9F", read_len=3)
        self.assertEqual(rx_spi, b"\x50\x51\x52")

        bp.exit_to_terminal()
        self.assertEqual(fake.mode, "terminal")

    def test_raw_i2c_and_spi_blocked_by_default_and_spi_open_drain_default(self):
        fake = FakeBusPirateV36()
        bp = BusPirateController(fake.write, fake.read, fake.drain)
        for fn in (
            lambda: bp.enter_i2c(),
            lambda: bp.i2c_write_read(b"\xA0\x00", read_len=1),
            lambda: bp.enter_spi(),
            lambda: bp.spi_transfer(b"\x9F", read_len=1),
        ):
            with self.assertRaises(PermissionError):
                fn()

        # Verify enter_spi defaults to open_drain=True (bit 3 = 0 -> 0x82 with default cke=1)
        spi_cfg_writes = []
        fake2 = FakeBusPirateV36()
        orig_w = fake2.write

        def capture_w(data):
            if fake2.mode == "spi" and len(data) == 1 and (0x80 <= data[0] <= 0x8F):
                spi_cfg_writes.append(data[0])
            return orig_w(data)

        bp2 = BusPirateController(capture_w, fake2.read, fake2.drain, allow_raw_bus=True)
        bp2.enter_spi(speed_khz=1000)
        self.assertEqual(spi_cfg_writes[-1] & 0x08, 0x00)

    def test_unsupported_baudrate_raises(self):
        fake = FakeBusPirateV36()
        bp = BusPirateController(fake.write, fake.read, fake.drain)
        bp.enter_uart(baudrate=9600)
        with self.assertRaises(BusPirateError):
            bp.set_uart_baudrate(12345)


if __name__ == "__main__":
    unittest.main()
