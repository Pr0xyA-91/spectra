# SPECTRA — Codebase Deep-Dive & Module Breakdown

---

## 1. Repository Directory & File Inventory

At Phase 3 (`Build 20261215.1435`), SPECTRA is organized into a 5-crate Rust workspace, a React + Vite frontend, modular Python backend packages, and 43 automated unit/E2E test suites:

```
spectra/
├── crates/                           # Phase 3 Rust 2021 Workspace (Cargo.toml)
│   ├── spectra-shell/                # Native desktop window (tao + wry: WebView2 / WebKitGTK)
│   ├── spectra-agent/                # Embedded HTTP/1.1 gateway (hyper + tokio, reverse proxy, --pure-rust)
│   ├── spectra-core/                 # Deterministic protocol codecs, decoders, mapper, correlator, ELF
│   ├── spectra-hal/                  # Async tokio-serial HAL, 4:1 wire framing, ADB /dev/ttyS* bridge
│   └── spectra-py/                   # PyO3 native Python extension (spectra_py.so / spectra_py.pyd)
├── web/                              # React + Vite 9-tab Cyberpunk Workstation UI
│   ├── src/
│   │   ├── App.jsx                   # Heartbeat/close beacons, global error capture, debug hotkeys
│   │   ├── i18n/                     # English & Czech (cs) localization tables
│   │   └── components/
│   │       ├── SpectraWorkspace.jsx  # 9-tab workspace container & modal orchestration
│   │       ├── AiStatusBar.jsx       # Global Local AI progress & 1-click kill-switch bar
│   │       ├── DiagnosticAdvisorTab.jsx
│   │       ├── DigitalTwinSchematic.jsx
│   │       ├── OscilloscopeStripChart.jsx
│   │       ├── RawFrameInspector.jsx
│   │       ├── MemMapperTab.jsx      # Tab 08 // MEM MAPPER container
│   │       ├── HmiInspectorTab.jsx   # Tab 09 // FIRMWARE INSPECTOR container
│   │       ├── ConfigModal.jsx, DebugConsoleModal.jsx, UserGuideModal.jsx, ...
│   │       ├── workspace/            # Header, KPI ribbon, AI/telemetry/offset/update hooks & modals
│   │       ├── mem_mapper/           # EepromMatrixView, GuidedProbeView, RawSensorTelemetryView, ...
│   │       └── hmi/                  # ELF/APK audit, semantic audit, phrase explorer, patcher views
│   └── dist/                         # Pre-built production bundle served by spectra-agent / web_server.py
├── spectra_web/                      # Modular Python REST API sidecar package
│   ├── handler.py                    # HTTP handler composition, CORS/Origin & nonce validation
│   ├── routes_get.py                 # GET routes (/api/ports, /api/sensors, /api/stats, /api/machines, ...)
│   ├── routes_post_hw.py             # POST hardware/mapper/probe/HMI/lifecycle routes
│   ├── routes_post_cloud_ai.py       # POST Local AI, GitHub, offsets, prefs & self-updater routes
│   ├── sensors.py, security.py, prefs.py, state.py
├── drivers/                          # Multi-manufacturer appliance drivers
│   ├── __init__.py                   # DRIVER_REGISTRY & multi-baud detect_driver()
│   ├── base.py                       # BaseApplianceDriver, ApplianceTelemetry & data contracts
│   ├── jura/                         # JuraDriver (ASCII, @-protocol) + ble_transport.py (BlueFrog BLE)
│   ├── nivona/                       # NivonaDriver (wired RJ12 binary) + ble_transport.py (BLE H* RC4)
│   ├── lamanti_kl/                   # LamantiKLDriver (Kalerm Modbus RTU + ADB)
│   └── lamanti_jn/                   # LamantiJNDriver (Jetinno 0xFE/0xFA binary IO)
├── spectra_stats/                    # Modularized Jura telemetry & interrogation package
│   ├── calibration.py                # Optical bean sensor calibration & hardware EF tables
│   ├── decoders.py                   # Date, 0.1°C NTC, GS1 check digit, brew unit & heater evaluators
│   ├── live_sensors.py               # Fast/full live sensor polling (HZ:, AS:)
│   ├── session.py                    # JuraStatsSession & full EEPROM/Smart Connect interrogation
│   └── diff_report.py                # Baseline vs. live EEPROM diff reporting
├── spectra_mapper/                   # EEPROM Differential Mapper & Guided Hardware Probe
│   ├── engine.py                     # MemoryMapperEngine (sweep, baseline, diff, bit flips, spec save)
│   ├── guided_probe.py               # Deterministic multi-cycle sensor/latch Guided Hardware Probe
│   ├── models.py, cli_runner.py, gtk_ui.py
├── spectra_hmi/                      # Firmware Inspector & Direct llama.cpp Runtime Manager
│   ├── llama_service.py              # llama-server b12927 lifecycle, Vulkan->CPU fallback, SHA-256 downloader
│   ├── ai_manifest.json              # Pinned llama.cpp binaries & Gemma 3 / Gemma 4 GGUF catalog
│   ├── elf_tools.py, audit.py, semantic_audit.py, patcher.py, reporting.py, ...
├── contrib/                          # Field capture, CSV export & offline EEPROM recovery tools
│   ├── dump_machine_spec.py, export_register_csv.py, restore_eeprom.py, sync_community_calibrations.py
├── docs/
│   ├── architecture/                 # This handbook
│   ├── models/                       # Verified model JSON & Markdown specs
│   └── USER_GUIDE.md, USER_GUIDE_CS.md, JURA_MEMORY_MAP.md, FIELD_CAPTURE_GUIDE.md
├── tests/                            # 43 automated Python unit/E2E test suites (test_*.py)
├── spectra_app.py                    # Unified desktop launcher (prefers spectra-shell, fallback WebKit/browser/GTK)
├── web_server.py                     # HTTP server entrypoint & facade for spectra_web/
├── spectra_engine.py                 # Multi-manufacturer SpectraSession coordinator
├── serial_io.py                      # POSIX termios / pyserial / BLE / Mock transport abstraction
├── jura_protocol.py                  # 4:1 wire carrier (0x5B/0xDB), @-protocol cipher & MockJuraMachine
├── stats_collector.py                # Backward-compatible facade for spectra_stats/
├── memory_mapper.py                  # Backward-compatible facade for spectra_mapper/
├── hmi_inspector.py                  # Backward-compatible facade for spectra_hmi/
├── profiles_db.py & profiles_data.json # Factory EF/article profiles & drink/maintenance maps
├── machine_library.py                # Unified 224-model (182 Jura + 42 Nivona) 3-layer offset resolver
├── offset_db_sync.py                 # Pure-stdlib RFC 8032 Ed25519 signed Offset DB sync
├── report_archive.py                 # Local SQLite WAL + FTS5 + content-addressed report archive
├── spectra_ai.py                     # Central Local AI orchestrator (tasks, prompts, 240s soft timer)
├── spectra_probe.py                  # Field capture bundles & J.O.E. CSV/dump correlator
├── bus_pirate.py                     # Bus Pirate UART sniffing helper
├── github_auth.py, updater.py, tls_utils.py, version.py
├── cli.py                            # Headless CLI (--sensors, --diff, --list-models, --hmi-inspect, ...)
├── gui.py & gui_widgets.py           # Legacy GTK3 desktop GUI (--legacy-gtk fallback)
└── scripts/verify_all.sh             # 4-layer verification gate (Web lint+build, Rust cargo test, Python tests)
```

