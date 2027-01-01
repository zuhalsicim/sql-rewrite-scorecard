# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 13: MIN(x) vs ORDER BY x ASC LIMIT 1 / FETCH FIRST 1 ROW ONLY."""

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
from sql_rewrite_scorecard.sqlite_names import sqlite_name_key
from sql_rewrite_scorecard.subquery_sites import is_ref_filtered_not_null, not_null_filtered_refs
from sql_rewrite_scorecard.tokens import (
    CLAUSE_STOP_KEYWORDS,
    NON_ALIAS_KEYWORDS,
    extract_clause_slices,
    format_tokens,
    is_from_clause,
    is_null_literal,
    is_punct,
    is_word,
    split_top_level_commas,
    unwrap_parens,
)


def _has_limit_one(branch_tokens: list[Token]) -> bool:
    """Return True for LIMIT 1 or FETCH FIRST/NEXT 1 ROW(S) ONLY.

    WITH TIES and a positive OFFSET do not qualify.
    """
    limit_clauses = extract_clause_slices(branch_tokens, frozenset({"LIMIT"}))
    fetch_clauses = [
        clause
        for clause in extract_clause_slices(branch_tokens, frozenset({"FETCH"}))
        if clause and is_word(clause, 0, "FIRST", "NEXT")
    ]
    if len(limit_clauses) + len(fetch_clauses) != 1:
        return False
    limit_tokens = limit_clauses[0] if limit_clauses else []
    fetch_tokens = fetch_clauses[0] if fetch_clauses else []
    is_limit_one = limit_tokens == [("NUM", "1")] or (
        len(limit_tokens) == 3
        and limit_tokens[0] == ("NUM", "0")
        and is_punct(limit_tokens, 1, ",")
        and limit_tokens[2] == ("NUM", "1")
    ) or (
        len(fetch_tokens) == 4
        and is_word(fetch_tokens, 0, "FIRST", "NEXT")
        and fetch_tokens[1] == ("NUM", "1")
        and is_word(fetch_tokens, 2, "ROW", "ROWS")
        and is_word(fetch_tokens, 3, "ONLY")
    )
    if not is_limit_one:
        return False
    offset_clauses = extract_clause_slices(branch_tokens, frozenset({"OFFSET"}))
    if not offset_clauses:
        return True
    if len(offset_clauses) != 1:
        return False
    offset_tokens = offset_clauses[0]
    return offset_tokens == [("NUM", "0")] or (
        len(offset_tokens) == 2
        and offset_tokens[0] == ("NUM", "0")
        and is_word(offset_tokens, 1, "ROW", "ROWS")
    )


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

def _parse_sort_position(expr_tokens: list[Token]) -> int | None:
    """Return the 1-based sort position if expr_tokens is a plain or unary-plus integer, else None.

    SQLite (and the SQL standard) treat bare positive integers and +N in ORDER BY
    as column positions, not arithmetic constants.  +2 sorts by the second output
    column, not the literal value 2, so it must not be treated as a non-null literal
    before the column's nullability has been checked.

    Returns None for negative numbers, zero, non-integer literals, and real
    arithmetic expressions that just happen to start with '+'.
    """
    unwrapped = expr_tokens
    has_unary_plus = len(unwrapped) == 2 and unwrapped[0] == ("OTHER", "+") and unwrapped[1][0] == "NUM"
    is_plain_int = len(unwrapped) == 1 and unwrapped[0][0] == "NUM"
    if not (is_plain_int or has_unary_plus):
        return None
    num_token = unwrapped[1 if has_unary_plus else 0]
    val = num_token[1]
    if "." in val:
        return None
    n = int(val)
    return n if n >= 1 else None


