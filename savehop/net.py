"""HTTP transport. One machine runs `serve`, the other connects to it with `sync`.

Every request carries the session token printed by `serve`. Uploads are optimistic: the client
sends the hash it expects the server to have (X-If-Match), so nothing is overwritten if the
server's copy changed after the client looked at it.
"""

from __future__ import annotations

import hmac
import json
import platform
import socket
import threading
import time
import urllib.error
from collections import deque
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from savehop import PROTOCOL, VERSION
from savehop.procs import running_emulators
from savehop.units import (
    MISSING,
    SPECS,
    BackupSession,
    UnitInfo,
    build_manifest,
    hash_unit,
    hash_zip,
    install_unit,
    name_allowed,
    pack_unit,
    split_key,
)

TOKEN_HEADER = "X-SaveHop-Token"
DEFAULT_PORT = 28765  # below the Linux ephemeral range; 8765 was taken on a Steam Deck
MAX_UPLOAD = 1 << 30


class RemoteError(Exception):
    pass


# ---------------------------------------------------------------- server


class SaveHopServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, token: str, roots: dict[str, Path], data_dir: Path, machine_id: str):
        super().__init__(address, _Handler)
        self.token = token
        self.roots = roots
        self.machine_id = machine_id
        self.backups = BackupSession(data_dir / "backups")
        self.lock = threading.Lock()
        self.quiet = False
        self.events: deque[dict] = deque(maxlen=100)

    def add_event(self, client: str, text: str) -> None:
        self.events.append({"time": time.time(), "client": client, "text": text})

    def resolve(self, key: str) -> tuple[Path, str]:
        category, name = split_key(key)
        if category not in self.roots:
            raise LookupError(f"{category} is not configured on this machine")
        if not name_allowed(SPECS[category], name):
            raise ValueError(f"invalid unit name: {name!r}")
        return self.roots[category], name


class _Handler(BaseHTTPRequestHandler):
    server: SaveHopServer
    server_version = f"savehop/{VERSION}"

    def log_message(self, fmt, *args):
        if not self.server.quiet:
            print(f"  [{self.client_address[0]}] {fmt % args}", flush=True)

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json")

    def _authorized(self) -> bool:
        token = self.headers.get(TOKEN_HEADER, "")
        if hmac.compare_digest(token.encode(), self.server.token.encode()):
            return True
        self._json(401, {"error": "wrong token", "app": "savehop", "protocol": PROTOCOL, "version": VERSION})
        return False

    def _query(self) -> tuple[str, dict[str, str]]:
        url = urllib.parse.urlsplit(self.path)
        return url.path, {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}

    def do_GET(self):
        if not self._authorized():
            return
        path, query = self._query()
        try:
            if path == "/api/info":
                self._json(200, {
                    "protocol": PROTOCOL,
                    "version": VERSION,
                    "machine_id": self.server.machine_id,
                    "hostname": socket.gethostname(),
                    "platform": platform.system(),
                    "running": running_emulators(),
                })
            elif path == "/api/manifest":
                wanted = [c for c in query.get("categories", "").split(",") if c in SPECS]
                manifest = build_manifest(self.server.roots, wanted)
                self.server.add_event(self.client_address[0], "compared saves")
                self._json(200, {
                    "categories": {
                        c: {"root": str(self.server.roots[c]), "units": {n: u.to_json() for n, u in units.items()}}
                        for c, units in manifest.items()
                    },
                    "running": running_emulators(),
                })
            elif path == "/api/unit":
                root, name = self.server.resolve(query.get("key", ""))
                if not (root / name).exists():
                    self._json(404, {"error": "no such unit"})
                    return
                self._send(200, pack_unit(root, name), "application/zip")
                self.server.add_event(self.client_address[0], f"copied {query.get('key')} from this machine")
            else:
                self._json(404, {"error": "unknown endpoint"})
        except LookupError as exc:
            self._json(404, {"error": str(exc)})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except OSError as exc:
            self._json(500, {"error": str(exc)})

    def do_PUT(self):
        if not self._authorized():
            return
        path, query = self._query()
        if path != "/api/unit":
            self._json(404, {"error": "unknown endpoint"})
            return
        try:
            key = query.get("key", "")
            category, _ = split_key(key)
            root, name = self.server.resolve(key)
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_UPLOAD:
                self._json(413, {"error": "bad upload size"})
                return
            data = self.rfile.read(length)
            expected = self.headers.get("X-Content-Hash", "")
            if_match = self.headers.get("X-If-Match", "")
            with self.server.lock:
                current = hash_unit(root, name) if (root / name).exists() else MISSING
                if current != if_match:
                    self._json(409, {"error": "the unit changed on the server since it was scanned"})
                    return
                actual = hash_zip(data, name)
                if actual != expected:
                    self._json(400, {"error": "upload is corrupted (hash mismatch)"})
                    return
                backup = install_unit(root, name, data, self.server.backups.dir_for(category))
            self.server.add_event(self.client_address[0], f"copied {key} to this machine")
            self._json(200, {"hash": actual, "backup": str(backup) if backup else None})
        except LookupError as exc:
            self._json(404, {"error": str(exc)})
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
        except OSError as exc:
            self._json(500, {"error": str(exc)})


