# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Write the playground page to a folder, with the package it runs packed next to it."""

from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "playground"
PACKAGE = ROOT / "src" / "sql_rewrite_scorecard"


def build(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for source in sorted(PAGE.iterdir()):
        if source.suffix in {".css", ".html", ".jpg", ".js", ".svg"}:
            shutil.copyfile(source, target / source.name)
    with zipfile.ZipFile(target / "package.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(PAGE / "check.py", "check.py")
        for module in sorted(PACKAGE.glob("*.py")):
            archive.write(module, f"{PACKAGE.name}/{module.name}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/build_playground.py <folder>")
    build(Path(sys.argv[1]))
