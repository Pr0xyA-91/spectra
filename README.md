# SPECTRA — Universal Hardware Telemetry & Logic Board Diagnostics

<p align="center">
  <img src="docs/brand/spectra_banner.svg" alt="SPECTRA Diagnostic Suite" width="100%">
</p>

[![Build: 20261229.1715](https://img.shields.io/badge/build-20261229.1715-FCEE09?style=flat&labelColor=0E0E12)](https://github.com/Pr0xyA-91/spectra)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-00F0FF?style=flat&labelColor=0E0E12)](https://www.python.org/downloads/)
[![Rust: 1.80+](https://img.shields.io/badge/rust-1.80+-FF6B00?style=flat&labelColor=0E0E12)](https://www.rust-lang.org/)
[![GUI: Native Shell | Web | CLI](https://img.shields.io/badge/GUI-Native%20Shell%20%7C%20Web%20%7C%20CLI-00FF66?style=flat&labelColor=0E0E12)](crates/spectra-shell)
[![Local AI: llama.cpp Gemma 3/4](https://img.shields.io/badge/Local%20AI-llama.cpp%20Gemma%203%2F4-A855F7?style=flat&labelColor=0E0E12)](spectra_hmi/ai_manifest.json)
[![Platforms: Linux & Windows](https://img.shields.io/badge/Platforms-Linux%20%7C%20Windows-00F0FF?style=flat&labelColor=0E0E12)](DEPENDENCIES.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-FCEE09?style=flat&labelColor=0E0E12)](LICENSE)

> [!NOTE]
> **Project Status: Build 20261229.1715 (Phase 3 Rust Hybrid Gateway & Multi-Manufacturer Suite)** — Unified Wired & Wireless Diagnostic Platform.
> **SPECTRA** is a read-only-safe appliance hardware telemetry and logic board diagnostic suite covering **224 cataloged Jura & Nivona models** (**182 Jura** — **172** factory profiles + **17** verified specs — and **42 Nivona**), plus **Lamanti-KL / Kalerm** (**13** models) and **Lamanti-JN / Jetinno** (**9** models). It combines a single-window native Rust desktop shell (`spectra-shell`), an embedded Rust HTTP/1.1 gateway (`spectra-agent`), deterministic Rust protocol/math codecs (`spectra-core` + `spectra-hal` + `spectra-py`), wired **USB/RJ12 UART** + wireless **Bluetooth LE (`bleak`)** transports (**Nivona `H*` BLE** & **Jura Smart Connect BLE**) with multi-manufacturer `detect_driver()` auto-detection, fast EEPROM data-pull with **on-demand Live Hardware Health Checks**, **Extended Wear Telemetry**, **Mainboard ↔ Display Interlock Verification**, **EEPROM Machine Settings Snapshots**, a 9-tab bilingual (**EN / CS**) Cyberpunk workstation, an opt-in default-OFF **Direct `llama.cpp` (`b12927`) Local AI** engine with **Google Gemma 3 & Gemma 4** GGUF models, **Ed25519-signed Offset DB Sync**, a **SQLite WAL + FTS5 Report Archive**, a **Cross-Platform Self-Updater**, and an **ELF/APK/MCU Firmware Inspector**.

---

## 📖 Documentation & Illustrated Guides

- **[Illustrated Operator & Field Technician Guide (`docs/USER_GUIDE.md`)](docs/USER_GUIDE.md)** — Complete visual step-by-step manual covering installation (Windows & Linux), hardware wiring, Local AI setup, EEPROM offset calibration from J.O.E. CSV/screenshots, Machine Library overrides, and GitHub sync.
- **[Uživatelská příručka — Čeština (`docs/USER_GUIDE_CS.md`)](docs/USER_GUIDE_CS.md)** — Beginner-friendly Czech operator guide (*Jednoduchá uživatelská příručka*).
- **[Architecture & Internals Handbook (`docs/architecture/README.md`)](docs/architecture/README.md)** — System overview, hardware/protocol timing, dual-MCU architecture, and interrogation state machines.
- **[Jura EEPROM & Sub-Bus Memory Map (`docs/JURA_MEMORY_MAP.md`)](docs/JURA_MEMORY_MAP.md)** — Register-level hardware protocol reference (`RT:`, `RE:`, `HZ:`, `CS:`, `AS:`, `$:` display sub-bus).
- **[Verified Model Hardware Specifications (`docs/models/README.md`)](docs/models/README.md)** — 17 hardware-verified Jura EF/EEPROM specifications (`EF509M`, `EF513` F50/F505/XF50, `EF515`, `EF516M`, `EF518M`, `EF529M`, `EF532M` E6/E60/WE6, `EF534M`, `EF535M`, `EF560M`, `EF566M` GIGA 6, `EF631M`, `EF634`).
- **[Field Capture & J.O.E. Correlation Guide (`docs/FIELD_CAPTURE_GUIDE.md`)](docs/FIELD_CAPTURE_GUIDE.md)** — Capturing anonymized dumps and correlating counters for new models.
- **[Dependencies & Runtime Reference (`DEPENDENCIES.md`)](DEPENDENCIES.md)** — Zero-dependency Linux stdlib core, optional packages, Rust toolchain, and WebView requirements.
- **[Release Changelog (`CHANGELOG.md`)](CHANGELOG.md)** & **[Czech Changelog (`CHANGELOG_CS.md`)](CHANGELOG_CS.md)** — Full build history tracked by `Build YYYYMMDD.HHMM`.

<p align="center">
  <a href="docs/USER_GUIDE.md">
    <img src="docs/images/spectra_overview_workflow.svg" alt="SPECTRA Workstation Overview and 9 Diagnostic Tabs" width="100%">
  </a>
</p>

---

## 🌟 Overview

Legacy coffee service tools were built around 32-bit Windows, lacked support for modern electronic architectures, and relied on frozen model databases. Newer appliances require 4:1 wire carrier framing, encrypted Smart Connect handshakes, Modbus RTU / binary IO framing, or locked display sub-MCUs.

**SPECTRA** runs natively on both **Linux** (`main`) and **Windows** (`windows` branch with offline `spectra_setup.exe` / `spectra_update.exe` installers) with a unified, vendor-agnostic architecture:

| Manufacturer | Driver Module | Protocols & Transport | Catalog Coverage |
|---|---|---|---|
| **Jura** | [`drivers/jura/`](drivers/jura) | Plain-ASCII Optical/Service 4:1 UART (`0x5B` default carrier + `0xDB` fallback, `9600 8N1`, `8 ms` / `16 ms` pacing), Display Sub-Bus (`$:`, `EF518D` / `FlashDisplayZeta`), Encrypted Smart Connect `@`-Protocol (`@T0`→`@T1`→`@t2`→`@T3`→`@t3`, `@TR:32`, `@TF:`), & **Smart Connect BLE (BlueFrog)** read-only GATT (`ble://jura:<addr>`, `5a401523-...`, 8 s `P_MODE` keepalive, `ABOUT_MACHINE`, `MACHINE_STATUS`, `STATISTICS`, read-only `UART_TX`/`RX` probe with write refusal) | **182** cataloged Jura models (**172** factory profiles in `profiles_data.json` + **17** verified specs in `docs/models/`) |
| **Nivona** | [`drivers/nivona/`](drivers/nivona) | **Nivona RJ12 binary protocol** (Nivona Serial binary framing `0x53 'S' ... 0x45 'E'`, `9600 8N1` with `38400` baud fallback, live-verified on `NICR 758` / `EF573`), Nivona ASCII UART, & live-verified **BLE `H*` binary transport** (`ble://<addr>`, Just-Works pairing, RC4 `HU`/`HV`/`HX`/`Hp`/`HR`/`HA` + `HR 500..504` fault counters, strict write/brew refusal) | **42** models (CafeRomatica `NICR 5xx`–`10xx`, `NIVO 8101/8103`) |
| **Lamanti-KL (Kalerm)** | [`drivers/lamanti_kl/`](drivers/lamanti_kl) | Modbus RTU (`9600` / `115200 8N1`, CRC-16) + Android ADB `/dev/ttyS*` bridge & LVGL ELF32 HMI inspection | **13** models (`E30`–`E60L`, `X680`–`X685`, `O10/O20`, `K90/K95`, `KLM1601/2601`) |
| **Lamanti-JN (Jetinno)** | [`drivers/lamanti_jn/`](drivers/lamanti_jn) | Jetinno IO Board binary framing (`0xFE` / `0xFA`, CCITT CRC-16, `9600` / `115200 8N1`) | **9** commercial HORECA models (`JLTT`, `JL24`, `JL28`, `JL50`, `JL300`, `JL500`) |

<p align="center">
  <img src="docs/images/spectra_architecture_phase3.svg" alt="SPECTRA Phase 3 Hybrid Rust + Python Architecture" width="100%">
</p>

---

## ✨ Features

- **Single-Window Native Desktop App (`spectra-shell`)**: Launches cleanly via `tao` + `wry` (WebView2 on Windows, WebKitGTK 4.1 on Linux) with zero stray console windows, native `.ico` RGBA window & taskbar branding, persistent `window_state.json` geometry, 128-bit `SPECTRA_SIDECAR_NONCE` sidecar authentication, and `--pure-rust` standalone mode.
- **Bilingual Cyberpunk Workstation (`EN / CS`) & Built-In Help**:
  - High-contrast dark industrial lab UI (`#070709` obsidian canvas, `#0E0E12` chamfered `.clip-cyber` surfaces, `#FCEE09` Hazard Yellow & `#00F0FF` Neon Cyan telemetry accents, `JetBrains Mono` typography, and dynamic viewport auto-scaling).
  - Full **English & Czech (`Čeština`)** localization, top-bar **`USB` | `BLE`** wireless mode switch (`GET /api/ports?ble=1` scanner + `DISCONNECT` button + bundled `bleak` support), multi-manufacturer `detect_driver()` auto-detection (with `38400` baud fallback), live **Activity Status Pill**, 9-card **1.1s Live Telemetry KPI Ribbon**, 7-step **Interactive Onboarding Tour**, in-app **Illustrated User Guide (`HELP`)**, **Debug Console (`Ctrl+Shift+D` / `F12`)**, and **In-App GitHub Issue Reporter (`ISSUE`)**.
- **9-Tab Diagnostic Workstation**:
  - `01 // OVERVIEW`: Executive Appliance Health Scorecard (0–100%), on-demand **`RUN LIVE HEALTH CHECK`** (`/api/stats/health` decoupled from fast EEPROM data-pull), Diagnostic Health Advisor, 1-click Service Certificate, beverage mix analytics, **Local AI Bench Triage**, **Customer Handoff Summary**, **Visual Photo Triage**, and inline **CSV / Multi-Image J.O.E. Offset Calibrator**.
  - `02 // SENSORS & OSCILLOSCOPE`: Device-aware interactive **Digital Twin P&ID Schematic** (6 vendor/heater topologies), HTML5 Canvas `TB1`/`TB2` temperature & flow **Oscilloscope** with **AI Telemetry Curve Anomaly Analysis**, `AS:` NTC shunt self-test, microswitches & fault registers, and collapsible **Raw Frame Inspector** with delta highlighting.
  - `03 // BEVERAGES`: Searchable decoded specialty counter table (`0x` code, count, % share, Single/Double/Milk/Water pills).
  - `04 // MAINTENANCE`: Cleanings, descalings, CLARIS filter status, universal EEPROM wear progress gauges, and **Extended Mechanical & Wear Telemetry** (operating hours, grinder runtime, coffee/filter water liters, switch-ons, BU initializations + ratio per 100 cups, water hardness).
  - `05 // ALERTS`: Active physical/hydraulic lockouts separated from historical EEPROM fault latches (`RE:0028`, `0x01B0`–`0x01B6`) and dynamic EEPROM error history counters.
  - `06 // IDENTITY`: 14-digit GS1 factory serial/barcode, production date, article number, EF code, electrical specs, raw `HZ:` frame, Display Sub-MCU (`TY$:`) + **Mainboard ↔ Display Board Interlock** verification, and **Machine Settings Snapshot (EEPROM Configuration)**.
  - `07 // COMMAND INJECTOR`: Serialized read-safe UART & Nivona Serial binary command terminal (`TY:`, `HZ:`, `RT:`, `RE:`, `$:`, `@TR:`, Nivona Serial read-only commands) with anchored read-only grammar enforcement plus Jura 4:1 and write/brew refusal.
  - `08 // MEM MAPPER` `DEV`: Read-only 512/2048-word EEPROM register matrix (supporting 16-block Nivona Serial captures), differential snapshot heatmap, **AI Explain Diff**, raw sensor bitfield comparator, **`03 // GUIDED HARDWARE PROBE`** (multi-cycle interactive sensor discovery, live test, optional latch probe, Local AI synthesis & shareable `sensor_map` export), and inline model spec mapper.
  - `09 // FIRMWARE INSPECTOR`: Multi-format `ELF32`, `APK`, and `MCU .bin` analyzer (ARM32 `MOVW`/`MOVT` pointer codec), 3-tier offline semantic localization auditor, Phrase Explorer, and non-destructive lab patcher.
- **Default-OFF Direct `llama.cpp` Local AI (`CONFIG -> Local AI`)**:
  - Starts strictly **OFF** (`0 MB RAM` / `0% CPU`) on every launch and tears down cleanly on disable or app exit.
  - Uses pinned **direct `llama.cpp` (`llama-server b12927`)** on loopback `127.0.0.1:11435` with automatic **Vulkan → CPU fallback**, `--flash-attn on`, `q8_0` KV-cache quantization, **Speed Benchmark**, opt-in **Deep Reasoning** toggle (`1024`-token budget, OFF by default), soft 4-minute slow-CPU warning modal with **Cancel / Continue**, and SHA-256-verified downloads (no Ollama required).
  - Curated **Google Gemma 3 & Gemma 4** GGUF catalog (`spectra_hmi/ai_manifest.json`) across 5 hardware tiers:
    - **Lightweight / Edge**: `gemma3:1b` (text), `gemma3:4b` (vision), `gemma4:e2b` (vision, 128K ctx)
    - **Workshop / Workstation**: `gemma4:e4b` (vision, 128K ctx), `gemma4:26b` (MoE 4B active, 256K ctx), `gemma4:31b` (dense flagship, 256K ctx)
- **Ed25519-Signed Offset DB Sync & 3-Layer Precedence (`offset_db_sync.py`, `machine_library.py`)**:
  - Pure-stdlib RFC 8032 Ed25519 signature verification, anti-rollback protection, and strict precedence: **`Local Override > Synced Verified Pack > Bundled Factory Profiles`**.
  - Calibrate counters from J.O.E. CSV or screenshots via Rust (`correlate_with_joe_ranked`) + Local AI, export `.spectra-offset.json` patches, or contribute to `Pr0xyA-91/spectra-captures`.
- **SQLite WAL + FTS5 Local Report Archive (`report_archive.py`)**:
  - Zero-dependency local SQLite index + content-addressed blob store scaling to 15,000+ diagnostic reports and service certificates with millisecond serial lookups and diacritic-aware full-text search.
- **Cross-Platform Self-Updater & GitHub Sync (`updater.py`, `github_auth.py`)**:
  - Ed25519-verifiable release manifest checks (`UPDATE` header button or `--check-update` / `--update`), preserving local overrides, captures, and AI models.
  - Opt-in GitHub integration via **OAuth 2.0 Device Flow**, Personal Access Token, or `gh` CLI with secure credential storage (Win32 DPAPI / `0600` permissions).

---

## 🚀 Quick Start

### 1. Launch Native Desktop Workstation (Recommended)
- **Linux**:
  ```bash
  ./run.sh
  # Or ./run_ui.sh — launches native spectra-shell desktop app
  ```
- **Windows**: Double-click **`spectra.exe`** (installed via **`spectra_setup.exe`**, or upgraded via **`spectra_update.exe`**).

### 2. Alternate Launch Modes
```bash
# Linux: Browser tab production mode or Vite HMR dev workspace
./run_ui.sh --browser
./run_ui.sh --dev

# Standalone Pure-Rust Shell (no Python sidecar)
cargo run -p spectra-shell -- --pure-rust

# Legacy GTK 3 Desktop GUI (Linux)
./run.sh --legacy-gtk
```

### 3. Run from the Command Line (CLI)
```bash
# Read diagnostics from connected machine
./run.sh --cli -p /dev/ttyUSB0

# Read live hardware sensors & switches only
./run.sh --cli -p /dev/ttyUSB0 --sensors

# Compare live EEPROM against a verified baseline spec or previous JSON dump
./run.sh --cli -p /dev/ttyUSB0 --diff EF518

# Run with simulated demo machine (Jura S8/E8/Z10/S8-SC, Nivona NICR 768 Serial, or BLE demos)
./run.sh --cli --demo --demo-model S8
./run.sh --cli -p ble://demo
./run.sh --cli -p ble://jura:demo

# Export diagnostic report (.txt, .json, .csv)
./run.sh --cli -p /dev/ttyUSB0 -o diagnostic_report.txt
./run.sh --cli -p /dev/ttyUSB0 -o telemetry.json --format json
./run.sh --cli -p /dev/ttyUSB0 -o counters.csv --format csv

# Inspect & audit Kalerm HMI firmware (with optional 3-tier semantic + local Gemma AI)
./run.sh --cli --hmi-inspect /path/to/firmware.elf --hmi-semantic
./run.sh --cli --hmi-ai-check

# List detected serial ports, supported models, or check for updates
./run.sh --cli --list-ports
./run.sh --cli --list-models
./run.sh --cli --check-update
```

---

## 🏗️ Phase 3 Hybrid Rust Architecture

SPECTRA combines a 5-crate Rust 2021 workspace with modular Python domain packages:

| Crate | Purpose | Core Responsibilities |
|---|---|---|
| [`crates/spectra-shell`](crates/spectra-shell) | Native Desktop Shell | `tao 0.30` + `wry 0.47` single-window WebView2 / WebKitGTK 4.1 host, pure-Rust `.ico` RGBA icon loader, persistent `window_state.json`, 128-bit `SPECTRA_SIDECAR_NONCE`, Win32 DLL hardening, Python sidecar supervisor & `--pure-rust` mode. |
| [`crates/spectra-agent`](crates/spectra-agent) | Embedded HTTP/1.1 Gateway | Async `hyper 1` + `tokio` gateway (`http_gateway.rs`) serving `web/dist/`, `/api/version`, `/api/app/heartbeat`, `/api/debug/*`, `--pure-rust` hardware routes (`/api/ports`, `/api/machines`, `/api/command`), same-port Origin/CSP enforcement, and sidecar reverse-proxy. |
| [`crates/spectra-core`](crates/spectra-core) | Protocol, Calibration & ELF Core | Zero-allocation Jura ASCII & `@`-cipher state machine (anchored read-only grammar), Nivona/Kalerm/Jetinno parsers, 0.1 °C NTC/date decoders, differential EEPROM mapper, `correlate_with_joe_ranked`, machine matcher, and ARM32 `MOVW`/`MOVT` ELF helpers. |
| [`crates/spectra-hal`](crates/spectra-hal) | Hardware Abstraction Layer | Async `tokio-serial` UART transport, Jura 4:1 wire codec (`0x5B`/`0xDB` + 4-byte group pacing), USB-first cross-platform port ranking, and loopback-only Android ADB `/dev/ttyS*` socket bridge. |
| [`crates/spectra-py`](crates/spectra-py) | PyO3 Native Extension | PyO3 `0.29` (`abi3-py39`) native extension (`spectra_py.so` / `spectra_py.pyd`) bridging `spectra-core` and `spectra-hal` directly into Python. |

To build and run the full 4-layer verification suite (Web lint + build, Rust `cargo test`, Python `unittest` suites):
```bash
bash scripts/verify_all.sh
# Or run layers individually:
cargo check --workspace && cargo test --workspace
python3 -m unittest discover -s tests -q
```

---

## 🔌 Hardware Connection Guide

> [!CAUTION]
> **Galvanic Isolation Required on Direct UART Connections**: Legacy coffee appliance boards often run capacitive/non-isolated Mains dropper power supplies, leaving serial `GND` live relative to Earth. Always use an optical transceiver (`JURA USB Scanner N 010`) or insert an **`ADuM3160` / `ADuM4160` USB isolator** between your computer and any 5V USB-to-UART adapter.

### Option A: Official JURA USB Scanner (N 010)
Connect the USB scanner to any USB port (`COMx` on Windows, `/dev/ttyUSB0` on Linux). Attach the optical head to the machine's front optical port. SPECTRA auto-detects raw ASCII, 4:1 wire carrier (`0x5B` / `0xDB`), and encrypted Smart Connect modes.

### Option B: 5V USB-to-UART Adapter (FTDI FT232R, CP2102, CH340)
For machines with internal or external 4-pin service ports:
- **Baud Rate**: `9600 Baud`, 8 Data Bits, No Parity, 1 Stop Bit (`9600 8-N-1`) — with automatic `38400 8-N-1` fallback for Nivona RJ12 binary adapters, or `115200 8-N-1` for Kalerm/Jetinno commercial buses.
- **Wireless Bluetooth LE (No Cables Required)**: Toggle the top-bar **`USB` | `BLE`** switch to scan nearby **Nivona BLE (`ble://<addr>`)** and **Jura Smart Connect BlueFrog (`ble://jura:<addr>`)** machines via bundled `bleak` (with strict read-only GATT enforcement).
- **Signal Logic**: 5V TTL UART.
- **Pinout (typical 4-pin Jura service port)**:
  - Pin 1: `GND` $\rightarrow$ Adapter `GND`
  - Pin 2: `TX` (out of machine) $\rightarrow$ Adapter `RX`
  - Pin 3: `RX` (into machine) $\rightarrow$ Adapter `TX`
  - Pin 4: `+5V VCC` $\rightarrow$ *(Leave disconnected to prevent ground loops)*.

### Option C: Dangerous Prototypes Bus Pirate v3.6 (`bus_pirate.py`)
SPECTRA includes native zero-dependency Bus Pirate v3.6 auto-detection and Binary Bitbang UART (`ART1`) bridging with safe self-powered defaults (`PSU=OFF`, `pullups=OFF`):
1. Jura Pin 1 (`GND`) $\rightarrow$ Bus Pirate `GND`
2. Jura Pin 2 (`TX`) $\rightarrow$ Bus Pirate `MISO` (BP RX)
3. Jura Pin 3 (`RX`) $\rightarrow$ Bus Pirate `MOSI` (BP TX)
4. Or manually set UART mode to `9600 8N1`, macro `(3)` for transparent bridge.

---

## 🔒 Permissions on Linux

Serial adapters (`/dev/ttyUSB*`, `/dev/ttyACM*`) belong to the `uucp` group on Arch Linux (or `dialout` on Debian/Ubuntu):
```bash
# Arch / Omarchy
sudo usermod -aG uucp "$USER"

# Ubuntu / Debian
sudo usermod -aG dialout "$USER"
```
*(Log out and log back in for group membership to take effect; `./run.sh` also auto-adopts the `uucp` group when available).*

---

## 📁 Repository Structure

```text
.
├── Cargo.toml                  # Rust hybrid workspace manifest (Edition 2021)
├── pyproject.toml              # Python project metadata
├── crates/                     # Phase 3 Rust hybrid workspace
│   ├── spectra-shell/          # Native WebView2 / WebKitGTK 4.1 desktop shell
│   ├── spectra-agent/          # Embedded HTTP/1.1 gateway & sidecar reverse-proxy
│   ├── spectra-core/           # Protocol state machines, cipher, correlator & ELF tools
│   ├── spectra-hal/            # Async serial UART, 4:1 codec & ADB bridge HAL
│   └── spectra-py/             # PyO3 0.29 native Python extension (spectra_py.so / .pyd)
├── drivers/                    # Unified multi-manufacturer driver suite
│   ├── base.py                 # Common appliance driver & telemetry abstraction
│   ├── jura/                   # Jura optical, sub-bus, Smart Connect '@' & BLE (BlueFrog) driver
│   ├── nivona/                 # Nivona RJ12 binary, ASCII & BLE H* driver (42 models)
│   ├── lamanti_kl/             # Lamanti-KL (Kalerm) Modbus/ADB driver (13 models)
│   └── lamanti_jn/             # Lamanti-JN (Jetinno) binary IO driver (9 models)
├── spectra_web/                # Local HTTP/REST API server package (routes, prefs, security)
├── spectra_stats/              # Interrogation session, live sensors, decoders & EEPROM diff
├── spectra_mapper/             # Read-only EEPROM memory mapper & differential logic scope
├── spectra_hmi/                # Firmware inspector, 3-tier semantic auditor & direct llama.cpp runtime
│   ├── llama_service.py        # Direct llama-server (b12927) lifecycle, Vulkan/CPU fallback
│   └── ai_manifest.json        # SHA-256-pinned llama.cpp & Gemma 3/4 GGUF catalog
├── web/                        # 9-Tab React 18 + Vite 6 + Tailwind CSS Workstation UI
│   ├── src/                    # Components, Digital Twin SVG, Canvas Oscilloscope & EN/CS i18n
│   └── dist/                   # Pre-built production UI bundle
├── run.sh                      # Primary launcher (Native desktop app, CLI, dev, legacy GTK)
├── run_ui.sh                   # UI launcher (--app, --browser, --dev Vite HMR)
├── SPECTRA.desktop             # Portable Linux desktop entry
├── spectra_app.py              # Standalone desktop supervisor & WebView dispatcher
├── web_server.py               # Backend API server entrypoint (facade -> spectra_web/)
├── cli.py                      # Full command-line diagnostic, HMI & updater runner
├── spectra_engine.py           # Multi-manufacturer session dispatcher
├── jura_protocol.py            # 4:1 UART codec, '@'-cipher & Smart Connect handshake
├── serial_io.py                # Zero-dependency POSIX termios + pyserial transceiver
├── bus_pirate.py               # Bus Pirate v3.6 binary UART/I2C/SPI bridge
├── stats_collector.py          # Telemetry orchestrator facade (-> spectra_stats/)
├── memory_mapper.py            # Differential EEPROM mapper facade (-> spectra_mapper/)
├── hmi_inspector.py            # Firmware inspector facade (-> spectra_hmi/)
├── spectra_ai.py               # Default-OFF Local AI orchestrator (direct llama.cpp)
├── machine_library.py          # 224-model Jura & Nivona catalog & 3-layer offset resolver
├── profiles_db.py              # Profile database manager & local override store
├── profiles_data.json          # Bundled Jura EF/Article machine profile database
├── offset_db_sync.py           # Pure-stdlib Ed25519-signed EEPROM offset DB synchronizer
├── report_archive.py           # SQLite WAL + FTS5 local report & certificate archive
├── spectra_probe.py            # Read-only field capture & J.O.E. CSV auto-correlator
├── updater.py                  # Cross-platform Ed25519-verified self-updater
├── github_auth.py              # GitHub OAuth Device Flow, PAT & secure token manager
├── tls_utils.py                # Cross-platform strict TLS & Windows CryptoAPI resolver
├── version.py                  # Centralized Build YYYYMMDD.HHMM metadata
├── gui.py / gui_widgets.py     # Legacy GTK 3 desktop GUI & Cairo widgets (Linux)
├── contrib/                    # Technician & community tools (spec dumper, calibration sync)
├── scripts/                    # 4-layer verification gate (verify_all.sh)
├── tests/                      # 43 Python unittest suites (protocol, BLE, AI, archive, security)
├── docs/                       # Operator manuals, architecture handbook, specs & visuals
│   ├── USER_GUIDE.md           # Illustrated operator & technician guide (English)
│   ├── USER_GUIDE_CS.md        # Operator user guide (Czech / Čeština)
│   ├── architecture/           # System overview, protocol timing & state machines
│   ├── brand/ & images/        # Canonical Obsidian Prism logo, banners & diagrams
│   ├── models/                 # 16 verified Jura model hardware specs (.json / .md)
│   ├── JURA_MEMORY_MAP.md      # Master EEPROM & telemetry register map
│   └── FIELD_CAPTURE_GUIDE.md  # Field telemetry capture workflow
├── CHANGELOG.md                # Release changelog (English)
├── CHANGELOG_CS.md             # Release changelog (Czech)
├── DEPENDENCIES.md             # Runtime requirements & dependency reference
├── LICENSE                     # MIT License
└── README.md                   # Platform overview
```

---

## 📜 Credits & Acknowledgements

This project builds upon the shared knowledge, protocol analysis, and reverse-engineering contributions of the open-source coffee telemetry and home automation community:

- **CM-P ([jura-coffee-machine](https://github.com/CM-P/jura-coffee-machine))**: Foundational documentation and reverse-engineering of the Jura optical port, cleartext command structure (`TY:`, `RT:`, `RE:`, `AN:`, `FA:`), baud timing, and optical pinout mapping.
- **Hajo Noerenberg ([hn/jura-coffee-machine](https://github.com/hn/jura-coffee-machine)) & c't Magazin / Heise ("Kaffeemaschine gehackt")**: Pioneer research on Jura optical transceivers, `cmd2jura` bit-banging gateway routines, and embedded serial communication.
- **Jutta-Proto Project ([Jutta-Proto/protocol-cpp](https://github.com/Jutta-Proto/protocol-cpp))**: C++ reverse-engineering and protocol implementations for optical/serial and modern Bluetooth/WiFi Smart Connect communication, de-obfuscation layers, and technician test modes.
- **Ryan Alden ([ryanalden/esphome-jura-component](https://github.com/ryanalden/esphome-jura-component))**: ESPHome Jura component research for physical contact monitoring, microswitch status bit decoding, tray/tank alerts, and home automation integration.
- **AlexxIT ([AlexxIT/Jura](https://github.com/AlexxIT/Jura))**: Home Assistant custom component researching Jura Bluetooth communication, GATT protocols, and command framing.
- **makefu ([makefu/jura-connect-hass](https://github.com/makefu/jura-connect-hass)) & `jura-connect` researchers**: Reverse-engineering of Jura Wi-Fi protocol, status alert bitfields (`@TF:`), beverage parameter structures, and live maintenance indicators.
- **Otto Winter & the [ESPHome](https://esphome.io/) Project**: Research and implementation of embedded Jura UART communication and protocol timing.
- **tinaught ([Jura-Coffee-Machine-Home-Assistant](https://github.com/tinaught/Jura-Coffee-Machine-Home-Assistant)) & bpeoples**: Home Assistant integration, EEPROM word mapping, and beverage counter offsets.
- **Smart Connect Protocol Researchers**: Reverse-engineering of modern Jura bus communication, 4:1 wire carrier modulation (`0x5B` / `0xDB` base bytes), and dongle challenge-response handshake sequence.
- **Dangerous Prototypes**: Creators of the Bus Pirate hardware tool used for multi-protocol bus debugging.
- **Google Antigravity (Agy / DeepMind)**: Advanced reverse-engineering, 3-layer Rust hybrid workspace, dynamic Brew Unit position tracking, optical infrared bean hopper sensor (`AS:`) decoding, direct `llama.cpp` Gemma 3/4 integration, real-time multi-manufacturer telemetry architectures, and Windows cross-platform implementation.
- **Kaffee-Welt & Kaffeevollautomaten Forum communities**: Pioneer technician insights into the classic Jura filling loop (*"System füllen Endlosschleife"*), thermoblock NTC temperature registers, and hydraulic diagnostic fault codes.

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).