---

## 2. Detailed Subsystem Breakdown

### A. Phase 3 Rust Workspace (`crates/`)
* **`crates/spectra-shell/src/main.rs`**: Launches a single native desktop window using `tao` and `wry`, loading the compiled `web/dist/` bundle served via `spectra-agent`. Enforces Win32 DLL search-path hardening (`SetDefaultDllDirectories`) on Windows, embeds the RGBA icon (`ico_png.rs`), generates `SPECTRA_SIDECAR_NONCE`, spawns/monitors the Python sidecar, or runs standalone with `--pure-rust`.
* **`crates/spectra-agent/src/http_gateway.rs`**: High-concurrency `hyper 1` + `tokio` HTTP/1.1 gateway. Serves static frontend assets, handles `/api/version`, `/api/app/heartbeat`, `/api/debug/*`, and `--pure-rust` routes natively, validates `Host`/`Origin`/`Sec-Fetch-Site` + CSP, and proxies stateful Python routes with no artificial timeout on AI/sweep/HMI endpoints.
* **`crates/spectra-core/src/`**: Deterministic core modules (`jura.rs`, `nivona.rs`, `kalerm.rs`, `jetinno.rs`, `probe.rs`, `machine_library.rs`, `hmi_elf.rs`). Provides zero-allocation protocol parsers, `correlate_with_joe_ranked`, EEPROM diffing, and ARM32 `MOVW`/`MOVT` ELF string repointing.
* **`crates/spectra-hal/src/`**: `tokio-serial` async transport (`serial.rs`), USB-first port ranking, and loopback-only ADB socket bridging (`adb.rs`).
* **`crates/spectra-py/src/lib.rs`**: PyO3 bridge exporting `spectra_core` and `spectra_hal` routines to Python as `spectra_py`.

