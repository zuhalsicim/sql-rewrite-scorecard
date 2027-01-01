# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for Rule 13: MIN(x) vs ORDER BY x ASC LIMIT 1 / FETCH FIRST 1 ROW ONLY."""

from __future__ import annotations

import sqlite3
import unittest
from contextlib import closing

from schema_gate import scan_sql_text

from sql_rewrite_scorecard.rule13_min_limit import _resolve_order_alias
from sql_rewrite_scorecard.tokens import tokenize_sql
from tests._helpers import multi_rule_schema_conn


class TestRule13MinLimit(unittest.TestCase):
    def test_sound_not_null_and_nullable_blocked(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            sound = scan_sql_text(conn, "SELECT m.x FROM m ORDER BY m.x ASC LIMIT 1")
            self.assertEqual(len(sound), 1)
            self.assertTrue(sound[0].allowed)
            self.assertEqual(sound[0].rule, "rule13")
            self.assertEqual(sound[0].lean_theorem, "rule13_sound_not_null")
            self.assertEqual(sound[0].display_expression(), "ORDER BY m.x ASC LIMIT 1")

            implicit_asc = scan_sql_text(conn, "SELECT m.x FROM m ORDER BY m.x LIMIT 1")
            self.assertEqual(len(implicit_asc), 1)
            self.assertTrue(implicit_asc[0].allowed)

            nullable = scan_sql_text(conn, "SELECT m.note FROM m ORDER BY m.note ASC LIMIT 1")
            self.assertEqual(len(nullable), 1)
            self.assertFalse(nullable[0].allowed)
            self.assertEqual(nullable[0].rule, "rule13")
            self.assertEqual(nullable[0].lean_theorem, "rule13_unsound_nullable")
            self.assertIn("nullable", nullable[0].reason.lower())
        finally:
            conn.close()

    def test_is_not_null_and_nulls_last_allow(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            where_nn = scan_sql_text(
                conn,
                "SELECT m.note FROM m WHERE m.note IS NOT NULL ORDER BY m.note ASC LIMIT 1",
                rules="rule13",
            )
            self.assertEqual(len(where_nn), 1)
            self.assertTrue(where_nn[0].allowed)
            self.assertEqual(where_nn[0].lean_theorem, "rule13_sound_not_null")

            nulls_last = scan_sql_text(
                conn,
                "SELECT m.note FROM m ORDER BY m.note ASC NULLS LAST LIMIT 1",
                rules="rule13",
            )
            self.assertEqual(len(nulls_last), 1)
            self.assertTrue(nulls_last[0].allowed)
            self.assertEqual(nulls_last[0].lean_theorem, "rule13_sound_not_null")

            nulls_first = scan_sql_text(
                conn,
                "SELECT m.note FROM m ORDER BY m.note ASC NULLS FIRST LIMIT 1",
                rules="rule13",
            )
            self.assertEqual(len(nulls_first), 1)
            self.assertFalse(nulls_first[0].allowed)
            self.assertEqual(nulls_first[0].lean_theorem, "rule13_unsound_nullable")
        finally:
            conn.close()

    def test_outer_join_fail_closed_and_non_matching_queries_ignored(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            outer_ext = scan_sql_text(
                conn,
                "SELECT m.x FROM s LEFT JOIN m ON s.id = m.id ORDER BY m.x ASC LIMIT 1",
                rules="rule13",
            )
            self.assertEqual(len(outer_ext), 1)
            self.assertFalse(outer_ext[0].allowed)
            self.assertEqual(outer_ext[0].lean_theorem, "rule13_unsound_nullable")
            self.assertIn("outer join", outer_ext[0].reason.lower())

            outer_guarded = scan_sql_text(
                conn,
                "SELECT m.x FROM s LEFT JOIN m ON s.id = m.id WHERE m.x IS NOT NULL ORDER BY m.x ASC LIMIT 1",
                rules="rule13",
            )
            self.assertEqual(len(outer_guarded), 1)
            self.assertTrue(outer_guarded[0].allowed)

            cte_blocked = scan_sql_text(
                conn,
                "WITH c AS (SELECT x FROM m) SELECT x FROM c ORDER BY x ASC LIMIT 1",
                rules="rule13",
            )
            self.assertEqual(len(cte_blocked), 1)
            self.assertFalse(cte_blocked[0].allowed)
            self.assertEqual(cte_blocked[0].lean_theorem, "rule13_unsound_nullable")

            ignored_desc = scan_sql_text(conn, "SELECT m.note FROM m ORDER BY m.note DESC LIMIT 1", rules="rule13")
            ignored_limit2 = scan_sql_text(conn, "SELECT m.note FROM m ORDER BY m.note ASC LIMIT 2", rules="rule13")
            ignored_offset = scan_sql_text(
                conn, "SELECT m.note FROM m ORDER BY m.note ASC LIMIT 1 OFFSET 1", rules="rule13"
            )
            self.assertEqual(ignored_desc, [])
            self.assertEqual(ignored_limit2, [])
            self.assertEqual(ignored_offset, [])
        finally:
            conn.close()

    def test_fetch_first_row_only(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            for fetch_clause in (
                "FETCH FIRST 1 ROW ONLY",
                "FETCH FIRST 1 ROWS ONLY",
                "FETCH NEXT 1 ROW ONLY",
                "FETCH NEXT 1 ROWS ONLY",
            ):
                nullable = scan_sql_text(
                    conn,
                    f"SELECT m.note FROM m ORDER BY m.note ASC {fetch_clause}",
                    rules="rule13",
                )
                self.assertEqual(len(nullable), 1, fetch_clause)
                self.assertFalse(nullable[0].allowed, fetch_clause)
            not_null = scan_sql_text(
                conn,
                "SELECT m.x FROM m ORDER BY m.x ASC OFFSET 0 FETCH NEXT 1 ROW ONLY",
                rules="rule13",
            )
            self.assertEqual(len(not_null), 1)
            self.assertTrue(not_null[0].allowed)
            self.assertEqual(not_null[0].lean_theorem, "rule13_sound_not_null")
            nulls_last = scan_sql_text(
                conn,
                "SELECT m.note FROM m ORDER BY m.note ASC NULLS LAST OFFSET 0 ROWS FETCH FIRST 1 ROW ONLY",
                rules="rule13",
            )
            self.assertEqual(len(nulls_last), 1)
            self.assertTrue(nulls_last[0].allowed)
            self.assertEqual(nulls_last[0].rule, "rule13")

            for sql in ("SELECT m.note FROM m ORDER BY m.note ASC FETCH FIRST 1 ROW WITH TIES",
                        "SELECT m.note FROM m ORDER BY m.note ASC OFFSET 1 ROW FETCH FIRST 1 ROW ONLY"):
                self.assertEqual(scan_sql_text(conn, sql, rules="rule13"), [], sql)
        finally:
            conn.close()


    def test_fetch_alias_is_not_a_fetch_clause(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            for sql in (
                "SELECT m.note AS fetch FROM m ORDER BY m.note ASC LIMIT 1",
                "SELECT m.note fetch FROM m ORDER BY m.note ASC LIMIT 1",
                "SELECT m.note AS fetch FROM m ORDER BY m.note ASC "
                "FETCH FIRST 1 ROW ONLY",
            ):
                findings = scan_sql_text(conn, sql, rules="rule13")
                self.assertEqual(len(findings), 1, sql)
                self.assertFalse(findings[0].allowed, sql)
                self.assertEqual(findings[0].rule, "rule13", sql)
        finally:
            conn.close()

    def test_order_by_output_alias_resolution(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute(
                "CREATE TABLE t (x INT NOT NULL, y INT)"
            )

            cases = (
                ("SELECT y AS x FROM t ORDER BY x ASC LIMIT 1",
                False, "t.y"),

                ("SELECT y x FROM t ORDER BY x ASC LIMIT 1",
                False, "t.y"),

                ('SELECT y AS "X" FROM t ORDER BY x ASC LIMIT 1',
                False, "t.y"),

                ("SELECT x AS y FROM t ORDER BY y ASC LIMIT 1",
                True, "t.x"),

                ("SELECT x AS value FROM t ORDER BY value ASC LIMIT 1",
                True, "t.x"),

                ("SELECT x AS y FROM t ORDER BY t.x ASC LIMIT 1",
                True, "t.x"),

                ("SELECT y AS x FROM t ORDER BY x ASC NULLS LAST LIMIT 1",
                True, "t.y"),

                ("SELECT y AS x FROM t WHERE x IS NOT NULL "
                "ORDER BY x ASC LIMIT 1",
                False, "t.y"),

                ("SELECT y AS x FROM t WHERE y IS NOT NULL "
                "ORDER BY x ASC LIMIT 1",
                True, "t.y"),
                (
                    "SELECT y AS x FROM t ORDER BY x ASC FETCH FIRST 1 ROW ONLY",
                    False, "t.y",
                ),
                (
                    "SELECT x AS y FROM t ORDER BY y ASC FETCH NEXT 1 ROW ONLY",
                    True, "t.x",
                ),
                (
                    "SELECT y AS x FROM t ORDER BY x ASC "
                    "NULLS LAST OFFSET 0 ROWS FETCH FIRST 1 ROW ONLY",
                    True, "t.y",
                ),
            )

            for query, allowed, column in cases:
                with self.subTest(query=query):
                    findings = scan_sql_text(
                        conn, query, rules="rule13"
                    )

                    self.assertEqual(len(findings), 1)
                    self.assertEqual(findings[0].rule, "rule13")
                    self.assertEqual(findings[0].allowed, allowed)
                    self.assertEqual(findings[0].outer_column, column)

    def test_order_by_alias_sqlite_oracle(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript("""
                CREATE TABLE t (x INT NOT NULL, y INT);
                INSERT INTO t VALUES (1, NULL), (2, 7);
            """)

            cases = (
                (
                    "SELECT y AS x FROM t ORDER BY x ASC LIMIT 1",
                    "SELECT MIN(y) AS x FROM t",
                    [(None,)],
                    [(7,)],
                ),
                (
                    "SELECT x AS y FROM t ORDER BY y ASC LIMIT 1",
                    "SELECT MIN(x) AS y FROM t",
                    [(1,)],
                    [(1,)],
                ),
                (
                    "SELECT y AS x FROM t "
                    "ORDER BY x ASC NULLS LAST LIMIT 1",
                    "SELECT MIN(y) AS x FROM t",
                    [(7,)],
                    [(7,)],
                ),
                (
                    "SELECT y AS x FROM t WHERE x IS NOT NULL "
                    "ORDER BY x ASC LIMIT 1",
                    "SELECT MIN(y) AS x FROM t WHERE x IS NOT NULL",
                    [(None,)],
                    [(7,)],
                ),
                (
                    "SELECT y AS x FROM t WHERE y IS NOT NULL "
                    "ORDER BY x ASC LIMIT 1",
                    "SELECT MIN(y) AS x FROM t WHERE y IS NOT NULL",
                    [(7,)],
                    [(7,)],
                ),
            )

            for original, rewrite, expected_original, expected_rewrite in cases:
                with self.subTest(query=original):
                    self.assertEqual(
                        conn.execute(original).fetchall(),
                        expected_original,
                    )
                    self.assertEqual(
                        conn.execute(rewrite).fetchall(),
                        expected_rewrite,
                    )

    def test_order_by_alias_edge_cases(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE t (x INT NOT NULL, y INT)")

            cases = (
                ("SELECT NULLIF(x, 1) AS x FROM t ORDER BY x ASC LIMIT 1",
                False),

                ("SELECT y + 0 x FROM t ORDER BY x ASC LIMIT 1",
                False),

                ("SELECT x AS y, y FROM t ORDER BY y ASC LIMIT 1",
                False),

                ("SELECT *, x AS y FROM t ORDER BY y ASC LIMIT 1",
                False),

                ("SELECT t.y AS x FROM t ORDER BY x ASC LIMIT 1",
                False),

                ("SELECT DISTINCT x AS value FROM t ORDER BY value ASC LIMIT 1",
                True),

                ("SELECT y AS 'x' FROM t ORDER BY x ASC LIMIT 1",
                False),

                ("SELECT y AS [x] FROM t ORDER BY x ASC LIMIT 1",
                False),

                ("SELECT x AS y FROM t ORDER BY t.y ASC LIMIT 1",
                False),
            )

            for query, allowed in cases:
                with self.subTest(query=query):
                    findings = scan_sql_text(
                        conn, query, rules="rule13"
                    )
                    self.assertEqual(len(findings), 1)
                    self.assertEqual(findings[0].allowed, allowed)

            for query in (
                "SELECT y AS x FROM t ORDER BY x DESC LIMIT 1",
                "SELECT y AS x FROM t ORDER BY x ASC LIMIT 2",
            ):
                with self.subTest(query=query):
                    self.assertEqual(
                        scan_sql_text(conn, query, rules="rule13"),
                        [],
                    )

    def test_order_alias_non_select_input(self) -> None:
        order_tokens = tokenize_sql("x")
        self.assertEqual(
            _resolve_order_alias(
                tokenize_sql("VALUES (1)"),
                order_tokens,
            ),
            (order_tokens, False),
        )

    def test_order_alias_after_is_distinct_from(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE t (id INT NOT NULL, a INT, b INT, y INT)")
            cases = (
                (
                    "SELECT CASE WHEN a IS DISTINCT FROM b THEN 1 ELSE 0 END AS flag, "
                    "id AS score FROM t ORDER BY score ASC LIMIT 1",
                    True,
                    "t.id",
                    "rule13_sound_not_null",
                ),
                (
                    "SELECT CASE WHEN a IS NOT DISTINCT FROM b THEN 1 ELSE 0 END AS flag, "
                    "y AS score FROM t ORDER BY score ASC LIMIT 1",
                    False,
                    "t.y",
                    None,
                ),
                (
                    'SELECT id AS "distinct" FROM t ORDER BY "distinct" ASC LIMIT 1',
                    True,
                    "t.id",
                    "rule13_sound_not_null",
                ),
            )
            for query, allowed, column, expected_reason in cases:
                with self.subTest(query=query):
                    findings = scan_sql_text(conn, query, rules="rule13")
                    self.assertEqual(len(findings), 1)
                    self.assertEqual(findings[0].allowed, allowed)
                    self.assertEqual(findings[0].outer_column, column)
                    if expected_reason is not None:
                        self.assertIn("Allowed:", findings[0].reason)
                    else:
                        self.assertNotIn("missing column", findings[0].reason)

    def test_unary_plus_sort_position(self) -> None:
        """Rule 13 must check the column at the sort position for ORDER BY +N."""
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE t(x INT NOT NULL, y INT)")
            conn.execute("INSERT INTO t VALUES (1, 4), (2, NULL)")

            cases = (
                # (query, allowed, col, theorem)
                (
                    "SELECT DISTINCT x, y AS value FROM t ORDER BY +2 LIMIT 1",
                    False, "t.y", "rule13_unsound_nullable",
                ),
                (
                    "SELECT DISTINCT x, y AS value FROM t ORDER BY +1 LIMIT 1",
                    True, "t.x", "rule13_sound_not_null",
                ),
                # +2 NULLS LAST is safe even though y is nullable
                (
                    "SELECT DISTINCT x, y AS value FROM t ORDER BY +2 NULLS LAST LIMIT 1",
                    True, "t.y", "rule13_sound_not_null",
                ),
                # Plain integer positions must also resolve
                (
                    "SELECT DISTINCT x, y AS value FROM t ORDER BY 2 LIMIT 1",
                    False, "t.y", "rule13_unsound_nullable",
                ),
                (
                    "SELECT DISTINCT x, y AS value FROM t ORDER BY 1 LIMIT 1",
                    True, "t.x", "rule13_sound_not_null",
                ),
            )
            for q, allowed, col, theorem in cases:
                with self.subTest(query=q):
                    findings = scan_sql_text(conn, q, rules="rule13")
                    self.assertEqual(len(findings), 1)
                    self.assertEqual(findings[0].allowed, allowed)
                    self.assertEqual(findings[0].lean_theorem, theorem)
                    self.assertEqual(findings[0].outer_column, col)

    def test_sort_position_sqlite_oracle(self) -> None:
        """SQLite must confirm +2 sorts NULL first, disagreeing with MIN(y)."""
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(
                "CREATE TABLE t(x INT NOT NULL, y INT);"
                "INSERT INTO t VALUES (1, 4), (2, NULL);"
            )
            # ORDER BY +2 LIMIT 1 returns NULL (sorts first); MIN(y) returns 4
            self.assertEqual(
                conn.execute(
                    "SELECT DISTINCT x, y AS value FROM t ORDER BY +2 LIMIT 1"
                ).fetchall(),
                [(2, None)],
            )
            self.assertEqual(conn.execute("SELECT MIN(y) FROM t").fetchall(), [(4,)])
            # ORDER BY +1 LIMIT 1 is consistent with MIN(x)
            self.assertEqual(
                conn.execute(
                    "SELECT DISTINCT x, y AS value FROM t ORDER BY +1 LIMIT 1"
                ).fetchall(),
                [(1, 4)],
            )
            self.assertEqual(conn.execute("SELECT MIN(x) FROM t").fetchall(), [(1,)])


if __name__ == "__main__":
    unittest.main()
