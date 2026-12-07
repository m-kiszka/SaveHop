"""Build dist/savehop.pyz: one file that runs with plain `python3 savehop.pyz` (Windows or SteamOS)."""

import shutil
import tempfile
import zipapp
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> None:
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp)
        shutil.copytree(ROOT / "savehop", staging / "savehop", ignore=shutil.ignore_patterns("__pycache__"))
        (staging / "__main__.py").write_text("from savehop.cli import main\n\nraise SystemExit(main())\n")
        target = dist / "savehop.pyz"
        zipapp.create_archive(staging, target, interpreter="/usr/bin/env python3", compressed=True)
    print(f"Built {target}")


if __name__ == "__main__":
    main()
