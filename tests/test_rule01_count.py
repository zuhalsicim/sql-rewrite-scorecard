# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""NOT IN over a subquery that selects COUNT(*)."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

from tests._helpers import fetch_rows, load_db


class TestRule1CountStar(unittest.TestCase):
    def test_count_star_subquery(self) -> None:
        conn = load_db(
            [
                "CREATE TABLE l (x INT NOT NULL, n INT);",
                "INSERT INTO l VALUES (0, 0), (1, NULL), (2, 2);",
                "CREATE TABLE r (y INT);",
                "INSERT INTO r VALUES (NULL), (NULL);",
            ]
        )
        safe = "rule01_sound_not_null"
        outer_null = "rule01_unsound_outer_null"
        cases = (
            ("SELECT x FROM l WHERE x NOT IN (SELECT COUNT(*) FROM r)", True, safe),
            ("SELECT x FROM l WHERE x NOT IN (SELECT count(*) AS c FROM r GROUP BY y)", True, safe),
            ("SELECT x FROM l WHERE x NOT IN (SELECT COUNT(*) FROM r GROUP BY ROLLUP (y))", True, safe),
            ("SELECT x FROM l WHERE n NOT IN (SELECT COUNT(*) FROM r)", False, outer_null),
            ("SELECT x FROM l WHERE x NOT IN (SELECT COUNT(*) + y FROM r)", False, ""),
            ("SELECT x FROM l WHERE x NOT IN (SELECT COUNT(*) OVER () FROM r)", False, ""),
            ("SELECT x FROM l WHERE x NOT IN (SELECT COUNT(*) FROM r UNION SELECT y FROM r)", False,
             "rule01_unsound_nullable"),
        )
        try:
            for query, allowed, theorem in cases:
                with self.subTest(query=query):
                    found = [(f.allowed, f.lean_theorem) for f in scan_sql_text(conn, query)]
                    self.assertEqual(found, [(allowed, theorem)])

            # An aggregate cannot go in WHERE, so the NOT EXISTS form compares it in HAVING.
            not_exists = "SELECT x FROM l WHERE NOT EXISTS (SELECT 1 FROM r GROUP BY y HAVING COUNT(*) = l.x)"
            self.assertEqual(fetch_rows(conn, cases[1][0]), [(0,), (1,)])
            self.assertEqual(fetch_rows(conn, not_exists), [(0,), (1,)])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
