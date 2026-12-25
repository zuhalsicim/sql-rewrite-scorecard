# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""The playground runs the package unchanged and gives the answers its examples promise."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "CREATE TABLE a (x INTEGER NOT NULL);\nCREATE TABLE b (y INTEGER{});"
QUERY = "SELECT x FROM a WHERE x NOT IN (SELECT y FROM b);"


class PlaygroundTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.site = Path(folder.name)
        subprocess.run([sys.executable, str(ROOT / "scripts" / "build_playground.py"), str(cls.site)], check=True)

    def ask(self, schema: str, dialect: str, queries: str) -> dict[str, object]:
        """Run the check from the packed archive alone, as the browser does."""
        code = "import sys; sys.path.insert(0, sys.argv[1]); from check import check; print(check(*sys.argv[2:]))"
        command = [sys.executable, "-I", "-c", code, str(self.site / "package.zip"), schema, dialect, queries]
        done = subprocess.run(command, check=True, capture_output=True, text=True, encoding="utf-8")
        return json.loads(done.stdout)

    def test_nullable_column_is_blocked(self) -> None:
        report = self.ask(SCHEMA.format(""), "sqlite", QUERY)
        self.assertEqual((report["checked_count"], report["blocked_count"]), (1, 1))

    def test_not_null_column_is_allowed(self) -> None:
        for dialect in ("sqlite", "postgres"):
            with self.subTest(dialect=dialect):
                report = self.ask(SCHEMA.format(" NOT NULL"), dialect, QUERY)
                self.assertEqual((report["checked_count"], report["blocked_count"]), (1, 0))

    def test_broken_schema_names_no_temporary_file(self) -> None:
        report = self.ask("CREATE TABLE a (", "sqlite", QUERY)
        self.assertIn("the schema", str(report["error"]))
        self.assertNotIn("schema.sql", str(report["error"]))

    def test_condition_inside_many_parentheses(self) -> None:
        query = f"SELECT id FROM a WHERE {'(' * 300}x NOT IN (SELECT x FROM a){')' * 300}"
        report = self.ask("CREATE TABLE a (id INTEGER NOT NULL, x INTEGER);", "sqlite", query)
        self.assertEqual((report["checked_count"], report["blocked_count"]), (1, 1))

    def test_page_finds_all_its_files(self) -> None:
        names = sorted(path.name for path in self.site.iterdir())
        page = ["app.js", "examples.js", "icon.svg", "index.html"]
        self.assertEqual(names, [*page, "package.zip", "preview.jpg", "style.css", "worker.js"])


if __name__ == "__main__":
    unittest.main()
