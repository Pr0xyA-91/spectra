# SPECTRA — Hardware Interfacing & Wire Protocols

---

## 1. Physical Hardware Interfaces & Link Characteristics

SPECTRA interfaces with appliance logic boards across four physical/wireless media:

1. **Optical Infrared Transceiver (`9600 8N1`)**: Legacy and classic Jura appliances use an IR LED + phototransistor behind the front service door to isolate user electronics from humid or non-isolated internals. SPECTRA strips half-duplex optical loopback echoes (`crates/spectra-core` / `serial_io.py`) and enforces `30 ms` to `50 ms` inter-frame recovery delays (with `8 ms` / `16 ms` byte pacing where required) so phototransistors do not saturate.
2. **Galvanic 5V TTL UART / RJ12 (`9600` / `38400` / `115200 8N1`)**: Used for direct Jura service headers, Nivona RJ12 diagnostic jacks, and commercial Kalerm/Jetinno IO boards. Requires an **ADuM3160 / ADuM4160 USB galvanic isolator** when connecting directly to non-isolated appliance logic boards.
3. **Bluetooth Low Energy (BLE GATT via `bleak`)**: Used for Jura Smart Connect (`BlueFrog` / `TT214H`) dongles and Nivona CafeRomatica / NIVO BLE modules.
4. **Android ADB Loopback Bridge (`crates/spectra-hal/src/adb.rs`)**: Forwards UART streams from `/dev/ttyS*` on Android-backed Kalerm HMI panels over loopback ADB.

---

## 2. Jura Protocol Mode A: Top-Tronic Plain-ASCII Protocol

Top-Tronic Plain-ASCII is the standard diagnostic protocol for classic Jura appliances (IMPRESSA C, E, F, J, S, X, Z lines and early ENA series).

### 8-Bit vs. 16-Bit EEPROM Addressing

```mermaid
flowchart TD
    Detect["Probe Machine Type (TY:)"] --> CheckEF{"Evaluate MCU EF Code & Profile"}
    
    CheckEF -->|"8-Bit Architecture (256 Words)<br/>address_width = 2"| TwoDigit["2-Digit Hex Addressing Mode"]
    CheckEF -->|"16-Bit Architecture (512 Words)<br/>address_width = 4"| FourDigit["4-Digit Hex Addressing Mode"]
    
    TwoDigit --> Cmd2["Use 2-Digit Commands:<br/>RT:00 .. RT:F0 (16 Blocks)<br/>RE:30, RE:31, RE:32, RE:E0"]
    FourDigit --> Cmd4["Use 4-Digit Commands:<br/>RT:0000 .. RT:01F0 (32 Blocks)<br/>RE:0030, RE:0031, RE:0032"]
```

* **8-Bit EEPROM (`address_width = 2`)**: 256 words (`0x00`–`0xFF`), 16 blocks (`RT:00`..`RT:F0`) of 16 words. The MCU UART parser reads only the first 2 hex digits after `RE:`/`RT:` (sending `RE:0030` would erroneously read `0x00`). Applies to `EF509M`, `EF511`, `EF511M`, `EF527M`, `EF631D`, `EF632D`, `EF642M`/`D`, `EF643D`, `EF644D`, and legacy masks (`EPSILON`, `IOTA`, `UFO`, `E90`, `ALPHAM`, `C1300`, `E1300`, `E100`).
* **16-Bit EEPROM (`address_width = 4`)**: 512 words (`0x0000`–`0x01FF`), 32 blocks (`RT:0000`..`RT:01F0`) of 16 words. Applies to `EF518M`, `EF520M`, `EF521M`, `EF523M`, `EF536M`, `EF540M`, `EF708`, etc.

### Master ASCII Command Reference

