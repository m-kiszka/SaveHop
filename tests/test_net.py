"""Version checks against other SaveHop versions, and discovery."""

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from savehop import PROTOCOL
from savehop.net import DiscoveryResponder, RemoteClient, RemoteError, discover, discovery_info


def fake_server(status: int, body: dict) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class VersionTests(unittest.TestCase):
    def check(self, status, body, expected):
        server = fake_server(status, body)
        try:
            client = RemoteClient(f"127.0.0.1:{server.server_address[1]}", "abc", timeout=5)
            with self.assertRaises(RemoteError) as caught:
                client.info()
            self.assertIn(expected, str(caught.exception))
        finally:
            server.shutdown()
            server.server_close()

    def test_older_protocol(self):
        self.check(200, {"protocol": PROTOCOL - 1, "version": "0.1.0"}, "SaveHop 0.1.0")

    def test_old_savesync_rejecting_the_token(self):
        self.check(401, {"error": "wrong token"}, "older version")

    def test_newer_server_rejecting_the_token(self):
        self.check(401, {"error": "wrong token", "app": "savehop", "protocol": PROTOCOL + 1, "version": "9.0"},
                   "SaveHop 9.0")

    def test_same_version_wrong_token(self):
        self.check(401, {"error": "wrong token", "app": "savehop", "protocol": PROTOCOL}, "401")


class DiscoveryTests(unittest.TestCase):
    def test_responder_answers_and_never_sends_the_code(self):
        responder = DiscoveryResponder(discovery_info("m1", 12345), port=0, bind="127.0.0.1")
        try:
            [found] = discover(timeout=1.0, port=responder.port, targets=["127.0.0.1"])
        finally:
            responder.close()
        self.assertEqual((found["machine_id"], found["port"], found["address"]), ("m1", 12345, "127.0.0.1"))
        self.assertNotIn("token", found)
        self.assertEqual(discover(timeout=0.3, port=responder.port, targets=["127.0.0.1"]), [])


if __name__ == "__main__":
    unittest.main()
