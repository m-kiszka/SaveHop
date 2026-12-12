"""Reading .ps2 memory card images.

tests/data/card-ecc.ps2.gz is a standard 8 MB card with ECC, formatted and filled by mymcplus
(an independent implementation), holding two saves.
"""

import gzip
import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path

from savehop.ps2card import CardError, MemoryCard, export_to_folder_card
from savehop.units import SPECS, scan_category

DATA = Path(__file__).with_name("data") / "card-ecc.ps2.gz"
EXPECTED = {
    "BASLUS-21265": {
        "icon.sys": "334b788116e2210edd95388f3528827f950c4f96a1c70a93eda40165ae03bfdc",
        "BASLUS-21265": "97b09d08daf88c6622d8cc2d60e57e4d24fff4e52fa386d79162c9c5206fe581",
        "view.ico": "8b9ab06cfbeea342502aaeba93b757d46864c69ce49269f160b74a1bed4038a3",
    },
    "BESLES-53718": {
        "icon.sys": "dbe910de1c500e2e367407d3c25bcf7e5492fbc3f5320635d939284e1b1a068d",
        "data": "fc11d6f28e59d3cc33c0b14ceb644bf0902ebd63d61218dffe9e7dac7c254542",
        "empty": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    },
}


class MemoryCardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.card_path = self.tmp / "Mcd001.ps2"
        with gzip.open(DATA, "rb") as src, open(self.card_path, "wb") as dst:
            shutil.copyfileobj(src, dst)

    def tearDown(self):
        self._tmp.cleanup()

    def check_contents(self, path: Path):
        with MemoryCard(path) as card:
            saves = {s.name: s for s in card.saves()}
            self.assertEqual(sorted(saves), sorted(EXPECTED))
            self.assertEqual(saves["BASLUS-21265"].title, "THE SIMS 2 Save")
            self.assertEqual(saves["BASLUS-21265"].size, 70000 + 3000 + 964)
            for name, files in EXPECTED.items():
                got = {n: hashlib.sha256(d).hexdigest() for n, d, _ in card.save_files(name)}
                self.assertEqual(got, files, name)

    def test_reads_saves_with_ecc(self):
        with MemoryCard(self.card_path) as card:
            self.assertTrue(card.has_ecc)
        self.check_contents(self.card_path)

    def test_reads_saves_without_ecc(self):
        plain = self.tmp / "plain.ps2"
        with open(self.card_path, "rb") as src, open(plain, "wb") as dst:
            while page := src.read(528):
                dst.write(page[:512])
        with MemoryCard(plain) as card:
            self.assertFalse(card.has_ecc)
        self.check_contents(plain)

    def test_export_to_new_folder_card(self):
        cards = self.tmp / "memcards"
        with MemoryCard(self.card_path) as card:
            export_to_folder_card(card, "BASLUS-21265", cards / "Sims2.ps2")
            with self.assertRaises(CardError):  # never overwrites
                export_to_folder_card(card, "BASLUS-21265", cards / "Sims2.ps2")
            superblock = card.superblock()
        self.assertEqual((cards / "Sims2.ps2" / "_pcsx2_superblock").read_bytes(), superblock)
        self.assertEqual(len(superblock), 0x2000)
        units = scan_category(cards, SPECS["pcsx2/foldercards"])
        self.assertEqual(list(units), ["Sims2.ps2/BASLUS-21265"])
        self.assertEqual(units["Sims2.ps2/BASLUS-21265"].titles, ["THE SIMS 2 Save"])
        exported = cards / "Sims2.ps2" / "BASLUS-21265" / "BASLUS-21265"
        self.assertEqual(hashlib.sha256(exported.read_bytes()).hexdigest(), EXPECTED["BASLUS-21265"]["BASLUS-21265"])
        self.assertEqual(sorted(p.name for p in (cards / "Sims2.ps2").iterdir()),
                         ["BASLUS-21265", "_pcsx2_superblock"])

    def test_rejects_other_files(self):
        junk = self.tmp / "junk.ps2"
        junk.write_bytes(b"\0" * 4096)
        with self.assertRaises(CardError):
            MemoryCard(junk)
        cut = self.tmp / "cut.ps2"
        cut.write_bytes(self.card_path.read_bytes()[:528 * 64])
        with self.assertRaises(CardError):
            with MemoryCard(cut) as card:
                card.saves()


if __name__ == "__main__":
    unittest.main()
