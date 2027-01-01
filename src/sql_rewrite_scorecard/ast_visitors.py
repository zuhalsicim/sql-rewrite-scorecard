# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""SQL AST/token visitors for FROM/JOIN null-extension trees, CTEs, and NOT IN sites."""

from __future__ import annotations

from dataclasses import replace

from sql_rewrite_scorecard.models import JoinNode, NotInSite, QueryAnalysis, SourceRef, Token
from sql_rewrite_scorecard.sqlite_names import sqlite_name_key
from sql_rewrite_scorecard.subquery_sites import (
    collect_not_in_sites_with,
    extract_lhs_column_ref,
    format_ref,
    has_not_in_tokens,
    has_total_row,
    match_not_in,
    parse_bare_column_ref,
    split_compound_branches,
)
from sql_rewrite_scorecard.tokens import (
    CLAUSE_STOP_KEYWORDS,
    FROM_STOP_KEYWORDS,
    NON_ALIAS_KEYWORDS,
    find_matching_paren,
    is_from_clause,
    is_punct,
    is_subquery_tokens,
    is_word,
    unwrap_parens,
)

_ON_STOP_KEYWORDS = CLAUSE_STOP_KEYWORDS | frozenset({"VALUES", "SET"})


def parse_optional_alias(tokens: list[Token], idx: int) -> tuple[str | None, int]:
    if is_word(tokens, idx, "AS"):
        if idx + 1 < len(tokens) and tokens[idx + 1][0] in ("WORD", "IDENT"):
            return sqlite_name_key(tokens[idx + 1][1]), idx + 2
        raise ValueError("Expected alias after AS.")
    if idx < len(tokens):
        kind, val = tokens[idx]
        if kind == "IDENT":
            return sqlite_name_key(val), idx + 1
        if kind == "WORD" and val.upper() not in NON_ALIAS_KEYWORDS:
            return sqlite_name_key(val), idx + 1
    return None, idx


def _skip_brackets(tokens: list[Token], idx: int) -> int:
    """Return the position after (...) at idx, or idx when there is none."""
    return find_matching_paren(tokens, idx) + 1 if is_punct(tokens, idx, "(") else idx


def parse_join_op(tokens: list[Token], idx: int) -> tuple[str | None, int]:
    if is_punct(tokens, idx, ","):
        return "INNER", idx + 1
    pos = idx
    if is_word(tokens, pos, "NATURAL"):
        pos += 1
    join_kind = "INNER"
    if is_word(tokens, pos, "LEFT", "RIGHT", "FULL"):
        join_kind = tokens[pos][1].upper()
        pos += 1
        if is_word(tokens, pos, "OUTER"):
            pos += 1
    elif is_word(tokens, pos, "INNER", "CROSS"):
        pos += 1
    if is_word(tokens, pos, "JOIN"):
        return join_kind, pos + 1
    return None, idx


def _find_join_on_end(tokens: list[Token], on_idx: int, end: int) -> int:
    """Return the token index where a JOIN ... ON predicate starting at on_idx ends."""
    pos = on_idx + 1
    depth = 0
    while pos < end:
        if is_punct(tokens, pos, "("):
            depth += 1
        elif is_punct(tokens, pos, ")"):
            if depth == 0:
                break
            depth -= 1
        elif depth == 0:
            if is_punct(tokens, pos, ";") or is_word(tokens, pos, *_ON_STOP_KEYWORDS):
                break
            next_op, _ = parse_join_op(tokens, pos)
            if next_op is not None:
                break
        pos += 1
    return pos


def skip_join_condition(tokens: list[Token], idx: int, end: int) -> int:
    if idx < end and is_word(tokens, idx, "USING"):
        if idx + 1 < end and is_punct(tokens, idx + 1, "("):
            _, pos = parse_optional_alias(tokens, find_matching_paren(tokens, idx + 1) + 1)
            return pos
        return idx + 1
    if idx < end and is_word(tokens, idx, "ON"):
        return _find_join_on_end(tokens, idx, end)
    return idx