def _select_item_at_position(branch_tokens: list[Token], pos: int) -> list[Token] | None:
    """Return the tokens for the pos-th SELECT output item (1-based), or None.

    Scans the SELECT list between SELECT [DISTINCT|ALL] and the first FROM/clause
    keyword at depth 0.
    """
    if not is_word(branch_tokens, 0, "SELECT"):
        return None
    start = 1
    if is_word(branch_tokens, start, "DISTINCT", "ALL"):
        start += 1
    end = start
    depth = 0
    while end < len(branch_tokens):
        if is_punct(branch_tokens, end, "("):
            depth += 1
        elif is_punct(branch_tokens, end, ")"):
            depth -= 1
        elif depth == 0 and (
            is_from_clause(branch_tokens, end)
            or is_word(branch_tokens, end, *CLAUSE_STOP_KEYWORDS)
            or is_punct(branch_tokens, end, ";")
        ):
            break
        end += 1
    items = split_top_level_commas(branch_tokens[start:end])
    if not items or pos < 1 or pos > len(items):
        return None
    item = list(items[pos - 1])
    # Strip a trailing alias (AS name or implicit name).
    kind_last = item[-1][0] if item else None
    if (
        len(item) >= 3
        and is_word(item, len(item) - 2, "AS")
        and kind_last in ("WORD", "IDENT", "STR")
    ):
        item = item[:-2]
    elif (
        len(item) >= 2
        and kind_last in ("WORD", "IDENT", "STR")
        and parse_bare_column_ref(item) is None
        and not is_punct(item, len(item) - 2, ".")
        and (kind_last != "WORD" or item[-1][1].upper() not in NON_ALIAS_KEYWORDS)
        and (
            item[-2][0] in ("WORD", "IDENT", "STR", "NUM")
            or item[-2] == ("PUNCT", ")")
        )
    ):
        item = item[:-1]
    return unwrap_parens(item) if item else None


def _resolve_order_alias(branch_tokens: list[Token], order_tokens: list[Token],) -> tuple[list[Token], bool]:
    """Resolve an unqualified ORDER BY alias, blocking uncertain bindings."""
    if len(order_tokens) != 1 or order_tokens[0][0] not in ("WORD", "IDENT"):
        return order_tokens, False

    if not is_word(branch_tokens, 0, "SELECT"):
        return order_tokens, False

    name = sqlite_name_key(order_tokens[0][1])
    start = 1

    if is_word(branch_tokens, start, "DISTINCT", "ALL"):
        start += 1

    end = start
    depth = 0

    while end < len(branch_tokens):
        if is_punct(branch_tokens, end, "("):
            depth += 1
        elif is_punct(branch_tokens, end, ")"):
            depth -= 1
        elif depth == 0 and (
            is_from_clause(branch_tokens, end)
            or is_word(branch_tokens, end, *CLAUSE_STOP_KEYWORDS)
            or is_punct(branch_tokens, end, ";")
        ):
            break
        end += 1

    matches: list[list[Token]] = []
    alias_found = False
    has_wildcard = False

    for item in split_top_level_commas(branch_tokens[start:end]):
        if item[-1] == ("OTHER", "*"):
            has_wildcard = True

        alias = None
        target = item
        kind, value = item[-1]

        if kind == "STR":
            value = value[1:-1].replace("''", "'")

        if len(item) >= 3 and is_word(item, len(item) - 2, "AS"):
            if kind in ("WORD", "IDENT", "STR"):
                alias = value
                target = item[:-2]

        elif (
            len(item) >= 2
            and kind in ("WORD", "IDENT", "STR")
            and parse_bare_column_ref(item) is None
            and not is_punct(item, len(item) - 2, ".")
            and (kind != "WORD" or value.upper() not in NON_ALIAS_KEYWORDS)
            and (
                item[-2][0] in ("WORD", "IDENT", "STR", "NUM")
                or item[-2] == ("PUNCT", ")")
            )
        ):
            alias = value
            target = item[:-1]

        if alias is not None:
            if sqlite_name_key(alias) == name:
                alias_found = True
                matches.append(target)
        else:
            ref = parse_bare_column_ref(item)
            if ref is not None and sqlite_name_key(ref[1]) == name:
                matches.append(item)

    if not alias_found:
        return order_tokens, False

    if (
        has_wildcard
        or len(matches) != 1
        or parse_bare_column_ref(matches[0]) is None
    ):
        return order_tokens, True

    return unwrap_parens(matches[0]), False