| Command | Description | Example Query | Example Response |
| :--- | :--- | :--- | :--- |
| **`TY:`** | Query Main Logic Board firmware & MCU code | `TY:\r\n` | `ty:EF642M V01.12\r\n` |
| **`TY$:`** | Query Display Sub-Bus MCU firmware | `TY$:\r\n` | `ty$:EF642D V01.04\r\n` |
| **`TL:` / `TL$:`** | Query Main / Display bootloader version | `TL:\r\n` | `tl:Loader V3.0\r\n` |
| **`CS$:`** | Query Display Sub-Bus checksum / status | `CS$:\r\n` | `cs$:0000\r\n` |
| **`IC:`** | Query electrical power rating | `IC:\r\n` | `ic:230V 50Hz\r\n` |
| **`RT:<BLK>`** | Read 16-word EEPROM block (64 hex chars) | `RT:30\r\n` | `rt:07DD000426B9...\r\n` |
| **`RE:<ADDR>`** | Read single 16-bit EEPROM word (4 hex chars) | `RE:30\r\n` | `re:07DD\r\n` |
| **`HZ:`** | Read live digital & analog telemetry | `HZ:\r\n` | `hz:010001100000,027E,00E2...\r\n` |
| **`AS:`** | Interrogate optical bean hopper sensor ADC | `AS:\r\n` | `as:077206400000,077206A90001\r\n` |

### `HZ:` Live Telemetry Packet (10 Comma-Separated Fields)

```
hz: [0]TriacsState, [1]FlowRate, [2]CoffeeNTC, [3]Pulses, [4]EncoderPos, [5]SteamNTC, [6]ValveState, [7]AuxBits, [8]Keypad, [9]ErrorCode
```

* **`[0]` Power Triacs & State** (hex bitfield): Pump, grinder, multiway valve, coffee heating, steam heating.
* **`[1]` Flow Rate & `[3]` Pulses**: Turbine flowmeter pulse rate and cumulative volume in current cycle.
* **`[2]` Coffee NTC & `[5]` Steam NTC**: 4-char hex ADC decoded as `val / 10.0` °C (values `>= 1900`, e.g., `0x0802`, indicate secondary thermoblock absent on single-heater machines).
* **`[4]` Brew Unit Encoder**: Stroke position ticks evaluated against calibrated mill/home targets.
* **`[6]` Valve State, `[7]` Aux Inputs, `[8]` Keypad, `[9]` Error Code**: Ceramic valve port switches, tank/tray/grounds microswitches, UI dial/buttons, and latched alarm code.

### `AS:` Optical Bean Hopper Sensor Physics
`AS:` returns `as:<Ambient_ADC_Frame>,<Emitter_Active_ADC_Frame>`. Extracting bytes `[4:8]` from each frame yields `OFF_ADC` (ambient) and `ON_ADC` (emitter active), with $\Delta = \text{ON\_ADC} - \text{OFF\_ADC}$. When beans occlude the IR beam, $\Delta \le (\text{Threshold} - \text{Hysteresis})$ (`BEANS OK`); when empty, unobstructed IR light yields $\Delta \ge (\text{Threshold} + \text{Hysteresis})$ (`FILL BEANS`). Default calibrated threshold is **99 counts** with **2 counts hysteresis** (persisted in `~/.config/spectra/calibration.json`).

---

## 3. Jura Protocol Mode B: Wired Smart Connect (`@`-Protocol)

Modern Jura machines (e.g., Z6, Z10, E8, S8, WE8, GIGA 6) use the encrypted `@`-protocol over 4:1 wire carrier modulation (`jura_protocol.py` and `crates/spectra-core/src/jura.rs`).

### 4:1 Wire Carrier Modulation & Nibble Cipher
* **4:1 Carrier**: Every payload byte is expanded into **4 wire bytes**, carrying 2 payload bits per byte (bits `2` and `5`). Default base carrier is **`0x5B`**, with automatic fallback to **`0xDB`** during probe negotiation (`WIRE_CARRIER_PROBE_ORDER = (0x5B, 0xDB)`).
* **Nibble-Permutation Cipher**: Frame payloads between `&` sync and `\r\n` use a self-inverse nibble shuffle driven by `SBOX_N1` and `SBOX_N2` (`jura_protocol.py`).
* **4-Step Handshake**: `@T0` $\to$ `@t0` $\to$ `@T1` $\to$ `@t1:<seed>` $\to$ `@t2:<challenge_resp>` $\to$ `@T2` $\to$ `@T3` $\to$ `@t3:<model>`. Once open, SPECTRA runs 16-bank `@TR:` counter sweeps (`@TR:32,00`..), `@TG:` maintenance reads (`@TG:43`, `@TG:C0`), and `@TF:` live alert/telemetry frames.

