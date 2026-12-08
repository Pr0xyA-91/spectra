#!/usr/bin/env python3
"""
GIGA 6 register export: dump + names -> CSV (opens in Excel).

Combines a memory dump made with giga6_full_dump.py with the register names
from SPECTRA's GIGA 6 model file. Does not talk to the machine.

Run from the SPECTRA install folder:
    ./python.exe giga6_register_export.py beans_ok
        -> reads giga6_dump_beans_ok.txt, writes giga6_registers_beans_ok.csv

Machine number, serial and production date (0x0030-0x0032) stay hidden.
"""
import csv
import json
import os
import sys

SPEC = os.path.join("docs", "models", "EF566M_GIGA6.json")
IDENTITY = {0x0030: "Machine number (hidden)", 0x0031: "Serial batch (hidden)",
            0x0032: "Production date (hidden)"}


def main(label):
    dump_file = f"giga6_dump_{label}.txt"
    words = {}
    with open(dump_file, encoding="utf-8") as f:
        for line in f:
            addr, _, rest = line.partition(":")
            for i, w in enumerate(rest.split()):
                words[int(addr, 16) + i] = w

    regs = {}
    if os.path.exists(SPEC):
        with open(SPEC, encoding="utf-8") as f:
            regs = json.load(f).get("custom_registers", {})
    else:
        print(f"Note: {SPEC} not found, exporting without names.")

    out = f"giga6_registers_{label}.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")  # ';' so Excel with Dutch/Belgian settings splits columns
        w.writerow(["Address", "Hex", "Decimal", "Name", "Status", "Category", "Unit", "Description"])
        for addr in sorted(words):
            hx = words[addr]
            dec = "" if hx == "----" else int(hx, 16)
            r = regs.get(f"{addr:04X}", {})
            name = r.get("name", IDENTITY.get(addr, ""))
            status = r.get("status", "known" if addr in IDENTITY else "")
            if name.startswith("Unmapped_0x"):
                name, status = "", "unknown"
            if not status:
                status = "blank" if dec == 0 else "unknown"
            category = r.get("category", "")
            if status in ("unknown", "blank"):
                category = status
            w.writerow([f"0x{addr:04X}", hx, dec, name, status, category, r.get("unit", ""),
                        r.get("description", "")])
    print(f"Saved {len(words)} registers to {out}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
    else:
        main(sys.argv[1])
