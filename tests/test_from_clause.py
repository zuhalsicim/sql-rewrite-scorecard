# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""The gate reads a FROM clause to its end: renamed columns, functions, and the joins after them."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

from tests._helpers import load_db


class TestFromClause(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = load_db(
            [
                "CREATE TABLE t (a INT, id INT NOT NULL);",
                "CREATE TABLE u (k INT NOT NULL);",
                "CREATE TABLE w (k INT NOT NULL);",
            ]
        )
        self.addCleanup(self.conn.close)

    def allowed(self, query: str) -> list[bool]:
        return [f.allowed for f in scan_sql_text(self.conn, query, rules="rule02")]

    def test_a_column_list_renames_by_position(self) -> None:
        # In o(id, a), o.id is the nullable column t.a.
        for query in (
            "SELECT COUNT(o.id) FROM t AS o(id, a)",
            "SELECT COUNT(id) FROM t o(id, a)",
            "SELECT COUNT(o.id) FROM (SELECT * FROM t) AS o(id, a)",
        ):
            with self.subTest(query=query):
                self.assertEqual(self.allowed(query), [False])

    def test_an_outer_join_after_other_syntax_still_counts(self) -> None:
        for source in (
            "u AS u(k)",
            "(u CROSS JOIN t AS s) AS u",
            "u CROSS JOIN generate_series(1, 3) AS g(n)",
            "u CROSS JOIN generate_series(1, 3) WITH ORDINALITY AS g(n, o)",
            "u JOIN w USING (k) AS j",
            "u JOIN (SELECT * FROM t) AS o(id, a) ON true",
            "u CROSS JOIN LATERAL (SELECT 1) AS q",
            "u TABLESAMPLE BERNOULLI (10)",
        ):
            with self.subTest(source=source):
                query = f"SELECT COUNT(u.k) FROM {source} RIGHT JOIN t ON t.id = u.k"
                self.assertEqual(self.allowed(query), [False])

    def test_other_tables_in_the_same_clause_stay_allowed(self) -> None:
        for query in (
            "SELECT COUNT(t.id) FROM t CROSS JOIN generate_series(1, 3) AS g(n)",
            "SELECT COUNT(t.id) FROM t JOIN u AS o(kk) ON o.kk = t.id",
            "SELECT COUNT(u.k) FROM u JOIN w USING (k)",
        ):
            with self.subTest(query=query):
                self.assertEqual(self.allowed(query), [True])


if __name__ == "__main__":
    unittest.main()
