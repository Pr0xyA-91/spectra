#!/usr/bin/env python3
"""
SPECTRA — Universal Hardware Telemetry & Logic Board Diagnostics
Universal Multi-Manufacturer Appliance Engine
Coordinates device probing, live sensor polling, and telemetry extraction.
"""

from datetime import datetime
from typing import Dict, List, Any, Optional, Callable, Tuple
import csv
import io
import json
import re

from version import __build__

from drivers import (
    BaseApplianceDriver,
    ApplianceIdentification,
    ApplianceTelemetry,
    get_driver,
    detect_driver,
    DRIVER_REGISTRY,
    DRIVER_DISPLAY_NAMES,
    list_drivers
)
import serial_io


_BLE_MAC_RE = re.compile(r"\b[0-9A-Fa-f]{2}(?:[:\-][0-9A-Fa-f]{2}){5}\b")
_BLE_URI_UUID_RE = re.compile(
    r"(ble://(?:[A-Za-z0-9_-]+:)?)[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}",
    re.IGNORECASE,
)


def redact_ble_mac(text: str) -> str:
    """Redact Bluetooth MAC addresses and CoreBluetooth BLE URI UUIDs from exported reports."""
    if not isinstance(text, str) or not text:
        return text
    out = _BLE_MAC_RE.sub("XX:XX:XX:XX:XX:XX", text)
    out = _BLE_URI_UUID_RE.sub(r"\1REDACTED", out)
    return out


