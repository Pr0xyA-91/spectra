#!/usr/bin/env python3
"""
SPECTRA Guided Hardware Probe Engine (Deterministic Core).

Walks a technician through actuating physical machine components (drip tray,
grounds container, water tank, covers, doors, optical bean sensor, or custom
components) across 3-4 repeatable cycles while polling live I/O frames
(`IC:`, `HZ:`, `CS:`, `AS:`, `RE:0028`, `@TF:`) and optional targeted EEPROM
latch words. Isolates exact digital bits or analog thresholds deterministically
with idle noise-floor filtering, then evaluates them in real-time Live Test mode.
"""

from __future__ import annotations

import datetime
import re
import time
from typing import Any, Dict, List, Optional, Tuple


# Default universal component catalog (hardware-agnostic, zero hardcoded bitmasks)
DEFAULT_PROBE_COMPONENTS: List[Dict[str, Any]] = [
    {
        "id": "drip_tray",
        "label": "Drip Tray",
        "actuate_prompt": "Pull out the Drip Tray",
        "restore_prompt": "Place the Drip Tray back in",
        "present_label": "PRESENT",
        "actuated_label": "REMOVED",
        "default_kind": "digital_bit",
        "category": "chassis",
    },
    {
        "id": "grounds_container",
        "label": "Coffee Grounds Container",
        "actuate_prompt": "Remove the Coffee Grounds Container",
        "restore_prompt": "Reinsert the Coffee Grounds Container",
        "present_label": "PRESENT",
        "actuated_label": "REMOVED",
        "default_kind": "digital_bit",
        "category": "chassis",
    },
    {
        "id": "water_tank",
        "label": "Water Tank",
        "actuate_prompt": "Lift out the Water Tank",
        "restore_prompt": "Seat the Water Tank back in",
        "present_label": "SEATED",
        "actuated_label": "REMOVED",
        "default_kind": "digital_bit",
        "category": "water",
    },
    {
        "id": "water_tank_lid",
        "label": "Water Tank Lid",
        "actuate_prompt": "Open the Water Tank Lid",
        "restore_prompt": "Close the Water Tank Lid",
        "present_label": "CLOSED",
        "actuated_label": "OPEN",
        "default_kind": "digital_bit",
        "category": "covers",
    },
    {
        "id": "bean_hopper_lid",
        "label": "Bean Hopper Cover",
        "actuate_prompt": "Open the Bean Hopper Cover",
        "restore_prompt": "Close the Bean Hopper Cover",
        "present_label": "CLOSED",
        "actuated_label": "OPEN",
        "default_kind": "digital_bit",
        "category": "covers",
    },
    {
        "id": "bypass_chute_lid",
        "label": "Ground Coffee Chute Lid",
        "actuate_prompt": "Open the Pre-Ground Coffee Chute Lid",
        "restore_prompt": "Close the Pre-Ground Coffee Chute Lid",
        "present_label": "CLOSED",
        "actuated_label": "OPEN",
        "default_kind": "digital_bit",
        "category": "covers",
    },
    {
        "id": "service_door",
        "label": "Service / Brew Unit Door",
        "actuate_prompt": "Open the Service / Brew Unit Door",
        "restore_prompt": "Close the Service / Brew Unit Door",
        "present_label": "CLOSED",
        "actuated_label": "OPEN",
        "default_kind": "digital_bit",
        "category": "covers",
    },
    {
        "id": "milk_system",
        "label": "Milk Frother / Carafe",
        "actuate_prompt": "Detach the Milk Frother / Carafe",
        "restore_prompt": "Attach the Milk Frother / Carafe",
        "present_label": "ATTACHED",
        "actuated_label": "DETACHED",
        "default_kind": "digital_bit",
        "category": "milk",
    },
    {
        "id": "cup_platform",
        "label": "Cup Platform / Height Sensor",
        "actuate_prompt": "Trigger / move the Cup Platform",
        "restore_prompt": "Return the Cup Platform to rest",
        "present_label": "REST",
        "actuated_label": "TRIGGERED",
        "default_kind": "digital_bit",
        "category": "chassis",
    },
    {
        "id": "bean_sensor_optical",
        "label": "Optical Bean Sensor (IR)",
        "actuate_prompt": "Uncover / empty the Optical Bean Sensor",
        "restore_prompt": "Cover / fill the Optical Bean Sensor",
        "present_label": "BEANS OK",
        "actuated_label": "EMPTY",
        "default_kind": "analog_threshold",
        "category": "sensors",
    },
]

# Ranking priority: raw digital MCU inputs first, then state words, then flags/latches
_FRAME_PRIORITY: Dict[str, int] = {
    "IC:": 60,
    "SMI": 60,
    "HZ:": 50,
    "CS:": 40,
    "@TF:": 35,
    "RE:0028": 30,
}

