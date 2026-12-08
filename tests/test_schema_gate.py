"""The Rule 1 schema gate must reject the counterexamples already in SCORECARD.md."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from schema_gate import (
    QueryFinding,
    ScanReport,
    allow_not_in_to_not_exists,
    load_schema_connection,
    main,
    scan_sql_path,
    scan_sql_text,
)


def _load(ddl: list[str]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    for stmt in ddl:
        conn.execute(stmt)
    return conn


def _rows(conn: sqlite3.Connection, query: str) -> list[tuple[object, ...]]:
    return conn.execute(query).fetchall()


NOT_IN = "SELECT x FROM l WHERE x NOT IN (SELECT y FROM r) ORDER BY x"
NOT_EXISTS = "SELECT x FROM l WHERE NOT EXISTS (SELECT 1 FROM r WHERE r.y = l.x) ORDER BY x"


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
            "SELECT s.id, m.x FROM s LEFT JOIN m ON s.id = m.id WHERE m.x NOT IN (SELECT y FROM r) ORDER BY s.id"
        )
        left_join_not_exists = (
            "SELECT s.id, m.x "
            "FROM s "
            "LEFT JOIN m ON s.id = m.id "
            "WHERE NOT EXISTS (SELECT 1 FROM r WHERE r.y = m.x) "
            "ORDER BY s.id"
        )
        try:
            by_query = allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=left_join_not_in)
            self.assertFalse(by_query.allowed)
            self.assertIn("m.x", by_query.reason)
            self.assertIn("outer join", by_query.reason.lower())

            by_flag = allow_not_in_to_not_exists(conn, "m", "x", "r", "y", outer_null_extended=True)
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
            "SELECT s.id, m.x FROM s LEFT JOIN m ON s.id = m.id WHERE s.id NOT IN (SELECT y FROM r) ORDER BY s.id"
        )
        preserved_not_exists = (
            "SELECT s.id, m.x "
            "FROM s "
            "LEFT JOIN m ON s.id = m.id "
            "WHERE NOT EXISTS (SELECT 1 FROM r WHERE r.y = s.id) "
            "ORDER BY s.id"
        )
        try:
            decision = allow_not_in_to_not_exists(conn, "s", "id", "r", "y", query=preserved_not_in)
            self.assertTrue(decision.allowed)
            self.assertEqual(_rows(conn, preserved_not_in), [(2, None)])
            self.assertEqual(_rows(conn, preserved_not_in), _rows(conn, preserved_not_exists))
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
            right_join = "SELECT m.x FROM m RIGHT JOIN s ON s.id = m.id WHERE m.x NOT IN (SELECT y FROM r)"
            self.assertFalse(allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=right_join).allowed)

            full_join = "SELECT s.id, m.x FROM s FULL OUTER JOIN m ON s.id = m.id WHERE s.id NOT IN (SELECT y FROM r)"
            self.assertFalse(allow_not_in_to_not_exists(conn, "s", "id", "r", "y", query=full_join).allowed)
            self.assertFalse(allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=full_join).allowed)

            self_join = (
                "SELECT m1.x, m2.x FROM m AS m1 LEFT JOIN m AS m2 ON m1.id = m2.id WHERE m2.x NOT IN (SELECT y FROM r)"
            )
            self.assertTrue(
                allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=self_join, outer_alias="m1").allowed
            )
            self.assertFalse(
                allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=self_join, outer_alias="m2").allowed
            )
            self.assertFalse(allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=self_join).allowed)

            nested_join = (
                "SELECT a.id, m.x FROM a "
                "LEFT JOIN (s INNER JOIN m ON s.id = m.id) ON a.id = s.id "
                "WHERE m.x NOT IN (SELECT y FROM r)"
            )
            self.assertFalse(allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=nested_join).allowed)

            inner_join = "SELECT s.id, m.x FROM s INNER JOIN m ON s.id = m.id WHERE m.x NOT IN (SELECT y FROM r)"
            self.assertTrue(allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=inner_join).allowed)

            cte_left_join = (
                "WITH j AS (SELECT s.id, m.x FROM s LEFT JOIN m ON s.id = m.id) "
                "SELECT id, x FROM j WHERE x NOT IN (SELECT y FROM r)"
            )
            self.assertFalse(allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=cte_left_join).allowed)

            natural_left_join = "SELECT s.id, m.x FROM s NATURAL LEFT JOIN m WHERE m.x NOT IN (SELECT y FROM r)"
            self.assertFalse(allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=natural_left_join).allowed)

            comment_and_string = "SELECT m.x, 'LEFT JOIN m' FROM m -- LEFT JOIN m\nWHERE m.x NOT IN (SELECT y FROM r)"
            self.assertTrue(allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=comment_and_string).allowed)

            unknown_source = "SELECT s.id FROM s WHERE s.id NOT IN (SELECT y FROM r)"
            self.assertFalse(allow_not_in_to_not_exists(conn, "m", "x", "r", "y", query=unknown_source).allowed)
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
            "SELECT l.x FROM l WHERE l.x NOT IN (SELECT s.y FROM r LEFT JOIN s ON r.id = s.id) ORDER BY l.x"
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
            by_query = allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_left_join_not_in)
            self.assertFalse(by_query.allowed)
            self.assertIn("s.y", by_query.reason)
            self.assertIn("outer join", by_query.reason.lower())
            self.assertIn("subquery", by_query.reason.lower())

            by_flag = allow_not_in_to_not_exists(conn, "l", "x", "s", "y", inner_null_extended=True)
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
            "SELECT l.x FROM l WHERE l.x NOT IN (SELECT r.y FROM r LEFT JOIN s ON r.id = s.id) ORDER BY l.x"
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
            decision = allow_not_in_to_not_exists(conn, "l", "x", "r", "y", query=inner_preserved_not_in)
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
            inner_right_join = "SELECT l.x FROM l WHERE l.x NOT IN (SELECT s.y FROM s RIGHT JOIN r ON r.id = s.id)"
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_right_join).allowed)
            self.assertTrue(allow_not_in_to_not_exists(conn, "l", "x", "r", "y", query=inner_right_join).allowed)

            inner_full_join = "SELECT l.x FROM l WHERE l.x NOT IN (SELECT s.y FROM r FULL OUTER JOIN s ON r.id = s.id)"
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "r", "y", query=inner_full_join).allowed)
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_full_join).allowed)

            inner_natural_left = "SELECT l.x FROM l WHERE l.x NOT IN (SELECT s.y FROM r NATURAL LEFT JOIN s)"
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_natural_left).allowed)

            inner_nested_join = (
                "SELECT l.x FROM l WHERE l.x NOT IN ("
                "SELECT s.y FROM a "
                "LEFT JOIN (r INNER JOIN s ON r.id = s.id) ON a.id = r.id"
                ")"
            )
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_nested_join).allowed)

            inner_inner_join = "SELECT l.x FROM l WHERE l.x NOT IN (SELECT s.y FROM r INNER JOIN s ON r.id = s.id)"
            self.assertTrue(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_inner_join).allowed)

            inner_self_join = (
                "SELECT l.x FROM l WHERE l.x NOT IN (SELECT s2.y FROM s AS s1 LEFT JOIN s AS s2 ON s1.id = s2.id)"
            )
            self.assertTrue(
                allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_self_join, inner_alias="s1").allowed
            )
            self.assertFalse(
                allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_self_join, inner_alias="s2").allowed
            )
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_self_join).allowed)

            outer_cte_for_inner = (
                "WITH j AS (SELECT r.id, s.y FROM r LEFT JOIN s ON r.id = s.id) "
                "SELECT l.x FROM l WHERE l.x NOT IN (SELECT y FROM j)"
            )
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=outer_cte_for_inner).allowed)
            self.assertTrue(allow_not_in_to_not_exists(conn, "l", "x", "r", "y", query=outer_cte_for_inner).allowed)

            inner_cte = (
                "SELECT l.x FROM l WHERE l.x NOT IN ("
                "WITH j AS (SELECT r.id, s.y FROM r LEFT JOIN s ON r.id = s.id) "
                "SELECT y FROM j"
                ")"
            )
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_cte).allowed)

            inner_derived = (
                "SELECT l.x FROM l WHERE l.x NOT IN ("
                "SELECT sub.y FROM (SELECT r.id, s.y FROM r LEFT JOIN s ON r.id = s.id) AS sub"
                ")"
            )
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_derived).allowed)

            paren_and_list_not_in = (
                "SELECT l.x FROM l "
                "WHERE l.x NOT IN (1, 2) "
                "AND (l.x NOT IN (SELECT s.y FROM r LEFT JOIN s ON r.id = s.id))"
            )
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=paren_and_list_not_in).allowed)

            inner_union = (
                "SELECT l.x FROM l WHERE l.x NOT IN ("
                "SELECT y FROM r UNION SELECT s.y FROM r LEFT JOIN s ON r.id = s.id"
                ")"
            )
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=inner_union).allowed)

            outer_null_ext_inner_clean = (
                "SELECT r.id FROM r LEFT JOIN s ON r.id = s.id WHERE r.id NOT IN (SELECT s.y FROM s)"
            )
            self.assertTrue(
                allow_not_in_to_not_exists(conn, "r", "id", "s", "y", query=outer_null_ext_inner_clean).allowed
            )

            outer_clean_inner_null_ext = (
                "SELECT s.y FROM s WHERE s.y NOT IN (SELECT s.y FROM r LEFT JOIN s ON r.id = s.id)"
            )
            self.assertFalse(
                allow_not_in_to_not_exists(conn, "s", "y", "s", "y", query=outer_clean_inner_null_ext).allowed
            )

            missing_subquery = "SELECT l.x FROM l"
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=missing_subquery).allowed)

            missing_inner_source = "SELECT l.x FROM l WHERE l.x NOT IN (SELECT id FROM a)"
            self.assertFalse(allow_not_in_to_not_exists(conn, "l", "x", "s", "y", query=missing_inner_source).allowed)
        finally:
            conn.close()


class TestSchemaGateCLI(unittest.TestCase):
    def _run_cli(
        self,
        argv: list[str],
        *,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        patch_env = env if env is not None else {}
        with (
            mock.patch.dict(os.environ, patch_env, clear=False),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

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

    def test_cli_inline_query_sound_and_blocked_exit_codes_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            schema = Path(tmp) / "schema.sql"
            schema.write_text(
                "\n".join(
                    [
                        "CREATE TABLE s (id INT NOT NULL);",
                        "CREATE TABLE m (id INT NOT NULL, x INT NOT NULL);",
                        "CREATE TABLE r (y INT NOT NULL);",
                        "CREATE TABLE nullable_r (y INT);",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            sound_query = "SELECT s.id FROM s LEFT JOIN m ON s.id = m.id WHERE s.id NOT IN (SELECT y FROM r)"
            code, out, err = self._run_cli(["--schema", str(schema), "--query", sound_query, "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(err, "")
            payload = json.loads(out)
            self.assertEqual(payload["status"], "passed")
            self.assertTrue(payload["passed"])
            self.assertEqual(payload["checked_count"], 1)
            self.assertEqual(payload["blocked_count"], 0)
            self.assertEqual(len(payload["findings"]), 1)
            self.assertTrue(payload["findings"][0]["allowed"])
            self.assertEqual(payload["findings"][0]["outer_column"], "s.id")
            self.assertEqual(payload["findings"][0]["inner_column"], "r.y")

            unsafe_left_join = "SELECT s.id, m.x FROM s LEFT JOIN m ON s.id = m.id WHERE m.x NOT IN (SELECT y FROM r)"
            code, out, err = self._run_cli(["--schema", str(schema), "--query", unsafe_left_join, "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(err, "")
            payload = json.loads(out)
            self.assertEqual(payload["status"], "blocked")
            self.assertFalse(payload["passed"])
            self.assertEqual(payload["checked_count"], 1)
            self.assertEqual(payload["blocked_count"], 1)
            self.assertFalse(payload["findings"][0]["allowed"])
            self.assertIn("outer join", payload["findings"][0]["reason"].lower())

            code_warn, out_warn, _ = self._run_cli(
                [
                    "--schema",
                    str(schema),
                    "--query",
                    unsafe_left_join,
                    "--warn-only",
                    "--json",
                ]
            )
            self.assertEqual(code_warn, 0)
            warn_payload = json.loads(out_warn)
            self.assertEqual(warn_payload["status"], "blocked")
            self.assertFalse(warn_payload["passed"])
            self.assertEqual(warn_payload["blocked_count"], 1)

            nullable_query = "SELECT m.x FROM m WHERE m.x NOT IN (SELECT y FROM nullable_r)"
            code_null, out_null, _ = self._run_cli(["--schema", str(schema), "--query", nullable_query])
            self.assertEqual(code_null, 1)
            self.assertIn("[BLOCK]", out_null)
            self.assertIn("nullable_r.y", out_null)

    def test_cli_multistatement_sql_file_quotes_comments_and_directory_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            schema = root / "schema.sql"
            schema.write_text(
                "\n".join(
                    [
                        "CREATE TABLE l (id INT NOT NULL, x INT NOT NULL);",
                        "CREATE TABLE r (id INT NOT NULL, y INT NOT NULL);",
                        "CREATE TABLE s (id INT NOT NULL, y INT NOT NULL);",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            sql_dir = root / "queries"
            sub_dir = sql_dir / "nested"
            sub_dir.mkdir(parents=True)

            file_a = sql_dir / "01_safe.sql"
            file_a.write_text(
                "\n".join(
                    [
                        "-- comment with ; and NOT IN (SELECT y FROM r);",
                        "/* block comment ; NOT IN (SELECT y FROM r) */",
                        "SELECT 'literal;with;semicolons', l.x FROM l WHERE l.x NOT IN (1, 2);",
                        'SELECT "l"."x" FROM "l" WHERE "l"."x" NOT IN (SELECT y FROM r);',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            file_b = sub_dir / "02_inner_left_join.sql"
            file_b.write_text(
                "\n".join(
                    [
                        "SELECT l.x FROM l",
                        "WHERE l.x NOT IN (SELECT s.y FROM r LEFT JOIN s ON r.id = s.id);",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            conn = load_schema_connection(schema)
            try:
                dir_findings = scan_sql_path(conn, sql_dir)
                self.assertEqual(len(dir_findings), 2)
                self.assertIsInstance(dir_findings[0], QueryFinding)
                self.assertTrue(dir_findings[0].allowed)
                self.assertEqual(dir_findings[0].line, 4)
                self.assertFalse(dir_findings[1].allowed)
                self.assertEqual(dir_findings[1].line, 1)
                self.assertIn("subquery", dir_findings[1].reason.lower())

                report = ScanReport(tuple(dir_findings))
                self.assertEqual(report.checked_count, 2)
                self.assertEqual(report.blocked_count, 1)
                self.assertFalse(report.passed)
            finally:
                conn.close()

            code, out, _ = self._run_cli(["--schema", str(schema), "--sql-file", str(sql_dir), "--json"])
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertEqual(payload["checked_count"], 2)
            self.assertEqual(payload["blocked_count"], 1)

            code_safe, out_safe, _ = self._run_cli(["--schema", str(schema), "--sql-file", str(file_a), "--json"])
            self.assertEqual(code_safe, 0)
            self.assertEqual(json.loads(out_safe)["checked_count"], 1)

    def test_cli_github_output_and_step_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            schema = root / "schema.sql"
            schema.write_text(
                "CREATE TABLE s (id INT NOT NULL);\n"
                "CREATE TABLE m (id INT NOT NULL, x INT NOT NULL);\n"
                "CREATE TABLE r (y INT NOT NULL);\n",
                encoding="utf-8",
            )
            gh_output = root / "gh_output.txt"
            gh_summary = root / "gh_summary.md"

            unsafe_query = "SELECT s.id, m.x FROM s LEFT JOIN m ON s.id = m.id WHERE m.x NOT IN (SELECT y FROM r)"
            code, _, _ = self._run_cli(
                [
                    "--schema",
                    str(schema),
                    "--query",
                    unsafe_query,
                    "--github-output",
                    "--github-step-summary",
                ],
                env={
                    "GITHUB_OUTPUT": str(gh_output),
                    "GITHUB_STEP_SUMMARY": str(gh_summary),
                },
            )
            self.assertEqual(code, 1)

            out_lines = gh_output.read_text(encoding="utf-8").splitlines()
            kv = dict(line.split("=", 1) for line in out_lines)
            self.assertEqual(kv["status"], "blocked")
            self.assertEqual(kv["passed"], "false")
            self.assertEqual(kv["checked_count"], "1")
            self.assertEqual(kv["blocked_count"], "1")
            self.assertIn("1 blocked", kv["summary"])

            summary_md = gh_summary.read_text(encoding="utf-8")
            self.assertIn("### SQL 3VL Rewrite Guard", summary_md)
            self.assertIn("| Blocked |", summary_md)
            self.assertIn("`m.x NOT IN r.y`", summary_md)

    def test_scan_handles_aliases_union_cte_collation_and_fail_closed_expressions(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            schema = Path(tmp) / "schema.sql"
            schema.write_text(
                "\n".join(
                    [
                        "CREATE TABLE s (id INT NOT NULL);",
                        "CREATE TABLE m (id INT NOT NULL, x INT NOT NULL);",
                        "CREATE TABLE r (id INT NOT NULL, y INT NOT NULL);",
                        "CREATE TABLE t_bin (k TEXT COLLATE BINARY NOT NULL);",
                        "CREATE TABLE t_nc (k TEXT COLLATE NOCASE NOT NULL);",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            conn = load_schema_connection(schema)
            try:
                self_join_sql = (
                    "SELECT m1.x, m2.x FROM m AS m1 LEFT JOIN m AS m2 ON m1.id = m2.id "
                    "WHERE m1.x NOT IN (SELECT y FROM r) "
                    "AND m2.x NOT IN (SELECT y FROM r)"
                )
                findings = scan_sql_text(conn, self_join_sql)
                self.assertEqual(len(findings), 2)
                self.assertTrue(findings[0].allowed)
                self.assertFalse(findings[1].allowed)

                union_sql = (
                    "SELECT m.x FROM m WHERE m.x NOT IN ("
                    "SELECT y FROM r UNION SELECT m.x FROM s LEFT JOIN m ON s.id = m.id)"
                )
                union_findings = scan_sql_text(conn, union_sql)
                self.assertEqual(len(union_findings), 1)
                self.assertFalse(union_findings[0].allowed)

                cte_sql = (
                    "WITH j AS (SELECT s.id, m.x FROM s LEFT JOIN m ON s.id = m.id) "
                    "SELECT j.x FROM j WHERE j.x NOT IN (SELECT y FROM r)"
                )
                cte_findings = scan_sql_text(conn, cte_sql)
                self.assertEqual(len(cte_findings), 1)
                self.assertFalse(cte_findings[0].allowed)

                collation_sql = "SELECT k FROM t_bin WHERE k NOT IN (SELECT k FROM t_nc)"
                collation_findings = scan_sql_text(conn, collation_sql)
                self.assertEqual(len(collation_findings), 1)
                self.assertFalse(collation_findings[0].allowed)
                self.assertIn("collation", collation_findings[0].reason.lower())

                expr_sql = (
                    "SELECT m.x FROM m WHERE COALESCE(m.x, 0) NOT IN (SELECT y FROM r);"
                    "SELECT m.x FROM m WHERE m.x NOT IN (SELECT id, y FROM r);"
                    "SELECT m.x FROM m WHERE m.x NOT IN (SELECT y FROM r;"
                )
                expr_findings = scan_sql_text(conn, expr_sql)
                self.assertEqual(len(expr_findings), 3)
                self.assertTrue(all(not item.allowed for item in expr_findings))

                no_not_in = "SELECT m.x FROM m WHERE m.x = 1"
                self.assertEqual(scan_sql_text(conn, no_not_in), [])
            finally:
                conn.close()

    def test_cli_invalid_inputs_return_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing_schema = root / "does_not_exist.sql"
            code, _, err = self._run_cli(["--schema", str(missing_schema), "--query", "SELECT 1"])
            self.assertEqual(code, 2)
            self.assertIn("Schema file not found", err)

            bad_schema = root / "bad.sql"
            bad_schema.write_text("CREATE TABLE broken (;\n", encoding="utf-8")
            code, _, err = self._run_cli(["--schema", str(bad_schema), "--query", "SELECT 1"])
            self.assertEqual(code, 2)
            self.assertIn("Failed to load schema statement", err)

            good_schema = root / "good.sql"
            good_schema.write_text("CREATE TABLE l (x INT NOT NULL);\n", encoding="utf-8")
            missing_sql = root / "missing.sql"
            code, _, err = self._run_cli(["--schema", str(good_schema), "--sql-file", str(missing_sql)])
            self.assertEqual(code, 2)
            self.assertIn("SQL path not found", err)

            with self.assertRaises(SystemExit) as ctx_missing:
                self._run_cli(["--schema", str(good_schema)])
            self.assertEqual(ctx_missing.exception.code, 2)

            with self.assertRaises(SystemExit) as ctx_both:
                self._run_cli(
                    [
                        "--schema",
                        str(good_schema),
                        "--query",
                        "SELECT 1",
                        "--sql-file",
                        str(good_schema),
                    ]
                )
            self.assertEqual(ctx_both.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
