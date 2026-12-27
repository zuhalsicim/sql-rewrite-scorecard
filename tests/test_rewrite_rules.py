# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Unit tests mirroring rewrite_rules.py and rule_tautology.py (Rules 2, 4, 5, 7, and 10)."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

from tests._helpers import fetch_rows, load_db, multi_rule_schema_conn


class TestRewriteRules(unittest.TestCase):
    def test_rule02_count_col_sound_nullable_outer_join_and_expressions(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            sound = scan_sql_text(conn, "SELECT COUNT(m.x) FROM m")
            self.assertEqual(len(sound), 1)
            self.assertTrue(sound[0].allowed)
            self.assertEqual(sound[0].rule, "rule02")
            self.assertEqual(sound[0].lean_theorem, "rule02_sound_not_null")
            self.assertEqual(sound[0].display_expression(), "COUNT(m.x)")

            preserved = scan_sql_text(conn, "SELECT COUNT(s.id) FROM s LEFT JOIN m ON s.id = m.id")
            self.assertEqual(len(preserved), 1)
            self.assertTrue(preserved[0].allowed)
            self.assertEqual(preserved[0].lean_theorem, "rule02_sound_not_null")

            nullable = scan_sql_text(conn, "SELECT COUNT(m.note) FROM m")
            self.assertEqual(len(nullable), 1)
            self.assertFalse(nullable[0].allowed)
            self.assertEqual(nullable[0].rule, "rule02")
            self.assertEqual(nullable[0].lean_theorem, "rule02_unsound_nullable")
            self.assertIn("nullable", nullable[0].reason.lower())

            outer_ext = scan_sql_text(conn, "SELECT COUNT(m.x) FROM s LEFT JOIN m ON s.id = m.id")
            self.assertEqual(len(outer_ext), 1)
            self.assertFalse(outer_ext[0].allowed)
            self.assertEqual(outer_ext[0].lean_theorem, "rule02_unsound_nullable")
            self.assertIn("outer join", outer_ext[0].reason.lower())

            expr_blocked = scan_sql_text(conn, "SELECT COUNT(m.x + 1), COUNT(NULL), COUNT(missing_col) FROM m")
            self.assertEqual(len(expr_blocked), 3)
            self.assertTrue(all(not item.allowed for item in expr_blocked))
            self.assertTrue(all(item.rule == "rule02" for item in expr_blocked))
            self.assertTrue(all(item.lean_theorem == "rule02_unsound_nullable" for item in expr_blocked))

            ignored = scan_sql_text(conn, "SELECT COUNT(*), COUNT(DISTINCT m.note), COUNT(1) FROM m")
            self.assertEqual(ignored, [])
        finally:
            conn.close()

    def test_rule02_count_ifnull_with_a_non_null_literal(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            safe = scan_sql_text(
                conn, "SELECT COUNT(IFNULL(m.note, '')), COUNT(IFNULL(m.note, 0)) FROM m"
            )
            self.assertEqual(safe, [])

            blocked = scan_sql_text(
                conn, "SELECT COUNT(IFNULL(m.note, NULL)), COUNT(IFNULL(m.note, m.note)) FROM m"
            )
            self.assertEqual(len(blocked), 2)
            self.assertTrue(all(not item.allowed for item in blocked))
            self.assertTrue(all(item.rule == "rule02" for item in blocked))
        finally:
            conn.close()

    def test_rule04_tautology_or_sound_nullable_and_outer_join(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            sound = scan_sql_text(conn, "SELECT m.x FROM m WHERE m.x = 5 OR m.x <> 5")
            self.assertEqual(len(sound), 1)
            self.assertTrue(sound[0].allowed)
            self.assertEqual(sound[0].rule, "rule04")
            self.assertEqual(sound[0].lean_theorem, "rule04_sound_not_null")

            sound_bang = scan_sql_text(conn, "SELECT m.x FROM m WHERE m.id = 1 AND (5 != m.x OR m.x = 5)")
            self.assertEqual(len(sound_bang), 1)
            self.assertTrue(sound_bang[0].allowed)
            self.assertEqual(sound_bang[0].lean_theorem, "rule04_sound_not_null")

            nullable = scan_sql_text(conn, "SELECT x FROM nullable_t WHERE x = 5 OR x <> 5")
            self.assertEqual(len(nullable), 1)
            self.assertFalse(nullable[0].allowed)
            self.assertEqual(nullable[0].rule, "rule04")
            self.assertEqual(nullable[0].lean_theorem, "rule04_unsound_nullable")

            col_vs_nullable = scan_sql_text(
                conn,
                "SELECT m.x FROM m INNER JOIN r ON m.id = r.y WHERE m.x = r.opt OR m.x != r.opt",
            )
            self.assertEqual(len(col_vs_nullable), 1)
            self.assertFalse(col_vs_nullable[0].allowed)
            self.assertEqual(col_vs_nullable[0].lean_theorem, "rule04_unsound_nullable")

            outer_ext = scan_sql_text(
                conn,
                "SELECT s.id FROM s LEFT JOIN m ON s.id = m.id WHERE m.x = 5 OR m.x <> 5",
                rules="rule04",
            )
            self.assertEqual(len(outer_ext), 1)
            self.assertFalse(outer_ext[0].allowed)
            self.assertEqual(outer_ext[0].rule, "rule04")
            self.assertEqual(outer_ext[0].lean_theorem, "rule04_unsound_nullable")
            self.assertIn("outer join", outer_ext[0].reason.lower())

            null_lit = scan_sql_text(conn, "SELECT m.x FROM m WHERE m.x = NULL OR m.x <> NULL")
            self.assertEqual(len(null_lit), 1)
            self.assertFalse(null_lit[0].allowed)
            self.assertEqual(null_lit[0].lean_theorem, "rule04_unsound_nullable")
        finally:
            conn.close()
    
    def test_rule04_negated_equality_complement(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            # Negated equality on a NOT NULL column is a safe complement.
            for negated in ("NOT m.x = 5", "NOT (m.x = 5)"):
                sql = f"SELECT m.x FROM m WHERE m.x = 5 OR {negated}"
                with self.subTest(sql=sql):
                    findings = scan_sql_text(conn, sql, rules="rule04")
                    self.assertEqual(len(findings), 1, sql)
                    self.assertTrue(findings[0].allowed, sql)
                    self.assertEqual(
                        findings[0].lean_theorem,
                        "rule04_sound_not_null",
                        sql,
                    )

            # The same expression on a nullable column must be blocked.
            nullable = scan_sql_text(
                conn,
                "SELECT x FROM nullable_t WHERE x = 5 OR NOT x = 5",
                rules="rule04",
            )
            self.assertEqual(len(nullable), 1)
            self.assertFalse(nullable[0].allowed)
            self.assertEqual(nullable[0].rule, "rule04")
            self.assertEqual(
                nullable[0].lean_theorem,
                "rule04_unsound_nullable",
            )

            # Different comparison values are an ordinary filter, not a pair.
            different = scan_sql_text(
                conn,
                "SELECT m.x FROM m WHERE m.x = 5 OR NOT m.x = 4",
                rules="rule04",
            )
            self.assertEqual(different, [])

            # SQL three-valued logic: UNKNOWN remains UNKNOWN under NOT.
            null_result = conn.execute(
                "SELECT NULL = 5 OR NOT NULL = 5"
            ).fetchone()[0]
            self.assertIsNone(null_result)
        finally:
            conn.close()

    def test_rule04_ordering_complement_pairs(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            # Sound on NOT NULL column m.x
            for sql in (
                "SELECT m.x FROM m WHERE m.x > 5 OR m.x <= 5",
                "SELECT m.x FROM m WHERE m.x < 5 OR m.x >= 5",
                "SELECT m.x FROM m WHERE m.x > 5 OR 5 >= m.x",
            ):
                res = scan_sql_text(conn, sql)
                self.assertEqual(len(res), 1, sql)
                self.assertTrue(res[0].allowed, sql)
                self.assertEqual(res[0].rule, "rule04", sql)
                self.assertEqual(res[0].lean_theorem, "", sql)

            # Blocked on nullable column
            for sql in (
                "SELECT m.note FROM m WHERE m.note > 'a' OR m.note <= 'a'",
                "SELECT m.note FROM m WHERE m.note < 'a' OR m.note >= 'a'",
            ):
                res = scan_sql_text(conn, sql)
                self.assertEqual(len(res), 1, sql)
                self.assertFalse(res[0].allowed, sql)
                self.assertEqual(res[0].rule, "rule04", sql)
                self.assertEqual(res[0].lean_theorem, "", sql)

            # Normal filters with different values must NOT be reported
            for sql in (
                "SELECT m.x FROM m WHERE m.x > 5 OR m.x <= 4",
                "SELECT m.x FROM m WHERE m.x < 5 OR m.x >= 6",
            ):
                self.assertEqual(scan_sql_text(conn, sql), [], sql)
        finally:
            conn.close()

    def test_correlated_tautologies_change_rows_after_a_left_join(self) -> None:
        conn = multi_rule_schema_conn()
        self.addCleanup(conn.close)
        conn.executescript("""
            INSERT INTO s VALUES (1, 'matched'), (2, 'unmatched');
            INSERT INTO m VALUES (1, 5, NULL);
            INSERT INTO r VALUES (1, NULL);
        """)
        query = (
            "SELECT s.id FROM s LEFT JOIN m ON s.id = m.id "
            "WHERE EXISTS (SELECT 1 FROM r WHERE {}) ORDER BY s.id"
        )
        self.assertEqual(fetch_rows(conn, query.format("TRUE")), [(1,), (2,)])
        for rule, predicate in (("rule04", "m.x = 5 OR m.x <> 5"), ("rule10", "m.x = m.x")):
            with self.subTest(rule=rule):
                sql = query.format(predicate)
                self.assertEqual(fetch_rows(conn, sql), [(1,)])
                (finding,) = scan_sql_text(conn, sql, rules=rule)
                self.assertFalse(finding.allowed)
                self.assertIn("outer join", finding.reason)

    def test_correlated_tautologies_use_the_nearest_alias(self) -> None:
        conn = multi_rule_schema_conn()
        self.addCleanup(conn.close)
        outer = "SELECT s.id FROM s LEFT JOIN m AS rhs ON s.id = rhs.id WHERE EXISTS "
        for rule, predicate in (("rule04", "rhs.x = 5 OR rhs.x <> 5"), ("rule10", "rhs.x = rhs.x")):
            for source, allowed in (("m AS other", False), ("m AS rhs", True)):
                with self.subTest(rule=rule, source=source):
                    sql = outer + f"(SELECT 1 FROM {source} WHERE EXISTS (SELECT 1 FROM m AS local WHERE {predicate}))"
                    (finding,) = scan_sql_text(conn, sql, rules=rule)
                    self.assertEqual(finding.outer_column, "rhs.x")
                    self.assertEqual(finding.allowed, allowed)

    def test_rule05_outer_join_where_pushdown_operators_and_exclusions(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            ops_sql = (
                "SELECT s.id FROM s LEFT JOIN m ON s.id = m.id "
                "WHERE m.x = 99 AND m.x <> 1 AND m.x != 2 AND m.x < 10 "
                "AND m.x <= 20 AND m.x > 0 AND m.x >= 5 AND m.x IN (1, 2) "
                "AND m.note LIKE 'a%' AND m.x BETWEEN 1 AND 100"
            )
            findings = scan_sql_text(conn, ops_sql, rules="rule05")
            self.assertEqual(len(findings), 10)
            self.assertTrue(all(not item.allowed for item in findings))
            self.assertTrue(all(item.rule == "rule05" for item in findings))
            self.assertTrue(all(item.lean_theorem == "rule05_unsound_outer_join" for item in findings))

            right_findings = scan_sql_text(
                conn,
                "SELECT s.id FROM m RIGHT JOIN s ON s.id = m.id WHERE 99 = m.x",
                rules="rule05",
            )
            self.assertEqual(len(right_findings), 1)
            self.assertFalse(right_findings[0].allowed)
            self.assertEqual(right_findings[0].outer_column, "m.x")

            full_findings = scan_sql_text(
                conn,
                "SELECT s.id FROM s FULL OUTER JOIN m ON s.id = m.id WHERE s.id = 1 AND m.x = 2",
                rules="rule05",
            )
            self.assertEqual(len(full_findings), 2)
            self.assertTrue(all(item.lean_theorem == "rule05_unsound_outer_join" for item in full_findings))

            self_join = scan_sql_text(
                conn,
                "SELECT m1.id FROM m AS m1 LEFT JOIN m AS m2 ON m1.id = m2.id WHERE m1.x = 1 AND m2.x = 2",
                rules="rule05",
            )
            self.assertEqual(len(self_join), 1)
            self.assertEqual(self_join[0].outer_column, "m2.x")

            safe_sql = (
                "SELECT s.id FROM s LEFT JOIN m ON s.id = m.id WHERE m.x IS NULL AND m.note IS NOT NULL AND s.id = 1;"
                "SELECT s.id FROM s INNER JOIN m ON s.id = m.id WHERE m.x = 99;"
            )
            self.assertEqual(scan_sql_text(conn, safe_sql, rules="rule05"), [])
        finally:
            conn.close()

    def test_rule07_not_in_literal_list_with_null(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            blocked = scan_sql_text(conn, "SELECT s.id FROM s WHERE s.id NOT IN (2, NULL)")
            self.assertEqual(len(blocked), 1)
            self.assertFalse(blocked[0].allowed)
            self.assertEqual(blocked[0].rule, "rule07")
            self.assertEqual(blocked[0].lean_theorem, "rule07_not_in_with_null_always_false")
            self.assertEqual(blocked[0].outer_column, "s.id")
            self.assertEqual(blocked[0].inner_column, "(2, NULL)")

            paren_null = scan_sql_text(conn, "SELECT m.x FROM m WHERE m.x NOT IN (1, (NULL), 3)")
            self.assertEqual(len(paren_null), 1)
            self.assertFalse(paren_null[0].allowed)
            self.assertEqual(paren_null[0].rule, "rule07")

            safe = scan_sql_text(conn, "SELECT s.id FROM s WHERE s.id NOT IN (1, 2, 3)")
            self.assertEqual(safe, [])
        finally:
            conn.close()

    def test_rule07_nullable_list_column_can_drop_a_row(self) -> None:
        conn = load_db([
            "CREATE TABLE l (id INT NOT NULL, x INT NOT NULL, n INT)",
            "INSERT INTO l VALUES (1, 1, 5), (2, 2, NULL)",
        ])
        try:
            original = "SELECT id FROM l WHERE x NOT IN (7) ORDER BY id"
            changed = "SELECT id FROM l WHERE x NOT IN (7, n) ORDER BY id"
            self.assertEqual(fetch_rows(conn, original), [(1,), (2,)])
            self.assertEqual(fetch_rows(conn, changed), [(1,)])
            self.assertEqual(scan_sql_text(conn, original), [])
            finding, = scan_sql_text(conn, changed)
            self.assertFalse(finding.allowed)
            self.assertEqual(finding.rule, "rule07")
            self.assertEqual(finding.lean_theorem, "rule07_unsound_nullable")
            self.assertIn("l.n", finding.reason)
            self.assertNotIn("every row", finding.reason)
        finally:
            conn.close()

    def test_rule07_list_column_respects_outer_joins(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            sql = "SELECT s.id FROM s {} JOIN m AS b ON s.id = b.id WHERE s.id NOT IN (7, (b.x))"
            self.assertEqual(scan_sql_text(conn, sql.format("INNER"), rules="rule07"), [])
            finding, = scan_sql_text(conn, sql.format("LEFT"), rules="rule07")
            self.assertFalse(finding.allowed)
            self.assertIn("b.x", finding.reason)
            self.assertIn("outer join", finding.reason)
            mixed = "SELECT m.x FROM m WHERE m.x NOT IN (m.note, NULL)"
            literal, = scan_sql_text(conn, mixed)
            self.assertEqual(literal.lean_theorem, "rule07_not_in_with_null_always_false")
        finally:
            conn.close()

    def test_rule10_self_equality_sound_nullable_outer_join_and_non_matches(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            sound = scan_sql_text(conn, "SELECT m.x FROM m WHERE m.x = m.x")
            self.assertEqual(len(sound), 1)
            self.assertTrue(sound[0].allowed)
            self.assertEqual(sound[0].rule, "rule10")
            self.assertEqual(sound[0].lean_theorem, "rule10_sound_not_null")
            self.assertEqual(sound[0].display_expression(), "m.x = m.x")

            mixed = scan_sql_text(conn, "SELECT m.x FROM m WHERE m.x = x")
            self.assertEqual(len(mixed), 1)
            self.assertTrue(mixed[0].allowed)

            nullable = scan_sql_text(conn, "SELECT x FROM nullable_t WHERE x = x")
            self.assertEqual(len(nullable), 1)
            self.assertFalse(nullable[0].allowed)
            self.assertEqual(nullable[0].rule, "rule10")
            self.assertEqual(nullable[0].lean_theorem, "rule10_unsound_nullable")

            outer_ext = scan_sql_text(
                conn,
                "SELECT s.id FROM s LEFT JOIN m ON s.id = m.id WHERE m.x = m.x",
                rules="rule10",
            )
            self.assertEqual(len(outer_ext), 1)
            self.assertFalse(outer_ext[0].allowed)
            self.assertEqual(outer_ext[0].lean_theorem, "rule10_unsound_nullable")
            self.assertIn("outer join", outer_ext[0].reason.lower())

            non_self = scan_sql_text(
                conn,
                "SELECT m1.x FROM m AS m1 INNER JOIN m AS m2 ON m1.id = m2.id WHERE m1.x = m2.x AND 1 = 1",
            )
            self.assertEqual(non_self, [])

            unknown = scan_sql_text(conn, "SELECT m.x FROM m WHERE ghost = ghost")
            self.assertEqual(len(unknown), 1)
            self.assertFalse(unknown[0].allowed)
            self.assertEqual(unknown[0].lean_theorem, "rule10_unsound_nullable")
        finally:
            conn.close()

    def test_derived_projections_shadowed_bools_case_is_null_collation_and_having_edge_cases(self) -> None:
        conn = load_db(
            [
                "CREATE TABLE s (id INT NOT NULL);",
                "CREATE TABLE m (id INT NOT NULL, x INT NOT NULL);",
                "CREATE TABLE nullable_t (x INT);",
                "CREATE TABLE flags (true INT);",
                "CREATE TABLE t_bin (a TEXT COLLATE BINARY NOT NULL);",
                "CREATE TABLE t_nc (b TEXT COLLATE NOCASE NOT NULL);",
            ]
        )
        try:
            derived_count = scan_sql_text(conn, "SELECT COUNT(d.x) FROM (SELECT NULL AS x FROM m) d")
            self.assertEqual(len(derived_count), 1)
            self.assertFalse(derived_count[0].allowed)
            self.assertEqual(derived_count[0].rule, "rule02")

            cte_self_eq = scan_sql_text(conn, "WITH c AS (SELECT NULL AS x FROM m) SELECT c.x FROM c WHERE c.x = c.x")
            self.assertEqual(len(cte_self_eq), 1)
            self.assertFalse(cte_self_eq[0].allowed)
            self.assertEqual(cte_self_eq[0].rule, "rule10")

            shadowed = scan_sql_text(conn, "SELECT COUNT(true) FROM flags")
            self.assertEqual(len(shadowed), 1)
            self.assertFalse(shadowed[0].allowed)
            self.assertEqual(shadowed[0].lean_theorem, "rule02_unsound_nullable")

            self.assertEqual(scan_sql_text(conn, "SELECT COUNT(), COUNT(TRUE), COUNT(FALSE) FROM m"), [])

            case_r5 = scan_sql_text(
                conn,
                "SELECT s.id FROM s LEFT JOIN m ON s.id = m.id WHERE m.x = CASE WHEN s.id IS NULL THEN 2 ELSE 1 END",
                rules="rule05",
            )
            self.assertEqual(len(case_r5), 1)
            self.assertFalse(case_r5[0].allowed)
            self.assertEqual(case_r5[0].lean_theorem, "rule05_unsound_outer_join")

            swapped_coll = scan_sql_text(
                conn,
                "SELECT t_bin.a FROM t_bin INNER JOIN t_nc ON 1 = 1 WHERE t_bin.a = t_nc.b OR t_nc.b <> t_bin.a",
                rules="rule04",
            )
            self.assertEqual(len(swapped_coll), 1)
            self.assertFalse(swapped_coll[0].allowed)
            self.assertEqual(swapped_coll[0].lean_theorem, "")
            self.assertIn("collation", swapped_coll[0].reason.lower())

            same_order_coll = scan_sql_text(
                conn,
                "SELECT t_bin.a FROM t_bin INNER JOIN t_nc ON 1 = 1 WHERE t_bin.a = t_nc.b OR t_bin.a <> t_nc.b",
                rules="rule04",
            )
            self.assertEqual(len(same_order_coll), 1)
            self.assertTrue(same_order_coll[0].allowed)
            self.assertEqual(same_order_coll[0].lean_theorem, "rule04_sound_not_null")

            safe_in = scan_sql_text(
                conn,
                "SELECT m.x FROM m WHERE m.x IN (1, 2) OR m.x NOT IN (1, 2)",
                rules="rule04",
            )
            self.assertEqual(len(safe_in), 1)
            self.assertTrue(safe_in[0].allowed)
            self.assertEqual(safe_in[0].lean_theorem, "")

            nullable_in = scan_sql_text(
                conn,
                "SELECT x FROM nullable_t WHERE x IN (1, 2) OR x NOT IN (1, 2)",
                rules="rule04",
            )
            self.assertEqual(len(nullable_in), 1)
            self.assertFalse(nullable_in[0].allowed)
            self.assertEqual(nullable_in[0].lean_theorem, "")

            outer_in = scan_sql_text(
                conn,
                "SELECT s.id FROM s LEFT JOIN m ON s.id = m.id "
                "WHERE m.x IN (1, 2) OR m.x NOT IN (1, 2)",
                rules="rule04",
            )
            self.assertEqual(len(outer_in), 1)
            self.assertFalse(outer_in[0].allowed)
            self.assertEqual(outer_in[0].lean_theorem, "")
            self.assertIn("outer join", outer_in[0].reason.lower())

            self.assertEqual(
                scan_sql_text(
                    conn,
                    "SELECT m.x FROM m WHERE m.x IN (1, 2) OR m.x NOT IN (1, 3)",
                    rules="rule04",
                ),
                [],
            )
            self.assertEqual(
                scan_sql_text(
                    conn,
                    "SELECT m.x FROM m WHERE m.x IN (1, 2) OR m.id NOT IN (1, 2)",
                    rules="rule04",
                ),
                [],
            )
            null_in = scan_sql_text(
                conn,
                "SELECT m.x FROM m WHERE m.x IN (1, NULL) OR m.x NOT IN (1, NULL)",
                rules="rule04",
            )
            self.assertEqual(len(null_in), 1)
            self.assertFalse(null_in[0].allowed)
            self.assertEqual(null_in[0].lean_theorem, "")
            self.assertIn("NULL", null_in[0].reason.upper())
            self.assertEqual(
                scan_sql_text(
                    conn,
                    "SELECT m.x FROM m WHERE m.x IN (SELECT id FROM m) "
                    "OR m.x NOT IN (SELECT id FROM m)",
                    rules="rule04",
                ),
                [],
            )
            self.assertEqual(
                scan_sql_text(
                    conn,
                    "SELECT m.x FROM m WHERE m.x IN (1 + 2) OR m.x NOT IN (1 + 2)",
                    rules="rule04",
                ),
                [],
            )

            nested_r7 = scan_sql_text(
                conn,
                "SELECT s.id FROM s WHERE s.id NOT IN (CASE WHEN s.id NOT IN (2, NULL) THEN 3 ELSE 1 END)",
                rules="rule07",
            )
            self.assertEqual(len(nested_r7), 1)
            self.assertFalse(nested_r7[0].allowed)
            self.assertEqual(nested_r7[0].lean_theorem, "rule07_not_in_with_null_always_false")

            self.assertEqual(scan_sql_text(conn, "SELECT COUNT(*) FROM m HAVING x = x"), [])
            self.assertEqual(scan_sql_text(conn, "SELECT COUNT(*) FROM m HAVING x = 1 OR x <> 1"), [])

            r1_coll = scan_sql_text(conn, "SELECT a FROM t_bin WHERE a NOT IN (SELECT b FROM t_nc)", rules="rule01")
            self.assertEqual(len(r1_coll), 1)
            self.assertFalse(r1_coll[0].allowed)
            self.assertEqual(r1_coll[0].lean_theorem, "")
            self.assertIn("collation", r1_coll[0].reason.lower())
            ge_nullable = scan_sql_text(conn, "SELECT m.x FROM m WHERE m.note >= m.note", rules="rule10")
            self.assertEqual(len(ge_nullable), 1)
            self.assertFalse(ge_nullable[0].allowed)
            le_nullable = scan_sql_text(conn, "SELECT m.x FROM m WHERE m.note <= m.note", rules="rule10")
            self.assertEqual(len(le_nullable), 1)
            self.assertFalse(le_nullable[0].allowed)
            ge_sound = scan_sql_text(conn, "SELECT m.x FROM m WHERE m.x >= m.x", rules="rule10")
            self.assertEqual(len(ge_sound), 1)
            self.assertTrue(ge_sound[0].allowed)
            le_sound = scan_sql_text(conn, "SELECT m.x FROM m WHERE m.x <= m.x", rules="rule10")
            self.assertEqual(len(le_sound), 1)
            self.assertTrue(le_sound[0].allowed)
            cte_star = scan_sql_text(conn, "WITH c AS (SELECT * FROM m) SELECT COUNT(c.x) FROM c", rules="rule02")
            self.assertEqual(len(cte_star), 1)
            self.assertTrue(cte_star[0].allowed)
            cte_null = scan_sql_text(conn, "WITH c AS (SELECT * FROM m) SELECT COUNT(c.note) FROM c", rules="rule02")
            self.assertEqual(len(cte_null), 1)
            self.assertFalse(cte_null[0].allowed)
            cte_cols = scan_sql_text(conn, "WITH c AS (SELECT x FROM m) SELECT COUNT(c.x) FROM c", rules="rule02")
            self.assertEqual(len(cte_cols), 1)
            self.assertFalse(cte_cols[0].allowed)
            cte_shadow = scan_sql_text(conn, "WITH s AS (SELECT * FROM m) SELECT COUNT(s.x) FROM s", rules="rule02")
            self.assertEqual(len(cte_shadow), 1)
            self.assertTrue(cte_shadow[0].allowed)
        finally:
            conn.close()

    def test_rule12_avg_sound_nullable_outer_join_and_expressions(self) -> None:
        conn = multi_rule_schema_conn()
        try:
            sound = scan_sql_text(conn, "SELECT AVG(m.x) FROM m")
            self.assertEqual(len(sound), 1)
            self.assertTrue(sound[0].allowed)
            self.assertEqual(sound[0].rule, "rule12")
            self.assertEqual(sound[0].lean_theorem, "rule12_sound_not_null")
            self.assertEqual(sound[0].display_expression(), "AVG(m.x)")

            preserved = scan_sql_text(conn, "SELECT AVG(s.id) FROM s LEFT JOIN m ON s.id = m.id")
            self.assertEqual(len(preserved), 1)
            self.assertTrue(preserved[0].allowed)
            self.assertEqual(preserved[0].lean_theorem, "rule12_sound_not_null")

            nullable = scan_sql_text(conn, "SELECT AVG(m.note) FROM m")
            self.assertEqual(len(nullable), 1)
            self.assertFalse(nullable[0].allowed)
            self.assertEqual(nullable[0].rule, "rule12")
            self.assertEqual(nullable[0].lean_theorem, "rule12_unsound_nullable")
            self.assertIn("nullable", nullable[0].reason.lower())

            outer_ext = scan_sql_text(conn, "SELECT AVG(m.x) FROM s LEFT JOIN m ON s.id = m.id")
            self.assertEqual(len(outer_ext), 1)
            self.assertFalse(outer_ext[0].allowed)
            self.assertEqual(outer_ext[0].lean_theorem, "rule12_unsound_nullable")
            self.assertIn("outer join", outer_ext[0].reason.lower())

            expr_blocked = scan_sql_text(conn, "SELECT AVG(m.x + 1), AVG(NULL), AVG(missing_col) FROM m")
            self.assertEqual(len(expr_blocked), 3)
            self.assertTrue(all(not item.allowed for item in expr_blocked))
            self.assertTrue(all(item.rule == "rule12" for item in expr_blocked))
            self.assertTrue(all(item.lean_theorem == "rule12_unsound_nullable" for item in expr_blocked))

            ignored = scan_sql_text(conn, "SELECT AVG(DISTINCT m.note), AVG(1) FROM m")
            self.assertEqual(ignored, [])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
