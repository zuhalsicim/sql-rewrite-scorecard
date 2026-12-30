# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Column-reference parsing, compound branch splitting, and NOT IN subquery site extraction."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from functools import partial

from sql_rewrite_scorecard.models import ColumnRef, JoinNode, NotInSite, QueryAnalysis, Token
from sql_rewrite_scorecard.rule01_outer_filter import where_conjunct_spans
from sql_rewrite_scorecard.select_targets import non_null_select_target
from sql_rewrite_scorecard.tokens import (
    FROM_STOP_KEYWORDS,
    JOIN_START_KEYWORDS,
    LHS_BOUNDARY_WORDS,
    LITERAL_KEYWORDS,
    NON_ALIAS_KEYWORDS,
    extract_clause_slices,
    find_matching_open_paren,
    find_matching_paren,
    is_punct,
    is_subquery_tokens,
    is_word,
    runs_before_grouping,
    split_top_level_bool,
    unwrap_parens,
)

AnalyzeFn = Callable[[list[Token], dict[str, JoinNode] | None], QueryAnalysis]
ParseWithFn = Callable[
    [list[Token], dict[str, JoinNode] | None],
    tuple[dict[str, JoinNode], int, list[JoinNode], list[tuple[list[Token], dict[str, JoinNode]]]],
]


def _is_column_token(token: Token) -> bool:
    kind, val = token
    if kind == "IDENT":
        return True
    return kind == "WORD" and val.upper() not in LITERAL_KEYWORDS


def parse_bare_column_ref(tokens: list[Token]) -> ColumnRef | None:
    unwrapped = unwrap_parens(tokens)
    if len(unwrapped) == 1 and _is_column_token(unwrapped[0]):
        return None, unwrapped[0][1]
    if (
        len(unwrapped) == 3
        and unwrapped[0][0] in ("WORD", "IDENT")
        and is_punct(unwrapped, 1, ".")
        and _is_column_token(unwrapped[2])
    ):
        return unwrapped[0][1], unwrapped[2][1]
    if (
        len(unwrapped) == 5
        and unwrapped[0][0] in ("WORD", "IDENT")
        and is_punct(unwrapped, 1, ".")
        and unwrapped[2][0] in ("WORD", "IDENT")
        and is_punct(unwrapped, 3, ".")
        and _is_column_token(unwrapped[4])
    ):
        return unwrapped[2][1], unwrapped[4][1]
    return None


def _is_lhs_boundary(tokens: list[Token], idx: int) -> bool:
    if idx < 0:
        return True
    if is_punct(tokens, idx, "(") or is_punct(tokens, idx, ","):
        return True
    return is_word(tokens, idx, *LHS_BOUNDARY_WORDS)


def extract_lhs_column_ref(tokens: list[Token], not_pos: int) -> ColumnRef | None:
    end = not_pos - 1
    if end < 0:
        return None
    if is_punct(tokens, end, ")"):
        open_idx = find_matching_open_paren(tokens, end)
        if open_idx is None or not _is_lhs_boundary(tokens, open_idx - 1):
            return None
        return parse_bare_column_ref(tokens[open_idx + 1 : end])
    if not _is_column_token(tokens[end]):
        return None
    start = end
    if start >= 2 and is_punct(tokens, start - 1, ".") and tokens[start - 2][0] in ("WORD", "IDENT"):
        start -= 2
        if start >= 2 and is_punct(tokens, start - 1, ".") and tokens[start - 2][0] in ("WORD", "IDENT"):
            start -= 2
    if not _is_lhs_boundary(tokens, start - 1):
        return None
    return parse_bare_column_ref(tokens[start : end + 1])


