# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 16: flag comparisons against literal NULL (=, <>, !=, <, <=, >, >=)."""

from __future__ import annotations

from sql_rewrite_scorecard.models import QueryFinding, Token
from sql_rewrite_scorecard.tokens import (
    collect_atomic_predicates,
    find_matching_paren,
    format_tokens,
    is_null_literal,
    is_punct,
    is_subquery_tokens,
    is_word,
    parse_simple_comparison,
    unwrap_parens,
)


def extract_simple_case_null_comparisons(tokens: list[Token]) -> list[list[Token]]:
    """Return synthetic `<operand> = NULL` comparisons for `CASE <operand> WHEN NULL` branches.

    Parenthesized subqueries are skipped: the gate already scans each inner SELECT on
    its own, and scanning them here too would report the same comparison twice.
    """
    comparisons: list[list[Token]] = []
    end = len(tokens)
    pos = 0
    while pos < end:
        if is_punct(tokens, pos, "("):
            close = find_matching_paren(tokens, pos)
            if is_subquery_tokens(tokens[pos + 1 : close]):
                pos = close + 1
                continue
        if not is_word(tokens, pos, "CASE"):
            pos += 1
            continue
        operand_end: int | None = None
        cursor = pos + 1
        nested_cases = 0
        while cursor < end:
            if is_word(tokens, cursor, "CASE"):
                nested_cases += 1
            elif is_word(tokens, cursor, "END"):
                if nested_cases == 0:
                    break
                nested_cases -= 1
            elif nested_cases == 0 and is_word(tokens, cursor, "WHEN"):
                if operand_end is None:
                    operand_end = cursor
                inner = cursor + 1
                inner_cases = 0
                paren_depth = 0
                then_found = False
                while inner < end:
                    if is_punct(tokens, inner, "("):
                        paren_depth += 1
                    elif is_punct(tokens, inner, ")"):
                        paren_depth = max(0, paren_depth - 1)
                    elif paren_depth == 0:
                        if is_word(tokens, inner, "CASE"):
                            inner_cases += 1
                        elif is_word(tokens, inner, "END"):
                            if inner_cases == 0:
                                break
                            inner_cases -= 1
                        elif inner_cases == 0 and is_word(tokens, inner, "THEN"):
                            then_found = True
                            break
                    inner += 1
                operand = tokens[pos + 1 : operand_end]
                condition = tokens[cursor + 1 : inner]
                if then_found and operand and is_null_literal(condition):
                    comparisons.append(
                        [("PUNCT", "("), *operand, ("PUNCT", ")"), ("OP", "="), ("WORD", "NULL")]
                    )
            cursor += 1
        pos += 1
    return comparisons


def _suggestion_for(op: str) -> str:
    if op == "=":
        return "IS NULL"
    if op in ("<>", "!="):
        return "IS NOT NULL"
    return "IS NULL / IS NOT NULL (ordering comparisons with NULL always yield UNKNOWN)"


def check_rule16_null_comparison(
    clause_tokens: list[Token],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    """Check Rule 16: comparisons with literal NULL always evaluate to UNKNOWN."""
    findings: list[QueryFinding] = []
    for atom in collect_atomic_predicates(clause_tokens):
        comp = parse_simple_comparison(atom)
        if comp is None:
            continue
        lhs, op, rhs = comp
        lhs_unwrapped = unwrap_parens(lhs)
        rhs_unwrapped = unwrap_parens(rhs)
        if not (is_null_literal(lhs_unwrapped) or is_null_literal(rhs_unwrapped)):
            continue
        lhs_label = "NULL" if is_null_literal(lhs_unwrapped) else format_tokens(lhs_unwrapped)
        rhs_label = "NULL" if is_null_literal(rhs_unwrapped) else format_tokens(rhs_unwrapped)
        suggestion = _suggestion_for(op)
        findings.append(
            QueryFinding(
                source=source,
                statement_index=stmt_index,
                line=line,
                outer_column=lhs_label,
                inner_column=rhs_label,
                allowed=False,
                reason=(
                    f"Blocked: {lhs_label} {op} {rhs_label} always evaluates to UNKNOWN "
                    f"and never matches a row; use {suggestion}."
                ),
                query=stmt_sql,
                rule="rule16",
                lean_theorem="",
                display_operator=op,
            )
        )
    return findings
