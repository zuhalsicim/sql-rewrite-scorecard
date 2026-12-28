# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""NOT IN over a subquery with a constant COALESCE fallback."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

from tests._helpers import fetch_rows, load_db


class TestRule1Coalesce(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = load_db([
            "CREATE TABLE l (x INT NOT NULL, n INT);",
            "INSERT INTO l VALUES (1, 1), (2, NULL), (3, 3);",
            "CREATE TABLE r (y INT, z INT);",
            "INSERT INTO r VALUES (2, NULL), (NULL, NULL);",
        ])
        self.addCleanup(self.conn.close)

    def test_coalesce_subquery_gate(self) -> None:
        prefix = "SELECT x FROM l WHERE x NOT IN (SELECT "
        safe = "rule01_sound_not_null"
        cases = (
            ("COALESCE(y, 0) FROM r", True, safe),
            ("coalesce(y, z, -1) AS c FROM r", True, safe),
            ("(COALESCE(NULLIF(y, 2), z, (0))) c FROM r", True, safe),
            ("COALESCE(y, 'a,b') FROM r", True, safe),
            ("COALESCE(y, NULL) FROM r", False, ""),
            ("COALESCE(0, NULL) FROM r", False, ""),
            ("COALESCE(y, z) FROM r", False, ""),
            ("COALESCE(y, NULLIF(z, 0)) FROM r", False, ""),
            ("COALESCE(y, 0) + z FROM r", False, ""),
            ("COALESCE(y, 0), z FROM r", False, ""),
            ("COALESCE(y, 0) FROM r UNION SELECT y FROM r", False,
             "rule01_unsound_nullable"),
            ("COALESCE(y, 0) FROM r GROUP BY ROLLUP (COALESCE(y, 0))", False,
             "rule01_unsound_nullable"),
        )
        for projection, allowed, theorem in cases:
            with self.subTest(projection=projection):
                found = [f for f in scan_sql_text(self.conn, prefix + projection + ")") if f.rule == "rule01"]
                self.assertEqual([(f.allowed, f.lean_theorem) for f in found], [(allowed, theorem)])
                if allowed:
                    self.assertIn("COALESCE", found[0].reason)

    def test_outer_nullability(self) -> None:
        cases = (
            ("SELECT x FROM l WHERE n NOT IN (SELECT COALESCE(y, 0) FROM r)",
             False, "rule01_unsound_outer_null"),
            ("SELECT l.x FROM r LEFT JOIN l ON l.x = r.y WHERE l.x NOT IN (SELECT COALESCE(y, 0) FROM r)",
             False, "rule01_unsound_outer_null"),
            ("SELECT x FROM l WHERE NOT (n IN (SELECT COALESCE(y, 0) FROM r) AND n IS NOT NULL)",
             True, "rule01_sound_guarded"),
        )
        for query, allowed, theorem in cases:
            with self.subTest(query=query):
                found = [f for f in scan_sql_text(self.conn, query) if f.rule == "rule01"]
                self.assertEqual([(f.allowed, f.lean_theorem) for f in found], [(allowed, theorem)])

    def test_sqlite_oracle(self) -> None:
        not_in = "SELECT x FROM l WHERE x NOT IN (SELECT COALESCE(y, 0) FROM r) ORDER BY x"
        not_exists = "SELECT x FROM l WHERE NOT EXISTS (SELECT 1 FROM r WHERE l.x = COALESCE(y, 0)) ORDER BY x"
        self.assertEqual(fetch_rows(self.conn, not_in), [(1,), (3,)])
        self.assertEqual(fetch_rows(self.conn, not_in), fetch_rows(self.conn, not_exists))
        self.assertEqual(fetch_rows(self.conn, not_in.replace("COALESCE(y, 0)", "COALESCE(y, NULL)")), [])
        self.assertEqual(fetch_rows(self.conn, not_exists.replace("COALESCE(y, 0)", "COALESCE(y, NULL)")),
                         [(1,), (3,)])
        self.assertEqual(fetch_rows(self.conn, not_in.replace("WHERE x NOT IN", "WHERE n NOT IN")), [(1,), (3,)])
        self.assertEqual(fetch_rows(self.conn, not_exists.replace("l.x =", "l.n =")), [(1,), (2,), (3,)])
        self.conn.execute("DELETE FROM r")
        self.assertEqual(fetch_rows(self.conn, not_in), [(1,), (2,), (3,)])
        self.assertEqual(fetch_rows(self.conn, not_in), fetch_rows(self.conn, not_exists))


if __name__ == "__main__":
    unittest.main()
