# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""MySQL/MariaDB mysqldump schema parsing and conservative nullability tests."""

from __future__ import annotations

import contextlib
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path

from schema_gate import main

from sql_rewrite_scorecard.mysql_ddl import MySQLSchema, load_mysql_schema
from sql_rewrite_scorecard.nullability import column_collation, load_schema_catalog, notnull_flag

MYSQL_DUMP = r"""
-- MySQL dump 10.13
/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
DROP TABLE IF EXISTS `orders`;
CREATE TABLE `orders` (
  `id` int NOT NULL AUTO_INCREMENT,
  `customer_id` int DEFAULT NULL,
  `name` varchar(100) COLLATE utf8mb4_bin DEFAULT 'it\'s fine',
  `value` decimal(10,2) NOT NULL,
  PRIMARY KEY (`id`),
  KEY `customer_idx` (`customer_id`),
  CONSTRAINT `fk_customer` FOREIGN KEY (`customer_id`) REFERENCES `customers` (`id`)
) ENGINE=InnoDB AUTO_INCREMENT=100 DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE TABLE `customers` (
  `id` bigint,
  `email` varchar(100) NOT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT COLLATE=utf8mb4_general_ci;
/*!40101 SET CHARACTER_SET_CLIENT=@OLD_CHARACTER_SET_CLIENT */;
"""


def flags(sql: str, table: str = "t") -> dict[str, int] | None:
    with contextlib.closing(sqlite3.connect(":memory:")) as conn:
        load_mysql_schema(conn, sql)
        columns = load_schema_catalog(conn)[1].get(table)
        if columns is None:
            return None
        return {column: notnull_flag(conn, table, column) for column in columns.values()}


