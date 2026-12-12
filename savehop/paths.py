"""Locate emulator save folders on Windows and on Linux (Steam Deck with EmuDeck, native or Flatpak)."""

from __future__ import annotations

import configparser
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

IS_WINDOWS = os.name == "nt"

PCSX2_MEMCARDS = "pcsx2/memcards"
PCSX2_SSTATES = "pcsx2/sstates"
RPCS3_SAVEDATA = "rpcs3/savedata"
PCSX2_FOLDERCARDS = "pcsx2/foldercards"  # saves inside folder memory cards; same folder as memcards
ALL_CATEGORIES = (PCSX2_MEMCARDS, PCSX2_FOLDERCARDS, PCSX2_SSTATES, RPCS3_SAVEDATA)

RPCS3_USER = "00000001"


@dataclass
class Detection:
    """Save folder for each category, and where that information came from."""

    roots: dict[str, Path] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def set(self, category: str, root: Path, source: str) -> None:
        self.roots[category] = root
        self.sources[category] = source


def app_data_dir() -> Path:
    """Folder for savehop's own data: machine id, sync history, backups, config."""
    override = os.environ.get("SAVEHOP_HOME")
    if override:
        return Path(override)
    if IS_WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return _migrate_legacy(base / "savesync", base / "savehop")


def _migrate_legacy(legacy: Path, current: Path) -> Path:
    """The app was called savesync before; move its data (history, backups) to the new folder."""
    if current.exists() or not legacy.is_dir():
        return current
    try:
        legacy.rename(current)
        return current
    except OSError:
        return legacy


def expand_path(raw: str, base: Path | None = None) -> Path:
    text = raw.strip().strip('"').strip("'")
    text = os.path.expandvars(os.path.expanduser(text))
    path = Path(text)
    if not path.is_absolute() and base is not None:
        path = base / path
    return path


# ---------------------------------------------------------------- parsers


def read_ini_folders(ini_path: Path) -> dict[str, str]:
    """Return the [Folders] section of a PCSX2.ini (keys lowercased)."""
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        parser.read(ini_path, encoding="utf-8-sig")
    except (configparser.Error, UnicodeDecodeError, OSError):
        return {}
    if not parser.has_section("Folders"):
        return {}
    return dict(parser.items("Folders"))


def read_vfs(vfs_path: Path) -> dict[str, str]:
    """Parse the top-level `key: value` lines of RPCS3's vfs.yml."""
    entries: dict[str, str] = {}
    try:
        text = vfs_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return entries
    for line in text.splitlines():
        if not line or line[0].isspace() or line.startswith("#"):
            continue
        key, sep, value = line.partition(": ")
        if not sep:
            if line.endswith(":"):
                key, value = line[:-1], ""
            else:
                continue
        entries[key.strip().strip('"')] = value.strip().strip('"').strip("'")
    return entries


def read_shell_settings(path: Path) -> dict[str, str]:
    """Parse `name=value` assignments from an EmuDeck settings.sh, resolving $var references."""
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return values
    for line in text.splitlines():
        match = re.match(r"^\s*(?:export\s+)?([A-Za-z_]\w*)=(.*)$", line)
        if not match:
            continue
        name, value = match.group(1), match.group(2).strip()
        if "#" in value and not value.startswith(("'", '"')):
            value = value.split("#", 1)[0].strip()
        value = value.strip('"').strip("'")
        value = re.sub(
            r"\$\{(\w+)\}|\$(\w+)",
            lambda m: values.get(m.group(1) or m.group(2), m.group(0)),
            value,
        )
        values[name] = value
    return values


# ---------------------------------------------------------------- candidates


def _windows_documents() -> Path:
    try:
        import ctypes

        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    return Path.home() / "Documents"


def _windows_program_dirs(name: str) -> list[Path]:
    dirs = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / name]
    if os.environ.get("LOCALAPPDATA"):
        dirs.append(Path(os.environ["LOCALAPPDATA"]) / "Programs" / name)
    dirs.append(Path.home() / name)
    return dirs


def pcsx2_data_dirs(windows: bool, home: Path) -> list[Path]:
    if windows:
        portable = [
            d
            for d in _windows_program_dirs("PCSX2")
            if (d / "portable.ini").exists() or (d / "portable.txt").exists()
        ]
        return portable + [_windows_documents() / "PCSX2"]
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return [config / "PCSX2", home / ".var" / "app" / "net.pcsx2.PCSX2" / "config" / "PCSX2"]


def rpcs3_dirs(windows: bool, home: Path) -> list[Path]:
    if windows:
        return _windows_program_dirs("RPCS3")
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return [config / "rpcs3", home / ".var" / "app" / "net.rpcs3.RPCS3" / "config" / "rpcs3"]


def emudeck_settings(home: Path) -> tuple[Path, dict[str, str]] | None:
    for path in (home / ".config" / "EmuDeck" / "settings.sh", home / "emudeck" / "settings.sh"):
        if path.is_file():
            return path, read_shell_settings(path)
    return None