# Default targeted EEPROM latch range when backup EEPROM probing is enabled
DEFAULT_LATCH_EEPROM_ADDRS: List[int] = list(range(0x0020, 0x0030))
MAX_LATCH_EEPROM_WORDS = 16


def get_component_meta(component_id: str, custom_label: str = "") -> Dict[str, Any]:
    """Return metadata for a built-in component or synthesize metadata for a custom component."""
    clean_id = sanitize_component_id(component_id)
    for item in DEFAULT_PROBE_COMPONENTS:
        if item["id"] == clean_id:
            return dict(item)
    label = (custom_label or clean_id.replace("_", " ").title()).strip() or "Custom Component"
    return {
        "id": clean_id or "custom_component",
        "label": label,
        "actuate_prompt": f"Open / remove / actuate {label}",
        "restore_prompt": f"Close / restore {label}",
        "present_label": "REST",
        "actuated_label": "ACTUATED",
        "default_kind": "digital_bit",
        "category": "custom",
    }


def sanitize_component_id(raw: str) -> str:
    """Normalize a component identifier to lowercase snake_case."""
    text = re.sub(r"[^a-zA-Z0-9]+", "_", str(raw or "").strip().lower()).strip("_")
    return text[:48] or "custom_component"


def _append_eeprom_latch_signals(
    digital: Dict[str, Dict[str, Any]],
    eeprom_words: Optional[Dict[int, int]],
    cmd_builder: Optional[Any] = None,
) -> None:
    """Append targeted EEPROM latch words as 16-bit digital entries."""
    if not eeprom_words:
        return
    for addr, val in sorted(eeprom_words.items()):
        a = int(addr) & 0xFFFF
        hex_addr = f"{a:04X}"
        key = f"EE_{hex_addr}"
        cmd = cmd_builder(a) if callable(cmd_builder) else f"RE:{hex_addr}"
        digital[key] = {
            "command": cmd,
            "field": key,
            "value": int(val) & 0xFFFF,
            "bit_width": 16,
            "raw_hex": f"{int(val) & 0xFFFF:04X}",
            "source": "eeprom_latch",
            "eeprom_addr": a,
        }


def parse_nivona_frames_to_snapshot(
    smi_values: Optional[Dict[int, int]] = None,
    sma_values: Optional[Dict[int, int]] = None,
    eeprom_words: Optional[Dict[int, int]] = None,
) -> Dict[str, Any]:
    """Normalize Nivona serial SMI/SMA/SER readings into a GuidedProbeSession snapshot."""
    digital: Dict[str, Dict[str, Any]] = {}
    analog: Dict[str, Dict[str, Any]] = {}
    smi_map = smi_values or {}
    sma_map = sma_values or {}

    for ch, val in sorted(smi_map.items()):
        bit_val = 1 if int(val) else 0
        key = f"SMI_D{int(ch):02d}"
        digital[key] = {
            "command": "SMI",
            "field": key,
            "value": bit_val,
            "bit_width": 1,
            "raw_hex": f"{bit_val:02X}",
            "source": "live_io",
        }

    for ch, val in sorted(sma_map.items()):
        num = int(val)
        key = f"SMA_A{int(ch):02d}"
        analog[key] = {
            "command": "SMA",
            "field": key,
            "value": float(num),
            "raw_hex": f"{num & 0xFFFF:04X}",
            "source": "live_io",
        }

    _append_eeprom_latch_signals(
        digital,
        eeprom_words,
        cmd_builder=lambda a: f"SER:{(a // 128):02X}",
    )

    raw_frames: Dict[str, str] = {
        "SMI": ", ".join(f"D{int(ch):02d}={1 if int(v) else 0}" for ch, v in sorted(smi_map.items())),
        "SMA": ", ".join(f"A{int(ch):02d}={int(v)}" for ch, v in sorted(sma_map.items())),
    }

    return {
        "timestamp": time.time(),
        "digital": digital,
        "analog": analog,
        "raw_frames": raw_frames,
    }


def _parse_hex_token(raw: str) -> Optional[Tuple[int, int]]:
    """Parse a hex string into (int_value, bit_width) or return None."""
    cleaned = str(raw or "").strip()
    if not cleaned:
        return None
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:]
    if not re.fullmatch(r"[0-9a-fA-F]+", cleaned):
        return None
    try:
        val = int(cleaned, 16)
    except ValueError:
        return None
    bit_width = max(len(cleaned) * 4, 16)
    bit_width = min(bit_width, 64)
    return val, bit_width


