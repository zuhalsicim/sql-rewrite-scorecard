# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""A CTE, derived table or alias that carries the name of a base table is a different table."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

from tests._helpers import fetch_rows, load_db


class TestShadowedNames(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = load_db(
            [
                "CREATE TABLE orders (id INT NOT NULL, customer INT NOT NULL);",
                "INSERT INTO orders VALUES (0, 1), (2, 1);",
                "CREATE TABLE loose (id INT, customer INT);",
                "INSERT INTO loose VALUES (NULL, 1), (2, 1);",
                "CREATE TABLE people (id INT NOT NULL);",
                "INSERT INTO people VALUES (1), (2);",
            ]
        )
        self.addCleanup(self.conn.close)

    def allowed(self, query: str) -> list[bool]:
        return [f.allowed for f in scan_sql_text(self.conn, query)]

    def test_count_of_a_shadowed_name_is_blocked(self) -> None:
        for query in (
            "WITH orders AS (SELECT * FROM loose) SELECT count(orders.id) FROM orders",
            "WITH orders AS (SELECT * FROM loose) SELECT count(o.id) FROM orders o",
            "WITH orders AS (SELECT nullif(o.id, 0) AS id FROM main.orders o) SELECT count(orders.id) FROM orders",
            "SELECT count(orders.id) FROM (SELECT nullif(id, 0) AS id FROM orders) orders",
            # The alias o inside the derived table is not visible outside it.
            "SELECT (SELECT count(o.id) FROM (SELECT o.customer FROM orders o LIMIT 1) d) FROM loose o",
            # SQLite lets a CTE read one that is written after it.
            "WITH a AS (SELECT count(orders.id) AS n FROM orders), orders AS (SELECT * FROM loose) SELECT n FROM a",
        ):
            with self.subTest(query=query):
                star = query.replace("count(orders.id)", "count(*)").replace("count(o.id)", "count(*)")
                self.assertNotEqual(fetch_rows(self.conn, query), fetch_rows(self.conn, star))
                self.assertEqual(self.allowed(query), [False])

    def test_not_in_on_a_shadowed_name_is_blocked(self) -> None:
        for source in ("(SELECT nullif(id, 0) AS id FROM orders) orders", "(SELECT id FROM loose) orders"):
            with self.subTest(source=source):
                not_in = f"SELECT id FROM people WHERE people.id NOT IN (SELECT orders.id FROM {source})"
                not_exists = (
                    f"SELECT id FROM people WHERE NOT EXISTS (SELECT 1 FROM {source} WHERE orders.id = people.id)"
                )
                self.assertEqual(fetch_rows(self.conn, not_in), [])
                self.assertEqual(fetch_rows(self.conn, not_exists), [(1,)])
                self.assertEqual(self.allowed(not_in), [False])

    def test_the_base_table_itself_stays_allowed(self) -> None:
        for query in (
            "SELECT count(orders.id) FROM orders",
            "SELECT count(o.id) FROM orders o",
            # The schema name reaches past the CTE.
            "WITH orders AS (SELECT * FROM loose) SELECT count(o.id) FROM main.orders o",
            # In PostgreSQL, a CTE's own name means the base table inside it. SQLite rejects the query.
            "WITH orders AS (SELECT count(orders.id) AS n FROM orders) SELECT n FROM orders",
            "SELECT people.id FROM people WHERE people.id NOT IN (SELECT orders.id FROM orders)",
        ):
            with self.subTest(query=query):
                self.assertEqual(self.allowed(query), [True])

    def test_a_cte_that_reads_itself_is_blocked(self) -> None:
        for recursive in ("RECURSIVE ", ""):
            with self.subTest(recursive=recursive):
                query = (
                    f"WITH {recursive}orders AS (SELECT 1 AS id UNION ALL "
                    "SELECT nullif(orders.id + 1, 3) FROM orders WHERE orders.id = orders.id) SELECT id FROM orders"
                )
                without_filter = query.replace("orders.id = orders.id", "orders.id < 9 OR orders.id IS NULL LIMIT 9")
                self.assertEqual(fetch_rows(self.conn, query), [(1,), (2,), (None,)])
                self.assertEqual(len(fetch_rows(self.conn, without_filter)), 9)
                self.assertEqual(self.allowed(query), [False])


if __name__ == "__main__":
    unittest.main()
