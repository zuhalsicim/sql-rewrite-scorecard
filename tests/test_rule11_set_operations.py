# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Tests for Rule 11: EXCEPT to NOT EXISTS and INTERSECT to EXISTS."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from schema_gate import QueryFinding, load_schema_connection, scan_sql_text

from tests._helpers import fetch_rows, load_db, run_cli

DDL = [
    "CREATE TABLE r (x INT, k INT NOT NULL, name TEXT NOT NULL COLLATE NOCASE);",
    "CREATE TABLE s (y INT, k INT NOT NULL, name TEXT NOT NULL);",
    "CREATE TABLE u (k INT NOT NULL);",
]


class TestRule11SetOperations(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = load_db(DDL)
        self.addCleanup(self.conn.close)

    def scan(self, sql: str) -> list[QueryFinding]:
        return scan_sql_text(self.conn, sql, rules="rule11")

    def only(self, sql: str) -> QueryFinding:
        findings = self.scan(sql)
        self.assertEqual(len(findings), 1, sql)
        return findings[0]

    def assert_blocked(self, sql: str, why: str) -> QueryFinding:
        finding = self.only(sql)
        self.assertFalse(finding.allowed, sql)
        self.assertIn(why, finding.reason)
        return finding

    def assert_allowed(self, sql: str) -> QueryFinding:
        finding = self.only(sql)
        self.assertTrue(finding.allowed, finding.reason)
        return finding

    def test_both_nullable_is_blocked_with_the_counterexample(self) -> None:
        for operator in ("EXCEPT", "INTERSECT"):
            with self.subTest(operator=operator):
                finding = self.assert_blocked(f"SELECT x FROM r {operator} SELECT y FROM s", "r.x is nullable")
                self.assertEqual(finding.lean_theorem, f"rule11_{operator.lower()}_unsound_nullable")
                self.assertEqual(finding.display_expression(), f"r.x {operator} s.y")

    def test_both_not_null_is_allowed_with_the_proof(self) -> None:
        for operator, rewrite in (("EXCEPT", "NOT EXISTS"), ("INTERSECT", "EXISTS")):
            with self.subTest(operator=operator):
                finding = self.assert_allowed(f"SELECT k FROM r {operator} SELECT k FROM s")
                self.assertEqual(finding.lean_theorem, f"rule11_{operator.lower()}_sound_not_null")
                self.assertIn(rewrite, finding.reason)

    def test_one_nullable_side_is_blocked_without_claiming_a_counterexample(self) -> None:
        for sql, column in (
            ("SELECT x FROM r EXCEPT SELECT k FROM s", "r.x"),
            ("SELECT k FROM r INTERSECT SELECT y FROM s", "s.y"),
        ):
            with self.subTest(sql=sql):
                self.assertEqual(self.assert_blocked(sql, f"{column} is nullable").lean_theorem, "")

    def test_outer_join_null_extension_is_blocked(self) -> None:
        self.assert_blocked(
            "SELECT s.k FROM r LEFT JOIN s ON r.k = s.k EXCEPT SELECT k FROM u",
            "s.k can be null-extended by an outer join",
        )
        self.assert_blocked(
            "SELECT k FROM u INTERSECT SELECT s.k FROM r LEFT JOIN s ON r.k = s.k",
            "s.k can be null-extended by an outer join",
        )

    def test_total_row_is_blocked(self) -> None:
        for target in ("k", "1"):
            with self.subTest(target=target):
                self.assert_blocked(
                    f"SELECT {target} FROM r GROUP BY ROLLUP (k) EXCEPT SELECT k FROM s", "NULL in a total row"
                )
        self.assert_allowed("SELECT COUNT(*) FROM r GROUP BY ROLLUP (k) EXCEPT SELECT k FROM s")

    def test_cte_derived_table_and_expression_are_blocked(self) -> None:
        for sql in (
            "WITH c AS (SELECT k FROM r) SELECT k FROM c EXCEPT SELECT k FROM s",
            "SELECT d.k FROM (SELECT k FROM r) AS d EXCEPT SELECT k FROM s",
            "SELECT k + 1 FROM r EXCEPT SELECT k FROM s",
            "SELECT * FROM u EXCEPT SELECT k FROM s",
            "SELECT NULL EXCEPT SELECT k FROM s",
            "SELECT k FROM r EXCEPT VALUES (1)",
            "SELECT nope FROM r EXCEPT SELECT k FROM s",
        ):
            with self.subTest(sql=sql):
                self.assert_blocked(sql, "Blocked: ")

    def test_statement_with_a_cte_named_like_a_table_is_blocked(self) -> None:
        self.assert_blocked(
            "INSERT INTO u WITH r AS (SELECT NULL AS k) SELECT k FROM r EXCEPT SELECT k FROM s", "Blocked: "
        )

    def test_values_that_are_never_null_are_allowed(self) -> None:
        for target in ("1", "COUNT(*)", "COALESCE(x, 0)", "r.k AS id", "DISTINCT k"):
            with self.subTest(target=target):
                self.assert_allowed(f"SELECT {target} FROM r EXCEPT SELECT k FROM s")

    def test_where_filter_removes_nulls(self) -> None:
        self.assert_allowed(
            "SELECT x FROM r WHERE x IS NOT NULL EXCEPT SELECT y FROM s WHERE y IS NOT NULL AND k > 1"
        )
        self.assert_blocked(
            "SELECT x FROM r WHERE x IS NOT NULL OR k > 1 EXCEPT SELECT k FROM s", "r.x is nullable"
        )

    def test_or_after_a_column_named_window_is_blocked(self) -> None:
        conn = load_db(
            [
                'CREATE TABLE t (x INT, y INT NOT NULL, "window" INT);',
                "INSERT INTO t VALUES (NULL, 11, 1), (3, 2, 1);",
            ]
        )
        self.addCleanup(conn.close)
        branch = "SELECT x FROM t WHERE x IS NOT NULL AND window = 1 OR y = 11"
        derived = f"SELECT DISTINCT x FROM ({branch}) AS a WHERE {{}} (SELECT 1 FROM ({branch}) AS b WHERE b.x = a.x)"
        for operator, rewrite in (("EXCEPT", "NOT EXISTS"), ("INTERSECT", "EXISTS")):
            with self.subTest(operator=operator):
                sql = f"{branch} {operator} {branch}"
                self.assertNotEqual(fetch_rows(conn, sql), fetch_rows(conn, derived.format(rewrite)))
                findings = scan_sql_text(conn, sql, rules="rule11")
                self.assertEqual([finding.allowed for finding in findings], [False])

    def test_column_next_to_an_aggregate_without_group_by_is_blocked(self) -> None:
        self.conn.execute("CREATE TABLE v (k INT NOT NULL, x INT);")
        for operator, rewrite in (("EXCEPT", "NOT EXISTS"), ("INTERSECT", "EXISTS")):
            for column in ("COUNT(*)", "COALESCE(SUM(x), 0)"):
                with self.subTest(operator=operator, column=column):
                    left, right = (f"SELECT k, {column} AS n FROM {table}" for table in ("r", "v"))
                    derived = (
                        f"SELECT DISTINCT k, n FROM ({left}) AS a WHERE {rewrite} "
                        f"(SELECT 1 FROM ({right}) AS b WHERE b.k = a.k AND b.n = a.n)"
                    )
                    sql = f"{left} {operator} {right}"
                    # Both tables are empty, and an aggregate still returns one row for them.
                    self.assertNotEqual(fetch_rows(self.conn, sql), fetch_rows(self.conn, derived))
                    self.assert_blocked(sql, "k is NULL if an aggregate without GROUP BY reads no rows")
        self.assert_blocked("SELECT k FROM r HAVING COUNT(*) >= 0 EXCEPT SELECT k FROM u", "without GROUP BY")
        self.assert_blocked("SELECT k, 1 FROM r EXCEPT SELECT k, COUNT(*) FROM u WHERE k > 1", "without GROUP BY")

    def test_aggregates_that_add_no_null_are_allowed(self) -> None:
        for columns in (
            "COUNT(*)",
            "1, COUNT(*)",
            "COALESCE(k, 0), COUNT(*)",
            "k, COALESCE(ABS(x), 0)",
            "k, COALESCE(CAST(x AS DECIMAL(10, 2)), 0)",
            "k, COALESCE(SUM(x) OVER (), 0)",
            "k, COALESCE(SUM(x) FILTER (WHERE x > 1) OVER (), 0)",
        ):
            with self.subTest(columns=columns):
                self.assert_allowed(f"SELECT {columns} FROM r EXCEPT SELECT {columns} FROM r")
        self.assert_allowed("SELECT k, COUNT(*) FROM r GROUP BY k EXCEPT SELECT k, COUNT(*) FROM u GROUP BY k")

    def test_columns_are_compared_by_position(self) -> None:
        finding = self.assert_allowed("SELECT k, 1 FROM r EXCEPT SELECT k, k FROM s")
        self.assertEqual((finding.outer_column, finding.inner_column), ("r.k, 1", "s.k, s.k"))
        self.assertEqual(finding.lean_theorem, "", "the proof covers one column")
        self.assert_blocked("SELECT k, x FROM r EXCEPT SELECT k, y FROM s", "r.x is nullable")
        self.assert_blocked("SELECT k, k FROM r EXCEPT SELECT k FROM s", "different number of columns")

    def test_different_collations_are_blocked(self) -> None:
        self.conn.execute("INSERT INTO r VALUES (1, 1, 'a')")
        self.conn.execute("INSERT INTO s VALUES (1, 1, 'A')")
        self.assertEqual(fetch_rows(self.conn, "SELECT name FROM r EXCEPT SELECT name FROM s"), [])
        self.assertEqual(
            fetch_rows(
                self.conn,
                "SELECT DISTINCT name FROM r WHERE NOT EXISTS (SELECT 1 FROM s WHERE s.name = r.name)",
            ),
            [("a",)],
        )
        finding = self.assert_blocked("SELECT name FROM r EXCEPT SELECT name FROM s", "collation")
        self.assertEqual(finding.lean_theorem, "")
        # Text that is not a column has no collation of its own.
        for other in ("COALESCE(name, 'x')", "'A'"):
            with self.subTest(other=other):
                self.assert_blocked(f"SELECT name FROM r EXCEPT SELECT {other} FROM s", "collation")
                self.assert_blocked(f"SELECT {other} FROM s INTERSECT SELECT name FROM r", "collation")
        self.assert_allowed("SELECT name FROM s EXCEPT SELECT COALESCE(name, 'x') FROM s")

    def test_collate_inside_an_expression_is_blocked(self) -> None:
        self.conn.executescript("CREATE TABLE v (name TEXT NOT NULL); INSERT INTO v VALUES ('a');")
        self.conn.execute("INSERT INTO s VALUES (1, 1, 'A')")
        left = "COALESCE(name COLLATE NOCASE, 'x')"
        right = "COALESCE(name COLLATE BINARY, 'x')"
        self.assertEqual(fetch_rows(self.conn, f"SELECT {left} FROM v EXCEPT SELECT {right} FROM s"), [])
        rewrite = (
            "SELECT DISTINCT COALESCE(v.name COLLATE NOCASE, 'x') FROM v WHERE NOT EXISTS (SELECT 1 FROM s "
            "WHERE COALESCE(s.name COLLATE BINARY, 'x') = COALESCE(v.name COLLATE NOCASE, 'x'))"
        )
        self.assertEqual(fetch_rows(self.conn, rewrite), [("a",)])
        self.assert_blocked(f"SELECT {left} FROM v EXCEPT SELECT {right} FROM s", "cannot be verified")

    def test_text_compared_with_a_number_is_blocked(self) -> None:
        # = turns '1' into 1 for an INT column, EXCEPT compares the values as they are.
        self.conn.executescript("CREATE TABLE w (t TEXT NOT NULL, b); INSERT INTO w VALUES ('1', 1);")
        self.conn.execute("INSERT INTO u VALUES (1)")
        self.assertEqual(fetch_rows(self.conn, "SELECT t FROM w EXCEPT SELECT k FROM u"), [("1",)])
        self.assertEqual(
            fetch_rows(self.conn, "SELECT DISTINCT t FROM w WHERE NOT EXISTS (SELECT 1 FROM u WHERE u.k = w.t)"), []
        )
        for sql in (
            "SELECT t FROM w EXCEPT SELECT k FROM u",
            "SELECT t FROM w EXCEPT SELECT 1",
            "SELECT k FROM u INTERSECT SELECT '1'",
            "SELECT t FROM w EXCEPT SELECT b FROM w WHERE b IS NOT NULL",
            "SELECT k FROM u EXCEPT SELECT COALESCE(t, 0) FROM w",
        ):
            with self.subTest(sql=sql):
                self.assertEqual(self.assert_blocked(sql, "different types").lean_theorem, "")
        for sql in (
            "SELECT t FROM w EXCEPT SELECT 'x'",
            "SELECT k FROM u EXCEPT SELECT -1 AS missing",
            "SELECT b FROM w WHERE b IS NOT NULL EXCEPT SELECT 1",
            "SELECT 1 EXCEPT SELECT 'x'",
        ):
            with self.subTest(sql=sql):
                self.assert_allowed(sql)

    def test_column_named_null_is_not_the_null_value(self) -> None:
        self.conn.executescript("""CREATE TABLE w ("NULL" TEXT NOT NULL); INSERT INTO w VALUES ('1');""")
        self.conn.execute("INSERT INTO u VALUES (1)")
        left = 'COALESCE("NULL", 0)'
        for operator, negation in (("EXCEPT", "NOT "), ("INTERSECT", "")):
            with self.subTest(operator=operator):
                sql = f"SELECT {left} FROM w {operator} SELECT k FROM u"
                rewrite = f"SELECT DISTINCT {left} FROM w WHERE {negation}EXISTS (SELECT 1 FROM u WHERE u.k = {left})"
                self.assertNotEqual(fetch_rows(self.conn, sql), fetch_rows(self.conn, rewrite))
                for column in ('"NULL"', '("NULL")'):
                    self.assert_blocked(sql.replace('"NULL"', column), "different types")
                for value in ("NULL", "(NULL)"):
                    self.assert_allowed(f"SELECT COALESCE({value}, 0) FROM w {operator} SELECT k FROM u")

    def test_column_named_like_a_clause_does_not_cut_the_query_short(self) -> None:
        self.conn.executescript("""
            CREATE TABLE t (k INT NOT NULL, window INT, fetch INT, for INT);
            CREATE TABLE v (k INT NOT NULL, window INT NOT NULL);
        """)
        join = "SELECT r.k FROM r JOIN s ON window = 1 RIGHT JOIN u ON s.k = u.k"
        for operator in ("EXCEPT", "INTERSECT"):
            for branch in ("SELECT k, window FROM t", "SELECT k, fetch FROM t", "SELECT k, for FROM t", join):
                with self.subTest(operator=operator, branch=branch):
                    self.assert_blocked(f"{branch} {operator} {branch}", "named like a clause")
            # A real WINDOW clause and a qualified column are still read.
            for branch in ("SELECT k FROM v WINDOW w AS (ORDER BY k)", "SELECT k, v.window FROM v"):
                with self.subTest(operator=operator, branch=branch):
                    self.assert_allowed(f"{branch} {operator} {branch}")

    def test_schema_without_types_does_not_block(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            schema = Path(folder) / "schema.sql"
            schema.write_text("CREATE TABLE p (a integer NOT NULL, b bigint NOT NULL);", encoding="utf-8")
            conn = load_schema_connection(schema, "postgres")
            self.addCleanup(conn.close)
            for sql in ("SELECT a FROM p EXCEPT SELECT b FROM p", "SELECT a FROM p EXCEPT SELECT 1"):
                self.assertTrue(scan_sql_text(conn, sql, rules="rule11")[0].allowed)

    def test_mysql_types_are_compared(self) -> None:
        # MySQL compares 1 and '01' as numbers with =, but as strings in EXCEPT.
        with tempfile.TemporaryDirectory() as folder:
            schema = Path(folder) / "schema.sql"
            schema.write_text(
                "CREATE TABLE p (a int NOT NULL, b varchar(8) NOT NULL, c date NOT NULL, d decimal(10,2) NOT NULL,"
                " e enum('x','y') NOT NULL, f bigint unsigned NOT NULL, g char(3) NOT NULL, h varchar(8) NOT NULL,"
                " i varchar(8) NOT NULL, k point NOT NULL, m multipoint NOT NULL);\n"
                "ALTER TABLE p MODIFY h int NOT NULL, CHANGE i j datetime NOT NULL;",
                encoding="utf-8",
            )
            conn = load_schema_connection(schema, "mysql")
        self.addCleanup(conn.close)
        for left, right, allowed in (
            ("a", "b", False),
            ("a", "c", False),
            ("k", "a", False),
            ("m", "a", False),
            ("b", "c", False),
            ("a", "e", False),
            ("b", "h", False),
            ("b", "j", False),
            ("c", "1", False),
            ("a", "d", True),
            ("a", "f", True),
            ("a", "h", True),
            ("a", "1", True),
            ("b", "g", True),
            ("c", "c", True),
        ):
            with self.subTest(left=left, right=right):
                finding = scan_sql_text(conn, f"SELECT {left} FROM p EXCEPT SELECT {right} FROM p", rules="rule11")[0]
                self.assertEqual(finding.allowed, allowed, finding.reason)
                sql = f"SELECT {left} FROM p INTERSECT SELECT {right} FROM p"
                finding = scan_sql_text(conn, sql, rules="rule11")[0]
                self.assertEqual(finding.allowed, allowed, finding.reason)

    def test_mysql_values_that_are_not_columns_are_compared(self) -> None:
        # With =, MySQL reads 1 and '01' as the same number. EXCEPT and INTERSECT see two different strings.
        with tempfile.TemporaryDirectory() as folder:
            schema = Path(folder) / "schema.sql"
            schema.write_text(
                "CREATE TABLE p (n int NOT NULL, m bigint NOT NULL, s varchar(8) NOT NULL, c char(3) NOT NULL)"
                " COLLATE=utf8mb4_bin;",
                encoding="utf-8",
            )
            conn = load_schema_connection(schema, "mysql")
        self.addCleanup(conn.close)
        for left, right, allowed in (
            ("1", "'01'", False),
            ("COALESCE(NULL, 1)", "COALESCE(NULL, '01')", False),
            ("COALESCE(NULL, 1)", "'01'", False),
            ("COUNT(*)", "'01'", False),
            ("COALESCE(n, 0)", "COALESCE(s, '')", False),
            ("COALESCE(1, '01')", "1", False),
            # The type of these is not known.
            ("COALESCE(1, '01')", "COALESCE('01', 1)", False),
            ("COALESCE(LOWER(s), 'x')", "COALESCE(n + 1, 0)", False),
            ("1", "2", True),
            ("'a'", "'b'", True),
            ("COALESCE(NULL, 1)", "COALESCE((NULL), 2)", True),
            ("COALESCE(NULL, 'a')", "COALESCE(NULL, 'b')", True),
            ("COALESCE(n, 0)", "COALESCE(m, 0)", True),
            ("COALESCE(s, '')", "COALESCE(c, '')", True),
            ("n", "COALESCE(NULL, 1)", True),
        ):
            for operator in ("EXCEPT", "INTERSECT"):
                for first, second in ((left, right), (right, left)):
                    with self.subTest(operator=operator, first=first, second=second):
                        sql = f"SELECT {first} FROM p {operator} SELECT {second} FROM p"
                        finding = scan_sql_text(conn, sql, rules="rule11")[0]
                        self.assertEqual(finding.allowed, allowed, finding.reason)
                        if not allowed:
                            self.assertIn("different types", finding.reason)
        for operator in ("EXCEPT", "INTERSECT"):
            self.assertFalse(scan_sql_text(conn, f"SELECT 1 {operator} SELECT '01'", rules="rule11")[0].allowed)

    def test_chain_mixing_intersect_with_another_operator_is_blocked(self) -> None:
        # SQLite runs this from left to right; PostgreSQL and DuckDB run INTERSECT first and return 1 and 2.
        chain = "SELECT 1 UNION SELECT 2"
        rows = fetch_rows(self.conn, f"SELECT * FROM ({chain}) EXCEPT SELECT 2 INTERSECT SELECT 3")
        self.assertEqual(rows, [])

        for sql, count in (
            ("SELECT k FROM r EXCEPT SELECT k FROM s INTERSECT SELECT k FROM u", 2),
            ("SELECT k FROM r INTERSECT SELECT k FROM s EXCEPT SELECT k FROM u", 2),
            ("SELECT k FROM r UNION SELECT k FROM s INTERSECT SELECT k FROM u", 1),
        ):
            with self.subTest(sql=sql):
                findings = self.scan(sql)
                self.assertEqual(len(findings), count)
                for finding in findings:
                    self.assertFalse(finding.allowed)
                    self.assertIn("order", finding.reason)
                    self.assertEqual(finding.lean_theorem, "")

    def test_chain_of_one_operator_checks_every_step(self) -> None:
        findings = self.scan("SELECT k FROM r EXCEPT SELECT k FROM s EXCEPT SELECT y FROM s")
        self.assertEqual([item.allowed for item in findings], [True, False])
        self.assertEqual([item.inner_column for item in findings], ["s.k", "s.y"])

    def test_except_after_union_checks_both_sides_of_the_union(self) -> None:
        self.assert_blocked("SELECT k FROM u UNION SELECT x FROM r EXCEPT SELECT y FROM s", "r.x is nullable")
        self.assert_allowed("SELECT k FROM u UNION ALL SELECT k FROM r EXCEPT SELECT k FROM s")

    def test_union_and_all_variants_are_not_reported(self) -> None:
        for operator in ("UNION", "UNION ALL", "EXCEPT ALL", "INTERSECT ALL"):
            with self.subTest(operator=operator):
                self.assertEqual(self.scan(f"SELECT x FROM r {operator} SELECT y FROM s"), [])

    def test_except_that_lists_columns_is_not_a_set_operation(self) -> None:
        self.assertEqual(self.scan("SELECT * EXCEPT (x) FROM r"), [])
        self.assertEqual(self.scan("SELECT r.* EXCEPT (x) FROM r"), [])
        # Here "*" is the name of a column.
        self.assert_blocked('SELECT NULL AS "*" EXCEPT (SELECT NULL)', "cannot be verified")

    def test_star_after_a_table_name_does_not_hide_the_operator(self) -> None:
        # PostgreSQL: FROM r * also reads the tables that inherit from r.
        for operator in ("EXCEPT", "INTERSECT"):
            with self.subTest(operator=operator):
                self.assert_blocked(f"SELECT x FROM r * {operator} (SELECT y FROM s)", "r.x is nullable")
                self.assert_allowed(f"SELECT k FROM r * {operator} (SELECT k FROM s *)")
        self.assertEqual(self.scan("SELECT k, r.* EXCEPT (x) FROM r"), [])
        self.assertEqual(len(self.scan("SELECT * EXCEPT (x) FROM r * EXCEPT (SELECT k FROM s)")), 1)
        self.assertEqual(len(self.scan("SELECT k FROM s EXCEPT SELECT * EXCEPT (x) FROM r")), 1)

    def test_distinct_keyword_after_the_operator(self) -> None:
        self.assert_allowed("SELECT k FROM r EXCEPT DISTINCT SELECT k FROM s")
        self.assert_blocked("SELECT x FROM r INTERSECT DISTINCT SELECT y FROM s", "r.x is nullable")

    def test_parentheses_and_nested_queries(self) -> None:
        for sql in (
            "(SELECT x FROM r) EXCEPT (SELECT y FROM s)",
            "(SELECT x FROM r EXCEPT SELECT y FROM s) UNION ALL SELECT k FROM u",
            "SELECT k FROM u WHERE k IN (SELECT x FROM r EXCEPT SELECT y FROM s)",
            "SELECT d.x FROM (SELECT x FROM r EXCEPT SELECT y FROM s) AS d",
            "WITH c AS (SELECT x FROM r EXCEPT SELECT y FROM s) SELECT x FROM c",
            "INSERT INTO u SELECT x FROM r EXCEPT SELECT y FROM s",
        ):
            with self.subTest(sql=sql):
                self.assert_blocked(sql, "r.x is nullable")
        self.assert_allowed("INSERT INTO u SELECT k FROM r EXCEPT SELECT k FROM s")

    def test_compound_operand_is_blocked(self) -> None:
        findings = self.scan("(SELECT k FROM r EXCEPT SELECT k FROM s) EXCEPT SELECT k FROM u")
        self.assertEqual(sorted(item.allowed for item in findings), [False, True])
        # The first SELECT alone would look safe.
        self.assert_blocked("SELECT k FROM r EXCEPT (SELECT k FROM s UNION SELECT NULL)", "not a plain SELECT")

    def test_column_of_an_enclosing_query_is_blocked(self) -> None:
        self.assert_blocked(
            "SELECT k FROM r WHERE EXISTS (SELECT r.k INTERSECT SELECT s.k FROM s)", "enclosing query"
        )

    def test_cli_runs_only_the_selected_rule(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            schema = Path(folder) / "schema.sql"
            schema.write_text("\n".join(DDL), encoding="utf-8")
            sql = "SELECT x FROM r EXCEPT SELECT y FROM s"
            base = ["--schema", str(schema), "--query", sql, "--format", "json", "--rules"]
            code, out, _ = run_cli([*base, "rule11"])
            report = json.loads(out)
            self.assertEqual((code, report["blocked_count"]), (1, 1))
            self.assertEqual(report["findings"][0]["rule"], "rule11")
            code, out, _ = run_cli([*base, "rule10"])
            self.assertEqual((code, json.loads(out)["checked_count"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
