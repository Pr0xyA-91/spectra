#!/usr/bin/env python3
"""
Jura Machine Profiles Database Manager
Loads and queries machine profiles (products, maintenance items, alerts)
for over 75 modern Jura coffee machines.
"""

import os
import re
import copy
import json
import datetime
import tempfile
import threading
from typing import Optional, Dict, Any, List

DATA_FILE = os.path.join(os.path.dirname(__file__), "profiles_data.json")
LEGACY_CATALOG_FILE = os.path.join(os.path.dirname(__file__), "spectra_stats", "jura_extended_catalog.json")
DOCS_MODELS_DIR = os.path.join(os.path.dirname(__file__), "docs", "models")
EEPROM_OVERRIDES_FILE = os.path.join(os.path.expanduser("~/.config/spectra"), "eeprom_overrides.json")
SENSOR_OVERRIDES_FILE = os.path.join(os.path.expanduser("~/.config/spectra"), "sensor_overrides.json")
_OVERRIDES_LOCK = threading.Lock()
_OVERRIDES_CACHE: Optional[Dict[str, Any]] = None
_OVERRIDES_CACHE_MTIME: float = -1.0
_OVERRIDES_CACHE_PATH: str = ""
_SENSOR_OV_CACHE: Optional[Dict[str, Any]] = None
_SENSOR_OV_CACHE_MTIME: float = -1.0
_SENSOR_OV_CACHE_PATH: str = ""

# Default fallback profile if machine model is unknown
DEFAULT_PROFILE = {
    "model_family": "Generic Jura Automatic",
    "products": [
        {"code": 1, "name": "Ristretto", "is_double": False, "active": True},
        {"code": 2, "name": "Espresso", "is_double": False, "active": True},
        {"code": 3, "name": "Coffee", "is_double": False, "active": True},
        {"code": 4, "name": "Cappuccino", "is_double": False, "active": True},
        {"code": 5, "name": "Milk Coffee", "is_double": False, "active": True},
        {"code": 6, "name": "Espresso Macchiato", "is_double": False, "active": True},
        {"code": 7, "name": "Latte Macchiato", "is_double": False, "active": True},
        {"code": 8, "name": "Milk Foam", "is_double": False, "active": True},
        {"code": 10, "name": "Milk Portion", "is_double": False, "active": True},
        {"code": 13, "name": "Hot Water", "is_double": False, "active": True},
        {"code": 17, "name": "2 Ristretti", "is_double": True, "active": True},
        {"code": 18, "name": "2 Espressi", "is_double": True, "active": True},
        {"code": 19, "name": "2 Coffees", "is_double": True, "active": True},
        {"code": 45, "name": "Hot Water (Green Tea)", "is_double": False, "active": True},
        {"code": 46, "name": "Flat White", "is_double": False, "active": True},
    ],
    "maintenance_counters": [
        "Cleaning", "FilterChange", "Decalc", "CappuRinse", "CoffeeRinse", "CappuClean"
    ],
    "maintenance_percentages": [
        "Cleaning", "FilterChange", "Decalc"
    ],
    "alerts": [
        {"bit": 0, "blocking": True, "name": "insert tray"},
        {"bit": 1, "blocking": True, "name": "fill water"},
        {"bit": 2, "blocking": True, "name": "empty grounds"},
        {"bit": 3, "blocking": True, "name": "empty tray"},
        {"bit": 4, "blocking": True, "name": "insert coffee bin"},
        {"bit": 10, "blocking": False, "name": "no beans"},
        {"bit": 12, "blocking": False, "name": "heating up"},
        {"bit": 13, "blocking": False, "name": "coffee ready"},
        {"bit": 18, "blocking": False, "name": "coffee rinsing"},
    ]
}

_PROFILES_CACHE = None
_LEGACY_CATALOG_CACHE = None
_MODEL_SPECS_CACHE = None
_MODEL_SPECS_BY_EF_LIST = None
_MODEL_SPECS_BY_EF_ART = None
_PROFILE_LOOKUP_CACHE = {}
_MODEL_SPEC_LOOKUP_CACHE = {}
_CACHE_LOCK = threading.RLock()


def _shallow_copy_record(d: Dict[str, Any]) -> Dict[str, Any]:
    """Lightweight 1-level copy of a cached spec/profile dict (avoids heavy recursive deepcopy)."""
    return {
        k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v)
        for k, v in d.items()
    }


def invalidate_model_specs_cache() -> None:
    """Thread-safe invalidation of model specs and profile lookup caches."""
    global _LEGACY_CATALOG_CACHE, _MODEL_SPECS_CACHE, _MODEL_SPECS_BY_EF_LIST, _MODEL_SPECS_BY_EF_ART, _OVERRIDES_CACHE, _OVERRIDES_CACHE_MTIME, _OVERRIDES_CACHE_PATH, _SENSOR_OV_CACHE, _SENSOR_OV_CACHE_MTIME, _SENSOR_OV_CACHE_PATH
    with _CACHE_LOCK:
        _LEGACY_CATALOG_CACHE = None
        _MODEL_SPECS_CACHE = None
        _MODEL_SPECS_BY_EF_LIST = None
        _MODEL_SPECS_BY_EF_ART = None
        _MODEL_SPEC_LOOKUP_CACHE.clear()
        _PROFILE_LOOKUP_CACHE.clear()
    with _OVERRIDES_LOCK:
        _OVERRIDES_CACHE = None
        _OVERRIDES_CACHE_MTIME = -1.0
        _OVERRIDES_CACHE_PATH = ""
        _SENSOR_OV_CACHE = None
        _SENSOR_OV_CACHE_MTIME = -1.0
        _SENSOR_OV_CACHE_PATH = ""


def load_profiles() -> dict:
    global _PROFILES_CACHE
    with _CACHE_LOCK:
        if _PROFILES_CACHE is None:
            if os.path.exists(DATA_FILE):
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    _PROFILES_CACHE = json.load(f)
            else:
                _PROFILES_CACHE = {}
        return _PROFILES_CACHE


