# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for the same-scope outer WHERE null filter in Rule 01."""

import unittest

from schema_gate import scan_sql_text

from tests._helpers import fetch_rows, load_db


class TestOuterNotNullFilter(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = load_db([
            "CREATE TABLE a (id INT NOT NULL, x INT, y INT NOT NULL)",
            "INSERT INTO a VALUES (1, NULL, 2), (2, 2, 4), (3, 7, 8), (4, 7, 9)",
        ])
        self.addCleanup(self.conn.close)

    def decisions(self, sql: str) -> list[bool]:
        return [f.allowed for f in scan_sql_text(self.conn, sql, rules={"rule01"})]

    def test_top_level_where_filter_matches_sqlite(self) -> None:
        for guard_first in (False, True):
            for inner_filter in ("", " WHERE b.y < 0"):
                with self.subTest(guard_first=guard_first, inner_filter=inner_filter):
                    membership = f"a.x NOT IN (SELECT b.y FROM a b{inner_filter})"
                    extra = " AND b.y < 0" if inner_filter else ""
                    replacement = f"NOT EXISTS (SELECT 1 FROM a b WHERE b.y = a.x{extra})"
                    guard = "a.x IS NOT NULL"
                    prefix = "SELECT a.id FROM a WHERE "
                    original = prefix + (f"{guard} AND ({membership})" if guard_first
                                         else f"({membership}) AND {guard}")
                    rewritten = original.replace(membership, replacement)
                    self.assertEqual(self.decisions(original), [True])
                    self.assertEqual(fetch_rows(self.conn, original + " ORDER BY a.id"),
                                     fetch_rows(self.conn, rewritten + " ORDER BY a.id"))

    def test_unsafe_or_unproven_queries_remain_blocked(self) -> None:
        queries = (
            "SELECT id FROM a WHERE x NOT IN (SELECT y FROM a) OR x IS NOT NULL",
            "SELECT id FROM a WHERE (x NOT IN (SELECT y FROM a) OR id = 1) AND x IS NOT NULL",
            "SELECT id FROM a WHERE NOT (x NOT IN (SELECT y FROM a)) AND x IS NOT NULL",
            "SELECT a.id FROM a JOIN a b ON a.x NOT IN (SELECT y FROM a) WHERE a.x IS NOT NULL",
            "SELECT id FROM a WHERE x NOT IN (SELECT x FROM a) AND x IS NOT NULL",
            "SELECT id FROM a WHERE x NOT IN (SELECT y FROM a) AND y IS NOT NULL",
            "SELECT a.id FROM a JOIN a b ON a.id = b.id WHERE a.x NOT IN (SELECT y FROM a) AND b.x IS NOT NULL",
        )
        for query in queries:
            with self.subTest(query=query):
                self.assertEqual(self.decisions(query), [False])