# ---------------------------------------------------------------- detection


def rpcs3_dev_hdd0(rpcs3_dir: Path) -> tuple[Path, str]:
    """Resolve dev_hdd0 for an RPCS3 folder, honouring vfs.yml."""
    entries: dict[str, str] = {}
    source = "RPCS3 default layout"
    for vfs in (rpcs3_dir / "config" / "vfs.yml", rpcs3_dir / "vfs.yml"):
        if vfs.is_file():
            entries = read_vfs(vfs)
            source = str(vfs)
            break
    emulator_dir = entries.get("$(EmulatorDir)") or str(rpcs3_dir)
    if not emulator_dir.endswith(("/", "\\")):
        emulator_dir += "/"
    raw = entries.get("/dev_hdd0/") or "$(EmulatorDir)dev_hdd0/"
    return expand_path(raw.replace("$(EmulatorDir)", emulator_dir), rpcs3_dir), source


def _is_rpcs3_dir(path: Path) -> bool:
    markers = ("config.yml", "config/config.yml", "vfs.yml", "config/vfs.yml", "dev_hdd0")
    return path.is_dir() and any((path / m).exists() for m in markers)


def detect(home: Path | None = None, windows: bool | None = None, config_path: Path | None = None) -> Detection:
    home = home or Path.home()
    windows = IS_WINDOWS if windows is None else windows
    det = Detection()
    emudeck = None if windows else emudeck_settings(home)

    # PCSX2: the ini is the source of truth; EmuDeck rewrites its [Folders] section.
    for data_dir in pcsx2_data_dirs(windows, home):
        ini = data_dir / "inis" / "PCSX2.ini"
        if ini.is_file():
            folders = read_ini_folders(ini)
            det.set(PCSX2_MEMCARDS, expand_path(folders.get("memorycards", "memcards"), data_dir), str(ini))
            det.set(PCSX2_SSTATES, expand_path(folders.get("savestates", "sstates"), data_dir), str(ini))
            break
    else:
        if emudeck and emudeck[1].get("savesPath"):
            saves = expand_path(emudeck[1]["savesPath"])
            det.set(PCSX2_MEMCARDS, saves / "pcsx2" / "saves", str(emudeck[0]))
            det.set(PCSX2_SSTATES, saves / "pcsx2" / "states", str(emudeck[0]))
        else:
            for data_dir in pcsx2_data_dirs(windows, home):
                if (data_dir / "memcards").is_dir():
                    det.set(PCSX2_MEMCARDS, data_dir / "memcards", f"{data_dir} (no PCSX2.ini)")
                    det.set(PCSX2_SSTATES, data_dir / "sstates", f"{data_dir} (no PCSX2.ini)")
                    break

    # RPCS3: savedata lives under dev_hdd0, which vfs.yml may move (EmuDeck does).
    for rpcs3_dir in rpcs3_dirs(windows, home):
        if _is_rpcs3_dir(rpcs3_dir):
            dev_hdd0, source = rpcs3_dev_hdd0(rpcs3_dir)
            det.set(RPCS3_SAVEDATA, dev_hdd0 / "home" / RPCS3_USER / "savedata", source)
            break
    else:
        if emudeck and emudeck[1].get("storagePath"):
            storage = expand_path(emudeck[1]["storagePath"])
            det.set(
                RPCS3_SAVEDATA,
                storage / "rpcs3" / "dev_hdd0" / "home" / RPCS3_USER / "savedata",
                str(emudeck[0]),
            )

    config_path = config_path or app_data_dir() / "config.json"
    apply_overrides(det, config_path)
    det.roots.pop(PCSX2_FOLDERCARDS, None)
    if PCSX2_MEMCARDS in det.roots:
        det.set(PCSX2_FOLDERCARDS, det.roots[PCSX2_MEMCARDS], det.sources[PCSX2_MEMCARDS])
    if PCSX2_MEMCARDS not in det.roots:
        det.notes.append("PCSX2 not found. Run PCSX2 once, or choose the memory card folder by hand.")
    if RPCS3_SAVEDATA not in det.roots:
        det.notes.append("RPCS3 not found. Choose its savedata folder by hand if you need it.")
    return det


def apply_overrides(det: Detection, config_path: Path) -> None:
    """config.json: {"paths": {"pcsx2/memcards": "...", "pcsx2/sstates": "...", "rpcs3/savedata": "..."}}"""
    if not config_path.is_file():
        return
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        det.notes.append(f"Ignoring {config_path}: {exc}")
        return
    for category, raw in (config.get("paths") or {}).items():
        if category not in ALL_CATEGORIES:
            det.notes.append(f"Unknown category in {config_path}: {category}")
        elif raw:
            det.set(category, expand_path(str(raw)), f"{config_path} (override)")
