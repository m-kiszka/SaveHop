"""Browser GUI: a local web server on 127.0.0.1 that serves one page and a small JSON API.

The page can compare and sync with another machine (client side) and can turn on the LAN
server so another machine can connect (server side). The API only answers requests that carry
the random key from the URL the browser was opened with, and only on a loopback Host.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import pkgutil
import platform
import secrets
import socket
import sys
import threading
import traceback
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from savehop import PROTOCOL, VERSION
from savehop.net import (
    DEFAULT_PORT,
    DiscoveryResponder,
    RemoteClient,
    RemoteError,
    SaveHopServer,
    discover,
    discovery_info,
    local_addresses,
)
from savehop.paths import app_data_dir, detect, expand_path
from savehop.plan import CONFLICT, PULL, PUSH, Action
from savehop.procs import running_emulators
from savehop.state import SyncState, machine_id
from savehop.sync import Prepared, execute, prepare
from savehop.units import (
    MISSING,
    SPECS,
    SUPERBLOCK,
    AUX_SUPERBLOCK,
    BackupSession,
    find_backup,
    hash_zip,
    icon_sys_text,
    is_folder_card_name,
    is_valid_name,
    iter_categories,
    list_backups,
    name_allowed,
    restore_backup,
    scan_category,
    split_key,
    zip_from_files,
)

KEY_HEADER = "X-UI-Key"
EMULATOR_NAMES = {"pcsx2": "PCSX2", "rpcs3": "RPCS3"}


def load_page() -> bytes:
    data = None
    try:
        data = pkgutil.get_data("savehop", "web/index.html")
    except OSError:
        pass
    if data is None:
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
        data = (base / "savehop" / "web" / "index.html").read_bytes()
    return data


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class GuiApp:
    """State behind the GUI: settings, the optional LAN server and the last comparison."""

    def __init__(self, data_dir: Path, detector=None, running=running_emulators):
        self.config_path = data_dir / "config.json"
        self.detect = detector or (lambda: detect(config_path=self.config_path))
        self.running = running
        self.lan_bind = "0.0.0.0"
        self.serve_port = DEFAULT_PORT
        self.discovery_port = DEFAULT_PORT  # UDP
        self.discovery_targets: list[str] | None = None  # None = broadcast
        self.discovery: DiscoveryResponder | None = None
        self.discovery_note: str | None = None
        self.data_dir = data_dir
        self.machine_id = machine_id(data_dir)
        self.settings_path = data_dir / "gui.json"
        self.settings = self._load_settings()
        self.lan: SaveHopServer | None = None
        self.prepared: Prepared | None = None
        self.plan_id: str | None = None
        self.work_lock = threading.Lock()

    # ------------------------------------------------------------ settings

    def _load_settings(self) -> dict:
        try:
            settings = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            settings = {}
        settings.setdefault("last_host", "")
        settings.setdefault("last_token", "")
        settings.setdefault("states", False)
        settings.setdefault("serve_token", secrets.token_hex(3))
        if not isinstance(settings.get("peers"), dict):
            settings["peers"] = {}  # machine_id -> {host, token, hostname}: machines connected before
        settings.pop("serve_port", None)  # no longer stored: the port is DEFAULT_PORT
        return settings

    def _save_settings(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text(json.dumps(self.settings, indent=1), encoding="utf-8")

    # ------------------------------------------------------------ local machine

    def local(self) -> dict:
        det = self.detect()
        categories = []
        for category in iter_categories(include_optional=True):
            spec = SPECS[category]
            root = det.roots.get(category)
            units = scan_category(root, spec) if root else {}
            categories.append({
                "key": category,
                "emulator": category.split("/")[0],
                "emulator_name": EMULATOR_NAMES.get(category.split("/")[0], category.split("/")[0]),
                "label": spec.label,
                "optional": spec.optional,
                "root": str(root) if root else None,
                "source": det.sources.get(category),
                "custom": (spec.shares_root_with or category) in self._path_overrides(),
                "shares_root_with": spec.shares_root_with,
                "exists": bool(root and root.is_dir()),
                "units": [
                    {"name": n, "size": u.size, "mtime": u.mtime, "kind": u.kind, "titles": u.titles}
                    for n, u in units.items()
                ],
            })
        return {
            "machine": {"hostname": socket.gethostname(), "platform": platform.system(), "version": VERSION},
            "categories": categories,
            "notes": det.notes,
            "running": self.running(),
            "data_dir": str(self.data_dir),
            "settings": {k: self.settings[k] for k in ("last_host", "last_token", "states")},
        }

    def _read_config(self) -> dict:
        try:
            config = json.loads(self.config_path.read_text(encoding="utf-8"))
            return config if isinstance(config, dict) else {}
        except (OSError, ValueError):
            return {}

    def _path_overrides(self) -> dict:
        paths = self._read_config().get("paths")
        return paths if isinstance(paths, dict) else {}

    def set_path(self, category: str, raw: str | None) -> dict:
        """Choose the folder of a category by hand (stored in config.json); empty = automatic."""
        if category not in SPECS:
            raise ApiError(400, f"unknown category: {category}")
        category = SPECS[category].shares_root_with or category
        config = self._read_config()
        paths = config.get("paths") if isinstance(config.get("paths"), dict) else {}
        if raw and raw.strip():
            folder = expand_path(raw)
            if not folder.is_absolute():
                raise ApiError(400, "Enter a full path, e.g. C:\\Users\\me\\Desktop\\cards")
            if not folder.is_dir():
                raise ApiError(400, f"Folder not found: {folder}")
            paths[category] = str(folder)
        else:
            paths.pop(category, None)
        config["paths"] = paths
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(config, indent=1), encoding="utf-8")
        if self.lan is not None:
            self.lan.roots = self.detect().roots
        return self.local()

    # ------------------------------------------------------------ LAN server

    def lan_status(self) -> dict:
        running = self.lan is not None
        status = {
            "running": running,
            "port": self.serve_port,
            "default_port": DEFAULT_PORT,
            "token": self.settings["serve_token"],
            "addresses": [],
            "events": [],
            "discoverable": self.discovery is not None,
            "discovery_note": self.discovery_note if running else None,
        }
        if running:
            status["port"] = self.lan.server_address[1]
            hosts = local_addresses() + [f"{socket.gethostname()}.local"]
            status["addresses"] = hosts
            status["events"] = list(self.lan.events)[-30:]
        return status

    def set_lan(self, enable: bool, new_token: bool = False) -> dict:
        if new_token:
            self.stop_lan()
            self.settings["serve_token"] = secrets.token_hex(3)
            self._save_settings()
        if enable and self.lan is None:
            det = self.detect()
            preferred = int(self.serve_port)
            # When the port is taken (e.g. by another program), fall back to the next free one.
            candidates = [preferred] if preferred == 0 else list(range(preferred, preferred + 20))
            server, error = None, None
            for port in candidates:
                try:
                    server = SaveHopServer(
                        (self.lan_bind, port), self.settings["serve_token"], det.roots, self.data_dir, self.machine_id
                    )
                    break
                except OSError as exc:
                    error = exc
            if server is None:
                raise ApiError(409, f"cannot listen on ports {candidates[0]}-{candidates[-1]}: {error}")
            server.quiet = True
            server.backups.prune()
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.lan = server
            self._start_discovery(server.server_address[1])
            self._save_settings()
        elif not enable:
            self.stop_lan()
        return self.lan_status()

    def _start_discovery(self, tcp_port: int) -> None:
        self.discovery_note = None
        try:
            self.discovery = DiscoveryResponder(
                discovery_info(self.machine_id, tcp_port), port=self.discovery_port, bind=self.lan_bind
            )
        except OSError as exc:
            self.discovery = None
            self.discovery_note = (f"Other machines cannot find this one automatically (UDP port "
                                   f"{self.discovery_port}: {exc}). Type its address there instead.")

    def stop_lan(self) -> None:
        if self.discovery is not None:
            self.discovery.close()
            self.discovery = None
        if self.lan is not None:
            self.lan.shutdown()
            self.lan.server_close()
            self.lan = None

    # ------------------------------------------------------------ discovery

    def find_machines(self) -> dict:
        """Machines on the network that have “Allow connections” turned on."""
        try:
            found = discover(port=self.discovery_port, targets=self.discovery_targets)
        except OSError as exc:
            raise ApiError(500, f"Could not search the network: {exc}") from None
        machines = []
        for info in found:
            mid = str(info.get("machine_id"))
            if mid == self.machine_id:
                continue
            port = info.get("port")
            host = info["address"] if port in (None, DEFAULT_PORT) else f"{info['address']}:{port}"
            known = self.settings["peers"].get(mid) or {}
            machines.append({
                "machine_id": mid,
                "hostname": info.get("hostname") or info["address"],
                "platform": info.get("platform"),
                "version": info.get("version"),
                "compatible": info.get("protocol") == PROTOCOL,
                "host": host,
                "token": known.get("token") or "",
            })
        return {"machines": machines}

    def _remember_peer(self, info: dict, host: str, token: str) -> None:
        mid = info.get("machine_id")
        if not mid:
            return
        self.settings["peers"][str(mid)] = {"host": host, "token": token, "hostname": info.get("hostname", "")}
        self._save_settings()

    # ------------------------------------------------------------ backups

    @property
    def backups_root(self) -> Path:
        return self.data_dir / "backups"

    def backups(self) -> dict:
        entries = []
        for e in list_backups(self.backups_root):
            entries.append({
                "id": e.id, "session": e.session, "time": e.time, "category": e.category,
                "label": SPECS[e.category].label, "name": e.name, "size": e.info.size,
                "mtime": e.info.mtime, "kind": e.info.kind, "titles": e.info.titles,
            })
        return {"folder": str(self.backups_root), "backups": entries}

    def restore(self, entry_id: str, force: bool) -> dict:
        running = self.running()
        if running and not force:
            raise ApiError(409, f"Close {', '.join(running)} first: restoring while it runs can corrupt saves.")
        with self.work_lock:
            try:
                entry = find_backup(self.backups_root, entry_id)
            except LookupError as exc:
                raise ApiError(404, str(exc)) from None
            root = self.detect().roots.get(entry.category)
            if root is None:
                raise ApiError(409, f"{SPECS[entry.category].label}: the folder was not found on this machine.")
            session = BackupSession(self.backups_root)
            try:
                replaced = restore_backup(entry, root, session)
            except (OSError, ValueError) as exc:
                raise ApiError(500, f"Could not restore {entry.name}: {exc}") from None
            session.prune()
        return {"name": entry.name, "folder": str(root), "replaced_backup": str(replaced) if replaced else None}

    # ------------------------------------------------------------ compare / sync

    def compare(self, host: str, token: str, states: bool) -> dict:
        host, token = host.strip(), token.strip()
        if not host or not token:
            raise ApiError(400, "Enter the other machine's address and code.")
        self.settings.update(last_host=host, last_token=token, states=bool(states))
        self._save_settings()
        det = self.detect()
        with self.work_lock:
            try:
                prepared = prepare(
                    RemoteClient(host, token, timeout=30),
                    det.roots,
                    list(iter_categories(include_optional=bool(states))),
                    SyncState(self.data_dir / "state.json"),
                    self.running(),
                )
            except RemoteError as exc:
                raise ApiError(502, _friendly(str(exc))) from None
            self._remember_peer(prepared.info, host, token)
            self.prepared = prepared
            self.plan_id = uuid.uuid4().hex
        return self._plan_json(prepared)

    def _plan_json(self, prepared: Prepared) -> dict:
        def unit(u):
            return None if u is None else {"size": u.size, "mtime": u.mtime, "kind": u.kind, "titles": u.titles}

        actions = []
        for action in prepared.actions:
            category, name = split_key(action.key)
            actions.append({
                "key": action.key,
                "category": category,
                "label": SPECS[category].label,
                "name": name,
                "op": action.op,
                "reason": action.reason,
                "local": unit(action.local),
                "remote": unit(action.remote),
            })
        return {
            "plan_id": self.plan_id,
            "peer": {k: prepared.info.get(k) for k in ("hostname", "platform", "version")},
            "categories": [
                {"key": c, "label": SPECS[c].label, "local": str(prepared.local_roots[c]),
                 "remote": prepared.remote_roots[c]}
                for c in prepared.categories
            ],
            "skipped": prepared.skipped,
            "running": prepared.running,
            "actions": actions,
        }

    def sync(self, plan_id: str, decisions: list[dict], force: bool) -> dict:
        with self.work_lock:
            prepared = self.prepared
            if prepared is None or plan_id != self.plan_id:
                raise ApiError(409, "This comparison is out of date. Compare again.")
            running = sorted(set(self.running()) | set(prepared.running))
            if running and not force:
                raise ApiError(409, f"Close {', '.join(running)} first: syncing while it runs can corrupt saves.")

            by_key = {a.key: a for a in prepared.actions}
            todo: list[Action] = []
            for decision in decisions:
                action = by_key.get(str(decision.get("key")))
                op = decision.get("op")
                if action is None or op not in (PUSH, PULL):
                    raise ApiError(400, f"invalid decision: {decision}")
                if (op == PUSH and action.local is None) or (op == PULL and action.remote is None):
                    raise ApiError(400, f"nothing to copy for {action.key}")
                if action.op not in (op, CONFLICT):
                    raise ApiError(400, f"{action.key} cannot be copied in that direction")
                todo.append(Action(action.key, op, action.reason, action.local, action.remote))

            log: list[str] = []
            result = execute(prepared, todo, SyncState(self.data_dir / "state.json"), self.data_dir, log.append)
            self.prepared, self.plan_id = None, None
        return {
            "pulled": result.pulled,
            "pushed": result.pushed,
            "done": result.done,
            "errors": result.errors,
            "backup_dir": result.backup_dir,
            "peer": prepared.info.get("hostname"),
        }


UPLOAD_LIMIT = 512 << 20

UPLOAD_HINTS = {
    "pcsx2/memcards": "A PCSX2 memory card is a .ps2 file, or a folder whose name ends in .ps2 (e.g. Sims2.ps2).",
    "pcsx2/sstates": "A PCSX2 savestate is a .p2s file.",
    "rpcs3/savedata": "An RPCS3 save is one folder from savedata, e.g. BLUS30443-SAVE.",
}


def _decode_files(files, is_file: bool) -> list[tuple[str, bytes, float]]:
    """[(path inside the chosen folder, or "" for a single file, content, mtime)]"""
    if not isinstance(files, list) or not files:
        raise ApiError(400, "Choose a file or a folder first.")
    decoded = []
    for item in files:
        if not isinstance(item, dict):
            raise ApiError(400, "invalid file entry")
        inner = str(item.get("path", "")).strip("/")
        if not is_file and not inner:
            raise ApiError(400, "invalid file entry")
        try:
            content = base64.b64decode(str(item.get("data", "")), validate=True)
        except (binascii.Error, ValueError):
            raise ApiError(400, f"could not read {inner or 'the file'}") from None
        decoded.append((inner, content, float(item.get("mtime") or 0) / 1000))
    return decoded


def _upload_units(category: str, name: str, kind: str, files) -> list[tuple[str, str, bytes, list[str]]]:
    """Turn what was chosen in the browser into units: [(category, unit name, zip, titles)].

    A folder card (a folder named *.ps2) becomes one unit per save inside it, like a sync does.
    """
    if category not in UPLOAD_HINTS:
        raise ApiError(400, f"unknown save type: {category}")
    spec = SPECS[category]
    is_file = kind == "file"
    decoded = _decode_files(files, is_file)

    if category == "pcsx2/memcards" and not is_file:
        if not is_folder_card_name(name):
            raise ApiError(400, f"“{name}” is not a valid name here. {UPLOAD_HINTS[category]}")
        superblock = next((c for p, c, _ in decoded if p == SUPERBLOCK), None)
        saves: dict[str, list] = {}
        for inner, content, mtime in decoded:
            save, sep, rest = inner.partition("/")
            if sep and rest and is_valid_name(save):
                saves.setdefault(save, []).append((f"{name}/{save}/{rest}", content, mtime))
        if not saves:
            raise ApiError(400, f"{name} has no saves in it. A folder card holds one folder per save.")
        units = []
        for save, entries in sorted(saves.items()):
            if superblock is not None:
                entries = entries + [(AUX_SUPERBLOCK, superblock, 0.0)]
            icon = next((c for p, c, _ in entries if p == f"{name}/{save}/icon.sys"), None)
            title = icon_sys_text(icon) if icon else None
            units.append(("pcsx2/foldercards", f"{name}/{save}", zip_from_files(entries), [title] if title else []))
        return units

    if not name_allowed(spec, name):
        raise ApiError(400, f"“{name}” is not a valid name here. {UPLOAD_HINTS[category]}")
    if is_file and (len(decoded) != 1 or not spec.allow_files) or not is_file and not spec.allow_dirs:
        raise ApiError(400, UPLOAD_HINTS[category])
    entries = [(name if is_file else f"{name}/{inner}", content, mtime) for inner, content, mtime in decoded]
    return [(category, name, zip_from_files(entries), [])]


def _upload_unit(app: "GuiApp", body: dict) -> dict:
    """Send a save chosen in the browser to the other machine, without syncing anything else.

    Nothing is replaced unless `overwrite` is set: the answer lists what already exists there.
    """
    name = str(body.get("name", "")).strip()
    units = _upload_units(str(body.get("category", "")), name, str(body.get("kind", "")), body.get("files"))
    try:
        digests = [hash_zip(data, unit_name) for _, unit_name, data, _ in units]
    except ValueError as exc:
        raise ApiError(400, str(exc)) from None

    host, token = str(body.get("host", "")).strip(), str(body.get("token", "")).strip()
    if not host or not token:
        raise ApiError(400, "Enter the other machine's address and code in “Sync with another machine”.")
    client = RemoteClient(host, token, timeout=120)
    categories = sorted({c for c, _, _, _ in units})
    try:
        info = client.info()
        remote_units, remote_roots, running = client.manifest(categories)
        peer = info.get("hostname", "the other machine")
        missing = [c for c in categories if c not in remote_roots]
        if missing:
            raise ApiError(409, f"{SPECS[missing[0]].label}: the folder was not found on {peer}.")
        if running and not body.get("force"):
            raise ApiError(409, f"Close {', '.join(running)} on {peer} first: it may have its saves open.")
        app._remember_peer(info, host, token)

        results = []
        for (category, unit_name, data, titles), digest in zip(units, digests):
            current = remote_units.get(category, {}).get(unit_name)
            entry = {"name": unit_name, "titles": titles, "current": current, "data": data,
                     "digest": digest, "category": category}
            if current is None:
                entry["status"] = "new"
            elif current.hash == digest:
                entry["status"] = "identical"
            else:
                entry["status"] = "exists"
            results.append(entry)

        if not body.get("overwrite") and any(r["status"] == "exists" for r in results):
            status = "exists"  # ask first; send nothing yet
        else:
            status = "done"
            for r in results:
                if r["status"] == "identical":
                    continue
                current = r["current"]
                client.put_unit(f"{r['category']}/{r['name']}", r["data"], r["digest"],
                                current.hash if current else MISSING)
                r["status"] = "replaced" if current else "sent"
    except RemoteError as exc:
        raise ApiError(502, _friendly(str(exc))) from None

    def public(r: dict) -> dict:
        current = r["current"]
        out = {"name": r["name"], "status": r["status"], "titles": r["titles"] or (current.titles if current else [])}
        if r["status"] == "exists":
            out["remote"] = {"mtime": current.mtime, "size": current.size, "titles": current.titles}
        return out

    return {
        "peer": peer,
        "folder": remote_roots[categories[0]],
        "status": status,
        "units": [public(r) for r in results],
    }


def _friendly(message: str) -> str:
    if message.startswith("401"):
        return "The other machine rejected the code. Check the code shown in its “Allow connections” panel."
    if "cannot reach" in message:
        return (f"{message}. Is “Allow connections” turned on there, and are both machines "
                "on the same network?")
    return message


class GuiServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, app: GuiApp, key: str):
        super().__init__(("127.0.0.1", port), _GuiHandler)
        self.app = app
        self.key = key
        self.page = load_page()


class _GuiHandler(BaseHTTPRequestHandler):
    server: GuiServer
    server_version = f"savehop-gui/{VERSION}"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj).encode("utf-8"), "application/json")

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
        return host in ("127.0.0.1", "localhost", "::1")

    def _api_ok(self) -> bool:
        if not self._host_ok():
            self._json(403, {"error": "forbidden host"})
            return False
        key = self.headers.get(KEY_HEADER, "")
        if not hmac.compare_digest(key.encode(), self.server.key.encode()):
            self._json(403, {"error": "This page is out of date. Open the link printed by savehop again."})
            return False
        return True

    def _body(self, limit: int = 1 << 20) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > limit:
            raise ApiError(413, "request too large")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw)
        except ValueError:
            raise ApiError(400, "invalid JSON") from None
        if not isinstance(data, dict):
            raise ApiError(400, "invalid JSON")
        return data

    def _dispatch(self, method: str) -> None:
        path = urllib.parse.urlsplit(self.path).path
        if method == "GET" and path in ("/", "/index.html"):
            if not self._host_ok():
                self._json(403, {"error": "forbidden host"})
                return
            self._send(200, self.server.page, "text/html; charset=utf-8")
            return
        if not path.startswith("/api/"):
            self._json(404, {"error": "not found"})
            return
        if not self._api_ok():
            return
        app = self.server.app
        try:
            if method == "GET" and path == "/api/local":
                self._json(200, app.local())
            elif method == "GET" and path == "/api/lan":
                self._json(200, app.lan_status())
            elif method == "POST" and path == "/api/lan":
                body = self._body()
                self._json(200, app.set_lan(bool(body.get("enable")), bool(body.get("new_token"))))
            elif method == "GET" and path == "/api/discover":
                self._json(200, app.find_machines())
            elif method == "GET" and path == "/api/backups":
                self._json(200, app.backups())
            elif method == "POST" and path == "/api/restore":
                body = self._body()
                self._json(200, app.restore(str(body.get("id", "")), bool(body.get("force"))))
            elif method == "POST" and path == "/api/upload":
                self._json(200, _upload_unit(app, self._body(UPLOAD_LIMIT)))
            elif method == "POST" and path == "/api/path":
                body = self._body()
                self._json(200, app.set_path(str(body.get("category", "")), body.get("path") or None))
            elif method == "POST" and path == "/api/compare":
                body = self._body()
                self._json(200, app.compare(str(body.get("host", "")), str(body.get("token", "")),
                                            bool(body.get("states"))))
            elif method == "POST" and path == "/api/sync":
                body = self._body()
                decisions = body.get("decisions")
                if not isinstance(decisions, list):
                    raise ApiError(400, "decisions must be a list")
                self._json(200, app.sync(str(body.get("plan_id", "")), decisions, bool(body.get("force"))))
            elif method == "POST" and path == "/api/quit":
                self._json(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self._json(404, {"error": "not found"})
        except ApiError as exc:
            self._json(exc.status, {"error": str(exc)})
        except Exception as exc:  # report unexpected failures to the page instead of hanging it
            traceback.print_exc()
            self._json(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")


def run_gui(port: int = 0, open_browser: bool = True) -> int:
    app = GuiApp(app_data_dir())
    key = secrets.token_urlsafe(16)
    server = GuiServer(port, app, key)
    url = f"http://127.0.0.1:{server.server_address[1]}/#key={key}"
    print(f"SaveHop {VERSION} is running.")
    print(f"Open this address in your browser if it did not open by itself:\n\n  {url}\n")
    print("Keep this window open while you use SaveHop. Close it (or press Ctrl+C) to quit.", flush=True)
    if open_browser:
        threading.Timer(0.3, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop_lan()
        server.server_close()
    print("SaveHop stopped.")
    return 0
