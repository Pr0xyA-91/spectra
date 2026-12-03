#!/usr/bin/env python3
"""
Regression tests for a frozen desktop app on Windows (Jura GIGA 6 over FTDI on COM3).

The UI auto-selected the first port, "COM4 (Standard Serial over Bluetooth link)".
pyserial writes to an unconnected Bluetooth COM port never complete when no
write_timeout is set, so the first /api/sensors poll blocked forever while holding
the web session lock; interrogation of COM3 then queued behind it (stuck at 92%,
no TX/RX on the adapter).
"""

import threading
import time
import unittest
from unittest import mock

import serial_io

# Port list reported by the affected machine.
REPORTED_WINDOWS_PORTS = [
    ("COM4", "Standard Serial over Bluetooth link (COM4)"),
    ("COM5", "Standard Serial over Bluetooth link (COM5)"),
    ("COM8", "Intel(R) Active Management Technology - SOL (COM8)"),
    ("COM3", "USB Serial Port (COM3)"),
]


class _StalledBluetoothSerial:
    """pyserial stand-in for an unconnected Bluetooth COM port: write() never completes
    without a write_timeout, and raises SerialTimeoutException once one is set."""

    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.baudrate = kwargs.get("baudrate", 9600)
        self.timeout = kwargs.get("timeout")
        self.write_timeout = kwargs.get("write_timeout")
        self.is_open = True
        _StalledBluetoothSerial.instances.append(self)

    def write(self, data):
        if self.write_timeout is None:
            threading.Event().wait()  # never returns
        time.sleep(min(self.write_timeout, 0.05))
        raise serial_io.serial.SerialTimeoutException("Write timeout")

    def flush(self):
        pass

    def reset_input_buffer(self):
        pass

    def read(self, n):
        return b""

    def close(self):
        self.is_open = False


@unittest.skipUnless(serial_io.HAS_PYSERIAL, "pyserial required")
class TestStalledPortWriteTimeout(unittest.TestCase):

    def test_query_on_stalled_port_returns_instead_of_hanging(self):
        _StalledBluetoothSerial.instances.clear()
        result = {}

        def _query():
            with mock.patch.object(serial_io, "HAS_TERMIOS", False), \
                 mock.patch.object(serial_io.serial, "Serial", _StalledBluetoothSerial), \
                 mock.patch.object(serial_io, "WIRE_FIRST_PROBE_TIMEOUT", 0.2), \
                 mock.patch.dict("os.environ", {"SPECTRA_DISABLE_BUSPIRATE": "1"}):
                conn = serial_io.JuraSerialConnection("COM4")
                result["answer"] = conn.query_ascii("TY:", timeout=0.2)

        t = threading.Thread(target=_query, daemon=True)
        t.start()
        t.join(10.0)
        self.assertFalse(t.is_alive(), "query on a stalled port hung (no write timeout)")
        self.assertIsNone(result["answer"])
        self.assertEqual(
            _StalledBluetoothSerial.instances[0].kwargs.get("write_timeout"),
            serial_io.SERIAL_WRITE_TIMEOUT,
        )

    def test_encrypted_query_on_stalled_port_returns_instead_of_raising(self):
        _StalledBluetoothSerial.instances.clear()
        result = {}

        def _query():
            with mock.patch.object(serial_io, "HAS_TERMIOS", False), \
                 mock.patch.object(serial_io.serial, "Serial", _StalledBluetoothSerial), \
                 mock.patch.dict("os.environ", {"SPECTRA_DISABLE_BUSPIRATE": "1"}):
                conn = serial_io.JuraSerialConnection("COM4")
                result["answer"] = conn.query_encrypted("@T1", timeout=0.2)

        t = threading.Thread(target=_query, daemon=True)
        t.start()
        t.join(10.0)
        self.assertFalse(t.is_alive(), "encrypted query on a stalled port hung")
        self.assertIsNone(result["answer"])

    def test_closed_port_still_rejects_unauthorized_command(self):
        with mock.patch.object(serial_io, "HAS_TERMIOS", False), \
             mock.patch.object(serial_io.serial, "Serial", _StalledBluetoothSerial), \
             mock.patch.dict("os.environ", {"SPECTRA_DISABLE_BUSPIRATE": "1"}):
            conn = serial_io.JuraSerialConnection("COM4")
            conn.close()
            with self.assertRaises(PermissionError):
                conn._query_raw_ascii("AN:01")
            with self.assertRaises(PermissionError):
                conn._query_wire_4to1_ascii("AN:01")
            with self.assertRaises(PermissionError):
                conn._query_encrypted_raw_frame("@TW:0001")


class TestWindowsPortOrdering(unittest.TestCase):

    @unittest.skipUnless(serial_io.HAS_PYSERIAL, "pyserial required")
    def test_usb_adapter_listed_before_bluetooth_and_sol(self):
        fake_ports = [mock.Mock(device=d, description=desc) for d, desc in REPORTED_WINDOWS_PORTS]
        with mock.patch.object(serial_io.sys, "platform", "win32"), \
             mock.patch.object(serial_io, "HAS_PYSERIAL", True), \
             mock.patch.object(serial_io, "HAS_RUST_CORE", False), \
             mock.patch.object(serial_io.serial.tools.list_ports, "comports", return_value=fake_ports):
            ports = serial_io.list_serial_ports()
        real = [p for p in ports if not p.startswith("DEMO")]
        self.assertEqual(real[0], "COM3 (USB Serial Port (COM3))")
        # Unlikely ports keep their relative order at the end.
        self.assertEqual(
            [p.split()[0] for p in real[1:]],
            ["COM4", "COM5", "COM8"],
        )

    def test_rank_classification(self):
        rank = serial_io._windows_port_rank
        self.assertEqual(rank("COM3 (USB Serial Port (COM3))"), 0)
        self.assertEqual(rank("COM7 (USB-SERIAL CH340 (COM7))"), 0)
        self.assertEqual(rank("COM1 (Communications Port (COM1))"), 1)
        self.assertEqual(rank("COM4 (Standard Serial over Bluetooth link (COM4))"), 2)
        self.assertEqual(rank("COM8 (Intel(R) Active Management Technology - SOL (COM8))"), 2)
        self.assertEqual(rank("COM6 (USB Bluetooth Adapter (COM6))"), 2)


if __name__ == "__main__":
    unittest.main()
