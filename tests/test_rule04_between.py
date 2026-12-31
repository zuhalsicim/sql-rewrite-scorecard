# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 4: BETWEEN / NOT BETWEEN tautology detection (issue #40)."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

from tests._helpers import multi_rule_schema_conn


class TestRule04Between(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = multi_rule_schema_conn()
        self.addCleanup(self.conn.close)

    def _scan(self, where: str, table: str = "nullable_t", cols: str = "x"):
        return scan_sql_text(self.conn, f"SELECT {cols} FROM {table} WHERE {where}", rules="rule04")

    def _assert_flagged(self, findings) -> None:
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)
        self.assertEqual(findings[0].rule, "rule04")
        self.assertIn("nullable", findings[0].reason.lower())

    def test_between_or_not_between_nullable_is_flagged(self) -> None:
        self._assert_flagged(self._scan("x BETWEEN 1 AND 3 OR x NOT BETWEEN 1 AND 3"))

    def test_halves_swapped_is_flagged(self) -> None:
        self._assert_flagged(self._scan("x NOT BETWEEN 1 AND 3 OR x BETWEEN 1 AND 3"))

    def test_lowercase_keywords_are_flagged(self) -> None:
        self._assert_flagged(self._scan("x between 1 and 3 or x not between 1 and 3"))

    def test_different_upper_bound_is_not_flagged(self) -> None:
        self.assertEqual(self._scan("x BETWEEN 1 AND 3 OR x NOT BETWEEN 1 AND 4"), [])

    def test_different_columns_are_not_flagged(self) -> None:
        self.assertEqual(self._scan("x BETWEEN 1 AND 3 OR c NOT BETWEEN 1 AND 3"), [])

    def test_extra_and_term_on_one_side_is_not_flagged(self) -> None:
        self.assertEqual(self._scan("x BETWEEN 1 AND 3 AND c = 2 OR x NOT BETWEEN 1 AND 3"), [])

    def test_not_null_column_is_allowed(self) -> None:
        findings = self._scan("m.x BETWEEN 1 AND 3 OR m.x NOT BETWEEN 1 AND 3", table="m", cols="m.x")
        self.assertEqual(len(findings), 1)
        self.assertTrue(findings[0].allowed)
        self.assertEqual(findings[0].rule, "rule04")
    
    def test_null_bounds_block_rewrite_even_for_not_null_column(self) -> None:
        self.conn.executemany("INSERT INTO r (y) VALUES (?)", [(5,), (15,)])
        for bounds, expected in (("NULL AND 10", [(15,)]), ("10 AND NULL", [(5,)]), ("NULL AND NULL", [])):
            with self.subTest(bounds=bounds):
                where = f"y BETWEEN {bounds} OR y NOT BETWEEN {bounds}"
                rows = self.conn.execute(f"SELECT y FROM r WHERE {where} ORDER BY y").fetchall()
                self.assertEqual(rows, expected)
                findings = self._scan(where, table="r", cols="y")
                self.assertEqual(len(findings), 1)
                self.assertEqual(findings[0].rule, "rule04")
                self.assertFalse(findings[0].allowed)
                self.assertIn("NULL bound", findings[0].reason)
                self.assertIn("UNKNOWN", findings[0].reason)

    def test_quoted_null_is_an_ordinary_literal(self) -> None:
        findings = self._scan("y BETWEEN 'NULL' AND 'Z' OR y NOT BETWEEN 'NULL' AND 'Z'", table="r", cols="y")
        self.assertEqual(len(findings), 1)
        self.assertTrue(findings[0].allowed)

    def test_column_bounds_are_not_treated_as_literals(self) -> None:
        for bounds in ("c AND 10", "1 AND c"):
            with self.subTest(bounds=bounds):
                self.assertEqual(self._scan(f"x BETWEEN {bounds} OR x NOT BETWEEN {bounds}"), [])

    def test_mismatched_null_bounds_do_not_pair(self) -> None:
        self.assertEqual(self._scan("x BETWEEN NULL AND 10 OR x NOT BETWEEN 10 AND NULL"), [])

    def test_left_join_null_extended_column_is_flagged(self) -> None:
        findings = scan_sql_text(
            self.conn,
            "SELECT s.id FROM s LEFT JOIN m ON s.id = m.id "
            "WHERE m.x BETWEEN 1 AND 3 OR m.x NOT BETWEEN 1 AND 3",
            rules="rule04",
        )
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)
        self.assertEqual(findings[0].rule, "rule04")
        self.assertIn("outer join", findings[0].reason.lower())


if __name__ == "__main__":
    unittest.main()