---

## 4. Jura Smart Connect BLE Transport (`BlueFrog` / `TT214H`)

Implemented in `drivers/jura/ble_transport.py` and integrated into `JuraDriver` and `serial_io.py` (`ble://jura:<addr>` and `ble://jura:demo`):

* **GATT Services & Characteristics**:
  * Primary Service: `5a401523-ab2e-2548-c435-08c300000710` (plus UART bridge service `5a401623-ab2e-2548-c435-08c300000710`).
  * `ABOUT_MACHINE` (`5a401531`, unencoded): Exposes article number, machine version/EF string, serial number, production date, and BlueFrog firmware version. Byte 0 of manufacturer advertisement data / `ABOUT_MACHINE` supplies the 1-byte **session key**.
  * `P_MODE` (`5a401529`, encrypted): Receives encoded `(key, 0x7F, 0x80)` every **8.0 seconds** to keep the link alive past the dongle's 20-second idle disconnect timeout.
  * `MACHINE_STATUS` (`5a401524`, encrypted): Live machine status and maintenance alert bitmask (`JURA_BLE_STATUS_BITS`).
  * `STATISTICS_CMD` (`5a401533`, encrypted) & `STATISTICS_DATA` (`5a401534`, encrypted): Returns 3-byte big-endian beverage counters (block `0` = total preparations, blocks `1..N` = per-product counters; `0x00FFFF`/`0xFFFFFF` sentinel slots ignored).
  * `UART_TX` / `UART_RX` (`5a401624` / `5a401625`): Read-only diagnostic UART probe (mutating commands refused).
* **BLE Cipher**: Uses BLE-specific nibble-permutation S-boxes (`BLE_SBOX_N1`, `BLE_SBOX_N2` — distinct from wired `@`-protocol S-boxes), where decoded payloads verify `decoded[0] == key`.
* **Read-Only Guard**: `START_PRODUCT` (`5a401525`) and `BARISTA_MODE` (`5a401530`) are never written.

---

## 5. Nivona Protocols (Wired RJ12 Binary & BLE `H*`)

Implemented in `drivers/nivona/driver.py` and `drivers/nivona/ble_transport.py` for Nivona CafeRomatica (`NICR 5xx`–`10xx`) and `NIVO 810x` series (42 cataloged models).

### A. Wired RJ12 Binary Framed Protocol
* **Serial Framing**: `9600 8N1` primary with automatic `38400 8N1` fallback in `detect_driver()`.
* **Telegram Format**:
  * Request / Response: `0x53 ('S')` + `cmd` + `[subcmd]` + `[payload]` + `chk` + `0x45 ('E')`
  * Checksum: One's-complement byte sum `chk = (~sum(body)) & 0xFF`
  * 4-byte control replies: ACK (`53 41 BE 45`) / NACK (`53 4E B1 45`).
* **Read-Only Command Set** (`efsp_query_readonly()`):
  * `SVE`: Read 11-byte program version (e.g., `0573D022D12` $\to$ Type `0573` / `EF573` + software package).
  * `SF`: Read 20-byte ASCII machine identification.
  * `SEL`: Read 25-byte machine serial number (first 3 digits map directly to NICR model number, e.g., `758...` $\to$ `NICR 758`).
  * `SEQ`: Query machine status/queue state.
  * `SER <blk>`: Read 256-byte EEPROM block (262-byte frame; default sweep blocks `0..15`).
  * `SMA <ch>`: Read 16-bit big-endian analog I/O channel (8-byte frame; on `EF573`, channel `1` = coffee thermoblock temperature in `0.1 °C`, channels `10/11/12` = `5V`/`24V`/mains rails).
  * `SMI <ch>`: Read digital I/O channel (7-byte frame; on `EF573` active-high `1` = OK: `D03` brew group lock, `D07` drip tray, `D09` pre-ground chute, `D11` water tank).
