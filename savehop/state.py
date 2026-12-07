"""Persistent data: this machine's id and the sync history (last synced hash per unit, per peer)."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path


def machine_id(data_dir: Path) -> str:
    path = data_dir / "machine_id"
    try:
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    except OSError:
        pass
    value = uuid.uuid4().hex
    data_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")
    return value


class SyncState:
    """Maps peer machine id -> unit key -> hash both sides had after the last successful sync."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("peers", {})

    def base(self, peer: str) -> dict[str, str]:
        return dict(self.data["peers"].get(peer, {}))

    def set(self, peer: str, key: str, digest: str) -> None:
        self.data["peers"].setdefault(peer, {})[key] = digest

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)
