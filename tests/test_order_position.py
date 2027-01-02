# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

import sqlite3
import unittest
from contextlib import closing

from schema_gate import scan_sql_text


class OrderPositionTests(unittest.TestCase):
    def test_order_position_refers_to_output_column(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE t(x INT NOT NULL, y INT)")
            conn.execute("INSERT INTO t VALUES (1, 4), (2, NULL)")
            query = "SELECT DISTINCT x, y AS value FROM t ORDER BY 2 LIMIT 1"
            self.assertIsNone(conn.execute(query).fetchone()[1])
            self.assertEqual(conn.execute("SELECT MIN(y) FROM t").fetchone()[0], 4)
            for order, allowed in (("2", False), ("1", True), ("02 NULLS LAST", True)):
                with self.subTest(order=order):
                    sql = query.replace("BY 2", f"BY {order}")
                    finding, = scan_sql_text(conn, sql, rules="rule13")
                    self.assertEqual(finding.allowed, allowed)

    def test_unknown_projection_is_not_a_constant(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE t(x INT NOT NULL, y INT)")
            for projection in ("*", "x + y AS total"):
                sql = f"SELECT {projection} FROM t ORDER BY 1 LIMIT 1"
                finding, = scan_sql_text(conn, sql, rules="rule13")
                self.assertFalse(finding.allowed)

    def test_compound_position_cannot_rely_on_last_branch(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript("""
                CREATE TABLE t(y INT);
                CREATE TABLE n(y INT NOT NULL);
                INSERT INTO t VALUES (NULL), (4);
                INSERT INTO n VALUES (3);
            """)
            for first, last in (("t", "n"), ("n", "t")):
                with self.subTest(first=first):
                    rows = f"SELECT y FROM {first} UNION ALL SELECT y FROM {last}"
                    sql = f"{rows} ORDER BY 1 LIMIT 1"
                    self.assertIsNone(conn.execute(sql).fetchone()[0])
                    self.assertEqual(conn.execute(f"SELECT MIN(y) FROM ({rows})").fetchone()[0], 3)
                    finding, = scan_sql_text(conn, sql, rules="rule13")
                    self.assertFalse(finding.allowed)
