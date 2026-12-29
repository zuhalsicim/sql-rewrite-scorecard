# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

import sqlite3
import unittest
from collections import Counter
from contextlib import closing

from sql_rewrite_scorecard.gate import scan_sql_text


class TestRule15PredicateClauses(unittest.TestCase):
    def test_rule15_having_and_case_when(self) -> None:
        for nullable in (True, False):
            constraint = "" if nullable else " NOT NULL"

            with closing(sqlite3.connect(":memory:")) as conn:
                conn.execute(
                    f"CREATE TABLE t (a INT{constraint}, b INT{constraint})"
                )

                for operator in ("IS NOT", "IS"):
                    queries = {
                        "HAVING": (
                            f"SELECT a, b FROM t GROUP BY a, b "
                            f"HAVING a {operator} b"
                        ),
                        "CASE WHEN": (
                            f"SELECT CASE WHEN a {operator} b "
                            f"THEN 1 ELSE 0 END FROM t"
                        ),
                    }

                    for clause, query in queries.items():
                        with self.subTest(
                            nullable=nullable,
                            operator=operator,
                            clause=clause,
                        ):
                            findings = scan_sql_text(
                                conn, query, rules="rule15"
                            )

                            self.assertEqual(len(findings), 1)
                            self.assertEqual(findings[0].rule, "rule15")
                            self.assertEqual(
                                findings[0].allowed, not nullable
                            )

    def test_sqlite_oracle_predicate_equivalence(self) -> None:
        for nullable in (True, False):
            constraint = "" if nullable else " NOT NULL"
            rows = (
                [(1, 1), (1, None), (None, None)]
                if nullable
                else [(1, 1), (1, 2)]
            )

            with closing(sqlite3.connect(":memory:")) as conn:
                conn.execute(
                    f"CREATE TABLE t (a INT{constraint}, b INT{constraint})"
                )
                conn.executemany("INSERT INTO t VALUES (?, ?)", rows)

                for original, rewritten in (("IS NOT", "<>"), ("IS", "=")):
                    for template in (
                        "SELECT a, b FROM t GROUP BY a, b HAVING a {} b",
                        "SELECT CASE WHEN a {} b THEN 1 ELSE 0 END FROM t",
                    ):
                        with self.subTest(
                            nullable=nullable,
                            operator=original,
                            query=template,
                        ):
                            original_rows = Counter(
                                conn.execute(template.format(original))
                            )
                            rewritten_rows = Counter(
                                conn.execute(template.format(rewritten))
                            )

                            if nullable:
                                self.assertNotEqual(
                                    original_rows, rewritten_rows
                                )
                            else:
                                self.assertEqual(
                                    original_rows, rewritten_rows
                                )


    def test_rule15_skips_boolean_truth_tests(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE r (id INT NOT NULL, x INT, flag INT)")
            for keyword in ("TRUE", "FALSE", "UNKNOWN"):
                for operator in ("IS", "IS NOT"):
                    for query in (
                        f"SELECT id FROM r WHERE flag {operator} {keyword}",
                        f"SELECT id FROM r WHERE (x > 0) {operator} {keyword}",
                    ):
                        with self.subTest(query=query):
                            findings = scan_sql_text(
                                conn, query, rules="rule15"
                            )
                            self.assertEqual(findings, [])

    def test_rule15_keeps_quoted_truth_keyword_columns(self) -> None:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute('CREATE TABLE r (id INT NOT NULL, flag INT, "true" INT)')
            findings = scan_sql_text(
                conn,
                'SELECT id FROM r WHERE flag IS "true"',
                rules="rule15",
            )
            self.assertEqual(len(findings), 1)
            self.assertEqual(findings[0].rule, "rule15")
            self.assertFalse(findings[0].allowed)


if __name__ == "__main__":
    unittest.main()