class SpectraSession:
    """
    Unified telemetry interrogation and diagnostic session for SPECTRA.
    Supports auto-detection across Jura, Nivona, Lamanti-KL, and Lamanti-JN.
    """

    def __init__(
        self,
        port_name: str = "/dev/ttyUSB0",
        baudrate: int = 9600,
        manufacturer: str = "auto",
        conn: Optional[Any] = None,
        log_cb: Optional[Callable[[str], None]] = None,
    ):
        self.port_name = port_name
        self.baudrate = baudrate
        self.manufacturer = manufacturer.lower().strip()
        self.conn = conn
        self.log_cb: Callable[[str], None] = log_cb or (lambda msg: None)
        self.driver: Optional[BaseApplianceDriver] = None
        self.identification: Optional[ApplianceIdentification] = None
        self.telemetry: Optional[ApplianceTelemetry] = None
        self._owns_conn = False
        self.profile: Dict[str, Any] = {}
        self.is_legacy_cleartext: bool = False
        self.live_sensors: Dict[str, Any] = {}
        self.last_eeprom: Dict[int, int] = {}
        self.raw_model_str: str = ""
        self._model_family_override: Optional[str] = None

    @property
    def detected_vendor(self) -> Optional[str]:
        if self.driver is not None:
            return self.driver.vendor.lower()
        if self.manufacturer and self.manufacturer != "auto":
            return self.manufacturer
        return None

    @property
    def manufacturer_name(self) -> str:
        if self.driver is not None and self.driver.vendor:
            return self.driver.vendor
        if self.telemetry and self.telemetry.vendor:
            return self.telemetry.vendor
        if self.manufacturer and self.manufacturer != "auto":
            return self.manufacturer.title()
        return "Auto"

    @property
    def protocol_mode(self) -> str:
        if self.identification and self.identification.protocol_name:
            return self.identification.protocol_name
        if self.telemetry and self.telemetry.operational_metrics:
            return str(self.telemetry.operational_metrics.get("protocol") or "")
        return ""

    @property
    def model_family(self) -> str:
        if self._model_family_override:
            return self._model_family_override
        if self.telemetry and self.telemetry.model:
            return self.telemetry.model
        if self.identification and self.identification.model:
            return self.identification.model
        return "Unknown Appliance"

    @model_family.setter
    def model_family(self, value: str) -> None:
        self._model_family_override = str(value or "").strip() or None

    @property
    def ef_code(self) -> str:
        if self.identification and self.identification.firmware_version:
            fw = str(self.identification.firmware_version).strip()
            m = re.search(r"\b(EF\d+)\b", fw, re.IGNORECASE)
            return m.group(1).upper() if m else fw
        return ""

    @property
    def total_cups(self) -> int:
        return int(self.telemetry.total_cups) if self.telemetry else 0

    def ensure_connection(self):
        """Open physical or mock connection if not already provided."""
        if self.conn is None:
            self.conn = serial_io.DirectSerialConnection(
                port_name=self.port_name,
                baudrate=self.baudrate
            )
            self._owns_conn = True

    def close(self):
        """Close connection if owned by this session."""
        if self._owns_conn and self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def initialize_driver(self) -> BaseApplianceDriver:
        """Resolve driver based on user choice or automatic probing."""
        self.ensure_connection()

        if self.manufacturer == "auto":
            driver, ident = detect_driver(self.conn)
            self.driver = driver
            self.identification = ident
        else:
            self.driver = get_driver(self.manufacturer)
            try:
                self.identification = self.driver.probe(self.conn)
            except Exception:
                self.identification = None

        return self.driver

    def query_live_sensors(self, fast_poll: bool = False) -> Dict[str, Any]:
        """Poll real-time hardware status and microswitches from active driver."""
        if self.driver is None:
            self.initialize_driver()
        return self.driver.read_live_sensors(self.conn, fast_poll=fast_poll)

    def run_interrogation(
        self,
        progress_cb: Optional[Callable[[float, str], None]] = None
    ) -> bool:
        """Run complete interrogation process across all machine registers."""
        try:
            if self.driver is None:
                self.initialize_driver()

            if progress_cb:
                vendor_title = DRIVER_DISPLAY_NAMES.get(self.driver.vendor.lower(), self.driver.vendor)
                progress_cb(0.05, f"Connected to {vendor_title} on {self.port_name}")

            self.telemetry = self.driver.read_telemetry(self.conn, progress_cb=progress_cb)
            if self.telemetry is not None:
                if isinstance(self.telemetry.raw_telemetry, dict):
                    self.live_sensors = dict(self.telemetry.raw_telemetry)
                else:
                    self.live_sensors = {}
                if self.telemetry.error_counters and "error_counters" not in self.live_sensors:
                    self.live_sensors["error_counters"] = dict(self.telemetry.error_counters)
                if self.telemetry.active_alerts and not self.live_sensors.get("alerts"):
                    self.live_sensors["alerts"] = list(self.telemetry.active_alerts)
                if self.identification is None and self.telemetry.identification is not None:
                    self.identification = self.telemetry.identification
                if self.identification and self.identification.raw_ident:
                    self.raw_model_str = self.identification.raw_ident
            return True
        except Exception as e:
            if progress_cb:
                progress_cb(1.0, f"Error: {e}")
            raise

    def read_all(
        self,
        progress_cb: Optional[Callable[[float, str], None]] = None
    ) -> bool:
        """Alias for run_interrogation() matching JuraStatsSession API."""
        return self.run_interrogation(progress_cb=progress_cb)

    def apply_local_offset_override(self, *args: Any, **kwargs: Any) -> bool:
        """No-op compatibility stub for multi-manufacturer sessions."""
        return False

    def get_structured_summary(self) -> Dict[str, Any]:
        """Generate structured summary dictionary compatible with export & GUI."""
        if self.telemetry is None:
            return {}

        t = self.telemetry
        ident = t.identification or ApplianceIdentification(
            vendor=t.vendor,
            model=t.model
        )

        beverages_list = [
            {
                "code": b.code,
                "name": b.name,
                "count": b.count,
                "is_double": b.is_double,
                "category": b.category,
                "type": b.category,
            }
            for b in t.beverages
        ]

        maintenance_list = [
            {
                "name": m.name,
                "label": m.name,
                "count": m.count,
                "percent": m.percent,
                "percentage": m.percent,
                "warning": m.warning
            }
            for m in t.maintenance
        ]

        live_sensors_payload: Dict[str, Any] = {}
        if isinstance(t.raw_telemetry, dict) and (
            "switches" in t.raw_telemetry or "telemetry" in t.raw_telemetry or "capabilities" in t.raw_telemetry
        ):
            live_sensors_payload = dict(t.raw_telemetry)
        live_sensors_payload.setdefault("switches", t.switches)
        live_sensors_payload.setdefault("sensors", t.sensors)
        if t.error_counters and not live_sensors_payload.get("error_counters"):
            live_sensors_payload["error_counters"] = dict(t.error_counters)
        else:
            live_sensors_payload.setdefault("error_counters", dict(t.error_counters))
        if t.active_alerts and not live_sensors_payload.get("alerts"):
            live_sensors_payload["alerts"] = list(t.active_alerts)
        else:
            live_sensors_payload.setdefault("alerts", list(t.active_alerts))
        live_sensors_payload.setdefault("port", self.port_name)
        live_sensors_payload.setdefault("timestamp", t.timestamp)

        serial_str = ident.serial_number or "N/A"
        serial_ok = bool(serial_str and serial_str != "N/A")

        fw_str = ident.firmware_version or ""
        m_ef = re.search(r"\b(EF\d+)\b", fw_str, re.IGNORECASE)
        ef_norm = m_ef.group(1).upper() if m_ef else fw_str

        telem_metrics: Dict[str, Any] = dict(t.operational_metrics or {})
        if ident.serial_number:
            telem_metrics.setdefault("serial_number", ident.serial_number)
        else:
            telem_metrics.setdefault("serial_number", serial_str)

        serial_read_status = telem_metrics.get("serial_read_status") or ("ok" if serial_ok else "failed")
        art_cand = str(ident.article_number or "").strip()
        article_str = (
            art_cand
            if art_cand and art_cand.upper() not in ("N/A", "NONE")
            else (ident.raw_ident or "N/A")
        )
        prod_date_str = str(ident.production_date or telem_metrics.get("production_date") or "N/A").strip() or "N/A"

        return {
            "spectra_version": f"Build {__build__}",
            "spectra_build": __build__,
            "port": self.port_name,
            "machine_model": t.model,
            "appliance_type": t.model,
            "vendor": t.vendor,
            "manufacturer": t.vendor,
            "serial_number": serial_str,
            "serial_read_status": serial_read_status,
            "production_date": prod_date_str,
            "ean_code": telem_metrics.get("ean_code", "N/A"),
            "firmware_version": fw_str,
            "firmware_string": fw_str,
            "ef_code": ef_norm,
            "article_number": article_str,
            "protocol_mode": ident.protocol_name,
            "total_cups": t.total_cups,
            "total_preparations": t.total_preparations,
            "beverages": beverages_list,
            "maintenance": maintenance_list,
            "live_sensors": live_sensors_payload,
            "error_counters": dict(t.error_counters),
            "alerts": list(t.active_alerts),
            "telemetry": telem_metrics,
            "timestamp": t.timestamp,
            "power_spec": ident.voltage_spec
        }

    def get_formatted_report(self) -> str:
        """Generate human-readable text diagnostic report."""
        return redact_ble_mac(format_text_summary(self.get_structured_summary()))

    def export_text_report(self) -> str:
        """Export human-readable text report (JuraStatsSession-compatible API)."""
        return redact_ble_mac(self.get_formatted_report())

    def export_json(self) -> str:
        """Export structured JSON report (JuraStatsSession-compatible API)."""
        return redact_ble_mac(json.dumps(self.get_structured_summary(), indent=2, ensure_ascii=False))

    def export_csv(self) -> str:
        """Export RFC 4180 CSV report (JuraStatsSession-compatible API)."""
        return redact_ble_mac(format_csv_summary(self.get_structured_summary()))


