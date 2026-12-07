"""Detect running emulators: syncing while an emulator has its saves open can corrupt them."""

from __future__ import annotations

import csv
import io
import os
import subprocess
from pathlib import Path

HINTS = {"pcsx2": "pcsx2", "rpcs3": "rpcs3"}


def _process_names() -> list[str]:
    names: list[str] = []
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, errors="replace", timeout=15
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return names
        names = [row[0].lower() for row in csv.reader(io.StringIO(out)) if row]
        return names
    proc = Path("/proc")
    if not proc.is_dir():
        return names
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            names.append((entry / "comm").read_text(errors="replace").strip().lower())
            argv0 = (entry / "cmdline").read_bytes().split(b"\0", 1)[0].decode(errors="replace")
            names.append(os.path.basename(argv0).lower())
        except OSError:
            continue
    return names


def running_emulators() -> list[str]:
    names = _process_names()
    return sorted(emu for emu, hint in HINTS.items() if any(hint in n for n in names))
