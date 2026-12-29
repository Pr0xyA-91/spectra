# Jura Model-Specific Hardware & Memory Specifications

This directory contains verified, model-specific hardware specifications, EEPROM layouts, and diagnostic command profiles for individual Jura coffee machine models.

---

## Model Index

| Model Family / Commercial Name | Logic Board (`ef_code`) | Display MCU | Article No. | Offsets / Features | Specification File(s) |
| :--- | :---: | :---: | :---: | :--- | :--- |
| **A1** | `EF509M` | — | `15133` (+6) | Registers | [`EF509M_A1.json`](EF509M_A1.json), [`EF509M_A1.md`](EF509M_A1.md) |
| **IMPRESSA F50** | `EF513 V01.18` | — | `13661` / `13660` | Verified offsets, `SPDL 0x0100` fallback | [`EF513_V01_18_IMPRESSA_F50.json`](EF513_V01_18_IMPRESSA_F50.json) |
| **IMPRESSA F505** | `EF513 V01.18` | — | `15008` | Verified offsets | [`EF513_V01_18_IMPRESSA_F505.json`](EF513_V01_18_IMPRESSA_F505.json) |
| **IMPRESSA XF50 EuP Classic** | `EF513 V01.18` | — | `13671` | Verified offsets | [`EF513_V01_18_IMPRESSA_XF50.json`](EF513_V01_18_IMPRESSA_XF50.json) |
| **ENA 9 One Touch Metallic** | `EF515 V01.33` | — | `13526` | Verified offsets | [`EF515_V01_33_ENA_9_OT.json`](EF515_V01_33_ENA_9_OT.json) |
| **IMPRESSA XS9 Classic** | `EF516M` | `EF516D` | `13725` | Verified offsets | [`EF516M_IMPRESSA_XS9.json`](EF516M_IMPRESSA_XS9.json) |
| **IMPRESSA XJ5 Professional GII** | `EF518M` | `EF518D` | `13705` / `13583` / `13636` | Registers, Optical Hopper, External Plumbing | [`EF518M_IMPRESSA_XJ5_Professional_GII.json`](EF518M_IMPRESSA_XJ5_Professional_GII.json), [`EF518M_IMPRESSA_XJ5_Professional_GII.md`](EF518M_IMPRESSA_XJ5_Professional_GII.md), [`EF518_IMPRESSA_XJ5.md`](EF518_IMPRESSA_XJ5.md) |
| **D4** | `EF529M` | — | `15221` / `15222` / `15223` | Registers | [`EF529M_D4.json`](EF529M_D4.json), [`EF529M_D4.md`](EF529M_D4.md) |
| **E6** | `EF532M V01.31` | `EF532D V01.30` | `15058` | Verified offsets | [`EF532M_V01_31_E6.json`](EF532M_V01_31_E6.json) |
| **E60** | `EF532M V01.31` | — | `15082` | Verified offsets | [`EF532M_V01_31_E60.json`](EF532M_V01_31_E60.json) |
| **WE6 (EA)** | `EF532M V02.03` | — | `15417` | Verified offsets | [`EF532M_V02_03_WE6_EA.json`](EF532M_V02_03_WE6_EA.json) |
| **WE6 Aroma G3 RFID Smart Connect** | `EF534M` | `EF534D V01.03` | `15114` | Verified offsets, `sensor_map`, `capabilities` | [`EF534M_WE6_Aroma_G3_RFID_Smart_Connect.json`](EF534M_WE6_Aroma_G3_RFID_Smart_Connect.json) |
| **WE8** | `EF535M` | `EF533D` | `15420` (+3) | Registers | [`EF535M_WE8.json`](EF535M_WE8.json), [`EF535M_WE8.md`](EF535M_WE8.md) |
| **X8** | `EF560M V01.02` | — | `15100` | Verified offsets, `sensor_map`, `capabilities` | [`EF560M_V01_02_X8.json`](EF560M_V01_02_X8.json) |
| **GIGA 6** | `EF566M` | — | `15310` | Verified offsets | [`EF566M_GIGA6.json`](EF566M_GIGA6.json) |
| **IMPRESSA J9.2 One Touch** | `EF631M` | — | `13765` | Verified offsets | [`EF631M_J9_2.json`](EF631M_J9_2.json) |
| **ENA 7** | `EF634` | — | `13500` (+3) | Registers | [`EF634_ENA_7.json`](EF634_ENA_7.json), [`EF634_ENA_7.md`](EF634_ENA_7.md) |

