# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for Rule 14 subtraction, sign preservation, and unary/exponent guards."""

from __future__ import annotations

import sqlite3
import unittest

from schema_gate import scan_sql_text


def _rule14_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE t (a INT NOT NULL, b INT, c INT NOT NULL, d INT NOT NULL);
        CREATE TABLE s (id INT NOT NULL);
        """
    )
    return conn


class TestRule14Subtraction(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = _rule14_conn()

    def tearDown(self) -> None:
        self.conn.close()

    def test_sqlite_oracle_and_nullable_subtraction_blocked(self) -> None:
        self.conn.execute("INSERT INTO t (a, b, c, d) VALUES (10, 1, 2, 3), (5, NULL, 4, 6)")
        self.assertEqual(self.conn.execute("SELECT SUM(a - b) FROM t").fetchall(), [(9,)])
        self.assertEqual(self.conn.execute("SELECT SUM(a) - SUM(b) FROM t").fetchall(), [(14,)])

        blocked = scan_sql_text(self.conn, "SELECT SUM(a - b) FROM t", rules="rule14")
        self.assertEqual(len(blocked), 1)
        self.assertFalse(blocked[0].allowed)
        self.assertEqual(blocked[0].rule, "rule14")
        self.assertIn("t.b is nullable", blocked[0].reason)
        self.assertIn("SUM(t.a) - SUM(t.b)", blocked[0].reason)

    def test_where_not_null_filter_allows_nullable_subtraction(self) -> None:
        findings = scan_sql_text(
            self.conn,
            "SELECT SUM(a - b) FROM t WHERE b IS NOT NULL",
            rules="rule14",
        )
        self.assertEqual(len(findings), 1)
        self.assertTrue(findings[0].allowed)

    def test_or_after_unquoted_window_filter_blocks_nullable_subtraction(self) -> None:
        self.conn.executescript(
            '''
            CREATE TABLE window_case (x INT, y INT NOT NULL, "window" INT);
            INSERT INTO window_case VALUES (NULL, 11, 1), (3, 2, 1);
            '''
        )
        sql = (
            "SELECT SUM(x-y), SUM(x)-SUM(y) FROM window_case "
            "WHERE x IS NOT NULL AND window = 1 OR y = 11"
        )
        findings = scan_sql_text(self.conn, sql, rules="rule14")
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)

        allowed = scan_sql_text(
            self.conn,
            "SELECT SUM(x-y) FROM window_case WHERE x IS NOT NULL AND y > 0",
            rules="rule14",
        )
        self.assertEqual(len(allowed), 1)
        self.assertTrue(allowed[0].allowed)

    def test_not_null_subtraction_and_mixed_operations_allowed(self) -> None:
        self.conn.execute("INSERT INTO t (a, b, c, d) VALUES (10, 1, 2, 3), (5, NULL, 4, 6)")
        self.assertEqual(self.conn.execute("SELECT SUM(a - c + d) FROM t").fetchall(), [(18,)])
        self.assertEqual(self.conn.execute("SELECT SUM(a) - SUM(c) + SUM(d) FROM t").fetchall(), [(18,)])

        for sql, expected_rewrite in (
            ("SELECT SUM(a - c) FROM t", "SUM(t.a) - SUM(t.c)"),
            ("SELECT SUM(a - c + d) FROM t", "SUM(t.a) - SUM(t.c) + SUM(t.d)"),
        ):
            with self.subTest(sql=sql):
                findings = scan_sql_text(self.conn, sql, rules="rule14")
                self.assertEqual(len(findings), 1)
                self.assertTrue(findings[0].allowed)
                self.assertIn(expected_rewrite, findings[0].reason)

    def test_outer_join_subtraction_blocked(self) -> None:
        findings = scan_sql_text(
            self.conn,
            "SELECT SUM(s.id - t.a) FROM s LEFT JOIN t ON s.id = t.a",
            rules="rule14",
        )
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)
        self.assertIn("outer join", findings[0].reason)
        self.assertIn("SUM(s.id) - SUM(t.a)", findings[0].reason)

    def test_parenthesized_subtraction_preserves_signs(self) -> None:
        self.conn.execute("INSERT INTO t (a, b, c, d) VALUES (10, 1, 2, 3), (5, NULL, 4, 6)")
        self.assertEqual(self.conn.execute("SELECT SUM(a - (c - d)) FROM t").fetchall(), [(18,)])
        self.assertEqual(self.conn.execute("SELECT SUM(a) - SUM(c) + SUM(d) FROM t").fetchall(), [(18,)])

        allowed = scan_sql_text(self.conn, "SELECT SUM(a - (c - d)) FROM t", rules="rule14")
        self.assertEqual(len(allowed), 1)
        self.assertTrue(allowed[0].allowed)
        self.assertIn("SUM(t.a) - SUM(t.c) + SUM(t.d)", allowed[0].reason)

        blocked = scan_sql_text(self.conn, "SELECT SUM(a - (b - c)) FROM t", rules="rule14")
        self.assertEqual(len(blocked), 1)
        self.assertFalse(blocked[0].allowed)
        self.assertIn("SUM(t.a) - SUM(t.b) + SUM(t.c)", blocked[0].reason)

        neg_group = scan_sql_text(self.conn, "SELECT SUM(-(a - c)) FROM t", rules="rule14")
        self.assertEqual(len(neg_group), 1)
        self.assertTrue(neg_group[0].allowed)
        self.assertIn("-SUM(t.a) + SUM(t.c)", neg_group[0].reason)

    def test_unary_minus_and_scientific_notation_not_split(self) -> None:
        ignored = scan_sql_text(
            self.conn,
            "SELECT SUM(-b), SUM(-a), SUM(1e-3), SUM(1.5e-3), SUM(1 - 2) FROM t",
            rules="rule14",
        )
        self.assertEqual(ignored, [])

        sci_add = scan_sql_text(self.conn, "SELECT SUM(a + 1e-3) FROM t", rules="rule14")
        self.assertEqual(len(sci_add), 1)
        self.assertFalse(sci_add[0].allowed)
        self.assertIn("SUM(t.a) + SUM(1 e - 3)", sci_add[0].reason)

        unary_rhs = scan_sql_text(self.conn, "SELECT SUM(a + -b) FROM t", rules="rule14")
        self.assertEqual(len(unary_rhs), 1)
        self.assertFalse(unary_rhs[0].allowed)


if __name__ == "__main__":
    unittest.main()
