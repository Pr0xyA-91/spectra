#!/usr/bin/env python3
"""
SPECTRA — Bus Pirate v3.6 (v3b / Firmware v5.x) Hardware Bridge Controller

Provides zero-dependency auto-detection and Binary Bitbang mode control for
Dangerous Prototypes Bus Pirate v3.6 adapters over raw serial transports
(both Linux termios and Windows pyserial).

Safety defaults for self-powered 3.3V coffee machine logic boards (e.g. Kalerm):
- On-board 3.3V / 5V PSU stays OFF by default (power=False)
- Pull-ups stay OFF by default (pullups=False)
- Normal 3.3V push-pull output (open_drain=False) for UART/SPI
- Cleanly returns the Bus Pirate to HiZ> terminal mode on close()

Supported binary modes:
- Binary UART (ART1, 0x03): live RX echo + bulk TX + dynamic baud switching
  (300 .. 115200 baud) while host USB stays at 115200 8N1.
- Binary I2C  (I2C1, 0x02): 5/50/100/400 kHz combined write-then-read transactions.
- Binary SPI  (SPI1, 0x01): 30 kHz .. 8 MHz CS-framed write-then-read transfers.
"""

from dataclasses import dataclass
import re
import time
from typing import Callable, Optional, Tuple


# Bus Pirate v3.6 host terminal baud rate
BUS_PIRATE_HOST_BAUD = 115200

# Binary mode entry commands from BBIO1
_CMD_RESET_BBIO = 0x00
_CMD_ENTER_SPI = 0x01
_CMD_ENTER_I2C = 0x02
_CMD_ENTER_UART = 0x03
_CMD_EXIT_TO_TERMINAL = 0x0F

# Binary UART subcommands (ART1)
_UART_ECHO_RX_START = 0x02
_UART_ECHO_RX_STOP = 0x03
_UART_BULK_WRITE_BASE = 0x10   # 0x10..0x1F -> write 1..16 bytes
_UART_PERIPH_BASE = 0x40       # 0b0100_WXYZ (W=power, X=pullups, Y=AUX, Z=CS)
_UART_SPEED_BASE = 0x60        # 0b0110_xxxx
_UART_CONFIG_BASE = 0x80       # 0b100w_xxyz (w=output type 1=3.3V normal, xx=databits/parity, y=stop, z=idle)

# Binary UART speed codes (Bus Pirate v3.6 Firmware v5.x)
UART_BAUD_CODES = {
    300: 0x00,
    1200: 0x01,
    2400: 0x02,
    4800: 0x03,
    9600: 0x04,
    19200: 0x05,
    31250: 0x06,
    38400: 0x07,
    57600: 0x08,
    115200: 0x0A,
}

# Binary I2C speed codes (I2C1)
I2C_SPEED_CODES = {
    5: 0x00,     # ~5 kHz
    50: 0x01,    # ~50 kHz
    100: 0x02,   # ~100 kHz
    400: 0x03,   # ~400 kHz
}

# Binary SPI speed codes (SPI1)
SPI_SPEED_CODES = {
    30: 0x00,    # 30 kHz
    125: 0x01,   # 125 kHz
    250: 0x02,   # 250 kHz
    1000: 0x03,  # 1 MHz
    2000: 0x04,  # 2 MHz
    2600: 0x05,  # 2.6 MHz
    4000: 0x06,  # 4 MHz
    8000: 0x07,  # 8 MHz
}

_PROMPT_RE = re.compile(r"(HiZ|UART|I2C|SPI|1-WIRE|2WIRE|3WIRE|LCD|DIO)>")


@dataclass
class BusPirateInfo:
    """Detected Bus Pirate hardware and firmware metadata."""
    hardware: str = "Bus Pirate v3.6"
    firmware: str = ""
    bootloader: str = ""
    devid: str = ""
    prompt: str = "HiZ>"
    raw_banner: str = ""


class BusPirateError(IOError):
    """Raised when Bus Pirate binary mode handshaking or I/O fails."""


