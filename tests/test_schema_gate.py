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


if __name__ == "__main__":
    unittest.main()