* **Verified `EF573` Block 1 (`0x0100..0x01FF`) Register Map** (`parse_efsp_ef573_eeprom_block1()`):
  * Relative `0x64..0x67`: Grinding corrections (`S1`, `S12`, `S3`) and water hardness (`u8`).
  * Relative `0x6C..0x94`: 11 little-endian `u32` beverage counters (Espresso, Coffee, Lungo, Americano, Cappuccino, Latte Macchiato, Warm Milk, Hot Water, My Coffee, Steam, Ground Coffee).
  * Relative `0x98..0xA0`: 1-cup, 2-cup, and total intake counters (`u32`).
  * Relative `0xA4..0xC0`: 8 maintenance counters (`u32`: cleaned, frother cleanings, flushed, frother rinses, filter rinses, filter replacements, decalcified, app deliveries).
  * Relative `0xC4..0xC8`: 5 fault counters (`u8`: `no_heat`, `ntc`, `brew_unit`, `motor_valve`, `system`).
  * Relative `0xCC..0xE4`: Descale/cleaning/filter progress counters.

### B. Nivona BLE `H*` Binary Transport (`drivers/nivona/ble_transport.py`)
* **GATT Service & Characteristics**:
  * Service UUID: `0000ad00-b35c-11e4-9813-0002a5d5c51b` (Manufacturer ID `0x0319`).
  * Control (`ad01`), Notify (`ad02`), Write (`ad03`), Device Name (`ad06`), plus standard Device Information Service (`2a29`, `2a24`, `2a26`, `2a28`).
  * Supports automatic Just-Works pairing and **20-byte MTU notification reassembly**.
* **Wire Framing & RC4 Cipher**:
  * Request: `0x53 ('S') | cmd2 | RC4([session_key2] + payload + chk) | 0x45 ('E')`
  * Response: `0x53 ('S') | cmd2 | RC4(body + chk) | 0x45 ('E')` (or 4-byte ACK/NACK)
  * Exception: `Hp` ping is sent and received unencrypted.
* **Session & Read-Only Commands**:
  * `HU`: Session setup using `HU_VERIFIER_TABLE` (256-byte verifier lookup) to establish the 2-byte session key.
  * `HV` (firmware/version), `HX` (live process state `HX_PROCESS_NAMES` & prompt bitmask `HX_MESSAGE_LABELS`), `Hp` (ping), `HR` (numeric register read), `HA` (string register read).
  * Verified `HR` register map (matching `EF573` RJ12 ground truth 1:1): `200..210` beverages, `211..213` intakes, `214..221` maintenance, `101..106` settings, `600..641` care percentages/warnings, and **`500..504` fault counters** (`no_heat`, `ntc`, `brew_unit`, `motor_valve`, `system`, matching EEPROM `0x01C4..0x01C8`).
  * Explicitly refuses mutating commands (`HW`, `HB`, `HE`, `HN`, `HZ`, `HI`, `HF`, `HQ`).

---

## 6. Lamanti-KL (Kalerm), Lamanti-JN (Jetinno) & Multi-Manufacturer Probing

* **Lamanti-KL / Kalerm (`drivers/lamanti_kl/driver.py`)**: Uses **Modbus RTU** (`9600` / `115200 8N1`, little-endian CRC-16 polynomial `0xA001`) over serial or Android ADB `/dev/ttyS*` bridge (`crates/spectra-hal/src/adb.rs`), plus `EF01`–`EF15` fault decoding and LVGL ELF32 HMI inspection (`spectra_hmi/`).
* **Lamanti-JN / Jetinno (`drivers/lamanti_jn/driver.py`)**: Uses Jetinno IO board binary framing (`0xFE` / `0xFA`, big-endian CCITT CRC-16 polynomial `0x1021`, `9600` / `115200 8N1`). Probe sends status/heartbeat frame `FE 01 00 14 00 00 [CRC]`.
* **Auto-Detection (`drivers/__init__.py` → `detect_driver()`)**: Probes connected ports in order **`NivonaDriver` → `JuraDriver` → `LamantiKLDriver` → `LamantiJNDriver`** at the initial baudrate, then automatically sweeps alternate driver-supported baudrates (such as `38400` and `115200`) on physical ports before restoring the original baudrate if no match is found.
