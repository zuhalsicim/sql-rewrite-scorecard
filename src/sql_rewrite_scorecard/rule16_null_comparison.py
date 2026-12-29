# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 16: flag explicit comparisons and simple CASE comparisons with literal NULL."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from sql_rewrite_scorecard.models import QueryFinding, Token
from sql_rewrite_scorecard.tokens import (
    collect_atomic_predicates,
    format_tokens,
    is_null_literal,
    parse_simple_comparison,
    unwrap_parens,
)


@dataclass
class _Case:
    operand_start: int
    depth: int
    operand: str | None = None
    when_start: int | None = None


def _can_end_result(token: Token) -> bool:
    """SQLite permits END as a column name where a result still needs an operand."""
    kind, value = token
    if kind == "WORD":
        return value.upper() not in {"THEN", "ELSE", "AND", "OR", "NOT", "IS", "LIKE", "BETWEEN"}
    return kind in {"NUM", "STR", "IDENT"} or value in {")", "?"}


def _simple_case_null_operands(tokens: list[Token]) -> Iterator[str]:
    """Yield the enclosing CASE operand once for each literal WHEN NULL branch."""
    cases: list[_Case] = []
    depth = 0
    for idx, (kind, value) in enumerate(tokens):
        if kind == "PUNCT" and value == "(":
            depth += 1
        elif kind == "PUNCT" and value == ")":
            depth -= 1
        if kind != "WORD":
            continue
        keyword = value.upper()
        if keyword == "CASE":
            cases.append(_Case(idx + 1, depth))
            continue
        if not cases or cases[-1].depth != depth:
            continue

        case = cases[-1]
        if keyword == "WHEN":
            if case.operand is None:
                # The operand before the first WHEN is empty for searched CASE.
                case.operand = format_tokens(tokens[case.operand_start : idx])
            case.when_start = idx + 1
        elif keyword == "THEN" and case.when_start is not None:
            if case.operand and is_null_literal(tokens[case.when_start : idx]):
                yield case.operand
            case.when_start = None
        elif keyword == "END" and case.operand is not None and case.when_start is None:
            if _can_end_result(tokens[idx - 1]):
                cases.pop()


def check_rule16_simple_case(
    tokens: list[Token],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    """Report implicit equality comparisons in simple CASE expressions."""
    return [
        QueryFinding(
            source=source,
            statement_index=stmt_index,
            line=line,
            outer_column=operand,
            inner_column="NULL",
            allowed=False,
            reason=(
                f"Blocked: WHEN NULL compares {operand} = NULL, which always evaluates to UNKNOWN "
                f"and never matches. Use CASE WHEN {operand} IS NULL THEN ... END."
            ),
            query=stmt_sql,
            rule="rule16",
            lean_theorem="",
        )
        for operand in _simple_case_null_operands(tokens)
    ]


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
