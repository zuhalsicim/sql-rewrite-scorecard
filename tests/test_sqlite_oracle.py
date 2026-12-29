# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Zero-dependency SQLite3 execution oracle for the 10 Lean 4 SQL rewrite rules.

Verifies that real SQLite3 execution matches every counterexample and conditional
or universal soundness theorem in SqlScorecard/Rules.lean.
"""

from __future__ import annotations

import sqlite3
import unittest


def run_db(ddl: list[str], query: str) -> list[tuple[object, ...]]:
    conn = sqlite3.connect(":memory:")
    try:
        for stmt in ddl:
            conn.execute(stmt)
        return conn.execute(query).fetchall()
    finally:
        conn.close()


class TestSqliteScorecardOracle(unittest.TestCase):
    def test_rule01_not_in_vs_not_exists(self) -> None:
        # Subquery contains NULL: NOT IN returns [], NOT EXISTS returns [1, 3]
        ddl_subq_null = [
            "CREATE TABLE l (x INT);",
            "INSERT INTO l VALUES (1), (2), (3);",
            "CREATE TABLE r (y INT);",
            "INSERT INTO r VALUES (2), (NULL);",
        ]
        q_not_in = "SELECT x FROM l WHERE x NOT IN (SELECT y FROM r) ORDER BY x"
        q_not_exists = "SELECT x FROM l WHERE NOT EXISTS (SELECT 1 FROM r WHERE r.y = l.x) ORDER BY x"
        self.assertEqual(run_db(ddl_subq_null, q_not_in), [])
        self.assertEqual(run_db(ddl_subq_null, q_not_exists), [(1,), (3,)])

        # Outer column contains NULL even when subquery is NOT NULL
        ddl_outer_null = [
            "CREATE TABLE l (x INT);",
            "INSERT INTO l VALUES (NULL);",
            "CREATE TABLE r (y INT NOT NULL);",
            "INSERT INTO r VALUES (2);",
        ]
        self.assertEqual(run_db(ddl_outer_null, q_not_in), [])
        self.assertEqual(run_db(ddl_outer_null, q_not_exists), [(None,)])

        # Both columns NOT NULL: exact equivalence restored
        ddl_not_null = [
            "CREATE TABLE l (x INT NOT NULL);",
            "INSERT INTO l VALUES (1), (2), (3);",
            "CREATE TABLE r (y INT NOT NULL);",
            "INSERT INTO r VALUES (2);",
        ]
        self.assertEqual(
            run_db(ddl_not_null, q_not_in),
            run_db(ddl_not_null, q_not_exists),
        )
        self.assertEqual(run_db(ddl_not_null, q_not_in), [(1,), (3,)])

    def test_rule02_count_star_vs_count_col(self) -> None:
        ddl_null = [
            "CREATE TABLE t (col INT);",
            "INSERT INTO t VALUES (1), (NULL), (3);",
        ]
        self.assertEqual(run_db(ddl_null, "SELECT COUNT(*) FROM t"), [(3,)])
        self.assertEqual(run_db(ddl_null, "SELECT COUNT(col) FROM t"), [(2,)])

        ddl_nn = [
            "CREATE TABLE t (col INT NOT NULL);",
            "INSERT INTO t VALUES (1), (2), (3);",
        ]
        self.assertEqual(
            run_db(ddl_nn, "SELECT COUNT(*) FROM t"),
            run_db(ddl_nn, "SELECT COUNT(col) FROM t"),
        )

    def test_rule03_neq_vs_not_eq_universal_3vl(self) -> None:
        ddl = [
            "CREATE TABLE t (id INT, x INT, c INT);",
            "INSERT INTO t VALUES (1, 5, 5), (2, 1, 5), (3, NULL, 5), (4, 5, NULL), (5, NULL, NULL);",
        ]
        # Full 3VL equality in SELECT
        self.assertEqual(
            run_db(ddl, "SELECT id, (x <> c) FROM t ORDER BY id"),
            run_db(ddl, "SELECT id, (NOT (x = c)) FROM t ORDER BY id"),
        )
        # WHERE filtering equality
        self.assertEqual(
            run_db(ddl, "SELECT id FROM t WHERE x <> c ORDER BY id"),
            run_db(ddl, "SELECT id FROM t WHERE NOT (x = c) ORDER BY id"),
        )

    def test_rule04_tautology_or_vs_true(self) -> None:
        ddl_null = [
            "CREATE TABLE t (id INT, x INT);",
            "INSERT INTO t VALUES (1, 5), (2, 1), (3, NULL);",
        ]
        self.assertEqual(
            run_db(ddl_null, "SELECT id FROM t WHERE x = 5 OR x <> 5 ORDER BY id"),
            [(1,), (2,)],
        )
        self.assertEqual(
            run_db(ddl_null, "SELECT id FROM t WHERE TRUE ORDER BY id"),
            [(1,), (2,), (3,)],
        )

        ddl_nn = [
            "CREATE TABLE t (id INT NOT NULL, x INT NOT NULL);",
            "INSERT INTO t VALUES (1, 5), (2, 1);",
        ]
        self.assertEqual(
            run_db(ddl_nn, "SELECT id FROM t WHERE x = 5 OR x <> 5 ORDER BY id"),
            run_db(ddl_nn, "SELECT id FROM t WHERE TRUE ORDER BY id"),
        )

    def test_rule05_left_join_where_vs_on_pushdown(self) -> None:
        ddl_partial = [
            "CREATE TABLE l (id INT NOT NULL, k INT NOT NULL);",
            "INSERT INTO l VALUES (1, 10), (2, 20);",
            "CREATE TABLE r (k INT NOT NULL, val INT);",
            "INSERT INTO r VALUES (10, 99);",
        ]
        q_where = "SELECT l.id, r.val FROM l LEFT JOIN r ON l.k = r.k WHERE r.val = 99 ORDER BY l.id"
        q_on = "SELECT l.id, r.val FROM l LEFT JOIN r ON l.k = r.k AND r.val = 99 ORDER BY l.id"
        self.assertEqual(run_db(ddl_partial, q_where), [(1, 99)])
        self.assertEqual(run_db(ddl_partial, q_on), [(1, 99), (2, None)])

        # Total right-side match restores equivalence
        ddl_total = [
            "CREATE TABLE l (id INT NOT NULL, k INT NOT NULL);",
            "INSERT INTO l VALUES (1, 10), (2, 20);",
            "CREATE TABLE r (k INT NOT NULL, val INT NOT NULL);",
            "INSERT INTO r VALUES (10, 99), (20, 99);",
        ]
        self.assertEqual(run_db(ddl_total, q_where), run_db(ddl_total, q_on))
        self.assertEqual(run_db(ddl_total, q_where), [(1, 99), (2, 99)])

    def test_rule06_in_with_null_where_vs_raw_3vl(self) -> None:
        ddl = [
            "CREATE TABLE t (id INT, x INT);",
            "INSERT INTO t VALUES (1, 1), (2, 2), (3, NULL);",
        ]
        # Sound inside positive WHERE clause
        self.assertEqual(
            run_db(ddl, "SELECT id FROM t WHERE x IN (2, NULL) ORDER BY id"),
            run_db(ddl, "SELECT id FROM t WHERE x = 2 ORDER BY id"),
        )
        self.assertEqual(
            run_db(ddl, "SELECT id FROM t WHERE x IN (2, NULL) ORDER BY id"),
            [(2,)],
        )
        # Unsound as raw 3VL expression (1 IN (2, NULL) is NULL, 1 = 2 is 0)
        sel_in = run_db(ddl, "SELECT id, (x IN (2, NULL)) FROM t ORDER BY id")
        sel_eq = run_db(ddl, "SELECT id, (x = 2) FROM t ORDER BY id")
        self.assertEqual(sel_in, [(1, None), (2, 1), (3, None)])
        self.assertEqual(sel_eq, [(1, 0), (2, 1), (3, None)])
        self.assertNotEqual(sel_in, sel_eq)

    def test_rule07_not_in_with_null_vs_neq(self) -> None:
        ddl = [
            "CREATE TABLE t (id INT, x INT);",
            "INSERT INTO t VALUES (1, 1), (2, 2), (3, NULL);",
        ]
        # With NULL in list, NOT IN drops every row
        self.assertEqual(
            run_db(ddl, "SELECT id FROM t WHERE x NOT IN (2, NULL) ORDER BY id"),
            [],
        )
        self.assertEqual(
            run_db(ddl, "SELECT id FROM t WHERE x <> 2 ORDER BY id"),
            [(1,)],
        )
        # Removing NULL from the list restores equivalence
        self.assertEqual(
            run_db(ddl, "SELECT id FROM t WHERE x NOT IN (2) ORDER BY id"),
            run_db(ddl, "SELECT id FROM t WHERE x <> 2 ORDER BY id"),
        )

    def test_rule08_between_demorgan_universal_3vl(self) -> None:
        ddl = [
            "CREATE TABLE t (id INT, x INT, a INT, b INT);",
            (
                "INSERT INTO t VALUES "
                "(1, 5, 1, 10), "
                "(2, 5, 10, NULL), "
                "(3, 15, NULL, 10), "
                "(4, 5, 1, NULL), "
                "(5, 5, NULL, 10), "
                "(6, NULL, 1, 10), "
                "(7, NULL, NULL, NULL);"
            ),
        ]
        self.assertEqual(
            run_db(ddl, "SELECT id, (x BETWEEN a AND b) FROM t ORDER BY id"),
            run_db(ddl, "SELECT id, (NOT (x < a OR x > b)) FROM t ORDER BY id"),
        )
        self.assertEqual(
            run_db(ddl, "SELECT id FROM t WHERE x BETWEEN a AND b ORDER BY id"),
            run_db(ddl, "SELECT id FROM t WHERE NOT (x < a OR x > b) ORDER BY id"),
        )
        # Specifically verify Kleene 3VL FALSE for 5 BETWEEN 10 AND NULL
        self.assertEqual(
            run_db(ddl, "SELECT (x BETWEEN a AND b) FROM t WHERE id = 2"),
            [(0,)],
        )

    def test_rule09_coalesce_addition(self) -> None:
        ddl_null = [
            "CREATE TABLE t (id INT, x INT, y INT);",
            "INSERT INTO t VALUES (1, NULL, 3), (2, 5, NULL), (3, 2, 4);",
        ]
        lhs = run_db(ddl_null, "SELECT id, COALESCE(x, 0) + y FROM t ORDER BY id")
        rhs = run_db(ddl_null, "SELECT id, COALESCE(x + y, 0) FROM t ORDER BY id")
        self.assertEqual(lhs, [(1, 3), (2, None), (3, 6)])
        self.assertEqual(rhs, [(1, 0), (2, 0), (3, 6)])
        self.assertNotEqual(lhs, rhs)

        ddl_nn = [
            "CREATE TABLE t (id INT NOT NULL, x INT NOT NULL, y INT NOT NULL);",
            "INSERT INTO t VALUES (1, 2, 4), (2, 0, 3);",
        ]
        self.assertEqual(
            run_db(ddl_nn, "SELECT id, COALESCE(x, 0) + y FROM t ORDER BY id"),
            run_db(ddl_nn, "SELECT id, COALESCE(x + y, 0) FROM t ORDER BY id"),
        )

    def test_rule10_self_equality_vs_true(self) -> None:
        ddl_null = [
            "CREATE TABLE t (id INT, x INT);",
            "INSERT INTO t VALUES (1, 5), (2, NULL);",
        ]
        self.assertEqual(
            run_db(ddl_null, "SELECT id FROM t WHERE x = x ORDER BY id"),
            [(1,)],
        )
        self.assertEqual(
            run_db(ddl_null, "SELECT id FROM t WHERE TRUE ORDER BY id"),
            [(1,), (2,)],
        )

        ddl_nn = [
            "CREATE TABLE t (id INT NOT NULL, x INT NOT NULL);",
            "INSERT INTO t VALUES (1, 5), (2, 7);",
        ]
        self.assertEqual(
            run_db(ddl_nn, "SELECT id FROM t WHERE x = x ORDER BY id"),
            run_db(ddl_nn, "SELECT id FROM t WHERE TRUE ORDER BY id"),
        )

    def test_set_operations_vs_exists_with_nulls(self) -> None:
        q_except = "SELECT x FROM r EXCEPT SELECT y FROM s ORDER BY x"
        q_not_exists = "SELECT DISTINCT x FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.y = r.x) ORDER BY x"
        q_intersect = "SELECT x FROM r INTERSECT SELECT y FROM s ORDER BY x"
        q_exists = "SELECT DISTINCT x FROM r WHERE EXISTS (SELECT 1 FROM s WHERE s.y = r.x) ORDER BY x"

        # EXCEPT and INTERSECT match NULL with NULL, the = inside EXISTS does not
        ddl_null = [
            "CREATE TABLE r (x INT);",
            "INSERT INTO r VALUES (1), (2), (NULL);",
            "CREATE TABLE s (y INT);",
            "INSERT INTO s VALUES (2), (NULL);",
        ]
        self.assertEqual(run_db(ddl_null, q_except), [(1,)])
        self.assertEqual(run_db(ddl_null, q_not_exists), [(None,), (1,)])
        self.assertEqual(run_db(ddl_null, q_intersect), [(None,), (2,)])
        self.assertEqual(run_db(ddl_null, q_exists), [(2,)])

        # Both columns NOT NULL: each pair returns the same rows
        ddl_nn = [
            "CREATE TABLE r (x INT NOT NULL);",
            "INSERT INTO r VALUES (1), (2), (2), (3), (3);",
            "CREATE TABLE s (y INT NOT NULL);",
            "INSERT INTO s VALUES (2), (4);",
        ]
        self.assertEqual(run_db(ddl_nn, q_except), [(1,), (3,)])
        self.assertEqual(run_db(ddl_nn, q_not_exists), [(1,), (3,)])
        self.assertEqual(run_db(ddl_nn, q_intersect), [(2,)])
        self.assertEqual(run_db(ddl_nn, q_exists), [(2,)])

    def test_rule12_avg_vs_sum_div_count_star(self) -> None:
        ddl_null = [
            "CREATE TABLE t (x INT);",
            "INSERT INTO t VALUES (4), (NULL);",
        ]
        q_avg = "SELECT AVG(x) FROM t"
        q_sum_count = "SELECT SUM(x) * 1.0 / COUNT(*) FROM t"
        self.assertEqual(run_db(ddl_null, q_avg), [(4.0,)])
        self.assertEqual(run_db(ddl_null, q_sum_count), [(2.0,)])

        ddl_nn = [
            "CREATE TABLE t (x INT NOT NULL);",
            "INSERT INTO t VALUES (4), (2);",
        ]
        self.assertEqual(run_db(ddl_nn, q_avg), [(3.0,)])
        self.assertEqual(run_db(ddl_nn, q_sum_count), [(3.0,)])

        ddl_empty = [
            "CREATE TABLE t (x INT NOT NULL);",
        ]
        self.assertEqual(run_db(ddl_empty, q_avg), run_db(ddl_empty, q_sum_count))
        self.assertEqual(run_db(ddl_empty, q_avg), [(None,)])

    def test_sum_of_addition_vs_sum_plus_sum_with_nulls(self) -> None:
        # Issue #24: the inner SUM skips the second row only before splitting.
        ddl_null = [
            "CREATE TABLE t (a INT NOT NULL, b INT);",
            "INSERT INTO t VALUES (1, 10), (2, NULL);",
        ]
        ddl_nn = [
            "CREATE TABLE t (a INT NOT NULL, b INT NOT NULL);",
            "INSERT INTO t VALUES (1, 10), (2, 20), (3, 30);",
        ]
        ddl_empty = ddl_nn[:1]
        for combined, split in (
            ("SELECT SUM(a + b) FROM t", "SELECT SUM(a) + SUM(b) FROM t"),
            ("SELECT SUM(SUM(a + b)) OVER () FROM t", "SELECT SUM(SUM(a) + SUM(b)) OVER () FROM t"),
        ):
            with self.subTest(query=combined):
                self.assertEqual(run_db(ddl_null, combined), [(11,)])
                self.assertEqual(run_db(ddl_null, split), [(13,)])
                for query in (combined, split):
                    self.assertEqual(run_db(ddl_nn, query), [(66,)])
                    self.assertEqual(run_db(ddl_empty, query), [(None,)])

    def test_correlated_count_zero_vs_inner_and_left_join(self) -> None:
        q_correlated = "SELECT d.id FROM d WHERE (SELECT COUNT(*) FROM e WHERE e.d_id = d.id) = 0 ORDER BY d.id"
        q_inner_join = (
            "SELECT d.id FROM d "
            "JOIN (SELECT d_id, COUNT(*) AS n FROM e GROUP BY d_id) AS c ON c.d_id = d.id "
            "WHERE c.n = 0 ORDER BY d.id"
        )
        q_left_join = (
            "SELECT d.id FROM d "
            "LEFT JOIN (SELECT d_id, COUNT(*) AS n FROM e GROUP BY d_id) AS c ON c.d_id = d.id "
            "WHERE COALESCE(c.n, 0) = 0 ORDER BY d.id"
        )

        # Count bug: NOT NULL columns still lose unmatched rows under inner JOIN + GROUP BY
        ddl = [
            "CREATE TABLE d (id INT NOT NULL PRIMARY KEY);",
            "INSERT INTO d VALUES (1), (2);",
            "CREATE TABLE e (d_id INT NOT NULL);",
            "INSERT INTO e VALUES (1);",
        ]
        self.assertEqual(run_db(ddl, q_correlated), [(2,)])
        self.assertEqual(run_db(ddl, q_inner_join), [])
        self.assertEqual(run_db(ddl, q_left_join), [(2,)])

        # Empty child table: correlated subquery and LEFT JOIN return every parent row
        ddl_empty_child = [
            "CREATE TABLE d (id INT NOT NULL PRIMARY KEY);",
            "INSERT INTO d VALUES (1), (2);",
            "CREATE TABLE e (d_id INT NOT NULL);",
        ]
        self.assertEqual(run_db(ddl_empty_child, q_correlated), [(1,), (2,)])
        self.assertEqual(run_db(ddl_empty_child, q_inner_join), [])
        self.assertEqual(run_db(ddl_empty_child, q_left_join), [(1,), (2,)])

        # Every parent row matched: all three return []
        ddl_all_matched = [
            "CREATE TABLE d (id INT NOT NULL PRIMARY KEY);",
            "INSERT INTO d VALUES (1), (2);",
            "CREATE TABLE e (d_id INT NOT NULL);",
            "INSERT INTO e VALUES (1), (2), (2);",
        ]
        self.assertEqual(run_db(ddl_all_matched, q_correlated), [])
        self.assertEqual(run_db(ddl_all_matched, q_inner_join), [])
        self.assertEqual(run_db(ddl_all_matched, q_left_join), [])


    def test_count_distinct_vs_select_distinct_count_star(self) -> None:
        q_count_distinct = "SELECT COUNT(DISTINCT x) FROM t"
        q_subquery_count = "SELECT COUNT(*) FROM (SELECT DISTINCT x FROM t)"

        # Nullable column with NULL: COUNT(DISTINCT x) ignores NULL, subquery counts it
        ddl_null = [
            "CREATE TABLE t (x INT);",
            "INSERT INTO t VALUES (1), (1), (NULL);",
        ]
        self.assertEqual(run_db(ddl_null, q_count_distinct), [(1,)])
        self.assertEqual(run_db(ddl_null, q_subquery_count), [(2,)])

        # Only NULL values: COUNT(DISTINCT x) is 0, subquery is 1
        ddl_only_null = [
            "CREATE TABLE t (x INT);",
            "INSERT INTO t VALUES (NULL), (NULL);",
        ]
        self.assertEqual(run_db(ddl_only_null, q_count_distinct), [(0,)])
        self.assertEqual(run_db(ddl_only_null, q_subquery_count), [(1,)])

        # Safe when column is NOT NULL: both agree
        ddl_nn = [
            "CREATE TABLE t (x INT NOT NULL);",
            "INSERT INTO t VALUES (1), (1), (2);",
        ]
        self.assertEqual(run_db(ddl_nn, q_count_distinct), [(2,)])
        self.assertEqual(run_db(ddl_nn, q_subquery_count), [(2,)])

        # Empty table: both return 0
        ddl_empty = ["CREATE TABLE t (x INT NOT NULL);"]
        self.assertEqual(run_db(ddl_empty, q_count_distinct), [(0,)])
        self.assertEqual(run_db(ddl_empty, q_subquery_count), [(0,)])

    def test_is_distinct_from_vs_neq_and_eq(self) -> None:
        ddl_null = [
            "CREATE TABLE t (a INT, b INT);",
            "INSERT INTO t VALUES (1, 1), (1, NULL), (NULL, NULL);",
        ]
        self.assertEqual(run_db(ddl_null, "SELECT a, b FROM t WHERE a IS NOT b"), [(1, None)])
        self.assertEqual(run_db(ddl_null, "SELECT a, b FROM t WHERE a <> b"), [])
        self.assertEqual(run_db(ddl_null, "SELECT a, b FROM t WHERE a IS b"), [(1, 1), (None, None)])
        self.assertEqual(run_db(ddl_null, "SELECT a, b FROM t WHERE a = b"), [(1, 1)])

        ddl_nn = [
            "CREATE TABLE t (a INT NOT NULL, b INT NOT NULL);",
            "INSERT INTO t VALUES (1, 1), (1, 2);",
        ]
        self.assertEqual(
            run_db(ddl_nn, "SELECT a, b FROM t WHERE a IS NOT b"),
            run_db(ddl_nn, "SELECT a, b FROM t WHERE a <> b"),
        )
        self.assertEqual(
            run_db(ddl_nn, "SELECT a, b FROM t WHERE a IS b"),
            run_db(ddl_nn, "SELECT a, b FROM t WHERE a = b"),
        )

    def test_min_vs_order_by_asc_limit_1(self) -> None:
        ddl_null = [
            "CREATE TABLE t (x INT);",
            "INSERT INTO t VALUES (NULL), (5);",
        ]
        self.assertEqual(run_db(ddl_null, "SELECT MIN(x) FROM t"), [(5,)])
        self.assertEqual(run_db(ddl_null, "SELECT x FROM t ORDER BY x ASC LIMIT 1"), [(None,)])
        self.assertEqual(
            run_db(ddl_null, "SELECT x FROM t WHERE x IS NOT NULL ORDER BY x ASC LIMIT 1"),
            [(5,)],
        )

        ddl_nn = [
            "CREATE TABLE t (x INT NOT NULL);",
            "INSERT INTO t VALUES (10), (5);",
        ]
        self.assertEqual(
            run_db(ddl_nn, "SELECT MIN(x) FROM t"),
            run_db(ddl_nn, "SELECT x FROM t ORDER BY x ASC LIMIT 1"),
        )   
    def test_null_comparison_vs_is_null(self) -> None:
        ddl = [
            "CREATE TABLE r (y INT);",
            "INSERT INTO r VALUES (2), (NULL);",
        ]
        self.assertEqual(run_db(ddl, "SELECT y FROM r WHERE y = NULL"), [])
        self.assertEqual(run_db(ddl, "SELECT y FROM r WHERE y IS NULL"), [(None,)])
        self.assertEqual(run_db(ddl, "SELECT y FROM r WHERE y <> NULL"), [])
        self.assertEqual(run_db(ddl, "SELECT y FROM r WHERE y IS NOT NULL"), [(2,)])
if __name__ == "__main__":
    unittest.main()
