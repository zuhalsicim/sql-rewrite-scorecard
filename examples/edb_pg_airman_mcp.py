# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Example pre-execution / semantic-alias NULL-safety gate for EDB pg-airman-mcp.

Shows how a zero-dependency sql-rewrite-scorecard check can run alongside
EnterpriseDB/pg-airman-mcp's SafeSqlDriver (pglast read-only enforcement) to catch
silent NULL three-valued logic bugs in agent-generated SQL or aidb semantic aliases
before they return wrong rows or get saved as reusable business SQL.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from sql_rewrite_scorecard import ScanReport, load_schema_connection, scan_sql_text  # noqa: E402

# Representative PostgreSQL schema (e.g. pg_dump --schema-only exported for pg-airman-mcp / aidb SemKB)
POSTGRES_SCHEMA_DDL = """
CREATE TABLE public.accounts (
    account_id INTEGER PRIMARY KEY,
    tenant_id UUID NOT NULL,
    email TEXT NOT NULL
);

CREATE TABLE public.transactions (
    tx_id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES public.accounts(account_id),
    merchant_category TEXT,
    risk_score DOUBLE PRECISION
);

CREATE TABLE public.sanctioned_accounts (
    account_id INTEGER
);
"""

# Representative SQL candidates passed to pg-airman-mcp execute_sql or create_semantic_alias:
# all five are valid read-only SELECT queries that pass pglast AST validation cleanly.
AIRMAN_CANDIDATE_QUERIES = [
    (
        "execute_sql: nullable NOT IN subquery",
        "SELECT a.account_id FROM accounts AS a "
        "WHERE a.account_id NOT IN (SELECT account_id FROM sanctioned_accounts);",
    ),
    (
        "create_semantic_alias: nullable COUNT(col) vs COUNT(*)",
        "SELECT COUNT(t.merchant_category) FROM transactions AS t;",
    ),
    (
        "create_semantic_alias: FETCH FIRST 1 ROW ONLY on nullable risk_score",
        "SELECT t.risk_score FROM transactions AS t ORDER BY t.risk_score ASC FETCH FIRST 1 ROW ONLY;",
    ),
    (
        "execute_sql: NULL equality comparison (= NULL)",
        "SELECT t.tx_id FROM transactions AS t WHERE t.merchant_category = NULL;",
    ),
    (
        "create_semantic_alias: sound FETCH FIRST 1 ROW ONLY with NULLS LAST",
        "SELECT t.risk_score FROM transactions AS t "
        "ORDER BY t.risk_score ASC NULLS LAST FETCH FIRST 1 ROW ONLY;",
    ),
]


def check_airman_query(schema_path: Path, sql_text: str, source: str) -> ScanReport:
    """Validate an agent-generated or semantic-alias PostgreSQL query against schema DDL."""
    conn = load_schema_connection(schema_path, dialect="postgres")
    try:
        findings = scan_sql_text(conn, sql_text, source=source)
    finally:
        conn.close()
    return ScanReport(tuple(findings))


def run_demo() -> int:
    with tempfile.TemporaryDirectory() as tmp_dir:
        schema_file = Path(tmp_dir) / "edb_schema.sql"
        schema_file.write_text(POSTGRES_SCHEMA_DDL.strip() + "\n", encoding="utf-8")

        blocked_total = 0
        allowed_total = 0
        for label, sql in AIRMAN_CANDIDATE_QUERIES:
            report = check_airman_query(schema_file, sql, source=label)
            blocked_total += report.blocked_count
            allowed_total += report.checked_count - report.blocked_count
            print(f"[{label}] {report.summary}")
            for finding in report.findings:
                verdict = "ALLOW" if finding.allowed else "BLOCK"
                print(f"  {verdict} {finding.rule} ({finding.lean_theorem}): {finding.reason}")

    assert blocked_total == 4, f"Expected 4 blocked findings, got {blocked_total}"
    assert allowed_total == 1, f"Expected 1 allowed finding, got {allowed_total}"
    return 0


if __name__ == "__main__":
    raise SystemExit(run_demo())
