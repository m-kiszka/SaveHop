"""Two simulated machines on localhost: one serves, the other syncs."""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from savehop.net import RemoteClient, SaveHopServer
from savehop.state import SyncState, machine_id
from savehop.sync import SyncOptions, run_sync

CATS = ["pcsx2/memcards", "rpcs3/savedata"]


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.pc = {c: tmp / "pc" / c for c in CATS}
        self.deck = {c: tmp / "deck" / c for c in CATS}
        self.pc_data, self.deck_data = tmp / "pc-data", tmp / "deck-data"
        self.server = SaveHopServer(("127.0.0.1", 0), "secret", self.deck, self.deck_data, machine_id(self.deck_data))
        self.server.quiet = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.address = f"127.0.0.1:{self.server.server_address[1]}"
        self.state = SyncState(self.pc_data / "state.json")
        self.log = []

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def sync(self, token="secret", **kw):
        options = SyncOptions(categories=CATS, assume_yes=True, **kw)
        return run_sync(RemoteClient(self.address, token), self.pc, self.state, self.pc_data, options, [],
                        out=self.log.append)

    @staticmethod
    def put(path: Path, data: bytes, age: float = 0) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if age:
            stamp = time.time() - age
            os.utime(path, (stamp, stamp))

    def test_full_cycle(self):
        self.put(self.pc["pcsx2/memcards"] / "Mcd001.ps2", b"pc card")
        self.put(self.deck["rpcs3/savedata"] / "BLES00362" / "PARAM.SFO", b"deck save")

        first = self.sync()
        self.assertEqual((first.pushed, first.pulled, first.conflicts, first.errors), (1, 1, [], []))
        self.assertEqual((self.deck["pcsx2/memcards"] / "Mcd001.ps2").read_bytes(), b"pc card")
        self.assertEqual((self.pc["rpcs3/savedata"] / "BLES00362" / "PARAM.SFO").read_bytes(), b"deck save")

        # Play on the Deck, then sync from the PC: the change comes back without a conflict.
        self.put(self.deck["pcsx2/memcards"] / "Mcd001.ps2", b"played on deck")
        second = self.sync()
        self.assertEqual((second.pulled, second.pushed, second.conflicts), (1, 0, []))
        self.assertEqual((self.pc["pcsx2/memcards"] / "Mcd001.ps2").read_bytes(), b"played on deck")
        backups = list((self.pc_data / "backups").rglob("Mcd001.ps2"))
        self.assertEqual([b.read_bytes() for b in backups], [b"pc card"])

        third = self.sync()
        self.assertEqual((third.pulled, third.pushed, third.same), (0, 0, 2))

    def test_conflict_is_skipped_until_resolved(self):
        self.put(self.pc["pcsx2/memcards"] / "Mcd001.ps2", b"old pc", age=3600)
        self.put(self.deck["pcsx2/memcards"] / "Mcd001.ps2", b"new deck")

        result = self.sync()
        self.assertEqual(result.conflicts, ["pcsx2/memcards/Mcd001.ps2"])
        self.assertEqual((self.pc["pcsx2/memcards"] / "Mcd001.ps2").read_bytes(), b"old pc")

        result = self.sync(prefer="newer")
        self.assertEqual((result.pulled, result.conflicts), (1, []))
        self.assertEqual((self.pc["pcsx2/memcards"] / "Mcd001.ps2").read_bytes(), b"new deck")

    def test_dry_run_changes_nothing(self):
        self.put(self.pc["pcsx2/memcards"] / "Mcd001.ps2", b"pc card")
        self.sync(dry_run=True)
        self.assertFalse((self.deck["pcsx2/memcards"] / "Mcd001.ps2").exists())

    def test_server_rejects_stale_upload(self):
        self.put(self.pc["pcsx2/memcards"] / "Mcd001.ps2", b"pc card")
        self.sync()
        self.put(self.pc["pcsx2/memcards"] / "Mcd001.ps2", b"pc newer")
        client = RemoteClient(self.address, "secret")
        from savehop.net import RemoteError
        from savehop.units import hash_zip, pack_unit
        data = pack_unit(self.pc["pcsx2/memcards"], "Mcd001.ps2")
        with self.assertRaises(RemoteError) as ctx:
            client.put_unit("pcsx2/memcards/Mcd001.ps2", data, hash_zip(data, "Mcd001.ps2"), "wrong-base")
        self.assertIn("409", str(ctx.exception))

    def test_wrong_token(self):
        from savehop.net import RemoteError
        with self.assertRaises(RemoteError) as ctx:
            self.sync(token="nope")
        self.assertIn("401", str(ctx.exception))

    def test_running_emulator_aborts(self):
        self.put(self.pc["pcsx2/memcards"] / "Mcd001.ps2", b"pc card")
        options = SyncOptions(categories=CATS, assume_yes=True)
        result = run_sync(RemoteClient(self.address, "secret"), self.pc, self.state, self.pc_data, options,
                          ["pcsx2"], out=self.log.append)
        self.assertIsNotNone(result.aborted)
        self.assertFalse((self.deck["pcsx2/memcards"] / "Mcd001.ps2").exists())


if __name__ == "__main__":
    unittest.main()
