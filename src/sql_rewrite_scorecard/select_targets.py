# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Recognize single SELECT expressions that cannot return NULL."""

from __future__ import annotations

from sql_rewrite_scorecard.models import COALESCE, CONSTANT, COUNT_STAR, Token
from sql_rewrite_scorecard.tokens import (
    find_matching_paren,
    is_function_call,
    is_punct,
    is_word,
    split_top_level_commas,
    unwrap_parens,
)


def _is_constant(tokens: list[Token]) -> bool:
    # TRUE and FALSE are left out: SQLite reads them as columns if the table has them.
    unwrapped = unwrap_parens(tokens)
    if len(unwrapped) == 2 and unwrapped[0] in (("OTHER", "-"), ("OTHER", "+")):
        return unwrapped[1][0] == "NUM"
    return len(unwrapped) == 1 and unwrapped[0][0] in ("NUM", "STR")


def _is_count_star(tokens: list[Token]) -> bool:
    unwrapped = unwrap_parens(tokens)
    return (
        len(unwrapped) == 4
        and is_function_call(unwrapped, 0, "COUNT")
        and unwrapped[2][1] == "*"
        and is_punct(unwrapped, 3, ")")
    )


def _has_constant_coalesce_fallback(tokens: list[Token]) -> bool:
    """Recognize a whole COALESCE call with a non-NULL literal as its last argument."""
    unwrapped = unwrap_parens(tokens)
    if not (is_word(unwrapped, 0, "COALESCE") and is_punct(unwrapped, 1, "(")):
        return False
    close = find_matching_paren(unwrapped, 1)
    # Do not classify expressions that continue after the call.
    if close != len(unwrapped) - 1:
        return False
    args = split_top_level_commas(unwrapped[2:close])
    return len(args) >= 2 and not is_punct(unwrapped, close - 1, ",") and _is_constant(args[-1])


def non_null_select_target(tokens: list[Token]) -> str | None:
    if _is_count_star(tokens):
        return COUNT_STAR
    if _is_constant(tokens):
        return CONSTANT
    if _has_constant_coalesce_fallback(tokens):
        return COALESCE
    return None