def extract_join_on_clauses(tokens: list[Token]) -> list[list[Token]]:
    """Extract top-level JOIN ... ON predicate token slices, stopping at join/clause boundaries."""
    clauses: list[list[Token]] = []
    pos, end, depth, expecting_on = 0, len(tokens), 0, False
    while pos < end:
        if is_punct(tokens, pos, "("):
            depth += 1
        elif is_punct(tokens, pos, ")"):
            depth = max(0, depth - 1)
        elif depth == 0:
            if is_word(tokens, pos, *CLAUSE_STOP_KEYWORDS) or is_punct(tokens, pos, ";"):
                expecting_on = False
            elif (join := parse_join_op(tokens, pos))[0] is not None and not is_punct(tokens, pos, ","):
                expecting_on = True
                pos = join[1]
                continue
            elif expecting_on and is_word(tokens, pos, "USING"):
                expecting_on = False
            elif expecting_on and is_word(tokens, pos, "ON"):
                clause_end = _find_join_on_end(tokens, pos, end)
                if clause_end > pos + 1:
                    clauses.append(tokens[pos + 1 : clause_end])
                expecting_on = False
                pos = clause_end
                continue
        pos += 1
    return clauses


def _collect_not_in_subqueries(
    tokens: list[Token],
    start: int,
    end: int,
    ctes: dict[str, JoinNode],
    not_in_subqueries: list[JoinNode],
) -> None:
    pos = start
    while pos < end:
        match = match_not_in(tokens, pos)
        if match is not None:
            _, rhs_open, rhs_close, next_idx = match
            sub_tokens = tokens[rhs_open + 1 : rhs_close]
            if next_idx <= end and is_subquery_tokens(sub_tokens):
                sub_analysis = analyze_query_tokens(sub_tokens, ctes)
                not_in_subqueries.append(sub_analysis.outer)
                pos = next_idx
                continue
        pos += 1


def _derived_source(
    inner: JoinNode, alias: str | None, *, total_row: bool, allow_passthrough: bool = True
) -> JoinNode:
    """A CTE or derived table as one source.

    Its own tables stay listed for null extension, but without a name: SQL outside
    cannot refer to them, and a base table of the same name is a different table.
    """
    pt = inner.passthrough if allow_passthrough else None
    own = frozenset({(pt, alias)})
    return JoinNode(
        own if pt else frozenset((table, None) for table, _ in inner.sources) | own,
        frozenset((table, None) for table, _ in inner.null_extended),
        total_row,
    )


def parse_table_factor(
    tokens: list[Token],
    idx: int,
    end: int,
    ctes: dict[str, JoinNode],
    not_in_subqueries: list[JoinNode],
) -> tuple[JoinNode, int]:
    if is_word(tokens, idx, "LATERAL"):
        idx += 1
    if idx >= end:
        raise ValueError("Expected table reference in FROM clause.")
    if is_punct(tokens, idx, "("):
        close_idx = find_matching_paren(tokens, idx)
        inner_tokens = tokens[idx + 1 : close_idx]
        if is_subquery_tokens(inner_tokens):
            inner_analysis = analyze_query_tokens(inner_tokens, ctes)
            not_in_subqueries.extend(inner_analysis.not_in_subqueries)
            alias, next_idx = parse_optional_alias(tokens, close_idx + 1)
            after_columns = _skip_brackets(tokens, next_idx)
            total_row = inner_analysis.outer.total_row or has_total_row(inner_tokens)
            return _derived_source(
                inner_analysis.outer, alias, total_row=total_row, allow_passthrough=(after_columns == next_idx)
            ), after_columns
        node, _ = parse_from_clause(tokens, idx + 1, close_idx, ctes, not_in_subqueries)
        alias, next_idx = parse_optional_alias(tokens, close_idx + 1)
        if alias is not None:
            node = _derived_source(node, alias, total_row=node.total_row)
        return node, _skip_brackets(tokens, next_idx)

    kind, val = tokens[idx]
    if kind not in ("WORD", "IDENT"):
        raise ValueError(f"Unexpected token {val!r} in FROM clause.")
    pos = idx + 1
    table_name = sqlite_name_key(val)
    schema_qualified = False
    if pos + 1 < end and is_punct(tokens, pos, ".") and tokens[pos + 1][0] in ("WORD", "IDENT"):
        table_name = sqlite_name_key(tokens[pos + 1][1])
        pos += 2
        schema_qualified = True
    after_arguments = _skip_brackets(tokens, pos)
    is_function = after_arguments != pos
    alias, pos = parse_optional_alias(tokens, after_arguments)
    after_columns = _skip_brackets(tokens, pos)
    name = table_name if alias is None else alias
    if not schema_qualified and table_name in ctes:
        cte_node = ctes[table_name]
        return _derived_source(
            cte_node, name, total_row=cte_node.total_row, allow_passthrough=(after_columns == pos)
        ), after_columns
    node = JoinNode(frozenset({(table_name, name)}), frozenset())
    if is_function or after_columns != pos:
        # The column names of the schema do not hold for a function or a renamed table.
        node = _derived_source(node, name, total_row=False)
    return node, after_columns