---

## Architecture: Universal vs. Model-Specific

Jura coffee machine telemetry divides into two distinct layers:

1. **[Universal Memory & Telemetry Map (`../JURA_MEMORY_MAP.md`)](../JURA_MEMORY_MAP.md)**:
   * Covers platform invariants shared across ~90%+ of all Jura appliances:
     * Standard beverage counters (`0x0001`–`0x0006`)
     * Maintenance & service counters (`0x0007` Rinses, `0x0008` Cleanings, `0x0009` Descalings, `0x000A` Grinder time, `0x0015` Service)
     * Non-volatile safety fault latch bitmasks (`RE:0028` / `History_Bit`)
     * Lifetime subsystem error frequency counters (`RE:01B0`–`RE:01B6`, `RE:0103`)
     * Water hardness configuration (`RE:00C3` / `RE:0055`)
     * Serial counter & production date packed encoding (`RE:0031` & `RE:0032`)

2. **Model-Specific Specifications (`./<CODE>_<MODEL>.md`)**:
   * Covers hardware and firmware differences unique to a specific appliance family:
     * Optical infrared bean hopper sensors (`AS:` command photodiode ADCs)
     * Single-thermoblock vs. dual-thermoblock thermal sensor mapping
     * Variable Brew Unit mechanical stop & mill targets (`RE:0040`–`RE:0044`)
     * Sub-bus front panel display commands (`TY$:`, `TL$:`, `CS$:`, `TS$:`)
     * Commercial external plumbing accumulators (`Filter_Ext_*`)
     * Physical button-to-recipe configuration matrices

---

## How to Contribute a New Model Specification

To document and add a new Jura model to this repository, follow these steps:

### 1. Perform a Complete Telemetry & Memory Dump
Connect your machine via optical adapter and run the SPECTRA diagnostic dump:
```bash
# Dump complete JSON diagnostic state
python3 cli.py --port /dev/ttyUSB0 --export-json model_dump.json

# Interrogate voluntary telemetry and analog sensors
python3 -c '
import serial_io
conn = serial_io.JuraSerialConnection("/dev/ttyUSB0")
print("Main FW:   ", conn.query_ascii("TY:"))
print("Main BL:   ", conn.query_ascii("TL:"))
print("Display FW:", conn.query_ascii("TY$:"))
print("Display BL:", conn.query_ascii("TL$:"))
print("Checksum:  ", conn.query_ascii("CS$:"))
print("Hardware:  ", conn.query_ascii("IC:"))
print("Telemetry: ", conn.query_ascii("HZ:"))
print("Analog AS: ", conn.query_ascii("AS:"))
conn.close()
'
```

### 2. Copy the Model Specification Template
Use the template below to create `docs/models/<EF_CODE>_<MODEL_NAME>.md`:

```markdown
# Jura Model Specification: <Commercial Model Name>

## 1. Hardware & System Identification
* **Commercial Model Name**: <e.g. Jura E8 Piano White>
* **Main Board Logic Code**: <e.g. EF1092 V01.05 from TY:>
* **Main Bootloader**: <e.g. R8Cx Loader from TL:>
* **Display Unit / Sub-Bus**: <e.g. Direct MCU Drive or EFxxx from TY$:>
* **Jura Article Number**: <e.g. 15355 from profiles_data.json>
* **Hardware Mask / Code**: <from IC: query>
* **Heating Architecture**: <Single Thermoblock / Dual Thermoblock>
* **Fluid System**: <e.g. HP3 Milk Frother, Bypass Hot Water>
* **Hopper System**: <e.g. Mechanical Grinder Drop / Optical IR Sensor>

## 2. Model-Specific Hardware Features & Commands
* **Analog Sensors (AS:)**: <Supported / Not Supported, Thresholds>
* **Front Panel Sub-Bus ($ Commands)**: <Supported commands or N/A>
* **Brew Unit Stroke Limits**: <Target ticks from RE:0041, upper from RE:0040>

## 3. Product & Recipe Configuration Matrix
* <List direct selection buttons or rotary mappings>

## 4. Complete EEPROM Register Dump
* <Attach verified non-zero registers>
```

### 3. Submit a Pull Request
Submit your markdown file along with the anonymized memory dump.
