# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for enclosing scope in subquery rules and per-statement parse isolation."""

from __future__ import annotations

import sqlite3
import unittest

from schema_gate import scan_sql_text


def _issue_114_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE users (id INTEGER NOT NULL, org_id INTEGER);
        CREATE TABLE orders (id INTEGER NOT NULL, user_id INTEGER NOT NULL, amount INTEGER);
        """
    )
    return conn


class TestSubqueryScopeAndParseErrors(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = _issue_114_conn()

    def tearDown(self) -> None:
        self.conn.close()

    def test_grouped_avg_inside_window_can_truncate(self) -> None:
        self.conn.execute("INSERT INTO orders(id, user_id) VALUES (1, 1), (2, 1), (3, 2)")
        sql = "SELECT AVG(COALESCE(AVG(id),0)) OVER () FROM orders GROUP BY user_id"
        rewritten = sql.replace("AVG(id)", "SUM(id) / COUNT(*)")
        self.assertEqual(self.conn.execute(sql).fetchall(), [(2.25,), (2.25,)])
        self.assertEqual(self.conn.execute(rewritten).fetchall(), [(2.0,), (2.0,)])
        findings = scan_sql_text(self.conn, sql, rules="rule12")
        self.assertEqual([f.allowed for f in findings if f.outer_column == "orders.id"], [False])

    def test_window_aggregate_visits_inner_count_and_avg(self) -> None:
        self.conn.execute("INSERT INTO orders VALUES (1, 1, NULL), (2, 1, 6), (3, 2, 10)")
        cases = (
            ("rule12", "AVG(COALESCE({}, 0))", "AVG(amount)", "SUM(amount) / COUNT(*)", 8, 6.5),
            ("rule02", "COUNT(NULLIF({}, 1))", "COUNT(amount)", "COUNT(*)", 0, 1),
        )
        for rule, window, aggregate, replacement, before, after in cases:
            with self.subTest(rule=rule):
                template = f"SELECT {window} OVER () FROM orders GROUP BY user_id"
                sql = template.format(aggregate)
                rewritten = template.format(replacement)
                self.assertEqual(self.conn.execute(sql).fetchall(), [(before,), (before,)])
                self.assertEqual(self.conn.execute(rewritten).fetchall(), [(after,), (after,)])
                findings = scan_sql_text(self.conn, sql, rules=rule)
                inner = [f.allowed for f in findings if f.outer_column == "orders.amount"]
                self.assertEqual(inner, [False])

    def test_window_scan_leaves_scalar_subquery_to_its_own_scope(self) -> None:
        for fn, rule in (("COUNT", "rule02"), ("AVG", "rule12")):
            with self.subTest(fn=fn):
                sql = f"SELECT {fn}((SELECT {fn}(amount) FROM orders)) OVER () FROM users"
                self.conn.execute(sql)
                findings = scan_sql_text(self.conn, sql, rules=rule)
                self.assertEqual(len(findings), 2)
                self.assertEqual(sum(f.outer_column == "orders.amount" for f in findings), 1)

    def test_rule02_correlated_outer_column_stays_blocked_with_local_positive_control(self) -> None:
        self.conn.execute("INSERT INTO users (id, org_id) VALUES (1, 10), (2, 20)")
        self.conn.execute("INSERT INTO orders (id, user_id, amount) VALUES (10, 1, 5)")

        outer_count = self.conn.execute("SELECT (SELECT COUNT(u.id) FROM orders o) FROM users u").fetchall()
        star_count = self.conn.execute("SELECT (SELECT COUNT(*) FROM orders o) FROM users u").fetchall()
        local_count = self.conn.execute("SELECT (SELECT COUNT(o.id) FROM orders o) FROM users u").fetchall()
        self.assertEqual(outer_count, [(2,)])
        self.assertEqual(star_count, [(1,), (1,)])
        self.assertEqual(local_count, [(1,), (1,)])

        blocked = scan_sql_text(
            self.conn,
            "SELECT (SELECT COUNT(u.id) FROM orders o) FROM users u",
            rules="rule02",
        )
        self.assertEqual(len(blocked), 1)
        self.assertFalse(blocked[0].allowed)
        self.assertEqual(blocked[0].rule, "rule02")
        self.assertEqual(blocked[0].lean_theorem, "rule02_unsound_nullable")
        self.assertIn("enclosing query", blocked[0].reason)

        allowed = scan_sql_text(
            self.conn,
            "SELECT (SELECT COUNT(o.id) FROM orders o) FROM users u",
            rules="rule02",
        )
        self.assertEqual(len(allowed), 1)
        self.assertTrue(allowed[0].allowed)
        self.assertEqual(allowed[0].rule, "rule02")
        self.assertEqual(allowed[0].lean_theorem, "rule02_sound_not_null")

    def test_nonnull_fallback_does_not_make_an_outer_aggregate_local(self) -> None:
        self.conn.execute("INSERT INTO users VALUES (1, NULL), (2, 4)")
        self.conn.execute("INSERT INTO orders VALUES (10, 1, NULL)")
        query = "SELECT (SELECT {} FROM orders o) FROM users u"
        for rule, aggregate, rewrite, original, rewritten in (
            ("rule02", "COUNT(IFNULL(u.id, 0))", "COUNT(*)", [(2,)], [(1,), (1,)]),
            ("rule12", "AVG(COALESCE(org_id, 0))", "1.0 * SUM(COALESCE(org_id, 0)) / COUNT(*)", [(2.0,)], [(4.0,)]),
        ):
            with self.subTest(rule=rule):
                sql = query.format(aggregate)
                self.assertEqual(self.conn.execute(sql).fetchall(), original)
                self.assertEqual(self.conn.execute(query.format(rewrite)).fetchall(), rewritten)
                self.assertEqual([f.allowed for f in scan_sql_text(self.conn, sql, rules=rule)], [False])

        for local in (
            "COUNT(IFNULL(o.amount, 0))",
            "AVG(COALESCE(amount, 0))",
            "AVG(COALESCE(u.id, o.id, 0))",
            "COUNT(COALESCE(NULL, 0))",
        ):
            with self.subTest(local=local):
                self.assertEqual(scan_sql_text(self.conn, query.format(local), rules="rule02,rule12"), [])

    def test_rule02_issue_114_nested_scalar_count_blocked(self) -> None:
        sql = (
            "SELECT u.id FROM users u WHERE EXISTS ("
            "SELECT 1 FROM orders o WHERE o.user_id = u.id AND (SELECT COUNT(u.org_id)) >= 0"
            ")"
        )
        findings = scan_sql_text(self.conn, sql, rules="rule02")
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)
        self.assertEqual(findings[0].rule, "rule02")

    def test_enclosing_scope_passed_to_rule05_rule07_rule09_rule12_rule13_rule14(self) -> None:
        cases = (
            (
                "rule05",
                "SELECT u.id FROM users u WHERE EXISTS "
                "(SELECT 1 FROM users v LEFT JOIN orders o ON o.user_id = v.id WHERE o.amount = 10)",
                False,
            ),
            (
                "rule07",
                "SELECT u.id FROM users u WHERE EXISTS "
                "(SELECT 1 FROM orders o WHERE o.id NOT IN (u.org_id, 1))",
                False,
            ),
            (
                "rule09",
                "SELECT u.id FROM users u WHERE EXISTS "
                "(SELECT 1 FROM orders o WHERE COALESCE(u.org_id, 0) + o.user_id > 0)",
                False,
            ),
            (
                "rule09",
                "SELECT u.id FROM users u WHERE EXISTS "
                "(SELECT 1 FROM orders o WHERE COALESCE(u.id, 0) + o.user_id > 0)",
                True,
            ),
            (
                "rule12",
                "SELECT u.id FROM users u WHERE EXISTS "
                "(SELECT 1 FROM orders o GROUP BY o.user_id HAVING AVG(u.org_id) > 0)",
                False,
            ),
            (
                "rule13",
                "SELECT u.id FROM users u WHERE "
                "(SELECT o.id FROM orders o WHERE o.user_id = u.id ORDER BY o.id ASC LIMIT 1) > 0",
                True,
            ),
            (
                "rule14",
                "SELECT u.id FROM users u WHERE EXISTS "
                "(SELECT 1 FROM orders o GROUP BY o.user_id HAVING SUM(u.org_id + o.user_id) > 0)",
                False,
            ),
            (
                "rule14",
                "SELECT u.id FROM users u WHERE EXISTS "
                "(SELECT 1 FROM orders o GROUP BY o.user_id HAVING SUM(o.id + o.user_id) > 0)",
                True,
            ),
        )
        for rule, sql, expected_allowed in cases:
            with self.subTest(rule=rule, expected_allowed=expected_allowed):
                findings = scan_sql_text(self.conn, sql, rules=rule)
                self.assertEqual(len(findings), 1)
                self.assertEqual(findings[0].rule, rule)
                self.assertEqual(findings[0].allowed, expected_allowed)

        # rule07 emits no finding when every list element (including correlated u.id) is NOT NULL
        self.assertEqual(
            scan_sql_text(
                self.conn,
                "SELECT u.id FROM users u WHERE EXISTS (SELECT 1 FROM orders o WHERE o.id NOT IN (u.id, 1))",
                rules="rule07",
            ),
            [],
        )

    def test_rule12_and_rule14_enclosing_aggregates_stay_blocked_with_local_controls(self) -> None:
        self.conn.execute("INSERT INTO users (id, org_id) VALUES (1, 10), (2, 20)")
        self.conn.execute("INSERT INTO orders (id, user_id, amount) VALUES (10, 1, 5)")

        self.assertEqual(self.conn.execute("SELECT (SELECT AVG(u.id) FROM orders o) FROM users u").fetchall(), [(1.5,)])
        self.assertEqual(
            self.conn.execute(
                "SELECT (SELECT CAST(SUM(u.id) AS REAL) / COUNT(*) FROM orders o) FROM users u"
            ).fetchall(),
            [(3.0,)],
        )
        self.assertEqual(
            self.conn.execute("SELECT (SELECT SUM(o.id + u.id) FROM orders o) FROM users u").fetchall(),
            [(11,), (12,)],
        )
        self.assertEqual(
            self.conn.execute("SELECT (SELECT SUM(o.id) + SUM(u.id) FROM orders o) FROM users u").fetchall(),
            [(13,)],
        )

        r12_blocked = scan_sql_text(self.conn, "SELECT (SELECT AVG(u.id) FROM orders o) FROM users u", rules="rule12")
        self.assertEqual(len(r12_blocked), 1)
        self.assertFalse(r12_blocked[0].allowed)
        self.assertEqual(r12_blocked[0].lean_theorem, "rule12_unsound_nullable")

        r12_allowed = scan_sql_text(self.conn, "SELECT (SELECT AVG(o.id) FROM orders o) FROM users u", rules="rule12")
        self.assertEqual(len(r12_allowed), 1)
        self.assertTrue(r12_allowed[0].allowed)
        self.assertEqual(r12_allowed[0].lean_theorem, "rule12_sound_not_null")

        r14_blocked = scan_sql_text(
            self.conn, "SELECT (SELECT SUM(o.id + u.id) FROM orders o) FROM users u", rules="rule14"
        )
        self.assertEqual(len(r14_blocked), 1)
        self.assertFalse(r14_blocked[0].allowed)

        r14_allowed = scan_sql_text(
            self.conn, "SELECT (SELECT SUM(o.id + o.id) FROM orders o) FROM users u", rules="rule14"
        )
        self.assertEqual(len(r14_allowed), 1)
        self.assertTrue(r14_allowed[0].allowed)

    def test_malformed_statement_does_not_abort_subsequent_statements(self) -> None:
        unclosed_quote = scan_sql_text(
            self.conn,
            "SELECT 'unclosed; SELECT u.org_id FROM users u WHERE u.org_id = u.org_id;",
            rules="rule10",
        )
        self.assertEqual(len(unclosed_quote), 1)
        self.assertEqual(unclosed_quote[0].statement_index, 2)
        self.assertFalse(unclosed_quote[0].allowed)
        self.assertEqual(unclosed_quote[0].rule, "rule10")

        unmatched_paren = scan_sql_text(
            self.conn,
            "SELECT (1; SELECT u.org_id FROM users u WHERE u.org_id = u.org_id;",
            rules="rule10",
        )
        self.assertEqual(len(unmatched_paren), 2)
        self.assertEqual(unmatched_paren[0].statement_index, 1)
        self.assertFalse(unmatched_paren[0].allowed)
        self.assertEqual(unmatched_paren[1].statement_index, 2)
        self.assertFalse(unmatched_paren[1].allowed)
        self.assertEqual(unmatched_paren[1].rule, "rule10")


if __name__ == "__main__":
    unittest.main()