def parse_from_clause(
    tokens: list[Token],
    idx: int,
    end: int,
    ctes: dict[str, JoinNode],
    not_in_subqueries: list[JoinNode],
) -> tuple[JoinNode, int]:
    node, pos = parse_table_factor(tokens, idx, end, ctes, not_in_subqueries)
    while pos < end:
        if is_punct(tokens, pos, ";") or is_punct(tokens, pos, ")"):
            break
        if is_word(tokens, pos, *FROM_STOP_KEYWORDS):
            break
        join_kind, after_op = parse_join_op(tokens, pos)
        if join_kind is None:
            # Unknown syntax: a later outer join could still extend every source with NULL.
            return JoinNode(node.sources, node.sources, node.total_row), pos
        is_comma = is_punct(tokens, pos, ",")
        right, pos = parse_table_factor(tokens, after_op, end, ctes, not_in_subqueries)
        if not is_comma:
            cond_start = pos
            pos = skip_join_condition(tokens, pos, end)
            if pos > cond_start:
                _collect_not_in_subqueries(tokens, cond_start, pos, ctes, not_in_subqueries)
        sources = node.sources | right.sources
        if join_kind == "LEFT":
            null_extended = node.null_extended | right.sources
        elif join_kind == "RIGHT":
            null_extended = node.sources | right.null_extended
        elif join_kind == "FULL":
            null_extended = node.sources | right.sources
        else:
            null_extended = node.null_extended | right.null_extended
        node = JoinNode(sources, null_extended, node.total_row or right.total_row)
    return node, pos


def parse_with_clauses(
    tokens: list[Token],
    outer_ctes: dict[str, JoinNode] | None,
) -> tuple[
    dict[str, JoinNode],
    int,
    list[JoinNode],
    list[tuple[list[Token], dict[str, JoinNode]]],
]:
    ctes: dict[str, JoinNode] = dict(outer_ctes) if outer_ctes is not None else {}
    cte_subqueries: list[JoinNode] = []
    cte_bodies: list[tuple[list[Token], dict[str, JoinNode]]] = []
    named_bodies: list[tuple[str, list[Token], bool]] = []
    recursive = False
    pos = 0
    end = len(tokens)

    if is_word(tokens, pos, "WITH"):
        pos += 1
        if is_word(tokens, pos, "RECURSIVE"):
            recursive = True
            pos += 1
        while pos < end:
            if tokens[pos][0] not in ("WORD", "IDENT"):
                break
            cte_name = sqlite_name_key(tokens[pos][1])
            pos += 1
            has_col_list = is_punct(tokens, pos, "(")
            if has_col_list:
                pos = find_matching_paren(tokens, pos) + 1
            if not is_word(tokens, pos, "AS"):
                break
            pos += 1
            if is_word(tokens, pos, "NOT"):
                pos += 1
            if is_word(tokens, pos, "MATERIALIZED"):
                pos += 1
            if not is_punct(tokens, pos, "("):
                raise ValueError("Expected parenthesized CTE query.")
            close_idx = find_matching_paren(tokens, pos)
            named_bodies.append((cte_name, tokens[pos + 1 : close_idx], has_col_list))
            pos = close_idx + 1
            if is_punct(tokens, pos, ","):
                pos += 1
                continue
            break

    for idx, (cte_name, body_tokens, has_col_list) in enumerate(named_bodies):
        # A body can read itself, in SQLite also without RECURSIVE when it has a UNION, and
        # SQLite lets it read a later CTE. Neither is analyzed yet, so the name is unknown there.
        reads_itself = recursive or any(is_word(body_tokens, at, "UNION") for at in range(len(body_tokens)))
        unknown = [later for later, _, _ in named_bodies[idx if reads_itself else idx + 1 :]]
        body_ctes = {**ctes, **{name: JoinNode(frozenset(), frozenset()) for name in unknown}}
        cte_bodies.append((body_tokens, body_ctes))
        cte_analysis = analyze_query_tokens(body_tokens, body_ctes)
        ctes[cte_name] = replace(
            cte_analysis.outer,
            total_row=cte_analysis.outer.total_row or has_total_row(body_tokens),
            passthrough=None if has_col_list else cte_analysis.outer.passthrough,
        )
        cte_subqueries.extend(cte_analysis.not_in_subqueries)

    return ctes, pos, cte_subqueries, cte_bodies


