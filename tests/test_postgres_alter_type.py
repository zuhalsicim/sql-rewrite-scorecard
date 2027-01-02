# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for PostgreSQL ALTER COLUMN TYPE with domains, schemas, arrays, and inheritance."""

from __future__ import annotations

import sqlite3
import unittest

from schema_gate import scan_sql_text

from sql_rewrite_scorecard.postgres_ddl import PostgresSchema, load_postgres_schema


class TestPostgresAlterTypeEdgeCases(unittest.TestCase):
    def _rule10_blocked(self, ddl: str) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        load_postgres_schema(conn, ddl)
        findings = scan_sql_text(conn, "SELECT * FROM t WHERE x = x", rules="rule10")
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)

    def test_multiword_type_double_precision_array_not_matched_to_double_domain(self) -> None:
        for stmt in (
            "CREATE TABLE t (x double precision[]);",
            "CREATE TABLE t (x double precision);",
            "CREATE TABLE t (x INTEGER); ALTER TABLE t ALTER COLUMN x TYPE double precision[];",
            "CREATE TABLE t (x INTEGER); ALTER TABLE t ALTER COLUMN x SET DATA TYPE double precision;",
        ):
            with self.subTest(stmt=stmt):
                ddl = f'CREATE DOMAIN "double" AS DOUBLE PRECISION NOT NULL;\n{stmt}'
                self._rule10_blocked(ddl)

    def test_explicit_schema_lookup_stays_within_schema(self) -> None:
        for stmt in (
            "CREATE TABLE t (x pg_catalog.int4);",
            "CREATE TABLE t (x INTEGER); ALTER TABLE t ALTER COLUMN x TYPE pg_catalog.int4;",
            "CREATE TABLE t (x INTEGER); ALTER TABLE t ALTER COLUMN x SET DATA TYPE pg_catalog.int4;",
        ):
            with self.subTest(stmt=stmt):
                ddl = f"CREATE DOMAIN public.int4 AS INTEGER NOT NULL;\n{stmt}"
                self._rule10_blocked(ddl)

        # Positive controls: explicit public.pos_int, unqualified pos_int, and public alias for unqualified d
        ddl_pos = """
        CREATE DOMAIN public.int4 AS INTEGER NOT NULL;
        CREATE DOMAIN public.pos_int AS INTEGER NOT NULL;
        CREATE DOMAIN d AS INTEGER NOT NULL;
        CREATE TABLE t (a pg_catalog.int4, b public.pos_int, c pos_int, e public.d);
        """
        schema = PostgresSchema()
        schema.read(ddl_pos)
        cols = schema.tables[None, "t"].columns
        self.assertFalse(cols["a"].not_null)
        self.assertTrue(cols["b"].not_null)
        self.assertTrue(cols["c"].not_null)
        self.assertTrue(cols["e"].not_null)

    def test_multiple_parents_preserve_explicit_not_null_on_domain_drop(self) -> None:
        for parents in ("p1, p2", "p2, p1"):
            with self.subTest(parents=parents):
                ddl = f"""
                CREATE DOMAIN pos_int AS INTEGER NOT NULL;
                CREATE TABLE p1 (x pos_int);
                CREATE TABLE p2 (x pos_int NOT NULL);
                CREATE TABLE child () INHERITS ({parents});
                ALTER DOMAIN pos_int DROP NOT NULL;
                """
                schema = PostgresSchema()
                schema.read(ddl)
                self.assertFalse(schema.tables[None, "p1"].columns["x"].not_null)
                self.assertTrue(schema.tables[None, "p2"].columns["x"].not_null)
                self.assertTrue(schema.tables[None, "child"].columns["x"].not_null)

    def test_parent_type_change_preserves_explicit_not_null_in_inheritance(self) -> None:
        child_own_ddl = """
        CREATE DOMAIN pos_int AS INTEGER NOT NULL;
        CREATE TABLE parent (x pos_int);
        CREATE TABLE child (x pos_int NOT NULL) INHERITS (parent);
        ALTER TABLE parent ALTER COLUMN x TYPE INTEGER;
        """
        schema_child = PostgresSchema()
        schema_child.read(child_own_ddl)
        self.assertFalse(schema_child.tables[None, "parent"].columns["x"].not_null)
        self.assertTrue(schema_child.tables[None, "child"].columns["x"].not_null)

        parent_own_ddl = """
        CREATE DOMAIN pos_int AS INTEGER NOT NULL;
        CREATE TABLE parent (x pos_int NOT NULL);
        CREATE TABLE child () INHERITS (parent);
        ALTER TABLE parent ALTER COLUMN x SET DATA TYPE INTEGER;
        """
        schema_parent = PostgresSchema()
        schema_parent.read(parent_own_ddl)
        self.assertTrue(schema_parent.tables[None, "parent"].columns["x"].not_null)
        self.assertTrue(schema_parent.tables[None, "child"].columns["x"].not_null)

    def test_unquoted_case_folding_and_storage_compression_options(self) -> None:
        for stmt in (
            "CREATE TABLE t (x D);",
            "CREATE TABLE t (x INTEGER); ALTER TABLE t ALTER COLUMN x TYPE D;",
            "CREATE TABLE t (x INTEGER); ALTER TABLE t ALTER COLUMN x SET DATA TYPE D;",
        ):
            with self.subTest(stmt=stmt):
                ddl = f'CREATE DOMAIN d AS INTEGER;\nCREATE DOMAIN "D" AS INTEGER NOT NULL;\n{stmt}'
                self._rule10_blocked(ddl)

        storage_ddl = """
        CREATE DOMAIN d AS TEXT NOT NULL;
        CREATE TABLE t (x d STORAGE EXTERNAL);
        CREATE TABLE u (x d COMPRESSION pglz);
        """
        schema = PostgresSchema()
        schema.read(storage_ddl)
        self.assertTrue(schema.tables[None, "t"].columns["x"].not_null)
        self.assertEqual(schema.tables[None, "t"].columns["x"].type_name, (None, "d"))
        self.assertTrue(schema.tables[None, "u"].columns["x"].not_null)
        self.assertEqual(schema.tables[None, "u"].columns["x"].type_name, (None, "d"))

    def test_alter_domain_different_spelling_synchronizes_entries(self) -> None:
        qualified_then_unqualified = """
        CREATE DOMAIN public.d AS INTEGER NOT NULL;
        ALTER DOMAIN d DROP NOT NULL;
        CREATE TABLE t (x INTEGER);
        ALTER TABLE t ALTER COLUMN x TYPE public.d;
        """
        self._rule10_blocked(qualified_then_unqualified)

        unqualified_then_qualified = """
        CREATE DOMAIN d AS INTEGER NOT NULL;
        ALTER DOMAIN public.d DROP NOT NULL;
        CREATE TABLE t (x INTEGER);
        ALTER TABLE t ALTER COLUMN x SET DATA TYPE d;
        """
        self._rule10_blocked(unqualified_then_qualified)

    def test_alter_table_set_not_null_propagates_to_children_respecting_only(self) -> None:
        base = "CREATE DOMAIN d AS INT NOT NULL;\nCREATE TABLE p(x d);\nCREATE TABLE c() INHERITS(p);\n"

        with_set = PostgresSchema()
        with_set.read(base + "ALTER TABLE p ALTER COLUMN x SET NOT NULL;\nALTER TABLE p ALTER COLUMN x TYPE INT;")
        self.assertTrue(with_set.tables[None, "p"].columns["x"].not_null)
        self.assertTrue(with_set.tables[None, "c"].columns["x"].not_null)

        with_only = PostgresSchema()
        with_only.read(base + "ALTER TABLE ONLY p ALTER COLUMN x SET NOT NULL;\nALTER TABLE p ALTER COLUMN x TYPE INT;")
        self.assertTrue(with_only.tables[None, "p"].columns["x"].not_null)
        self.assertFalse(with_only.tables[None, "c"].columns["x"].not_null)

        without_set = PostgresSchema()
        without_set.read(base + "ALTER TABLE p ALTER COLUMN x TYPE INT;")
        self.assertFalse(without_set.tables[None, "p"].columns["x"].not_null)
        self.assertFalse(without_set.tables[None, "c"].columns["x"].not_null)

    def test_other_schema_domain_not_synchronized_with_unqualified_domain(self) -> None:
        ddl = """
        CREATE SCHEMA other;
        CREATE DOMAIN d AS INTEGER;
        CREATE DOMAIN other.d AS INTEGER;
        ALTER DOMAIN d SET NOT NULL;
        CREATE TABLE t (x other.d);
        """
        self._rule10_blocked(ddl)

    def test_unqualified_builtin_type_not_matched_to_public_domain(self) -> None:
        for stmt in (
            "CREATE TABLE t (x int4);",
            "CREATE TABLE t (x TEXT); ALTER TABLE t ALTER COLUMN x TYPE int4 USING NULL::int4;",
            "CREATE TABLE t (x TEXT); ALTER TABLE t ALTER COLUMN x SET DATA TYPE int4;",
        ):
            with self.subTest(stmt=stmt):
                self._rule10_blocked(f"CREATE DOMAIN public.int4 AS INTEGER NOT NULL;\n{stmt}")

    def test_domain_built_on_not_null_domain_inherits_nullability(self) -> None:
        ddl = """
        CREATE DOMAIN d AS INTEGER NOT NULL;
        CREATE DOMAIN e AS d;
        CREATE TABLE t (x d, y e);
        ALTER TABLE t ALTER COLUMN x TYPE e;
        """
        schema = PostgresSchema()
        schema.read(ddl)
        self.assertTrue(schema.tables[None, "t"].columns["x"].not_null)
        self.assertTrue(schema.tables[None, "t"].columns["y"].not_null)

        after_drop = PostgresSchema()
        after_drop.read(ddl + "\nALTER DOMAIN d DROP NOT NULL;")
        self.assertFalse(after_drop.tables[None, "t"].columns["x"].not_null)
        self.assertFalse(after_drop.tables[None, "t"].columns["y"].not_null)

        after_set = PostgresSchema()
        after_set.read(
            "CREATE DOMAIN d AS INTEGER;\nCREATE DOMAIN e AS d;\n"
            "CREATE TABLE t (x e);\nALTER DOMAIN d SET NOT NULL;"
        )
        self.assertTrue(after_set.tables[None, "t"].columns["x"].not_null)

    def test_parent_add_constraint_propagates_not_null_to_children(self) -> None:
        for add_stmt in (
            "ALTER TABLE p ADD CHECK (x IS NOT NULL);",
            "ALTER TABLE p ADD PRIMARY KEY (x);",
            "ALTER TABLE p ADD NOT NULL x;",
        ):
            with self.subTest(add_stmt=add_stmt):
                ddl = (
                    "CREATE DOMAIN d AS INT NOT NULL;\nCREATE TABLE p(x d);\n"
                    f"CREATE TABLE c() INHERITS(p);\n{add_stmt}\nALTER TABLE p ALTER COLUMN x TYPE INT;"
                )
                schema = PostgresSchema()
                schema.read(ddl)
                self.assertTrue(schema.tables[None, "p"].columns["x"].not_null)
                self.assertTrue(schema.tables[None, "c"].columns["x"].not_null)

        no_inherit = PostgresSchema()
        no_inherit.read(
            "CREATE DOMAIN d AS INT NOT NULL;\nCREATE TABLE p(x d);\nCREATE TABLE c() INHERITS(p);\n"
            "ALTER TABLE p ADD CHECK (x IS NOT NULL) NO INHERIT;\nALTER TABLE p ALTER COLUMN x TYPE INT;"
        )
        self.assertFalse(no_inherit.tables[None, "p"].columns["x"].not_null)
        self.assertFalse(no_inherit.tables[None, "c"].columns["x"].not_null)

    def test_alter_column_type_to_domain_propagates_inheritance_and_drop(self) -> None:
        ddl = """
        CREATE DOMAIN public.pos_int AS INT NOT NULL;
        CREATE TABLE parent (x INT, y INT);
        CREATE TABLE child () INHERITS (parent);
        ALTER TABLE parent
            ALTER COLUMN x TYPE public.pos_int COLLATE "nocase",
            ALTER COLUMN y SET DATA TYPE pos_int;
        """
        schema = PostgresSchema()
        schema.read(ddl)
        self.assertTrue(schema.tables[None, "parent"].columns["x"].not_null)
        self.assertTrue(schema.tables[None, "parent"].columns["x"].domain_not_null)
        self.assertEqual(schema.tables[None, "parent"].columns["x"].type_name, ("public", "pos_int"))
        self.assertEqual(schema.tables[None, "parent"].columns["x"].collation, "nocase")
        self.assertTrue(schema.tables[None, "child"].columns["x"].not_null)
        self.assertTrue(schema.tables[None, "child"].columns["y"].not_null)

        after_drop = ddl + "\nALTER DOMAIN public.pos_int DROP NOT NULL;"
        schema_after = PostgresSchema()
        schema_after.read(after_drop)
        self.assertFalse(schema_after.tables[None, "parent"].columns["x"].not_null)
        self.assertFalse(schema_after.tables[None, "child"].columns["x"].not_null)
        self.assertFalse(schema_after.tables[None, "child"].columns["y"].not_null)

    def test_unqualified_tsvector_stays_nullable_while_public_tsvector_is_not_null(self) -> None:
        for alter in (
            "ALTER TABLE t ALTER COLUMN x TYPE tsvector USING NULL::tsvector;",
            "ALTER TABLE t ALTER COLUMN x SET DATA TYPE tsvector;",
        ):
            with self.subTest(alter=alter):
                self._rule10_blocked(
                    f"CREATE DOMAIN public.tsvector AS INT NOT NULL;\nCREATE TABLE t (x INT);\n{alter}"
                )

        for alter in (
            "ALTER TABLE t ALTER COLUMN x TYPE public.tsvector USING NULL::public.tsvector;",
            "ALTER TABLE t ALTER COLUMN x SET DATA TYPE public.tsvector;",
        ):
            with self.subTest(alter=alter):
                conn = sqlite3.connect(":memory:")
                self.addCleanup(conn.close)
                load_postgres_schema(
                    conn, f"CREATE DOMAIN public.tsvector AS INT NOT NULL;\nCREATE TABLE t (x INT);\n{alter}"
                )
                findings = scan_sql_text(conn, "SELECT * FROM t WHERE x = x", rules="rule10")
                self.assertEqual(len(findings), 1)
                self.assertTrue(findings[0].allowed)

    def test_sql_aliases_and_builtin_array_names_stay_nullable_when_unqualified(self) -> None:
        for domain_decl, unqual_type, qual_type in (
            ('CREATE DOMAIN public."float" AS INT NOT NULL;', "float", 'public."float"'),
            ("CREATE DOMAIN public.dec AS INT NOT NULL;", "dec", "public.dec"),
            ("CREATE DOMAIN public._int4 AS INT NOT NULL;", "_int4", "public._int4"),
        ):
            for alter_kw in ("TYPE", "SET DATA TYPE"):
                with self.subTest(unqual_type=unqual_type, alter_kw=alter_kw):
                    self._rule10_blocked(
                        f"{domain_decl}\nCREATE TABLE t (x INT);\n"
                        f"ALTER TABLE t ALTER COLUMN x {alter_kw} {unqual_type};"
                    )

                    conn = sqlite3.connect(":memory:")
                    self.addCleanup(conn.close)
                    load_postgres_schema(
                        conn,
                        f"{domain_decl}\nCREATE TABLE t (x INT);\n"
                        f"ALTER TABLE t ALTER COLUMN x {alter_kw} {qual_type};",
                    )
                    findings = scan_sql_text(conn, "SELECT * FROM t WHERE x = x", rules="rule10")
                    self.assertEqual(len(findings), 1)
                    self.assertTrue(findings[0].allowed)

    def test_ambiguous_unqualified_domain_stays_nullable(self) -> None:
        for alter_kw in ("TYPE", "SET DATA TYPE"):
            with self.subTest(alter_kw=alter_kw):
                ddl = (
                    "CREATE SCHEMA other;\n"
                    "CREATE DOMAIN public.d AS INT NOT NULL;\n"
                    "CREATE DOMAIN other.d AS INT;\n"
                    "CREATE TABLE t (x INT);\n"
                    f"ALTER TABLE t ALTER COLUMN x {alter_kw} d;"
                )
                self._rule10_blocked(ddl)

    def test_alter_domain_alias_preserves_inherited_base_type(self) -> None:
        for domain_decl, alter_target in (
            ("CREATE DOMAIN public.e AS d;", "e"),
            ("CREATE DOMAIN e AS d;", "public.e"),
        ):
            with self.subTest(domain_decl=domain_decl, alter_target=alter_target):
                ddl = (
                    "CREATE DOMAIN d AS INT NOT NULL;\n"
                    f"{domain_decl}\n"
                    f"ALTER DOMAIN {alter_target} DROP NOT NULL;\n"
                    "CREATE TABLE t (x public.e, y e);"
                )
                schema = PostgresSchema()
                schema.read(ddl)
                self.assertTrue(schema.tables[None, "t"].columns["x"].not_null)
                self.assertTrue(schema.tables[None, "t"].columns["y"].not_null)


if __name__ == "__main__":
    unittest.main()
