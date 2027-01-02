# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 14 checks for splitting SUM(a + b) into SUM(a) + SUM(b) (issue #24)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from schema_gate import scan_sql_text

from tests._helpers import load_db, run_cli


class TestRule14Addition(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = load_db(
            [
                "CREATE TABLE t (a INT NOT NULL, b INT);",
                "CREATE TABLE s (a INT NOT NULL, b INT NOT NULL);",
            ]
        )
        self.addCleanup(self.conn.close)

    def test_split_checks_both_operands_once(self) -> None:
        for expr in ("a + b", "b + a"):
            with self.subTest(expr=expr):
                findings = scan_sql_text(self.conn, f"SELECT SUM({expr}) FROM t")
                self.assertEqual([(f.rule, f.allowed) for f in findings], [("rule14", False)])
                self.assertIn("t.b is nullable", findings[0].reason)
        self.assertEqual(scan_sql_text(self.conn, "SELECT SUM(a) + SUM(b) FROM t", rules="rule14"), [])

    def test_same_scope_where_not_null_filters_allow_nullable_terms(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE a (id INT NOT NULL, x INT, y INT NOT NULL, z INT);
            """
        )
        for sql in (
            "SELECT SUM(x + y) FROM a WHERE x IS NOT NULL",
            "SELECT SUM(x + z) FROM a WHERE x IS NOT NULL AND z IS NOT NULL",
            "SELECT SUM(x + y + z) FROM a WHERE x IS NOT NULL AND z IS NOT NULL",
        ):
            with self.subTest(sql=sql):
                findings = scan_sql_text(self.conn, sql, rules="rule14")
                self.assertEqual(len(findings), 1)
                self.assertTrue(findings[0].allowed)

    def test_or_and_partial_where_not_null_filters_remain_blocked(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE a (id INT NOT NULL, x INT, y INT NOT NULL, z INT);
            """
        )
        for sql in (
            "SELECT SUM(x + y) FROM a WHERE x IS NOT NULL OR y > 0",
            "SELECT SUM(x + z) FROM a WHERE x IS NOT NULL",
        ):
            with self.subTest(sql=sql):
                findings = scan_sql_text(self.conn, sql, rules="rule14")
                self.assertEqual(len(findings), 1)
                self.assertFalse(findings[0].allowed)
                expected = "a.x is nullable" if "x + y" in sql else "a.z is nullable"
                self.assertIn(expected, findings[0].reason)

    def test_or_after_unquoted_window_filter_is_not_treated_as_conjunctive(self) -> None:
        self.conn.executescript(
            '''
            CREATE TABLE window_case (x INT, y INT NOT NULL, "window" INT);
            INSERT INTO window_case VALUES (NULL, 11, 1), (3, 2, 1);
            '''
        )
        sql = (
            "SELECT SUM(x+y), SUM(x)+SUM(y) FROM window_case "
            "WHERE x IS NOT NULL AND window = 1 OR y = 11"
        )
        self.assertEqual(
            self.conn.execute(sql).fetchone(),
            (5, 16),
        )
        findings = scan_sql_text(self.conn, sql, rules="rule14")
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)

        allowed = scan_sql_text(
            self.conn,
            "SELECT SUM(x+y) FROM window_case WHERE x IS NOT NULL AND y > 0",
            rules="rule14",
        )
        self.assertEqual(len(allowed), 1)
        self.assertTrue(allowed[0].allowed)

    def test_filter_on_one_self_join_alias_does_not_cover_other_alias(self) -> None:
        sql = (
            "SELECT SUM(m1.b + m2.b) FROM t m1 JOIN t m2 "
            "ON m1.a = m2.a WHERE m1.b IS NOT NULL"
        )
        findings = scan_sql_text(self.conn, sql, rules="rule14")
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)
        self.assertIn("m2.b is nullable", findings[0].reason)

    def test_kelvin_sign_self_join_alias_is_distinct_for_both_signs(self) -> None:
        kelvin = "\u212a"
        self.conn.executescript(
            "CREATE TABLE a (x INT, y INT NOT NULL);"
            "INSERT INTO a VALUES (NULL, 11), (3, 2);"
        )
        for operator, kelvin_expected, k_expected in (("+", (5, 16), (10, 10)), ("-", (1, -10), (2, 2))):
            with self.subTest(operator=operator):
                base = (
                    f"SELECT SUM(k.x {operator} k.y), SUM(k.x) {operator} SUM(k.y) "
                    f'FROM a AS k CROSS JOIN a AS "{kelvin}" '
                )
                with self.subTest(filter_alias=kelvin):
                    sql = base + f'WHERE "{kelvin}".x IS NOT NULL'
                    self.assertEqual(self.conn.execute(sql).fetchone(), kelvin_expected)
                    findings = scan_sql_text(self.conn, sql, rules="rule14")
                    self.assertEqual(len(findings), 1)
                    self.assertFalse(findings[0].allowed)

                with self.subTest(filter_alias="k"):
                    sql = base + "WHERE k.x IS NOT NULL"
                    self.assertEqual(self.conn.execute(sql).fetchone(), k_expected)
                    findings = scan_sql_text(self.conn, sql, rules="rule14")
                    self.assertEqual(len(findings), 1)
                    self.assertTrue(findings[0].allowed)

    def test_outer_scope_binding_is_not_covered_by_inner_where_filter(self) -> None:
        sql = (
            "SELECT (SELECT SUM(t.b + s.b) FROM s "
            "WHERE t.b IS NOT NULL) FROM t"
        )
        findings = scan_sql_text(self.conn, sql, rules="rule14")
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)
        self.assertIn("binds to an enclosing query", findings[0].reason)

    def test_on_clause_not_null_filter_does_not_cover_term(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE p (id INT NOT NULL, x INT);
            """
        )
        sql = (
            "SELECT SUM(t.a + p.x) FROM t LEFT JOIN p "
            "ON t.a = p.id AND p.x IS NOT NULL"
        )
        findings = scan_sql_text(self.conn, sql, rules="rule14")
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)

    def test_window_sum_checks_inner_aggregate(self) -> None:
        for table, allowed in (("t", False), ("s", True)):
            with self.subTest(table=table):
                sql = f"SELECT SUM(SUM(a + b)) OVER () FROM {table}"
                findings = scan_sql_text(self.conn, sql, rules="rule14")
                self.assertEqual([f.allowed for f in findings], [allowed])
                self.assertIn(f"SUM({table}.a) + SUM({table}.b)", findings[0].reason)

    def test_window_sum_is_blocked_when_grouping_sets_add_nulls(self) -> None:
        self.conn.executescript(
            "CREATE TABLE window_rollup (x INT, y INT NOT NULL);"
            "INSERT INTO window_rollup VALUES (3, 2), (NULL, 11);"
        )
        for grouping in (
            "ROLLUP (x, y)",
            "CUBE (x, y)",
            "GROUPING SETS ((x, y), (x), ())",
        ):
            for operator in ("+", "-"):
                with self.subTest(grouping=grouping, operator=operator):
                    sql = (
                        "SELECT SUM(x " + operator + " y) OVER (), "
                        "SUM(x) OVER () " + operator + " SUM(y) OVER () "
                        "FROM window_rollup WHERE x IS NOT NULL GROUP BY " + grouping
                    )
                    findings = scan_sql_text(self.conn, sql, rules="rule14")
                    self.assertEqual(len(findings), 1)
                    self.assertFalse(findings[0].allowed)
                    self.assertIn("can add NULLs before the window SUM", findings[0].reason)

        ordinary = scan_sql_text(
            self.conn,
            "SELECT SUM(x + y) OVER () FROM window_rollup "
            "WHERE x IS NOT NULL GROUP BY x, y",
            rules="rule14",
        )
        self.assertEqual(len(ordinary), 1)
        self.assertTrue(ordinary[0].allowed)

    def test_filtered_window_sum_is_blocked_when_rollup_adds_nulls(self) -> None:
        self.conn.execute("CREATE TABLE filtered_rollup (x INT, y INT NOT NULL)")
        for operator in ("+", "-"):
            with self.subTest(operator=operator):
                sql = (
                    "SELECT SUM(x " + operator + " y) FILTER (WHERE 1 = 1) OVER (), "
                    "SUM(x) FILTER (WHERE 1 = 1) OVER () " + operator + " "
                    "SUM(y) FILTER (WHERE 1 = 1) OVER () FROM filtered_rollup "
                    "WHERE x IS NOT NULL GROUP BY ROLLUP (x, y)"
                )
                findings = scan_sql_text(self.conn, sql, rules="rule14")
                self.assertEqual(len(findings), 1)
                self.assertFalse(findings[0].allowed)
                self.assertIn("can add NULLs before the window SUM", findings[0].reason)

    def test_end_column_does_not_close_a_case_expression(self) -> None:
        self.conn.execute("CREATE TABLE periods (end INT NOT NULL, offset_days INT)")
        for column in ("end", "(periods.end)"):
            with self.subTest(column=column):
                sql = f"SELECT SUM({column} + offset_days) FROM periods"
                findings = scan_sql_text(self.conn, sql, rules="rule14")
                self.assertEqual([f.allowed for f in findings], [False])
                self.assertIn("periods.offset_days is nullable", findings[0].reason)
        sql = "SELECT SUM(CASE WHEN a > 0 THEN a + b END) FROM t"
        self.assertEqual(scan_sql_text(self.conn, sql, rules="rule14"), [])

    def test_null_extended_and_unverified_operands_blocked(self) -> None:
        for sql, reason in (
            ("SELECT SUM(t.a + s.b) FROM t LEFT JOIN s ON t.a = s.a", "outer join"),
            ("WITH c AS (SELECT a, b FROM s) SELECT SUM(c.a + c.b) FROM c", "projection nullability"),
            ("SELECT SUM(d.a + d.b) FROM (SELECT a, b FROM s) AS d", "projection nullability"),
        ):
            with self.subTest(sql=sql):
                findings = scan_sql_text(self.conn, sql, rules="rule14")
                self.assertEqual([f.allowed for f in findings], [False])
                self.assertIn(reason, findings[0].reason)

    def test_scalar_subquery_scanned_in_its_own_scope(self) -> None:
        sql = "SELECT SUM((SELECT SUM(a + b) FROM s)), SUM(ALL (SELECT a + b FROM s LIMIT 1)) FROM t"
        findings = scan_sql_text(self.conn, sql, rules="rule14")
        self.assertEqual([(f.outer_column, f.allowed) for f in findings], [("s.a + s.b", True)])

        sql = "SELECT SUM(a + (SELECT a + b FROM s LIMIT 1)) FROM t"
        findings = scan_sql_text(self.conn, sql, rules="rule14")
        self.assertEqual([f.allowed for f in findings], [False])
        self.assertIn("SUM(t.a) + SUM((SELECT a + b FROM s LIMIT 1))", findings[0].reason)

    def test_cli_rules_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            schema = Path(tmp) / "schema.sql"
            schema.write_text("CREATE TABLE t (a INT NOT NULL, b INT);", encoding="utf-8")
            args = ["--schema", str(schema), "--query", "SELECT SUM(a + b) FROM t", "--json"]
            code, out, err = run_cli([*args, "--rules", "rule14"])
            self.assertEqual((code, err), (1, ""))
            report = json.loads(out)
            self.assertEqual((report["checked_count"], report["blocked_count"]), (1, 1))
            self.assertEqual(report["findings"][0]["rule"], "rule14")

            code, out, err = run_cli([*args, "--rules", "rule02"])
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out)["findings"], [])
