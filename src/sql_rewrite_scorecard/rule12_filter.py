# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 12: decide what an IS NOT NULL filter means for an AVG rewrite."""

from __future__ import annotations

import sqlite3

from sql_rewrite_scorecard.models import JoinNode, Token
from sql_rewrite_scorecard.nullability import ColumnNullability, resolve_column_ref
from sql_rewrite_scorecard.subquery_sites import has_total_row, is_ref_filtered_not_null, not_null_filtered_refs
from sql_rewrite_scorecard.tokens import is_punct, is_word


def _is_real_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """Whether SQLite stores the column as REAL, so SUM(col) / COUNT(*) keeps decimals."""
    for name, declared in conn.execute("SELECT name, type FROM pragma_table_info(?)", (table,)):
        if name.lower() == column.lower():
            kind = declared.upper()
            if any(word in kind for word in ("INT", "CHAR", "CLOB", "TEXT", "BLOB")):
                return False
            return any(word in kind for word in ("REAL", "FLOA", "DOUB"))
    return False


def check_avg_filter(
    conn: sqlite3.Connection,
    branch_tokens: list[Token],
    col_ref: tuple[str | None, str],
    scope: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    info: ColumnNullability,
) -> tuple[bool, str, str] | None:
    """Return (allowed, theorem, reason) when the WHERE filter decides the rewrite, else None."""
    # A column that can never be NULL is left to the schema-based checks.
    if info.is_not_null and not info.is_null_extended:
        return None
    resolved = resolve_column_ref(col_ref, scope, tables, columns)
    if isinstance(resolved, str):
        return None
    table, column, alias = resolved
    # Filter matching ignores the database name, so main.a.x and temp.a.x look alike.
    if any(is_punct(branch_tokens, i, ".") and is_punct(branch_tokens, i + 2, ".") for i in range(len(branch_tokens))):
        return None
    refs = not_null_filtered_refs(branch_tokens)
    if not is_ref_filtered_not_null(refs, column, table, alias, len(scope.sources)):
        return None
    # A total row can put a NULL back after the WHERE filter has run.
    if has_total_row(branch_tokens) and any(is_word(branch_tokens, i, "OVER") for i in range(len(branch_tokens))):
        return None
    if not _is_real_column(conn, table, column):
        reason = f"Blocked: {info.label} is not REAL; SUM({info.label}) / COUNT(*) can truncate."
        return False, "rule12_unsound_nullable", reason
    reason = (
        f"Allowed: {info.label} is filtered by IS NOT NULL in the WHERE clause; "
        f"AVG({info.label}) equals SUM({info.label}) / COUNT(*)."
    )
    return True, "rule12_sound_not_null", reason