def local_addresses() -> list[str]:
    addresses: set[str] = set()
    try:
        # Connecting a UDP socket sends nothing; it only selects the outgoing interface.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.254.254.254", 1))
            addresses.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addresses.add(info[4][0])
    except OSError:
        pass
    return sorted(a for a in addresses if not a.startswith("127."))


# ---------------------------------------------------------------- discovery

DISCOVERY_REQUEST = b"SAVEHOP_DISCOVER_1"


class DiscoveryResponder:
    """Answers discovery broadcasts (UDP, DEFAULT_PORT) while connections are allowed.

    The answer names this machine and its TCP port; it never contains the code.
    """

    def __init__(self, info: dict, port: int = DEFAULT_PORT, bind: str = ""):
        self.info = info
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((bind, port))
        self.sock.settimeout(0.5)
        self.port = self.sock.getsockname()[1]
        self.closed = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while not self.closed:
            try:
                data, address = self.sock.recvfrom(512)
            except socket.timeout:
                continue
            except OSError:
                return  # socket closed
            if data.strip() == DISCOVERY_REQUEST:
                try:
                    self.sock.sendto(json.dumps(self.info).encode("utf-8"), address)
                except OSError:
                    pass

    def close(self) -> None:
        self.closed = True
        self.thread.join(timeout=2)
        try:
            self.sock.close()
        except OSError:
            pass


def discovery_info(machine_id: str, tcp_port: int) -> dict:
    return {
        "app": "savehop", "protocol": PROTOCOL, "version": VERSION, "machine_id": machine_id,
        "hostname": socket.gethostname(), "platform": platform.system(), "port": tcp_port,
    }


def broadcast_targets() -> list[str]:
    """The global broadcast address plus the /24 broadcast of every local address (home networks)."""
    targets = ["255.255.255.255"]
    for address in local_addresses():
        targets.append(address.rsplit(".", 1)[0] + ".255")
    return list(dict.fromkeys(targets))


def discover(timeout: float = 1.5, port: int = DEFAULT_PORT, targets: list[str] | None = None) -> list[dict]:
    """Find machines on the local network that allow connections."""
    found: dict[str, dict] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("", 0))
        for target in targets or broadcast_targets():
            try:
                sock.sendto(DISCOVERY_REQUEST, (target, port))
            except OSError:
                pass
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            sock.settimeout(remaining)
            try:
                data, address = sock.recvfrom(4096)
            except (socket.timeout, OSError):
                break
            try:
                info = json.loads(data)
            except ValueError:
                continue
            if not isinstance(info, dict) or info.get("app") != "savehop" or not info.get("machine_id"):
                continue
            info["address"] = address[0]
            found.setdefault(str(info["machine_id"]), info)
    return sorted(found.values(), key=lambda i: str(i.get("hostname", "")).lower())


def _version_mismatch(version) -> str:
    there = f"SaveHop {version}" if version else "an older version (savesync)"
    return (f"The other machine runs {there}, this one SaveHop {VERSION}. "
            "Install the same version on both machines.")


# ---------------------------------------------------------------- client


class RemoteClient:
    def __init__(self, address: str, token: str, timeout: float = 120.0):
        if "://" not in address:
            address = "http://" + address
        url = urllib.parse.urlsplit(address)
        port = url.port or DEFAULT_PORT
        self.base = f"http://{url.hostname}:{port}"
        self.token = token
        self.timeout = timeout

    def _request(self, method: str, path: str, params: dict | None = None,
                 body: bytes | None = None, headers: dict | None = None) -> bytes:
        url = self.base + path + ("?" + urllib.parse.urlencode(params) if params else "")
        request = urllib.request.Request(url, data=body, method=method)
        request.add_header(TOKEN_HEADER, self.token)
        for k, v in (headers or {}).items():
            request.add_header(k, v)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read())
            except ValueError:
                body = {}
            if exc.code == 401 and body.get("protocol") not in (None, PROTOCOL):
                raise RemoteError(_version_mismatch(body.get("version"))) from None
            if exc.code == 401 and body.get("app") != "savehop":
                raise RemoteError(_version_mismatch(None)) from None
            raise RemoteError(f"{exc.code}: {body.get('error', exc.reason)}") from None
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise RemoteError(f"cannot reach {self.base}: {reason}") from None

    def info(self) -> dict:
        info = json.loads(self._request("GET", "/api/info"))
        if info.get("protocol") != PROTOCOL:
            raise RemoteError(_version_mismatch(info.get("version")))
        return info

    def manifest(self, categories: list[str]) -> tuple[dict[str, dict[str, UnitInfo]], dict[str, str], list[str]]:
        data = json.loads(self._request("GET", "/api/manifest", {"categories": ",".join(categories)}))
        units = {
            c: {n: UnitInfo.from_json(u) for n, u in entry["units"].items()}
            for c, entry in data["categories"].items()
        }
        roots = {c: entry["root"] for c, entry in data["categories"].items()}
        return units, roots, data.get("running", [])

    def fetch_unit(self, key: str) -> bytes:
        return self._request("GET", "/api/unit", {"key": key})

    def put_unit(self, key: str, data: bytes, content_hash: str, if_match: str) -> dict:
        headers = {
            "Content-Type": "application/zip",
            "X-Content-Hash": content_hash,
            "X-If-Match": if_match,
        }
        return json.loads(self._request("PUT", "/api/unit", {"key": key}, data, headers))
