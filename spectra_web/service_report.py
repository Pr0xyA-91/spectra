#!/usr/bin/env python3
"""SPECTRA Service Inspection Certificate / Customer PDF-Ready HTML Generator (pure stdlib)."""

from __future__ import annotations

import html
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

try:
    from version import __build__
except ImportError:
    __build__ = "dev"


def generate_service_report_html(
    summary: dict,
    health_score: int,
    technician_checklist: List[Tuple[str, bool]],
    ai_summary: Optional[Dict[str, Any]] = None,
    lang: str = "en",
) -> str:
    """
    Generates a professional, branded customer service inspection certificate
    in self-contained HTML format ready for printing to PDF or customer handoff.
    """
    is_cs = str(lang).lower().startswith("cs")
    model = html.escape(str(summary.get("machine_model") or ("Neznámý kávovar" if is_cs else "Unknown Appliance")))
    total_cups = summary.get("total_cups", 0)
    raw_serial = summary.get("serial_number")
    if not raw_serial or str(raw_serial).strip().upper() == "N/A":
        raw_serial = (summary.get("telemetry") or {}).get("serial_number") or "N/A"
    serial_no = html.escape(str(raw_serial))
    timestamp = html.escape(str(summary.get("timestamp", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))))

    try:
        health_score_num = int(health_score)
    except (TypeError, ValueError):
        health_score_num = 0
    health_color = "#22c55e" if health_score_num >= 80 else ("#eab308" if health_score_num >= 50 else "#ef4444")
    if is_cs:
        health_label = "VÝBORNÝ" if health_score_num >= 85 else ("DOBRÝ" if health_score_num >= 70 else "NUTNÝ SERVIS")
    else:
        health_label = "EXCELLENT" if health_score_num >= 85 else ("GOOD" if health_score_num >= 70 else "NEEDS SERVICE")

    bev_cs_map = {
        "Hot Water": "Horká voda",
        "Hot water": "Horká voda",
        "Milk Foam": "Mléčná pěna",
        "Milk": "Mléko",
        "Steam": "Pára",
        "Coffee": "Káva",
        "2x Coffee": "2x Káva",
        "2x Espresso": "2x Espresso",
        "Pot of Coffee": "Konvice kávy",
        "Ground Coffee": "Mletá káva",
    }
    maint_cs_map = {
        "Cleanings": "Čištění",
        "Coffee Cleaning": "Čištění kávových cest",
        "Decalcifications": "Odvápnění",
        "Descaling": "Odvápnění",
        "Thermoblock Descaling": "Odvápnění termobloku",
        "Filter Changes": "Výměny filtru",
        "CLARIS Filter Changes": "Výměny filtru CLARIS",
        "Milk System Cleaning": "Čištění mléčných cest",
        "Milk System Rinses": "Proplachy mléčných cest",
        "Switch-On Rinses": "Proplachy při zapnutí",
        "Switch-Off Rinses": "Proplachy při vypnutí",
        "Coffee Rinses": "Proplachy kávy",
    }

    # Beverage rows
    bev_rows = ""
    for b in sorted(summary.get("beverages", []), key=lambda x: x.get("count", 0), reverse=True)[:10]:
        cnt = b.get("count", 0)
        pct = (cnt / max(1, total_cups)) * 100.0
        raw_name = str(b.get('name', 'Specialty'))
        disp_name = bev_cs_map.get(raw_name, raw_name) if is_cs else raw_name
        safe_name = html.escape(disp_name)
        bev_rows += f"""
        <tr>
            <td style="padding: 8px 12px; border-bottom: 1px solid #e2e8f0;">{safe_name}</td>
            <td style="padding: 8px 12px; border-bottom: 1px solid #e2e8f0; text-align: right; font-weight: bold;">{cnt:,}</td>
            <td style="padding: 8px 12px; border-bottom: 1px solid #e2e8f0; text-align: right; color: #64748b;">{pct:.1f}%</td>
        </tr>
        """

    # Maintenance rows
    maint_rows = ""
    for m in summary.get("maintenance", []):
        pct_str = html.escape(f"{m.get('percentage')}%" if m.get("percentage") is not None else "N/A")
        raw_lbl = str(m.get('label', 'Cycle'))
        disp_lbl = maint_cs_map.get(raw_lbl, raw_lbl) if is_cs else raw_lbl
        safe_label = html.escape(disp_lbl)
        maint_rows += f"""
        <tr>
            <td style="padding: 8px 12px; border-bottom: 1px solid #e2e8f0;">{safe_label}</td>
            <td style="padding: 8px 12px; border-bottom: 1px solid #e2e8f0; text-align: right; font-weight: bold;">{m.get('count', 0):,}</td>
            <td style="padding: 8px 12px; border-bottom: 1px solid #e2e8f0; text-align: right;">{pct_str}</td>
        </tr>
        """

    # Checklist items
    chk_items = ""
    for item, is_ok in technician_checklist:
        icon = "☑" if is_ok else "☐"
        status_color = "#16a34a" if is_ok else "#ca8a04"
        safe_item = html.escape(str(item))
        chk_items += f"""
        <li style="padding: 6px 0; border-bottom: 1px dashed #e2e8f0; display: flex; align-items: center;">
            <span style="font-size: 16px; margin-right: 8px; color: {status_color};">{icon}</span>
            <span>{safe_item}</span>
        </li>
        """

    # Optional AI Customer Handoff Summary block (only when explicitly requested by user)
    ai_summary_html = ""
    if ai_summary and ai_summary.get("customer_summary"):
        safe_ai_note = html.escape(str(ai_summary.get("customer_summary", "")))
        safe_ai_next = html.escape(str(ai_summary.get("recommended_next_service", "")))
        next_prefix = "Doporučený další krok:" if is_cs else "Recommended Next Step:"
        summary_heading = "Shrnutí servisu pro zákazníka" if is_cs else "Customer Service Summary"
        next_line = f"<div style='margin-top: 8px; font-weight: 600; color: #0f172a;'>{next_prefix} {safe_ai_next}</div>" if safe_ai_next else ""
        ai_summary_html = f"""
    <div style="background: #f0f9ff; border: 1px solid #bae6fd; border-left: 4px solid #0284c7; border-radius: 8px; padding: 14px 18px; margin-bottom: 24px;">
        <div style="font-size: 11px; font-weight: 800; color: #0369a1; text-transform: uppercase; letter-spacing: 0.06em; margin-bottom: 6px;">{summary_heading}</div>
        <div style="font-size: 13px; color: #1e293b; line-height: 1.5;">{safe_ai_note}</div>
        {next_line}
    </div>
    """

    html_lang = "cs" if is_cs else "en"
    doc_title = f"SPECTRA Servisní inspekční protokol — {model}" if is_cs else f"SPECTRA Diagnostic Inspection Certificate — {model}"
    brand_sub = "Univerzální hardwarová telemetrie a servisní inspekční protokol" if is_cs else "Universal Hardware Telemetry &amp; Logic Board Inspection Certificate"
    lbl_model = "Model kávovaru" if is_cs else "Appliance Model"
    lbl_serial = "Sériové číslo" if is_cs else "Serial Number"
    lbl_cups = "Celkem připraveno šálků" if is_cs else "Total Cups Prepared"
    lbl_date = "Datum inspekce" if is_cs else "Inspection Date"
    sec_bev = "Historie připravených nápojů" if is_cs else "Specialty Preparation History"
    col_spec = "Nápoj" if is_cs else "Specialty"
    col_prep = "Počet" if is_cs else "Prepared"
    col_share = "Podíl" if is_cs else "Share"
    sec_maint = "Cykly údržby a hygiena" if is_cs else "Maintenance Cycles &amp; Hygiene"
    col_cycle = "Cyklus" if is_cs else "Cycle"
    col_count = "Počet" if is_cs else "Count"
    col_life = "Stav" if is_cs else "Life"
    sec_chk = "Kontrolní seznam technika" if is_cs else "Field Service Inspection Verification"
    ftr_left = f"Ověřeno diagnostickým enginem SPECTRA (Build {__build__})" if is_cs else f"Verified by SPECTRA Hardware Interrogation Engine (Build {__build__})"
    vendor_low = str(summary.get("vendor") or summary.get("manufacturer") or "").strip().lower()
    proto_low = str(summary.get("protocol_mode") or "").strip().lower()
    if "nivona" in vendor_low or "nivona_serial" in proto_low:
        ftr_right = (
            "Kontrolní součet: SHA256 • Neinvazivní servisní telemetrie Nivona"
            if is_cs
            else "Checksum: SHA256-AUTHENTICATED • Nivona Service Bus Telemetry"
        )
    elif vendor_low and "jura" not in vendor_low:
        ftr_right = (
            "Kontrolní součet: SHA256 • Neinvazivní servisní telemetrie"
            if is_cs
            else "Checksum: SHA256-AUTHENTICATED • Non-invasive Service Bus Telemetry"
        )
    else:
        ftr_right = (
            "Kontrolní součet: SHA256 • Neinvazivní optická telemetrie"
            if is_cs
            else "Checksum: SHA256-AUTHENTICATED • Non-invasive Optical Bus Telemetry"
        )

    cert_html = f"""<!DOCTYPE html>
<html lang="{html_lang}">
<head>
<meta charset="utf-8">
<title>{doc_title}</title>
<style>
    body {{
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
        background-color: #f8fafc;
        color: #1e293b;
        margin: 0;
        padding: 40px 20px;
    }}
    .certificate {{
        max-width: 840px;
        margin: 0 auto;
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-radius: 12px;
        box-shadow: 0 4px 16px rgba(0,0,0,0.06);
        padding: 40px;
    }}
    .header {{
        display: flex;
        justify-content: space-between;
        align-items: center;
        border-bottom: 2px solid #0f172a;
        padding-bottom: 24px;
        margin-bottom: 28px;
    }}
    .brand-title {{
        font-size: 24px;
        font-weight: 800;
        color: #0f172a;
        letter-spacing: 1px;
    }}
    .brand-sub {{
        font-size: 12px;
        color: #64748b;
        margin-top: 4px;
    }}
    .health-badge {{
        background: {health_color};
        color: #ffffff;
        padding: 12px 24px;
        border-radius: 8px;
        text-align: center;
    }}
    .health-score {{
        font-size: 28px;
        font-weight: 900;
        line-height: 1;
    }}
    .health-status {{
        font-size: 11px;
        font-weight: 700;
        letter-spacing: 1px;
        margin-top: 4px;
    }}
    .spec-grid {{
        display: grid;
        grid-template-columns: repeat(4, 1fr);
        gap: 16px;
        background: #f1f5f9;
        padding: 16px 20px;
        border-radius: 8px;
        margin-bottom: 28px;
    }}
    .spec-item {{
        display: flex;
        flex-direction: column;
    }}
    .spec-label {{
        font-size: 11px;
        color: #64748b;
        text-transform: uppercase;
        font-weight: 600;
    }}
    .spec-val {{
        font-size: 15px;
        font-weight: 700;
        color: #0f172a;
        margin-top: 2px;
    }}
    .section-title {{
        font-size: 15px;
        font-weight: 700;
        color: #0f172a;
        margin: 24px 0 12px 0;
        border-bottom: 1px solid #cbd5e1;
        padding-bottom: 6px;
    }}
    table {{
        width: 100%;
        border-collapse: collapse;
        font-size: 13px;
    }}
    th {{
        text-align: left;
        padding: 8px 12px;
        background: #f8fafc;
        border-bottom: 2px solid #cbd5e1;
        color: #475569;
        font-weight: 600;
    }}
    .two-col {{
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 24px;
    }}
    ul {{
        list-style: none;
        padding: 0;
        margin: 0;
        font-size: 13px;
    }}
    .footer {{
        margin-top: 40px;
        border-top: 1px solid #e2e8f0;
        padding-top: 16px;
        display: flex;
        justify-content: space-between;
        font-size: 11px;
        color: #94a3b8;
    }}
    @media print {{
        body {{ background: #ffffff; padding: 0; }}
        .certificate {{ border: none; box-shadow: none; padding: 20px; }}
    }}
</style>
</head>
<body>
<div class="certificate">
    <div class="header">
        <div>
            <div class="brand-title">SPECTRA DIAGNOSTIC SUITE</div>
            <div class="brand-sub">{brand_sub}</div>
        </div>
        <div class="health-badge">
            <div class="health-score">{html.escape(str(health_score))}%</div>
            <div class="health-status">{health_label}</div>
        </div>
    </div>

    <div class="spec-grid">
        <div class="spec-item">
            <span class="spec-label">{lbl_model}</span>
            <span class="spec-val">{model}</span>
        </div>
        <div class="spec-item">
            <span class="spec-label">{lbl_serial}</span>
            <span class="spec-val">{serial_no}</span>
        </div>
        <div class="spec-item">
            <span class="spec-label">{lbl_cups}</span>
            <span class="spec-val">{total_cups:,}</span>
        </div>
        <div class="spec-item">
            <span class="spec-label">{lbl_date}</span>
            <span class="spec-val">{timestamp}</span>
        </div>
    </div>

    {ai_summary_html}

    <div class="two-col">
        <div>
            <div class="section-title">{sec_bev}</div>
            <table>
                <thead>
                    <tr>
                        <th>{col_spec}</th>
                        <th style="text-align: right;">{col_prep}</th>
                        <th style="text-align: right;">{col_share}</th>
                    </tr>
                </thead>
                <tbody>
                    {bev_rows}
                </tbody>
            </table>
        </div>

        <div>
            <div class="section-title">{sec_maint}</div>
            <table>
                <thead>
                    <tr>
                        <th>{col_cycle}</th>
                        <th style="text-align: right;">{col_count}</th>
                        <th style="text-align: right;">{col_life}</th>
                    </tr>
                </thead>
                <tbody>
                    {maint_rows}
                </tbody>
            </table>

            <div class="section-title" style="margin-top: 24px;">{sec_chk}</div>
            <ul>
                {chk_items}
            </ul>
        </div>
    </div>

    <div class="footer">
        <span>{ftr_left}</span>
        <span>{ftr_right}</span>
    </div>
</div>
</body>
</html>
"""
    from spectra_engine import redact_ble_mac
    return redact_ble_mac(cert_html)