def parse_live_frames_to_snapshot(
    hz_raw: str = "",
    ic_raw: str = "",
    cs_raw: str = "",
    as_raw: str = "",
    r28_raw: str = "",
    tf_raw: str = "",
    eeprom_words: Optional[Dict[int, int]] = None,
) -> Dict[str, Any]:
    """
    Parse raw Jura protocol responses into a normalized digital + analog signal snapshot.
    Works identically on live serial hardware and MockJuraMachine.
    """
    digital: Dict[str, Dict[str, Any]] = {}
    analog: Dict[str, Dict[str, Any]] = {}
    raw_frames: Dict[str, str] = {}

    # 1. HZ: comma-separated operational parameters
    hz_clean = str(hz_raw or "").strip()
    raw_frames["HZ"] = hz_clean
    if hz_clean.lower().startswith("hz:"):
        hz_clean = hz_clean[3:].strip()
    if hz_clean:
        for idx, part in enumerate(hz_clean.split(",")):
            parsed = _parse_hex_token(part)
            if parsed is not None:
                val, width = parsed
                digital[f"HZ_{idx}"] = {
                    "command": "HZ:",
                    "field": f"HZ_{idx}",
                    "value": val,
                    "bit_width": width,
                    "raw_hex": part.strip(),
                    "source": "live_io",
                }

    # 2. IC: MCU digital input bus
    ic_clean = str(ic_raw or "").strip()
    raw_frames["IC"] = ic_clean
    if ic_clean.lower().startswith("ic:"):
        ic_clean = ic_clean[3:].strip()
    if ic_clean:
        ic_parts = [p.strip() for p in ic_clean.split(",") if p.strip()]
        for idx, part in enumerate(ic_parts):
            parsed = _parse_hex_token(part)
            if parsed is not None:
                val, width = parsed
                digital[f"IC_{idx}"] = {
                    "command": "IC:",
                    "field": f"IC_{idx}",
                    "value": val,
                    "bit_width": width,
                    "raw_hex": part,
                    "source": "live_io",
                }

    # 3. CS: Component / actuator status
    cs_clean = str(cs_raw or "").strip()
    raw_frames["CS"] = cs_clean
    if cs_clean.lower().startswith("cs:"):
        cs_clean = cs_clean[3:].strip()
    if cs_clean:
        cs_parts = [p.strip() for p in cs_clean.split(",") if p.strip()]
        for idx, part in enumerate(cs_parts):
            parsed = _parse_hex_token(part)
            if parsed is not None:
                val, width = parsed
                digital[f"CS_{idx}"] = {
                    "command": "CS:",
                    "field": f"CS_{idx}",
                    "value": val,
                    "bit_width": width,
                    "raw_hex": part,
                    "source": "live_io",
                }

    # 4. RE:0028 Hardware fault latch
    r28_clean = str(r28_raw or "").strip()
    raw_frames["RE:0028"] = r28_clean
    if r28_clean.lower().startswith("re:"):
        r28_clean = r28_clean[3:].strip()
    if r28_clean:
        parsed = _parse_hex_token(r28_clean)
        if parsed is not None:
            val, width = parsed
            digital["RE_0028"] = {
                "command": "RE:0028",
                "field": "RE_0028",
                "value": val,
                "bit_width": width,
                "raw_hex": r28_clean,
                "source": "live_io",
            }

    # 5. AS: Optical hopper IR ADC (analog)
    as_clean = str(as_raw or "").strip()
    raw_frames["AS"] = as_clean
    if as_clean.lower().startswith("as:"):
        as_clean = as_clean[3:].strip()
    if as_clean:
        as_parts = [p.strip() for p in as_clean.split(",") if p.strip()]
        if len(as_parts) >= 2:
            vals: List[Optional[int]] = []
            for idx in range(2):
                tok = as_parts[idx][-4:] if len(as_parts[idx]) >= 4 else as_parts[idx]
                parsed = _parse_hex_token(tok)
                if parsed is not None:
                    v = parsed[0]
                    vals.append(v)
                    analog[f"AS_{idx}"] = {
                        "command": "AS:",
                        "field": f"AS_{idx}",
                        "value": float(v),
                        "raw_hex": tok,
                        "source": "live_io",
                    }
                else:
                    vals.append(None)
            if vals[0] is not None and vals[1] is not None:
                delta = float(vals[1] - vals[0])
                analog["AS_DELTA"] = {
                    "command": "AS:",
                    "field": "AS_DELTA",
                    "value": delta,
                    "raw_hex": f"{int(delta) & 0xFFFF:04X}",
                    "source": "live_io",
                }

    # 6. @TF: Smart Connect alert bitfield (optional)
    tf_clean = str(tf_raw or "").strip()
    if tf_clean:
        raw_frames["@TF"] = tf_clean
        payload = tf_clean[4:].strip() if tf_clean.lower().startswith("@tf:") else tf_clean
        payload = payload.split(",")[0].strip()
        parsed = _parse_hex_token(payload)
        if parsed is not None:
            val, width = parsed
            digital["TF_0"] = {
                "command": "@TF:",
                "field": "TF_0",
                "value": val,
                "bit_width": width,
                "raw_hex": payload,
                "source": "live_io",
            }

    # 7. Optional targeted EEPROM latch words
    _append_eeprom_latch_signals(digital, eeprom_words)

    return {
        "timestamp": time.time(),
        "digital": digital,
        "analog": analog,
        "raw_frames": raw_frames,
    }


