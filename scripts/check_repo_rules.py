# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Enforce repository hygiene rules documented in CONTRIBUTING.md.

Checks:
1. All tracked non-binary files use LF line endings (no CRLF).
2. Python files stay at or below 450 lines (pre-existing longer files are
   ratcheted at their current line count so they can only shrink).
3. Core modules under src/sql_rewrite_scorecard/ import only the Python
   standard library (optional [audit] modules may import duckdb and sqlglot).
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

MAX_PYTHON_LINES = 450
CORE_PACKAGE_ROOT = "src/sql_rewrite_scorecard/"
LOCAL_PACKAGE_NAMES = frozenset({"sql_rewrite_scorecard"})
OPTIONAL_AUDIT_IMPORTS: dict[str, frozenset[str]] = {
    "src/sql_rewrite_scorecard/optimizer_audit.py": frozenset({"duckdb", "sqlglot"}),
    "src/sql_rewrite_scorecard/optimizer_engine.py": frozenset({"duckdb", "sqlglot"}),
}

# Pre-existing files above 450 lines are capped at their current count so new
# PRs cannot grow them further while refactoring brings them under 450.
LEGACY_LINE_LIMITS: dict[str, int] = {
    "benchmarks/cross_engine_3vl_ieee754_bench.py": 698,
    "src/sql_rewrite_scorecard/postgres_ddl.py": 520,
    "src/sql_rewrite_scorecard/rewrite_rules.py": 643,
    "src/sql_rewrite_scorecard/rule01_not_in.py": 471,
    "src/sql_rewrite_scorecard/rule_tautology.py": 522,
    "src/sql_rewrite_scorecard/subquery_sites.py": 506,
    "src/sql_rewrite_scorecard/tokens.py": 459,
    "tests/test_rewrite_rules.py": 670,
    "tests/test_rule01_not_in.py": 529,
    "tests/test_sqlite_oracle.py": 464,
}


def check_line_endings(root: Path, rel_paths: list[str]) -> list[str]:
    failures: list[str] = []
    for rel in rel_paths:
        full_path = root / rel
        if not full_path.is_file():
            continue
        raw = full_path.read_bytes()
        if b"\x00" in raw:
            continue
        if b"\r\n" in raw:
            failures.append(f"{rel}: uses CRLF line endings; convert to LF")
    return failures


def check_line_limits(root: Path, rel_paths: list[str]) -> list[str]:
    failures: list[str] = []
    for rel in rel_paths:
        if not rel.endswith(".py"):
            continue
        full_path = root / rel
        if not full_path.is_file():
            continue
        line_count = len(full_path.read_text(encoding="utf-8").splitlines())
        limit = LEGACY_LINE_LIMITS.get(rel, MAX_PYTHON_LINES)
        if line_count > limit:
            failures.append(f"{rel}: {line_count} lines exceeds limit of {limit} lines")
    return failures


def check_stdlib_imports(root: Path, rel_paths: list[str]) -> list[str]:
    failures: list[str] = []
    stdlib = sys.stdlib_module_names
    for rel in rel_paths:
        if not rel.startswith(CORE_PACKAGE_ROOT) or not rel.endswith(".py"):
            continue
        full_path = root / rel
        if not full_path.is_file():
            continue
        allowed = stdlib | LOCAL_PACKAGE_NAMES | OPTIONAL_AUDIT_IMPORTS.get(rel, frozenset())
        tree = ast.parse(full_path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top not in allowed:
                        failures.append(f"{rel}:{node.lineno}: non-stdlib import {alias.name!r} in core package")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if top not in allowed:
                    failures.append(f"{rel}:{node.lineno}: non-stdlib import from {node.module!r} in core package")
    return failures


def tracked_files(root: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files"],
        check=True,
        capture_output=True,
        text=True,
    )
    return [line.strip().replace("\\", "/") for line in proc.stdout.splitlines() if line.strip()]


def check_repository(root: Path) -> list[str]:
    files = tracked_files(root)
    return [
        *check_line_endings(root, files),
        *check_line_limits(root, files),
        *check_stdlib_imports(root, files),
    ]


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    failures = check_repository(root)
    if failures:
        for msg in failures:
            print(f"Repo rule check failed: {msg}", file=sys.stderr)
        return 1
    print("Repo rule checks passed (LF line endings, Python file lengths, stdlib-only core imports).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