def _rule13_finding(
    source: str, stmt_index: int, line: int, stmt_sql: str, label: str, allowed: bool, reason: str, theorem: str
) -> list[QueryFinding]:
    return [
        QueryFinding(
            source, stmt_index, line, label, "", allowed, reason, stmt_sql, rule="rule13", lean_theorem=theorem
        )
    ]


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
    """Check Rule 13: ORDER BY x ASC LIMIT 1 / FETCH FIRST 1 ROW ONLY vs MIN(x)."""
    if not _has_limit_one(branch_tokens):
        return []
    parsed = _parse_first_order_item(branch_tokens)
    if parsed is None:
        return []
    expr_tokens, is_asc, has_nulls_last = parsed

    if not is_asc or not expr_tokens:
        return []

    expr_tokens, unresolved_alias = _resolve_order_alias(
        branch_tokens, expr_tokens
    )

    if unresolved_alias:
        label = format_tokens(expr_tokens)
        return _rule13_finding(
            source,
            stmt_index,
            line,
            stmt_sql,
            label,
            False,
            f"Blocked: ORDER BY alias {label} cannot be resolved "
            "to an unambiguous column.",
            "rule13_unsound_nullable",
        )

    # Check whether the ORDER BY item is an integer sort position (plain N or +N).
    # SQLite treats ORDER BY +2 as "sort by the second output column", not the
    # literal 2.  Resolve the position to the actual SELECT item so that its
    # nullability is checked instead of treating the number as a safe constant.
    sort_pos = _parse_sort_position(expr_tokens)
    if sort_pos is not None:
        resolved_item = _select_item_at_position(branch_tokens, sort_pos)
        if resolved_item is not None:
            # Use the resolved expression for all downstream checks.
            expr_tokens = resolved_item
        else:
            # Position is out of range or SELECT list unresolvable — block safely.
            pos_label = format_tokens(expr_tokens)
            return _rule13_finding(
                source,
                stmt_index,
                line,
                stmt_sql,
                pos_label,
                has_nulls_last,
                (
                    f"Allowed: ORDER BY {pos_label} ASC NULLS LAST places NULL values last."
                    if has_nulls_last
                    else (
                        f"Blocked: ORDER BY {pos_label} ASC LIMIT 1 uses a sort position "
                        "that could not be resolved to a verified NOT NULL column."
                    )
                ),
                "rule13_sound_not_null" if has_nulls_last else "rule13_unsound_nullable",
            )

    if is_nonnull_literal(expr_tokens, node, tables, columns):
        return []

    if is_null_literal(expr_tokens):
        return _rule13_finding(
            source,
            stmt_index,
            line,
            stmt_sql,
            "NULL",
            False,
            "Blocked: ORDER BY NULL ASC LIMIT 1 sorts literal NULL instead of a verified NOT NULL column.",
            "rule13_unsound_nullable",
        )

    col_ref = is_shadowed_bool_column(expr_tokens, node, tables, columns) or parse_bare_column_ref(expr_tokens)
    if col_ref is None:
        expr_label = format_tokens(expr_tokens)
        return _rule13_finding(
            source,
            stmt_index,
            line,
            stmt_sql,
            expr_label,
            has_nulls_last,
            (
                f"Allowed: ORDER BY {expr_label} ASC NULLS LAST places NULL values last."
                if has_nulls_last
                else (
                    f"Blocked: ORDER BY {expr_label} ASC LIMIT 1 sorts an expression whose "
                    "non-nullability cannot be verified against the schema without NULLS LAST."
                )
            ),
            "rule13_sound_not_null" if has_nulls_last else "rule13_unsound_nullable",
        )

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

    return _rule13_finding(source, stmt_index, line, stmt_sql, info.label, allowed, reason, theorem)


__all__ = ["check_rule13_min_limit"]
