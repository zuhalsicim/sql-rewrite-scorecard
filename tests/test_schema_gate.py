"""The Rule 1 schema gate must reject the counterexamples already in SCORECARD.md."""

from __future__ import annotations

import sqlite3
import unittest

from schema_gate import allow_not_in_to_not_exists


def _load(ddl: list[str]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    for stmt in ddl:
        conn.execute(stmt)
    return conn


def _rows(conn: sqlite3.Connection, query: str) -> list[tuple[object, ...]]:
    return conn.execute(query).fetchall()


NOT_IN = "SELECT x FROM l WHERE x NOT IN (SELECT y FROM r) ORDER BY x"
NOT_EXISTS = (
    "SELECT x FROM l WHERE NOT EXISTS (SELECT 1 FROM r WHERE r.y = l.x) ORDER BY x"
)


class TestRule1SchemaGate(unittest.TestCase):
    def test_subquery_null_counterexample_is_rejected_and_diverges(self) -> None:
        conn = _load(
            [
                "CREATE TABLE l (x INT);",
                "INSERT INTO l VALUES (1), (2), (3);",
                "CREATE TABLE r (y INT);",
                "INSERT INTO r VALUES (2), (NULL);",
            ]
        )
        try:
            decision = allow_not_in_to_not_exists(conn, "l", "x", "r", "y")
            self.assertFalse(decision.allowed)
            self.assertIn("r.y", decision.reason)
            self.assertEqual(_rows(conn, NOT_IN), [])
            self.assertEqual(_rows(conn, NOT_EXISTS), [(1,), (3,)])
        finally:
            conn.close()

    def test_outer_null_counterexample_is_rejected_and_diverges(self) -> None:
        conn = _load(
            [
                "CREATE TABLE l (x INT);",
                "INSERT INTO l VALUES (NULL);",
                "CREATE TABLE r (y INT NOT NULL);",
                "INSERT INTO r VALUES (2);",
            ]
        )
        try:
            decision = allow_not_in_to_not_exists(conn, "l", "x", "r", "y")
            self.assertFalse(decision.allowed)
            self.assertIn("l.x", decision.reason)
            self.assertNotIn("r.y", decision.reason)
            self.assertEqual(_rows(conn, NOT_IN), [])
            self.assertEqual(_rows(conn, NOT_EXISTS), [(None,)])
        finally:
            conn.close()

    def test_both_not_null_is_allowed_and_matches(self) -> None:
        conn = _load(
            [
                "CREATE TABLE l (x INT NOT NULL);",
                "INSERT INTO l VALUES (1), (2), (3);",
                "CREATE TABLE r (y INT NOT NULL);",
                "INSERT INTO r VALUES (2);",
            ]
        )
        try:
            decision = allow_not_in_to_not_exists(conn, "l", "x", "r", "y")
            self.assertTrue(decision.allowed)
            self.assertEqual(_rows(conn, NOT_IN), _rows(conn, NOT_EXISTS))
            self.assertEqual(_rows(conn, NOT_IN), [(1,), (3,)])
        finally:
            conn.close()

    def test_keyword_table_and_case_insensitive_column_names(self) -> None:
        conn = _load(
            [
                'CREATE TABLE "select" (X INT NOT NULL);',
                'INSERT INTO "select" VALUES (1), (2);',
                'CREATE TABLE "from" (Y INT NOT NULL);',
                'INSERT INTO "from" VALUES (2);',
            ]
        )
        try:
            decision = allow_not_in_to_not_exists(conn, "select", "x", "from", "y")
            self.assertTrue(decision.allowed)
        finally:
            conn.close()

    def test_mismatched_collation_is_rejected_and_diverges(self) -> None:
        conn = _load(
            [
                "CREATE TABLE l (x TEXT COLLATE BINARY NOT NULL);",
                "INSERT INTO l VALUES ('a');",
                "CREATE TABLE r (y TEXT COLLATE NOCASE NOT NULL);",
                "INSERT INTO r VALUES ('A');",
            ]
        )
        try:
            decision = allow_not_in_to_not_exists(conn, "l", "x", "r", "y")
            self.assertFalse(decision.allowed)
            self.assertIn("collation", decision.reason.lower())
            self.assertEqual(_rows(conn, NOT_IN), [("a",)])
            self.assertEqual(_rows(conn, NOT_EXISTS), [])
        finally:
            conn.close()

    def test_matching_nondefault_collation_is_allowed_and_matches(self) -> None:
        conn = _load(
            [
                "CREATE TABLE l (x TEXT COLLATE nocase NOT NULL);",
                "INSERT INTO l VALUES ('a'), ('b');",
                "CREATE TABLE r (y TEXT COLLATE NOCASE NOT NULL);",
                "INSERT INTO r VALUES ('A');",
            ]
        )
        try:
            decision = allow_not_in_to_not_exists(conn, "l", "x", "r", "y")
            self.assertTrue(decision.allowed)
            self.assertEqual(_rows(conn, NOT_IN), _rows(conn, NOT_EXISTS))
            self.assertEqual(_rows(conn, NOT_IN), [("b",)])
        finally:
            conn.close()

    def test_left_join_null_extended_not_null_column_is_rejected_and_diverges(
        self,
    ) -> None:
        conn = _load(
            [
                "CREATE TABLE s (id INT NOT NULL);",
                "CREATE TABLE m (id INT NOT NULL, x INT NOT NULL);",
                "CREATE TABLE r (y INT NOT NULL);",
                "INSERT INTO s VALUES (1), (2);",
                "INSERT INTO m VALUES (1, 10);",
                "INSERT INTO r VALUES (99);",
            ]
        )
        left_join_not_in = (
            "SELECT s.id, m.x "
            "FROM s "
            "LEFT JOIN m ON s.id = m.id "
            "WHERE m.x NOT IN (SELECT y FROM r) "
            "ORDER BY s.id"
        )
        left_join_not_exists = (
            "SELECT s.id, m.x "
            "FROM s "
            "LEFT JOIN m ON s.id = m.id "
            "WHERE NOT EXISTS (SELECT 1 FROM r WHERE r.y = m.x) "
            "ORDER BY s.id"
        )
        try:
            by_query = allow_not_in_to_not_exists(
                conn, "m", "x", "r", "y", query=left_join_not_in
            )
            self.assertFalse(by_query.allowed)
            self.assertIn("m.x", by_query.reason)
            self.assertIn("outer join", by_query.reason.lower())

            by_flag = allow_not_in_to_not_exists(
                conn, "m", "x", "r", "y", outer_null_extended=True
            )
            self.assertFalse(by_flag.allowed)
            self.assertIn("m.x", by_flag.reason)

            self.assertEqual(_rows(conn, left_join_not_in), [(1, 10)])
            self.assertEqual(_rows(conn, left_join_not_exists), [(1, 10), (2, None)])
        finally:
            conn.close()

    def test_left_join_preserved_side_is_allowed_and_matches(self) -> None:
        conn = _load(
            [
                "CREATE TABLE s (id INT NOT NULL);",
                "CREATE TABLE m (id INT NOT NULL, x INT NOT NULL);",
                "CREATE TABLE r (y INT NOT NULL);",
                "INSERT INTO s VALUES (1), (2);",
                "INSERT INTO m VALUES (1, 10);",
                "INSERT INTO r VALUES (1);",
            ]
        )
        preserved_not_in = (
            "SELECT s.id, m.x "
            "FROM s "
            "LEFT JOIN m ON s.id = m.id "
            "WHERE s.id NOT IN (SELECT y FROM r) "
            "ORDER BY s.id"
        )
        preserved_not_exists = (
            "SELECT s.id, m.x "
            "FROM s "
            "LEFT JOIN m ON s.id = m.id "
            "WHERE NOT EXISTS (SELECT 1 FROM r WHERE r.y = s.id) "
            "ORDER BY s.id"
        )
        try:
            decision = allow_not_in_to_not_exists(
                conn, "s", "id", "r", "y", query=preserved_not_in
            )
            self.assertTrue(decision.allowed)
            self.assertEqual(_rows(conn, preserved_not_in), [(2, None)])
            self.assertEqual(
                _rows(conn, preserved_not_in), _rows(conn, preserved_not_exists)
            )
        finally:
            conn.close()

    def test_outer_join_variants_aliases_and_inner_join(self) -> None:
        conn = _load(
            [
                "CREATE TABLE a (id INT NOT NULL);",
                "CREATE TABLE s (id INT NOT NULL);",
                "CREATE TABLE m (id INT NOT NULL, x INT NOT NULL);",
                "CREATE TABLE r (y INT NOT NULL);",
            ]
        )
        try:
            right_join = (
                "SELECT m.x FROM m RIGHT JOIN s ON s.id = m.id "
                "WHERE m.x NOT IN (SELECT y FROM r)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "m", "x", "r", "y", query=right_join
                ).allowed
            )

            full_join = (
                "SELECT s.id, m.x FROM s FULL OUTER JOIN m ON s.id = m.id "
                "WHERE s.id NOT IN (SELECT y FROM r)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "s", "id", "r", "y", query=full_join
                ).allowed
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "m", "x", "r", "y", query=full_join
                ).allowed
            )

            self_join = (
                "SELECT m1.x, m2.x FROM m AS m1 LEFT JOIN m AS m2 ON m1.id = m2.id "
                "WHERE m2.x NOT IN (SELECT y FROM r)"
            )
            self.assertTrue(
                allow_not_in_to_not_exists(
                    conn, "m", "x", "r", "y", query=self_join, outer_alias="m1"
                ).allowed
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "m", "x", "r", "y", query=self_join, outer_alias="m2"
                ).allowed
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "m", "x", "r", "y", query=self_join
                ).allowed
            )

            nested_join = (
                "SELECT a.id, m.x FROM a "
                "LEFT JOIN (s INNER JOIN m ON s.id = m.id) ON a.id = s.id "
                "WHERE m.x NOT IN (SELECT y FROM r)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "m", "x", "r", "y", query=nested_join
                ).allowed
            )

            inner_join = (
                "SELECT s.id, m.x FROM s INNER JOIN m ON s.id = m.id "
                "WHERE m.x NOT IN (SELECT y FROM r)"
            )
            self.assertTrue(
                allow_not_in_to_not_exists(
                    conn, "m", "x", "r", "y", query=inner_join
                ).allowed
            )

            cte_left_join = (
                "WITH j AS (SELECT s.id, m.x FROM s LEFT JOIN m ON s.id = m.id) "
                "SELECT id, x FROM j WHERE x NOT IN (SELECT y FROM r)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "m", "x", "r", "y", query=cte_left_join
                ).allowed
            )

            natural_left_join = (
                "SELECT s.id, m.x FROM s NATURAL LEFT JOIN m "
                "WHERE m.x NOT IN (SELECT y FROM r)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "m", "x", "r", "y", query=natural_left_join
                ).allowed
            )

            comment_and_string = (
                "SELECT m.x, 'LEFT JOIN m' FROM m -- LEFT JOIN m\n"
                "WHERE m.x NOT IN (SELECT y FROM r)"
            )
            self.assertTrue(
                allow_not_in_to_not_exists(
                    conn, "m", "x", "r", "y", query=comment_and_string
                ).allowed
            )

            unknown_source = "SELECT s.id FROM s WHERE s.id NOT IN (SELECT y FROM r)"
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "m", "x", "r", "y", query=unknown_source
                ).allowed
            )
        finally:
            conn.close()

    def test_inner_left_join_null_extended_not_null_column_is_rejected_and_diverges(
        self,
    ) -> None:
        conn = _load(
            [
                "CREATE TABLE l (x INT NOT NULL);",
                "CREATE TABLE r (id INT NOT NULL, y INT NOT NULL);",
                "CREATE TABLE s (id INT NOT NULL, y INT NOT NULL);",
                "INSERT INTO l VALUES (1), (2);",
                "INSERT INTO r VALUES (1, 10), (2, 20);",
                "INSERT INTO s VALUES (1, 1);",
            ]
        )
        inner_left_join_not_in = (
            "SELECT l.x "
            "FROM l "
            "WHERE l.x NOT IN (SELECT s.y FROM r LEFT JOIN s ON r.id = s.id) "
            "ORDER BY l.x"
        )
        inner_left_join_not_exists = (
            "SELECT l.x "
            "FROM l "
            "WHERE NOT EXISTS ("
            "SELECT 1 FROM r LEFT JOIN s ON r.id = s.id WHERE s.y = l.x"
            ") "
            "ORDER BY l.x"
        )
        try:
            by_query = allow_not_in_to_not_exists(
                conn, "l", "x", "s", "y", query=inner_left_join_not_in
            )
            self.assertFalse(by_query.allowed)
            self.assertIn("s.y", by_query.reason)
            self.assertIn("outer join", by_query.reason.lower())
            self.assertIn("subquery", by_query.reason.lower())

            by_flag = allow_not_in_to_not_exists(
                conn, "l", "x", "s", "y", inner_null_extended=True
            )
            self.assertFalse(by_flag.allowed)
            self.assertIn("s.y", by_flag.reason)

            self.assertEqual(_rows(conn, inner_left_join_not_in), [])
            self.assertEqual(_rows(conn, inner_left_join_not_exists), [(2,)])
        finally:
            conn.close()

    def test_inner_left_join_preserved_side_is_allowed_and_matches(self) -> None:
        conn = _load(
            [
                "CREATE TABLE l (x INT NOT NULL);",
                "CREATE TABLE r (id INT NOT NULL, y INT NOT NULL);",
                "CREATE TABLE s (id INT NOT NULL, y INT NOT NULL);",
                "INSERT INTO l VALUES (1), (10), (30);",
                "INSERT INTO r VALUES (1, 10), (2, 20);",
                "INSERT INTO s VALUES (1, 1);",
            ]
        )
        inner_preserved_not_in = (
            "SELECT l.x "
            "FROM l "
            "WHERE l.x NOT IN (SELECT r.y FROM r LEFT JOIN s ON r.id = s.id) "
            "ORDER BY l.x"
        )
        inner_preserved_not_exists = (
            "SELECT l.x "
            "FROM l "
            "WHERE NOT EXISTS ("
            "SELECT 1 FROM r LEFT JOIN s ON r.id = s.id WHERE r.y = l.x"
            ") "
            "ORDER BY l.x"
        )
        try:
            decision = allow_not_in_to_not_exists(
                conn, "l", "x", "r", "y", query=inner_preserved_not_in
            )
            self.assertTrue(decision.allowed)
            self.assertIn("neither column is null-extended", decision.reason.lower())
            self.assertEqual(_rows(conn, inner_preserved_not_in), [(1,), (30,)])
            self.assertEqual(
                _rows(conn, inner_preserved_not_in),
                _rows(conn, inner_preserved_not_exists),
            )
        finally:
            conn.close()

    def test_inner_outer_join_variants_aliases_nested_cte_and_scope_separation(
        self,
    ) -> None:
        conn = _load(
            [
                "CREATE TABLE a (id INT NOT NULL);",
                "CREATE TABLE l (x INT NOT NULL);",
                "CREATE TABLE r (id INT NOT NULL, y INT NOT NULL);",
                "CREATE TABLE s (id INT NOT NULL, y INT NOT NULL);",
            ]
        )
        try:
            inner_right_join = (
                "SELECT l.x FROM l "
                "WHERE l.x NOT IN (SELECT s.y FROM s RIGHT JOIN r ON r.id = s.id)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=inner_right_join
                ).allowed
            )
            self.assertTrue(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "r", "y", query=inner_right_join
                ).allowed
            )

            inner_full_join = (
                "SELECT l.x FROM l "
                "WHERE l.x NOT IN (SELECT s.y FROM r FULL OUTER JOIN s ON r.id = s.id)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "r", "y", query=inner_full_join
                ).allowed
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=inner_full_join
                ).allowed
            )

            inner_natural_left = (
                "SELECT l.x FROM l "
                "WHERE l.x NOT IN (SELECT s.y FROM r NATURAL LEFT JOIN s)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=inner_natural_left
                ).allowed
            )

            inner_nested_join = (
                "SELECT l.x FROM l WHERE l.x NOT IN ("
                "SELECT s.y FROM a "
                "LEFT JOIN (r INNER JOIN s ON r.id = s.id) ON a.id = r.id"
                ")"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=inner_nested_join
                ).allowed
            )

            inner_inner_join = (
                "SELECT l.x FROM l "
                "WHERE l.x NOT IN (SELECT s.y FROM r INNER JOIN s ON r.id = s.id)"
            )
            self.assertTrue(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=inner_inner_join
                ).allowed
            )

            inner_self_join = (
                "SELECT l.x FROM l WHERE l.x NOT IN ("
                "SELECT s2.y FROM s AS s1 LEFT JOIN s AS s2 ON s1.id = s2.id"
                ")"
            )
            self.assertTrue(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=inner_self_join, inner_alias="s1"
                ).allowed
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=inner_self_join, inner_alias="s2"
                ).allowed
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=inner_self_join
                ).allowed
            )

            outer_cte_for_inner = (
                "WITH j AS (SELECT r.id, s.y FROM r LEFT JOIN s ON r.id = s.id) "
                "SELECT l.x FROM l WHERE l.x NOT IN (SELECT y FROM j)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=outer_cte_for_inner
                ).allowed
            )
            self.assertTrue(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "r", "y", query=outer_cte_for_inner
                ).allowed
            )

            inner_cte = (
                "SELECT l.x FROM l WHERE l.x NOT IN ("
                "WITH j AS (SELECT r.id, s.y FROM r LEFT JOIN s ON r.id = s.id) "
                "SELECT y FROM j"
                ")"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=inner_cte
                ).allowed
            )

            inner_derived = (
                "SELECT l.x FROM l WHERE l.x NOT IN ("
                "SELECT sub.y FROM (SELECT r.id, s.y FROM r LEFT JOIN s ON r.id = s.id) AS sub"
                ")"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=inner_derived
                ).allowed
            )

            paren_and_list_not_in = (
                "SELECT l.x FROM l "
                "WHERE l.x NOT IN (1, 2) "
                "AND (l.x NOT IN (SELECT s.y FROM r LEFT JOIN s ON r.id = s.id))"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=paren_and_list_not_in
                ).allowed
            )

            inner_union = (
                "SELECT l.x FROM l WHERE l.x NOT IN ("
                "SELECT y FROM r UNION SELECT s.y FROM r LEFT JOIN s ON r.id = s.id"
                ")"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=inner_union
                ).allowed
            )

            outer_null_ext_inner_clean = (
                "SELECT r.id FROM r LEFT JOIN s ON r.id = s.id "
                "WHERE r.id NOT IN (SELECT s.y FROM s)"
            )
            self.assertTrue(
                allow_not_in_to_not_exists(
                    conn, "r", "id", "s", "y", query=outer_null_ext_inner_clean
                ).allowed
            )

            outer_clean_inner_null_ext = (
                "SELECT s.y FROM s "
                "WHERE s.y NOT IN (SELECT s.y FROM r LEFT JOIN s ON r.id = s.id)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "s", "y", "s", "y", query=outer_clean_inner_null_ext
                ).allowed
            )

            missing_subquery = "SELECT l.x FROM l"
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=missing_subquery
                ).allowed
            )

            missing_inner_source = (
                "SELECT l.x FROM l WHERE l.x NOT IN (SELECT id FROM a)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(
                    conn, "l", "x", "s", "y", query=missing_inner_source
                ).allowed
            )
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
