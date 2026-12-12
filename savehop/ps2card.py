"""Read-only access to PS2 memory card images (.ps2 files, as PCSX2 stores them).

An image is the raw flash of an 8 MB card: pages of 512 bytes, each usually followed by 16 bytes
of ECC. Two pages make a 1 KB cluster. Files and directories are chains of clusters in a FAT that
is reached through an indirect table; directories are arrays of 512-byte entries.

This module never writes to a card. It can list the saves on one and copy a save out, e.g. into
a PCSX2 folder card ("Card.ps2/<save>/...", with block 0 of the image as _pcsx2_superblock).
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

MAGIC = b"Sony PS2 Memory Card Format "
SUPERBLOCK_SIZE = 0x2000  # block 0: what PCSX2 keeps as _pcsx2_superblock in a folder card

DF_READ, DF_WRITE, DF_EXECUTE = 0x0001, 0x0002, 0x0004
DF_FILE, DF_DIR = 0x0010, 0x0020
DF_POCKETSTATION, DF_PSX = 0x0800, 0x1000
DF_EXISTS = 0x8000

FAT_ALLOCATED = 0x80000000
FAT_CHAIN_END = 0xFFFFFFFF

_SUPERBLOCK = struct.Struct("<28s12sHHHHLLLLLL8x128s128sBB")
_DIRENT = struct.Struct("<HHL8sLL8sL28x32s416x")
_TOD = struct.Struct("<xBBBBBH")  # sec, min, hour, day, month, year, in Japan time
JST = timezone(timedelta(hours=9))


class CardError(ValueError):
    pass


@dataclass
class Entry:
    name: str
    mode: int
    length: int  # bytes for a file, number of entries for a directory
    cluster: int
    created: float
    modified: float

    @property
    def is_dir(self) -> bool:
        return bool(self.mode & DF_DIR)

    @property
    def is_file(self) -> bool:
        return bool(self.mode & DF_FILE)


@dataclass
class CardSave:
    name: str
    modified: float
    size: int
    files: list[Entry] = field(default_factory=list)
    title: str | None = None
    kind: str = "ps2"  # "ps2", or "ps1" for PlayStation saves, which PCSX2 folder cards do not hold


def _tod_to_time(raw: bytes) -> float:
    sec, minute, hour, day, month, year = _TOD.unpack(raw)
    try:
        return datetime(year, month, day, hour, minute, min(sec, 59), tzinfo=JST).timestamp()
    except (ValueError, OverflowError):
        return 0.0


class MemoryCard:
    """A .ps2 image opened for reading."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.f = open(self.path, "rb")
        try:
            self._read_superblock()
        except Exception:
            self.f.close()
            raise

    def close(self) -> None:
        self.f.close()

    def __enter__(self) -> "MemoryCard":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------ layout

    def _read_superblock(self) -> None:
        head = self.f.read(_SUPERBLOCK.size)
        if len(head) < _SUPERBLOCK.size or not head.startswith(MAGIC):
            raise CardError(f"{self.path.name} is not a formatted PS2 memory card image")
        (_, _, self.page_size, self.pages_per_cluster, self.pages_per_block, _, self.clusters_per_card,
         self.alloc_offset, self.alloc_end, self.root_cluster, _, _, ifc, _, _, _) = _SUPERBLOCK.unpack(head)
        if self.page_size not in (512, 1024) or self.pages_per_cluster not in (1, 2) or not self.clusters_per_card:
            raise CardError(f"{self.path.name}: unsupported card layout")
        self.ifc_list = struct.unpack("<32L", ifc)
        self.cluster_size = self.page_size * self.pages_per_cluster
        self.entries_per_cluster = self.cluster_size // 4
        pages = self.clusters_per_card * self.pages_per_cluster
        spare = (self.page_size // 128) * 4
        # An image either has ECC after every page (528 bytes per page) or none at all.
        size = self.path.stat().st_size
        self.raw_page_size = self.page_size + spare if size >= pages * (self.page_size + spare) else self.page_size
        self._fat_cache: dict[int, tuple[int, ...]] = {}

    @property
    def has_ecc(self) -> bool:
        return self.raw_page_size != self.page_size

    def read_page(self, n: int) -> bytes:
        self.f.seek(n * self.raw_page_size)
        data = self.f.read(self.page_size)
        if len(data) != self.page_size:
            raise CardError(f"{self.path.name}: the image is cut short (page {n})")
        return data

    def read_cluster(self, n: int) -> bytes:
        first = n * self.pages_per_cluster
        return b"".join(self.read_page(first + i) for i in range(self.pages_per_cluster))

    def superblock(self) -> bytes:
        """Block 0 without ECC: the content of a folder card's _pcsx2_superblock."""
        pages = SUPERBLOCK_SIZE // self.page_size
        return b"".join(self.read_page(i) for i in range(pages))

    def _fat_table(self, cluster: int) -> tuple[int, ...]:
        table = self._fat_cache.get(cluster)
        if table is None:
            table = struct.unpack(f"<{self.entries_per_cluster}L", self.read_cluster(cluster))
            self._fat_cache[cluster] = table
        return table

    def fat(self, n: int) -> int:
        if not 0 <= n < self.alloc_end:
            raise CardError(f"{self.path.name}: cluster {n} is outside the card")
        epc = self.entries_per_cluster
        fat_index, offset = divmod(n, epc)
        indirect_index, indirect_offset = divmod(fat_index, epc)
        if indirect_index >= len(self.ifc_list):
            raise CardError(f"{self.path.name}: damaged FAT")
        fat_cluster = self._fat_table(self.ifc_list[indirect_index])[indirect_offset]
        return self._fat_table(fat_cluster)[offset]

    def chain(self, first: int, count: int) -> list[int]:
        """The first `count` clusters of a chain (allocatable cluster numbers)."""
        clusters, n = [], first
        for _ in range(count):
            clusters.append(n)
            if len(clusters) == count:
                break
            value = self.fat(n)
            if value == FAT_CHAIN_END or not value & FAT_ALLOCATED:
                raise CardError(f"{self.path.name}: a file is shorter than its size says")
            n = value & ~FAT_ALLOCATED
            if len(clusters) > self.clusters_per_card:
                raise CardError(f"{self.path.name}: damaged FAT (loop)")
        return clusters

    def _read_chain(self, first: int, length: int) -> bytes:
        if length == 0:
            return b""
        count = -(-length // self.cluster_size)
        data = b"".join(self.read_cluster(self.alloc_offset + c) for c in self.chain(first, count))
        return data[:length]

    # ------------------------------------------------------------ directories

    def _entries(self, first: int, count: int) -> list[Entry]:
        raw = self._read_chain(first, count * _DIRENT.size)
        entries = []
        for i in range(count):
            mode, _, length, created, cluster, _, modified, _, name = _DIRENT.unpack_from(raw, i * _DIRENT.size)
            entries.append(Entry(
                name=name.split(b"\0", 1)[0].decode("ascii", "replace"),
                mode=mode, length=length, cluster=cluster,
                created=_tod_to_time(created), modified=_tod_to_time(modified),
            ))
        return entries

    def root(self) -> list[Entry]:
        head = self._entries(self.root_cluster, 1)[0]
        if head.name != "." or not head.is_dir:
            raise CardError(f"{self.path.name}: the root directory is damaged")
        return self._live(self._entries(self.root_cluster, head.length))

    def listdir(self, entry: Entry) -> list[Entry]:
        if not entry.is_dir:
            raise CardError(f"{entry.name} is not a folder")
        return self._live(self._entries(entry.cluster, entry.length))

    @staticmethod
    def _live(entries: list[Entry]) -> list[Entry]:
        return [e for e in entries if e.mode & DF_EXISTS and e.name not in (".", "..")]

    def read_file(self, entry: Entry) -> bytes:
        if not entry.is_file:
            raise CardError(f"{entry.name} is not a file")
        return self._read_chain(entry.cluster, entry.length)

    # ------------------------------------------------------------ saves

    def saves(self) -> list[CardSave]:
        from savehop.units import icon_sys_text

        result = []
        for entry in self.root():
            if not entry.is_dir:
                continue
            files = [e for e in self.listdir(entry) if e.is_file]
            save = CardSave(entry.name, entry.modified, sum(f.length for f in files), files)
            if entry.mode & (DF_PSX | DF_POCKETSTATION):
                save.kind = "ps1"
            icon = next((f for f in files if f.name == "icon.sys"), None)
            if icon is not None:
                save.title = icon_sys_text(self.read_file(icon))
            result.append(save)
        return result

    def save(self, name: str) -> CardSave:
        for save in self.saves():
            if save.name == name:
                return save
        raise CardError(f"{self.path.name} has no save named {name}")

    def save_files(self, name: str) -> list[tuple[str, bytes, float]]:
        """(file name, content, modification time) of every file of a save."""
        save = self.save(name)
        return [(f.name, self.read_file(f), f.modified) for f in save.files]


def export_to_folder_card(card: MemoryCard, save_name: str, folder_card: Path) -> Path:
    """Copy one save of `card` into a PCSX2 folder card (created when missing).

    A new folder card gets block 0 of the image as its _pcsx2_superblock. Fails if the save is
    already there; nothing on the image is changed.
    """
    from savehop.units import SUPERBLOCK, is_valid_name

    save = card.save(save_name)
    if save.kind != "ps2":
        raise CardError(f"{save_name} is a PlayStation (PS1) save; PCSX2 folder cards hold PS2 saves only")
    if not is_valid_name(save_name) or any(not is_valid_name(f.name) for f in save.files):
        raise CardError(f"{save_name} has a name that cannot be used as a folder name")
    target = folder_card / save_name
    if target.exists():
        raise CardError(f"{folder_card.name} already has {save_name}")
    folder_card.mkdir(parents=True, exist_ok=True)
    superblock = folder_card / SUPERBLOCK
    if not superblock.exists():
        superblock.write_bytes(card.superblock())
    staging = folder_card / f"_pcsx2_tmp_{save_name}"  # PCSX2 ignores names starting with _pcsx2_
    staging.mkdir()
    try:
        for name, data, modified in card.save_files(save_name):
            path = staging / name
            path.write_bytes(data)
            if modified:
                os.utime(path, (modified, modified))
        if save.modified:
            os.utime(staging, (save.modified, save.modified))
        staging.rename(target)
    except BaseException:
        import shutil
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return target