### B. Primary Frontend (`web/src/`) & Modular REST Sidecar (`spectra_web/`)
* **React + Vite UI (`web/src/`)**: 9-tab bilingual (`en` / `cs`) workstation:
  1. `01 // OVERVIEW`: Health scorecard, Diagnostic Advisor, 1-click Service Certificate, Local AI bench triage / handoff summary / visual photo triage, and inline J.O.E. CSV/screenshot offset calibration.
  2. `02 // SENSORS & OSCILLOSCOPE`: Device-aware SVG Digital Twin (`DigitalTwinSchematic.jsx`), HTML5 Canvas `TB1`/`TB2` & flow oscilloscope (`OscilloscopeStripChart.jsx`), AI curve anomaly analysis, `AS:` calibration, and `RawFrameInspector.jsx`.
  3. `03 // BEVERAGES`, `04 // MAINTENANCE`, `05 // ALERTS`, `06 // IDENTITY`: Decoded counters, wear gauges, active vs. latched faults, and GS1/EF/Display Sub-MCU identity.
  4. `07 // COMMAND INJECTOR`: Read-safe interactive terminal supporting Jura ASCII, `$:`, and Nivona read-only EFSP commands (`SVE`, `SF`, `SEL`, `SEQ`, `SER`, `SMA`, `SMI`).
  5. `08 // MEM MAPPER`: 512-word EEPROM heatmap, baseline diff, AI Explain Diff, Raw Sensor Comparator, and **`03 // GUIDED HARDWARE PROBE`** (`GuidedProbeView.jsx`).
  6. `09 // FIRMWARE INSPECTOR`: Multi-format `ELF32`, `APK`, and `MCU .bin` analyzer, 3-tier semantic localization audit, Phrase Explorer, and non-destructive patcher.
* **REST Sidecar (`spectra_web/`)**: Split cleanly across `handler.py`, `routes_get.py` (telemetry, exports, BLE/USB port scanning, mapper/probe/HMI/archive queries), `routes_post_hw.py` (interrogation, sweeps, read-safe commands, guided probe steps, HMI actions), `routes_post_cloud_ai.py` (Local AI, GitHub OAuth/upload/issue reporting, offset calibration/sync, updater), `sensors.py`, `security.py`, `prefs.py`, and `state.py`.