def load_model_specs() -> dict:
    """Load all structured model specification overrides from docs/models/*.json."""
    global _MODEL_SPECS_CACHE, _MODEL_SPECS_BY_EF_LIST, _MODEL_SPECS_BY_EF_ART
    with _CACHE_LOCK:
        if _MODEL_SPECS_CACHE is not None:
            return _MODEL_SPECS_CACHE

        specs = {}
        by_ef_list: Dict[str, List[Dict[str, Any]]] = {}
        by_ef_art: Dict[tuple, Dict[str, Any]] = {}
        candidates = [
            DOCS_MODELS_DIR,
            os.path.join(os.path.dirname(__file__), "..", "docs", "models"),
            os.path.join(os.getcwd(), "docs", "models")
        ]
        for d in candidates:
            if os.path.exists(d):
                import glob
                for fpath in sorted(glob.glob(os.path.join(d, "*.json"))):
                    try:
                        with open(fpath, "r", encoding="utf-8") as f:
                            data = json.load(f)
                        ef = data.get("ef_code")
                        base_ef = ""
                        if ef:
                            ef_up = ef.upper()
                            specs[ef_up] = data
                            m = re.search(r'(EF\w+)', ef_up)
                            if m:
                                base_ef = m.group(1)
                                specs.setdefault(base_ef, data)
                                by_ef_list.setdefault(base_ef, []).append(data)
                        art_single = str(data.get("article_number") or "").strip()
                        if art_single and art_single.lower() not in ("unknown", "n/a"):
                            specs[art_single] = data
                            if base_ef:
                                by_ef_art[(base_ef, art_single)] = data
                        for art in data.get("article_numbers", []):
                            art_s = str(art).strip()
                            if art_s and art_s.lower() not in ("unknown", "n/a"):
                                specs[art_s] = data
                                if base_ef:
                                    by_ef_art[(base_ef, art_s)] = data
                    except Exception:
                        pass
                break
        _MODEL_SPECS_CACHE = specs
        _MODEL_SPECS_BY_EF_LIST = by_ef_list
        _MODEL_SPECS_BY_EF_ART = by_ef_art
        return _MODEL_SPECS_CACHE


def list_model_candidates_for_ef(ef_code: str) -> List[Dict[str, Any]]:
    """Return distinct known model specs sharing the same base EF token (for ambiguity reporting)."""
    if not ef_code:
        return []
    m = re.search(r'(EF\w+)', str(ef_code).strip().upper())
    if not m:
        return []
    base_ef = m.group(1)
    with _CACHE_LOCK:
        load_model_specs()
        items = (_MODEL_SPECS_BY_EF_LIST or {}).get(base_ef, [])
        seen = set()
        out: List[Dict[str, Any]] = []
        for spec in items:
            fam = str(spec.get("model_family") or "").strip()
            art = str(spec.get("article_number") or "").strip()
            ef = str(spec.get("ef_code") or "").strip()
            key = (fam.upper(), art)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "model_family": fam,
                "article_number": art,
                "ef_code": ef,
            })
        return out


def _clean_article_number(article_number: Optional[str]) -> str:
    art = str(article_number or "").strip()
    if not art or art.lower() in ("unknown", "n/a", "none"):
        return ""
    return art


def _spec_declared_articles(spec: Optional[dict]) -> set:
    """Return normalized hardware article numbers explicitly declared by a model spec."""
    arts = set()
    if not isinstance(spec, dict):
        return arts
    single = _clean_article_number(spec.get("article_number"))
    if single:
        arts.add(single)
    for a in spec.get("article_numbers") or []:
        cleaned = _clean_article_number(a)
        if cleaned:
            arts.add(cleaned)
    return arts


def spec_matches_article(spec: Optional[dict], article_number: Optional[str]) -> bool:
    """Return True if spec matches the given hardware article (or if either side has no article)."""
    if not isinstance(spec, dict):
        return False
    art_clean = _clean_article_number(article_number)
    if not art_clean:
        return True
    declared = _spec_declared_articles(spec)
    if not declared:
        return True
    return art_clean in declared


def get_model_spec(ef_code_or_art: str, article_number: Optional[str] = None) -> Optional[dict]:
    """Retrieve detailed model specification if available in docs/models/ (article-first disambiguation)."""
    art_clean = _clean_article_number(article_number)
    if not ef_code_or_art and not art_clean:
        return None
    raw_up = str(ef_code_or_art or "").strip().upper()
    cache_key = f"{raw_up}|ART:{art_clean}" if art_clean else raw_up
    with _CACHE_LOCK:
        if cache_key in _MODEL_SPEC_LOOKUP_CACHE:
            cached = _MODEL_SPEC_LOOKUP_CACHE[cache_key]
            return _shallow_copy_record(cached) if cached is not None else None

        specs = load_model_specs()
        if not specs:
            _MODEL_SPEC_LOOKUP_CACHE[cache_key] = None
            return None

        spec = None
        # 1. EF-scoped hardware article match FIRST (handles cross-EF article reuse like 13636 on EF509M vs EF518M)
        if art_clean and raw_up:
            m_ef = re.search(r'(EF\w+)', raw_up)
            if m_ef and _MODEL_SPECS_BY_EF_ART:
                spec = _MODEL_SPECS_BY_EF_ART.get((m_ef.group(1), art_clean))

        # 2. Global hardware article number match (disambiguates shared EF chips like EF532M E6/E60/WE6)
        if spec is None and art_clean and art_clean in specs:
            spec = specs[art_clean]

        # 3. Exact EF+version or article key match (skip bare-EF fallback when an explicit article_number on a shared multi-model EF did not match)
        if spec is None and raw_up:
            m_shared = re.search(r'(EF\w+)', raw_up) if art_clean else None
            is_unmatched_shared_ef = bool(
                m_shared and _MODEL_SPECS_BY_EF_LIST and len(_MODEL_SPECS_BY_EF_LIST.get(m_shared.group(1), [])) > 1
            )
            if not is_unmatched_shared_ef:
                if raw_up in specs:
                    spec = specs[raw_up]
                else:
                    m = re.search(r'(EF\w+)', raw_up)
                    if m and m.group(1) in specs:
                        spec = specs[m.group(1)]
                    else:
                        simplified = re.sub(r'V\d+$', '', raw_up)
                        if simplified in specs:
                            spec = specs[simplified]

        if len(_MODEL_SPEC_LOOKUP_CACHE) >= 512:
            _MODEL_SPEC_LOOKUP_CACHE.pop(next(iter(_MODEL_SPEC_LOOKUP_CACHE)), None)
        _MODEL_SPEC_LOOKUP_CACHE[cache_key] = spec
        return _shallow_copy_record(spec) if spec is not None else None


