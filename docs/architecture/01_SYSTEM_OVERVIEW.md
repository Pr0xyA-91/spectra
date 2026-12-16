# SPECTRA — System Architecture & Connection Overview
**Universal Hardware Telemetry, Real-Time Logic Board Diagnostics & Reverse-Engineering Suite for Automatic Coffee Appliances**

---

## 1. High-Level Phase 3 System Architecture

SPECTRA uses a hybrid **Rust + Python + React** architecture. A single-window native Rust desktop shell (`crates/spectra-shell`) hosts the 9-tab React + Vite diagnostic workspace (`web/dist/`), backed by an embedded Rust HTTP/1.1 gateway (`crates/spectra-agent`), deterministic Rust protocol/math codecs (`crates/spectra-core` + `crates/spectra-hal` + `crates/spectra-py`), and a modular Python domain sidecar (`spectra_web/`). Legacy GTK3 (`gui.py`, `gui_widgets.py`) is retained solely as a `--legacy-gtk` fallback.

```mermaid
flowchart TD
    subgraph Appliances["Physical Appliances & Transports"]
        JURA["Jura Appliances\n(Optical UART / Smart Connect @ / BLE BlueFrog)"]
        NIV["Nivona Appliances\n(RJ12 Binary Framed 9600/38400 / BLE H*)"]
        KL["Lamanti-KL / Kalerm\n(Modbus RTU / ADB /dev/ttyS* / LVGL HMI)"]
        JN["Lamanti-JN / Jetinno\n(IO Binary Framing 0xFE/0xFA)"]
    end

    subgraph HAL["Transport & Driver Layer"]
        SIO["serial_io.py + crates/spectra-hal\n(POSIX termios, tokio-serial, ADB, BLE bleak)"]
        DRV["drivers/__init__.py detect_driver()\n(JuraDriver, NivonaDriver, LamantiKLDriver, LamantiJNDriver)"]
        MOCK["Offline Simulators\n(MockJuraMachine, MockNivonaEFSPMachine, BLE Mocks)"]
        JURA <--> SIO
        NIV <--> SIO
        KL <--> SIO
        JN <--> SIO
        SIO <--> DRV
        MOCK -.->|"Simulation Fallback"| DRV
    end

    subgraph Core["Diagnostic, Calibration & Data Core"]
        RCORE["crates/spectra-core + crates/spectra-py\n(4:1 Wire, @-Cipher, Decoders, Correlator, ELF)"]
        ENG["spectra_engine.py + spectra_stats/\n(SpectraSession, JuraStatsSession, Live Sensors)"]
        MAP["spectra_mapper/\n(MemoryMapperEngine & Guided Hardware Probe)"]
        MLIB["machine_library.py (224 Jura+Nivona) +\noffset_db_sync.py (Ed25519) + report_archive.py (SQLite FTS5)"]
        HMI["spectra_hmi/ + spectra_ai.py\n(ELF/APK/BIN Inspector + Direct llama.cpp b12927 :11435)"]

        DRV <--> ENG
        DRV <--> MAP
        RCORE <--> ENG
        RCORE <--> MAP
        MLIB <--> ENG
        HMI <--> MAP
        HMI <--> ENG
    end

    subgraph GatewayAndUI["Phase 3 Gateway & Presentation"]
        WEB["spectra_web/ + web_server.py\n(Modular Python REST Sidecar)"]
        AGENT["crates/spectra-agent\n(HTTP/1.1 Gateway :8080/dynamic, CSP, Static web/dist/)"]
        SHELL["crates/spectra-shell\n(WebView2 Win / WebKitGTK Linux, --pure-rust)"]
        REACT["9-Tab React + Vite UI (web/src/ -> web/dist/)"]
        CLI["cli.py (--cli) & Legacy GTK3 (--legacy-gtk)"]

        ENG --> WEB
        MAP --> WEB
        MLIB --> WEB
        HMI --> WEB
        WEB <-->|"Loopback Proxy + Nonce"| AGENT
        AGENT <--> SHELL
        SHELL --- REACT
        ENG --> CLI
    end
```

---

## 2. Native Desktop Stack, Local AI & Data Persistence