### C. Transport & Multi-Manufacturer Drivers (`serial_io.py`, `jura_protocol.py`, `drivers/`)
* **`serial_io.py`**: Unified transport supporting Linux POSIX `termios`, Windows/cross-platform `pyserial`, USB-first port ranking (`_windows_port_rank`), exclusive port locking (`SerialPortLockedError`), read-only command validation, BLE wrapper connections (`ble://<addr>`, `ble://demo`, `ble://jura:<addr>`, `ble://jura:demo`), and offline demo machines.
* **`drivers/`**: Implements `BaseApplianceDriver` contracts (`probe`, `read_live_sensors`, `read_telemetry`) across:
  * `drivers/jura/` (`driver.py` + `ble_transport.py`)
  * `drivers/nivona/` (`driver.py` + `ble_transport.py`, including `MockNivonaEFSPMachine` & BLE mocks)
  * `drivers/lamanti_kl/driver.py` (Kalerm Modbus RTU + ADB)
  * `drivers/lamanti_jn/driver.py` (Jetinno binary IO)

### D. Telemetry, Memory Mapping, Catalog & Archive Engines
* **`spectra_engine.py` & `spectra_stats/`**: `SpectraSession` dispatches non-Jura/multi-manufacturer sessions via `detect_driver()`, while `JuraStatsSession` handles full Jura Top-Tronic & Smart Connect interrogation, 10 Hz / `1.1s` live sensor polling, date/NTC/GS1 decoding, and EEPROM diff reports.
* **`spectra_mapper/`**: `MemoryMapperEngine` performs full EEPROM sweeps, captures reference baselines, tracks bit flips, and saves verified specs to `docs/models/`. `guided_probe.py` runs multi-cycle component actuation probes across `IC:`, `HZ:`, `CS:`, `AS:`, `RE:0028`, `@TF:`, and targeted latch registers.
* **`machine_library.py` & `offset_db_sync.py`**: Merges `profiles_data.json`, `docs/models/*.json`, synced signed offset packs (`~/.config/spectra/synced_offsets_db.json`), and local technician overrides (`~/.config/spectra/eeprom_overrides.json`) across 224 Jura + Nivona models with pure-stdlib RFC 8032 Ed25519 verification.
* **`report_archive.py`**: Zero-dependency SQLite WAL + FTS5 archive (`reports_index.sqlite3` + `reports_blobs/`) for fast serial lookup and diacritic-aware full-text search across service reports and certificates.

### E. Local AI & Firmware Inspector (`spectra_ai.py`, `spectra_hmi/`)
* **`spectra_hmi/llama_service.py`**: Manages `llama-server` (`b12927`) on `127.0.0.1:11435`, verifies engine and Gemma 3/4 GGUF downloads via HTTPS allowlists + pinned SHA-256 digests (`ai_manifest.json`), and runs automatic Vulkan-to-CPU fallback.
* **`spectra_ai.py`**: Default-OFF orchestrator powering bench triage, customer summaries, photo triage, telemetry curve anomaly analysis, diff explanations, guided probe planning/analysis, and J.O.E. label correlation—publishing live progress (`elapsed_seconds`, `tok_per_sec`, `time_limit_exceeded`) to `AiStatusBar` and `AiSlowLimitModal`.

### F. CLI, Legacy GTK3, Contrib & Verification
* **`cli.py`**: Headless automation supporting `--sensors`, `--diff`, `--list-ports`, `--list-models`, `--demo --demo-model`, `--hmi-inspect`, `--check-update`, and JSON/CSV/TXT exports.
* **`gui.py` & `gui_widgets.py`**: Legacy GTK3 interface with Cairo Digital Twin and strip charts (`--legacy-gtk` fallback).
* **`contrib/`**: `dump_machine_spec.py`, `export_register_csv.py` (annotated CSV exporter masking identity words `0x0030`–`0x0032` by default), `restore_eeprom.py` (guarded non-destructive writer with `--dry-run`, pre-write backups, and `AN:0B` checksum rebuild), and `sync_community_calibrations.py`.
* **`tests/`**: 43 `test_*.py` suites covering protocol fuzzing, security/path safety, multi-manufacturer wired + BLE transports, Rust PyO3 parity, Guided Probe, Local AI E2E mocks, Ed25519 sync, and SQLite archive scale.
