# SPECTRA User Guide (English)

> **Friendly Workshop & Service Manual** · Applies to **SPECTRA Build `20261231.0942`** and newer.
>
> This guide is written in plain, everyday English — no engineering background required. It walks you step by step through starting SPECTRA, reading a coffee machine safely, printing customer service certificates, exporting files, connecting to GitHub, and reporting issues.

---

## Table of Contents

1. [What Is SPECTRA & Quick Start](#1-what-is-spectra-quick-start)
2. [Safety Rules, Connecting a Machine & DEMO Mode](#2-safety-rules-connecting-a-machine-demo-mode)
3. [Finding Your Way Around the Main Screen](#3-finding-your-way-around-the-main-screen)
4. [Complete Tour of All 9 Tabs](#4-complete-tour-of-all-9-tabs)
5. [Printing a Customer Service Certificate (Print & PDF)](#5-printing-a-customer-service-certificate-print-pdf)
6. [Exporting Data, Ticket Numbers & Diagnostic Bundles](#6-exporting-data-ticket-numbers-diagnostic-bundles)
7. [Local AI & Fixing Wrong Drink Counters (Offsets)](#7-local-ai-fixing-wrong-drink-counters-offsets)
8. [How to Connect to GitHub (Step-by-Step)](#8-how-to-connect-to-github-step-by-step)
9. [How to Report a Bug or Request a Feature](#9-how-to-report-a-bug-or-request-a-feature)
10. [Settings, Machine Library & One-Click Updates](#10-settings-machine-library-one-click-updates)
11. [Debug Console (`🐞`) & Quick Troubleshooting (FAQ)](#11-debug-console-quick-troubleshooting-faq)

---

## 1. What Is SPECTRA & Quick Start

**SPECTRA** is a service diagnostic tool for automatic coffee machines covering **224 cataloged machines (182 Jura + 42 Nivona)** plus **Kalerm / Lamanti-KL** and **Jetinno / Lamanti-JN** driver support over both wired service ports and wireless Bluetooth LE (BLE).

In everyday workshop work, SPECTRA helps you:
- **Read drink & maintenance counters** — instantly see how many coffees, milk drinks, cleanings, and descalings a machine has completed.
- **Check live sensors & temperatures** — inspect heater temperatures, brew unit position, water flow, drip tray, water tank, and safety switches in real time.
- **Print a customer service certificate** — generate a clean, print-ready A4 or PDF summary sheet in one click.
- **Save & archive job data** — export files tagged with your workshop ticket number to Excel (`.csv`), plain text (`.txt`), or a full memory backup (`.json`).
- **Fix misread drink counters** — if a newer board revision stores counters at different memory addresses, SPECTRA can calibrate them automatically.
- **Stay updated & report issues** — download updates or submit bug reports right inside the app.

### How to Launch SPECTRA

| System | First-Time Installation | Daily Startup |
| :--- | :--- | :--- |
| **Windows** | Run the installer `spectra_setup_build....exe` and follow the prompt. | Click the **SPECTRA** shortcut on your Desktop or Start Menu (`spectra.exe`). |
| **Linux** | Open the SPECTRA folder (cloned or extracted archive). | Run `./run_ui.sh` inside the SPECTRA folder. Your browser opens automatically. |

### First Launch, Built-In Help & Interactive Tour

The very first time you open SPECTRA, a short **7-Step Interactive Guide** pops up to walk you through the basics.
- Anytime later, click **`HELP`** in the top bar to open this full illustrated manual — you can browse chapters, search by keyword, switch between English and Czech, or launch the **Interactive Tour** again.
- You can also reopen the tour from **`CONFIG` → `Launch Interactive Guide`**.

![Interactive first-run tour inside SPECTRA](images_en/16_interactive_guide.webp)

> [!TIP]
> **Switching Language & Screen Zoom:**
> - Switch the entire interface between **English (EN)** and **Čeština (CS)** at the top of **`CONFIG`**.
> - If buttons look too small on a laptop (or too large on a big monitor), click **`📐 AUTO (100%)`** in the top-right bar to cycle comfortable zoom levels (`85%`, `100%`, `115%`, or `AUTO`).

---

## 2. Safety Rules, Connecting a Machine & DEMO Mode

> [!CAUTION]
> **Critical Electrical Safety Warning (230 V / Mains Power):**
> The service port on Jura coffee machines is **not always electrically isolated from mains voltage**.
> **ALWAYS** connect your computer using either an **official Jura optical service scanner (N 010)** or a **galvanically isolated USB-to-UART adapter**. Never plug an unisolated wire adapter directly into a live machine!

> [!WARNING]
> **Never open the same serial cable in two programs at once:**
> If two diagnostic apps access the same port (e.g. `COM3` or `/dev/ttyUSB0`) simultaneously, their messages collide on the cable and can accidentally put the coffee machine into standby or interrupt readings.

### Connecting a Real Coffee Machine (Wired USB or Wireless BLE)

#### Option A: Wired USB / Service Port (Jura, Nivona RJ12, Kalerm, Jetinno)
1. **Plug in your service cable** (optical scanner N 010 or galvanically isolated USB adapter) into your PC and into the coffee machine's service port:
   - **Jura**: Plain-ASCII optical or `@` Smart Connect service port (`9600 8-N-1`).
   - **Nivona Wired RJ12**: Binary framed protocol with automatic **`9600` / `38400` baud** detection, live sensors & switches, 2048-word EEPROM, and 16-block Capture Bundles.
2. **Power on the machine** using the main power switch (most Jura and Nivona machines respond over the service port both when powered on and in standby).
3. Ensure the top-bar transport switch is set to **`USB`**, click the **port dropdown** (next to **`REFRESH`**), and select your cable (`COM3` on Windows, `/dev/ttyUSB0` or `/dev/ttyACM0` on Linux — click `↻` if plugged in after opening SPECTRA).
4. Click the purple **`⚡ INTERROGATE`** button. SPECTRA auto-detects the manufacturer and reads the model, drink counters, maintenance history, alerts, and live sensors.

#### Option B: Wireless Bluetooth LE (`BLE` Mode)
1. Click **`BLE`** in the top-bar **`USB` | `BLE`** switch (scans nearby machines via `/api/ports?ble=1` instead of `/api/ports`) and click `↻` to scan if needed:
   - **Nivona BLE (`ble://<addr>`)**: Uses **Just-Works** pairing for read-only live telemetry, beverage/maintenance counters, and fault counters (`HR 500..504`). Brew and write commands are strictly refused for safety.
   - **Jura Smart Connect BLE (`ble://jura:<addr>`)**: Uses the **BlueFrog** read-only GATT transport for wireless diagnostics with strict write refusal.
2. Select your machine in the dropdown and click **`⚡ INTERROGATE`**.

### Practice Safely Without a Machine (`DEMO` Mode)

No coffee machine on your desk right now, or training a new coworker? SPECTRA includes **11 wired demo models** and **2 wireless BLE demo targets**:
- **USB mode (`11 wired demos`)**: Choose from **`DEMO / SIMULATION (Jura Impressa XJ5)`**, **`Jura Z6`**, **`Jura S8`**, **`Jura S8 Smart Connect`**, **`Jura WE8`**, **`Jura E8`**, **`Jura ENA 7`**, **`Jura Z10`**, **`Nivona NICR768`**, **`Lamanti-KL X680C`**, or **`Lamanti-JN JL300`**.
- **BLE mode (`2 wireless demos`)**: Choose **`ble://demo (Nivona BLE Demo)`** or **`ble://jura:demo (Jura Smart Connect BLE Demo)`**.

Select any demo entry and click **`⚡ INTERROGATE`** — every tab, live chart, service certificate, and export works identically to real hardware with zero risk.

---

## 3. Finding Your Way Around the Main Screen

Once a machine is read, the workspace is organized into four clean zones:
1. **Top Control Bar** — port selector, main actions, Help, Settings, and Issue reporting.
2. **9 Live Status Tiles (KPI Cards)** — instant glance at the most important machine vitals.
3. **9 Workspace Tabs (`01` to `09`)** — switch between everyday workshop screens and specialist tools.
4. **Bottom Status Bar** — connection status, quick heater/flow/brew-unit readings, and last update timestamp.

![SPECTRA main workspace showing the top bar, 9 status tiles, and 01 Overview tab](images_en/01_overview.webp)

### Top Control Bar — Every Button Explained

| Button / Indicator | What It Does |
| :--- | :--- |
| **`BUILD 20261215.1435`** | Your currently installed SPECTRA build number. Clicking it opens the Update checker. |
| **Live Activity Pill** *(colored badge next to build)* | Shows in real time what SPECTRA is currently doing (see color table below). |
| **`UPDATE`** *(or pulsing green `UPDATE (build)`)* | Checks for a newer SPECTRA build and lets you install it cleanly in one click. |
| **`DB +N`** *(purple `OFFSET DB` sync badge)* | Appears when new Ed25519-signed community machine offsets are available; click to review and sync. |
| **`USB` \| `BLE` Switch** | Switches port discovery between wired USB/serial cables (`/api/ports`) and wireless Bluetooth LE (`/api/ports?ble=1`). |
| **Port Dropdown + `↻`** | Pick your USB cable, BLE address (`ble://...`), or one of the 13 `DEMO` profiles. Click `↻` to rescan. |
| **`REFRESH`** | Reads live sensors once right now (temperatures, flow, microswitches, brew unit position). |
| **`POLLING` / `START POLL`** | Toggles continuous live monitoring every ~1 second. Green **`POLLING`** means live readings are streaming. |
| **`⚡ INTERROGATE`** | **Your main daily button.** Performs a complete memory (EEPROM) read: model, drinks, maintenance, alerts, and sensors. |
| **`DISCONNECT`** | Safely releases the active serial or BLE connection, stops polling, and lets you keep or clear loaded data. |
| **`REPORT`** | Opens a clean, print-ready **Service Certificate** (also persisted in the local SQLite WAL + FTS5 Report Archive). |
| **`EXPORT`** | Opens the export window to save `.json`, `.csv`, or `.txt` files (with optional ticket prefix) or capture a full EEPROM backup. |
| **`📦 FIRMWARE INSPECTOR`** | Quick jump to tab `09` for checking touchscreen firmware & translation quality *(advanced tool)*. |
| **`AI: OFF` / `AI: ON`** | Quick power switch for Local AI. Stays **OFF by default** so it uses zero extra RAM until you need it. |
| **`CONFIG`** | Opens Settings: UI language, Local AI models, 224-machine library, GitHub login, offset calibrations, and Updates. |
| **`HELP`** | Opens this **built-in illustrated User Guide** (searchable, English & Czech) plus a shortcut to the 7-step Interactive Tour. |
| **`📐 AUTO (100%)`** | Cycles screen zoom (`AUTO`, `85%`, `100%`, `115%`) so everything fits comfortably on any screen size. |
| **`🐞`** *(red bug icon)* | Opens the **Process & Diagnostics Monitor** (live log useful when troubleshooting). |
| **`ISSUE`** | Opens the quick form to report a bug, wrong counter, unsupported model, or feature idea directly to GitHub. |

### Live Activity Pill Colors (Next to the Build Number)

| Badge | Color | What SPECTRA Is Doing |
| :--- | :--- | :--- |
| **`MONITORING`** | Green | Live sensor telemetry is refreshing automatically every second. |
| **`READING 45%`** | Purple | Reading machine memory (EEPROM) — wait a few seconds and do not unplug the cable. |
| **`AI WORKING`** | Blue / Purple | Local AI is generating a summary or matching counter offsets. |
| **`GITHUB SYNC`** | Blue | Submitting a diagnostic bundle or issue report to GitHub. |
| **`UPDATING 60%`** | Cyan | Downloading or installing a SPECTRA software update. |
| **`COMM ERROR`** | Red | The machine is not replying — check cable seating, power switch, and selected port. |
| **`READY` / `IDLE`** | Gray / Green | Standing by for your next action. |

### The 9 Top Status Tiles Explained

| Status Tile | What It Measures | Practical Workshop Tip |
| :--- | :--- | :--- |
| **1. ☕ TOTAL PREPS** | Total preparations dispensed (smaller text underneath shows total cups). | Double drinks (`2 Coffees`) count as 1 preparation but 2 cups. Standalone hot water/steam counts in preps, not coffee cups. |
| **2. 🔥 TB1 HEATER** | Live temperature of the main coffee thermoblock (°C). | A heated, ready machine sits between **80 °C and 115 °C** (`Ready to Brew`). A cold machine shows room temperature. |
| **3. ⚙️ BU ENCODER** | Brew unit position in encoder ticks plus current mechanical zone. | At rest, look for `Home / Mill Position` (e.g. `226 / 638`). During a brew cycle the tick count smoothly tracks piston travel. |
| **4. 🌊 WATER FLOW** | Live water flow rate (`ml/s`) and dispensed volume. | Shows `0.0 ml/s` at rest. During a rinse or coffee brew it should rise smoothly — staying at zero points to a blockage or faulty flowmeter. |
| **5. 💧 WATER TANK** | Float switch reading for water level. | **`WATER OK`** = tank inserted with water. Turns red if empty or removed. |
| **6. 📥 DRIP TRAY** | Contact switch for drip tray & grounds drawer. | **`INSERTED`** = properly seated. If it reads missing while inserted, clean the rear brass contact springs with isopropyl alcohol (IPA). |
| **7. 🫘 BEAN HOPPER** | Bean hopper sensor status. | On **XJ5 / XJ9 (`EF518`)** machines this shows green **`LOCAL (EF518D)`** — this is **normal**! On those models, the bean sensor wires directly into the front display board and is not sent over the service cable. Check the machine's LCD for "Fill Beans". |
| **8. 🧼 CLEANINGS** | Total cleaning tablet cycles completed. | Quick sanity check on how regularly the customer cleaned the brew group. |
| **9. 🧪 DECALCS** | Total descaling cycles completed. | Thousands of cups with `0` descalings (and no filter) is a strong sign of scale buildup inside the heater or valve. |

---

## 4. Complete Tour of All 9 Tabs

Tabs are arranged from everyday workshop screens (`01` through `06`) to specialist engineering tools (`07` through `09`).

---

### `01 // OVERVIEW` *(Everyday Work)*

Your main home screen after clicking **`⚡ INTERROGATE`**. At the top (see Chapter 3 screenshot) you get:
- **Executive Appliance Health Scorecard (`0–100`)** — an instant health score (e.g. `95 / 100 EXCELLENT HEALTH`), detected model name, protocol, and power rating.
- Quick action buttons: **`RUN LIVE HEALTH CHECK`** *(tagged `EEPROM ONLY` right after a fast data-pull — click it whenever you want to run live hardware sensor & DIN-ISO tolerance checks without slowing down routine reads)*, **`VIEW / PRINT SERVICE CERTIFICATE`**, and **`EXPORT DIAGNOSTIC DATA`**.
- **Beverage Recipe Analytics** (right column) — visual bar breakdown of every drink prepared, color-coded by coffee, milk specialties, and hot water.

Scrolling down on `01 // OVERVIEW` reveals three more practical workshop panels:

![Lower section of 01 Overview showing Health Advisor, Technician Checklist, and Local AI panel](images_en/02_ai_and_offsets.webp)

- **Automated Diagnostic Health Advisor** — checks hydraulic scale wear, brew unit encoder behavior, and key indicators, giving plain-English recommendations.
- **Technician Field Service Checklist** — interactive checkboxes (hoses, thermal cutoffs, descaling check, cleaning drip tray contacts with IPA) you can tick off as you work.
- **Local AI Bench Triage, Summary & Offset Calibrator** — click **`ENABLE AI`** whenever you want a plain-English customer summary, smart fault triage, or counter offset calibration (details in [Chapter 7](#7-local-ai-fixing-wrong-drink-counters-offsets)).

---

### `02 // SENSORS & OSCILLOSCOPE` *(Everyday Work / Diagnostics)*

Live inspection of every physical sensor and mechanical component inside the coffee machine.

![02 Sensors and Oscilloscope tab showing interactive Digital Twin and live temperature chart](images_en/03_sensors_oscilloscope.webp)

- **Multi-Topology Digital Twin Schematic (left)** — an interactive live diagram that automatically adapts to **Jura Single-Heater**, **Jura Dual-Heater**, **Jura Smart Connect**, **Nivona (RJ12 / BLE)**, **Kalerm Modbus Dual**, and **Jetinno Vending IO**. **Click any part on the diagram** (TB1 Heater, TB2 Steam Heater, Brew Unit, Flowmeter, Water Tank, Drip Tray, Bean Hopper) to display its detailed measurements and status in the **Deep Component Inspector** below.
- **Real-Time Oscilloscope & Strip Chart (right)** — plots live heater temperatures (TB1, TB2) and water flow over time. Great for spotting unstable temperature sensors or heating dropouts during a test brew. Use **`PAUSE`** / **`RESUME`** and **`CLEAR`** anytime.
- **Real-Time Bus Event Stream** — timestamped live log of incoming sensor packets.

Scroll down on `02 // SENSORS & OSCILLOSCOPE` to inspect individual switches and safety circuits:

![Lower section of 02 Sensors showing AS: NTC self-test, Raw Frame Inspector, Microswitches, and Fault Registers](images_en/03b_sensors_bottom.webp)

- **Coffee Heater NTC Diagnostic Sensor (`AS:`)** — verifies the coffee heater temperature sensor using the board's built-in `+6.0%` calibration shunt resistor. Green **`NOMINAL (+6.0% OK)`** confirms healthy NTC readings.
- **Live Raw Telemetry Frame Inspector** — expandable technical frame view with a one-click **`COPY SNAPSHOT`** button if support ever asks for raw telemetry.
- **Live Physical Microswitches & Interlocks** — clear status row for every physical switch (water tank, drip tray, beans, flowmeter, brew state, encoder, CLARIS filter).
- **Component Fault & Safety Test Registers** — live check across 20 safety registers (heater NTC short/open checks, rotary valve state, front panel keys, etc.).

---

### `03 // BEVERAGES` *(Everyday Work)*

Full table of every beverage counter stored in the machine's memory, with search box, exact quantities, share percentages, and serving category.

![03 Beverages tab showing searchable drink preparation registry](images_en/04_beverages.webp)

> [!NOTE]
> **Why do "Total Preps" and "Total Cups" sometimes differ?**
> - **Total Preps** includes every single dispense — including standalone hot water, tea water, steam, or milk foam.
> - **Total Coffee Cups** counts only coffee-based drinks (espresso, coffee, ristretto, cappuccino, latte macchiato, etc.). Double coffee drinks (`2 Espressi`, `2 Coffees`) count as 1 preparation and 2 cups.

---

### `04 // MAINTENANCE` *(Everyday Work)*

Shows all completed maintenance cycles (coffee cleaning, thermoblock descaling, CLARIS filter status, milk-system cleaning) plus universal EEPROM wear progress bars (`100%` = service due) and the **Extended Mechanical & Wear Telemetry** panel (operating hours, cumulative grinder runtime, coffee & filter water liters, power-on cycles, Brew Unit initializations + per-100-cups ratio, and configured water hardness).

![04 Maintenance tab showing cleaning and descaling cycles](images_en/05_maintenance.webp)

This tab makes it easy to review maintenance history and mechanical wear with a customer and verify whether regular cleaning and descaling have been performed.

---

### `05 // ALERTS` *(Everyday Work)*

Displays active blocking alerts (e.g., drip tray missing, empty water tank, full grounds container) alongside decoded EEPROM historical error counters and safety register status.

![05 Alerts tab showing nominal ready status and historical register audit](images_en/06a_alerts.webp)

- When everything is healthy, you see a green checkmark with **`READY`** (`System Nominal / Ready to Brew`).
- If something blocks brewing, a red **`ALARM`** card explains exactly what needs attention.

---

### `06 // IDENTITY` *(Everyday Work)*

The machine's electronic "birth certificate" — all identification details gathered in one place.

![06 Identity tab showing model name, firmware TY string, EF code, and serial number](images_en/06b_identity.webp)

Includes **Machine Model**, **Firmware String (`TY:`)**, **EF Code** *(essential when ordering replacement logic boards!)*, **Display / Sub-MCU (`TY$:`) & Board Interlock verification** *(flags mismatched mainboard and display boards)*, **Protocol Mode**, **Power Rating**, **Serial / EAN**, **Active Port**, and the **Machine Settings Snapshot (EEPROM Configuration)** grid (language, auto switch-off timer, CLARIS filter active state, volume unit, water hardness, energy save mode, rinse settings, clock format, display brightness, and MDB payment).

---

### `07 // COMMAND INJECTOR` *(Advanced Tool)*

*You do not need this tab for routine service work.* It lets experienced technicians send direct read-only diagnostic commands to the board and inspect raw replies:
- **Jura read-only commands**: `TY:`, `HZ:`, `CS:`, `IC:`, `RT:0000`, etc.
- **Nivona read-only binary commands**: `SVE`, `SF`, `SEL`, `SEQ`, `SER`, `SMA`, `SMI`.

![07 Command Injector tab showing live TY and HZ wire transactions](images_en/07_command_injector.webp)

> [!WARNING]
> **Strict write-protection safety:** Destructive or write commands (`WE:`, `WT:`, `DA:`, `FA:`, `AN:`, `@TW:` on Jura; `HW`, `HB`, `HE`, `HN`, `HZ` over BLE; and non-read commands on Nivona) are strictly refused by the backend for physical and memory safety.

---

### `08 // MEM MAPPER` *(Advanced Tool)*

*Developer & reverse-engineering tool used to map memory layouts and physical sensors of new coffee machine models across **512-word Jura** and **2048-word Nivona** EEPROM layouts.*

![08 Mem Mapper tab showing 512-word EEPROM grid and 16-bit register inspector](images_en/08_mem_mapper.webp)

Organized into **three sub-tabs**:
- **`01 // EEPROM REGISTER MATRIX`**: Reads all 512 (Jura) or 2048 (Nivona) words into a color-coded grid, lets you inspect 16-bit/decimal/binary values, run differential scans (**Diff**) before and after making a drink, and run the **AI Diff Explainer (`✦ Explain Diff`)** to interpret changed addresses.
- **`02 // RAW SENSOR WIRE TELEMETRY & MAPPER`**: Inspects and annotates live raw sensor channels and digital input words directly from the wire frame.
- **`03 // GUIDED HARDWARE PROBE`**: Walks you through 3+ actuation cycles for physical switches (drip tray, water tank, covers, hopper) with a **Live Test** verification step, then lets you save locally or click **`Contribute Sensor Map`** to share the verified sensor map.

---

### `09 // FIRMWARE INSPECTOR` *(Advanced Tool)*

*Specialist tool for auditing touchscreen display firmware & translation packs (`ELF32`, Android `.apk`, `.bin` files, or USB/ADB updates).*

![09 Firmware Inspector tab for auditing display firmware and translations](images_en/09_firmware_inspector.webp)

Features automatic **`~/Downloads` scanning (`AUTO-SCAN`)**, **`RSA-2048` (`KLM_SIGN.pem`) signature container detection**, and **three sub-tabs**:
- **`AUTOMATED FIRMWARE AUDIT`**: Detects swapped translation strings, typos, inverted On/Off labels, placeholder mismatches, and broken pointers.
- **`3-TIER OFFLINE AI & GLOSSARY` *(Semantic Audit)***: Runs optional Local AI semantic review and builds a persistent learned glossary.
- **`TRANSLATION & POINTER EXPLORER` *(Phrase Explorer)***: Searches keys, localized strings, and virtual memory addresses (VMAs), with optional lab binary patching. You do not need this tab for standard Jura or Nivona service port diagnostics.

---

## 5. Printing a Customer Service Certificate (Print & PDF)

Whenever you want to hand a customer a clean, professional inspection report with their repaired coffee machine, click the amber **`REPORT`** button in the top bar (or **`VIEW / PRINT SERVICE CERTIFICATE`** on the Overview tab).

![Printable English Service Inspection Certificate preview](images_en/18_service_report.webp)

### How to Print or Save as PDF

1. First read the machine with **`⚡ INTERROGATE`**.
2. Click **`REPORT`** — a clean, white, print-friendly A4 document opens automatically (designed to save printer ink).
3. Press **`Ctrl + P`** (or click the print button at the top of the certificate):
   - Select your workshop printer to print a paper copy, or
   - Select **Save as PDF** to attach the certificate to an email or digital invoice.

> [!TIP]
> If you turn on Local AI and generate a **Customer Summary** first, it is automatically included right inside the printable certificate!

---

## 6. Exporting Data, Ticket Numbers & Diagnostic Bundles

Click **`EXPORT`** in the top bar to save machine data to your computer or capture a complete EEPROM backup.

![Export Diagnostic Data modal showing ticket prefix TKT-2048 and live filename preview](images_en/10_export_modal.webp)

### 1. Ticket Number / Custom Filename Prefix

At the very top of the Export window, type your job ticket or customer label into **Ticket Number / Filename Prefix (optional)** — for example **`TKT-2048`**.
- Right underneath, SPECTRA shows a live preview of the exact filename it will create, e.g.:
  `TKT-2048_IMPRESSA_XJ5_Professional_GII_20261124_075049.json`
- That prefix is applied automatically to every export below — no manual file renaming needed!

### 2. Quick File Exports (One Click)

| Button | File Type | Best Used For |
| :--- | :--- | :--- |
| **Structured JSON (`.json`)** | `.json` | Complete structured telemetry archive or sharing with technical support. |
| **Spreadsheet CSV (`.csv`)** | `.csv` | Opens straight in **Microsoft Excel** or **LibreOffice Calc** (clean drink & maintenance table). |
| **Formatted Text Report (`.txt`)** | `.txt` | Plain readable report easy to paste into a workshop ticket system or email. |

### 3. Full Hardware Diagnostic Bundle (Complete EEPROM Backup)

The lower purple section (**Remote Engineering & Archetype Capture**) sweeps the machine's full EEPROM memory into one `.json` snapshot — **512-word dumps on Jura** and **16-block (`16 × 256-byte`) Capture Bundles on Nivona**. Use this when:
- You want a full backup before servicing a board,
- You encounter an unsupported or brand-new machine model, or
- You want to submit data to map wrong drink counters.

**Steps:**
1. *(Optional)* If you exported a `.csv` file from the **Jura J.O.E.** app with real drink counts, attach it under **Attach J.O.E. App CSV Export**.
2. Click **`Capture Diagnostic Bundle`**.
3. Once ready, choose between **two clear destinations**:

![Ready diagnostic bundle showing Destination 1 Local File and Destination 2 Community Repository](images_en/10b_export_bundle_ready.webp)

- **Destination 1: Local File (`Default`)** — click **`Save Locally (Native Dialog)`** (or **`Download via browser instead`**) to keep the complete JSON backup strictly on your computer.
- **Destination 2: Community Repository (`Pr0xyA-91/spectra-captures`)** — optional sharing to help add support for new coffee machine models:
  - If signed in to GitHub (see [Chapter 8](#8-how-to-connect-to-github-step-by-step)), click **`Upload to Community Repository`** to upload in one click.
  - Without signing in, click **`Open submission form in browser`** to submit manually on the web.

> [!IMPORTANT]
> SPECTRA **never** uploads machine data automatically in the background. Nothing leaves your computer unless you explicitly click an upload button.

---

## 7. Local AI & Fixing Wrong Drink Counters (Offsets)

SPECTRA includes an optional Local AI assistant powered directly by **built-in `llama.cpp` (`llama-server`)** running **100% offline on your own computer** — **no Ollama, no external daemon, and no customer data ever sent to cloud servers**.

### Turning AI On & Picking the Right Model

By default, Local AI is **OFF (`AI: OFF`)**, using **0 MB RAM** so your laptop stays fast.

1. Open **`CONFIG` → `Local AI & Models`**.
2. Click **`Install Engine`** once (if not installed yet) — SPECTRA automatically downloads the verified `llama.cpp` runtime (Vulkan GPU accelerated with automatic CPU fallback on older laptops).
3. Download a SHA-256 verified **Google Gemma** GGUF model matching your computer's RAM/VRAM:

![Config modal Local AI and Models tab](images_en/11_config_ai.webp)

| Computer Hardware (RAM / VRAM) | Recommended Model | Best For |
| :--- | :--- | :--- |
| **Older / 4–8 GB RAM CPU laptop** | `gemma3:1b` | Fastest customer summaries and bench triage on CPU-only laptops. |
| **Balanced 8 GB laptop** | `gemma3:4b` *(Vision)* | Lightweight multimodal OCR (reads J.O.E. screenshots & LCD/PCB photos). |
| **Modern laptop / workshop PC (12–16 GB RAM)** | `gemma4:e2b` *(Vision, 128K)* | **Recommended!** Next-gen Gemma 4 edge vision, 128K context, fast triage & OCR. |
| **Discrete GPU / 16 GB+ workstation** | `gemma4:e4b` *(Vision, 128K)* | Higher-precision photo OCR, fault triage, and Czech/German diagnostics. |
| **24–32 GB+ workstation / studio GPU** | `gemma4:26b` *(MoE)* / `gemma4:31b` | Flagship accuracy for complex EEPROM diffs, offset matching & multi-photo triage. |

4. Turn AI on anytime with **`AI: OFF`** in the top bar (switches to **`AI: ON`**), or click **`ENABLE AI`** at the bottom of `01 // OVERVIEW`. Click again to turn it off and immediately free RAM.

### Speed Benchmark, Slow-CPU Warnings & Deep Reasoning Mode

Inside **`CONFIG` → `Local AI & Models`**, three controls help tune speed vs. depth for your exact machine:

- **Run Speed Benchmark (5–10s):** Sends a short 32-token test to your installed model, measures real prompt and generation speed (`tok/s`), and automatically tunes inference timeouts (up to 10 minutes on slower CPUs) plus hardware recommendations.
- **Slow-CPU Protection (4-Minute Warning):** On slower CPU-only laptops (`< 6 tok/s`), SPECTRA shows an upfront heads-up in the top AI progress bar and a **4-minute non-blocking modal dialog** where you can explicitly choose **Cancel** (stop immediately) or **Continue** (let the inference finish).
- **Deep Reasoning / Thinking Mode *(Gemma 4, OFF by default)*:** Enables Gemma 4's step-by-step internal reasoning (capped at 1024 thinking tokens) without restarting the engine. Best turned **ON** for tricky **EEPROM offset calibration**, **EEPROM diff explanations**, or complex multi-symptom **bench triage**; keep **OFF** on CPU-only laptops for the fastest turnaround.
- **Auto-Unload & Auto-Update:** Keep **Auto-Unload** enabled on 8 GB laptops so RAM is released after each task, and optionally enable **Auto-update installed Gemma GGUF models** to stay on the latest verified revisions.

### Fixing Wrong Counters (Offset Calibration)

If a coffee machine shows `0` or obviously mismatched drink numbers (common on newer board revisions):

1. Click **`⚡ INTERROGATE`** to read the machine.
2. Turn Local AI ON (**`AI: ON`**).
3. Scroll to the bottom of **`01 // OVERVIEW`** → **Wrong Counters or Machine Name? Fix Offsets & Identity**.
4. Upload either:
   - A **`.csv` export from the J.O.E. app**, or
   - A **photo / screenshot** showing the real drink counts *(uses a Vision model like `gemma3:4b`)*.
5. Click **`CALIBRATE OFFSETS & IDENTITY`**, verify the matched counts preview, and click **`APPLY LOCALLY NOW`**.

### Managing Saved Overrides & Calibrations

All locally saved counter fixes live in **`CONFIG` → `Overrides & Calibration`**:

![Config modal Overrides and Calibration tab](images_en/13c_config_calibration.webp)

- Review every saved local offset fix and click **`Revert`** anytime to restore the factory default map.
- On compatible models, you can also tune the **Optical Bean Hopper Sensor Threshold** (click **`Reset`** to restore default `115`).

---

## 8. How to Connect to GitHub (Step-by-Step)

### Do I Even Need a GitHub Account?

- **NO**, if you only read coffee machines, print customer certificates, and save exports to your local computer.
- **YES**, if you want to **submit bug reports in one click** (**`ISSUE`** button) or **upload diagnostic bundles** for new models straight from SPECTRA.

You only set this up **once** — SPECTRA remembers your login securely and signs you in automatically every time you launch the app. Open **`CONFIG` → `GitHub Connection`** and pick either **Method A (OAuth Device Flow)** or **Method B (Personal Access Token)**.

---

### Method A: GitHub OAuth Device Flow (One-Click Browser Code)

*(Shown automatically when an OAuth Client ID is configured for your SPECTRA build.)*

1. In **`CONFIG` → `GitHub Connection`**, click **`Sign in via GitHub Device Code (Browser)`**.
2. SPECTRA displays an **8-character Device Code** (`public_repo` + `gist` scopes).
3. Click **`Copy Code`**, open **`https://github.com/login/device`** in your browser, paste the code, and click **Authorize**.
4. SPECTRA detects authorization automatically and switches to green **`CONNECTED: @your_username`**.

---

### Method B: Personal Access Token (`Tokens (classic)`)

*(If you don't have a GitHub account yet, create a free one first at [github.com/signup](https://github.com/signup).)*

#### Step 1: Create a Personal Access Token on GitHub

1. Sign in at [github.com](https://github.com) in your web browser.
2. Click your **profile avatar in the top-right corner** → choose **Settings**.
3. Scroll all the way to the bottom of the left sidebar and click **Developer settings**.
4. Expand **Personal access tokens** → click **Tokens (classic)**.
   > [!IMPORTANT]
   > Choose **Tokens (classic)** — **not** *Fine-grained tokens*! Classic tokens let you select the exact two permissions SPECTRA needs cleanly.
5. Click **Generate new token** → **Generate new token (classic)**.
6. Fill in the short form:
   - **Note**: enter a label you'll recognize, e.g. `SPECTRA workshop`.
   - **Expiration**: pick e.g. `90 days` or `No expiration`.
   - **Select scopes** — **check these exact two boxes**:
     - ✅ **`public_repo`** *(inside `repo` — or check full `repo` if you also submit to private team repos)*
     - ✅ **`gist`** *(allows safe attachment of longer diagnostic logs)*
7. Scroll down and click the green **Generate token** button.
8. GitHub shows a token starting with **`ghp_...`**. **Copy it right away!** *(Once you leave the page, GitHub will not display it again.)*

#### Step 2: Paste the Token Into SPECTRA

1. Click **`CONFIG`** in the top bar → open the **`GitHub Connection`** tab (shows orange **`DISCONNECTED`**):

![Config modal GitHub Connection tab before signing in](images_en/13b_config_github_token.webp)

2. Paste your copied `ghp_...` token into the **`ghp_... or github_pat_...`** box (`Ctrl + V`).
3. Click the yellow **`Connect`** button.
4. Within a second, SPECTRA verifies the token and switches to green **`CONNECTED: @your_username`**:

![Config modal GitHub Connection tab after signing in successfully](images_en/13_config_github_connected.webp)

### All Set — Good to Know

- **Automatic Sign-In:** From now on, SPECTRA signs in automatically every time you start the app — you do not need to open `CONFIG` first before reporting an issue.
- **Token Security:** Your token is stored securely in your operating system keyring (Windows Credential Manager / Linux Keyring) or a private user-only config file. It is never written to logs or exported files.
- **Signing Out:** Sharing a workshop PC? Click **`Sign Out`** anytime under `CONFIG → GitHub Connection`.

---

## 9. How to Report a Bug or Request a Feature

Whenever you run into a glitch, wrong counter, unsupported model, or have an idea that would make workshop life easier, send us a report straight from SPECTRA!

1. Click the red **`ISSUE`** button at the right end of the top bar.
2. The **`REPORT AN ISSUE TO GITHUB`** window opens:

![Report an Issue to GitHub modal showing categories, description, and privacy sanitization](images_en/15_report_issue.webp)

3. **Pick an Issue Category**:
   - **Bug Report** — something broke, froze, or showed an error message.
   - **Machine / Protocol** — connection issue, wrong drink counters, or a new coffee machine model.
   - **Feature Request** — an idea for a new capability or workflow shortcut.
   - **UI / Translation** — layout glitch or wording/translation improvement.
4. Enter a clear **Title** *(e.g., "Jura WE6 shows 0 cleaning cycles")*.
5. Fill in **Description & Steps to Reproduce** in plain English: which coffee machine was connected, what you clicked, and what happened instead of what you expected.
6. Leave **Optional Sanitized Context** checked — SPECTRA attaches the build number, OS, connected machine model, and recent debug lines automatically.
   > [!TIP]
   > **Automatic Privacy Protection:** Before submitting, SPECTRA **automatically redacts** all GitHub tokens, passwords, and local PC usernames/folder paths.
7. Submit your report:
   - Signed in to GitHub (green `Signed in as @...`)? Click **`Create GitHub Issue`** — the issue is filed immediately and you get a direct link.
   - Not signed in? Click **`Open in Browser`** — GitHub opens in your browser with the whole report pre-filled so you can submit in one click.

---

## 10. Settings, Machine Library & One-Click Updates

Inside **`CONFIG`**, two additional tabs help you manage machine profiles and keep SPECTRA current:

### Machine Library (224 Cataloged Models)

![Config modal Machine Library tab showing indexed Jura and Nivona machines](images_en/12_config_library.webp)

- Browse or search all **224 cataloged coffee machines (182 Jura + 42 Nivona)** plus **Kalerm / Lamanti-KL** and **Jetinno / Lamanti-JN** driver profiles by model name, EF board code, or article number.
- Click **`Import Patch (.json)`** to load a custom machine profile shared by a coworker, or **`Export JSON`** on any entry to share a profile with your team.

### One-Click Software Updates

SPECTRA automatically checks for new builds at startup and highlights **`UPDATE`** in the top bar when a newer build is ready. You can also check manually under **`CONFIG` → `Updates`**:

![Config modal Updates tab showing current build, install mode, and update button](images_en/14_config_updates.webp)

1. Click **`Check for Updates`** (or **`UPDATE`** in the top bar).
2. If a newer build is available, click **`Update Now`**.
3. SPECTRA verifies the package, installs the update, **safely cleans up retired obsolete files from older builds**, and relaunches automatically.

> [!NOTE]
> **Your preferences are always preserved:** Updating never erases your chosen language, GitHub login, or locally saved offset calibrations.

---

## 11. Debug Console (`🐞`) & Quick Troubleshooting (FAQ)

### What Is the Bug Icon (`🐞`) in the Top Bar?

Clicking the small red **`🐞`** icon (or pressing **`Ctrl + Shift + D`** / **`F12`**) opens the **SPECTRA Process & Diagnostics Monitor**:

![SPECTRA Process and Diagnostics Monitor live log window](images_en/17_debug_console.webp)

It shows live serial driver status, active threads, Local AI status, and recent event logs. If support asks for diagnostic output, click **`COPY REPORT`** and paste it into your email or issue report.

---

### Quick Troubleshooting Table (FAQ)

| Problem / Question | Likely Cause & Simple Fix |
| :--- | :--- |
| **I plugged in the USB cable, but it doesn't appear in the port list.** | 1. Click the refresh icon **`↻`** right next to the port dropdown.<br>2. Try another USB port on your computer.<br>3. On Windows, check *Device Manager → Ports (COM & LPT)* to make sure the USB-serial driver (FTDI / CH340 / CP210x) is installed. |
| **Clicking `INTERROGATE` shows `COMM ERROR` or blank numbers.** | 1. Check that the coffee machine is plugged in and its main power switch is **ON**.<br>2. Reseat the service connector (optical scanner N 010 must sit flush against the service window).<br>3. Close any other service app that might be holding the serial port open. |
| **On a Jura XJ5 / XJ9, Bean Hopper says `LOCAL (EF518D)` — is the sensor broken?** | **No — that is completely normal!** On EF518 machines (XJ5/XJ9), the optical bean sensor connects only to the front display board (`EF518D`) and is never sent over the main board's service cable. Watch the machine's LCD screen for "Fill Beans". |
| **Drink counters don't match the machine display or the J.O.E. app.** | The machine likely uses a newer board revision with shifted EEPROM addresses. Follow [Chapter 7 (Fixing Wrong Counters)](#fixing-wrong-counters-offset-calibration), or capture a **Diagnostic Bundle** ([Chapter 6](#3-full-hardware-diagnostic-bundle-complete-eeprom-backup)) and report it via **`ISSUE`**. |
| **GitHub returns `403 Forbidden` or says my token is invalid.** | The token is missing required scopes or expired. Generate a fresh **Tokens (classic)** key following [Chapter 8](#step-1-create-a-personal-access-token-on-github) and make sure **both `public_repo` and `gist`** are checked. |
| **SPECTRA says I'm not signed in to GitHub.** | Open **`CONFIG` → `GitHub Connection`**. If it shows `DISCONNECTED`, sign in via **OAuth Device Code** or paste your `ghp_...` token and click **`Connect`**. SPECTRA automatically restores your sign-in at startup. |
| **My laptop slows down or takes a long time when Local AI is turned on.** | Local AI runs directly on your CPU/RAM (via built-in `llama.cpp`). Run **`Run Speed Benchmark`** in **`CONFIG` → `Local AI & Models`**, keep **Deep Reasoning OFF** on CPU-only laptops, switch to `gemma3:1b` for fastest text triage, and turn AI off (`AI: ON → AI: OFF`) once you finish. |
| **Text or buttons feel too small / clipped on my laptop screen.** | Click **`📐 AUTO (100%)`** in the top-right bar to cycle screen scaling (`85%`, `100%`, `115%`, `AUTO`) until the workspace fits nicely. |
| **I want to practice without connecting a real coffee machine.** | Choose any of the **11 wired `DEMO / SIMULATION` profiles** (in `USB` mode) or **`ble://demo`** / **`ble://jura:demo`** (in `BLE` mode) and click **`⚡ INTERROGATE`**. |

---

*Have an idea to make this manual even clearer? Click **`ISSUE`** in the top bar and pick **UI / Translation** or **Feature Request**.*
