# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 14 checks for splitting SUM(a + b) into SUM(a) + SUM(b) (issue #24)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from schema_gate import scan_sql_text

from tests._helpers import load_db, run_cli


class TestRule14Addition(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = load_db(
            [
                "CREATE TABLE t (a INT NOT NULL, b INT);",
                "CREATE TABLE s (a INT NOT NULL, b INT NOT NULL);",
            ]
        )
        self.addCleanup(self.conn.close)

    def test_split_checks_both_operands_once(self) -> None:
        for expr in ("a + b", "b + a"):
            with self.subTest(expr=expr):
                findings = scan_sql_text(self.conn, f"SELECT SUM({expr}) FROM t")
                self.assertEqual([(f.rule, f.allowed) for f in findings], [("rule14", False)])
                self.assertIn("t.b is nullable", findings[0].reason)
        self.assertEqual(scan_sql_text(self.conn, "SELECT SUM(a) + SUM(b) FROM t", rules="rule14"), [])

    def test_window_sum_checks_inner_aggregate(self) -> None:
        for table, allowed in (("t", False), ("s", True)):
            with self.subTest(table=table):
                sql = f"SELECT SUM(SUM(a + b)) OVER () FROM {table}"
                findings = scan_sql_text(self.conn, sql, rules="rule14")
                self.assertEqual([f.allowed for f in findings], [allowed])
                self.assertIn(f"SUM({table}.a) + SUM({table}.b)", findings[0].reason)

    def test_end_column_does_not_close_a_case_expression(self) -> None:
        self.conn.execute("CREATE TABLE periods (end INT NOT NULL, offset_days INT)")
        for column in ("end", "(periods.end)"):
            with self.subTest(column=column):
                sql = f"SELECT SUM({column} + offset_days) FROM periods"
                findings = scan_sql_text(self.conn, sql, rules="rule14")
                self.assertEqual([f.allowed for f in findings], [False])
                self.assertIn("periods.offset_days is nullable", findings[0].reason)
        sql = "SELECT SUM(CASE WHEN a > 0 THEN a + b END) FROM t"
        self.assertEqual(scan_sql_text(self.conn, sql, rules="rule14"), [])

    def test_null_extended_and_unverified_operands_blocked(self) -> None:
        for sql, reason in (
            ("SELECT SUM(t.a + s.b) FROM t LEFT JOIN s ON t.a = s.a", "outer join"),
            ("WITH c AS (SELECT a, b FROM s) SELECT SUM(c.a + c.b) FROM c", "projection nullability"),
            ("SELECT SUM(d.a + d.b) FROM (SELECT a, b FROM s) AS d", "projection nullability"),
        ):
            with self.subTest(sql=sql):
                findings = scan_sql_text(self.conn, sql, rules="rule14")
                self.assertEqual([f.allowed for f in findings], [False])
                self.assertIn(reason, findings[0].reason)

    def test_scalar_subquery_scanned_in_its_own_scope(self) -> None:
        sql = "SELECT SUM((SELECT SUM(a + b) FROM s)), SUM(ALL (SELECT a + b FROM s LIMIT 1)) FROM t"
        findings = scan_sql_text(self.conn, sql, rules="rule14")
        self.assertEqual([(f.outer_column, f.allowed) for f in findings], [("s.a + s.b", True)])

        sql = "SELECT SUM(a + (SELECT a + b FROM s LIMIT 1)) FROM t"
        findings = scan_sql_text(self.conn, sql, rules="rule14")
        self.assertEqual([f.allowed for f in findings], [False])
        self.assertIn("SUM(t.a) + SUM((SELECT a + b FROM s LIMIT 1))", findings[0].reason)

    def test_cli_rules_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            schema = Path(tmp) / "schema.sql"
            schema.write_text("CREATE TABLE t (a INT NOT NULL, b INT);", encoding="utf-8")
            args = ["--schema", str(schema), "--query", "SELECT SUM(a + b) FROM t", "--json"]
            code, out, err = run_cli([*args, "--rules", "rule14"])
            self.assertEqual((code, err), (1, ""))
            report = json.loads(out)
            self.assertEqual((report["checked_count"], report["blocked_count"]), (1, 1))
            self.assertEqual(report["findings"][0]["rule"], "rule14")

            code, out, err = run_cli([*args, "--rules", "rule02"])
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out)["findings"], [])