### Phase 3 Rust Workspace (`crates/`)
* **`crates/spectra-shell`**: Native single-window desktop host built on `tao` + `wry` (WebView2 on Windows, WebKitGTK on Linux). Manages window geometry persistence (`window_state.json`), generates a 128-bit `SPECTRA_SIDECAR_NONCE`, supervises the Python sidecar, and supports `--pure-rust` standalone mode without Python.
* **`crates/spectra-agent`**: Embedded `hyper 1` + `tokio` HTTP/1.1 gateway listening on loopback (`127.0.0.1:8080` or dynamic port). Serves compiled static assets from `web/dist/`, enforces same-origin/CSP headers, implements `--pure-rust` hardware routes directly, and reverse-proxies stateful API requests to the Python sidecar (with uncapped upstream timeouts for long-running AI/sweep/HMI routes).
* **`crates/spectra-core`, `crates/spectra-hal`, `crates/spectra-py`**: Pure-Rust protocol state machines, 4:1 wire codecs, thermal/date decoders, `correlate_with_joe_ranked`, differential mapper, ARM32 `MOVW`/`MOVT` ELF helpers, async serial/ADB HAL, and the `spectra_py` PyO3 extension (`abi3-py39`).

### Direct `llama.cpp` Local AI (`127.0.0.1:11435`)
* Managed by `spectra_hmi/llama_service.py` and `spectra_ai.py` using pinned **`llama-server` (`b12927`)** binaries and SHA-256-verified **Google Gemma 3 / Gemma 4** GGUF models (`spectra_hmi/ai_manifest.json`) — **zero Ollama dependency**.
* Strictly **default-OFF** (`0 MB` RAM / `0%` CPU on launch) and tears down immediately on disable or exit.
* Automatically selects **Vulkan GPU acceleration with transparent CPU fallback** if Vulkan is unavailable or unsupported at runtime.

### Catalog, Sync & Archive
* **`machine_library.py`**: 224 cataloged Jura (182) and Nivona (42) models plus verified specs in `docs/models/`, alongside Kalerm (13) and Jetinno (9) driver catalogs, resolved with strict precedence: `Local Override > Synced Verified Pack > Bundled Factory Profiles`.
* **`offset_db_sync.py`**: Pure-stdlib RFC 8032 Ed25519 verification and anti-rollback protection for community offset packs.
* **`report_archive.py`**: Local SQLite WAL + FTS5 index with content-addressed blob storage for service reports and certificates.

---

## 3. Hardware Connectivity & Pinout Topology

### Jura 4-Pin Service Interface
Jura appliances expose a 4-pin service port behind the water tank, under the bean hopper lid, or behind the front fascia. Consistent with `README.md` and `docs/USER_GUIDE.md`, the standard 4-pin Jura / Eugster UART pinout is:

| Pin | Signal | Adapter Connection | Notes |
| :---: | :--- | :--- | :--- |
| **Pin 1** | `GND` | Connect to Adapter `GND` | Ground reference |
| **Pin 2** | `TX` *(out from machine)* | Connect to Adapter `RX` | 5V TTL UART output |
| **Pin 3** | `RX` *(into machine)* | Connect to Adapter `TX` | 5V TTL UART input |
| **Pin 4** | `+5V VCC` | **DO NOT CONNECT** | Leave disconnected to avoid back-powering or ground loops |

> [!CAUTION]
> **Verify Pinout & Use Galvanic Isolation**: Connector orientation and pin-1 keying can be **flipped across different Jura/Eugster board revisions**. **Always verify `GND` and `+5V` with a multimeter** before connecting a wired UART adapter. Because many coffee machine logic boards derive low-voltage DC via non-isolated capacitive dropper supplies, `GND` on the service port may sit at hazardous mains potential — always place an **ADuM3160 / ADuM4160 USB galvanic isolator** between the adapter and your workstation (or use an optical transceiver such as the JURA USB Scanner N 010).

* **Jura Wired Serial Characteristics**: `9600 baud`, `8` data bits, `None` parity, `1` stop bit (`9600 8N1`), 5V TTL or IR optical pulses, `\r\n` (CRLF) termination.
* **Nivona Wired RJ12 Characteristics**: `9600 8N1` primary with `38400 8N1` fallback over RJ12 binary framing (`0x53 'S' ... 0x45 'E'`).

### Dual-MCU Architecture: Main MCU vs. Display Sub-Bus
Higher-tier Jura appliances (e.g., IMPRESSA Z5, Z6, Z7, XJ5, GIGA) separate control across two microcontrollers:
1. **Main Logic Board MCU (`EFxxxM`)**: Governs heaters, pumps, triacs, thermistors, brew unit encoder, and persistent EEPROM (`TY:`, `IC:`, `RT:`, `RE:`, `HZ:`, `AS:`).
2. **Display & UI Sub-Bus MCU (`EFxxxD`)**: Governs rotary encoders, TFT/OLED display, LEDs, and keypad matrix, tunneled through the main port using `$`-prefixed commands (`TY$:`, `TL$:`, `CS$:`).

