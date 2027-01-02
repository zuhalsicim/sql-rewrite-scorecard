# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Split compound queries at UNION, INTERSECT and EXCEPT."""

from __future__ import annotations

from sql_rewrite_scorecard.models import Token
from sql_rewrite_scorecard.tokens import is_from_clause, is_punct, is_word


def split_compound(tokens: list[Token]) -> list[tuple[str, list[Token]]]:
    """Split a query at its top-level set operators; each branch comes with the operator before it."""
    branches: list[tuple[str, list[Token]]] = []
    operator = ""
    start = 0
    depth = 0
    in_select_list = True
    pos = 0
    end = len(tokens)
    while pos < end:
        if is_punct(tokens, pos, "("):
            depth += 1
        elif is_punct(tokens, pos, ")"):
            depth = max(0, depth - 1)
        elif (
            depth == 0
            and is_word(tokens, pos, "UNION", "INTERSECT", "EXCEPT")
            # SELECT * EXCEPT (x) leaves out a column. The * in FROM r * EXCEPT (...) belongs to the table.
            and not (in_select_list and tokens[pos - 1] == ("OTHER", "*") and is_punct(tokens, pos + 1, "("))
        ):
            if pos > start:
                branches.append((operator, tokens[start:pos]))
            operator = tokens[pos][1].upper()
            pos += 1
            if is_word(tokens, pos, "ALL", "DISTINCT"):
                operator += " ALL" if is_word(tokens, pos, "ALL") else ""
                pos += 1
            start = pos
            in_select_list = True
            continue
        elif depth == 0 and is_from_clause(tokens, pos):
            in_select_list = False
        pos += 1
    if start < end:
        branches.append((operator, tokens[start:end]))
    return branches


def split_compound_branches(tokens: list[Token]) -> list[list[Token]]:
    return [branch for _, branch in split_compound(tokens)]
