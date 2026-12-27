# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for scripts/check_repo_rules.py."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts import check_repo_rules

REPO_ROOT = Path(__file__).resolve().parents[1]


class RepoRulesTests(unittest.TestCase):
    def test_repository_passes_all_rules(self) -> None:
        self.assertEqual(check_repo_rules.check_repository(REPO_ROOT), [])

    def test_detects_crlf_line_endings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sample.py").write_bytes(b"x = 1\r\n")
            failures = check_repo_rules.check_line_endings(root, ["sample.py"])
            self.assertEqual(len(failures), 1)
            self.assertIn("CRLF", failures[0])

    def test_detects_python_file_over_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "too_long.py").write_text("x = 1\n" * 451, encoding="utf-8")
            failures = check_repo_rules.check_line_limits(root, ["too_long.py"])
            self.assertEqual(len(failures), 1)
            self.assertIn("451 lines", failures[0])

    def test_detects_non_stdlib_import_in_core_package(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "src" / "sql_rewrite_scorecard"
            pkg.mkdir(parents=True)
            (pkg / "bad_mod.py").write_text("import requests\n", encoding="utf-8")
            (pkg / "optimizer_audit.py").write_text("import duckdb\nimport sqlglot\n", encoding="utf-8")
            failures = check_repo_rules.check_stdlib_imports(
                root,
                [
                    "src/sql_rewrite_scorecard/bad_mod.py",
                    "src/sql_rewrite_scorecard/optimizer_audit.py",
                ],
            )
            self.assertEqual(len(failures), 1)
            self.assertIn("requests", failures[0])


if __name__ == "__main__":
    unittest.main()
