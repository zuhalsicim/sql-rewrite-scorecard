# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Unit tests mirroring ast_visitors.py, nullability.py, tokens.py, and root shims."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import schema_gate

from sql_rewrite_scorecard import (
    SUPPORTED_RULES,
    GateDecision,
    QueryFinding,
    ScanReport,
    allow_not_in_to_not_exists,
    load_schema_connection,
    main,
    parse_rules,
    scan_sql_path,
    scan_sql_text,
)
from sql_rewrite_scorecard.ast_visitors import analyze_query_tokens, collect_not_in_sites
from sql_rewrite_scorecard.nullability import (
    column_collation,
    inspect_column_nullability,
    load_schema_catalog,
    notnull_flag,
)
from sql_rewrite_scorecard.tokens import split_sql_statements, tokenize_sql
from tests._helpers import load_db


class TestAstVisitorsAndNullability(unittest.TestCase):
    def test_backwards_compatible_schema_gate_shim_exports(self) -> None:
        self.assertIs(schema_gate.SUPPORTED_RULES, SUPPORTED_RULES)
        self.assertIs(schema_gate.GateDecision, GateDecision)
        self.assertIs(schema_gate.QueryFinding, QueryFinding)
        self.assertIs(schema_gate.ScanReport, ScanReport)
        self.assertIs(schema_gate.allow_not_in_to_not_exists, allow_not_in_to_not_exists)
        self.assertIs(schema_gate.load_schema_connection, load_schema_connection)
        self.assertIs(schema_gate.main, main)
        self.assertIs(schema_gate.parse_rules, parse_rules)
        self.assertIs(schema_gate.scan_sql_path, scan_sql_path)
        self.assertIs(schema_gate.scan_sql_text, scan_sql_text)

    def test_backwards_compatible_optimizer_audit_shim_exports(self) -> None:
        try:
            import duckdb  # noqa: F401
            import sqlglot  # noqa: F401
        except ImportError:
            self.skipTest("duckdb and sqlglot are optional audit dependencies")
        import optimizer_audit

        from sql_rewrite_scorecard import optimizer_audit as pkg_audit

        self.assertIs(optimizer_audit.audit_ten_rules, pkg_audit.audit_ten_rules)
        self.assertIs(optimizer_audit.audit_boundary_cases, pkg_audit.audit_boundary_cases)
        self.assertIs(optimizer_audit.compare_engines, pkg_audit.compare_engines)
        self.assertIs(optimizer_audit.main, pkg_audit.main)
        self.assertEqual(pkg_audit.sort_rows([(2,), (None,), (1,)]), [[1], [2], [None]])
        self.assertTrue(
            pkg_audit.rows_meet(
                "matched",
                {"sqlite_orig": [[1]], "sqlite_naive": [[1]], "duckdb_orig": [[1]], "duckdb_naive": [[1]]},
            )
        )

    def test_load_schema_connection_blocks_attach_and_pragma(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            attach_file = Path(tmp) / "attach.sql"
            attach_file.write_text("ATTACH DATABASE ':memory:' AS other;\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_schema_connection(attach_file)

            pragma_file = Path(tmp) / "pragma.sql"
            pragma_file.write_text("PRAGMA foreign_keys = ON;\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_schema_connection(pragma_file)

    def test_ast_visitor_tracks_outer_join_null_extension_and_not_in_sites(self) -> None:
        sql = (
            "SELECT s.id, m.x FROM s LEFT JOIN m ON s.id = m.id "
            "WHERE m.x NOT IN (SELECT r.y FROM a RIGHT JOIN r ON a.id = r.id);"
        )
        stmts = split_sql_statements(sql)
        self.assertEqual(len(stmts), 1)
        tokens = tokenize_sql(stmts[0][1])
        analysis = analyze_query_tokens(tokens)
        self.assertIn(("s", "s"), analysis.outer.sources)
        self.assertIn(("m", "m"), analysis.outer.null_extended)
        self.assertNotIn(("s", "s"), analysis.outer.null_extended)

        sites = collect_not_in_sites(tokens)
        self.assertEqual(len(sites), 1)
        self.assertEqual(sites[0].lhs_ref, ("m", "x"))
        self.assertEqual(len(sites[0].inner_branches), 1)
        inner_node, inner_ref = sites[0].inner_branches[0]
        self.assertEqual(inner_ref, ("r", "y"))
        self.assertIn(("a", "a"), inner_node.null_extended)
        self.assertNotIn(("r", "r"), inner_node.null_extended)

    def test_nullability_and_collation_inspector(self) -> None:
        conn = load_db(
            [
                "CREATE TABLE s (id INT NOT NULL, tag TEXT COLLATE NOCASE NOT NULL);",
                "CREATE TABLE m (id INT NOT NULL, x INT NOT NULL, note TEXT);",
            ]
        )
        try:
            tables, columns = load_schema_catalog(conn)
            self.assertEqual(column_collation(conn, "s", "tag"), "NOCASE")
            tokens = tokenize_sql("SELECT s.id, m.x, m.note FROM s LEFT JOIN m ON s.id = m.id")
            node = analyze_query_tokens(tokens).outer

            preserved = inspect_column_nullability(conn, ("s", "id"), node, tables, columns)
            self.assertTrue(preserved.is_not_null)
            self.assertFalse(preserved.is_null_extended)
            self.assertIsNone(preserved.error)

            extended = inspect_column_nullability(conn, ("m", "x"), node, tables, columns)
            self.assertTrue(extended.is_not_null)
            self.assertTrue(extended.is_null_extended)

            nullable = inspect_column_nullability(conn, ("m", "note"), node, tables, columns)
            self.assertFalse(nullable.is_not_null)
        finally:
            conn.close()


    def test_sqlite_check_is_not_null_forbids_null(self) -> None:
        conn = load_db(
            [
                "CREATE TABLE c (y INT, CHECK (y IS NOT NULL));",
                "CREATE TABLE positive (y INT, CHECK (y > 0));",
                "CREATE TABLE joined (y INT, CHECK (y > 0 AND (y IS NOT NULL)));",
                "CREATE TABLE either (y INT, CHECK (y IS NOT NULL OR y > 0));",
                "CREATE TABLE or_case (y INT, z INT, CHECK (z > 0 OR z < 5 AND y IS NOT NULL));",
                "CREATE TABLE between_case (y INT, z INT, CHECK (z BETWEEN 1 AND y IS NOT NULL));",
            ]
        )
        try:
            self.assertEqual(notnull_flag(conn, "c", "y"), 1)
            self.assertEqual(notnull_flag(conn, "positive", "y"), 0)
            self.assertEqual(notnull_flag(conn, "joined", "y"), 1)
            self.assertEqual(notnull_flag(conn, "either", "y"), 0)
            self.assertEqual(notnull_flag(conn, "or_case", "y"), 0)
            self.assertEqual(notnull_flag(conn, "between_case", "y"), 0)
        finally:
            conn.close()


    def test_sqlite_check_quoted_paren_names_stay_nullable(self) -> None:
        conn = load_db(
            [
                "CREATE TABLE t (y INT, \"(\" INT, \")\" INT, "
                "CHECK (\"(\" = 0 OR \")\" = 1 AND y IS NOT NULL));"
            ]
        )
        try:
            self.assertEqual(notnull_flag(conn, "t", "y"), 0)
        finally:
            conn.close()

    def test_sqlite_temp_table_hides_main_check(self) -> None:
        conn = load_db(
            [
                "CREATE TABLE t (y INT CHECK (y IS NOT NULL));",
                "CREATE TEMP TABLE t (y INT);",
            ]
        )
        try:
            self.assertEqual(notnull_flag(conn, "t", "y"), 0)
        finally:
            conn.close()

    def test_sqlite_temp_view_hides_main_check(self) -> None:
        conn = load_db(
            [
                "CREATE TABLE t (y INT CHECK (y IS NOT NULL));",
                "CREATE TEMP VIEW t AS SELECT 1 AS y;",
            ]
        )
        try:
            self.assertEqual(notnull_flag(conn, "t", "y"), 0)
        finally:
            conn.close()

    def test_sqlite_virtual_table_check_stays_nullable(self) -> None:
        conn = load_db(
            ["CREATE VIRTUAL TABLE t USING rtree(id, lo, hi, +y CHECK(y IS NOT NULL));"]
        )
        try:
            self.assertEqual(notnull_flag(conn, "t", "y"), 0)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
