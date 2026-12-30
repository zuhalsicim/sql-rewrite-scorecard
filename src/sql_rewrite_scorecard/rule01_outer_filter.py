# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Conservative proof for outer WHERE filters in Rule 01."""

from sql_rewrite_scorecard.models import GateDecision, Token
from sql_rewrite_scorecard.tokens import extract_clause_slices, is_punct, is_word, split_top_level_bool, unwrap_parens


def where_conjunct_spans(tokens: list[Token]) -> tuple[tuple[int, int], ...]:
    """Return positions of unwrapped top-level WHERE AND conjuncts."""
    clauses = extract_clause_slices(tokens, frozenset({"WHERE"}))
    if len(clauses) != 1 or len(split_top_level_bool(clauses[0], "OR")) > 1:
        return ()
    depth = 0
    for pos in range(len(tokens)):
        if is_punct(tokens, pos, "("):
            depth += 1
        elif is_punct(tokens, pos, ")"):
            depth -= 1
        elif depth == 0 and is_word(tokens, pos, "WHERE"):
            start = pos + 1
            break
    else:
        return ()
    spans = []
    for conjunct in split_top_level_bool(clauses[0], "AND"):
        if tokens[start:start + len(conjunct)] != conjunct:
            return ()
        atom = unwrap_parens(conjunct)
        wraps = (len(conjunct) - len(atom)) // 2
        spans.append((start + wraps, start + wraps + len(atom)))
        start += len(conjunct) + 1
    return tuple(spans)


def allowed_column_decision(inner_label: str, inner_filtered: bool, outer_filtered: bool) -> GateDecision:
    if outer_filtered:
        inner_reason = "filtered by IS NOT NULL" if inner_filtered else "NOT NULL and not null-extended"
        return GateDecision(
            True,
            "Allowed: the outer column is filtered by IS NOT NULL in its WHERE clause, "
            f"the subquery column {inner_label} is {inner_reason}, and both columns share a collation.",
        )
    if inner_filtered:
        return GateDecision(
            True,
            f"Allowed: the subquery column {inner_label} is filtered by IS NOT NULL, "
            "both columns share a collation, and the outer column is not null-extended by an outer join.",
        )
    return GateDecision(True, "Allowed: both columns are NOT NULL, share a collation, "
                        "and neither column is null-extended by an outer join.")