def format_text_summary(summary: Dict[str, Any]) -> str:
    """Generate a clean, human-readable terminal/text diagnostic report."""
    if not summary:
        return "No diagnostic data available.\n"

    lines = []
    lines.append("=" * 78)
    vendor = str(summary.get("vendor") or "Appliance").strip()
    model = str(summary.get("machine_model") or "Unknown").strip()
    spectra_ver = str(summary.get("spectra_version") or f"Build {__build__}").strip()
    lines.append(f"{vendor.upper()} COFFEE MACHINE DIAGNOSTICS & TELEMETRY REPORT")
    lines.append(f"SPECTRA Diagnostics Suite ({spectra_ver}) (Hardware Telemetry - {vendor} Module)")
    lines.append("=" * 78)
    lines.append("")

    raw_ts = str(summary.get("timestamp") or "").strip()
    diag_date = raw_ts
    if raw_ts:
        try:
            dt = datetime.strptime(raw_ts, "%Y-%m-%d %H:%M:%S")
            diag_date = dt.strftime("%d.%m.%Y %H:%M:%S")
        except ValueError:
            pass
    else:
        diag_date = datetime.now().strftime("%d.%m.%Y %H:%M:%S")

    port_str = redact_ble_mac(str(summary.get("port") or "N/A"))
    lines.append(f"Date of diagnosis: {diag_date}")
    lines.append(f"Connection Port:   {port_str}")
    lines.append("")
    lines.append("-" * 78)
    lines.append("APPLIANCE IDENTIFICATION & SYSTEM DATA:")
    lines.append("-" * 78)
    lines.append(f"Appliance Type:    {vendor} — {model}")
    art_num = summary.get("article_number")
    if art_num and str(art_num).strip().upper() != "N/A":
        lines.append(f"Article Number:    {art_num}")
    fw_str = summary.get("firmware_version") or summary.get("firmware_string")
    if fw_str and str(fw_str).strip().upper() != "N/A":
        lines.append(f"Software Version:  {fw_str}")
    serial = summary.get("serial_number", "N/A")
    proto = summary.get("protocol_mode", "N/A")
    lines.append(f"Serial Number:     {serial}")
    telem = summary.get("telemetry") if isinstance(summary.get("telemetry"), dict) else {}
    ean = summary.get("ean_code") or telem.get("ean_code")
    if ean and str(ean).strip().upper() != "N/A":
        lines.append(f"EAN-Code:          {ean}")
    prod_date = summary.get("production_date") or telem.get("production_date")
    if prod_date and str(prod_date).strip().upper() != "N/A":
        lines.append(f"Production Date:   {prod_date}")
    lines.append(f"Protocol:          {proto}")
    cups = summary.get("total_cups", 0)
    preps = summary.get("total_preparations", 0)
    lines.append(f"Total Dispensed:   {cups:,} cups ({preps:,} total preparations)")

    lines.append("\n[BEVERAGE DISPENSING COUNTERS]")
    for b in summary.get("beverages", []):
        d_str = " (Double)" if b.get("is_double") else ""
        name = b.get("name", "Beverage") + d_str
        count = b.get("count", 0)
        lines.append(f"  * {name:<36}: {count:>8,}")

    lines.append("\n[MAINTENANCE & HYGIENE]")
    for m in summary.get("maintenance", []):
        pct = m.get("percent")
        pct_str = f" ({pct}%)" if pct is not None else ""
        name = m.get("name", "Maintenance Task")
        count = m.get("count", 0)
        lines.append(f"  * {name:<36}: {count:>8,}{pct_str}")

    if telem:
        lines.append("\n[OPERATIONAL METRICS & HARDWARE SPECS]")
        for k, v in telem.items():
            if not isinstance(v, (dict, list)):
                key_fmt = k.replace("_", " ").title()
                lines.append(f"  * {key_fmt:<36}: {v}")

    lines.append("=" * 78)
    return redact_ble_mac("\n".join(lines) + "\n")