def not_null_filtered_refs(tokens: list[Token]) -> tuple[ColumnRef, ...]:
    """Column refs that the query's top-level WHERE guarantees are not NULL.

    Only `col IS NOT NULL` conjuncts count, alone or joined with AND at the top
    level of WHERE. A top-level OR can let NULL rows through and gives no
    guarantee. Subquery WHERE clauses are not read here.
    """
    refs: list[ColumnRef] = []
    for where in extract_clause_slices(tokens, frozenset({"WHERE"})):
        if len(split_top_level_bool(where, "OR")) > 1:
            continue
        for conjunct in split_top_level_bool(where, "AND"):
            atom = unwrap_parens(conjunct)
            if len(atom) < 4:
                continue
            if not (
                is_word(atom, len(atom) - 3, "IS")
                and is_word(atom, len(atom) - 2, "NOT")
                and is_word(atom, len(atom) - 1, "NULL")
            ):
                continue
            ref = parse_bare_column_ref(atom[:-3])
            if ref is not None:
                refs.append(ref)
    return tuple(refs)


def is_ref_filtered_not_null(
    filter_refs: tuple[ColumnRef, ...],
    column: str,
    table: str,
    alias: str | None,
    source_count: int,
) -> bool:
    """Return True if one filter ref names this resolved column unambiguously.

    A qualified column whose source has an alias is matched only by that alias,
    so a filter on another copy of the same table does not count.
    """
    column_key = column.lower()
    table_key = table.lower()
    alias_key = alias.lower() if alias is not None else None
    for qual, name in filter_refs:
        if name.lower() != column_key:
            continue
        if qual is None:
            if source_count == 1:
                return True
            continue
        qual_key = qual.lower()
        if alias_key is not None:
            if qual_key == alias_key:
                return True
        elif qual_key == table_key:
            return True
    return False


# A prefix NOT has lower precedence than IN and comparisons. Only recognize an
# entire membership predicate; e.g. NOT (x IN (...) AND y) is not this shape. The one
# exception is y = x IS NOT NULL, which Django writes for exclude(x__in=...) on a
# nullable column; see _not_null_guard_end.
_PREFIX_END_WORDS = FROM_STOP_KEYWORDS | JOIN_START_KEYWORDS | frozenset({
    "AND", "OR", "FROM", "AS", "WHEN", "THEN", "ELSE", "END", "FETCH", "OFFSET", "FOR",
})


def _implicit_select_alias(tokens: list[Token], not_pos: int, end: int) -> bool:
    # An unadorned SELECT alias can follow a complete predicate. Only accept it
    # before FROM or the next projection, not as a general trailing expression.
    if tokens[end][0] not in ("WORD", "IDENT") or not (
        is_word(tokens, end + 1, "FROM") or is_punct(tokens, end + 1, ",")
    ):
        return False
    if is_word(
        tokens, end, "IS", "ISNULL", "NOTNULL", "BETWEEN", "COLLATE", "IN", "NOT",
        "LIKE", "GLOB", "REGEXP", "MATCH", "ESCAPE",
    ):
        return False
    depth = 0
    for pos in range(not_pos - 1, -1, -1):
        if is_punct(tokens, pos, ")"):
            depth += 1
        elif is_punct(tokens, pos, "("):
            if depth == 0:
                return False
            depth -= 1
        elif depth == 0:
            if is_word(tokens, pos, "SELECT"):
                return True
            if is_word(tokens, pos, "FROM", *FROM_STOP_KEYWORDS):
                return False
    return False


def match_not_in(tokens: list[Token], idx: int) -> tuple[ColumnRef | None, int, int, int] | None:
    """Return (LHS, RHS open, RHS close, next index) for a negated membership site.

    Preserve infix NOT IN's existing unresolved-expression handling. For prefix
    NOT, recognize a bare (possibly qualified or parenthesized) column followed
    by IN, optionally wrapped as a whole predicate. No SQL tokens are rewritten.
    """
    match = _match_not_in(tokens, idx)
    return None if match is None else match[:4]


def not_in_lhs_guarded(tokens: list[Token], idx: int) -> bool:
    """Whether the site at idx is NOT (x IN (...) AND x IS NOT NULL).

    A NULL x then makes the whole predicate true, the same as NOT EXISTS, so only
    the subquery column decides whether the rewrite is sound.
    """
    match = _match_not_in(tokens, idx)
    return match is not None and match[4]


