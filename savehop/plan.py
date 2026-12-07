"""Three-way comparison of local units, remote units and the last synced state."""

from __future__ import annotations

from dataclasses import dataclass

from savehop.units import UnitInfo

SAME = "same"
PUSH = "push"
PULL = "pull"
CONFLICT = "conflict"

PREFER_CHOICES = ("newer", "local", "remote")
MTIME_TOLERANCE = 2.0  # zip timestamps have a 2 second resolution


@dataclass
class Action:
    key: str
    op: str
    reason: str
    local: UnitInfo | None
    remote: UnitInfo | None


def _resolve(local: UnitInfo, remote: UnitInfo, prefer: str | None) -> tuple[str, str]:
    if prefer == "local":
        return PUSH, "--prefer local"
    if prefer == "remote":
        return PULL, "--prefer remote"
    if prefer == "newer":
        if local.mtime > remote.mtime + MTIME_TOLERANCE:
            return PUSH, "--prefer newer (local is newer)"
        if remote.mtime > local.mtime + MTIME_TOLERANCE:
            return PULL, "--prefer newer (remote is newer)"
        return CONFLICT, "same modification time, cannot pick the newer one"
    return CONFLICT, ""


def make_plan(
    local: dict[str, UnitInfo],
    remote: dict[str, UnitInfo],
    base: dict[str, str],
    prefer: str | None = None,
) -> list[Action]:
    actions: list[Action] = []
    for key in sorted(set(local) | set(remote)):
        mine, theirs, last = local.get(key), remote.get(key), base.get(key)
        if mine and theirs and mine.hash == theirs.hash:
            op, reason = SAME, "identical"
        elif theirs is None:
            op, reason = PUSH, "only here"
        elif mine is None:
            op, reason = PULL, "only on the other machine"
        elif last == mine.hash:
            op, reason = PULL, "changed on the other machine"
        elif last == theirs.hash:
            op, reason = PUSH, "changed here"
        else:
            why = "changed on both machines" if last else "different, never synced before"
            op, how = _resolve(mine, theirs, prefer)
            reason = f"{why}; {how}" if how else why
        actions.append(Action(key, op, reason, mine, theirs))
    return actions
