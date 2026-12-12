"""Command line interface: detect, serve, sync."""

from __future__ import annotations

import argparse
import secrets
import socket
import sys

from savehop import VERSION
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
from savehop.paths import app_data_dir, detect
from savehop.plan import PREFER_CHOICES
from savehop.procs import running_emulators
from savehop.state import SyncState, machine_id
from savehop.sync import SyncOptions, run_sync
from savehop.units import SPECS, iter_categories, scan_category


def cmd_detect(args) -> int:
    det = detect()
    print(f"SaveHop {VERSION} - data folder: {app_data_dir()}\n")
    for category in iter_categories(include_optional=True):
        spec = SPECS[category]
        root = det.roots.get(category)
        if root is None:
            print(f"{spec.label}: not found")
            continue
        exists = root.is_dir()
        print(f"{spec.label}: {root}{'' if exists else '  (folder does not exist yet)'}")
        print(f"    from: {det.sources[category]}")
        if exists:
            for name, unit in scan_category(root, spec).items():
                print(f"    - {name}  ({unit.size} bytes)")
    for note in det.notes:
        print(f"note: {note}")
    running = running_emulators()
    if running:
        print(f"\nRunning now: {', '.join(running)} - close it before syncing.")
    return 0


def cmd_serve(args) -> int:
    det = detect()
    for note in det.notes:
        print(f"note: {note}")
    data_dir = app_data_dir()
    token = args.token or secrets.token_hex(3)
    server = None
    for port in range(args.port, args.port + 20):
        try:
            server = SaveHopServer((args.bind, port), token, det.roots, data_dir, machine_id(data_dir))
            break
        except OSError as exc:
            print(f"port {port} is not available ({exc}), trying the next one")
    if server is None:
        print("ERROR: no free port found")
        return 2
    server.backups.prune()
    port = server.server_address[1]
    try:
        responder = DiscoveryResponder(discovery_info(server.machine_id, port), bind=args.bind)
    except OSError as exc:
        responder = None
        print(f"note: other machines cannot find this one with `find` ({exc})")
    print(f"SaveHop {VERSION} serving on port {port}")
    for category, root in det.roots.items():
        print(f"  {SPECS[category].label}: {root}")
    hosts = local_addresses() + [f"{socket.gethostname()}.local"]
    print("\nOn the other machine run:")
    for host in hosts:
        address = host if port == DEFAULT_PORT else f"{host}:{port}"
        print(f"  python savehop.pyz sync {address} --token {token}")
    print("\nPress Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        if responder is not None:
            responder.close()
        server.server_close()
    return 0


def cmd_find(args) -> int:
    machines = discover(timeout=args.timeout)
    if not machines:
        print("No machines found. Is `serve` running there (or “Allow connections” turned on),")
        print(f"and does its firewall allow UDP port {DEFAULT_PORT}?")
        return 1
    for m in machines:
        port = m.get("port")
        address = m["address"] if port in (None, DEFAULT_PORT) else f"{m['address']}:{port}"
        print(f"  {address:<22} {m.get('hostname', '?')}  ({m.get('platform', '?')}, SaveHop {m.get('version', '?')})")
    return 0


def cmd_sync(args) -> int:
    det = detect()
    for note in det.notes:
        print(f"note: {note}")
    data_dir = app_data_dir()
    machine_id(data_dir)
    options = SyncOptions(
        categories=list(iter_categories(args.states, args.only)),
        prefer=args.prefer,
        dry_run=args.dry_run,
        assume_yes=args.yes,
        force=args.force,
    )
    try:
        result = run_sync(
            RemoteClient(args.host, args.token),
            det.roots,
            SyncState(data_dir / "state.json"),
            data_dir,
            options,
            running_emulators(),
        )
    except RemoteError as exc:
        print(f"ERROR: {exc}")
        return 2
    if result.aborted and result.aborted not in ("nothing to sync", "cancelled"):
        return 2
    return 1 if result.errors or result.conflicts else 0


def cmd_card(args) -> int:
    from pathlib import Path

    from savehop.ps2card import CardError, MemoryCard, export_to_folder_card

    try:
        with MemoryCard(Path(args.image)) as card:
            if not args.export:
                print(f"{args.image}: {'with' if card.has_ecc else 'without'} ECC")
                for save in card.saves():
                    kind = "  (PS1)" if save.kind == "ps1" else ""
                    print(f"  {save.name:<22} {save.size:>8} B  {save.title or ''}{kind}")
                return 0
            if not args.to:
                print("ERROR: --export needs --to, the folder card to copy the save into (e.g. .../memcards/Sims2.ps2)")
                return 2
            target = export_to_folder_card(card, args.export, Path(args.to))
            print(f"Copied {args.export} to {target}")
            return 0
    except (CardError, OSError) as exc:
        print(f"ERROR: {exc}")
        return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="savehop",
        description="Synchronize PCSX2 and RPCS3 saves between two machines on the local network.",
    )
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("gui", help="open the graphical interface in the browser (default)")
    p.add_argument("--port", type=int, default=0, help="port for the local page (default: any free port)")
    p.add_argument("--no-browser", action="store_true", help="only print the address, do not open a browser")
    p.set_defaults(func=cmd_gui)

    p = sub.add_parser("detect", help="show where saves were found on this machine")
    p.set_defaults(func=cmd_detect)

    p = sub.add_parser("serve", help="wait for the other machine to connect")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--bind", default="0.0.0.0", help="address to listen on (default: all)")
    p.add_argument("--token", help="session token (default: random)")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("find", help="list machines on the local network that run `serve` or allow connections")
    p.add_argument("--timeout", type=float, default=1.5, help="seconds to wait for answers")
    p.set_defaults(func=cmd_find)

    p = sub.add_parser("card", help="list the saves in a .ps2 memory card file, or copy one into a folder card")
    p.add_argument("image", help="the .ps2 file (it is only read, never changed)")
    p.add_argument("--export", metavar="SAVE", help="name of the save to copy, e.g. BASLUS-21265")
    p.add_argument("--to", metavar="FOLDER", help="folder card to copy it into; created when missing")
    p.set_defaults(func=cmd_card)

    p = sub.add_parser("sync", help="sync with a machine that runs `serve`")
    p.add_argument("host", help=f"address of the other machine, optionally host:port (default port {DEFAULT_PORT})")
    p.add_argument("--token", required=True, help="token printed by `serve`")
    p.add_argument("--prefer", choices=PREFER_CHOICES, help="how to resolve conflicts (default: skip them)")
    p.add_argument("--states", action="store_true", help="also sync PCSX2 savestates (need the same PCSX2 version)")
    p.add_argument("--only", choices=("pcsx2", "rpcs3"), help="sync one emulator only")
    p.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    p.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    p.add_argument("--force", action="store_true", help="sync even if an emulator is running")
    p.set_defaults(func=cmd_sync)
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    if args.command is None:
        args = build_parser().parse_args(["gui"])
    return args.func(args)


def cmd_gui(args) -> int:
    from savehop.gui import run_gui

    return run_gui(args.port, open_browser=not args.no_browser)
