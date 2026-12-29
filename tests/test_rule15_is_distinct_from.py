# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for Rule 15 (IS DISTINCT FROM / SQLite IS and IS NOT) in HAVING and CASE WHEN."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

from tests._helpers import fetch_rows, load_db, multi_rule_schema_conn


class TestRule15HavingAndCaseWhen(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = multi_rule_schema_conn()

    def tearDown(self) -> None:
        self.conn.close()

    def test_having_nullable_blocked(self) -> None:
        for predicate, op in (
            ("r.opt IS NOT r.y", "IS NOT"),
            ("r.opt IS r.y", "IS"),
            ("r.y IS NOT r.opt", "IS NOT"),
            ("r.y IS r.opt", "IS"),
        ):
            sql = f"SELECT r.opt, r.y FROM r GROUP BY r.opt, r.y HAVING {predicate}"
            with self.subTest(predicate=predicate):
                findings = scan_sql_text(self.conn, sql, rules="rule15")
                self.assertEqual(len(findings), 1)
                self.assertFalse(findings[0].allowed)
                self.assertEqual(findings[0].rule, "rule15")
                self.assertEqual(findings[0].display_operator, op)
                self.assertIn("nullable", findings[0].reason.lower())

    def test_having_not_null_allowed(self) -> None:
        for predicate, op, display in (
            ("m.id IS NOT m.x", "IS NOT", "m.id IS NOT m.x"),
            ("m.id IS m.x", "IS", "m.id IS m.x"),
        ):
            sql = f"SELECT m.id, m.x FROM m GROUP BY m.id, m.x HAVING {predicate}"
            with self.subTest(predicate=predicate):
                findings = scan_sql_text(self.conn, sql, rules="rule15")
                self.assertEqual(len(findings), 1)
                self.assertTrue(findings[0].allowed)
                self.assertEqual(findings[0].rule, "rule15")
                self.assertEqual(findings[0].display_operator, op)
                self.assertEqual(findings[0].display_expression(), display)

    def test_case_when_nullable_blocked(self) -> None:
        for predicate, op in (
            ("r.opt IS NOT r.y", "IS NOT"),
            ("r.opt IS r.y", "IS"),
            ("r.y IS NOT r.opt", "IS NOT"),
            ("r.y IS r.opt", "IS"),
        ):
            sql = f"SELECT CASE WHEN {predicate} THEN 1 ELSE 0 END FROM r"
            with self.subTest(predicate=predicate):
                findings = scan_sql_text(self.conn, sql, rules="rule15")
                self.assertEqual(len(findings), 1)
                self.assertFalse(findings[0].allowed)
                self.assertEqual(findings[0].rule, "rule15")
                self.assertEqual(findings[0].display_operator, op)
                self.assertIn("nullable", findings[0].reason.lower())

    def test_case_when_not_null_allowed(self) -> None:
        for predicate, op, display in (
            ("m.id IS NOT m.x", "IS NOT", "m.id IS NOT m.x"),
            ("m.id IS m.x", "IS", "m.id IS m.x"),
        ):
            sql = f"SELECT CASE WHEN {predicate} THEN 1 ELSE 0 END FROM m"
            with self.subTest(predicate=predicate):
                findings = scan_sql_text(self.conn, sql, rules="rule15")
                self.assertEqual(len(findings), 1)
                self.assertTrue(findings[0].allowed)
                self.assertEqual(findings[0].rule, "rule15")
                self.assertEqual(findings[0].display_operator, op)
                self.assertEqual(findings[0].display_expression(), display)

    def test_having_and_case_when_outer_join_null_extended_blocked(self) -> None:
        queries = (
            "SELECT s.id, m.x FROM s LEFT JOIN m ON s.id = m.id GROUP BY s.id, m.x HAVING s.id IS NOT m.x",
            "SELECT CASE WHEN s.id IS NOT m.x THEN 1 ELSE 0 END FROM s LEFT JOIN m ON s.id = m.id",
        )
        for sql in queries:
            with self.subTest(sql=sql):
                findings = scan_sql_text(self.conn, sql, rules="rule15")
                self.assertEqual(len(findings), 1)
                self.assertFalse(findings[0].allowed)
                self.assertEqual(findings[0].rule, "rule15")
                self.assertIn("outer join", findings[0].reason.lower())

    def test_having_and_case_when_is_null_not_flagged(self) -> None:
        queries = (
            "SELECT r.opt FROM r GROUP BY r.opt HAVING r.opt IS NULL",
            "SELECT r.opt FROM r GROUP BY r.opt HAVING r.opt IS NOT NULL",
            "SELECT CASE WHEN r.opt IS NULL THEN 0 WHEN r.opt IS NOT NULL THEN 1 END FROM r",
        )
        for sql in queries:
            with self.subTest(sql=sql):
                self.assertEqual(scan_sql_text(self.conn, sql, rules="rule15"), [])

    def test_case_when_inside_where_reported_once(self) -> None:
        sql = "SELECT m.id FROM m WHERE CASE WHEN m.note IS NOT m.x THEN 1 ELSE 0 END = 1"
        findings = scan_sql_text(self.conn, sql, rules="rule15")
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)
        self.assertEqual(findings[0].rule, "rule15")

    def test_multiple_when_branches_and_compound_having(self) -> None:
        case_sql = "SELECT CASE WHEN m.id IS NOT m.x THEN 1 WHEN m.note IS m.x THEN 2 ELSE 0 END FROM m"
        case_findings = scan_sql_text(self.conn, case_sql, rules="rule15")
        self.assertEqual([(f.allowed, f.display_operator) for f in case_findings], [(True, "IS NOT"), (False, "IS")])

        having_sql = (
            "SELECT m.id, m.x, m.note FROM m GROUP BY m.id, m.x, m.note "
            "HAVING m.id IS NOT m.x AND m.note IS m.x"
        )
        having_findings = scan_sql_text(self.conn, having_sql, rules="rule15")
        self.assertEqual([(f.allowed, f.display_operator) for f in having_findings], [(True, "IS NOT"), (False, "IS")])

    def test_issue_131_repro_oracle_and_gate(self) -> None:
        conn = load_db(
            [
                "CREATE TABLE t (a INT, b INT);",
                "INSERT INTO t VALUES (1, 1), (1, NULL), (NULL, NULL);",
            ]
        )
        self.addCleanup(conn.close)

        having_is_not = "SELECT a, b FROM t GROUP BY a, b HAVING a IS NOT b"
        having_neq = "SELECT a, b FROM t GROUP BY a, b HAVING a <> b"
        self.assertEqual(fetch_rows(conn, having_is_not), [(1, None)])
        self.assertEqual(fetch_rows(conn, having_neq), [])
        (having_finding,) = scan_sql_text(conn, having_is_not, rules="rule15")
        self.assertFalse(having_finding.allowed)
        self.assertEqual(having_finding.rule, "rule15")

        case_is_not = "SELECT CASE WHEN a IS NOT b THEN 1 ELSE 0 END FROM t"
        case_neq = "SELECT CASE WHEN a <> b THEN 1 ELSE 0 END FROM t"
        self.assertEqual(fetch_rows(conn, case_is_not), [(0,), (1,), (0,)])
        self.assertEqual(fetch_rows(conn, case_neq), [(0,), (0,), (0,)])
        (case_finding,) = scan_sql_text(conn, case_is_not, rules="rule15")
        self.assertFalse(case_finding.allowed)
        self.assertEqual(case_finding.rule, "rule15")


if __name__ == "__main__":
    unittest.main()
