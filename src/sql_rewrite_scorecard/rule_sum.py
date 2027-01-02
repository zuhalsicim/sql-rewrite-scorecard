# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 14: SUM(a + b) / SUM(a - b) equivalence to SUM(a) +/- SUM(b)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

from sql_rewrite_scorecard.ast_visitors import parse_bare_column_ref
from sql_rewrite_scorecard.models import ColumnRef, JoinNode, QueryFinding, Token
from sql_rewrite_scorecard.nullability import (
    inspect_column_nullability,
    is_nonnull_literal,
    is_shadowed_bool_column,
    resolve_binding_scope,
    resolve_column_ref,
)
from sql_rewrite_scorecard.subquery_sites import has_total_row, is_ref_filtered_not_null, not_null_filtered_refs
from sql_rewrite_scorecard.tokens import (
    find_matching_paren,
    format_tokens,
    is_function_call,
    is_punct,
    is_subquery_tokens,
    is_word,
    top_level_positions,
    unwrap_parens,
)


def _is_binary_add_op(tokens: list[Token], idx: int) -> bool:
    """Tell binary + / - apart from leading signs (+a, -a) and exponents (1e+3, 1e-3)."""
    if idx == 0 or tokens[idx][0] != "OTHER" or tokens[idx][1] not in ("+", "-"):
        return False
    if tokens[idx - 1][0] in ("OTHER", "OP") or tokens[idx - 1] == ("PUNCT", ","):
        return False
    return not (is_word(tokens, idx - 1, "E") and idx > 1 and tokens[idx - 2][0] == "NUM")


def _addends(tokens: list[Token], sign: int = 1) -> list[tuple[int, list[Token]]]:
    """Split an expression on top-level + / -, preserving sign across parentheses."""
    expr = unwrap_parens(tokens)
    if is_subquery_tokens(expr):
        return [(sign, tokens)]
    parts: list[tuple[int, list[Token]]] = []
    start = 0
    current_sign = sign
    for idx in top_level_positions(expr):
        if _is_binary_add_op(expr, idx):
            parts.append((current_sign, expr[start:idx]))
            current_sign = sign if expr[idx][1] == "+" else -sign
            start = idx + 1
    if not parts:
        if (
            len(expr) > 2
            and expr[0] == ("OTHER", "-")
            and is_punct(expr, 1, "(")
            and find_matching_paren(expr, 1) == len(expr) - 1
        ):
            inner = _addends(expr[1:], -sign)
            if len(inner) > 1:
                return inner
        return [(sign, expr)]
    parts.append((current_sign, expr[start:]))
    return [term for part_sign, part in parts for term in _addends(part, part_sign)]


def _format_signed_terms(signs: list[int], labels: list[str]) -> tuple[str, str]:
    """Format the combined expression and split SUM(...) rewrite with preserved signs."""
    expr_parts: list[str] = []
    split_parts: list[str] = []
    for idx, (term_sign, label) in enumerate(zip(signs, labels)):
        if idx == 0:
            prefix = "-" if term_sign < 0 else ""
        else:
            prefix = " + " if term_sign > 0 else " - "
        expr_parts.append(f"{prefix}{label}")
        split_parts.append(f"{prefix}SUM({label})")
    return "".join(expr_parts), "".join(split_parts)


def _judge(
    conn: sqlite3.Connection,
    terms: list[list[Token]],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    filtered_refs: tuple[ColumnRef, ...],
) -> tuple[list[str], str | None]:
    """Return a label for each term and the first reason to block, if any."""
    labels: list[str] = []
    problem: str | None = None
    for term in terms:
        if is_nonnull_literal(term, node, tables, columns):
            labels.append(format_tokens(term))
            continue
        ref = is_shadowed_bool_column(term, node, tables, columns) or parse_bare_column_ref(term)
        if ref is None:
            label = format_tokens(term)
            why = f"the non-nullability of {label} cannot be verified against the schema"
        else:
            info = inspect_column_nullability(conn, ref, node, tables, columns)
            label = info.label
            why = None
            if info.error is not None:
                why = info.error.removeprefix("Blocked: ").rstrip(".")
            elif (bound_scope := resolve_binding_scope(ref, node)) is not node:
                why = f"{label} binds to an enclosing query (splitting moves its aggregate to an outer query)"
            elif not info.is_not_null or info.is_null_extended:
                resolved_col = resolve_column_ref(ref, bound_scope, tables, columns)
                filtered_not_null = not isinstance(resolved_col, str) and is_ref_filtered_not_null(
                    filtered_refs, resolved_col[1], resolved_col[0], resolved_col[2], len(bound_scope.sources)
                )
                if not filtered_not_null:
                    if not info.is_not_null:
                        why = f"{label} is nullable"
                    else:
                        why = f"{label} can be null-extended by an outer join"
        labels.append(label)
        problem = problem or why
    return labels, problem


def _iter_sum_arg_slices(branch_tokens: list[Token]) -> Iterator[tuple[list[Token], bool]]:
    """Visit all SUM calls in this scope, including those nested in window aggregates."""
    pos = 0
    while pos < len(branch_tokens):
        if is_punct(branch_tokens, pos, "("):
            close = find_matching_paren(branch_tokens, pos)
            inner = branch_tokens[pos + 1 : close]
            if is_subquery_tokens(inner):
                pos = close + 1
                continue
            if is_function_call(branch_tokens, pos - 1, "SUM"):
                suffix = close + 1
                if is_word(branch_tokens, suffix, "FILTER") and is_punct(branch_tokens, suffix + 1, "("):
                    suffix = find_matching_paren(branch_tokens, suffix + 1) + 1
                yield inner, is_word(branch_tokens, suffix, "OVER")
        pos += 1


def check_rule14_sum_of_addition(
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
    """Check Rule 14: SUM(a + b) / SUM(a - b) equivalence to SUM(a) +/- SUM(b)."""
    findings: list[QueryFinding] = []
    filtered_refs = not_null_filtered_refs(branch_tokens)
    grouping_can_add_nulls = has_total_row(branch_tokens)
    for arg_tokens, is_window_sum in _iter_sum_arg_slices(branch_tokens):
        if is_word(arg_tokens, 0, "DISTINCT"):
            continue
        if is_word(arg_tokens, 0, "ALL"):
            arg_tokens = arg_tokens[1:]
        signed_terms = _addends(arg_tokens)
        signs = [term_sign for term_sign, _ in signed_terms]
        terms = [term for _, term in signed_terms]
        if len(terms) < 2 or all(is_nonnull_literal(term, node, tables, columns) for term in terms):
            continue
        labels, problem = _judge(conn, terms, node, tables, columns, filtered_refs)
        if grouping_can_add_nulls and is_window_sum:
            problem = problem or "ROLLUP, CUBE or GROUPING SETS can add NULLs before the window SUM"
        expr, split = _format_signed_terms(signs, labels)
        if problem is None:
            reason = f"Allowed: every term of SUM({expr}) is NOT NULL; it equals {split}."
        else:
            reason = (
                f"Blocked: {problem}. SUM({expr}) skips a row when any term is NULL, "
                f"so it is not guaranteed to equal {split}."
            )
        findings.append(
            QueryFinding(
                source=source,
                statement_index=stmt_index,
                line=line,
                outer_column=expr,
                inner_column="",
                allowed=problem is None,
                reason=reason,
                query=stmt_sql,
                rule="rule14",
                lean_theorem="",
            )
        )
    return findings