def _not_null_guard_end(tokens: list[Token], pos: int, lhs_ref: ColumnRef, end: int) -> int | None:
    """Return the index after AND <lhs> IS NOT NULL when it ends exactly at end."""
    if not is_word(tokens, pos, "AND") or end < pos + 5:
        return None
    if not (is_word(tokens, end - 3, "IS") and is_word(tokens, end - 2, "NOT") and is_word(tokens, end - 1, "NULL")):
        return None
    guard_ref = parse_bare_column_ref(tokens[pos + 1 : end - 3])
    if guard_ref is None or _ref_key(guard_ref) != _ref_key(lhs_ref):
        return None
    return end


def _ref_key(ref: ColumnRef) -> tuple[str | None, str]:
    qual, col = ref
    return (qual.lower() if qual is not None else None, col.lower())


def _match_not_in(
    tokens: list[Token], idx: int
) -> tuple[ColumnRef | None, int, int, int, bool] | None:
    if (
        tokens[idx] in (("OP", "<>"), ("OP", "!="))
        and is_word(tokens, idx + 1, "ALL")
        and is_punct(tokens, idx + 2, "(")
    ):
        close = find_matching_paren(tokens, idx + 2)
        return extract_lhs_column_ref(tokens, idx), idx + 2, close, close + 1, False
    if not is_word(tokens, idx, "NOT"):
        return None
    if is_word(tokens, idx + 1, "IN") and is_punct(tokens, idx + 2, "("):
        close = find_matching_paren(tokens, idx + 2)
        return extract_lhs_column_ref(tokens, idx), idx + 2, close, close + 1, False
    if not _is_lhs_boundary(tokens, idx - 1):
        return None

    start = idx + 1
    wrappers: list[int] = []
    while is_punct(tokens, start, "("):
        close = find_matching_paren(tokens, start)
        if is_word(tokens, close + 1, "IN"):
            lhs_end = close + 1
            break
        wrappers.append(close)
        start += 1
    else:
        lhs_end = start + 1
        while is_punct(tokens, lhs_end, ".") and lhs_end + 1 < len(tokens):
            lhs_end += 2

    lhs_ref = parse_bare_column_ref(tokens[start:lhs_end])
    if lhs_ref is None or not is_word(tokens, lhs_end, "IN") or not is_punct(tokens, lhs_end + 1, "("):
        return None
    rhs_open = lhs_end + 1
    rhs_close = find_matching_paren(tokens, rhs_open)
    next_idx = rhs_close + 1
    guarded = False
    # The guard has to sit inside the innermost wrapper: without one, NOT binds
    # tighter than AND and the guard is a separate condition.
    if wrappers:
        guard_end = _not_null_guard_end(tokens, next_idx, lhs_ref, wrappers[-1])
        if guard_end is not None:
            next_idx = guard_end
            guarded = True
    for close in reversed(wrappers):
        if next_idx != close:
            return None
        next_idx += 1
    if next_idx < len(tokens) and not (
        tokens[next_idx] in (("PUNCT", ")"), ("PUNCT", ","), ("PUNCT", ";"))
        or is_word(tokens, next_idx, *_PREFIX_END_WORDS)
        or _implicit_select_alias(tokens, idx, next_idx)
    ):
        return None
    return lhs_ref, rhs_open, rhs_close, next_idx, guarded


def split_compound_branches(tokens: list[Token]) -> list[list[Token]]:
    branches: list[list[Token]] = []
    start = 0
    depth = 0
    pos = 0
    end = len(tokens)
    while pos < end:
        if is_punct(tokens, pos, "("):
            depth += 1
        elif is_punct(tokens, pos, ")"):
            depth = max(0, depth - 1)
        elif depth == 0 and is_word(tokens, pos, "UNION", "INTERSECT", "EXCEPT"):
            if pos > start:
                branches.append(tokens[start:pos])
            pos += 1
            if is_word(tokens, pos, "ALL"):
                pos += 1
            start = pos
            continue
        pos += 1
    if start < end:
        branches.append(tokens[start:end])
    return branches


