"""SPECTRA Kalerm HMI Firmware & Translation Inspector cohesive package."""

import importlib
import importlib.util

from spectra_hmi.elf_tools import (
    DEFAULT_KALERM_DIR,
    ELF_MAGIC,
    HAS_CRYPTO,
    HAS_RUST_CORE,
    _rust_core,
    __build__,
    __version__,
    DialogUnavailableError,
    ElfSegment,
    ElfSection,
    encode_arm_movw_movt,
    decode_arm_movw_movt,
    AutoGlossary,
)
from spectra_hmi.inspector import (
    KalermHmiInspector,
    prompt_file_browser,
    prompt_save_file_dialog,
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


def launch_hmi_inspector_gui(*args, **kwargs):
    from spectra_hmi.gtk_ui import launch_hmi_inspector_gui as _fn
    return _fn(*args, **kwargs)


def main(*args, **kwargs):
    from spectra_hmi.cli_runner import main as _fn
    return _fn(*args, **kwargs)


_LAZY_SUBMODULES = {"gtk_ui", "cli_runner"}
_LAZY_GTK_EXPORTS = {
    "HmiInspectorDialog": "HmiInspectorDialog",
    "HmiInspectorWindow": "HmiInspectorDialog",
}


def __getattr__(name: str):
    if name in _LAZY_SUBMODULES:
        return importlib.import_module(f"spectra_hmi.{name}")
    if name in _LAZY_GTK_EXPORTS:
        if not HAS_GTK:
            raise AttributeError(f"module 'spectra_hmi' has no attribute {name!r}")
        return _LazyAttrProxy("spectra_hmi.gtk_ui", _LAZY_GTK_EXPORTS[name])
    raise AttributeError(f"module 'spectra_hmi' has no attribute {name!r}")
