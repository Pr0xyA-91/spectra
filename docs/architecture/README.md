# SPECTRA — Architecture, Internals & Hardware Diagnostic Handbook
**Universal Hardware Telemetry, Real-Time Logic Board Diagnostics & Reverse-Engineering Suite for Automatic Coffee Appliances**

> **Applies to**: Build `20261215.1435` (Phase 3 Rust Hybrid Gateway & Multi-Manufacturer Suite)  
> **Supported Platforms**: Jura (182 cataloged profiles + verified specs), Nivona CafeRomatica / NIVO (42 cataloged models), Lamanti-KL / Kalerm (13 models), Lamanti-JN / Jetinno (9 models)

---

## Welcome to the SPECTRA Architecture Guide

This handbook provides an engineering-level reference for how SPECTRA communicates with supported coffee appliances, how its Phase 3 hybrid Rust + Python + React architecture is structured, and how telemetry, probing, offset calibration, and local AI pipelines operate end to end.

### Table of Contents

| Document | Key Topics Covered |
| :--- | :--- |
| **[1. System Architecture & Connection Overview](01_SYSTEM_OVERVIEW.md)** | Phase 3 Rust hybrid block diagram (`spectra-shell`, `spectra-agent`, `spectra-core`, `spectra-hal`, `spectra-py`), React Web UI & Python sidecar, local `llama.cpp` AI, SQLite FTS5 archive, Ed25519 offset sync, reconciled 4-pin UART pinout, dual-MCU sub-bus, and read-only safety invariants. |
| **[2. Hardware Interfacing & Wire Protocols](02_HARDWARE_AND_PROTOCOLS.md)** | Optical transceiver timing, Jura 8-bit/16-bit Plain-ASCII (`TY:`, `RT:`, `RE:`, `HZ:`, `AS:`, `$:`), Jura wired Smart Connect 4:1 `@`-protocol, Jura Smart Connect BLE (`BlueFrog` S-boxes & `P_MODE` keepalive), Nivona wired RJ12 binary framing (`0x53 'S' ... 0x45 'E'`, `SVE/SF/SEL/SEQ/SER/SMA/SMI`), Nivona BLE `H*` RC4 transport (`HU/HV/HX/Hp/HR/HA` + `HR 500..504`), Kalerm Modbus/ADB, Jetinno binary, and `detect_driver()`. |
| **[3. Codebase Deep-Dive & Module Breakdown](03_CODEBASE_DEEP_DIVE.md)** | Complete inventory and module breakdown across `crates/`, `web/src/`, `spectra_web/`, `drivers/`, `spectra_stats/`, `spectra_mapper/`, `spectra_hmi/`, `machine_library.py`, `offset_db_sync.py`, `report_archive.py`, `contrib/`, and the 43 test suites in `tests/`. |
| **[4. Data Flows, State Machines & Pipelines](04_DATA_FLOWS_AND_STATE_MACHINES.md)** | Multi-manufacturer `detect_driver()` state machine, USB vs. BLE port discovery (`/api/ports` vs. `/api/ports?ble=1`), `spectra-agent` + `spectra_web/` + React polling pipeline, GS1 serial/GTIN-14 synthesis, Guided Hardware Probe (`08 // MEM MAPPER`), and `llama.cpp` inference flow (including the 240 s slow-CPU modal). |

---

## Quick Reference: Key Technical Conventions

### 1. Physical & Wireless Transports
* **Jura Plain-ASCII & Wired Smart Connect (`@`)**: `9600 8N1`, `\r\n` (CRLF) termination, `30–50 ms` optical inter-frame guard (or `0x5B` / `0xDB` 4:1 wire carrier modulation with 4-byte group pacing).
* **Jura Smart Connect BLE (BlueFrog / TT214H)**: GATT service `5a401523-ab2e-2548-c435-08c300000710`, BLE nibble-permutation S-boxes, 8 s `P_MODE` keepalive (`ble://jura:<addr>`, `ble://jura:demo`).
* **Nivona Wired RJ12 Binary Framing**: `9600 8N1` primary with `38400 8N1` fallback; framed `0x53 'S' ... 0x45 'E'` with one's-complement checksum `(~sum) & 0xFF`.
* **Nivona BLE `H*` Binary Transport**: GATT service `0000ad00-b35c-11e4-9813-0002a5d5c51b`, RC4 stream cipher, 20-byte MTU notify reassembly, Just-Works pairing (`ble://<addr>`, `ble://demo`).
* **Lamanti-KL (Kalerm) & Lamanti-JN (Jetinno)**: `9600` or `115200 8N1` (Kalerm Modbus RTU + Android ADB `/dev/ttyS*` bridge; Jetinno `0xFE`/`0xFA` CCITT CRC-16 IO frames).

### 2. Jura Addressing Formats & Nivona Block Layout
* **Jura 8-Bit Top-Tronic MCUs** (`address_width = 2`): 256 words (16 blocks `RT:00`..`RT:F0`, word reads `RE:xx`, e.g., `EF509M`, `EF511`, `EF527M`, `EF631D`, `EF632D`, `EF642M`/`D`, `EF643D`, `EF644D`).
* **Jura 16-Bit Top-Tronic MCUs** (`address_width = 4`): 512 words (32 blocks `RT:0000`..`RT:01F0`, word reads `RE:xxxx`, e.g., `EF518M`, `EF520M`, `EF521M`, `EF523M`, `EF536M`, `EF540M`, `EF708`).
* **Nivona Wired EEPROM Blocks**: 256-byte binary blocks read via `SER <blk>` (default sweep blocks `0..15`; e.g., `EF573` stores beverages, maintenance, and faults in Block 1 `0x0100..0x01FF`).

### 3. Read-Only Safety Enforcement
* **Jura Wired**: Allows `TY:`, `TY$:`, `TL:`, `TL$:`, `CS$:`, `IC:`, `RT:`, `RE:`, `HZ:`, `AS:`, `@TR:`, `@TG:`, `@TF:`, `@T0`, `@T1`, `@t2:`. Hard-blocks `WE:`, `WT:`, `DA:`, `FA:`, `@tw:`, `@TW:`.
* **Jura BLE**: Read-only characteristics + `P_MODE` keepalive; never writes `START_PRODUCT` (`1525`) or `BARISTA_MODE` (`1530`).
* **Nivona Wired**: Allows only `SVE`, `SF`, `SEL`, `SEQ`, `SER <blk>`, `SMA <ch>`, `SMI <ch>`.
* **Nivona BLE**: Allows only `HU` (session setup), `HV`, `HX`, `Hp`, `HR`, `HA`; explicitly rejects `HW`, `HB`, `HE`, `HN`, `HZ`, `HI`, `HF`, `HQ`.
