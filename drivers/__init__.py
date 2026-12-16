#!/usr/bin/env python3
"""
SPECTRA — Universal Hardware Telemetry & Logic Board Diagnostics
Appliance Driver Registry & Auto-Detection Engine
"""

from typing import Dict, List, Type, Optional, Tuple, Any

from .base import (
    BaseApplianceDriver,
    ApplianceCapabilities,
    ApplianceIdentification,
    SensorReading,
    BeverageCounter,
    MaintenanceMetric,
    ApplianceTelemetry
)
from .jura.driver import JuraDriver
from .nivona.driver import NivonaDriver
from .lamanti_kl.driver import LamantiKLDriver
from .lamanti_jn.driver import LamantiJNDriver


DRIVER_REGISTRY: Dict[str, Type[BaseApplianceDriver]] = {
    "jura": JuraDriver,
    "nivona": NivonaDriver,
    "lamanti-kl": LamantiKLDriver,
    "lamanti-jn": LamantiJNDriver
}

DRIVER_DISPLAY_NAMES = {
    "auto": "⚡ Auto-Detect Connected Machine",
    "jura": "☕ Jura (Optical & Smart Connect)",
    "nivona": "☕ Nivona (CafeRomatica Series)",
    "lamanti-kl": "🏢 Lamanti-KL (Kalerm E/X/O Series)",
    "lamanti-jn": "🥤 Lamanti-JN (Jetinno JL Commercial & Vending)"
}


def list_drivers() -> List[Tuple[str, str, Type[BaseApplianceDriver]]]:
    """Return list of (vendor_key, display_name, driver_class)."""
    res = []
    for key, cls in DRIVER_REGISTRY.items():
        res.append((key, DRIVER_DISPLAY_NAMES.get(key, key.title()), cls))
    return res


def get_driver(vendor_key: str) -> BaseApplianceDriver:
    """Instantiate and return driver for specified vendor key."""
    key = vendor_key.strip().lower()
    if key in DRIVER_REGISTRY:
        return DRIVER_REGISTRY[key]()
    raise ValueError(f"Unknown appliance vendor '{vendor_key}'. Supported: {list(DRIVER_REGISTRY.keys())}")


def detect_driver(conn: Any) -> Tuple[Optional[BaseApplianceDriver], Optional[ApplianceIdentification]]:
    """
    Intelligently probe connected serial port across all supported manufacturers:
    1. Nivona via Eugster/Frismag EFSP binary / ASCII protocol
    2. Jura via Eugster/Frismag ASCII protocol (TY:) & Smart Connect @-protocol
    3. Lamanti-KL via Kalerm Modbus RTU
    4. Lamanti-JN via Jetinno IO Board Serial Protocol
    Falls back across alternate driver-supported baudrates (e.g. 38400) on real hardware.
    """
    probe_classes: List[Type[BaseApplianceDriver]] = [
        NivonaDriver,
        JuraDriver,
        LamantiKLDriver,
        LamantiJNDriver,
    ]
    for drv_cls in probe_classes:
        try:
            drv = drv_cls()
            ident = drv.probe(conn)
            if ident:
                return drv, ident
        except Exception:
            pass

    if not getattr(conn, "is_demo", False) and hasattr(conn, "set_baudrate"):
        orig_baud = int(getattr(conn, "baudrate", 9600) or 9600)
        alt_bauds: List[int] = []
        for drv_cls in probe_classes:
            for b in getattr(drv_cls, "supported_baudrates", []):
                if b != orig_baud and b not in alt_bauds:
                    alt_bauds.append(b)

        for alt_baud in alt_bauds:
            try:
                switched = conn.set_baudrate(alt_baud)
                if switched is False:
                    continue
            except Exception:
                continue
            for drv_cls in probe_classes:
                if alt_baud not in getattr(drv_cls, "supported_baudrates", []):
                    continue
                try:
                    drv = drv_cls()
                    ident = drv.probe(conn)
                    if ident:
                        return drv, ident
                except Exception:
                    pass

        try:
            conn.set_baudrate(orig_baud)
        except Exception:
            pass

    return None, None


__all__ = [
    "BaseApplianceDriver",
    "ApplianceCapabilities",
    "ApplianceIdentification",
    "SensorReading",
    "BeverageCounter",
    "MaintenanceMetric",
    "ApplianceTelemetry",
    "JuraDriver",
    "NivonaDriver",
    "LamantiKLDriver",
    "LamantiJNDriver",
    "DRIVER_REGISTRY",
    "DRIVER_DISPLAY_NAMES",
    "list_drivers",
    "get_driver",
    "detect_driver"
]