def format_csv_summary(summary: Dict[str, Any]) -> str:
    """Generate RFC 4180 compliant CSV string using standard csv.writer."""
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["Category", "Metric", "Value"])
    writer.writerow(["Metadata", "SPECTRA Version", summary.get("spectra_version") or f"Build {__build__}"])
    writer.writerow(["Metadata", "Date of Diagnosis", summary.get("timestamp") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")])
    writer.writerow(["Metadata", "Connection Port", redact_ble_mac(str(summary.get("port") or "N/A"))])
    writer.writerow(["Identity", "Vendor", summary.get("vendor", "Unknown")])
    writer.writerow(["Identity", "Model", summary.get("machine_model", "Unknown")])
    writer.writerow(["Identity", "Article Number", summary.get("article_number", "N/A")])
    writer.writerow(["Identity", "Serial", summary.get("serial_number", "N/A")])
    writer.writerow(["Summary", "Total Cups", summary.get("total_cups", 0)])
    writer.writerow(["Summary", "Total Preparations", summary.get("total_preparations", 0)])
    for b in summary.get("beverages", []):
        writer.writerow(["Beverage", b.get("name", "Product"), b.get("count", 0)])
    for m in summary.get("maintenance", []):
        writer.writerow(["Maintenance", m.get("name") or m.get("label", "Maintenance"), m.get("count", 0)])
    return redact_ble_mac(output.getvalue())


# Universal Alias
WRATSession = SpectraSession
