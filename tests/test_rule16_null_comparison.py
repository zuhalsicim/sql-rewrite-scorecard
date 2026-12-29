# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for Rule 16: comparisons against literal NULL."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

from tests._helpers import multi_rule_schema_conn


class TestRule16NullComparison(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = multi_rule_schema_conn()

    def tearDown(self) -> None:
        self.conn.close()

    def test_all_comparison_operators_blocked(self) -> None:
        for op in ("=", "<>", "!=", "<", "<=", ">", ">="):
            with self.subTest(op=op):
                findings = scan_sql_text(
                    self.conn,
                    f"SELECT m.note FROM m WHERE m.note {op} NULL",
                    rules="rule16",
                )
                self.assertEqual(len(findings), 1)
                self.assertFalse(findings[0].allowed)
                self.assertEqual(findings[0].rule, "rule16")

    def test_null_on_left_hand_side_blocked(self) -> None:
        findings = scan_sql_text(self.conn, "SELECT m.note FROM m WHERE NULL = m.note", rules="rule16")
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)

    def test_not_null_column_still_blocked(self) -> None:
        findings = scan_sql_text(self.conn, "SELECT m.x FROM m WHERE m.x = NULL", rules="rule16")
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)

    def test_is_null_and_is_not_null_not_flagged(self) -> None:
        for query in (
            "SELECT m.note FROM m WHERE m.note IS NULL",
            "SELECT m.note FROM m WHERE m.note IS NOT NULL",
        ):
            with self.subTest(query=query):
                self.assertEqual(scan_sql_text(self.conn, query, rules="rule16"), [])

    def test_simple_case_when_null_blocked(self) -> None:
        query = "SELECT y, CASE y WHEN NULL THEN 'is null' ELSE 'not null' END FROM t"
        self.conn.execute("CREATE TABLE t (y INT)")
        findings = scan_sql_text(self.conn, query, rules="rule16")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].rule, "rule16")
        self.assertFalse(findings[0].allowed)
        self.assertEqual(findings[0].display_expression(), "y = NULL")
        self.assertIn("IS NULL", findings[0].reason)

    def test_only_literal_null_branches_of_simple_case_are_blocked(self) -> None:
        query = (
            "SELECT CASE length(m.note) WHEN 1 THEN NULL WHEN (null) THEN 2 "
            "WHEN 3 THEN 3 WHEN NULL THEN 4 ELSE NULL END FROM m"
        )
        findings = scan_sql_text(self.conn, query, rules="rule16")
        self.assertEqual([f.outer_column for f in findings], ["length(m.note)", "length(m.note)"])

    def test_searched_case_and_non_null_when_values_not_flagged(self) -> None:
        for query in (
            "SELECT CASE WHEN m.note IS NULL THEN 1 WHEN m.note IS NOT NULL THEN 2 END FROM m",
            "SELECT CASE WHEN NULL THEN 1 ELSE 0 END FROM m",
            "SELECT CASE m.note WHEN 'NULL' THEN NULL WHEN 'x' THEN 1 ELSE NULL END FROM m",
            "SELECT CASE m.x WHEN NULL IS NULL THEN 1 ELSE 0 END FROM m",
        ):
            with self.subTest(query=query):
                self.assertEqual(scan_sql_text(self.conn, query, rules="rule16"), [])

    def test_nested_case_in_subquery_reports_each_null_branch_once(self) -> None:
        query = "SELECT (SELECT CASE m.x WHEN 1 THEN CASE m.note WHEN NULL THEN 0 END WHEN NULL THEN 2 END FROM m)"
        findings = scan_sql_text(self.conn, query, rules="rule16")
        self.assertEqual([f.outer_column for f in findings], ["m.note", "m.x"])

    def test_end_as_column_does_not_hide_later_when_null(self) -> None:
        self.conn.execute("CREATE TABLE t (end INT)")
        for result in ("end", "t.end", "abs(end)", "1 + end", "(SELECT end FROM t LIMIT 1)"):
            with self.subTest(result=result):
                query = f"SELECT CASE (t.end OR 0) WHEN end THEN {result} WHEN NULL THEN 2 END FROM t"
                self.conn.execute(query)
                findings = scan_sql_text(self.conn, query, rules="rule16")
                self.assertEqual([f.display_expression() for f in findings], ["(t.end OR 0) = NULL"])

    def test_sqlite_oracle_simple_and_searched_case(self) -> None:
        self.conn.execute("INSERT INTO nullable_t (x) VALUES (NULL), (1), (2)")
        simple = (
            "SELECT x, CASE x WHEN 1 THEN 'one' WHEN NULL THEN 'missing' ELSE 'other' END FROM nullable_t ORDER BY x"
        )
        searched = (
            "SELECT x, CASE WHEN x = 1 THEN 'one' WHEN x IS NULL THEN 'missing' "
            "ELSE 'other' END FROM nullable_t ORDER BY x"
        )
        self.assertEqual(self.conn.execute(simple).fetchall(), [(None, "other"), (1, "one"), (2, "other")])
        self.assertEqual(self.conn.execute(searched).fetchall(), [(None, "missing"), (1, "one"), (2, "other")])
        self.assertEqual(len(scan_sql_text(self.conn, simple, rules="rule16")), 1)
        self.assertEqual(scan_sql_text(self.conn, searched, rules="rule16"), [])

    def test_update_set_null_ignored_but_where_flagged(self) -> None:
        self.assertEqual(
            scan_sql_text(self.conn, "UPDATE m SET note = NULL WHERE id = 1", rules="rule16"),
            [],
        )
        findings = scan_sql_text(self.conn, "UPDATE m SET note = NULL WHERE note = NULL", rules="rule16")
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)

    def test_having_and_case_when_flagged(self) -> None:
        self.assertEqual(
            len(
                scan_sql_text(self.conn, "SELECT m.note FROM m GROUP BY m.note HAVING COUNT(*) = NULL", rules="rule16")
            ),
            1,
        )
        self.assertEqual(
            len(
                scan_sql_text(
                    self.conn,
                    "SELECT CASE WHEN m.note = NULL THEN 1 ELSE 0 END FROM m",
                    rules="rule16",
                )
            ),
            1,
        )


if __name__ == "__main__":
    unittest.main()
