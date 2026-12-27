# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Unit tests for Rule 13: MIN(x) vs ORDER BY x ASC LIMIT 1 when x can be NULL."""

from __future__ import annotations

import unittest

from schema_gate import scan_sql_text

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


if __name__ == "__main__":
    unittest.main()
