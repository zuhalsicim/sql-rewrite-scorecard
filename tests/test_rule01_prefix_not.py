# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Equivalent prefix spellings of Rule 1, plus SQL precedence controls."""

from __future__ import annotations

import unittest
from dataclasses import replace

from schema_gate import allow_not_in_to_not_exists, scan_sql_text

from tests._helpers import fetch_rows, load_db


class TestRule1PrefixNot(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = load_db([
            'CREATE TABLE l (x INT NOT NULL);',
            'INSERT INTO l VALUES (1), (2), (3);',
            'CREATE TABLE r (y INT, z INT NOT NULL);',
            'INSERT INTO r VALUES (2, 2), (NULL, 2);',
            'CREATE TABLE m (x INT NOT NULL);',
            'INSERT INTO m VALUES (1);',
            'CREATE TABLE nullable_l (x INT);',
            'CREATE TABLE binary_l (x TEXT COLLATE BINARY NOT NULL);',
            'CREATE TABLE nocase_r (y TEXT COLLATE NOCASE NOT NULL);',
        ])
        self.addCleanup(self.conn.close)

    def assert_same_finding(self, reference: str, alternative: str) -> None:
        expected = scan_sql_text(self.conn, reference, rules='rule01')
        self.assertTrue(expected)
        actual = scan_sql_text(self.conn, alternative, rules='rule01')
        self.assertEqual([replace(f, query=expected[0].query) for f in actual], expected)

    def test_equivalent_forms_keep_the_same_verdict_and_rows(self) -> None:
        for col, allowed in [('y', False), ('z', True)]:
            rhs = f'(SELECT {col} FROM r)'
            reference = f'SELECT x FROM l WHERE x NOT IN {rhs} ORDER BY x'
            self.assertEqual(scan_sql_text(self.conn, reference, rules='rule01')[0].allowed, allowed)
            self.assertEqual(fetch_rows(self.conn, reference), [(1,), (3,)] if allowed else [])
            for pred in (f'NOT x IN {rhs}', f'NOT (x IN {rhs})', f'NOT ((x IN {rhs}))',
                         f'NOT /* comment */ (l.x) IN {rhs}', f'not ("l"."x" in {rhs})'):
                with self.subTest(pred=pred):
                    query = f'SELECT x FROM l WHERE {pred} ORDER BY x'
                    self.assert_same_finding(reference, query)
                    self.assertEqual(fetch_rows(self.conn, query), fetch_rows(self.conn, reference))
                    decision = allow_not_in_to_not_exists(self.conn, 'l', 'x', 'r', col, query=query)
                    self.assertEqual(decision.allowed, allowed)

    def test_join_and_total_row_contexts_match_infix(self) -> None:
        cases = (
            ('SELECT m.x FROM l LEFT JOIN m ON l.x=m.x WHERE {}', 'm.x', 'SELECT z FROM r'),
            ('SELECT l.x FROM l WHERE {}', 'l.x', 'SELECT m.x FROM l LEFT JOIN m ON l.x=m.x'),
            ('SELECT l.x FROM l JOIN m ON {}', 'l.x', 'SELECT z FROM r'),
            ('SELECT x FROM l WHERE {}', 'x', 'SELECT z FROM r GROUP BY ROLLUP (z)'),
            ('WITH q AS (SELECT x FROM l WHERE {}) SELECT x FROM q', 'x', 'SELECT y FROM r'),
            ('SELECT 1 FROM l LEFT JOIN m ON l.x=m.x WHERE l.x NOT IN (SELECT z FROM r) '
             'AND EXISTS (SELECT 1 FROM r WHERE {})', 'm.x', 'SELECT z FROM r'),
        )
        for template, lhs, subquery in cases:
            ref = template.format(f'{lhs} NOT IN ({subquery})')
            for pred in (f'NOT {lhs} IN ({subquery})', f'NOT ({lhs} IN ({subquery}))'):
                with self.subTest(query=template.format(pred)):
                    self.assert_same_finding(ref, template.format(pred))

    def test_outer_nullability_and_collation_are_unchanged(self) -> None:
        for table, rhs in (('nullable_l', 'SELECT z FROM r'), ('binary_l', 'SELECT y FROM nocase_r')):
            reference = f'SELECT x FROM {table} WHERE x NOT IN ({rhs})'
            self.assertFalse(scan_sql_text(self.conn, reference, rules='rule01')[0].allowed)
            for pred in (f'NOT x IN ({rhs})', f'NOT (x IN ({rhs}))'):
                with self.subTest(pred=pred):
                    self.assert_same_finding(reference, f'SELECT x FROM {table} WHERE {pred}')

    def test_malformed_prefix_reports_parse_error_instead_of_raising(self) -> None:
        for pred in ('NOT x IN (SELECT y FROM r', 'NOT (x IN (SELECT y FROM r)'):
            with self.subTest(pred=pred):
                findings = scan_sql_text(self.conn, f'SELECT x FROM l WHERE {pred}', rules='rule01')
                self.assertEqual(len(findings), 1)
                self.assertFalse(findings[0].allowed)
                self.assertIn('could not parse query', findings[0].reason)

    def test_non_equivalent_shapes_do_not_create_rule1_sites(self) -> None:
        for pred in (
            'x IN (SELECT y FROM r)',
            'NOT (x IN (SELECT y FROM r) AND x=2)',
            'NOT x IN (SELECT y FROM r) IS NULL',
            'NOT (x IN (SELECT y FROM r)) IS NULL',
            '(NOT x) IN (SELECT y FROM r)',
            'NOT EXISTS (SELECT 1 FROM r WHERE y IN (SELECT x FROM m))',
            "'NOT x IN (SELECT y FROM r)' = 'text'",
            'NOT x IN (1, 2)',
            'x <> ALL (SELECT y FROM r)',
        ):
            with self.subTest(pred=pred):
                self.assertEqual(scan_sql_text(self.conn, f'SELECT x FROM l WHERE {pred}', rules='rule01'), [])

    def test_select_projection_with_implicit_or_explicit_alias(self) -> None:
        for col in ('y', 'z'):
            rhs = f'(SELECT {col} FROM r)'
            for alias in ('flag', 'AS flag', '"flag"', 'flag, x', '"ISNULL"', '"NOTNULL"'):
                ref = f'SELECT x NOT IN {rhs} {alias} FROM l ORDER BY x'
                for pred in (f'NOT x IN {rhs}', f'NOT (x IN {rhs})'):
                    with self.subTest(pred=pred, alias=alias):
                        query = f'SELECT {pred} {alias} FROM l ORDER BY x'
                        self.assert_same_finding(ref, query)
                        self.assertEqual(fetch_rows(self.conn, ref), fetch_rows(self.conn, query))

    def test_select_postfix_null_tests_are_not_implicit_aliases(self) -> None:
        for predicate in ('NOT x IN (SELECT y FROM r)', 'NOT (x IN (SELECT y FROM r))'):
            for operator, expanded in (('ISNULL', 'IS NULL'), ('NOTNULL', 'IS NOT NULL')):
                query = f'SELECT {predicate} {operator} FROM l ORDER BY x'
                reference = f'SELECT {predicate} {expanded} FROM l ORDER BY x'
                with self.subTest(query=query):
                    self.assertEqual(fetch_rows(self.conn, query), fetch_rows(self.conn, reference))
                    self.assertEqual(scan_sql_text(self.conn, query, rules='rule01'), [])

    def test_multiple_sites_and_boolean_boundaries(self) -> None:
        reference = 'SELECT x FROM l WHERE x NOT IN (SELECT y FROM r) OR x NOT IN (SELECT z FROM r)'
        self.assert_same_finding(reference, 'SELECT x FROM l WHERE NOT x IN (SELECT y FROM r) '
                                 'OR NOT (x IN (SELECT z FROM r))')


class TestRule1NotInAndIsNotNullGuard(unittest.TestCase):
    """NOT (x IN (...) AND x IS NOT NULL): Django's exclude(x__in=...) on a nullable column."""

    def setUp(self) -> None:
        self.conn = load_db([
            'CREATE TABLE l (x INT NOT NULL);',
            'INSERT INTO l VALUES (1), (2), (3);',
            'CREATE TABLE nullable_l (x INT);',
            'INSERT INTO nullable_l VALUES (1), (2), (3), (NULL);',
            'CREATE TABLE r (y INT, z INT NOT NULL);',
            'INSERT INTO r VALUES (2, 2), (NULL, 2);',
        ])
        self.addCleanup(self.conn.close)

    def test_guarded_form_blocks_when_inner_column_can_be_null(self) -> None:
        query = 'SELECT x FROM l WHERE NOT (x IN (SELECT y FROM r) AND x IS NOT NULL)'
        findings = scan_sql_text(self.conn, query, rules='rule01')
        self.assertEqual(len(findings), 1)
        self.assertFalse(findings[0].allowed)
        decision = allow_not_in_to_not_exists(self.conn, 'l', 'x', 'r', 'y', query=query, outer_guarded=True)
        self.assertFalse(decision.allowed)

    def test_guarded_form_is_allowed_when_inner_column_is_not_null(self) -> None:
        for table in ('l', 'nullable_l'):
            with self.subTest(table=table):
                query = f'SELECT x FROM {table} WHERE NOT (x IN (SELECT z FROM r) AND x IS NOT NULL) ORDER BY x'
                findings = scan_sql_text(self.conn, query, rules='rule01')
                self.assertEqual(len(findings), 1)
                self.assertTrue(findings[0].allowed, findings[0].reason)
                decision = allow_not_in_to_not_exists(
                    self.conn, table, 'x', 'r', 'z', query=query, outer_guarded=True
                )
                self.assertTrue(decision.allowed, decision.reason)
                alternative = f'SELECT x FROM {table} WHERE NOT EXISTS (SELECT 1 FROM r WHERE z = x) ORDER BY x'
                self.assertEqual(fetch_rows(self.conn, query), fetch_rows(self.conn, alternative))

    def test_other_conditions_after_and_stay_unchecked(self) -> None:
        for pred in (
            'NOT (x IN (SELECT y FROM r) AND x = 2)',
            'NOT (x IN (SELECT y FROM r) AND x IS NOT NULL AND x > 0)',
            'NOT (x IN (SELECT y FROM r) AND y IS NOT NULL)',
            'NOT (x IN (SELECT y FROM r) OR x IS NOT NULL)',
        ):
            with self.subTest(pred=pred):
                self.assertEqual(
                    scan_sql_text(self.conn, f'SELECT x FROM l WHERE {pred}', rules='rule01'), []
                )
