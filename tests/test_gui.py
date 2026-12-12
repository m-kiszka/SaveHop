"""GUI API: two GUI apps on localhost; one allows connections, the other compares and syncs."""

import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from savehop.gui import GuiApp, GuiServer
from savehop.paths import Detection

CATS = ["pcsx2/memcards", "rpcs3/savedata"]


def detection(base: Path) -> Detection:
    det = Detection()
    for c in CATS:
        det.set(c, base / c, "test")
    det.set("pcsx2/foldercards", base / "pcsx2/memcards", "test")  # same folder, as in paths.detect
    return det


class GuiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.pc_root, self.deck_root = tmp / "pc", tmp / "deck"
        self.running = []
        self.deck = GuiApp(tmp / "deck-data", lambda: detection(self.deck_root), lambda: self.running)
        self.deck.serve_port = 0
        self.deck.discovery_port = 0
        self.deck.lan_bind = "127.0.0.1"
        self.pc = GuiApp(tmp / "pc-data", lambda: detection(self.pc_root), lambda: self.running)
        self.server = GuiServer(0, self.pc, "k")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.deck.stop_lan()
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def call(self, method, path, body=None, key="k"):
        request = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"X-UI-Key": key, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def put(self, path: Path, data: bytes):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def deck_address(self):
        status = self.deck.set_lan(True)
        return f"127.0.0.1:{self.deck.lan.server_address[1]}", status["token"]

    def test_page_and_key(self):
        with urllib.request.urlopen(self.base + "/", timeout=10) as response:
            self.assertIn(b"SaveHop", response.read())
        self.assertEqual(self.call("GET", "/api/local", key="wrong")[0], 403)
        status, data = self.call("GET", "/api/local")
        self.assertEqual(status, 200)
        self.assertEqual([c["key"] for c in data["categories"]], ["pcsx2/memcards", "pcsx2/foldercards", "pcsx2/sstates", "rpcs3/savedata"])

    def test_compare_resolve_conflict_and_sync(self):
        self.put(self.pc_root / "pcsx2/memcards/Mcd001.ps2", b"pc card")
        self.put(self.deck_root / "pcsx2/memcards/Mcd001.ps2", b"deck card")
        self.put(self.deck_root / "rpcs3/savedata/BLES00362/PARAM.SFO", b"deck save")
        host, token = self.deck_address()

        status, plan = self.call("POST", "/api/compare", {"host": host, "token": token})
        self.assertEqual(status, 200, plan)
        ops = {a["key"]: a["op"] for a in plan["actions"]}
        self.assertEqual(ops, {"pcsx2/memcards/Mcd001.ps2": "conflict", "rpcs3/savedata/BLES00362": "pull"})

        decisions = [{"key": "pcsx2/memcards/Mcd001.ps2", "op": "push"},
                     {"key": "rpcs3/savedata/BLES00362", "op": "pull"}]
        status, result = self.call("POST", "/api/sync", {"plan_id": plan["plan_id"], "decisions": decisions})
        self.assertEqual(status, 200, result)
        self.assertEqual((result["pushed"], result["pulled"], result["errors"]), (1, 1, []))
        self.assertEqual((self.deck_root / "pcsx2/memcards/Mcd001.ps2").read_bytes(), b"pc card")
        self.assertEqual((self.pc_root / "rpcs3/savedata/BLES00362/PARAM.SFO").read_bytes(), b"deck save")
        self.assertTrue(any("copied" in e["text"] for e in self.deck.lan_status()["events"]))

        # The plan is used up; the next comparison shows everything in sync.
        self.assertEqual(self.call("POST", "/api/sync", {"plan_id": plan["plan_id"], "decisions": []})[0], 409)
        _, plan = self.call("POST", "/api/compare", {"host": host, "token": token})
        self.assertEqual({a["op"] for a in plan["actions"]}, {"same"})

    def test_rejects_invalid_decisions_and_running_emulator(self):
        self.put(self.deck_root / "pcsx2/memcards/Mcd001.ps2", b"deck card")
        host, token = self.deck_address()
        _, plan = self.call("POST", "/api/compare", {"host": host, "token": token})
        bad = [{"key": "pcsx2/memcards/Mcd001.ps2", "op": "push"}]
        self.assertEqual(self.call("POST", "/api/sync", {"plan_id": plan["plan_id"], "decisions": bad})[0], 400)

        self.running.append("pcsx2")
        good = [{"key": "pcsx2/memcards/Mcd001.ps2", "op": "pull"}]
        status, body = self.call("POST", "/api/sync", {"plan_id": plan["plan_id"], "decisions": good})
        self.assertEqual(status, 409)
        self.assertIn("pcsx2", body["error"])
        status, _ = self.call("POST", "/api/sync", {"plan_id": plan["plan_id"], "decisions": good, "force": True})
        self.assertEqual(status, 200)

    def test_busy_port_falls_back_to_next_one(self):
        import socket
        blocker = socket.socket()
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: make the port really unavailable
            blocker.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen()
        try:
            busy = blocker.getsockname()[1]
            self.deck.serve_port = busy
            status = self.deck.set_lan(True)
            self.assertTrue(status["running"])
            self.assertNotEqual(status["port"], busy)
            self.assertTrue(busy < status["port"] < busy + 20)
        finally:
            blocker.close()

    def upload_body(self, host, token, **extra):
        import base64
        body = {
            "host": host, "token": token, "category": "pcsx2/memcards", "name": "Sims2.ps2", "kind": "dir",
            "files": [
                {"path": "_pcsx2_superblock", "data": base64.b64encode(b"sb").decode(), "mtime": 1.7e12},
                {"path": "BASLUS-21265/save.dat", "data": base64.b64encode(b"sims").decode(), "mtime": 1.7e12},
            ],
        }
        body.update(extra)
        return body

    def test_upload_folder_card_and_confirm_replace(self):
        host, token = self.deck_address()
        card = self.deck_root / "pcsx2/memcards/Sims2.ps2"

        status, r = self.call("POST", "/api/upload", self.upload_body(host, token))
        self.assertEqual((status, r["status"]), (200, "done"), r)
        self.assertEqual([(u["name"], u["status"]) for u in r["units"]], [("Sims2.ps2/BASLUS-21265", "sent")])
        self.assertEqual((card / "BASLUS-21265" / "save.dat").read_bytes(), b"sims")
        self.assertEqual((card / "_pcsx2_superblock").read_bytes(), b"sb")  # card created from the upload

        status, r = self.call("POST", "/api/upload", self.upload_body(host, token))
        self.assertEqual([u["status"] for u in r["units"]], ["identical"])

        changed = self.upload_body(host, token)
        changed["files"][1]["data"] = "bmV3ZXI="  # b"newer"
        changed["files"].append({"path": "BESLES-53718/data", "data": "eA==", "mtime": 1.7e12})
        status, r = self.call("POST", "/api/upload", changed)
        self.assertEqual(r["status"], "exists")
        self.assertEqual([u["status"] for u in r["units"]], ["exists", "new"])
        self.assertEqual((card / "BASLUS-21265" / "save.dat").read_bytes(), b"sims")
        self.assertFalse((card / "BESLES-53718").exists())  # nothing is sent before the answer
        status, r = self.call("POST", "/api/upload", {**changed, "overwrite": True})
        self.assertEqual([u["status"] for u in r["units"]], ["replaced", "sent"])
        self.assertEqual((card / "BASLUS-21265" / "save.dat").read_bytes(), b"newer")

    def test_upload_rejects_bad_names_and_paths(self):
        host, token = self.deck_address()
        status, r = self.call("POST", "/api/upload", self.upload_body(host, token, name="BASLUS-21265"))
        self.assertEqual(status, 400)
        self.assertIn(".ps2", r["error"])
        evil = self.upload_body(host, token)
        evil["files"][1]["path"] = "../../evil/x"
        self.assertEqual(self.call("POST", "/api/upload", evil)[0], 400)
        self.assertFalse(any(self.deck_root.parent.rglob("evil")))

    def test_folder_card_saves_sync_one_by_one(self):
        pc_card = self.pc_root / "pcsx2/memcards/Sims2.ps2"
        self.put(pc_card / "_pcsx2_superblock", b"sb")
        self.put(pc_card / "BASLUS-21265/save.dat", b"sims")
        self.put(pc_card / "BESLES-53718/save.dat", b"other")
        deck_card = self.deck_root / "pcsx2/memcards/Sims2.ps2"
        self.put(deck_card / "_pcsx2_superblock", b"deck sb")
        self.put(deck_card / "SLUS-00001/save.dat", b"deck only")
        host, token = self.deck_address()

        _, plan = self.call("POST", "/api/compare", {"host": host, "token": token})
        ops = {a["key"]: a["op"] for a in plan["actions"]}
        self.assertEqual(ops, {
            "pcsx2/foldercards/Sims2.ps2/BASLUS-21265": "push",
            "pcsx2/foldercards/Sims2.ps2/BESLES-53718": "push",
            "pcsx2/foldercards/Sims2.ps2/SLUS-00001": "pull",
        })
        decisions = [{"key": k, "op": op} for k, op in ops.items()]
        _, result = self.call("POST", "/api/sync", {"plan_id": plan["plan_id"], "decisions": decisions})
        self.assertEqual(result["errors"], [])
        self.assertEqual((deck_card / "BASLUS-21265/save.dat").read_bytes(), b"sims")
        self.assertEqual((pc_card / "SLUS-00001/save.dat").read_bytes(), b"deck only")
        self.assertEqual((deck_card / "_pcsx2_superblock").read_bytes(), b"deck sb")  # existing card kept

    def test_restore_backup(self):
        self.put(self.pc_root / "rpcs3/savedata/BLES00362/DATA", b"pc old")
        self.put(self.deck_root / "rpcs3/savedata/BLES00362/DATA", b"deck")
        self.put(self.pc_root / "pcsx2/memcards/Sims2.ps2/_pcsx2_superblock", b"sb")
        self.put(self.pc_root / "pcsx2/memcards/Sims2.ps2/BASLUS-21265/save.dat", b"pc sims")
        self.put(self.deck_root / "pcsx2/memcards/Sims2.ps2/_pcsx2_superblock", b"sb")
        self.put(self.deck_root / "pcsx2/memcards/Sims2.ps2/BASLUS-21265/save.dat", b"deck sims")
        host, token = self.deck_address()
        _, plan = self.call("POST", "/api/compare", {"host": host, "token": token})
        decisions = [{"key": a["key"], "op": "pull"} for a in plan["actions"]]
        _, result = self.call("POST", "/api/sync", {"plan_id": plan["plan_id"], "decisions": decisions})
        self.assertEqual(result["pulled"], 2, result)

        status, data = self.call("GET", "/api/backups")
        self.assertEqual(status, 200)
        by_name = {b["name"]: b for b in data["backups"]}
        self.assertEqual(set(by_name), {"BLES00362", "Sims2.ps2/BASLUS-21265"})

        # The card was removed in the meantime: the backup recreates it with its superblock.
        import shutil
        shutil.rmtree(self.pc_root / "pcsx2/memcards/Sims2.ps2")
        self.running.append("pcsx2")
        status, _ = self.call("POST", "/api/restore", {"id": by_name["Sims2.ps2/BASLUS-21265"]["id"]})
        self.assertEqual(status, 409)
        self.running.clear()
        for name in by_name:
            status, r = self.call("POST", "/api/restore", {"id": by_name[name]["id"]})
            self.assertEqual(status, 200, r)
        self.assertEqual((self.pc_root / "rpcs3/savedata/BLES00362/DATA").read_bytes(), b"pc old")
        card = self.pc_root / "pcsx2/memcards/Sims2.ps2"
        self.assertEqual((card / "BASLUS-21265/save.dat").read_bytes(), b"pc sims")
        self.assertEqual((card / "_pcsx2_superblock").read_bytes(), b"sb")

        # Restoring replaced the pulled version, which is now a backup as well.
        _, data = self.call("GET", "/api/backups")
        self.assertEqual(len(data["backups"]), 3)
        self.assertEqual(self.call("POST", "/api/restore", {"id": "../../etc/x"})[0], 404)

    def test_find_machines(self):
        host, token = self.deck_address()
        self.pc.discovery_port = self.deck.discovery.port
        self.pc.discovery_targets = ["127.0.0.1"]
        status, data = self.call("GET", "/api/discover")
        self.assertEqual(status, 200)
        [machine] = data["machines"]
        self.assertEqual(machine["machine_id"], self.deck.machine_id)
        self.assertTrue(machine["compatible"])
        self.assertEqual(machine["host"], host)
        self.assertEqual(machine["token"], "")  # never connected yet: the code is not known

        self.call("POST", "/api/compare", {"host": host, "token": token})
        _, data = self.call("GET", "/api/discover")
        self.assertEqual(data["machines"][0]["token"], token)

        self.deck.set_lan(False)
        self.assertIsNone(self.deck.discovery)

    def test_choose_folder_by_hand(self):
        app = GuiApp(self.pc_root.parent / "manual-data", running=lambda: [])
        folder = self.pc_root.parent / "cards"
        (folder / "Sims2.ps2" / "BASLUS-21265").mkdir(parents=True)
        (folder / "Sims2.ps2" / "_pcsx2_superblock").write_bytes(b"sb")
        (folder / "Mcd001.ps2").write_bytes(b"card")

        data = app.set_path("pcsx2/memcards", str(folder))
        cats = {c["key"]: c for c in data["categories"]}
        self.assertTrue(cats["pcsx2/memcards"]["custom"])
        self.assertEqual([u["name"] for u in cats["pcsx2/memcards"]["units"]], ["Mcd001.ps2"])
        self.assertEqual([u["name"] for u in cats["pcsx2/foldercards"]["units"]], ["Sims2.ps2/BASLUS-21265"])
        with self.assertRaises(Exception):
            app.set_path("pcsx2/memcards", str(folder / "missing"))
        data = app.set_path("pcsx2/foldercards", None)  # same setting as the memory card files
        card = next(c for c in data["categories"] if c["key"] == "pcsx2/memcards")
        self.assertFalse(card["custom"])

    def test_wrong_code_is_explained(self):
        host, _ = self.deck_address()
        status, body = self.call("POST", "/api/compare", {"host": host, "token": "nope"})
        self.assertEqual(status, 502)
        self.assertIn("code", body["error"])


if __name__ == "__main__":
    unittest.main()
