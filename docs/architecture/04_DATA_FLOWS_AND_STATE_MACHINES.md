# SPECTRA — Data Flows, State Machines & Telemetry Pipelines

---

## 1. Multi-Manufacturer Detection & Interrogation State Machine

Connection probing begins in `drivers/__init__.py` (`detect_driver()`) or `JuraStatsSession` (`spectra_stats/session.py`), adapting automatically to wired USB-UART, RJ12, ADB, or Bluetooth LE links:

```mermaid
stateDiagram-v2
    [*] --> OpenTransport: Select USB (/dev/ttyUSB*, COM*) or BLE (ble://...)
    
    OpenTransport --> CheckBLE: Is port ble:// ?
    CheckBLE --> JuraBLE: ble://jura:<addr> (ABOUT_MACHINE 5a401531 + 8s P_MODE)
    CheckBLE --> NivonaBLE: ble://<addr> (HU Setup + HV/HX/HR/HA RC4)
    CheckBLE --> DetectWired: Wired Serial / Optical / ADB
    
    state DetectWired {
        [*] --> Probe9600: Probe at 9600 8N1
        Probe9600 --> NivonaSerial: NivonaDriver SVE -> '0573...' (SF, SEL)
        Probe9600 --> JuraASCII: JuraDriver TY: -> 'ty:EF...'
        Probe9600 --> JuraSmartConnect: JuraDriver @T0 -> '@t0' (0x5B / 0xDB 4:1)
        Probe9600 --> KalermModbus: LamantiKLDriver Modbus RTU
        Probe9600 --> JetinnoBin: LamantiJNDriver 0xFE/0xFA
        Probe9600 --> AltBaudSweep: No reply -> try 38400 / 115200 8N1
        AltBaudSweep --> NivonaSerial: Match at 38400
        AltBaudSweep --> KalermModbus: Match at 115200
        AltBaudSweep --> JetinnoBin: Match at 115200
    }
    
    JuraASCII --> JuraSweep: 8-bit (RT:00..F0) or 16-bit (RT:0000..01F0) + TY$: + RE:
    JuraSmartConnect --> SmartSweeps: @T1 -> @t2: -> @T3: then @TR:32,xx / @TG: / @TF:
    JuraBLE --> JuraBLEStats: STATISTICS_CMD/DATA (1533/1534) + MACHINE_STATUS (1524)
    NivonaSerial --> NivonaBlocks: SER 0..15 (256B blocks) + SMA/SMI live IO
    NivonaBLE --> NivonaBLERead: HR 200..221, 101..106, 600..641, 500..504 + HX
    KalermModbus --> BuildTelemetry
    JetinnoBin --> BuildTelemetry

    JuraSweep --> BuildTelemetry
    SmartSweeps --> BuildTelemetry
    JuraBLEStats --> BuildTelemetry
    NivonaBlocks --> BuildTelemetry
    NivonaBLERead --> BuildTelemetry

    BuildTelemetry --> ResolveCatalog: machine_library (Override > Synced > Bundled)
    ResolveCatalog --> [*]: Return Structured Diagnostic Summary
```

---

## 2. React Web UI, `spectra-agent` Gateway & Live Polling Pipeline

In normal desktop execution, the React workspace (`web/src/components/workspace/useHardwareTelemetry.js`) communicates with the Python REST sidecar (`spectra_web/`) through the Rust `spectra-agent` HTTP/1.1 reverse proxy (`crates/spectra-agent/src/http_gateway.rs`):

```mermaid
sequenceDiagram
    autonumber
    participant UI as React UI (useHardwareTelemetry)
    participant Agent as Rust spectra-agent (:8080/dyn)
    participant API as Python Sidecar (spectra_web/)
    participant Link as serial_io / Bleak / HAL
    participant HW as Coffee Appliance

    Note over UI,API: Transport Mode Selection (USB vs. BLE)
    alt USB Mode (default)
        UI->>Agent: GET /api/ports
        Agent->>API: Proxy GET /api/ports
        API->>Link: list_serial_ports()
        API-->>UI: ["/dev/ttyUSB0...", "DEMO / SIMULATION"]
    else BLE Mode
        UI->>Agent: GET /api/ports?ble=1
        Agent->>API: Proxy GET /api/ports?ble=1
        API->>Link: BleakScanner.discover(3.5s)
        API-->>UI: ["ble://<addr> (Nivona)", "ble://jura:<addr>", ...demos]
    end

    Note over UI,HW: Continuous 1.1s Live Telemetry Loop
    loop Every 1100 ms (when polling active, single in-flight guard)
        UI->>Agent: GET /api/sensors?port=...&fast=1
        Agent->>API: Proxy GET /api/sensors (60s cap)
        API->>Link: Acquire _session_lock
        Link->>HW: HZ:/AS: or Nivona Serial SMA/SMI or BLE HX/STATUS
        HW-->>Link: Raw telemetry frame
        Link-->>API: Decoded sensors, switches & NTC °C
        API-->>UI: JSON telemetry + capabilities
        UI->>UI: Update KPI Ribbon, DigitalTwinSchematic & OscilloscopeStripChart
    end
```