def _extract_nivona_probe_signals(
    conn: Any,
    include_eeprom_latch: bool = False,
    eeprom_addrs: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Poll Nivona serial digital (SMI 0..15), analog (SMA 1,10,11,12), and optional SER blocks."""
    from drivers.nivona.driver import NivonaDriver
    nivona_drv = NivonaDriver()

    smi_values: Dict[int, int] = {}
    for ch in range(16):
        val = nivona_drv._nsp_read_digital(conn, ch)
        if val is not None:
            smi_values[ch] = 1 if int(val) else 0

    sma_values: Dict[int, int] = {}
    for ch in (1, 10, 11, 12):
        val = nivona_drv._nsp_read_analog(conn, ch)
        if val is not None:
            sma_values[ch] = int(val)

    eeprom_words: Dict[int, int] = {}
    if include_eeprom_latch:
        addrs = list(eeprom_addrs) if eeprom_addrs else list(DEFAULT_LATCH_EEPROM_ADDRS)
        addrs = addrs[:MAX_LATCH_EEPROM_WORDS]
        block_cache: Dict[int, Optional[bytes]] = {}
        for addr in addrs:
            a = int(addr) & 0xFFFF
            blk = (a * 2) // 256
            if blk < 0 or blk >= 16:
                continue
            if blk not in block_cache:
                block_cache[blk] = nivona_drv._nsp_read_eeprom_block(conn, blk)
            raw_blk = block_cache[blk]
            if raw_blk and len(raw_blk) >= 256:
                rel = (a * 2) % 256
                eeprom_words[a] = raw_blk[rel] | (raw_blk[rel + 1] << 8)

    return parse_nivona_frames_to_snapshot(
        smi_values=smi_values,
        sma_values=sma_values,
        eeprom_words=eeprom_words,
    )


def extract_probe_signals(
    mapper: Any,
    include_eeprom_latch: bool = False,
    eeprom_addrs: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """
    Poll live I/O frames (and optional targeted EEPROM latch words) safely through MemoryMapperEngine.
    """
    protocol_mode = getattr(mapper, "protocol_mode", None)
    conn = getattr(mapper, "conn", None)
    detected_vendor = str(getattr(conn, "_detected_vendor", "") or "").strip().lower() if conn is not None else ""
    is_nivona_serial = (
        protocol_mode == "nivona_serial"
        or (detected_vendor == "nivona" and protocol_mode != "ascii_optical" and not getattr(conn, "is_demo", False))
    )
    if is_nivona_serial and conn is not None:
        return _extract_nivona_probe_signals(
            conn,
            include_eeprom_latch=include_eeprom_latch,
            eeprom_addrs=eeprom_addrs,
        )

    hz_raw = mapper.query_safe("HZ:", timeout=1.0) or ""
    ic_raw = mapper.query_safe("IC:", timeout=1.0) or ""
    cs_raw = mapper.query_safe("CS:", timeout=1.0) or ""
    as_raw = mapper.query_safe("AS:", timeout=1.0) or ""
    r28_raw = mapper.query_safe("RE:0028", timeout=1.0) or ""

    tf_raw = ""
    if getattr(mapper, "is_smart_connect", False):
        tf_raw = mapper.query_safe("@TF:", timeout=1.0) or ""

    eeprom_words: Dict[int, int] = {}
    if include_eeprom_latch:
        addrs = list(eeprom_addrs) if eeprom_addrs else list(DEFAULT_LATCH_EEPROM_ADDRS)
        addrs = addrs[:MAX_LATCH_EEPROM_WORDS]
        addr_width = getattr(mapper, "address_width", 4)
        for addr in addrs:
            a = int(addr) & 0xFFFF
            if addr_width == 2 and a <= 0xFF:
                cmd = f"RE:{a:02X}"
            else:
                cmd = f"RE:{a:04X}"
            resp = mapper.query_safe(cmd, timeout=0.8) or ""
            clean = resp.strip()
            if clean.lower().startswith("re:"):
                clean = clean[3:].strip()
            parsed = _parse_hex_token(clean)
            if parsed is not None:
                eeprom_words[a] = parsed[0] & 0xFFFF

    return parse_live_frames_to_snapshot(
        hz_raw=hz_raw,
        ic_raw=ic_raw,
        cs_raw=cs_raw,
        as_raw=as_raw,
        r28_raw=r28_raw,
        tf_raw=tf_raw,
        eeprom_words=eeprom_words,
    )


def _frame_priority_score(command: str, source: str) -> int:
    if source == "eeprom_latch":
        return 20
    return _FRAME_PRIORITY.get(command, 25)


class GuidedProbeSession:
    """
    Deterministic multi-cycle hardware probe session for a single physical component.
    """

    def __init__(
        self,
        component_id: str,
        custom_label: str = "",
        target_cycles: int = 3,
        include_eeprom_latch: bool = False,
        eeprom_addrs: Optional[List[int]] = None,
    ) -> None:
        self.meta = get_component_meta(component_id, custom_label=custom_label)
        self.component_id = self.meta["id"]
        self.label = self.meta["label"]
        self.target_cycles = max(2, min(6, int(target_cycles)))
        self.include_eeprom_latch = bool(include_eeprom_latch)
        self.eeprom_addrs = (
            [int(a) & 0xFFFF for a in eeprom_addrs[:MAX_LATCH_EEPROM_WORDS]]
            if eeprom_addrs
            else list(DEFAULT_LATCH_EEPROM_ADDRS)
        )

        # Noise calibration state
        self.noise_calibrated: bool = False
        self.idle_samples: List[Dict[str, Any]] = []
        self.digital_noise_mask: Dict[str, int] = {}
        self.analog_noise_span: Dict[str, float] = {}
        self.baseline_rest_snapshot: Optional[Dict[str, Any]] = None

        # Cycle capture state: each cycle is {"rest": snapA, "actuated": snapB}
        self.cycles: List[Dict[str, Dict[str, Any]]] = []
        self.pending_rest: Optional[Dict[str, Any]] = None
        self.pending_actuated: Optional[Dict[str, Any]] = None
        self.expected_phase: str = "calibrate"  # calibrate | actuate | restore | complete

        # Results
        self.candidates: List[Dict[str, Any]] = []
        self.selected_candidate_index: int = 0
        self.invert_polarity: bool = False

    def calibrate_noise(self, samples: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Learn spontaneously flipping digital bits and analog jitter from idle samples.
        """
        self.idle_samples = list(samples or [])
        self.digital_noise_mask = {}
        self.analog_noise_span = {}

        if not self.idle_samples:
            self.noise_calibrated = False
            return {"calibrated": False, "noisy_bits": 0, "samples": 0}

        first = self.idle_samples[0]
        self.baseline_rest_snapshot = self.idle_samples[-1]
        self.pending_rest = self.idle_samples[-1]

        # Digital noise: XOR every consecutive pair of idle samples
        for idx in range(1, len(self.idle_samples)):
            prev_dig = self.idle_samples[idx - 1].get("digital", {})
            curr_dig = self.idle_samples[idx].get("digital", {})
            for key, info in curr_dig.items():
                if key in prev_dig:
                    diff = int(info["value"]) ^ int(prev_dig[key]["value"])
                    if diff:
                        self.digital_noise_mask[key] = self.digital_noise_mask.get(key, 0) | diff

        # Analog noise: min-max spread across idle samples
        analog_series: Dict[str, List[float]] = {}
        for snap in self.idle_samples:
            for key, info in snap.get("analog", {}).items():
                analog_series.setdefault(key, []).append(float(info["value"]))
        for key, vals in analog_series.items():
            self.analog_noise_span[key] = max(vals) - min(vals) if len(vals) >= 2 else 0.0

        self.noise_calibrated = True
        self.expected_phase = "actuate"

        noisy_bit_count = sum(bin(mask).count("1") for mask in self.digital_noise_mask.values())
        return {
            "calibrated": True,
            "samples": len(self.idle_samples),
            "noisy_bits": noisy_bit_count,
            "noisy_fields": {k: f"0x{v:X}" for k, v in self.digital_noise_mask.items() if v},
            "analog_noise_span": {k: round(v, 2) for k, v in self.analog_noise_span.items()},
            "frames_seen": sorted(first.get("raw_frames", {}).keys()),
        }

    def compute_live_activity(
        self,
        current_snap: Dict[str, Any],
        ref_snap: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Compare current live frame against reference snapshot (filtering idle noise)
        so the UI can show real-time bit/analog activity and auto-lock on stabilization.
        """
        ref = ref_snap or (self.pending_actuated if self.expected_phase == "restore" else self.pending_rest)
        if ref is None:
            return {"changed": False, "digital_changes": [], "analog_changes": [], "signature": ""}

        digital_changes: List[Dict[str, Any]] = []
        ref_dig = ref.get("digital", {})
        curr_dig = current_snap.get("digital", {})
        sig_parts: List[str] = []

        for key, curr_info in sorted(curr_dig.items()):
            if key not in ref_dig:
                continue
            noise_mask = self.digital_noise_mask.get(key, 0)
            xor_val = (int(curr_info["value"]) ^ int(ref_dig[key]["value"])) & ~noise_mask
            if xor_val:
                bits = [b for b in range(int(curr_info.get("bit_width", 16))) if (xor_val >> b) & 1]
                digital_changes.append({
                    "field": key,
                    "command": curr_info["command"],
                    "source": curr_info.get("source", "live_io"),
                    "bits": bits,
                    "from_hex": ref_dig[key].get("raw_hex", ""),
                    "to_hex": curr_info.get("raw_hex", ""),
                })
                sig_parts.append(f"{key}:{xor_val:X}:{int(curr_info['value']):X}")

        analog_changes: List[Dict[str, Any]] = []
        ref_an = ref.get("analog", {})
        curr_an = current_snap.get("analog", {})
        for key, curr_info in sorted(curr_an.items()):
            if key not in ref_an:
                continue
            delta = float(curr_info["value"]) - float(ref_an[key]["value"])
            threshold = max(self.analog_noise_span.get(key, 0.0) * 3.0, 12.0)
            if abs(delta) >= threshold:
                analog_changes.append({
                    "field": key,
                    "command": curr_info["command"],
                    "from_val": round(float(ref_an[key]["value"]), 1),
                    "to_val": round(float(curr_info["value"]), 1),
                    "delta": round(delta, 1),
                })
                sig_parts.append(f"{key}:{'+' if delta > 0 else '-'}")

        return {
            "changed": bool(digital_changes or analog_changes),
            "digital_changes": digital_changes,
            "analog_changes": analog_changes,
            "signature": "|".join(sig_parts),
        }

    def record_capture(self, phase: str, snapshot: Dict[str, Any]) -> Dict[str, Any]:
        """
        Record a user-confirmed or auto-locked state snapshot for the current cycle.
        phase: "actuate" (State B: removed/open) or "restore" (State A: placed back/closed).
        """
        phase_clean = str(phase or "").strip().lower()
        if phase_clean == "actuate":
            if self.pending_rest is None:
                self.pending_rest = self.baseline_rest_snapshot or snapshot
            activity = self.compute_live_activity(snapshot, ref_snap=self.pending_rest)
            self.pending_actuated = snapshot
            self.expected_phase = "restore"
            return {
                "recorded": "actuate",
                "cycle_index": len(self.cycles) + 1,
                "target_cycles": self.target_cycles,
                "expected_phase": self.expected_phase,
                "activity": activity,
                "zero_changes_detected": not activity["changed"],
                "complete": False,
            }

        if phase_clean == "restore":
            if self.pending_rest is None or self.pending_actuated is None:
                raise ValueError("Cannot record 'restore' before 'actuate' in current cycle.")
            self.cycles.append({
                "rest": self.pending_rest,
                "actuated": self.pending_actuated,
                "restored": snapshot,
            })
            # Next cycle's rest baseline is the newly restored snapshot
            self.pending_rest = snapshot
            self.pending_actuated = None

            if len(self.cycles) >= self.target_cycles:
                self.expected_phase = "complete"
                self.candidates = self.correlate_candidates()
                self.selected_candidate_index = 0
                return {
                    "recorded": "restore",
                    "cycle_index": len(self.cycles),
                    "target_cycles": self.target_cycles,
                    "expected_phase": self.expected_phase,
                    "complete": True,
                    "candidates": self.candidates,
                }

            self.expected_phase = "actuate"
            return {
                "recorded": "restore",
                "cycle_index": len(self.cycles),
                "target_cycles": self.target_cycles,
                "expected_phase": self.expected_phase,
                "complete": False,
            }

        raise ValueError(f"Unsupported capture phase: {phase!r}")

    def correlate_candidates(self) -> List[Dict[str, Any]]:
        """
        Deterministic multi-cycle correlator across all recorded cycles.
        Finds digital bits that toggle cleanly (rest -> actuated -> restored)
        and analog fields with consistent mean separation above noise floor.
        """
        total = len(self.cycles)
        if total == 0:
            return []

        candidates: List[Dict[str, Any]] = []

        # 1. Digital bit correlation
        all_fields = set()
        for cyc in self.cycles:
            all_fields.update(cyc["rest"].get("digital", {}).keys())

        for field_key in sorted(all_fields):
            noise_mask = self.digital_noise_mask.get(field_key, 0)
            sample_meta = self.cycles[0]["rest"]["digital"].get(field_key)
            if not sample_meta:
                continue
            bit_width = int(sample_meta.get("bit_width", 16))
            command = sample_meta["command"]
            source = sample_meta.get("source", "live_io")

            for bit_idx in range(bit_width):
                if (noise_mask >> bit_idx) & 1:
                    continue

                # Evaluate transitions across cycles
                rest_bits: List[int] = []
                act_bits: List[int] = []
                reverted_count = 0

                for cyc in self.cycles:
                    r_info = cyc["rest"]["digital"].get(field_key)
                    a_info = cyc["actuated"]["digital"].get(field_key)
                    s_info = cyc["restored"]["digital"].get(field_key)
                    if not (r_info and a_info and s_info):
                        continue
                    rb = (int(r_info["value"]) >> bit_idx) & 1
                    ab = (int(a_info["value"]) >> bit_idx) & 1
                    sb = (int(s_info["value"]) >> bit_idx) & 1
                    rest_bits.append(rb)
                    act_bits.append(ab)
                    if rb != ab and sb == rb:
                        reverted_count += 1

                if not rest_bits:
                    continue

                # Require majority consistent rest value and opposite actuated value
                dominant_rest = 1 if sum(rest_bits) >= (len(rest_bits) / 2.0) else 0
                dominant_act = 1 - dominant_rest
                matched_cycles = sum(
                    1
                    for cyc in self.cycles
                    if field_key in cyc["rest"]["digital"]
                    and field_key in cyc["actuated"]["digital"]
                    and field_key in cyc["restored"]["digital"]
                    and ((int(cyc["rest"]["digital"][field_key]["value"]) >> bit_idx) & 1) == dominant_rest
                    and ((int(cyc["actuated"]["digital"][field_key]["value"]) >> bit_idx) & 1) == dominant_act
                    and ((int(cyc["restored"]["digital"][field_key]["value"]) >> bit_idx) & 1) == dominant_rest
                )
                consistency = matched_cycles / float(total)
                if consistency >= 0.75 and reverted_count >= max(1, total - 1):
                    candidates.append({
                        "kind": "digital_bit",
                        "source": source,
                        "command": command,
                        "field": field_key,
                        "bit": bit_idx,
                        "present_value": dominant_rest,
                        "actuated_value": dominant_act,
                        "consistency": round(consistency, 3),
                        "matched_cycles": matched_cycles,
                        "total_cycles": total,
                        "priority": _frame_priority_score(command, source),
                        "signal_label": f"{field_key}.b{bit_idx} ({command})",
                    })

        # 2. Analog threshold correlation (e.g. AS: optical hopper)
        all_analog = set()
        for cyc in self.cycles:
            all_analog.update(cyc["rest"].get("analog", {}).keys())

        for field_key in sorted(all_analog):
            rest_vals: List[float] = []
            act_vals: List[float] = []
            command = "AS:"
            source = "live_io"
            for cyc in self.cycles:
                r_info = cyc["rest"]["analog"].get(field_key)
                a_info = cyc["actuated"]["analog"].get(field_key)
                if r_info and a_info:
                    rest_vals.append(float(r_info["value"]))
                    act_vals.append(float(a_info["value"]))
                    command = r_info["command"]
                    source = r_info.get("source", "live_io")

            if len(rest_vals) < total:
                continue

            rest_mean = sum(rest_vals) / len(rest_vals)
            act_mean = sum(act_vals) / len(act_vals)
            separation = abs(act_mean - rest_mean)
            min_sep = max(self.analog_noise_span.get(field_key, 0.0) * 3.0, 12.0)
            if separation < min_sep:
                continue

            threshold = (rest_mean + act_mean) / 2.0
            direction = "above" if act_mean > rest_mean else "below"
            matched = 0
            for rv, av in zip(rest_vals, act_vals):
                if direction == "above" and rv < threshold and av >= threshold:
                    matched += 1
                elif direction == "below" and rv > threshold and av <= threshold:
                    matched += 1

            consistency = matched / float(total)
            if consistency >= 0.75:
                # Prefer AS_DELTA over raw AS_0/AS_1
                prio = 55 if field_key == "AS_DELTA" else 35
                candidates.append({
                    "kind": "analog_threshold",
                    "source": source,
                    "command": command,
                    "field": field_key,
                    "rest_mean": round(rest_mean, 2),
                    "actuated_mean": round(act_mean, 2),
                    "threshold": round(threshold, 2),
                    "direction": direction,
                    "consistency": round(consistency, 3),
                    "matched_cycles": matched,
                    "total_cycles": total,
                    "priority": prio,
                    "signal_label": f"{field_key} ({command} thresh {threshold:.1f})",
                })

        candidates.sort(
            key=lambda c: (-c["consistency"], -c["priority"], c["field"], c.get("bit", -1))
        )
        return candidates

    def to_status_dict(self) -> Dict[str, Any]:
        return {
            "component_id": self.component_id,
            "label": self.label,
            "meta": self.meta,
            "target_cycles": self.target_cycles,
            "completed_cycles": len(self.cycles),
            "expected_phase": self.expected_phase,
            "noise_calibrated": self.noise_calibrated,
            "include_eeprom_latch": self.include_eeprom_latch,
            "eeprom_addrs": [f"0x{a:04X}" for a in self.eeprom_addrs] if self.include_eeprom_latch else [],
            "candidates": self.candidates,
            "selected_candidate_index": self.selected_candidate_index,
            "invert_polarity": self.invert_polarity,
        }


def evaluate_sensor_rule(
    snapshot: Dict[str, Any],
    rule: Dict[str, Any],
    invert_polarity: bool = False,
) -> Dict[str, Any]:
    """
    Evaluate a single digital_bit or analog_threshold sensor rule against a live snapshot.
    Returns { "available": bool, "is_present": Optional[bool], "state": str, "raw_value": Any }.
    """
    kind = rule.get("kind", "digital_bit")
    field = str(rule.get("field") or "")

    if kind == "digital_bit":
        info = snapshot.get("digital", {}).get(field)
        if not info:
            return {"available": False, "is_present": None, "state": "unavailable", "raw_value": None}
        bit_idx = int(rule.get("bit", 0))
        present_val = int(rule.get("present_value", 1))
        if invert_polarity:
            present_val = 1 - present_val
        bit_val = (int(info["value"]) >> bit_idx) & 1
        is_present = (bit_val == present_val)
        return {
            "available": True,
            "is_present": is_present,
            "state": "present" if is_present else "actuated",
            "bit_value": bit_val,
            "raw_value": info.get("raw_hex", f"0x{int(info['value']):X}"),
        }

    if kind == "analog_threshold":
        info = snapshot.get("analog", {}).get(field)
        if not info:
            return {"available": False, "is_present": None, "state": "unavailable", "raw_value": None}
        val = float(info["value"])
        thresh = float(rule.get("threshold", 0.0))
        direction = str(rule.get("direction") or "above")
        is_actuated = (val >= thresh) if direction == "above" else (val <= thresh)
        if invert_polarity:
            is_actuated = not is_actuated
        is_present = not is_actuated
        return {
            "available": True,
            "is_present": is_present,
            "state": "present" if is_present else "actuated",
            "raw_value": round(val, 2),
            "threshold": round(thresh, 2),
        }

    return {"available": False, "is_present": None, "state": "unsupported", "raw_value": None}


def build_sensor_map_entry(
    component_id: str,
    label: str,
    primary_candidate: Dict[str, Any],
    secondary_candidates: Optional[List[Dict[str, Any]]] = None,
    invert_polarity: bool = False,
    verified_cycles: int = 3,
    live_tested: bool = True,
    notes: str = "",
) -> Dict[str, Any]:
    """Build a canonical persisted sensor_map entry for a tracked component."""
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    kind = primary_candidate.get("kind", "digital_bit")

    entry: Dict[str, Any] = {
        "label": label or get_component_meta(component_id)["label"],
        "tracked": True,
        "kind": kind,
        "source": primary_candidate.get("source", "live_io"),
        "command": primary_candidate.get("command", ""),
        "field": primary_candidate.get("field", ""),
        "verified_cycles": int(verified_cycles),
        "live_tested": bool(live_tested),
        "verified_at": now_iso,
    }

    if kind == "digital_bit":
        present_val = int(primary_candidate.get("present_value", 1))
        if invert_polarity:
            present_val = 1 - present_val
        entry["bit"] = int(primary_candidate.get("bit", 0))
        entry["present_value"] = present_val
    elif kind == "analog_threshold":
        direction = str(primary_candidate.get("direction") or "above")
        if invert_polarity:
            direction = "below" if direction == "above" else "above"
        entry["rest_mean"] = float(primary_candidate.get("rest_mean", 0.0))
        entry["actuated_mean"] = float(primary_candidate.get("actuated_mean", 0.0))
        entry["threshold"] = float(primary_candidate.get("threshold", 0.0))
        entry["direction"] = direction

    sec_out: List[Dict[str, Any]] = []
    for sc in (secondary_candidates or []):
        if sc.get("field") == entry["field"] and sc.get("bit") == entry.get("bit"):
            continue
        item: Dict[str, Any] = {
            "kind": sc.get("kind", "digital_bit"),
            "source": sc.get("source", "live_io"),
            "command": sc.get("command", ""),
            "field": sc.get("field", ""),
        }
        if item["kind"] == "digital_bit":
            pv = int(sc.get("present_value", 1))
            if invert_polarity:
                pv = 1 - pv
            item["bit"] = int(sc.get("bit", 0))
            item["present_value"] = pv
        elif item["kind"] == "analog_threshold":
            d = str(sc.get("direction") or "above")
            if invert_polarity:
                d = "below" if d == "above" else "above"
            item["threshold"] = float(sc.get("threshold", 0.0))
            item["direction"] = d
        sec_out.append(item)

    if sec_out:
        entry["secondary_signals"] = sec_out
    if notes and notes.strip():
        entry["notes"] = notes.strip()
    return entry


def build_not_tracked_entry(component_id: str, label: str = "", notes: str = "") -> Dict[str, Any]:
    """Build a canonical persisted sensor_map entry for a component not tracked by the machine."""
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry: Dict[str, Any] = {
        "label": label or get_component_meta(component_id)["label"],
        "tracked": False,
        "verified_at": now_iso,
    }
    if notes and notes.strip():
        entry["notes"] = notes.strip()
    return entry
