"""SPECTRA Memory Mapper cohesive package."""

import importlib
import importlib.util

from spectra_mapper.models import (
    STATUS_MAPPED,
    STATUS_THEORETICAL,
    STATUS_UNKNOWN,
    STATUS_BLANK,
    SAFE_READ_PREFIXES,
    FORBIDDEN_WRITE_COMMANDS,
    TWO_DIGIT_ADDRESS_EFS,
    UNIVERSAL_REGISTERS,
    THEORETICAL_REGISTERS,
    RegisterEntry,
    MemorySnapshot,
)
from spectra_mapper.engine import (
    MemoryMapperEngine,
    HAS_RUST_CORE,
    _rust_core,
    SCRIPT_DIR,
)
from spectra_mapper.guided_probe import (
    DEFAULT_PROBE_COMPONENTS,
    DEFAULT_LATCH_EEPROM_ADDRS,
    GuidedProbeSession,
    parse_live_frames_to_snapshot,
    extract_probe_signals,
    evaluate_sensor_rule,
    build_sensor_map_entry,
    build_not_tracked_entry,
    get_component_meta,
    sanitize_component_id,
)

# Check GTK availability without eagerly importing gi / gi.repository.Gtk
HAS_GTK = importlib.util.find_spec("gi") is not None


class _LazyAttrProxy:
    """Defer importing GTK3/CLI submodules until the symbol is actually used."""

    def __init__(self, module_name: str, attr_name: str):
        self._module_name = module_name
        self._attr_name = attr_name
        self._target = None

    def _resolve(self):
        if self._target is None:
            mod = importlib.import_module(self._module_name)
            self._target = getattr(mod, self._attr_name)
        return self._target

    def __call__(self, *args, **kwargs):
        return self._resolve()(*args, **kwargs)

    def __getattr__(self, item):
        return getattr(self._resolve(), item)

    def __instancecheck__(self, instance):
        return isinstance(instance, self._resolve())


def print_banner(*args, **kwargs):
    from spectra_mapper.cli_runner import print_banner as _fn
    return _fn(*args, **kwargs)


def run_cli(*args, **kwargs):
    from spectra_mapper.cli_runner import run_cli as _fn
    return _fn(*args, **kwargs)


def main(*args, **kwargs):
    from spectra_mapper.cli_runner import main as _fn
    return _fn(*args, **kwargs)


ANSI = _LazyAttrProxy("spectra_mapper.cli_runner", "ANSI")

_LAZY_SUBMODULES = {"gtk_ui", "cli_runner"}
_LAZY_GTK_EXPORTS = {"MemoryMapperWindow"}


def __getattr__(name: str):
    if name in _LAZY_SUBMODULES:
        return importlib.import_module(f"spectra_mapper.{name}")
    if name in _LAZY_GTK_EXPORTS:
        if not HAS_GTK:
            raise AttributeError(f"module 'spectra_mapper' has no attribute {name!r}")
        return _LazyAttrProxy("spectra_mapper.gtk_ui", name)
    raise AttributeError(f"module 'spectra_mapper' has no attribute {name!r}")


__all__ = [
    "STATUS_MAPPED",
    "STATUS_THEORETICAL",
    "STATUS_UNKNOWN",
    "STATUS_BLANK",
    "SAFE_READ_PREFIXES",
    "FORBIDDEN_WRITE_COMMANDS",
    "TWO_DIGIT_ADDRESS_EFS",
    "UNIVERSAL_REGISTERS",
    "THEORETICAL_REGISTERS",
    "RegisterEntry",
    "MemorySnapshot",
    "MemoryMapperEngine",
    "HAS_RUST_CORE",
    "_rust_core",
    "SCRIPT_DIR",
    "ANSI",
    "print_banner",
    "run_cli",
    "HAS_GTK",
    "main",
]
if HAS_GTK:
    __all__.append("MemoryMapperWindow")