* **`spectra-agent` Security & Timeouts**: Enforces `Content-Security-Policy`, `Host` / `Origin` / `Sec-Fetch-Site` checks, and `SPECTRA_SIDECAR_NONCE`. Standard routes use a 60 s upstream response cap, while `/api/ai/*`, `/api/stats`, `/api/mapper/sweep`, `/api/offsets/calibrate`, `/api/export`, and `/api/hmi/*` routes have **no hard gateway timeout** so slower operations never drop mid-flight.
* **Single In-Flight Guard**: `useHardwareTelemetry.js` prevents overlapping `/api/sensors` requests when a serial or BLE link responds slowly, and `spectra_web` serializes physical port access via `_session_lock` so interrogation sweeps never collide with live polling.

---

## 3. Identifier Synthesis (Jura GS1 & Nivona Serial Resolution)

1. **Jura Top-Tronic**: Combines EEPROM `0x30`/`0x0030` (Appliance Number), `0x31`/`0x0031` (Serial Word), `0x32`/`0x0032` (packed 16-bit Production Date: `Year = 1990 + (val >> 9)`, `Month = (val >> 5) & 0x0F`, `Day = val & 0x1F`), and the profile's 5-digit Article Number (`07610917` + article + Modulo-10 GS1 check digit via `calculate_gs1_check_digit()`) to synthesize AI `(01)` GTIN-14 and AI `(21)` serial identifiers.
2. **Nivona Serial / BLE**: Reads `SEL` (wired) or `HA` / Device Info (BLE) serial string; the leading 3 digits (e.g., `758...` $\to$ `0758`) resolve the exact CafeRomatica model in `NIVONA_MODEL_CATALOG`, falling back to `SF` ident and `SVE` `EF` type code.

---

## 4. Guided Hardware Probe (`08 // MEM MAPPER`) & Differential Mapper

`spectra_mapper/guided_probe.py` + `spectra_mapper/engine.py` allow technicians to discover unknown digital switches, analog thresholds, or EEPROM latch words deterministically without write commands:

```mermaid
stateDiagram-v2
    [*] --> StartProbe: POST /api/mapper/probe/start (select component & cycles)
    StartProbe --> CalibrateNoise: POST /api/mapper/probe/calibrate_noise (idle baseline samples)
    
    state ActuationCycles {
        CalibrateNoise --> PollLive: Technician actuates / restores component (3-4 cycles)
        PollLive --> CaptureWindow: POST /api/mapper/probe/poll & /capture\n(IC:, HZ:, CS:, AS:, RE:0028, @TF:, optional latch words)
        CaptureWindow --> IsolateDelta: Filter idle noise bits & isolate exact toggled bit or ADC threshold
        IsolateDelta --> PollLive: Next cycle
    }

    IsolateDelta --> LiveTest: GET /api/mapper/probe/live_test (real-time verification)
    LiveTest --> AiSynthesis: Optional POST /api/mapper/probe/ai_analyze
    AiSynthesis --> PersistMap: POST /api/mapper/probe/save -> custom_sensor_mappings & exportable sensor_map
    PersistMap --> [*]
```

In parallel, `MemoryMapperEngine` supports full EEPROM sweeps (`RT:` on Jura, `SER 0..15` on Nivona), reference baseline capture, bit-flip diffing, and immediate persistence into `docs/models/<EF>_*.json`.

---

## 5. Opt-In Default-OFF Local AI (`llama.cpp`) & Slow-CPU UX Flow

SPECTRA keeps Local AI strictly **OFF** at boot (`_ai_enabled = False`). When enabled in `CONFIG -> Local AI`:

```mermaid
sequenceDiagram
    autonumber
    participant UI as React UI (SpectraWorkspace + AiStatusBar)
    participant Agent as Rust spectra-agent
    participant AI as spectra_ai.py + llama_service.py
    participant Engine as llama-server b12927 (127.0.0.1:11435)

    UI->>Agent: POST /api/ai/toggle (enable=true)
    Agent->>AI: Proxy toggle
    AI->>Engine: Spawn llama-server (try Vulkan --ngl auto, fallback CPU --ngl 0)
    Engine-->>AI: /health OK

    UI->>Agent: POST /api/advisor/ai_triage (or /api/ai/*)
    Agent->>AI: Proxy with uncapped upstream timeout
    AI->>Engine: Stream /v1/chat/completions

    loop Every 750-1000 ms while task active
        UI->>Agent: GET /api/ai/status
        Agent->>AI: Read _task_state (percent, tok_per_sec, elapsed_seconds)
        AI-->>UI: Update global AiStatusBar
        alt elapsed_seconds >= 240s (4-min soft limit)
            UI->>UI: Show non-blocking AiSlowLimitModal
            Note over UI: User may click Continue (keep streaming)<br/>or Turn AI Off (immediate cancel + server stop)
        end
    end

    Engine-->>AI: Final completion
    AI-->>UI: Structured AI response (auto-unload if configured)
```

* **Resilient Cancellation**: Clicking **Turn AI Off** in `AiStatusBar` or `AiSlowLimitModal` increments `_cancel_epoch`, aborts the active task, and terminates `llama-server` immediately to reclaim 100% of RAM/VRAM.