```mermaid
sequenceDiagram
    autonumber
    actor Tech as Technician / SPECTRA
    participant Main as Main Logic MCU (EF642M)
    participant Disp as Display Sub-MCU (EF642D)

    Note over Tech,Main: Direct Master Interrogation
    Tech->>Main: TY:\r\n
    Main-->>Tech: ty:EF642M V01.12\r\n

    Note over Tech,Disp: Gateway Tunneling to Display Sub-Bus
    Tech->>Main: TY$:\r\n
    Main->>Disp: Internal Sub-Bus Query
    Disp-->>Main: Sub-Bus Response
    Main-->>Tech: ty$:EF642D V01.04\r\n
```

---

## 4. Supported Communication Modes

| Vendor / Mode | Transport | Framing & Key Characteristics |
| :--- | :--- | :--- |
| **Jura — Plain-ASCII Optical / UART** | Wired USB-UART / Opto-Scanner (`9600 8N1`) | Human-readable `TY:`, `RT:`, `RE:`, `HZ:`, `AS:`, `$:` commands; 8-bit (2 hex digits, 256 words) and 16-bit (4 hex digits, 512 words) addressing. |
| **Jura — Wired Smart Connect (`@`)** | Wired UART (`9600 8N1`) | 4:1 wire carrier modulation (`0x5B` default + `0xDB` fallback), nibble-permutation S-box cipher, 4-step handshake (`@T0` → `@T1` → `@t2:` → `@T3:`). |
| **Jura — Smart Connect BLE (`BlueFrog`)** | Wireless BLE GATT (`ble://jura:<addr>`) | Service `5a401523-...`, BLE S-boxes `BLE_SBOX_N1`/`N2`, 8 s `P_MODE` heartbeat, `ABOUT_MACHINE`, `MACHINE_STATUS`, `STATISTICS_CMD`/`DATA`, read-only `UART_TX`/`RX`. |
| **Nivona — Wired RJ12 Binary** | Wired RJ12 (`9600` / `38400 8N1`) | Binary `0x53 'S' ... 0x45 'E'` frames with `(~sum) & 0xFF` checksum (`SVE`, `SF`, `SEL`, `SEQ`, `SER`, `SMA`, `SMI`), live-verified on NICR 758 (`EF573`). |
| **Nivona — BLE `H*` Binary** | Wireless BLE GATT (`ble://<addr>`) | Service `0000ad00-...`, RC4 cipher, 20 B MTU reassembly, Just-Works pairing, `HU/HV/HX/Hp/HR/HA` + `HR 500..504` fault counters. |
| **Lamanti-KL (Kalerm)** | Wired UART (`9600` / `115200 8N1`) or ADB | Modbus RTU CRC-16 + Android ADB `/dev/ttyS*` socket bridge + LVGL ELF32 HMI inspection. |
| **Lamanti-JN (Jetinno)** | Wired UART (`9600` / `115200 8N1`) | IO board binary framing (`0xFE` / `0xFA`), CCITT CRC-16 (`0x1021`). |

---

## 5. Safety Invariants & Diagnostic Protection

SPECTRA enforces strict read-only invariants across all driver and transport layers:

1. **Jura Serial & `@`-Protocol**: Only non-mutating prefixes (`TY:`, `TY$:`, `TL:`, `TL$:`, `CS$:`, `IC:`, `RT:`, `RE:`, `HZ:`, `AS:`, `@TR:`, `@TG:`, `@TF:`, `@T0`, `@T1`, `@t2:`) pass validation in `serial_io.py` and `crates/spectra-core`. Mutating commands (`WE:`, `WT:`, `DA:`, `FA:`, `@tw:`, `@TW:`) raise `PermissionError` / error before wire transmission.
2. **Jura Smart Connect BLE**: Never writes to `START_PRODUCT` (`5a401525-...`) or `BARISTA_MODE` (`5a401530-...`); only status/statistics/keepalive/read-only probe paths are exposed.
3. **Nivona Wired & BLE**: Wired `efsp_query_readonly()` accepts only `SVE`, `SF`, `SEL`, `SEQ`, `SER <blk>`, `SMA <ch>`, `SMI <ch>`. BLE `ble_query_readonly()` allows only `HV`, `HX`, `HP`, `HR`, `HA` (with `HU` session setup) and explicitly refuses `HW`, `HB`, `HE`, `HN`, `HZ`, `HI`, `HF`, `HQ`.
4. **Offline Restoration Tooling (`contrib/restore_eeprom.py`)**: Kept separate from live diagnostic paths, gated by explicit model verification, `--dry-run` preview, address bounds (`<= 0x01FF`), exclusion of CRC word `0x0075` (rebuilt via `AN:0B`), and owner-only (`0o600`) pre-write backups.