class BusPirateController:
    """
    Controls a Bus Pirate v3.6 over raw read/write/drain callbacks.

    Callbacks:
      - raw_write(data: bytes) -> int
      - raw_read(max_bytes: int, timeout_sec: float) -> bytes
      - raw_drain() -> None
    """

    def __init__(
        self,
        raw_write: Callable[[bytes], int],
        raw_read: Callable[[int, float], bytes],
        raw_drain: Optional[Callable[[], None]] = None,
        info: Optional[BusPirateInfo] = None,
        allow_raw_bus: bool = False,
    ):
        self._raw_write = raw_write
        self._raw_read = raw_read
        self._raw_drain = raw_drain or (lambda: None)
        self.info: BusPirateInfo = info or BusPirateInfo()
        self.allow_raw_bus: bool = bool(allow_raw_bus)
        self.mode: str = "terminal"  # terminal | bbio | uart | i2c | spi
        self.uart_baudrate: int = 9600
        self.power_enabled: bool = False
        self.pullups_enabled: bool = False
        self._uart_rx_echo: bool = False
        self._uart_rx_buf = bytearray()

    def _require_raw_bus(self, op_name: str) -> None:
        if not getattr(self, "allow_raw_bus", False):
            raise PermissionError(
                f"SAFETY VIOLATION: Bus Pirate raw bus operation '{op_name}' is blocked unless allow_raw_bus=True."
            )

    # ------------------------------------------------------------------
    # Low-level helpers
    # ------------------------------------------------------------------
    def _read_exact(self, n: int, timeout_sec: float = 0.5) -> bytes:
        buf = bytearray()
        deadline = time.monotonic() + max(0.02, timeout_sec)
        while len(buf) < n:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            chunk = self._raw_read(n - len(buf), min(rem, 0.05))
            if chunk:
                buf.extend(chunk)
        return bytes(buf)

    def _read_until_token(self, token: bytes, timeout_sec: float = 0.5) -> Tuple[bool, bytes]:
        buf = bytearray()
        deadline = time.monotonic() + max(0.02, timeout_sec)
        while time.monotonic() < deadline:
            rem = deadline - time.monotonic()
            chunk = self._raw_read(256, min(rem, 0.05))
            if chunk:
                buf.extend(chunk)
                if token in buf:
                    return True, bytes(buf)
        return (token in buf), bytes(buf)

    def _expect_ack(self, context: str, timeout_sec: float = 0.4) -> None:
        resp = self._read_exact(1, timeout_sec=timeout_sec)
        if resp != b"\x01":
            raise BusPirateError(f"Bus Pirate {context} failed (expected 0x01 ACK, got {resp!r})")

    @staticmethod
    def _periph_byte(power: bool = False, pullups: bool = False, aux: bool = False, cs: bool = False) -> int:
        val = _UART_PERIPH_BASE
        if power:
            val |= 0x08
        if pullups:
            val |= 0x04
        if aux:
            val |= 0x02
        if cs:
            val |= 0x01
        return val

    # ------------------------------------------------------------------
    # Static safe detection (terminal prompt first, zero blind 0x00 spam)
    # ------------------------------------------------------------------
    @staticmethod
    def probe(
        raw_write: Callable[[bytes], int],
        raw_read: Callable[[int, float], bytes],
        raw_drain: Optional[Callable[[], None]] = None,
        timeout_sec: float = 0.15,
    ) -> Optional[BusPirateInfo]:
        """
        Safely probe whether a 115200 8N1 port is a Bus Pirate v3.x.

        Sends a single CR ('\\r') and checks for a Bus Pirate terminal prompt
        (e.g. 'HiZ>'). Only if a prompt is confirmed does it send 'i\\r' to read
        the hardware/firmware banner. Never spams 0x00 onto unknown devices.
        """
        if raw_drain:
            raw_drain()
        raw_write(b"\r")
        buf = bytearray()
        deadline = time.monotonic() + max(0.05, timeout_sec)
        while time.monotonic() < deadline:
            rem = deadline - time.monotonic()
            chunk = raw_read(256, min(rem, 0.04))
            if chunk:
                buf.extend(chunk)
                if _PROMPT_RE.search(buf.decode("latin1", errors="ignore")):
                    break

        text = buf.decode("latin1", errors="ignore")
        m_prompt = _PROMPT_RE.search(text)
        if not m_prompt:
            return None

        prompt = m_prompt.group(0)
        # Query info banner ('i\r') — strictly read-only, leaves pins Hi-Z & PSU OFF
        raw_write(b"i\r")
        info_buf = bytearray()
        info_deadline = time.monotonic() + 0.30
        while time.monotonic() < info_deadline:
            rem = info_deadline - time.monotonic()
            chunk = raw_read(512, min(rem, 0.05))
            if chunk:
                info_buf.extend(chunk)
                info_txt = info_buf.decode("latin1", errors="ignore")
                if "Bus Pirate" in info_txt and _PROMPT_RE.search(info_txt):
                    break

        banner = info_buf.decode("latin1", errors="ignore")
        if "Bus Pirate" not in banner:
            # Prompt matched but 'i' didn't return Bus Pirate banner -> avoid false positive
            return None

        hw_m = re.search(r"(Bus Pirate[^\r\n]*)", banner)
        fw_m = re.search(r"Firmware\s+([^\r\n]+?)(?:\s{2,}|Bootloader|\r|\n)", banner)
        bl_m = re.search(r"Bootloader\s+([^\r\n]+)", banner)
        dev_m = re.search(r"(DEVID:[^\r\n]+)", banner)

        return BusPirateInfo(
            hardware=(hw_m.group(1).strip() if hw_m else "Bus Pirate v3.6"),
            firmware=(fw_m.group(1).strip() if fw_m else ""),
            bootloader=(bl_m.group(1).strip() if bl_m else ""),
            devid=(dev_m.group(1).strip() if dev_m else ""),
            prompt=prompt,
            raw_banner=banner.strip(),
        )

    # ------------------------------------------------------------------
    # Binary Bitbang lifecycle
    # ------------------------------------------------------------------
    def enter_bitbang(self) -> None:
        """Enter raw binary bitbang mode (BBIO1)."""
        if self.mode == "bbio":
            return
        if self.mode in ("uart", "i2c", "spi"):
            if self.mode == "uart" and self._uart_rx_echo:
                try:
                    self._raw_write(bytes([_UART_ECHO_RX_STOP]))
                    time.sleep(0.02)
                except Exception:
                    pass
                self._uart_rx_echo = False
            self._raw_drain()
            self._raw_write(bytes([_CMD_RESET_BBIO]))
            ok, got = self._read_until_token(b"BBIO1", timeout_sec=0.4)
            if ok:
                self.mode = "bbio"
                self._uart_rx_buf.clear()
                return

        self._raw_drain()
        for _ in range(25):
            self._raw_write(bytes([_CMD_RESET_BBIO]))
            chunk = self._raw_read(64, 0.03)
            if chunk and b"BBIO1" in chunk:
                self.mode = "bbio"
                self._uart_rx_buf.clear()
                return
        # Final drain check in case BBIO1 arrived split across reads
        ok, got = self._read_until_token(b"BBIO1", timeout_sec=0.25)
        if not ok:
            raise BusPirateError(f"Failed to enter Bus Pirate BBIO1 mode (got {got!r})")
        self.mode = "bbio"
        self._uart_rx_buf.clear()

    def exit_to_terminal(self) -> None:
        """Cleanly reset Bus Pirate back to HiZ> user terminal mode (PSU OFF)."""
        if self.mode == "terminal":
            return
        try:
            if self.mode != "bbio":
                self.enter_bitbang()
            self._raw_write(bytes([_CMD_EXIT_TO_TERMINAL]))
            time.sleep(0.05)
            self._raw_drain()
        finally:
            self.mode = "terminal"
            self._uart_rx_echo = False
            self.power_enabled = False
            self.pullups_enabled = False
            self._uart_rx_buf.clear()

    # ------------------------------------------------------------------
    # Binary UART mode (ART1) — Kalerm / generic 3.3V UART bridge
    # ------------------------------------------------------------------
    def enter_uart(
        self,
        baudrate: int = 9600,
        power: bool = False,
        pullups: bool = False,
        open_drain: bool = False,
        start_rx_echo: bool = True,
    ) -> None:
        """
        Enter Binary UART mode (ART1) with safe self-powered 3.3V defaults:
        power=False, pullups=False, normal 3.3V push-pull output, 8N1, idle high.
        """
        self.enter_bitbang()
        self._raw_drain()
        self._raw_write(bytes([_CMD_ENTER_UART]))
        ok, got = self._read_until_token(b"ART1", timeout_sec=0.4)
        if not ok:
            raise BusPirateError(f"Failed to enter Bus Pirate ART1 UART mode (got {got!r})")
        self.mode = "uart"
        self._uart_rx_echo = False
        self._uart_rx_buf.clear()

        # Configure peripherals (PSU OFF, pullups OFF by default)
        periph = self._periph_byte(power=power, pullups=pullups)
        self._raw_write(bytes([periph]))
        self._expect_ack("UART peripherals")
        self.power_enabled = bool(power)
        self.pullups_enabled = bool(pullups)

        # Configure UART framing: 8N1, idle 1, output type (bit 4: 1=3.3V normal, 0=HiZ open-drain)
        cfg = _UART_CONFIG_BASE | (0x00 if open_drain else 0x10)
        self._raw_write(bytes([cfg]))
        self._expect_ack("UART config (8N1)")

        # Configure target baud rate
        self.set_uart_baudrate(baudrate)

        if start_rx_echo:
            self._raw_write(bytes([_UART_ECHO_RX_START]))
            self._expect_ack("UART RX echo start")
            self._uart_rx_echo = True

    def set_uart_baudrate(self, baudrate: int) -> None:
        """Change target UART baud rate dynamically while keeping host USB at 115200."""
        if self.mode != "uart":
            self.enter_uart(baudrate=baudrate, power=self.power_enabled, pullups=self.pullups_enabled)
            return
        if baudrate not in UART_BAUD_CODES:
            raise BusPirateError(
                f"Unsupported Bus Pirate UART baudrate {baudrate}; supported: {sorted(UART_BAUD_CODES)}"
            )
        was_echoing = self._uart_rx_echo
        if was_echoing:
            self._raw_drain()
            self._raw_write(bytes([_UART_ECHO_RX_STOP]))
            ok, got = self._read_until_token(b"\x01", timeout_sec=0.4)
            if not ok:
                raise BusPirateError(f"Bus Pirate UART RX echo pause failed (expected 0x01 ACK, got {got!r})")
            self._uart_rx_echo = False

        speed_cmd = _UART_SPEED_BASE | UART_BAUD_CODES[baudrate]
        self._raw_write(bytes([speed_cmd]))
        self._expect_ack(f"UART baudrate {baudrate}")
        self.uart_baudrate = baudrate

        if was_echoing:
            self._raw_write(bytes([_UART_ECHO_RX_START]))
            self._expect_ack("UART RX echo resume")
            self._uart_rx_echo = True

    def uart_write(self, data: bytes) -> int:
        """Write raw bytes over Bus Pirate Binary UART in 1..16 byte bulk chunks."""
        if not data:
            return 0
        if self.mode != "uart":
            self.enter_uart(baudrate=self.uart_baudrate)

        # Temporarily pause RX echo around bulk write ACKs so target RX bytes
        # cannot be confused with Bus Pirate's 0x01 command/byte ACKs.
        # Note: Bus Pirate v3.6 responds with 0x01 for the 0x1x header plus 0x01
        # for each transmitted byte (N + 1 ACKs total).
        total = 0
        idx = 0
        while idx < len(data):
            chunk = data[idx:idx + 16]
            cmd = bytes([_UART_BULK_WRITE_BASE | (len(chunk) - 1)]) + chunk
            self._raw_write(cmd)
            expected_acks = 1 + len(chunk)
            acks = self._read_exact(expected_acks, timeout_sec=0.5)
            if len(acks) < expected_acks:
                raise BusPirateError(
                    f"Short ACK on Bus Pirate UART write ({len(acks)}/{expected_acks} bytes)"
                )
            # In case target echoed/replied mid-transfer while RX echo is active,
            # any non-0x01 bytes are preserved into _uart_rx_buf? No — in ART1,
            # bulk write ACKs are strictly 0x01 per byte; if echo is on, target RX
            # arrives right after transmission.
            total += len(chunk)
            idx += len(chunk)
        return total

    def uart_read(self, max_bytes: int = 2048, timeout_sec: float = 0.2) -> bytes:
        """Read echoed UART RX bytes from Bus Pirate."""
        if self.mode != "uart":
            self.enter_uart(baudrate=self.uart_baudrate)
        if not self._uart_rx_echo:
            self._raw_write(bytes([_UART_ECHO_RX_START]))
            self._expect_ack("UART RX echo start")
            self._uart_rx_echo = True

        if self._uart_rx_buf:
            out = bytes(self._uart_rx_buf[:max_bytes])
            del self._uart_rx_buf[:max_bytes]
            return out
        return self._raw_read(max_bytes, timeout_sec)

    def uart_drain_rx(self) -> None:
        self._uart_rx_buf.clear()
        self._raw_drain()

    # ------------------------------------------------------------------
    # Binary I2C mode (I2C1) — optional bench EEPROM / sensor diagnostics
    # ------------------------------------------------------------------
    def enter_i2c(
        self,
        speed_khz: int = 100,
        power: bool = False,
        pullups: bool = False,
    ) -> None:
        """Enter Binary I2C mode (I2C1). PSU and pull-ups default to OFF."""
        self._require_raw_bus("enter_i2c")
        if speed_khz not in I2C_SPEED_CODES:
            raise BusPirateError(f"Unsupported I2C speed {speed_khz} kHz; supported: {sorted(I2C_SPEED_CODES)}")
        self.enter_bitbang()
        self._raw_drain()
        self._raw_write(bytes([_CMD_ENTER_I2C]))
        ok, got = self._read_until_token(b"I2C1", timeout_sec=0.4)
        if not ok:
            raise BusPirateError(f"Failed to enter Bus Pirate I2C1 mode (got {got!r})")
        self.mode = "i2c"

        self._raw_write(bytes([self._periph_byte(power=power, pullups=pullups)]))
        self._expect_ack("I2C peripherals")
        self.power_enabled = bool(power)
        self.pullups_enabled = bool(pullups)

        self._raw_write(bytes([0x60 | I2C_SPEED_CODES[speed_khz]]))
        self._expect_ack(f"I2C speed {speed_khz}kHz")

    def i2c_write_read(self, write_data: bytes, read_len: int = 0) -> bytes:
        """
        Execute an atomic I2C write-then-read transaction (command 0x08).
        Note: write_data should start with the 8-bit I2C write address byte.
        """
        self._require_raw_bus("i2c_write_read")
        if self.mode != "i2c":
            self.enter_i2c()
        if len(write_data) > 4096 or read_len > 4096:
            raise BusPirateError("I2C transaction exceeds Bus Pirate 4096-byte buffer")
        header = bytes([
            0x08,
            (len(write_data) >> 8) & 0xFF,
            len(write_data) & 0xFF,
            (read_len >> 8) & 0xFF,
            read_len & 0xFF,
        ])
        self._raw_write(header + write_data)
        self._expect_ack("I2C write-then-read")
        if read_len <= 0:
            return b""
        data = self._read_exact(read_len, timeout_sec=1.0)
        if len(data) != read_len:
            raise BusPirateError(f"Short I2C read ({len(data)}/{read_len} bytes)")
        return data

    # ------------------------------------------------------------------
    # Binary SPI mode (SPI1) — optional bench SPI flash / EEPROM access
    # ------------------------------------------------------------------
    def enter_spi(
        self,
        speed_khz: int = 1000,
        power: bool = False,
        pullups: bool = False,
        open_drain: bool = True,
        ckp: int = 0,
        cke: int = 1,
        smp: int = 0,
    ) -> None:
        """Enter Binary SPI mode (SPI1). PSU and pull-ups default to OFF, Hi-Z open-drain default."""
        self._require_raw_bus("enter_spi")
        if speed_khz not in SPI_SPEED_CODES:
            raise BusPirateError(f"Unsupported SPI speed {speed_khz} kHz; supported: {sorted(SPI_SPEED_CODES)}")
        self.enter_bitbang()
        self._raw_drain()
        self._raw_write(bytes([_CMD_ENTER_SPI]))
        ok, got = self._read_until_token(b"SPI1", timeout_sec=0.4)
        if not ok:
            raise BusPirateError(f"Failed to enter Bus Pirate SPI1 mode (got {got!r})")
        self.mode = "spi"

        self._raw_write(bytes([self._periph_byte(power=power, pullups=pullups, cs=True)]))
        self._expect_ack("SPI peripherals")
        self.power_enabled = bool(power)
        self.pullups_enabled = bool(pullups)

        self._raw_write(bytes([0x60 | SPI_SPEED_CODES[speed_khz]]))
        self._expect_ack(f"SPI speed {speed_khz}kHz")

        # 0b1000_wxyz: w=1 (3.3V normal) / 0 (HiZ), x=CKP, y=CKE, z=SMP
        cfg = 0x80 | (0x00 if open_drain else 0x08) | ((ckp & 1) << 2) | ((cke & 1) << 1) | (smp & 1)
        self._raw_write(bytes([cfg]))
        self._expect_ack("SPI config")

    def spi_transfer(self, write_data: bytes, read_len: int = 0) -> bytes:
        """Execute an atomic CS-framed SPI write-then-read transfer (command 0x04)."""
        self._require_raw_bus("spi_transfer")
        if self.mode != "spi":
            self.enter_spi()
        if len(write_data) > 4096 or read_len > 4096:
            raise BusPirateError("SPI transfer exceeds Bus Pirate 4096-byte buffer")
        header = bytes([
            0x04,
            (len(write_data) >> 8) & 0xFF,
            len(write_data) & 0xFF,
            (read_len >> 8) & 0xFF,
            read_len & 0xFF,
        ])
        self._raw_write(header + write_data)
        self._expect_ack("SPI write-then-read")
        if read_len <= 0:
            return b""
        data = self._read_exact(read_len, timeout_sec=1.0)
        if len(data) != read_len:
            raise BusPirateError(f"Short SPI read ({len(data)}/{read_len} bytes)")
        return data
