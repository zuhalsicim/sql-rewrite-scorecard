# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""A WHERE guard belongs to the specific SQLite alias that it names."""

import sqlite3
import unittest
from contextlib import closing

from schema_gate import scan_sql_text

from sql_rewrite_scorecard.subquery_sites import extract_select_target
from sql_rewrite_scorecard.tokens import tokenize_sql


class AliasIdentityTests(unittest.TestCase):
    def test_quoted_alias_uses_only_the_named_columns_constraints(self) -> None:
        for definition in ('"K" INT NOT NULL', 'K INT CHECK (K IS NOT NULL)'):
            for columns in (f"{definition}, k INT", f"k INT, {definition}"):
                with self.subTest(columns=columns), closing(sqlite3.connect(":memory:")) as conn:
                    conn.executescript(
                        "CREATE TABLE b(k INT NOT NULL); INSERT INTO b VALUES (4);"
                        f'CREATE TABLE t({columns}); INSERT INTO t("K", k) VALUES (1, NULL), (2, 3);'
                    )
                    query = 'SELECT b.k FROM b WHERE b.k NOT IN (SELECT "has space".k FROM t AS "has space")'
                    rewrite = (
                        'SELECT b.k FROM b WHERE NOT EXISTS '
                        '(SELECT 1 FROM t AS "has space" WHERE "has space".k = b.k)'
                    )
                    self.assertEqual(conn.execute(query).fetchall(), [])
                    self.assertEqual(conn.execute(rewrite).fetchall(), [(4,)])
                    self.assertEqual([f.allowed for f in scan_sql_text(conn, query, rules="rule01")], [False])
                    count = 'SELECT COUNT("has space".k) FROM t AS "has space" WHERE "has space".K IS NOT NULL'
                    self.assertEqual([f.allowed for f in scan_sql_text(conn, count, rules="rule02")], [True])

    def test_empty_alias_is_distinct_from_an_unaliased_table(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript("CREATE TABLE t(x INT NOT NULL); INSERT INTO t VALUES (1), (5);")
            base = 'SELECT COUNT(*) FROM t CROSS JOIN t AS ""'
            query = base + ' WHERE t.x = 1 OR "".x <> 1'
            self.assertEqual(conn.execute(query).fetchone(), (3,))
            self.assertEqual(conn.execute(base).fetchone(), (4,))
            self.assertEqual(scan_sql_text(conn, query, rules="rule04"), [])

    def test_empty_alias_hides_the_local_table_name(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(
                "CREATE TABLE a(x INT); INSERT INTO a VALUES (NULL), (3);"
                "CREATE TABLE b(x INT NOT NULL); INSERT INTO b VALUES (4);"
            )
            sql = 'SELECT (SELECT COUNT(b.x) FROM b AS "") FROM a AS b'
            self.assertEqual(conn.execute(sql).fetchall(), [(1,)])
            self.assertEqual(conn.execute(sql.replace("b.x", "*")).fetchall(), [(1,), (1,)])
            self.assertEqual([f.allowed for f in scan_sql_text(conn, sql, rules="rule02")], [False])
            local = sql.replace("b.x", '"".x')
            self.assertEqual([f.allowed for f in scan_sql_text(conn, local, rules="rule02")], [True])

    def test_guard_must_match_both_parts_of_a_reference(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript('CREATE TABLE t("K" INT, k INT); INSERT INTO t VALUES (1, NULL), (2, 3);')
            for guard, safe in (('"K"', False), ("K", True)):
                with self.subTest(guard=guard):
                    tail = f' FROM t AS "K" WHERE "K".{guard} IS NOT NULL'
                    count = 'SELECT COUNT("K".k)'
                    self.assertEqual(conn.execute(count + ", COUNT(*)" + tail).fetchone(), (1, 1 if safe else 2))
                    self.assertEqual([f.allowed for f in scan_sql_text(conn, count + tail, rules="rule02")], [safe])

    def test_not_in_matches_both_aliases_and_checks_null_extension(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript("CREATE TABLE b(x INT NOT NULL); INSERT INTO b VALUES (3);")
            for outer, inner in (('"K"', "k"), ("k", '"K"')):
                with self.subTest(outer=outer):
                    query = f"SELECT {outer}.x FROM b AS {outer}"
                    predicate = f" WHERE {outer}.x NOT IN (SELECT {inner}.x FROM b AS {inner})"
                    simple = scan_sql_text(conn, query + predicate, rules="rule01")
                    self.assertEqual([f.allowed for f in simple], [True])
                    joined = f"SELECT {outer}.x FROM b AS {inner} LEFT JOIN b AS {outer} ON 0"
                    findings = scan_sql_text(conn, joined + predicate, rules="rule01")
                    self.assertEqual([f.allowed for f in findings], [False])
                    self.assertIn("null-extended", findings[0].reason)

    def test_local_cte_shadows_outer_alias(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(
                "CREATE TABLE a(x INT); INSERT INTO a VALUES (NULL);"
                "CREATE TABLE b(x INT NOT NULL); INSERT INTO b VALUES (3);"
            )
            sql = 'WITH "K" AS (SELECT * FROM a) SELECT (SELECT 1 FROM "K" WHERE "K".x = "K".x) FROM b AS "K"'
            self.assertEqual(conn.execute(sql).fetchone(), (None,))
            self.assertEqual(conn.execute(sql.replace('"K".x = "K".x', '1')).fetchone(), (1,))
            self.assertEqual([f.allowed for f in scan_sql_text(conn, sql, rules="rule10")], [False])

    def test_postfix_null_tests_are_not_implicit_aliases(self) -> None:
        for op in ("ISNULL", "notnull"):
            with self.subTest(op=op):
                self.assertIsNone(extract_select_target(tokenize_sql(f"SELECT k {op} FROM t")))
                for alias in (f'"{op}"', f'AS "{op}"', "label"):
                    self.assertEqual(extract_select_target(tokenize_sql(f"SELECT k {alias} FROM t")), (None, "k"))

    def test_cte_names_stay_distinct_through_select_star(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(
                "CREATE TABLE a(x INT); INSERT INTO a VALUES (NULL), (3);"
                "CREATE TABLE b(x INT NOT NULL); INSERT INTO b VALUES (4);"
            )
            prefix = 'WITH k AS (SELECT * FROM a), "K" AS (SELECT * FROM b), c AS (SELECT * FROM K) '
            for source, safe in (("K", False), ('"K"', True), ("c", False)):
                with self.subTest(source=source):
                    sql = prefix + f"SELECT COUNT(s.x) FROM {source} AS s"
                    self.assertEqual(conn.execute(sql).fetchone(), (1,))
                    star = prefix + f"SELECT COUNT(*) FROM {source}"
                    self.assertEqual(conn.execute(star).fetchone(), (1 if safe else 2,))
                    self.assertEqual([f.allowed for f in scan_sql_text(conn, sql, rules="rule02")], [safe])

    def test_inner_alias_does_not_shadow_outer_reference(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript(
                "CREATE TABLE a(x INT); INSERT INTO a VALUES (NULL), (3);"
                "CREATE TABLE b(x INT NOT NULL); INSERT INTO b VALUES (4);"
            )
            sql = 'SELECT (SELECT COUNT(k.x) FROM b AS "K") FROM a AS k'
            self.assertEqual(conn.execute(sql).fetchall(), [(1,)])
            self.assertEqual(conn.execute(sql.replace("k.x", "*")).fetchall(), [(1,), (1,)])
            self.assertEqual([f.allowed for f in scan_sql_text(conn, sql, rules="rule02")], [False])

    def test_self_join_aliases_fold_ascii_only(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript("CREATE TABLE a(x INT); INSERT INTO a VALUES (NULL), (3);")
            for keyword in ("AS ", ""):
                for selected, guarded, safe in (
                    ("k", "K", False), ("K", "k", False), ("K", "k", True), ("K", "K", True),
                ):
                    with self.subTest(keyword=keyword, selected=selected, guarded=guarded):
                        tail = (
                            f' FROM a {keyword}k CROSS JOIN a {keyword}"K"'
                            f' WHERE "{guarded}".x IS NOT NULL'
                        )
                        count = f'SELECT COUNT("{selected}".x)'
                        self.assertEqual(conn.execute(count + ", COUNT(*)" + tail).fetchone(), (2 if safe else 1, 2))
                        findings = scan_sql_text(conn, count + tail, rules="rule02")
                        self.assertEqual([f.allowed for f in findings], [safe])

    def test_left_join_only_extends_the_right_alias(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript("CREATE TABLE t(x INT NOT NULL); INSERT INTO t VALUES (3);")
            for left, right in (("k", "K"), ("K", "k")):
                tail = f' FROM t AS "{left}" LEFT JOIN t AS "{right}" ON 0 WHERE "{left}".x IS NOT NULL'
                for selected, safe in ((left, True), (right, False)):
                    with self.subTest(left=left, selected=selected):
                        count = f'SELECT COUNT("{selected}".x)'
                        self.assertEqual(conn.execute(count + ", COUNT(*)" + tail).fetchone(), (int(safe), 1))
                        findings = scan_sql_text(conn, count + tail, rules="rule02")
                        self.assertEqual([f.allowed for f in findings], [safe])

    def test_distinct_sources_do_not_form_a_tautology(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript("CREATE TABLE t(x INT NOT NULL); INSERT INTO t VALUES (1), (2);")
            sql = 'SELECT k.x FROM t k CROSS JOIN t "K" WHERE k.x = "K".x'
            self.assertEqual(len(conn.execute(sql).fetchall()), 2)
            self.assertEqual(scan_sql_text(conn, sql, rules="rule10"), [])

    def test_order_by_uses_the_named_projection(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript("CREATE TABLE t(x INT, y INT NOT NULL); INSERT INTO t VALUES (NULL, 2), (3, 1);")
            for alias, safe in (("K", True), ("K", False)):
                sql = f'SELECT y AS k, x AS "K" FROM t ORDER BY "{alias}" LIMIT 1'
                self.assertEqual(conn.execute(sql).fetchone(), (1, 3) if safe else (2, None))
                self.assertEqual([f.allowed for f in scan_sql_text(conn, sql, rules="rule13")], [safe])
