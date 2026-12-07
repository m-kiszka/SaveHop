"""Sync logic shared by the CLI and the GUI: prepare (compare both machines) and execute a plan."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from savehop.net import RemoteClient, RemoteError
from savehop.plan import CONFLICT, PULL, PUSH, SAME, Action, make_plan
from savehop.state import SyncState
from savehop.units import MISSING, SPECS, BackupSession, build_manifest, hash_unit, hash_zip, install_unit, pack_unit, split_key


@dataclass
class SyncOptions:
    categories: list[str]
    prefer: str | None = None
    dry_run: bool = False
    assume_yes: bool = False
    force: bool = False


@dataclass
class Prepared:
    """Result of comparing this machine with a peer. Executing it is safe even if it is stale:
    every copy re-checks the hashes it was planned with."""

    client: RemoteClient
    info: dict
    peer: str
    categories: list[str]
    local_roots: dict[str, Path]
    remote_roots: dict[str, str]
    skipped: list[str]
    actions: list[Action]
    running: list[str]


@dataclass
class SyncResult:
    pushed: int = 0
    pulled: int = 0
    same: int = 0
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    done: list[str] = field(default_factory=list)
    backup_dir: str | None = None
    aborted: str | None = None


ARROWS = {PUSH: "-> push", PULL: "<- pull", CONFLICT: "!! conflict", SAME: "== same"}


def _flatten(manifest) -> dict:
    return {f"{c}/{n}": u for c, units in manifest.items() for n, u in units.items()}


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB"):
        if value < 1024:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def prepare(
    client: RemoteClient,
    roots: dict[str, Path],
    categories: list[str],
    state: SyncState,
    local_running: list[str],
    prefer: str | None = None,
) -> Prepared:
    info = client.info()
    peer = info["machine_id"]
    remote_manifest, remote_roots, remote_running = client.manifest(categories)

    usable, skipped = [], []
    for category in categories:
        label = SPECS[category].label
        if category not in roots:
            skipped.append(f"{label}: not found on this machine")
        elif category not in remote_roots:
            skipped.append(f"{label}: not found on {info['hostname']}")
        else:
            usable.append(category)

    local = _flatten(build_manifest(roots, usable))
    remote = _flatten({c: remote_manifest.get(c, {}) for c in usable})
    actions = make_plan(local, remote, state.base(peer), prefer)
    for action in actions:
        if action.op == SAME:
            state.set(peer, action.key, action.local.hash)
    state.save()
    return Prepared(
        client=client,
        info=info,
        peer=peer,
        categories=usable,
        local_roots={c: roots[c] for c in usable},
        remote_roots={c: remote_roots[c] for c in usable},
        skipped=skipped,
        actions=actions,
        running=sorted(set(local_running) | set(remote_running)),
    )


def execute(
    prepared: Prepared,
    actions: list[Action],
    state: SyncState,
    data_dir: Path,
    out: Callable[[str], None] = print,
) -> SyncResult:
    """Run push/pull actions. Conflicts must have been turned into push or pull by the caller."""
    result = SyncResult()
    backups = BackupSession(data_dir / "backups")
    for action in actions:
        try:
            if action.op == PULL:
                _pull(prepared.client, prepared.local_roots, backups, action)
                result.pulled += 1
            elif action.op == PUSH:
                _push(prepared.client, prepared.local_roots, action)
                result.pushed += 1
            else:
                continue
            state.set(prepared.peer, action.key, (action.remote if action.op == PULL else action.local).hash)
            state.save()
            result.done.append(action.key)
            out(f"  ok   {action.key}")
        except (RemoteError, OSError, ValueError) as exc:
            result.errors.append(f"{action.key}: {exc}")
            out(f"  FAIL {action.key}: {exc}")
    backups.prune()
    if backups.used:
        result.backup_dir = str(backups.path)
    return result


def run_sync(
    client: RemoteClient,
    roots: dict[str, Path],
    state: SyncState,
    data_dir: Path,
    options: SyncOptions,
    local_running: list[str],
    out: Callable[[str], None] = print,
    confirm: Callable[[str], bool] = lambda prompt: input(prompt).strip().lower() in ("y", "yes"),
) -> SyncResult:
    """The CLI flow: compare, print the plan, confirm, execute."""
    prepared = prepare(client, roots, options.categories, state, local_running, options.prefer)
    info = prepared.info
    out(f"Connected to {info['hostname']} ({info['platform']}, savehop {info['version']})")

    result = SyncResult()
    if prepared.running and not options.force:
        result.aborted = f"close the emulator first: {', '.join(prepared.running)} is running (use --force to ignore)"
        out("ERROR: " + result.aborted)
        return result
    for message in prepared.skipped:
        out(f"  skip {message}")
    for category in prepared.categories:
        out(f"  {SPECS[category].label}:\n      here:  {prepared.local_roots[category]}"
            f"\n      there: {prepared.remote_roots[category]}")
    if not prepared.categories:
        result.aborted = "nothing to sync"
        out(result.aborted)
        return result

    todo = [a for a in prepared.actions if a.op in (PUSH, PULL)]
    conflicts = [a for a in prepared.actions if a.op == CONFLICT]
    result.same = sum(1 for a in prepared.actions if a.op == SAME)
    result.conflicts = [a.key for a in conflicts]
    out("")
    for action in todo + conflicts:
        unit = action.local if action.op == PUSH else action.remote
        size = f" [{human_size(unit.size)}]" if unit and action.op != CONFLICT else ""
        out(f"  {ARROWS[action.op]:<12} {action.key}{size}  ({action.reason})")
    out(f"\n  {len(todo)} to copy, {len(conflicts)} conflict(s), {result.same} already in sync")
    if conflicts:
        out("  Conflicts are skipped. Re-run with --prefer newer|local|remote to resolve them.")

    if not todo or options.dry_run:
        if options.dry_run:
            out("  Dry run: nothing was changed.")
        return result
    if not options.assume_yes and not confirm("\nProceed? [y/N] "):
        result.aborted = "cancelled"
        out("Cancelled.")
        return result

    executed = execute(prepared, todo, state, data_dir, out)
    result.pushed, result.pulled, result.errors = executed.pushed, executed.pulled, executed.errors
    result.done, result.backup_dir = executed.done, executed.backup_dir
    out(f"\nDone: {result.pulled} pulled, {result.pushed} pushed, {len(result.errors)} failed.")
    if result.backup_dir:
        out(f"Previous versions of replaced local saves: {result.backup_dir}")
    if result.pushed:
        out(f"Previous versions of replaced saves on {info['hostname']} are in its savehop backups folder.")
    return result


def _pull(client: RemoteClient, roots: dict[str, Path], backups: BackupSession, action: Action) -> None:
    category, name = split_key(action.key)
    root = roots[category]
    data = client.fetch_unit(action.key)
    if hash_zip(data, name) != action.remote.hash:
        raise ValueError("the save changed on the other machine since the comparison; compare again")
    current = hash_unit(root, name) if (root / name).exists() else MISSING
    if current != (action.local.hash if action.local else MISSING):
        raise ValueError("the local save changed since the comparison; compare again")
    install_unit(root, name, data, backups.dir_for(category))


def _push(client: RemoteClient, roots: dict[str, Path], action: Action) -> None:
    category, name = split_key(action.key)
    data = pack_unit(roots[category], name)
    digest = hash_zip(data, name)
    if digest != action.local.hash:
        raise ValueError("the local save changed since the comparison; compare again")
    client.put_unit(action.key, data, digest, action.remote.hash if action.remote else MISSING)