class MySQLSchemaTests(unittest.TestCase):
    def test_mysqldump_creates_tables_and_primary_key_nullability(self) -> None:
        self.assertEqual(flags(MYSQL_DUMP, "orders"), {
            "id": 1, "customer_id": 0, "name": 0, "value": 1,
        })
        self.assertEqual(flags(MYSQL_DUMP, "customers"), {"id": 1, "email": 1})

    def test_column_collation_overrides_table_default(self) -> None:
        with contextlib.closing(sqlite3.connect(":memory:")) as conn:
            load_mysql_schema(conn, MYSQL_DUMP)
            self.assertEqual(column_collation(conn, "orders", "name"), "UTF8MB4_BIN")
            self.assertEqual(column_collation(conn, "orders", "customer_id"), "UTF8MB4_UNICODE_CI")

    def test_modify_preserves_table_default_collation(self) -> None:
        with contextlib.closing(sqlite3.connect(":memory:")) as conn:
            load_mysql_schema(
                conn,
                "CREATE TABLE t (id int NOT NULL, label varchar(15)) COLLATE=utf8mb4_unicode_ci; "
                "ALTER TABLE t MODIFY label varchar(30) NOT NULL;",
            )
            self.assertEqual(column_collation(conn, "t", "label"), "UTF8MB4_UNICODE_CI")

    def test_unknown_per_column_charset_fails_closed(self) -> None:
        self.assertIsNone(
            flags("CREATE TABLE t (x varchar(20) CHARACTER SET latin1 NOT NULL);")
        )
        self.assertIsNone(
            flags("CREATE TABLE t (x varchar(20) NOT NULL); "
                  "ALTER TABLE t MODIFY x varchar(20) CHARACTER SET latin1 NOT NULL;")
        )

    def test_inline_primary_key_and_mariadb_style(self) -> None:
        self.assertEqual(
            flags("CREATE TABLE t (id int PRIMARY KEY, note text, INDEX i (note)) ENGINE=Aria;"),
            {"id": 1, "note": 0},
        )

    def test_modify_without_not_null_makes_column_nullable(self) -> None:
        self.assertEqual(
            flags("CREATE TABLE t (a int NOT NULL, b int); "
                  "ALTER TABLE t MODIFY COLUMN a bigint, MODIFY b varchar(30) NOT NULL;"),
            {"a": 0, "b": 1},
        )

    def test_change_renames_and_replaces_nullability(self) -> None:
        self.assertEqual(
            flags("CREATE TABLE t (a int NOT NULL, b int); "
                  "ALTER TABLE t CHANGE a renamed bigint, CHANGE COLUMN b other text NOT NULL;"),
            {"renamed": 0, "other": 1},
        )

    def test_primary_key_overrides_nullable_modify_and_drop_is_conservative(self) -> None:
        self.assertEqual(
            flags("CREATE TABLE t (id int, x int, PRIMARY KEY (id)); "
                  "ALTER TABLE t MODIFY id bigint;"),
            {"id": 1, "x": 0},
        )
        self.assertEqual(
            flags("CREATE TABLE t (id int, x int NOT NULL, PRIMARY KEY (id)); "
                  "ALTER TABLE t DROP PRIMARY KEY;"),
            {"id": 0, "x": 1},
        )

    def test_alter_add_primary_key(self) -> None:
        self.assertEqual(
            flags("CREATE TABLE t (id int, x int); ALTER TABLE t ADD PRIMARY KEY (id);"),
            {"id": 1, "x": 0},
        )

    def test_unsupported_alter_and_create_as_fail_closed(self) -> None:
        cases = (
            "CREATE TABLE t (a int NOT NULL); ALTER TABLE t ADD COLUMN b int;",
            "CREATE TABLE t (a int NOT NULL); ALTER TABLE t DROP COLUMN a;",
            "CREATE TABLE t (a int NOT NULL); ALTER TABLE t CONVERT TO CHARACTER SET utf8mb4;",
            "CREATE TABLE t AS SELECT 1 AS a;",
            "CREATE TABLE t LIKE other;",
            "CREATE TABLE t (a int NOT NULL, a int);",
            "CREATE TABLE t (a int); CREATE TABLE t (a int NOT NULL);",
            "CREATE TABLE t (a int, PRIMARY KEY (missing));",
        )
        for sql in cases:
            with self.subTest(sql=sql):
                self.assertIsNone(flags(sql))

    def test_drop_then_create_and_if_not_exists(self) -> None:
        self.assertEqual(
            flags("CREATE TABLE t (a int NOT NULL); DROP TABLE IF EXISTS t; "
                  "CREATE TABLE t (a int); CREATE TABLE IF NOT EXISTS t (a int NOT NULL);"),
            {"a": 0},
        )

    def test_same_bare_table_in_multiple_schemas_is_ambiguous(self) -> None:
        sql = "CREATE TABLE one.t (id int NOT NULL); CREATE TABLE two.t (id int);"
        self.assertIsNone(flags(sql))

    def test_mysql_backslash_escaped_string_does_not_split_ddl(self) -> None:
        self.assertEqual(
            flags(r"CREATE TABLE t (a int NOT NULL DEFAULT 'one\'s; quoted', b int);"),
            {"a": 1, "b": 0},
        )

    def test_cli_mysql_dialect_allows_and_blocks_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            schema = Path(tmp) / "schema.sql"
            schema.write_text(MYSQL_DUMP, encoding="utf-8")
            good = ["--schema", str(schema), "--dialect", "mysql", "--query", "SELECT COUNT(id) FROM orders"]
            bad = ["--schema", str(schema), "--dialect", "mysql", "--query",
                   "SELECT COUNT(customer_id) FROM orders"]
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(main(good), 0)
                self.assertEqual(main(bad), 1)
            self.assertIn("nullable", output.getvalue().lower())

    def test_unreadable_table_never_appears_in_schema_catalog(self) -> None:
        schema = MySQLSchema()
        schema.read("CREATE TABLE t (a int NOT NULL); ALTER TABLE t RENAME COLUMN a TO b;")
        self.assertFalse(schema.tables[None, "t"].readable)

    def test_enforced_inline_and_table_check_not_null_constraints(self) -> None:
        self.assertEqual(
            flags(
                "CREATE TABLE t ("
                "id INT PRIMARY KEY, "
                "x INT CHECK (x IS NOT NULL), "
                "y INT CONSTRAINT chk_y CHECK ((y IS NOT NULL) AND y > 0) ENFORCED, "
                "z INT, "
                "w INT, "
                "CONSTRAINT chk_z CHECK (`Z` IS NOT NULL AND w IS NOT NULL)"
                ");"
            ),
            {"id": 1, "x": 1, "y": 1, "z": 1, "w": 1},
        )
        self.assertEqual(
            flags("CREATE TABLE t (x INT, CONSTRAINT CHECK (x IS NOT NULL));"),
            {"x": 1},
        )

    def test_not_enforced_and_disjunctive_check_constraints_stay_nullable(self) -> None:
        self.assertEqual(
            flags(
                "CREATE TABLE t ("
                "id INT PRIMARY KEY, "
                "a INT CHECK (a IS NOT NULL) NOT ENFORCED, "
                "b INT, "
                "c INT, "
                "d INT, "
                "CONSTRAINT chk_b CHECK (b IS NOT NULL) NOT ENFORCED, "
                "CHECK (c IS NOT NULL OR d > 0)"
                ");"
            ),
            {"id": 1, "a": 0, "b": 0, "c": 0, "d": 0},
        )

    def test_modify_clears_previous_inline_check_not_null(self) -> None:
        self.assertEqual(
            flags(
                "CREATE TABLE t (a INT CHECK (a IS NOT NULL), b INT); "
                "ALTER TABLE t MODIFY a INT, MODIFY b INT CHECK (b IS NOT NULL);"
            ),
            {"a": 0, "b": 1},
        )
