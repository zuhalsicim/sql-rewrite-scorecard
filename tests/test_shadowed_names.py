# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""A CTE, derived table or alias that carries the name of a base table is a different table."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

from sql_rewrite_scorecard.nullability import load_schema_catalog, notnull_flag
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

    def test_temp_table_shadows_not_null_column(self) -> None:
        self.conn.execute("CREATE TEMP TABLE orders(id INT)")
        self.conn.execute("INSERT INTO orders VALUES (NULL), (2)")
        self.assertEqual(fetch_rows(self.conn, "SELECT COUNT(id), COUNT(*) FROM orders"), [(1, 2)])
        self.assertEqual(self.allowed("SELECT COUNT(id) FROM orders"), [False])
        self.conn.execute("DROP TABLE temp.orders")
        self.assertEqual(self.allowed("SELECT COUNT(id) FROM orders"), [True])

    def test_temp_view_shadows_not_null_column(self) -> None:
        self.conn.execute("CREATE TEMP VIEW orders AS SELECT id FROM loose")
        self.assertEqual(fetch_rows(self.conn, "SELECT COUNT(id), COUNT(*) FROM orders"), [(1, 2)])
        self.assertEqual(self.allowed("SELECT COUNT(id) FROM orders"), [False])

    def test_table_named_pragma_table_xinfo(self) -> None:
        self.conn.execute("CREATE TABLE pragma_table_xinfo(id INT)")
        self.conn.execute("CREATE TABLE v(x INT, y INT AS (1) NOT NULL)")
        self.conn.execute('CREATE TABLE "a""b"(x INT)')
        _, columns = load_schema_catalog(self.conn)
        self.assertEqual(columns['a"b'], {"x": "x"})
        self.assertEqual(columns["v"], {"x": "x", "y": "y"})
        self.assertEqual(notnull_flag(self.conn, "v", "y"), 1)
        self.assertEqual(self.allowed("SELECT COUNT(y) FROM v"), [True])

    def test_generated_columns_shadow_boolean_literals(self) -> None:
        for storage in ("VIRTUAL", "STORED"):
            with self.subTest(storage=storage):
                ddl = f"CREATE TABLE t (x INT, true INT AS (x) {storage}, y INT AS (1) {storage} NOT NULL)"
                self.conn.execute(ddl)
                self.conn.execute("INSERT INTO t (x) VALUES (NULL), (1)")
                self.assertEqual(fetch_rows(self.conn, "SELECT COUNT(true), COUNT(*) FROM t"), [(1, 2)])
                self.assertEqual(self.allowed("SELECT COUNT(true) FROM t"), [False])
                self.assertEqual(self.allowed("SELECT COUNT(y) FROM t"), [True])
                self.conn.execute("DROP TABLE t")

    def test_generated_kelvin_sign_is_distinct_from_k(self) -> None:
        generated = '"K" INT AS (1) VIRTUAL NOT NULL'
        for columns in (f"{generated}, k INT", f"k INT, {generated}"):
            with self.subTest(columns=columns):
                self.conn.execute("DROP TABLE IF EXISTS t")
                self.conn.execute(f"CREATE TABLE t ({columns})")
                self.conn.execute("INSERT INTO t(k) VALUES (NULL), (2)")
                self.assertEqual(fetch_rows(self.conn, "SELECT COUNT(k), COUNT(*) FROM t"), [(1, 2)])
                self.assertEqual(self.allowed("SELECT COUNT(k) FROM t"), [False])
                self.assertEqual(notnull_flag(self.conn, "t", "K"), 0)
                _, catalog = load_schema_catalog(self.conn)
                self.assertEqual(catalog["t"], {"k": "k", "K": "K"})

    def test_ascii_case_matches_generated_column(self) -> None:
        self.conn.execute('CREATE TABLE t(x INT, "K" INT AS (1) VIRTUAL NOT NULL)')
        self.assertEqual(self.allowed("SELECT COUNT(k) FROM t"), [True])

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
