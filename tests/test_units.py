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
    find_backup,
    is_valid_name,
    list_backups,
    name_allowed,
    pack_unit,
    restore_backup,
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
        (root / "Folder.ps2" / "SAVE-A").mkdir(parents=True)
        (root / "Folder.ps2" / "SAVE-A" / "data").write_bytes(b"a")
        (root / "Folder.ps2" / "_pcsx2_superblock").write_bytes(b"sb")
        (root / "notes.txt").write_text("x")
        (root / "notacard" / "SAVE-B").mkdir(parents=True)
        (root / ".savehop-staging-x").mkdir()
        self.assertEqual(sorted(scan_category(root, SPECS["pcsx2/memcards"])), ["Mcd001.ps2"])
        self.assertEqual(sorted(scan_category(root, SPECS["pcsx2/foldercards"])), ["Folder.ps2/SAVE-A"])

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
        self.assertEqual(unit_info(self.tmp, "Sims2.ps2/BASLUS-21265").titles, ["THE SIMS 2 Save"])
        (self.tmp / "Mcd001.ps2").write_bytes(b"x")
        self.assertEqual(read_titles(self.tmp / "Mcd001.ps2"), [])

    def make_card_save(self, root, card="Sims2.ps2", save="BASLUS-21265", content=b"sims", superblock=b"sb"):
        (root / card / save).mkdir(parents=True, exist_ok=True)
        (root / card / save / "save.dat").write_bytes(content)
        if superblock is not None:
            (root / card / "_pcsx2_superblock").write_bytes(superblock)
        return f"{card}/{save}"

    def test_folder_card_save_travels_with_its_superblock(self):
        src, dst = self.tmp / "src", self.tmp / "dst"
        name = self.make_card_save(src)
        data = pack_unit(src, name)
        self.assertEqual(hash_zip(data, name), hash_unit(src, name))  # the superblock is not hashed

        # A card that does not exist yet is created with the superblock.
        install_unit(dst, name, data, self.tmp / "b")
        self.assertEqual((dst / "Sims2.ps2" / "_pcsx2_superblock").read_bytes(), b"sb")
        self.assertEqual(hash_unit(dst, name), hash_unit(src, name))

        # An existing card keeps its own superblock; the replaced save is backed up with a copy of it.
        (dst / "Sims2.ps2" / "_pcsx2_superblock").write_bytes(b"dst sb")
        (src / "Sims2.ps2" / "BASLUS-21265" / "save.dat").write_bytes(b"newer")
        backup = install_unit(dst, name, pack_unit(src, name), self.tmp / "b")
        self.assertEqual((dst / "Sims2.ps2" / "_pcsx2_superblock").read_bytes(), b"dst sb")
        self.assertEqual((backup.parent / "_pcsx2_superblock").read_bytes(), b"dst sb")

        # Without any superblock the card cannot be created.
        bare = self.tmp / "bare"
        bare_name = self.make_card_save(bare, card="Bare.ps2", superblock=None)
        with self.assertRaises(ValueError):
            install_unit(self.tmp / "dst2", bare_name, pack_unit(bare, bare_name), self.tmp / "b")
        self.assertFalse((self.tmp / "dst2" / "Bare.ps2" / "BASLUS-21265").exists())

    def test_nested_names(self):
        spec = SPECS["pcsx2/foldercards"]
        self.assertTrue(name_allowed(spec, "Sims2.ps2/BASLUS-21265"))
        for bad in ("Sims2.ps2", "Sims2/BASLUS-21265", "Sims2.ps2/../x", "a.ps2/b/c"):
            self.assertFalse(name_allowed(spec, bad), bad)
        self.assertEqual(split_key("pcsx2/foldercards/Sims2.ps2/X"), ("pcsx2/foldercards", "Sims2.ps2/X"))

    def test_list_and_restore_backups(self):
        root, backups = self.tmp / "cards", self.tmp / "backups"
        name = self.make_card_save(root, content=b"first")
        (root / "Mcd001.ps2").write_bytes(b"card one")
        src = self.tmp / "src"
        self.make_card_save(src, content=b"second")
        (src / "Mcd001.ps2").write_bytes(b"card two")

        session = BackupSession(backups)
        install_unit(root, name, pack_unit(src, name), session.dir_for("pcsx2/foldercards"))
        install_unit(root, "Mcd001.ps2", pack_unit(src, "Mcd001.ps2"), session.dir_for("pcsx2/memcards"))
        (src / "Mcd001.ps2").write_bytes(b"card three")
        install_unit(root, "Mcd001.ps2", pack_unit(src, "Mcd001.ps2"), session.dir_for("pcsx2/memcards"))

        entries = list_backups(backups)
        self.assertEqual(sorted(e.name for e in entries), ["Mcd001.ps2", "Mcd001.ps2", name])
        card_two = next(e for e in entries if e.stored.name == "Mcd001.ps2.1")
        self.assertEqual(find_backup(backups, card_two.id).name, "Mcd001.ps2")
        with self.assertRaises(LookupError):
            find_backup(backups, "nope")

        restore_backup(card_two, root, BackupSession(backups))
        self.assertEqual((root / "Mcd001.ps2").read_bytes(), b"card two")
        card_save = next(e for e in entries if e.category == "pcsx2/foldercards")
        restore_backup(card_save, root, BackupSession(backups))
        self.assertEqual((root / "Sims2.ps2/BASLUS-21265/save.dat").read_bytes(), b"first")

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