def _is_generic_placeholder_products(products: Any) -> bool:
    """Detect the 6-item generic placeholder product list present on *M/*D stub entries in profiles_data.json."""
    if not isinstance(products, list) or len(products) != 6:
        return False
    names = {str(p.get("name") or "").strip().lower() for p in products if isinstance(p, dict)}
    return "1 special coffee / ristretto" in names or "2 special coffees" in names


def load_legacy_catalog() -> Dict[str, Any]:
    """Load optional dev-only Jura extended catalog (911 articles + 74 EF EEPROM maps)."""
    global _LEGACY_CATALOG_CACHE
    with _CACHE_LOCK:
        if _LEGACY_CATALOG_CACHE is not None:
            return _LEGACY_CATALOG_CACHE
        if os.path.exists(LEGACY_CATALOG_FILE):
            try:
                with open(LEGACY_CATALOG_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    _LEGACY_CATALOG_CACHE = data
                    return _LEGACY_CATALOG_CACHE
            except Exception as e:
                print(f"Error loading legacy catalog: {e}")
        _LEGACY_CATALOG_CACHE = {}
        return _LEGACY_CATALOG_CACHE


def lookup_legacy_catalog_entry(
    raw_model_or_ef: str, article_number: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """
    Resolve an exact article number and/or TY: prefix against the optional dev-only
    Jura extended catalog. Returns a normalized spec-shaped dict or None.
    """
    cat = load_legacy_catalog()
    if not cat:
        return None
    articles = cat.get("articles") or {}
    routes = cat.get("ty_routes") or []
    tcr_maps = cat.get("tcr_maps") or {}

    art_clean = _clean_article_number(article_number)
    art_entry = articles.get(art_clean) if art_clean else None

    raw_up = str(raw_model_or_ef or "").strip().upper()
    best_tcr = None
    best_len = 0
    if raw_up:
        for r in routes:
            pref = str(r.get("ty_prefix") or "").strip().upper()
            if pref and raw_up.startswith(pref) and len(pref) > best_len:
                best_len = len(pref)
                best_tcr = str(r.get("tcr") or "").lower()
        # Base-EF fallback for newer firmware revisions (e.g. EF533M V02.09 -> EF533M V01. / ef533.tcr)
        if not best_tcr:
            m_ef = re.search(r'(EF\w+)', raw_up)
            base_ef = m_ef.group(1) if m_ef else raw_up.split()[0]
            for r in routes:
                pref = str(r.get("ty_prefix") or "").strip().upper()
                pref_base = pref.split()[0] if pref else ""
                if pref_base and pref_base == base_ef:
                    best_tcr = str(r.get("tcr") or "").lower()
                    break

    tcr_data = tcr_maps.get(best_tcr) if best_tcr else None
    if not art_entry and not tcr_data:
        return None

    out: Dict[str, Any] = {"_legacy_catalog": True}
    if art_entry:
        out["article_number"] = art_entry.get("article_number", art_clean)
        out["article_numbers"] = [out["article_number"]]
        out["model_family"] = art_entry.get("model_family") or f"Jura {art_clean}"
        out["appliance_type"] = art_entry.get("appliance_type") or f"{art_clean} {out['model_family']}"
        if art_entry.get("market_regions"):
            out["market_regions"] = list(art_entry["market_regions"])
        if art_entry.get("address_width") in (2, 4):
            out["address_width"] = int(art_entry["address_width"])
        if art_entry.get("max_words"):
            out["max_words"] = int(art_entry["max_words"])
        out["_legacy_article_match"] = True

    if tcr_data:
        prods = tcr_data.get("products") or []
        maint = tcr_data.get("maintenance") or []
        if prods or maint:
            out["verified_offsets"] = {
                "products": copy.deepcopy(prods),
                "maintenance": copy.deepcopy(maint),
                "maintenance_pct": [],
            }
            out["products"] = [
                {
                    "code": idx + 1,
                    "name": p["name"],
                    "is_double": bool(p.get("is_double")),
                    "active": True,
                }
                for idx, p in enumerate(prods)
            ]
            out["maintenance_counters"] = [m["name"] for m in maint]
        if tcr_data.get("error_history"):
            out["error_history"] = copy.deepcopy(tcr_data["error_history"])
        if tcr_data.get("telemetry"):
            out["telemetry_registers"] = copy.deepcopy(tcr_data["telemetry"])
        if tcr_data.get("settings"):
            out["settings_registers"] = copy.deepcopy(tcr_data["settings"])
        if tcr_data.get("custom_registers"):
            out["custom_registers"] = copy.deepcopy(tcr_data["custom_registers"])
        out["_legacy_tcr"] = best_tcr

    return out


def _extract_board_family_token(fw_str: str) -> str:
    """Extract normalized board family prefix (e.g., 'EF533M V02.09' -> 'EF533', 'EF520D V01.04' -> 'EF520')."""
    s = str(fw_str or "").strip().upper()
    if not s:
        return ""
    m = re.search(r"\b(EF\d+)[A-Z]?\b", s)
    if m:
        return m.group(1)
    m2 = re.search(r"\b([GMT]\d{3,4})[A-Z]?\b", s)
    if m2:
        return m2.group(1)
    return ""


def _normalize_fw_token(fw_str: str) -> str:
    """Normalize a Jura TY:/TY$: firmware string for interlock table comparison."""
    s = str(fw_str or "").strip().upper()
    if not s:
        return ""
    # Strip leading response prefixes if present
    s = re.sub(r"^TY\$?:", "", s).strip()
    # Collapse whitespace
    return re.sub(r"\s+", " ", s)


def verify_board_interlock(
    mainboard_fw: Optional[str],
    display_fw: Optional[str],
    mainboard_loader: Optional[str] = None,
    display_loader: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Cross-check Mainboard firmware (TY:) against Display / Sub-MCU firmware (TY$:)
    using:
      1. Universal hardware family prefix check (works on all Jura models)
      2. Jura Extended interlock matrix (board_interlocks in jura_extended_catalog.json)

    Returns a structured dict:
      {
        "status": "verified" | "family_match" | "warning" | "mismatch" | "not_applicable",
        "severity": "ok" | "info" | "warn" | "error",
        "mainboard_fw": ...,
        "display_fw": ...,
        "mainboard_family": ...,
        "display_family": ...,
        "expected_displays": [...],
        "message": ...,
      }
    """
    m_fw = _normalize_fw_token(mainboard_fw or "")
    d_fw = _normalize_fw_token(display_fw or "")

    # Ignore single-board or symbol-display machines with no real sub-MCU firmware string
    if (
        not m_fw
        or not d_fw
        or d_fw in ("N/A", "NONE", "NULL", "---")
        or d_fw.startswith("N/A ")
        or d_fw.startswith("N/A(")
        or "SYMBOL DISPLAY" in d_fw
    ):
        return {
            "status": "not_applicable",
            "severity": "info",
            "mainboard_fw": m_fw or "N/A",
            "display_fw": d_fw or "N/A",
            "mainboard_family": _extract_board_family_token(m_fw),
            "display_family": "",
            "expected_displays": [],
            "message": "Single-board or symbol-display architecture (no separate display sub-MCU firmware).",
        }

    m_fam = _extract_board_family_token(m_fw)
    d_fam = _extract_board_family_token(d_fw)

    # 1. Universal hardware family mismatch check
    if m_fam and d_fam and m_fam != d_fam:
        return {
            "status": "mismatch",
            "severity": "error",
            "mainboard_fw": m_fw,
            "display_fw": d_fw,
            "mainboard_family": m_fam,
            "display_family": d_fam,
            "expected_displays": [],
            "message": (
                f"Incompatible hardware family pairing: Mainboard {m_fam} ({m_fw}) "
                f"paired with Display {d_fam} ({d_fw}). Verify board swap compatibility."
            ),
        }

    # 2. Check Jura Extended interlock matrix (when available in dev catalog)
    cat = load_legacy_catalog()
    interlocks = cat.get("board_interlocks") if isinstance(cat, dict) else None
    if isinstance(interlocks, list) and interlocks:
        exact_main_rows = [
            r for r in interlocks
            if _normalize_fw_token(r.get("mainboard_fw", "")) == m_fw
        ]
        if exact_main_rows:
            expected_displays = sorted({
                _normalize_fw_token(r.get("display_fw", ""))
                for r in exact_main_rows
                if r.get("display_fw")
            })
            if d_fw in expected_displays:
                # Optional loader compatibility check if both loaders were provided
                m_ldr = _normalize_fw_token(mainboard_loader or "")
                d_ldr = _normalize_fw_token(display_loader or "")
                if m_ldr and d_ldr:
                    ldr_ok = any(
                        _normalize_fw_token(r.get("display_fw", "")) == d_fw
                        and _normalize_fw_token(r.get("mainboard_loader", "")) == m_ldr
                        and _normalize_fw_token(r.get("display_loader", "")) == d_ldr
                        for r in exact_main_rows
                    )
                    if not ldr_ok:
                        return {
                            "status": "warning",
                            "severity": "warn",
                            "mainboard_fw": m_fw,
                            "display_fw": d_fw,
                            "mainboard_family": m_fam,
                            "display_family": d_fam,
                            "expected_displays": expected_displays,
                            "message": (
                                f"Firmware pair {m_fw} + {d_fw} matches, but bootloader pair "
                                f"({m_ldr} / {d_ldr}) is not in the factory interlock matrix."
                            ),
                        }
                return {
                    "status": "verified",
                    "severity": "ok",
                    "mainboard_fw": m_fw,
                    "display_fw": d_fw,
                    "mainboard_family": m_fam,
                    "display_family": d_fam,
                    "expected_displays": expected_displays,
                    "message": f"Verified factory board pairing ({m_fw} ↔ {d_fw}).",
                }
            return {
                "status": "warning",
                "severity": "warn",
                "mainboard_fw": m_fw,
                "display_fw": d_fw,
                "mainboard_family": m_fam,
                "display_family": d_fam,
                "expected_displays": expected_displays,
                "message": (
                    f"Display firmware {d_fw} is not listed as factory-interlocked with {m_fw}. "
                    f"Known compatible display firmware: {', '.join(expected_displays)}."
                ),
            }

    return {
        "status": "family_match",
        "severity": "ok",
        "mainboard_fw": m_fw,
        "display_fw": d_fw,
        "mainboard_family": m_fam,
        "display_family": d_fam,
        "expected_displays": [],
        "message": (
            f"Matching hardware family ({m_fam or 'verified'}) for {m_fw} ↔ {d_fw}."
        ),
    }


def find_profile(raw_model_or_ef: str, article_number: Optional[str] = None) -> dict:
    """
    Match an EF code (e.g. 'EF536M V02.01', '3C16EF536M V02.01', 'EF1092', 'EF545')
    and optional hardware article number (e.g. '15058') to the best matching machine profile.
    Article number takes precedence when disambiguating shared EF chips.
    Automatically enriches matched profile with model specification from docs/models/ if present.
    """
    raw_up = str(raw_model_or_ef or "").strip().upper()
    art_clean = _clean_article_number(article_number)
    cache_key = f"{raw_up}|ART:{art_clean}" if art_clean else raw_up
    with _CACHE_LOCK:
        if cache_key in _PROFILE_LOOKUP_CACHE:
            return _shallow_copy_record(_PROFILE_LOOKUP_CACHE[cache_key])

        profiles = load_profiles()
        matched_profile = None

        # 1. Resolve base profile from profiles_data.json FIRST so base fields (alerts, products, etc.) are preserved
        if profiles:
            # Extract EF code from string if prefixed
            m = re.search(r'(EF\w+)', raw_up)
            target = m.group(1) if m else raw_up

            # Exact match first
            if target in profiles:
                matched_profile = copy.deepcopy(profiles[target])
                # Enrich *M / *D placeholder stubs with richer base profile products/alerts when available
                if re.match(r'^EF\d+[MD]$', target):
                    base_no_suffix = target[:-1]
                    base_prof = profiles.get(base_no_suffix)
                    if isinstance(base_prof, dict):
                        if _is_generic_placeholder_products(matched_profile.get("products")) and base_prof.get("products"):
                            matched_profile["products"] = copy.deepcopy(base_prof["products"])
                        if len(base_prof.get("alerts") or []) > len(matched_profile.get("alerts") or []):
                            matched_profile["alerts"] = copy.deepcopy(base_prof["alerts"])

            # Try removing suffixes like V2, _C, PP, etc.
            if matched_profile is None:
                simplified = re.sub(r'V\d+$', '', target)
                simplified = re.sub(r'_C$', '', simplified)
                simplified = re.sub(r'(COFFEEONLY|PP|UL|ULV\d+)$', '', simplified)
                if simplified in profiles:
                    matched_profile = copy.deepcopy(profiles[simplified])

            # Longest prefix match
            if matched_profile is None:
                best_key = None
                best_len = 0
                for key in profiles:
                    if target.startswith(key.upper()) and len(key) > best_len:
                        best_key = key
                        best_len = len(key)
                if best_key:
                    matched_profile = copy.deepcopy(profiles[best_key])

            # Check model family match (exact match first, then word-boundary match)
            if matched_profile is None and target:
                for key, p in profiles.items():
                    fam = p.get("model_family", "")
                    if fam and fam.upper() == target:
                        matched_profile = copy.deepcopy(p)
                        break
                if matched_profile is None:
                    for key, p in profiles.items():
                        fam = p.get("model_family", "")
                        if fam and re.search(r'\b' + re.escape(fam.upper()) + r'\b', target):
                            matched_profile = copy.deepcopy(p)
                            break

        # 2. Load model specification from docs/models/*.json (article-first disambiguation)
        had_base_profile = matched_profile is not None
        spec = get_model_spec(raw_model_or_ef, article_number=art_clean or None)
        is_sw_fallback_spec = bool(spec and art_clean and not spec_matches_article(spec, art_clean))
        _IDENTITY_KEYS = frozenset({
            "model_family", "appliance_type", "article_number", "article_numbers", "market_regions"
        })

        if matched_profile is None:
            if spec:
                matched_profile = copy.deepcopy(DEFAULT_PROFILE)
                if is_sw_fallback_spec:
                    for k, v in spec.items():
                        if v is not None and k not in _IDENTITY_KEYS:
                            matched_profile[k] = copy.deepcopy(v)
                    matched_profile["article_number"] = art_clean
                    matched_profile["_software_fallback_spec"] = True
                else:
                    matched_profile.update(spec)
            else:
                matched_profile = copy.deepcopy(DEFAULT_PROFILE)
        elif spec:
            # Merge model-specific specifications on top of base profiles_data.json fields.
            # If matched only via software-version fallback for an uncatalogued article number,
            # inherit technical layout/offsets without stamping the other model's identity.
            for k, v in spec.items():
                if v is not None:
                    if is_sw_fallback_spec and k in _IDENTITY_KEYS:
                        continue
                    matched_profile[k] = copy.deepcopy(v)
            if is_sw_fallback_spec:
                matched_profile["article_number"] = art_clean
                matched_profile["_software_fallback_spec"] = True

        # 2b. Optional dev-only Jura extended catalog fallback (below hand-verified docs/models/*.json)
        has_exact_verified_spec = bool(spec and not is_sw_fallback_spec)
        leg = lookup_legacy_catalog_entry(raw_model_or_ef, article_number=art_clean or None)
        if leg:
            if not has_exact_verified_spec:
                if leg.get("_legacy_article_match"):
                    for k in ("model_family", "appliance_type", "article_number", "article_numbers", "market_regions", "address_width", "max_words"):
                        if leg.get(k) is not None:
                            matched_profile[k] = copy.deepcopy(leg[k])
                    matched_profile.pop("_software_fallback_spec", None)
                    matched_profile.pop("_software_fallback_profile", None)
                    matched_profile["_legacy_catalog_match"] = True
                if (
                    (not had_base_profile or _is_generic_placeholder_products(matched_profile.get("products")))
                    and not matched_profile.get("verified_offsets")
                    and leg.get("verified_offsets")
                ):
                    matched_profile["verified_offsets"] = copy.deepcopy(leg["verified_offsets"])
                    if leg.get("products"):
                        matched_profile["products"] = copy.deepcopy(leg["products"])
                    if leg.get("maintenance_counters"):
                        matched_profile["maintenance_counters"] = copy.deepcopy(leg["maintenance_counters"])
                if not matched_profile.get("custom_registers") and leg.get("custom_registers"):
                    matched_profile["custom_registers"] = copy.deepcopy(leg["custom_registers"])
            # Always enrich with dynamic error_history / telemetry_registers / settings_registers when not already defined
            if not matched_profile.get("error_history") and leg.get("error_history"):
                matched_profile["error_history"] = copy.deepcopy(leg["error_history"])
            if not matched_profile.get("telemetry_registers") and leg.get("telemetry_registers"):
                matched_profile["telemetry_registers"] = copy.deepcopy(leg["telemetry_registers"])
            if not matched_profile.get("settings_registers") and leg.get("settings_registers"):
                matched_profile["settings_registers"] = copy.deepcopy(leg["settings_registers"])
            if not matched_profile.get("address_width") and leg.get("address_width") in (2, 4):
                matched_profile["address_width"] = int(leg["address_width"])

        # Guard base profiles_data.json identity when an explicit hardware article differs
        if art_clean and not has_exact_verified_spec and not matched_profile.get("_legacy_catalog_match"):
            base_art = _clean_article_number(matched_profile.get("article_number"))
            if base_art and base_art != art_clean:
                matched_profile["article_number"] = art_clean
                matched_profile["_software_fallback_profile"] = True

        if len(_PROFILE_LOOKUP_CACHE) >= 512:
            _PROFILE_LOOKUP_CACHE.pop(next(iter(_PROFILE_LOOKUP_CACHE)), None)
        _PROFILE_LOOKUP_CACHE[cache_key] = matched_profile
        return _shallow_copy_record(matched_profile)

def get_product_name(profile: dict, code: int) -> str:
    """Find human-readable product name for a numeric product code."""
    if code == 0:
        return "Grand Total (All Products)"
    for prod in profile.get("products", []):
        if prod.get("code") == code:
            return prod.get("name", f"Product #{code}")
    # Common standard fallbacks
    common = {
        1: "Ristretto",
        2: "Espresso",
        3: "Coffee",
        4: "Cappuccino",
        5: "Milk Coffee",
        6: "Espresso Macchiato",
        7: "Latte Macchiato",
        8: "Milk Foam",
        10: "Milk Portion",
        13: "Hot Water",
        17: "2 Ristretti",
        18: "2 Espressi",
        19: "2 Coffees",
        45: "Green Tea / Special Water",
        46: "Flat White",
        47: "Cortado",
        48: "Caffè Barista",
        49: "Lungo Barista",
        50: "Pot of Coffee",
        70: "Cold Brew Espresso",
        71: "Cold Brew Coffee",
        72: "Cold Brew Cappuccino",
        73: "Cold Brew Latte Macchiato",
        74: "Cold Brew Flat White"
    }
    return common.get(code, f"Product Code {code}")

def get_active_alerts(profile: dict, status_bytes: bytes) -> list:
    """
    Parse an alert bitfield (from @TF:<hex>) against the profile's alert table.
    Bit i = byte (i >> 3), with MSB first (bit 7 >> (i & 7)).
    """
    active = []
    alert_map = {a["bit"]: a for a in profile.get("alerts", [])}

    for bit_idx in range(len(status_bytes) * 8):
        byte_idx = bit_idx >> 3
        bit_in_byte = 7 - (bit_idx & 7)
        if (status_bytes[byte_idx] >> bit_in_byte) & 1:
            if bit_idx in alert_map:
                active.append(alert_map[bit_idx])
            else:
                active.append({
                    "bit": bit_idx,
                    "blocking": False,
                    "name": f"Unknown Alert (bit {bit_idx})"
                })
    return active

def list_supported_models() -> list:
    """Return sorted list of (EF_code, Model_family)."""
    profiles = load_profiles()
    items = []
    for ef, data in profiles.items():
        fam = data.get("model_family", "")
        label = f"{fam} ({ef})" if fam else ef
        items.append((ef, label))
    items.sort(key=lambda x: x[1])
    return items


# ============================================================================
# Local Per-Machine EEPROM Offset Overrides (AI / J.O.E. Calibrated)
# ============================================================================

def _normalize_override_key(raw: Optional[str]) -> str:
    txt = str(raw or "").strip().upper()
    if not txt:
        return ""
    m = re.search(r'(EF\w+)', txt)
    if m:
        return m.group(1)
    return re.sub(r'\s+', '_', txt)


def _read_eeprom_overrides_locked() -> Dict[str, Any]:
    global _OVERRIDES_CACHE, _OVERRIDES_CACHE_MTIME, _OVERRIDES_CACHE_PATH
    path = EEPROM_OVERRIDES_FILE
    if not os.path.exists(path):
        _OVERRIDES_CACHE = {}
        _OVERRIDES_CACHE_MTIME = -1.0
        _OVERRIDES_CACHE_PATH = path
        return {}
    try:
        st = os.stat(path)
        if _OVERRIDES_CACHE is not None and _OVERRIDES_CACHE_PATH == path and st.st_mtime == _OVERRIDES_CACHE_MTIME:
            return _OVERRIDES_CACHE
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        parsed = data if isinstance(data, dict) else {}
        _OVERRIDES_CACHE = parsed
        _OVERRIDES_CACHE_MTIME = st.st_mtime
        _OVERRIDES_CACHE_PATH = path
        return parsed
    except Exception:
        return {}


def _write_eeprom_overrides_locked(data: Dict[str, Any]) -> None:
    global _OVERRIDES_CACHE, _OVERRIDES_CACHE_MTIME, _OVERRIDES_CACHE_PATH
    parent = os.path.dirname(os.path.abspath(EEPROM_OVERRIDES_FILE))
    if parent:
        os.makedirs(parent, exist_ok=True)
        if os.name != "nt":
            try:
                os.chmod(parent, 0o700)
            except OSError:
                pass
    with tempfile.NamedTemporaryFile(
        "w",
        dir=parent or ".",
        prefix=".eeprom_overrides_",
        suffix=".tmp",
        delete=False,
        encoding="utf-8",
    ) as tf:
        json.dump(data, tf, indent=2, ensure_ascii=False)
        tmp_path = tf.name
    try:
        if os.name != "nt":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
        os.replace(tmp_path, EEPROM_OVERRIDES_FILE)
        _OVERRIDES_CACHE = copy.deepcopy(data)
        _OVERRIDES_CACHE_PATH = EEPROM_OVERRIDES_FILE
        try:
            _OVERRIDES_CACHE_MTIME = os.stat(EEPROM_OVERRIDES_FILE).st_mtime
        except OSError:
            _OVERRIDES_CACHE_MTIME = -1.0
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def list_eeprom_offset_overrides() -> Dict[str, Any]:
    """Return all saved local EEPROM offset overrides keyed by normalized identifier."""
    with _OVERRIDES_LOCK:
        return copy.deepcopy(_read_eeprom_overrides_locked())


def save_eeprom_offset_override(
    override_payload: Dict[str, Any],
    model_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Persist a local AI/J.O.E.-calibrated EEPROM offset map so stats_collector reads
    this machine accurately immediately on this device.
    """
    if not isinstance(override_payload, dict):
        raise ValueError("override_payload must be a dictionary")

    ef_raw = str(override_payload.get("ef_code") or "").strip()
    art_raw = _clean_article_number(override_payload.get("article_number"))
    mod_raw = str(override_payload.get("model_name") or "").strip()
    has_offsets = bool(
        override_payload.get("products")
        or override_payload.get("maintenance")
        or override_payload.get("maintenance_pct")
    )
    explicit_key = _normalize_override_key(model_key) if model_key else ""
    ef_norm = _normalize_override_key(ef_raw)
    if explicit_key:
        key = explicit_key
    elif art_raw:
        if ef_norm and has_offsets and len(list_model_candidates_for_ef(ef_raw)) > 1:
            # Shared-EF chip with multiple known specs (e.g. EF532M E6/E60/WE6): keep EF:article key
            key = f"{ef_norm}:{art_raw.upper()}"
        else:
            # Tie offsets directly to the hardware model/article number so sibling models on the same EF never collide
            key = art_raw.upper()
    else:
        key = (
            ef_norm
            or _normalize_override_key(mod_raw)
            or "CUSTOM_MACHINE"
        )

    entry = dict(override_payload)
    entry["override_key"] = key
    entry["updated_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")

    with _OVERRIDES_LOCK:
        all_ov = _read_eeprom_overrides_locked()
        all_ov[key] = entry
        _write_eeprom_overrides_locked(all_ov)

    return entry


def get_eeprom_offset_override(
    raw_model_or_ef: Optional[str] = None,
    article_number: Optional[str] = None,
    model_name: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """
    Find the best matching local EEPROM offset override.
    Resolution order:
      1. Exact hardware article number (key or stored article_number) — prevents shared-EF collisions.
      2. Exact EF code / normalized EF token (only if stored article_number does not contradict article_number).
      3. Exact model name (only if stored article_number does not contradict article_number).
    """
    with _OVERRIDES_LOCK:
        all_ov = _read_eeprom_overrides_locked()
    if not all_ov:
        return None

    art_clean = _clean_article_number(article_number).upper()

    def _article_compatible(entry: Dict[str, Any]) -> bool:
        if not art_clean:
            return True
        stored_art = _clean_article_number(entry.get("article_number")).upper()
        has_offsets = bool(entry.get("products") or entry.get("maintenance") or entry.get("maintenance_pct"))
        if stored_art:
            if stored_art == art_clean:
                return True
            # Allow identity-only overrides (no product/maintenance offsets) to correct an inaccurate article number,
            # while blocking offset maps for one article (e.g. 15417 WE6) from hijacking another (e.g. 15058 E6).
            return not has_offsets
        # Un-articled legacy bare-EF offset map on a shared multi-model EF must not silently hijack an articled machine
        if has_offsets and raw_model_or_ef and len(list_model_candidates_for_ef(str(raw_model_or_ef))) > 1:
            return False
        return True

    # 1. Article-first lookup (authoritative for shared-EF models like EF532M E6/E60/WE6)
    if art_clean:
        ef_norm_q = _normalize_override_key(raw_model_or_ef) if raw_model_or_ef else ""
        if ef_norm_q:
            scoped_k = f"{ef_norm_q}:{art_clean}"
            if scoped_k in all_ov and isinstance(all_ov[scoped_k], dict):
                return dict(all_ov[scoped_k])
        if art_clean in all_ov and isinstance(all_ov[art_clean], dict):
            return dict(all_ov[art_clean])
        for entry in all_ov.values():
            if not isinstance(entry, dict):
                continue
            stored_art = _clean_article_number(entry.get("article_number")).upper()
            if stored_art and stored_art == art_clean:
                return dict(entry)

    # 2. EF code lookup (exact key, normalized EF token, or stored metadata — respecting article compatibility)
    ef_candidates: List[str] = []
    if raw_model_or_ef:
        up = str(raw_model_or_ef).strip().upper()
        if up:
            ef_candidates.append(up)
            norm = _normalize_override_key(up)
            if norm and norm not in ef_candidates:
                ef_candidates.append(norm)

    for cand in ef_candidates:
        entry = all_ov.get(cand)
        if isinstance(entry, dict) and _article_compatible(entry):
            return dict(entry)

    for entry in all_ov.values():
        if not isinstance(entry, dict) or not _article_compatible(entry):
            continue
        stored_ef_raw = str(entry.get("ef_code") or "").strip().upper()
        stored_ef_norm = _normalize_override_key(stored_ef_raw)
        for cand in ef_candidates:
            if stored_ef_raw and cand == stored_ef_raw:
                return dict(entry)
            if stored_ef_norm and cand == stored_ef_norm:
                return dict(entry)

    # 3. Model name lookup (exact normalized model name — respecting article compatibility)
    if model_name:
        mod_up = str(model_name).strip().upper()
        mod_norm = _normalize_override_key(mod_up)
        for cand in (mod_up, mod_norm):
            if cand and isinstance(all_ov.get(cand), dict) and _article_compatible(all_ov[cand]):
                return dict(all_ov[cand])
        for entry in all_ov.values():
            if not isinstance(entry, dict) or not _article_compatible(entry):
                continue
            stored_mod = _normalize_override_key(entry.get("model_name"))
            if stored_mod and mod_norm and stored_mod == mod_norm:
                return dict(entry)

    return None


def delete_eeprom_offset_override(model_key: str) -> bool:
    """Remove a saved local EEPROM offset override by key."""
    norm = _normalize_override_key(model_key)
    raw = str(model_key or "").strip().upper()
    with _OVERRIDES_LOCK:
        all_ov = _read_eeprom_overrides_locked()
        removed = False
        for k in (raw, norm):
            if k and k in all_ov:
                del all_ov[k]
                removed = True
        if removed:
            _write_eeprom_overrides_locked(all_ov)
        return removed


def _read_sensor_overrides_locked() -> Dict[str, Any]:
    global _SENSOR_OV_CACHE, _SENSOR_OV_CACHE_MTIME, _SENSOR_OV_CACHE_PATH
    path = SENSOR_OVERRIDES_FILE
    if not os.path.exists(path):
        _SENSOR_OV_CACHE = {}
        _SENSOR_OV_CACHE_MTIME = -1.0
        _SENSOR_OV_CACHE_PATH = path
        return {}
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = -1.0
    if _SENSOR_OV_CACHE is not None and _SENSOR_OV_CACHE_PATH == path and _SENSOR_OV_CACHE_MTIME == mtime:
        return copy.deepcopy(_SENSOR_OV_CACHE)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    _SENSOR_OV_CACHE = copy.deepcopy(data)
    _SENSOR_OV_CACHE_MTIME = mtime
    _SENSOR_OV_CACHE_PATH = path
    return data


def _write_sensor_overrides_locked(data: Dict[str, Any]) -> None:
    global _SENSOR_OV_CACHE, _SENSOR_OV_CACHE_MTIME, _SENSOR_OV_CACHE_PATH
    path = SENSOR_OVERRIDES_FILE
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".sensor_ov_", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = -1.0
    _SENSOR_OV_CACHE = copy.deepcopy(data)
    _SENSOR_OV_CACHE_MTIME = mtime
    _SENSOR_OV_CACHE_PATH = path


def save_sensor_map_override(
    ef_code: str,
    component_id: str,
    entry: Dict[str, Any],
    article_number: Optional[str] = None,
    model_name: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Persist a verified (or not_tracked) sensor_map entry into ~/.config/spectra/sensor_overrides.json.
    """
    ef_norm = _normalize_override_key(ef_code)
    art_clean = _clean_article_number(article_number).upper()
    if ef_norm and art_clean and len(list_model_candidates_for_ef(ef_code)) > 1:
        key = f"{ef_norm}:{art_clean}"
    else:
        key = art_clean or ef_norm or _normalize_override_key(model_name) or "CUSTOM_MACHINE"

    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _OVERRIDES_LOCK:
        all_ov = _read_sensor_overrides_locked()
        bucket = all_ov.get(key)
        if not isinstance(bucket, dict):
            bucket = {
                "ef_code": str(ef_code or "").strip(),
                "article_number": art_clean,
                "model_name": str(model_name or "").strip(),
                "sensor_map": {},
            }
        smap = bucket.get("sensor_map")
        if not isinstance(smap, dict):
            smap = {}
        smap[component_id] = dict(entry)
        bucket["sensor_map"] = smap
        bucket["updated_at"] = now_iso
        if ef_code:
            bucket["ef_code"] = str(ef_code).strip()
        if art_clean:
            bucket["article_number"] = art_clean
        if model_name:
            bucket["model_name"] = str(model_name).strip()
        all_ov[key] = bucket
        _write_sensor_overrides_locked(all_ov)
        return copy.deepcopy(bucket)


def get_sensor_map_override(
    ef_code: Optional[str] = None,
    article_number: Optional[str] = None,
    model_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Return local sensor_map overrides for the given machine identity (or {})."""
    with _OVERRIDES_LOCK:
        all_ov = _read_sensor_overrides_locked()
    if not all_ov:
        return {}

    art_clean = _clean_article_number(article_number).upper()
    ef_norm = _normalize_override_key(ef_code) if ef_code else ""
    mod_norm = _normalize_override_key(model_name) if model_name else ""

    candidates: List[str] = []
    if ef_norm and art_clean:
        candidates.append(f"{ef_norm}:{art_clean}")
    if art_clean:
        candidates.append(art_clean)
    if ef_norm:
        candidates.append(ef_norm)
    if mod_norm:
        candidates.append(mod_norm)

    for cand in candidates:
        bucket = all_ov.get(cand)
        if isinstance(bucket, dict) and isinstance(bucket.get("sensor_map"), dict):
            return {
                k: (dict(v) if isinstance(v, dict) else v)
                for k, v in bucket["sensor_map"].items()
            }
    return {}


def get_effective_sensor_map(
    ef_code: Optional[str] = None,
    article_number: Optional[str] = None,
    model_name: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Merge declarative sensor_map across all 3 layers:
      Layer 3 (base):   bundled docs/models/<EF>_*.json
      Layer 2 (middle): Ed25519-verified OTA synced Offset DB (synced_offsets_db.json)
      Layer 1 (top):    local technician ~/.config/spectra/sensor_overrides.json
    """
    merged: Dict[str, Any] = {}
    spec = get_model_spec(ef_code or "", article_number=article_number)
    if isinstance(spec, dict) and isinstance(spec.get("sensor_map"), dict):
        merged.update({
            k: (dict(v) if isinstance(v, dict) else v)
            for k, v in spec["sensor_map"].items()
        })
    try:
        import offset_db_sync
        synced = offset_db_sync.get_synced_machine_spec(
            ef_code=ef_code or "",
            article_number=article_number,
        )
        if isinstance(synced, dict) and isinstance(synced.get("sensor_map"), dict):
            merged.update({
                k: (dict(v) if isinstance(v, dict) else v)
                for k, v in synced["sensor_map"].items()
            })
    except Exception:
        pass
    local_ov = get_sensor_map_override(ef_code=ef_code, article_number=article_number, model_name=model_name)
    if local_ov:
        merged.update(local_ov)
    return merged