def _names_grouping_sets(clause: list[Token]) -> bool:
    return any(
        (is_word(clause, idx, "ROLLUP", "CUBE") and is_punct(clause, idx + 1, "("))
        or (is_word(clause, idx, "GROUPING") and is_word(clause, idx + 1, "SETS"))
        or (is_word(clause, idx, "WITH") and is_word(clause, idx + 1, "ROLLUP", "CUBE"))
        for idx in range(len(clause))
    )


def has_total_row(tokens: list[Token]) -> bool:
    """Return True if a branch of the query groups by ROLLUP, CUBE or GROUPING SETS."""
    branches = split_compound_branches(unwrap_parens(tokens))
    if len(branches) > 1:
        return any(has_total_row(branch) for branch in branches)
    return any(
        _names_grouping_sets(clause)
        for branch in branches
        for clause in extract_clause_slices(branch, frozenset({"GROUP"}))
    )


def extract_select_target(branch: list[Token]) -> ColumnRef | str | None:
    unwrapped = unwrap_parens(branch)
    if not is_word(unwrapped, 0, "SELECT"):
        return None
    pos = 1
    if is_word(unwrapped, pos, "DISTINCT", "ALL"):
        pos += 1
    proj: list[Token] = []
    depth = 0
    while pos < len(unwrapped):
        tok = unwrapped[pos]
        if tok == ("PUNCT", "("):
            depth += 1
        elif tok == ("PUNCT", ")"):
            depth = max(0, depth - 1)
        elif depth == 0:
            if tok == ("PUNCT", ","):
                return None
            if tok == ("PUNCT", ";") or is_word(unwrapped, pos, "FROM", *FROM_STOP_KEYWORDS):
                break
        proj.append(tok)
        pos += 1
    if not proj:
        return None
    if len(proj) >= 3 and is_word(proj, len(proj) - 2, "AS") and proj[-1][0] in ("WORD", "IDENT"):
        proj = proj[:-2]
    elif (
        len(proj) >= 2
        and proj[-1][0] in ("WORD", "IDENT")
        and not is_punct(proj, len(proj) - 2, ".")
        and (proj[-1][0] == "IDENT" or proj[-1][1].upper() not in NON_ALIAS_KEYWORDS)
        and (proj[-2][0] in ("WORD", "IDENT", "STR", "NUM") or is_punct(proj, len(proj) - 2, ")"))
    ):
        proj = proj[:-1]
    return non_null_select_target(proj) or parse_bare_column_ref(proj)


def extract_subquery_branches_with(
    sub_tokens: list[Token],
    outer_ctes: dict[str, JoinNode],
    *,
    analyze_fn: AnalyzeFn,
    parse_with_fn: ParseWithFn,
) -> list[tuple[JoinNode, ColumnRef | str | None]]:
    unwrapped = unwrap_parens(sub_tokens)
    ctes, pos, _, _ = parse_with_fn(unwrapped, outer_ctes)
    branches = split_compound_branches(unwrapped[pos:])
    result: list[tuple[JoinNode, ColumnRef | str | None]] = []
    for branch in branches:
        branch_unwrapped = unwrap_parens(branch)
        if is_word(branch_unwrapped, 0, "WITH"):
            result.extend(
                extract_subquery_branches_with(
                    branch_unwrapped,
                    ctes,
                    analyze_fn=analyze_fn,
                    parse_with_fn=parse_with_fn,
                )
            )
            continue
        branch_analysis = analyze_fn(branch_unwrapped, ctes)
        target = extract_select_target(branch_unwrapped)
        node = branch_analysis.outer
        node = replace(
            node,
            total_row=node.total_row or has_total_row(branch_unwrapped),
            where_not_null=not_null_filtered_refs(branch_unwrapped),
        )
        result.append((node, target))
    return result


