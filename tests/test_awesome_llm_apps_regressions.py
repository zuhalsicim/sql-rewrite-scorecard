# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for false positives and unsound advice reported on awesome-llm-apps#1765."""

from __future__ import annotations

import sqlite3
import unittest

from schema_gate import scan_sql_text


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE users (id INT PRIMARY KEY, email TEXT, deleted_at INT);
        CREATE TABLE t (a INT, b INT);
        CREATE TABLE a (id INT NOT NULL);
        CREATE TABLE b (id INT);
        CREATE TABLE b_nn (id INT NOT NULL);
        """
    )
    return conn


class TestAwesomeLlmAppsRegressions(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = _conn()

    def tearDown(self) -> None:
        self.conn.close()

    def test_update_set_null_not_flagged_as_null_comparison(self) -> None:
        findings = scan_sql_text(
            self.conn,
            "UPDATE users SET deleted_at = NULL WHERE id = 1;",
        )
        self.assertEqual(findings, [])

    def test_sum_subtraction_recommends_subtraction_not_addition(self) -> None:
        findings = scan_sql_text(
            self.conn,
            "SELECT SUM(a - b) FROM t;",
            rules="rule14",
        )
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)
        self.assertIn("SUM(t.a) - SUM(t.b)", findings[0].reason)
        self.assertNotIn("SUM(t.a) + SUM(t.b)", findings[0].reason)

    def test_count_one_not_flagged_as_nullable_column(self) -> None:
        findings = scan_sql_text(
            self.conn,
            "SELECT COUNT(1) FROM users;",
        )
        self.assertEqual(findings, [])

    def test_not_null_and_is_not_null_do_not_leak_across_tables_or_outer_joins(self) -> None:
        # Bare `id` in `b` is nullable even though `a.id` is NOT NULL.
        cross_table = scan_sql_text(
            self.conn,
            "SELECT COUNT(id) FROM b;",
            rules="rule02",
        )
        self.assertEqual(len(cross_table), 1)
        self.assertFalse(cross_table[0].allowed)
        self.assertIn("b.id", cross_table[0].reason)

        # Earlier `WHERE b_nn.id IS NOT NULL` must not suppress a later LEFT JOIN statement.
        outer_join = scan_sql_text(
            self.conn,
            (
                "SELECT * FROM a LEFT JOIN b_nn ON a.id = b_nn.id WHERE b_nn.id IS NOT NULL;\n"
                "SELECT * FROM a LEFT JOIN b_nn ON a.id = b_nn.id WHERE b_nn.id <> 5;"
            ),
            rules="rule05",
        )
        self.assertEqual(len(outer_join), 1)
        self.assertFalse(outer_join[0].allowed)
        self.assertIn("b_nn.id", outer_join[0].reason)


if __name__ == "__main__":
    unittest.main()
