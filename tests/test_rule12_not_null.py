# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 12: AVG over a column filtered with IS NOT NULL."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

from tests._helpers import load_db


class TestRule12NotNullFilter(unittest.TestCase):
    def test_rule12_avg_is_not_null_filter(self) -> None:
        conn = load_db(
            [
                "CREATE TABLE s (id INT NOT NULL);",
                "CREATE TABLE m (id INT NOT NULL, x REAL NOT NULL, note REAL, num INTEGER);",
            ]
        )
        try:
            for sql, expected in (
                ("SELECT AVG(m.note) FROM m WHERE m.note IS NOT NULL", True),
                ("SELECT AVG(m.x) FROM s LEFT JOIN m ON s.id = m.id WHERE m.x IS NOT NULL", True),
                ("SELECT AVG(m.num) FROM m WHERE m.num IS NOT NULL", False),
                ("SELECT AVG(m.note) FROM m WHERE m.note IS NOT NULL OR m.id = 1", False),
                ("SELECT (SELECT AVG(s.id) FROM m WHERE s.id IS NOT NULL) FROM s", False),
                ("SELECT AVG(m.note) OVER () FROM m WHERE m.note IS NOT NULL GROUP BY ROLLUP(m.note)", False),
            ):
                with self.subTest(sql=sql):
                    found = scan_sql_text(conn, sql, rules="rule12")
                    self.assertEqual(len(found), 1)
                    self.assertEqual(found[0].allowed, expected)
        finally:
            conn.close()

    def test_rule12_filter_on_another_database_is_blocked(self) -> None:
        conn = load_db(["CREATE TABLE a (x REAL);"])
        try:
            conn.execute("CREATE TEMP TABLE a (x REAL)")
            sql = "SELECT AVG(main.a.x) FROM main.a, temp.a WHERE temp.a.x IS NOT NULL"
            found = scan_sql_text(conn, sql, rules="rule12")
            self.assertEqual([item.allowed for item in found], [False])
        finally:
            conn.close() 


if __name__ == "__main__":
    unittest.main()