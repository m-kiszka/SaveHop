import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from savehop.units import (
    SPECS,
    BackupSession,
    hash_unit,
    hash_zip,
    install_unit,
    is_valid_name,
    pack_unit,
    scan_category,
    split_key,
)


class UnitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def make_save_dir(self, root: Path, name: str, content: bytes = b"data") -> Path:
        path = root / name
        (path / "sub").mkdir(parents=True)
        (path / "PARAM.SFO").write_bytes(b"sfo" + content)
        (path / "sub" / "SAVE.DAT").write_bytes(content * 100)
        return path

    def test_hash_is_identical_on_disk_and_in_zip(self):
        self.make_save_dir(self.tmp, "BLES00362")
        (self.tmp / "Mcd001.ps2").write_bytes(b"\x00" * 4096)
        for name in ("BLES00362", "Mcd001.ps2"):
            self.assertEqual(hash_unit(self.tmp, name), hash_zip(pack_unit(self.tmp, name), name))

    def test_hash_changes_with_content(self):
        self.make_save_dir(self.tmp, "A", b"one")
        before = hash_unit(self.tmp, "A")
        (self.tmp / "A" / "sub" / "SAVE.DAT").write_bytes(b"two")
        self.assertNotEqual(before, hash_unit(self.tmp, "A"))

    def test_scan_filters_by_category(self):
        root = self.tmp / "memcards"
        root.mkdir()
        (root / "Mcd001.ps2").write_bytes(b"card")
        (root / "Folder.ps2").mkdir()
        (root / "Folder.ps2" / "_pcsx2_superblock").write_bytes(b"sb")
        (root / "notes.txt").write_text("x")
        (root / ".savehop-staging-x").mkdir()
        self.assertEqual(sorted(scan_category(root, SPECS["pcsx2/memcards"])), ["Folder.ps2", "Mcd001.ps2"])

        saves = self.tmp / "savedata"
        saves.mkdir()
        self.make_save_dir(saves, "NPEA00315")
        (saves / ".backup_NPEA00315").mkdir()
        (saves / "stray.bin").write_bytes(b"x")
        self.assertEqual(list(scan_category(saves, SPECS["rpcs3/savedata"])), ["NPEA00315"])

    def test_install_replaces_and_backs_up(self):
        src, dst = self.tmp / "src", self.tmp / "dst"
        self.make_save_dir(src, "GAME", b"new")
        self.make_save_dir(dst, "GAME", b"old")
        (dst / "GAME" / "extra.bin").write_bytes(b"stale file must disappear")
        old_hash = hash_unit(dst, "GAME")

        backup = install_unit(dst, "GAME", pack_unit(src, "GAME"), self.tmp / "backup")

        self.assertEqual(hash_unit(dst, "GAME"), hash_unit(src, "GAME"))
        self.assertFalse((dst / "GAME" / "extra.bin").exists())
        self.assertEqual(hash_unit(backup.parent, backup.name), old_hash)
        self.assertEqual([p.name for p in dst.iterdir()], ["GAME"])

    def test_install_new_file_unit(self):
        src = self.tmp / "src"
        src.mkdir()
        (src / "Mcd001.ps2").write_bytes(b"card")
        backup = install_unit(self.tmp / "new", "Mcd001.ps2", pack_unit(src, "Mcd001.ps2"), self.tmp / "b")
        self.assertIsNone(backup)
        self.assertEqual((self.tmp / "new" / "Mcd001.ps2").read_bytes(), b"card")

    def test_rejects_unsafe_archives(self):
        for member in ("../evil", "GAME/../../evil", "/abs", "OTHER/file", "GAME\\..\\evil"):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(member, b"x")
            with self.assertRaises(ValueError, msg=member):
                install_unit(self.tmp / "dst", "GAME", buf.getvalue(), self.tmp / "b")
        self.assertFalse((self.tmp / "evil").exists())

    def test_names_and_keys(self):
        self.assertTrue(is_valid_name("SLUS-20946 (ABCD1234).00.p2s"))
        for bad in ("", ".hidden", "..", "a/b", "a\\b", "c:x", "trailing.", "x" * 201):
            self.assertFalse(is_valid_name(bad), bad)
        self.assertEqual(split_key("rpcs3/savedata/BLES00362"), ("rpcs3/savedata", "BLES00362"))
        with self.assertRaises(ValueError):
            split_key("other/cat/x")

    def test_titles_from_ps3_and_ps2_saves(self):
        import struct

        # PARAM.SFO with TITLE and SUB_TITLE
        keys = b"SUB_TITLE\0TITLE\0"
        values = [b"Slot 1\0".ljust(16, b"\0"), "Uncharted: Drake’s Fortune\0".encode().ljust(64, b"\0")]
        key_start = 20 + 2 * 16
        data_start = key_start + len(keys)
        index = struct.pack("<HHIII", 0, 0x0204, 7, 16, 0)
        index += struct.pack("<HHIII", 10, 0x0204, len("Uncharted: Drake’s Fortune".encode()) + 1, 64, 16)
        sfo = b"\0PSF" + struct.pack("<IIII", 0x101, key_start, data_start, 2) + index + keys + b"".join(values)
        ps3 = self.tmp / "BCES00065"
        ps3.mkdir()
        (ps3 / "PARAM.SFO").write_bytes(sfo)

        # PS2 icon.sys with a full-width Shift-JIS title split over two lines
        line1, line2 = "ＴＨＥ　ＳＩＭＳ　２".encode("shift_jis"), "Ｓａｖｅ".encode("shift_jis")
        icon = bytearray(964)
        icon[0:4] = b"PS2D"
        struct.pack_into("<H", icon, 6, len(line1))
        icon[0xC0:0xC0 + len(line1 + line2)] = line1 + line2
        card = self.tmp / "Sims2.ps2"
        (card / "BASLUS-21265").mkdir(parents=True)
        (card / "BASLUS-21265" / "icon.sys").write_bytes(bytes(icon))
        (card / "_pcsx2_superblock").write_bytes(b"sb")

        from savehop.units import read_titles, unit_info
        self.assertEqual(read_titles(ps3), ["Uncharted: Drake’s Fortune"])
        self.assertEqual(read_titles(card), ["THE SIMS 2 Save"])
        self.assertEqual(unit_info(self.tmp, "Sims2.ps2").titles, ["THE SIMS 2 Save"])
        (self.tmp / "Mcd001.ps2").write_bytes(b"x")
        self.assertEqual(read_titles(self.tmp / "Mcd001.ps2"), [])

    def test_backup_prune_keeps_newest(self):
        root = self.tmp / "backups"
        for i in range(BackupSession.KEEP + 5):
            (root / f"2026010{i:03d}").mkdir(parents=True)
        BackupSession(root).prune()
        remaining = sorted(p.name for p in root.iterdir())
        self.assertEqual(len(remaining), BackupSession.KEEP)
        self.assertEqual(remaining[-1], f"2026010{BackupSession.KEEP + 4:03d}")


if __name__ == "__main__":
    unittest.main()
