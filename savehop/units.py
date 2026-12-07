"""Save units: the smallest thing that is synced as a whole.

A unit is one top-level entry of a category folder: a PCSX2 memory card (a .ps2 file or a
folder card), a PCSX2 savestate file, or one RPCS3 savedata directory. Units travel as zip
archives and are identified by a content hash that is the same on disk and inside the zip.
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import struct
import tempfile
import time
import unicodedata
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import BinaryIO, Iterator

from savehop.paths import PCSX2_MEMCARDS, PCSX2_SSTATES, RPCS3_SAVEDATA

CHUNK = 1 << 20
MISSING = "none"


@dataclass(frozen=True)
class CategorySpec:
    key: str
    label: str
    allow_dirs: bool
    allow_files: bool
    suffixes: tuple[str, ...] | None
    optional: bool = False


SPECS: dict[str, CategorySpec] = {
    PCSX2_MEMCARDS: CategorySpec(PCSX2_MEMCARDS, "PCSX2 memory cards", True, True, (".ps2",)),
    PCSX2_SSTATES: CategorySpec(PCSX2_SSTATES, "PCSX2 savestates", False, True, (".p2s",), optional=True),
    RPCS3_SAVEDATA: CategorySpec(RPCS3_SAVEDATA, "RPCS3 saves", True, False, None),
}


@dataclass
class UnitInfo:
    hash: str
    mtime: float
    size: int
    kind: str  # "file" or "dir"
    titles: list[str] = field(default_factory=list)  # game titles read from the save, for display only

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> "UnitInfo":
        titles = data.get("titles") or []
        return cls(
            str(data["hash"]), float(data["mtime"]), int(data["size"]), str(data["kind"]),
            [str(t) for t in titles if isinstance(t, str)][:20],
        )


_FORBIDDEN = set('<>:"/\\|?*')


def is_valid_name(name: str) -> bool:
    """A name that is safe as a single path component on both Windows and Linux."""
    return (
        0 < len(name) <= 200
        and not name.startswith(".")
        and not name.endswith((" ", "."))
        and not any(c in _FORBIDDEN or ord(c) < 32 for c in name)
    )


def name_allowed(spec: CategorySpec, name: str) -> bool:
    if not is_valid_name(name):
        return False
    return spec.suffixes is None or name.lower().endswith(spec.suffixes)


def split_key(key: str) -> tuple[str, str]:
    """'pcsx2/memcards/Mcd001.ps2' -> ('pcsx2/memcards', 'Mcd001.ps2')"""
    parts = key.split("/", 2)
    if len(parts) != 3 or f"{parts[0]}/{parts[1]}" not in SPECS or not parts[2]:
        raise ValueError(f"invalid unit key: {key!r}")
    return f"{parts[0]}/{parts[1]}", parts[2]


# ---------------------------------------------------------------- hashing


def _unit_files(root: Path, name: str) -> list[tuple[str, Path]]:
    path = root / name
    if path.is_file():
        return [(name, path)]
    files = [
        (f"{name}/{p.relative_to(path).as_posix()}", p)
        for p in path.rglob("*")
        if p.is_file()
    ]
    return sorted(files)


def _feed(h: "hashlib._Hash", relpath: str, size: int, stream: BinaryIO) -> None:
    h.update(relpath.encode("utf-8") + b"\0" + struct.pack("<Q", size))
    while chunk := stream.read(CHUNK):
        h.update(chunk)


def hash_unit(root: Path, name: str) -> str:
    h = hashlib.sha256()
    for relpath, path in _unit_files(root, name):
        with open(path, "rb") as stream:
            _feed(h, relpath, path.stat().st_size, stream)
    return h.hexdigest()


def unit_info(root: Path, name: str) -> UnitInfo:
    path = root / name
    files = _unit_files(root, name)
    stats = [p.stat() for _, p in files]
    mtime = max((s.st_mtime for s in stats), default=path.stat().st_mtime)
    return UnitInfo(
        hash=hash_unit(root, name),
        mtime=mtime,
        size=sum(s.st_size for s in stats),
        kind="dir" if path.is_dir() else "file",
        titles=read_titles(path),
    )


def scan_category(root: Path, spec: CategorySpec) -> dict[str, UnitInfo]:
    units: dict[str, UnitInfo] = {}
    if not root.is_dir():
        return units
    for entry in sorted(root.iterdir()):
        if not name_allowed(spec, entry.name):
            continue
        if (entry.is_dir() and spec.allow_dirs) or (entry.is_file() and spec.allow_files):
            units[entry.name] = unit_info(root, entry.name)
    return units


def build_manifest(roots: dict[str, Path], categories: list[str]) -> dict[str, dict[str, UnitInfo]]:
    return {c: scan_category(roots[c], SPECS[c]) for c in categories if c in roots}


# ---------------------------------------------------------------- titles


def sfo_title(path: Path) -> str | None:
    """TITLE from a PS3 PARAM.SFO."""
    try:
        with open(path, "rb") as stream:
            data = stream.read(65536)
    except OSError:
        return None
    if len(data) < 20 or data[:4] != b"\0PSF":
        return None
    key_start, data_start, count = struct.unpack_from("<III", data, 8)
    for i in range(min(count, 512)):
        offset = 20 + i * 16
        if offset + 16 > len(data):
            break
        key_offset, fmt, length, _, data_offset = struct.unpack_from("<HHIII", data, offset)
        key_pos = key_start + key_offset
        key_end = data.find(b"\0", key_pos)
        if key_end < 0 or data[key_pos:key_end] != b"TITLE":
            continue
        raw = data[data_start + data_offset: data_start + data_offset + length]
        title = raw.split(b"\0", 1)[0].decode("utf-8", "replace")
        return " ".join(title.split()) or None
    return None


def icon_sys_title(path: Path) -> str | None:
    """Title of a PS2 save from its icon.sys (Shift-JIS, often full-width characters)."""
    try:
        with open(path, "rb") as stream:
            data = stream.read(964)
    except OSError:
        return None
    if len(data) < 0xC0 + 68 or data[:4] != b"PS2D":
        return None
    raw = data[0xC0:0xC0 + 68].split(b"\0", 1)[0]
    line_break = struct.unpack_from("<H", data, 6)[0]
    parts = [raw[:line_break], raw[line_break:]] if 0 < line_break < len(raw) else [raw]
    text = " ".join(unicodedata.normalize("NFKC", p.decode("shift_jis", "replace")) for p in parts)
    return " ".join(text.split()) or None


def read_titles(path: Path) -> list[str]:
    """Game titles inside a unit: one for a PS3 or PS2 save folder, one per save for a PS2 folder card."""
    if not path.is_dir():
        return []
    if (path / "PARAM.SFO").is_file():
        title = sfo_title(path / "PARAM.SFO")
        return [title] if title else []
    if (path / "icon.sys").is_file():
        title = icon_sys_title(path / "icon.sys")
        return [title] if title else []
    titles: list[str] = []
    for save in sorted(p for p in path.iterdir() if p.is_dir()):
        title = icon_sys_title(save / "icon.sys")
        if title and title not in titles:
            titles.append(title)
    return titles


# ---------------------------------------------------------------- zip transport


def zip_from_files(entries: list[tuple[str, bytes, float]]) -> bytes:
    """Build a unit archive from (relative posix path, content, mtime) entries."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for relpath, content, mtime in sorted(entries, key=lambda e: e[0]):
            stamp = time.localtime(max(mtime, 315532800))  # zip cannot store dates before 1980
            info = zipfile.ZipInfo(relpath, date_time=stamp[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, content)
    return buf.getvalue()


def pack_unit(root: Path, name: str) -> bytes:
    path = root / name
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:
        if path.is_file():
            zf.write(path, name)
        else:
            zf.writestr(zipfile.ZipInfo(name + "/"), b"")
            for item in sorted(path.rglob("*")):
                arcname = f"{name}/{item.relative_to(path).as_posix()}"
                if item.is_dir():
                    zf.write(item, arcname + "/")
                elif item.is_file():
                    zf.write(item, arcname)
    return buf.getvalue()


def _check_members(zf: zipfile.ZipFile, name: str) -> list[zipfile.ZipInfo]:
    infos = zf.infolist()
    if not infos:
        raise ValueError("empty archive")
    for info in infos:
        member = info.filename
        parts = member.rstrip("/").split("/")
        if "\\" in member or member.startswith("/") or any(p in ("", ".", "..") for p in parts):
            raise ValueError(f"unsafe path in archive: {member!r}")
        if any(c in _FORBIDDEN or ord(c) < 32 for p in parts for c in p):
            raise ValueError(f"unsafe path in archive: {member!r}")
        if parts[0] != name:
            raise ValueError(f"archive member outside unit {name!r}: {member!r}")
    if any(i.filename == name for i in infos) and len(infos) != 1:
        raise ValueError("archive mixes a file unit with other entries")
    return infos


def hash_zip(data: bytes, name: str) -> str:
    """Hash of the unit inside an archive; equals hash_unit() of the unit once extracted."""
    h = hashlib.sha256()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        files = sorted((i for i in _check_members(zf, name) if not i.is_dir()), key=lambda i: i.filename)
        for info in files:
            with zf.open(info) as stream:
                _feed(h, info.filename, info.file_size, stream)
    return h.hexdigest()


def _unique(path: Path) -> Path:
    candidate, n = path, 1
    while candidate.exists() or candidate.is_symlink():
        candidate = path.with_name(f"{path.name}.{n}")
        n += 1
    return candidate


def install_unit(root: Path, name: str, data: bytes, backup_dir: Path) -> Path | None:
    """Replace root/name with the unit in `data`. The previous version is moved to backup_dir.

    Returns the backup path, or None when there was nothing to back up.
    """
    if not is_valid_name(name):
        raise ValueError(f"invalid unit name: {name!r}")
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".savehop-staging-", dir=root))
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for info in _check_members(zf, name):
                target = staging.joinpath(*info.filename.rstrip("/").split("/"))
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, CHUNK)
                stamp = time.mktime(info.date_time + (0, 0, -1))
                os.utime(target, (stamp, stamp))
        new = staging / name
        if not new.exists():
            raise ValueError("archive does not contain the unit")

        dest = root / name
        backup = None
        if dest.exists() or dest.is_symlink():
            backup_dir.mkdir(parents=True, exist_ok=True)
            backup = _unique(backup_dir / name)
            shutil.move(str(dest), str(backup))
        try:
            os.replace(new, dest)
        except OSError:
            if backup is not None:
                shutil.move(str(backup), str(dest))
            raise
        return backup
    finally:
        shutil.rmtree(staging, ignore_errors=True)


# ---------------------------------------------------------------- backups


class BackupSession:
    """One timestamped backup folder per sync run, created lazily. Old sessions are pruned."""

    KEEP = 30

    def __init__(self, backups_root: Path):
        self.backups_root = backups_root
        self.path = backups_root / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.used = False

    def dir_for(self, category: str) -> Path:
        self.used = True
        return self.path.joinpath(*category.split("/"))

    def prune(self) -> None:
        if not self.backups_root.is_dir():
            return
        sessions = sorted(p for p in self.backups_root.iterdir() if p.is_dir())
        for old in sessions[: max(0, len(sessions) - self.KEEP)]:
            shutil.rmtree(old, ignore_errors=True)


def iter_categories(include_optional: bool, only: str | None = None) -> Iterator[str]:
    for key, spec in SPECS.items():
        if spec.optional and not include_optional:
            continue
        if only and not key.startswith(only + "/"):
            continue
        yield key