def collect_not_in_sites_with(
    tokens: list[Token],
    outer_ctes: dict[str, JoinNode] | None,
    *,
    analyze_fn: AnalyzeFn,
    parse_with_fn: ParseWithFn,
    enclosing: tuple[JoinNode, ...] = (),
) -> list[NotInSite]:
    collect = partial(collect_not_in_sites_with, analyze_fn=analyze_fn, parse_with_fn=parse_with_fn)
    unwrapped = unwrap_parens(tokens)
    ctes, pos, _, cte_bodies = parse_with_fn(unwrapped, outer_ctes)
    sites: list[NotInSite] = []
    for body_tokens, body_ctes in cte_bodies:
        sites.extend(collect(body_tokens, body_ctes, enclosing=enclosing))

    for branch in split_compound_branches(unwrapped[pos:]):
        branch_unwrapped = unwrap_parens(branch)
        if is_word(branch_unwrapped, 0, "WITH"):
            sites.extend(collect(branch_unwrapped, ctes, enclosing=enclosing))
            continue
        where_refs = not_null_filtered_refs(branch_unwrapped)
        where_spans = where_conjunct_spans(branch_unwrapped) if where_refs else ()
        before_grouping = analyze_fn(branch_unwrapped, ctes).outer
        after_grouping = replace(
            before_grouping, total_row=before_grouping.total_row or has_total_row(branch_unwrapped)
        )
        idx = 0
        end = len(branch_unwrapped)
        while idx < end:
            node = before_grouping if runs_before_grouping(branch_unwrapped, idx) else after_grouping
            match = match_not_in(branch_unwrapped, idx)
            if match is not None:
                lhs_ref, rhs_open, rhs_close, next_idx = match
                sub_tokens = branch_unwrapped[rhs_open + 1 : rhs_close]
                if is_subquery_tokens(sub_tokens):
                    inner_branches = extract_subquery_branches_with(
                        sub_tokens,
                        ctes,
                        analyze_fn=analyze_fn,
                        parse_with_fn=parse_with_fn,
                    )
                    sites.append(
                        NotInSite(
                            outer_node=node,
                            lhs_ref=lhs_ref,
                            inner_branches=tuple(inner_branches),
                            enclosing=enclosing,
                            lhs_guarded=not_in_lhs_guarded(branch_unwrapped, idx),
                            outer_where_not_null=where_refs if any(
                                next_idx == stop and (
                                    (start < idx and is_word(branch_unwrapped, idx, "NOT")
                                     and is_word(branch_unwrapped, idx + 1, "IN")
                                     and parse_bare_column_ref(branch_unwrapped[start:idx]) is not None)
                                    or (start == idx and not not_in_lhs_guarded(branch_unwrapped, idx)
                                        and is_word(branch_unwrapped, idx, "NOT"))
                                )
                                for start, stop in where_spans
                            ) else (),
                        )
                    )
                    sites.extend(collect(sub_tokens, ctes, enclosing=(node, *enclosing)))
                    idx = next_idx
                    continue
            if is_punct(branch_unwrapped, idx, "("):
                close_idx = find_matching_paren(branch_unwrapped, idx)
                inner_tokens = branch_unwrapped[idx + 1 : close_idx]
                if is_subquery_tokens(inner_tokens):
                    sites.extend(collect(inner_tokens, ctes, enclosing=(node, *enclosing)))
                    idx = close_idx + 1
                    continue
            idx += 1
    return sites


def format_ref(ref: ColumnRef | str | None) -> str:
    if ref is None:
        return "<expression>"
    if isinstance(ref, str):
        return ref
    qual, col = ref
    return f"{qual}.{col}" if qual is not None else col


def has_not_in_tokens(tokens: list[Token]) -> bool:
    if not any(is_word(tokens, idx, "IN", "ALL") and is_punct(tokens, idx + 1, "(") for idx in range(len(tokens))):
        return False
    try:
        return any(match_not_in(tokens, idx) is not None for idx in range(len(tokens)))
    except ValueError:
        # The scanner reports malformed negated membership rather than letting
        # the fast precheck raise outside its parse-error handling.
        return True
