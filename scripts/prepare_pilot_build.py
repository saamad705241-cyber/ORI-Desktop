"""Export tracked ORI files to a fresh QA directory without local credentials."""
from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = ("core/pilot.py", "actions/desktop_pilot.py", "core/pilot_panel.py", "core/pilot_windows.py",
         "core/licenses/OpenUltron-NOTICE.txt", "core/licenses/OpenUltron-LICENSE.txt")


def prepare(destination: Path) -> Path:
    destination = destination.resolve()
    if destination.exists() or destination.is_relative_to(ROOT):
        raise ValueError("Choose an unused directory outside the checkout.")
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        root = Path(tmp) / "ORI"
        for name in tracked:
            if not name or name == "ORI365_SAFE.zip" or name.startswith(("config/certs/", "logs/")):
                continue
            path = ROOT / name
            if path.is_symlink() or path.name == "api_keys.json" or path.suffix in {".key", ".pem"}:
                raise ValueError("Refusing to stage a symlink or credentials.")
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        for name in FILES:
            if not (root / name).is_file():
                raise RuntimeError(f"Missing {name}")
        root.rename(destination)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    print(prepare(parser.parse_args().destination))
