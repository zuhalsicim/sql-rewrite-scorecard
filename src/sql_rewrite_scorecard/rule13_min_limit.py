# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 13: MIN(x) vs ORDER BY x ASC LIMIT 1 equivalence when x can be NULL."""

from __future__ import annotations

import sqlite3

from sql_rewrite_scorecard.ast_visitors import parse_bare_column_ref
from sql_rewrite_scorecard.models import JoinNode, QueryFinding, Token
from sql_rewrite_scorecard.nullability import (
    binding_scope,
    inspect_column_nullability,
    is_nonnull_literal,
    is_shadowed_bool_column,
    resolve_column_ref,
)
from sql_rewrite_scorecard.subquery_sites import is_ref_filtered_not_null, not_null_filtered_refs
from sql_rewrite_scorecard.tokens import (
    extract_clause_slices,
    format_tokens,
    is_null_literal,
    is_punct,
    is_word,
    split_top_level_commas,
    unwrap_parens,
)


def _has_limit_one(branch_tokens: list[Token]) -> bool:
    """Return True when the query branch has a top-level LIMIT 1 (with no positive OFFSET)."""
    limit_clauses = extract_clause_slices(branch_tokens, frozenset({"LIMIT"}))
    if len(limit_clauses) != 1:
        return False
    limit_tokens = limit_clauses[0]
    is_limit_one = limit_tokens == [("NUM", "1")] or (
        len(limit_tokens) == 3
        and limit_tokens[0] == ("NUM", "0")
        and is_punct(limit_tokens, 1, ",")
        and limit_tokens[2] == ("NUM", "1")
    )
    if not is_limit_one:
        return False
    offset_clauses = extract_clause_slices(branch_tokens, frozenset({"OFFSET"}))
    if offset_clauses:
        return offset_clauses == [[("NUM", "0")]]
    return True


def _parse_first_order_item(branch_tokens: list[Token]) -> tuple[list[Token], bool, bool] | None:
    """Return (expr_tokens, is_asc, has_nulls_last) for the leading ORDER BY item, or None."""
    order_clauses = extract_clause_slices(branch_tokens, frozenset({"ORDER"}))
    if len(order_clauses) != 1:
        return None
    order_tokens = order_clauses[0]
    if not is_word(order_tokens, 0, "BY"):
        return None
    items = split_top_level_commas(order_tokens[1:])
    if not items:
        return None
    item = list(items[0])
    has_nulls_last = False
    if len(item) >= 2 and is_word(item, len(item) - 2, "NULLS"):
        if is_word(item, len(item) - 1, "LAST"):
            has_nulls_last = True
            item = item[:-2]
        elif is_word(item, len(item) - 1, "FIRST"):
            item = item[:-2]
    is_asc = True
    if item and is_word(item, len(item) - 1, "DESC"):
        is_asc = False
        item = item[:-1]
    elif item and is_word(item, len(item) - 1, "ASC"):
        item = item[:-1]
    return unwrap_parens(item), is_asc, has_nulls_last


def check_rule13_min_limit(
    conn: sqlite3.Connection,
    branch_tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    """Check Rule 13: ORDER BY x ASC LIMIT 1 equivalence to MIN(x) when x can be NULL."""
    if not _has_limit_one(branch_tokens):
        return []
    parsed = _parse_first_order_item(branch_tokens)
    if parsed is None:
        return []
    expr_tokens, is_asc, has_nulls_last = parsed
    if not is_asc or not expr_tokens or is_nonnull_literal(expr_tokens, node, tables, columns):
        return []

    if is_null_literal(expr_tokens):
        return [
            QueryFinding(
                source=source,
                statement_index=stmt_index,
                line=line,
                outer_column="NULL",
                inner_column="",
                allowed=False,
                reason="Blocked: ORDER BY NULL ASC LIMIT 1 sorts literal NULL instead of a verified NOT NULL column.",
                query=stmt_sql,
                rule="rule13",
                lean_theorem="rule13_unsound_nullable",
            )
        ]

    col_ref = is_shadowed_bool_column(expr_tokens, node, tables, columns) or parse_bare_column_ref(expr_tokens)
    if col_ref is None:
        expr_label = format_tokens(expr_tokens)
        return [
            QueryFinding(
                source=source,
                statement_index=stmt_index,
                line=line,
                outer_column=expr_label,
                inner_column="",
                allowed=has_nulls_last,
                reason=(
                    f"Allowed: ORDER BY {expr_label} ASC NULLS LAST places NULL values last."
                    if has_nulls_last
                    else (
                        f"Blocked: ORDER BY {expr_label} ASC LIMIT 1 sorts an expression whose "
                        "non-nullability cannot be verified against the schema without NULLS LAST."
                    )
                ),
                query=stmt_sql,
                rule="rule13",
                lean_theorem="rule13_sound_not_null" if has_nulls_last else "rule13_unsound_nullable",
            )
        ]

    info = inspect_column_nullability(conn, col_ref, node, tables, columns)
    scopes = [node]
    while scopes[-1].enclosing is not None:
        scopes.append(scopes[-1].enclosing)
    bound_scope = binding_scope(col_ref, tuple(scopes))
    resolved_col = resolve_column_ref(col_ref, bound_scope, tables, columns)
    filtered_refs = not_null_filtered_refs(branch_tokens)
    filtered_not_null = not isinstance(resolved_col, str) and is_ref_filtered_not_null(
        filtered_refs, resolved_col[1], resolved_col[0], resolved_col[2], len(bound_scope.sources)
    )

    if info.error is not None:
        allowed, theorem, reason = False, "rule13_unsound_nullable", info.error
    elif has_nulls_last:
        allowed, theorem = True, "rule13_sound_not_null"
        reason = f"Allowed: ORDER BY {info.label} ASC NULLS LAST places NULL values last, matching MIN({info.label})."
    elif filtered_not_null:
        allowed, theorem = True, "rule13_sound_not_null"
        reason = (
            f"Allowed: {info.label} is filtered IS NOT NULL in WHERE; "
            f"ORDER BY {info.label} ASC LIMIT 1 matches MIN({info.label})."
        )
    elif not info.is_not_null:
        allowed, theorem = False, "rule13_unsound_nullable"
        reason = (
            f"Blocked: {info.label} is nullable; ORDER BY {info.label} ASC LIMIT 1 returns NULL first "
            f"when {info.label} contains NULL without IS NOT NULL or NULLS LAST."
        )
    elif info.is_null_extended:
        allowed, theorem = False, "rule13_unsound_nullable"
        reason = (
            f"Blocked: {info.label} can be null-extended by an outer join; "
            f"ORDER BY {info.label} ASC LIMIT 1 returns NULL first without IS NOT NULL or NULLS LAST."
        )
    else:
        allowed, theorem = True, "rule13_sound_not_null"
        reason = (
            f"Allowed: {info.label} is NOT NULL and not null-extended; "
            f"ORDER BY {info.label} ASC LIMIT 1 matches MIN({info.label})."
        )

    return [
        QueryFinding(
            source=source,
            statement_index=stmt_index,
            line=line,
            outer_column=info.label,
            inner_column="",
            allowed=allowed,
            reason=reason,
            query=stmt_sql,
            rule="rule13",
            lean_theorem=theorem,
        )
    ]


__all__ = ["check_rule13_min_limit"]