def _passthrough_table(tokens, pos, ctes):
    rest = tokens[pos:]
    if len(rest) < 4 or not is_word(rest, 0, "SELECT") or not rest[1][1] == "*" or not is_word(rest, 2, "FROM"):
        return None
    table = sqlite_name_key(rest[3][1]) if rest[3][0] in ("WORD", "IDENT") else None
    if table is None:
        return None
    tail = rest[4:]
    if tail and is_word(tail, 0, "AS"):
        tail = tail[1:]
    if len(tail) > 1 or (tail and tail[0][0] not in ("WORD", "IDENT")):
        return None
    if table in ctes:
        return ctes[table].passthrough
    return table


def analyze_query_tokens(
    tokens: list[Token],
    outer_ctes: dict[str, JoinNode] | None = None,
) -> QueryAnalysis:
    """Analyze a tokenized SQL query for base/CTE table sources and outer-join null extension."""
    tokens = unwrap_parens(tokens)
    ctes, pos, cte_subqueries, _ = parse_with_clauses(tokens, outer_ctes)
    passthrough = _passthrough_table(tokens, pos, ctes)
    sources: set[SourceRef] = set()
    null_extended: set[SourceRef] = set()
    total_row = False
    not_in_subqueries: list[JoinNode] = list(cte_subqueries)
    end = len(tokens)

    depth = 0
    expect_compound_branch = True
    while pos < end:
        if depth == 0 and expect_compound_branch and is_punct(tokens, pos, "("):
            close_idx = find_matching_paren(tokens, pos)
            branch_tokens = tokens[pos + 1 : close_idx]
            if is_subquery_tokens(branch_tokens):
                branch = analyze_query_tokens(branch_tokens, ctes)
                sources.update(branch.outer.sources)
                null_extended.update(branch.outer.null_extended)
                total_row = total_row or branch.outer.total_row
                not_in_subqueries.extend(branch.not_in_subqueries)
                pos = close_idx + 1
                expect_compound_branch = False
                continue
        if depth == 0 and is_word(tokens, pos, "UNION", "INTERSECT", "EXCEPT"):
            pos += 1
            if is_word(tokens, pos, "ALL"):
                pos += 1
            expect_compound_branch = True
            continue
        if depth == 0:
            expect_compound_branch = False
        match = match_not_in(tokens, pos)
        if match is not None:
            _, rhs_open, rhs_close, next_idx = match
            sub_tokens = tokens[rhs_open + 1 : rhs_close]
            if is_subquery_tokens(sub_tokens):
                sub_analysis = analyze_query_tokens(sub_tokens, ctes)
                not_in_subqueries.append(sub_analysis.outer)
                pos = next_idx
                continue
        if is_punct(tokens, pos, "("):
            depth += 1
            pos += 1
            continue
        if is_punct(tokens, pos, ")"):
            depth = max(0, depth - 1)
            pos += 1
            continue
        if depth == 0 and is_from_clause(tokens, pos):
            from_node, pos = parse_from_clause(tokens, pos + 1, end, ctes, not_in_subqueries)
            sources.update(from_node.sources)
            null_extended.update(from_node.null_extended)
            total_row = total_row or from_node.total_row
            continue
        pos += 1

    return QueryAnalysis(
        JoinNode(frozenset(sources), frozenset(null_extended), total_row, passthrough=passthrough),
        tuple(not_in_subqueries),
    )


def collect_not_in_sites(
    tokens: list[Token],
    outer_ctes: dict[str, JoinNode] | None = None,
) -> list[NotInSite]:
    return collect_not_in_sites_with(
        tokens,
        outer_ctes,
        analyze_fn=analyze_query_tokens,
        parse_with_fn=parse_with_clauses,
    )


__all__ = [
    "analyze_query_tokens",
    "collect_not_in_sites",
    "extract_lhs_column_ref",
    "format_ref",
    "has_not_in_tokens",
    "parse_bare_column_ref",
    "parse_from_clause",
    "parse_table_factor",
    "parse_with_clauses",
    "split_compound_branches",
]
