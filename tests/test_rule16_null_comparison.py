# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for Rule 16: comparisons against literal NULL."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

from tests._helpers import fetch_rows, load_db, multi_rule_schema_conn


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

    def test_simple_case_when_null_blocked(self) -> None:
        for query in (
            "SELECT CASE m.note WHEN NULL THEN 'is null' ELSE 'not null' END FROM m",
            "SELECT CASE m.x WHEN NULL THEN 1 ELSE 0 END FROM m",
            "SELECT CASE (m.note) WHEN (NULL) THEN 1 ELSE 0 END FROM m",
        ):
            with self.subTest(query=query):
                findings = scan_sql_text(self.conn, query, rules="rule16")
                self.assertEqual(len(findings), 1)
                self.assertFalse(findings[0].allowed)
                self.assertEqual(findings[0].rule, "rule16")
                self.assertEqual(findings[0].display_operator, "=")
                self.assertIn("IS NULL", findings[0].reason)

    def test_simple_case_other_branches_ignored(self) -> None:
        findings = scan_sql_text(
            self.conn,
            "SELECT CASE m.note WHEN 'a' THEN 1 WHEN NULL THEN 2 WHEN 'b' THEN 3 ELSE 4 END FROM m",
            rules="rule16",
        )
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].outer_column, "m.note")
        self.assertEqual(findings[0].inner_column, "NULL")

        two_null_branches = scan_sql_text(
            self.conn,
            "SELECT CASE m.note WHEN NULL THEN 1 WHEN NULL THEN 2 ELSE 3 END FROM m",
            rules="rule16",
        )
        self.assertEqual(len(two_null_branches), 2)

    def test_searched_case_is_null_not_flagged(self) -> None:
        self.assertEqual(
            scan_sql_text(
                self.conn,
                "SELECT CASE WHEN m.note IS NULL THEN 'is null' ELSE 'not null' END FROM m",
                rules="rule16",
            ),
            [],
        )
        self.assertEqual(
            scan_sql_text(
                self.conn,
                "SELECT CASE m.note WHEN 1 THEN 'one' ELSE 'other' END FROM m",
                rules="rule16",
            ),
            [],
        )

    def test_nested_simple_case_when_null_blocked(self) -> None:
        findings = scan_sql_text(
            self.conn,
            "SELECT CASE WHEN m.x = 1 THEN CASE m.note WHEN NULL THEN 2 ELSE 3 END ELSE 4 END FROM m",
            rules="rule16",
        )
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)
        self.assertEqual(findings[0].outer_column, "m.note")

    def test_simple_case_with_compound_operand_blocked_once(self) -> None:
        for operand in ("m.x = 1", "m.x AND m.note"):
            with self.subTest(operand=operand):
                findings = scan_sql_text(
                    self.conn,
                    f"SELECT CASE {operand} WHEN NULL THEN 1 ELSE 0 END FROM m",
                    rules="rule16",
                )
                self.assertEqual(len(findings), 1)
                self.assertFalse(findings[0].allowed)
                self.assertEqual(findings[0].outer_column, operand)
                self.assertEqual(findings[0].inner_column, "NULL")

    def test_simple_case_when_null_in_subquery_reported_once(self) -> None:
        db = load_db(["CREATE TABLE t (y INT);"])
        try:
            queries = {
                "plain": "SELECT CASE y WHEN NULL THEN 1 ELSE 0 END FROM t",
                "cte": "WITH c AS (SELECT CASE y WHEN NULL THEN 1 ELSE 0 END AS v FROM t) SELECT * FROM c",
                "subquery": "SELECT * FROM (SELECT CASE y WHEN NULL THEN 1 ELSE 0 END AS v FROM t)",
            }
            for shape, query in queries.items():
                with self.subTest(shape=shape):
                    findings = scan_sql_text(db, query, rules="rule16")
                    self.assertEqual(len(findings), 1)
                    self.assertFalse(findings[0].allowed)
                    self.assertEqual(findings[0].rule, "rule16")
        finally:
            db.close()

    def test_sqlite_oracle_simple_case_when_null_never_matches(self) -> None:
        oracle = load_db(["CREATE TABLE t (y INT);", "INSERT INTO t VALUES (1), (NULL);"])
        try:
            simple = fetch_rows(
                oracle,
                "SELECT y, CASE y WHEN NULL THEN 'is null' ELSE 'not null' END FROM t ORDER BY y",
            )
            searched = fetch_rows(
                oracle,
                "SELECT y, CASE WHEN y IS NULL THEN 'is null' ELSE 'not null' END FROM t ORDER BY y",
            )
        finally:
            oracle.close()
        self.assertEqual(simple, [(None, "not null"), (1, "not null")])
        self.assertEqual(searched, [(None, "is null"), (1, "not null")])


if __name__ == "__main__":
    unittest.main()
