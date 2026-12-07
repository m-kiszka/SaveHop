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
    return det


class GuiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        self.pc_root, self.deck_root = tmp / "pc", tmp / "deck"
        self.running = []
        self.deck = GuiApp(tmp / "deck-data", lambda: detection(self.deck_root), lambda: self.running)
        self.deck.serve_port = 0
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
        self.assertEqual([c["key"] for c in data["categories"]], ["pcsx2/memcards", "pcsx2/sstates", "rpcs3/savedata"])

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
        self.assertEqual((status, r["status"]), (200, "sent"), r)
        self.assertEqual((card / "BASLUS-21265" / "save.dat").read_bytes(), b"sims")

        status, r = self.call("POST", "/api/upload", self.upload_body(host, token))
        self.assertEqual(r["status"], "identical")

        changed = self.upload_body(host, token)
        changed["files"][1]["data"] = "bmV3ZXI="  # b"newer"
        status, r = self.call("POST", "/api/upload", changed)
        self.assertEqual(r["status"], "exists")
        self.assertEqual((card / "BASLUS-21265" / "save.dat").read_bytes(), b"sims")
        status, r = self.call("POST", "/api/upload", {**changed, "overwrite": True})
        self.assertEqual(r["status"], "replaced")
        self.assertEqual((card / "BASLUS-21265" / "save.dat").read_bytes(), b"newer")

    def test_upload_rejects_bad_names_and_paths(self):
        host, token = self.deck_address()
        status, r = self.call("POST", "/api/upload", self.upload_body(host, token, name="BASLUS-21265"))
        self.assertEqual(status, 400)
        self.assertIn(".ps2", r["error"])
        evil = self.upload_body(host, token)
        evil["files"][0]["path"] = "../../evil"
        self.assertEqual(self.call("POST", "/api/upload", evil)[0], 400)
        self.assertFalse(any(self.deck_root.parent.rglob("evil")))

    def test_choose_folder_by_hand(self):
        app = GuiApp(self.pc_root.parent / "manual-data", running=lambda: [])
        folder = self.pc_root.parent / "cards"
        (folder / "Sims2.ps2").mkdir(parents=True)
        (folder / "Sims2.ps2" / "_pcsx2_superblock").write_bytes(b"sb")

        data = app.set_path("pcsx2/memcards", str(folder))
        card = next(c for c in data["categories"] if c["key"] == "pcsx2/memcards")
        self.assertTrue(card["custom"])
        self.assertEqual([u["name"] for u in card["units"]], ["Sims2.ps2"])
        with self.assertRaises(Exception):
            app.set_path("pcsx2/memcards", str(folder / "missing"))
        data = app.set_path("pcsx2/memcards", None)
        card = next(c for c in data["categories"] if c["key"] == "pcsx2/memcards")
        self.assertFalse(card["custom"])

    def test_wrong_code_is_explained(self):
        host, _ = self.deck_address()
        status, body = self.call("POST", "/api/compare", {"host": host, "token": "nope"})
        self.assertEqual(status, 502)
        self.assertIn("code", body["error"])


if __name__ == "__main__":
    unittest.main()
