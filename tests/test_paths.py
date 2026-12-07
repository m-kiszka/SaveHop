import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from savehop.paths import (
    PCSX2_MEMCARDS,
    PCSX2_SSTATES,
    RPCS3_SAVEDATA,
    detect,
    read_shell_settings,
    read_vfs,
    rpcs3_dev_hdd0,
)


class PathTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def write(self, rel: str, text: str) -> Path:
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def no_config(self) -> Path:
        return self.home / "missing-config.json"

    def test_emudeck_layout(self):
        saves = (self.home / "Emulation" / "saves").as_posix()
        storage = (self.home / "Emulation" / "storage").as_posix()
        self.write(".config/PCSX2/inis/PCSX2.ini",
                   f"[UI]\nTheme = dark\n\n[Folders]\nMemoryCards = {saves}/pcsx2/saves\nSaveStates = {saves}/pcsx2/states\n")
        self.write(".config/rpcs3/vfs.yml",
                   f'$(EmulatorDir): ""\n/dev_hdd0/: {storage}/rpcs3/dev_hdd0/\n/dev_usb***/:\n  /dev_usb000: x\n')
        self.write(".config/rpcs3/config.yml", "Core: {}\n")

        det = detect(home=self.home, windows=False, config_path=self.no_config())

        self.assertEqual(det.roots[PCSX2_MEMCARDS], Path(saves) / "pcsx2" / "saves")
        self.assertEqual(det.roots[PCSX2_SSTATES], Path(saves) / "pcsx2" / "states")
        self.assertEqual(det.roots[RPCS3_SAVEDATA],
                         Path(storage) / "rpcs3" / "dev_hdd0" / "home" / "00000001" / "savedata")

    def test_relative_pcsx2_folders(self):
        self.write(".var/app/net.pcsx2.PCSX2/config/PCSX2/inis/PCSX2.ini", "[Folders]\nMemoryCards = memcards\n")
        det = detect(home=self.home, windows=False, config_path=self.no_config())
        base = self.home / ".var/app/net.pcsx2.PCSX2/config/PCSX2"
        self.assertEqual(det.roots[PCSX2_MEMCARDS], base / "memcards")
        self.assertEqual(det.roots[PCSX2_SSTATES], base / "sstates")

    def test_emudeck_settings_fallback(self):
        self.write(".config/EmuDeck/settings.sh",
                   f'emulationPath="{self.home.as_posix()}/Emu"\nsavesPath="$emulationPath/saves"\n'
                   'storagePath=${emulationPath}/storage # comment\n')
        det = detect(home=self.home, windows=False, config_path=self.no_config())
        self.assertEqual(det.roots[PCSX2_MEMCARDS], self.home / "Emu" / "saves" / "pcsx2" / "saves")
        self.assertEqual(det.roots[RPCS3_SAVEDATA],
                         self.home / "Emu" / "storage" / "rpcs3" / "dev_hdd0" / "home" / "00000001" / "savedata")

    def test_rpcs3_default_dev_hdd0(self):
        rpcs3 = self.home / "RPCS3"
        (rpcs3 / "dev_hdd0").mkdir(parents=True)
        self.write("RPCS3/config/vfs.yml", '$(EmulatorDir): ""\n/dev_hdd0/: $(EmulatorDir)dev_hdd0/\n')
        path, _ = rpcs3_dev_hdd0(rpcs3)
        self.assertEqual(path, rpcs3 / "dev_hdd0")

    def test_config_override(self):
        config = self.write("config.json", '{"paths": {"rpcs3/savedata": "%s"}}' % (self.home / "custom").as_posix())
        det = detect(home=self.home, windows=False, config_path=config)
        self.assertEqual(det.roots[RPCS3_SAVEDATA], self.home / "custom")
        self.assertIn("override", det.sources[RPCS3_SAVEDATA])

    def test_legacy_data_folder_is_moved(self):
        from savehop.paths import _migrate_legacy
        legacy, current = self.home / "savesync", self.home / "savehop"
        self.write("savesync/state.json", "{}")
        self.assertEqual(_migrate_legacy(legacy, current), current)
        self.assertTrue((current / "state.json").is_file())
        self.assertFalse(legacy.exists())
        # Once the new folder exists, a leftover legacy folder is left alone.
        self.write("savesync/other.json", "{}")
        self.assertEqual(_migrate_legacy(legacy, current), current)
        self.assertTrue((legacy / "other.json").is_file())

    def test_parsers(self):
        vfs = read_vfs(self.write("vfs.yml", '"$(EmulatorDir)": "/emu/"\n/dev_hdd0/: C:/x/dev_hdd0/\n'))
        self.assertEqual(vfs["$(EmulatorDir)"], "/emu/")
        self.assertEqual(vfs["/dev_hdd0/"], "C:/x/dev_hdd0/")
        sh = read_shell_settings(self.write("s.sh", "a=1\nexport b=\"$a/2\"\n"))
        self.assertEqual(sh, {"a": "1", "b": "1/2"})


if __name__ == "__main__":
    unittest.main()
