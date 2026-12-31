# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 4: column BETWEEN a AND b OR column NOT BETWEEN a AND b."""

from __future__ import annotations

from sql_rewrite_scorecard.models import QueryFinding
from sql_rewrite_scorecard.nullability import (
    classify_operand,
)
from sql_rewrite_scorecard.tokens import (
    is_word,
    split_top_level_bool,
    unwrap_parens,
)


def _parse_between(tokens, conn, node, tables, columns):
    """Return (negated, column_key, (low, high), column_cls) or None."""
    cand = unwrap_parens(tokens)
    depth, positions = 0, []
    for idx, (kind, value) in enumerate(cand):
        if kind == "PUNCT" and value == "(":
            depth += 1
        elif kind == "PUNCT" and value == ")":
            depth -= 1
        elif depth == 0 and kind == "WORD" and value.upper() == "BETWEEN":
            positions.append(idx)
    if len(positions) != 1:
        return None

    idx = positions[0]
    negated = idx > 0 and is_word(cand, idx - 1, "NOT")
    lhs, rhs = cand[: idx - 1 if negated else idx], cand[idx + 1 :]
    bounds = split_top_level_bool(rhs, "AND") if lhs and rhs else []
    if len(bounds) != 2:
        return None

    col = classify_operand(lhs, conn, node, tables, columns)
    low = classify_operand(bounds[0], conn, node, tables, columns)
    high = classify_operand(bounds[1], conn, node, tables, columns)
    if col[0] not in ("COL", "UNRESOLVED_COL"):
        return None
    if any(bound[0] not in ("LIT", "NULL") for bound in (low, high)):
        return None
    return negated, (col[0], col[1]), (low[:2], high[:2]), col


def check_rule04_between(conn, or_parts, node, tables, columns, *, source, stmt_index, line, stmt_sql):
    parsed = [
        p for p in (_parse_between(part, conn, node, tables, columns) for part in or_parts) if p is not None
    ]
    findings: list[QueryFinding] = []
    seen = set()
    for i, pos in enumerate(parsed):
        for neg in parsed[i + 1 :]:
            if pos[0] == neg[0] or pos[1] != neg[1] or pos[2] != neg[2]:
                continue
            if (pos[1], pos[2]) in seen:
                break
            seen.add((pos[1], pos[2]))

            info = pos[3][2]
            label = info.label if info is not None else pos[3][1]
            (low_kind, low), (high_kind, high) = pos[2]
            desc = f"{label} BETWEEN {low} AND {high} OR {label} NOT BETWEEN {low} AND {high}"

            reasons = []
            if info is None:
                reasons.append("column nullability could not be verified")
            elif info.error is not None:
                reasons.append(info.error.removeprefix("Blocked: ").rstrip("."))
            elif not info.is_not_null:
                reasons.append(f"{label} is nullable")
            elif info.is_null_extended:
                reasons.append(f"{label} can be null-extended by an outer join")

            null_bound = "NULL" in (low_kind, high_kind)
            if null_bound:
                reason = f"Blocked: a NULL bound can make {desc} evaluate to UNKNOWN even when {label} is NOT NULL."
            elif reasons:
                reason = f"Blocked: {'; '.join(reasons)}; {desc} evaluates to UNKNOWN when the column is NULL."
            else:
                reason = f"Allowed: {desc} is a tautology because the column is NOT NULL and not null-extended."
            findings.append(
                QueryFinding(
                    source=source,
                    statement_index=stmt_index,
                    line=line,
                    outer_column=label,
                    inner_column="BETWEEN range",
                    allowed=not null_bound and not reasons,
                    reason=reason,
                    query=stmt_sql,
                    rule="rule04",
                    lean_theorem="",
                )
            )
            break
    return findings