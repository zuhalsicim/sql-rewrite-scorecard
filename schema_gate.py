"""Reject the Rule 1 rewrite unless both columns are schema NOT NULL, share a collation,
and neither column is null-extended by an outer join.

SCORECARD.md already gives the two base-table NULL counterexamples. `NOT IN` to `NOT EXISTS`
diverges when the subquery contains NULL (`L = [1, 2, 3]`, `R = [2, NULL]`)
and when the outer column is NULL even if the subquery column is NOT NULL
(`L = [NULL]`, `R = [2]`). A `NOT NULL` base-table column can still evaluate to `NULL`
when its table sits on the null-producing side of a `LEFT`, `RIGHT`, or `FULL OUTER JOIN`,
whether in the outer query or inside the `NOT IN` subquery.
In SQLite, rewriting `l.x NOT IN (SELECT y FROM r)` to
`NOT EXISTS (SELECT 1 FROM r WHERE r.y = l.x)` also swaps which column sits
on the left of `=`, so mismatched column collations (such as `BINARY` vs
`NOCASE`) can change query results even when both columns are `NOT NULL`.
This gate blocks those cases. It does not try to decide any other SQL rewrite.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_COLL_ENC = re.compile(r"-(?:8|16le|16be)$", re.IGNORECASE)
_TOKEN_RE = re.compile(
    r"""
    (?P<WS>\s+)
    | (?P<LCOMMENT>--[^\n]*)
    | (?P<BCOMMENT>/\*[\s\S]*?\*/)
    | (?P<STR>'(?:[^']|'')*')
    | (?P<DQUOTE>"(?:[^"]|"")*")
    | (?P<BQUOTE>`(?:[^`]|``)*`)
    | (?P<BRACKET>\[[^\]]*\])
    | (?P<WORD>[A-Za-z_][A-Za-z0-9_$]*)
    | (?P<PUNCT>[(),;.])
    | (?P<OTHER>.)
    """,
    re.VERBOSE,
)

_FROM_STOP_KEYWORDS = frozenset(
    {
        "WHERE",
        "GROUP",
        "HAVING",
        "WINDOW",
        "ORDER",
        "LIMIT",
        "UNION",
        "INTERSECT",
        "EXCEPT",
        "VALUES",
    }
)
_JOIN_START_KEYWORDS = frozenset(
    {"JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "NATURAL", "OUTER"}
)
_NON_ALIAS_KEYWORDS = (
    _FROM_STOP_KEYWORDS
    | _JOIN_START_KEYWORDS
    | frozenset({"ON", "USING", "SET", "INTO", "FOR", "FETCH", "OFFSET"})
)

_Token = tuple[str, str]
_SourceRef = tuple[str | None, str]


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: str


@dataclass(frozen=True)
class _JoinNode:
    sources: frozenset[_SourceRef]
    null_extended: frozenset[_SourceRef]


@dataclass(frozen=True)
class _QueryAnalysis:
    outer: _JoinNode
    not_in_subqueries: tuple[_JoinNode, ...]


def _validate_identifiers(table: str, column: str) -> None:
    if _IDENT.fullmatch(table) is None or _IDENT.fullmatch(column) is None:
        raise ValueError(f"Invalid identifier {table}.{column}")


def _notnull_flag(conn: sqlite3.Connection, table: str, column: str) -> int | None:
    _validate_identifiers(table, column)
    rows = conn.execute(
        'SELECT name, "notnull" FROM pragma_table_info(?)', (table,)
    ).fetchall()
    target = column.lower()
    for name, notnull in rows:
        if str(name).lower() == target:
            return int(notnull)
    return None


def _column_collation(conn: sqlite3.Connection, table: str, column: str) -> str | None:
    _validate_identifiers(table, column)
    plan = conn.execute(
        'EXPLAIN SELECT "' + column + '" = ? FROM "' + table + '"', ("",)
    ).fetchall()
    result_idx = next(
        (idx for idx, row in enumerate(plan) if row[1] == "ResultRow"), len(plan)
    )
    for row in reversed(plan[:result_idx]):
        if row[1] == "Eq":
            raw = row[5]
            if not raw:
                return "BINARY"
            return _COLL_ENC.sub("", str(raw)).upper()
    return None


def _tokenize_sql(sql: str) -> list[_Token]:
    tokens: list[_Token] = []
    for match in _TOKEN_RE.finditer(sql):
        kind = match.lastgroup
        if kind in ("WS", "LCOMMENT", "BCOMMENT") or kind is None:
            continue
        text = match.group()
        if kind == "DQUOTE":
            tokens.append(("IDENT", text[1:-1].replace('""', '"')))
        elif kind == "BQUOTE":
            tokens.append(("IDENT", text[1:-1].replace("``", "`")))
        elif kind == "BRACKET":
            tokens.append(("IDENT", text[1:-1]))
        else:
            tokens.append((kind, text))
    return tokens


def _is_word(tokens: list[_Token], idx: int, *words: str) -> bool:
    if idx >= len(tokens):
        return False
    kind, val = tokens[idx]
    return kind == "WORD" and val.upper() in words


def _is_punct(tokens: list[_Token], idx: int, ch: str) -> bool:
    return idx < len(tokens) and tokens[idx] == ("PUNCT", ch)


def _find_matching_paren(tokens: list[_Token], open_idx: int) -> int:
    depth = 0
    for idx in range(open_idx, len(tokens)):
        if tokens[idx] == ("PUNCT", "("):
            depth += 1
        elif tokens[idx] == ("PUNCT", ")"):
            depth -= 1
            if depth == 0:
                return idx
    raise ValueError("Unmatched parenthesis in SQL query.")


def _parse_optional_alias(tokens: list[_Token], idx: int) -> tuple[str | None, int]:
    if _is_word(tokens, idx, "AS"):
        if idx + 1 < len(tokens) and tokens[idx + 1][0] in ("WORD", "IDENT"):
            return tokens[idx + 1][1].lower(), idx + 2
        raise ValueError("Expected alias after AS.")
    if idx < len(tokens):
        kind, val = tokens[idx]
        if kind == "IDENT":
            return val.lower(), idx + 1
        if kind == "WORD" and val.upper() not in _NON_ALIAS_KEYWORDS:
            return val.lower(), idx + 1
    return None, idx


def _parse_join_op(tokens: list[_Token], idx: int) -> tuple[str | None, int]:
    if _is_punct(tokens, idx, ","):
        return "INNER", idx + 1
    pos = idx
    if _is_word(tokens, pos, "NATURAL"):
        pos += 1
    join_kind = "INNER"
    if _is_word(tokens, pos, "LEFT", "RIGHT", "FULL"):
        join_kind = tokens[pos][1].upper()
        pos += 1
        if _is_word(tokens, pos, "OUTER"):
            pos += 1
    elif _is_word(tokens, pos, "INNER", "CROSS"):
        pos += 1
    if _is_word(tokens, pos, "JOIN"):
        return join_kind, pos + 1
    return None, idx


def _skip_join_condition(tokens: list[_Token], idx: int, end: int) -> int:
    if idx < end and _is_word(tokens, idx, "USING"):
        if idx + 1 < end and _is_punct(tokens, idx + 1, "("):
            close_idx = _find_matching_paren(tokens, idx + 1)
            return close_idx + 1
        return idx + 1
    if idx < end and _is_word(tokens, idx, "ON"):
        pos = idx + 1
        depth = 0
        while pos < end:
            if _is_punct(tokens, pos, "("):
                depth += 1
            elif _is_punct(tokens, pos, ")"):
                if depth == 0:
                    break
                depth -= 1
            elif depth == 0:
                if _is_punct(tokens, pos, ";"):
                    break
                if _is_word(tokens, pos, *_FROM_STOP_KEYWORDS):
                    break
                next_op, _ = _parse_join_op(tokens, pos)
                if next_op is not None:
                    break
            pos += 1
        return pos
    return idx


def _unwrap_parens(tokens: list[_Token]) -> list[_Token]:
    while (
        len(tokens) >= 2
        and _is_punct(tokens, 0, "(")
        and _find_matching_paren(tokens, 0) == len(tokens) - 1
    ):
        tokens = tokens[1:-1]
    return tokens


def _is_subquery_tokens(tokens: list[_Token]) -> bool:
    unwrapped = _unwrap_parens(tokens)
    return bool(unwrapped) and _is_word(unwrapped, 0, "SELECT", "WITH")


def _collect_not_in_subqueries(
    tokens: list[_Token],
    start: int,
    end: int,
    ctes: dict[str, _JoinNode],
    not_in_subqueries: list[_JoinNode],
) -> None:
    pos = start
    while pos < end:
        if (
            pos + 2 < end
            and _is_word(tokens, pos, "NOT")
            and _is_word(tokens, pos + 1, "IN")
            and _is_punct(tokens, pos + 2, "(")
        ):
            close_idx = _find_matching_paren(tokens, pos + 2)
            sub_tokens = tokens[pos + 3 : close_idx]
            if _is_subquery_tokens(sub_tokens):
                sub_analysis = _analyze_query_tokens(sub_tokens, ctes)
                not_in_subqueries.append(sub_analysis.outer)
                pos = close_idx + 1
                continue
        pos += 1


def _parse_table_factor(
    tokens: list[_Token],
    idx: int,
    end: int,
    ctes: dict[str, _JoinNode],
    not_in_subqueries: list[_JoinNode],
) -> tuple[_JoinNode, int]:
    if idx >= end:
        raise ValueError("Expected table reference in FROM clause.")
    if _is_punct(tokens, idx, "("):
        close_idx = _find_matching_paren(tokens, idx)
        inner_tokens = tokens[idx + 1 : close_idx]
        if _is_subquery_tokens(inner_tokens):
            inner_analysis = _analyze_query_tokens(inner_tokens, ctes)
            not_in_subqueries.extend(inner_analysis.not_in_subqueries)
            alias, next_idx = _parse_optional_alias(tokens, close_idx + 1)
            extra: frozenset[_SourceRef] = (
                frozenset({(None, alias)}) if alias is not None else frozenset()
            )
            return _JoinNode(
                inner_analysis.outer.sources | extra,
                inner_analysis.outer.null_extended,
            ), next_idx
        node, _ = _parse_from_clause(
            tokens, idx + 1, close_idx, ctes, not_in_subqueries
        )
        return node, close_idx + 1

    kind, val = tokens[idx]
    if kind not in ("WORD", "IDENT"):
        raise ValueError(f"Unexpected token {val!r} in FROM clause.")
    pos = idx + 1
    table_name = val.lower()
    schema_qualified = False
    if (
        pos + 1 < end
        and _is_punct(tokens, pos, ".")
        and tokens[pos + 1][0] in ("WORD", "IDENT")
    ):
        table_name = tokens[pos + 1][1].lower()
        pos += 2
        schema_qualified = True
    alias, pos = _parse_optional_alias(tokens, pos)
    ref: _SourceRef = (table_name, alias or table_name)
    if not schema_qualified and table_name in ctes:
        cte_node = ctes[table_name]
        return _JoinNode(
            cte_node.sources | frozenset({ref}), cte_node.null_extended
        ), pos
    return _JoinNode(frozenset({ref}), frozenset()), pos


def _parse_from_clause(
    tokens: list[_Token],
    idx: int,
    end: int,
    ctes: dict[str, _JoinNode],
    not_in_subqueries: list[_JoinNode],
) -> tuple[_JoinNode, int]:
    node, pos = _parse_table_factor(tokens, idx, end, ctes, not_in_subqueries)
    while pos < end:
        if _is_punct(tokens, pos, ";") or _is_punct(tokens, pos, ")"):
            break
        if _is_word(tokens, pos, *_FROM_STOP_KEYWORDS):
            break
        join_kind, after_op = _parse_join_op(tokens, pos)
        if join_kind is None:
            break
        is_comma = _is_punct(tokens, pos, ",")
        right, pos = _parse_table_factor(tokens, after_op, end, ctes, not_in_subqueries)
        if not is_comma:
            cond_start = pos
            pos = _skip_join_condition(tokens, pos, end)
            if pos > cond_start:
                _collect_not_in_subqueries(
                    tokens, cond_start, pos, ctes, not_in_subqueries
                )
        sources = node.sources | right.sources
        if join_kind == "LEFT":
            null_extended = node.null_extended | right.sources
        elif join_kind == "RIGHT":
            null_extended = node.sources | right.null_extended
        elif join_kind == "FULL":
            null_extended = node.sources | right.sources
        else:
            null_extended = node.null_extended | right.null_extended
        node = _JoinNode(sources, null_extended)
    return node, pos


def _analyze_query_tokens(
    tokens: list[_Token],
    outer_ctes: dict[str, _JoinNode] | None = None,
) -> _QueryAnalysis:
    tokens = _unwrap_parens(tokens)
    ctes: dict[str, _JoinNode] = dict(outer_ctes) if outer_ctes is not None else {}
    sources: set[_SourceRef] = set()
    null_extended: set[_SourceRef] = set()
    not_in_subqueries: list[_JoinNode] = []
    pos = 0
    end = len(tokens)

    if _is_word(tokens, pos, "WITH"):
        pos += 1
        if _is_word(tokens, pos, "RECURSIVE"):
            pos += 1
        while pos < end:
            if tokens[pos][0] not in ("WORD", "IDENT"):
                break
            cte_name = tokens[pos][1].lower()
            pos += 1
            if _is_punct(tokens, pos, "("):
                pos = _find_matching_paren(tokens, pos) + 1
            if not _is_word(tokens, pos, "AS"):
                break
            pos += 1
            if _is_word(tokens, pos, "NOT"):
                pos += 1
            if _is_word(tokens, pos, "MATERIALIZED"):
                pos += 1
            if not _is_punct(tokens, pos, "("):
                raise ValueError("Expected parenthesized CTE query.")
            close_idx = _find_matching_paren(tokens, pos)
            cte_analysis = _analyze_query_tokens(tokens[pos + 1 : close_idx], ctes)
            ctes[cte_name] = cte_analysis.outer
            not_in_subqueries.extend(cte_analysis.not_in_subqueries)
            pos = close_idx + 1
            if _is_punct(tokens, pos, ","):
                pos += 1
                continue
            break

    depth = 0
    expect_compound_branch = True
    while pos < end:
        if depth == 0 and expect_compound_branch and _is_punct(tokens, pos, "("):
            close_idx = _find_matching_paren(tokens, pos)
            branch_tokens = tokens[pos + 1 : close_idx]
            if _is_subquery_tokens(branch_tokens):
                branch = _analyze_query_tokens(branch_tokens, ctes)
                sources.update(branch.outer.sources)
                null_extended.update(branch.outer.null_extended)
                not_in_subqueries.extend(branch.not_in_subqueries)
                pos = close_idx + 1
                expect_compound_branch = False
                continue
        if depth == 0 and _is_word(tokens, pos, "UNION", "INTERSECT", "EXCEPT"):
            pos += 1
            if _is_word(tokens, pos, "ALL"):
                pos += 1
            expect_compound_branch = True
            continue
        if depth == 0:
            expect_compound_branch = False
        if (
            pos + 2 < end
            and _is_word(tokens, pos, "NOT")
            and _is_word(tokens, pos + 1, "IN")
            and _is_punct(tokens, pos + 2, "(")
        ):
            close_idx = _find_matching_paren(tokens, pos + 2)
            sub_tokens = tokens[pos + 3 : close_idx]
            if _is_subquery_tokens(sub_tokens):
                sub_analysis = _analyze_query_tokens(sub_tokens, ctes)
                not_in_subqueries.append(sub_analysis.outer)
                pos = close_idx + 1
                continue
        if _is_punct(tokens, pos, "("):
            depth += 1
            pos += 1
            continue
        if _is_punct(tokens, pos, ")"):
            depth = max(0, depth - 1)
            pos += 1
            continue
        if depth == 0 and _is_word(tokens, pos, "FROM"):
            from_node, pos = _parse_from_clause(
                tokens, pos + 1, end, ctes, not_in_subqueries
            )
            sources.update(from_node.sources)
            null_extended.update(from_node.null_extended)
            continue
        pos += 1

    return _QueryAnalysis(
        _JoinNode(frozenset(sources), frozenset(null_extended)),
        tuple(not_in_subqueries),
    )


def _matches_source(ref: _SourceRef, table_key: str, alias_key: str | None) -> bool:
    tbl, als = ref
    if alias_key is not None:
        return als == alias_key and (tbl is None or tbl == table_key)
    return tbl == table_key or als == table_key


def _check_query_outer_join(
    query: str,
    outer_table: str,
    outer_column: str,
    inner_table: str,
    inner_column: str,
    *,
    outer_alias: str | None = None,
    inner_alias: str | None = None,
) -> GateDecision | None:
    """Return a blocking GateDecision if either the outer or inner column can be null-extended."""
    if outer_alias is not None and _IDENT.fullmatch(outer_alias) is None:
        raise ValueError(f"Invalid identifier {outer_alias}")
    if inner_alias is not None and _IDENT.fullmatch(inner_alias) is None:
        raise ValueError(f"Invalid identifier {inner_alias}")
    try:
        tokens = _tokenize_sql(query)
        analysis = _analyze_query_tokens(tokens)
    except ValueError as exc:
        return GateDecision(
            False,
            f"Blocked: could not parse query FROM clause to verify outer-join nullability ({exc}).",
        )

    outer_table_key = outer_table.lower()
    outer_alias_key = outer_alias.lower() if outer_alias is not None else None
    outer_label = (
        f"{outer_alias}.{outer_column}"
        if outer_alias is not None
        else f"{outer_table}.{outer_column}"
    )

    if not any(
        _matches_source(ref, outer_table_key, outer_alias_key)
        for ref in analysis.outer.sources
    ):
        return GateDecision(
            False,
            f"Blocked: could not locate {outer_alias or outer_table} in query FROM clause "
            "to verify outer-join nullability.",
        )
    if any(
        _matches_source(ref, outer_table_key, outer_alias_key)
        for ref in analysis.outer.null_extended
    ):
        return GateDecision(
            False,
            f"Blocked: {outer_label} can be null-extended by an outer join; "
            "NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )

    inner_table_key = inner_table.lower()
    inner_alias_key = inner_alias.lower() if inner_alias is not None else None
    inner_label = (
        f"{inner_alias}.{inner_column}"
        if inner_alias is not None
        else f"{inner_table}.{inner_column}"
    )

    if not analysis.not_in_subqueries:
        return GateDecision(
            False,
            "Blocked: could not locate a NOT IN subquery in query "
            f"to verify outer-join nullability for {inner_alias or inner_table}.",
        )
    matching_subqueries = [
        sub
        for sub in analysis.not_in_subqueries
        if any(
            _matches_source(ref, inner_table_key, inner_alias_key)
            for ref in sub.sources
        )
    ]
    if not matching_subqueries:
        return GateDecision(
            False,
            f"Blocked: could not locate {inner_alias or inner_table} in query NOT IN subquery "
            "FROM clause to verify outer-join nullability.",
        )
    if any(
        any(
            _matches_source(ref, inner_table_key, inner_alias_key)
            for ref in sub.null_extended
        )
        for sub in matching_subqueries
    ):
        return GateDecision(
            False,
            f"Blocked: {inner_label} can be null-extended by an outer join in the NOT IN subquery; "
            "NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    return None


def allow_not_in_to_not_exists(
    conn: sqlite3.Connection,
    outer_table: str,
    outer_column: str,
    inner_table: str,
    inner_column: str,
    *,
    query: str | None = None,
    outer_alias: str | None = None,
    outer_null_extended: bool = False,
    inner_alias: str | None = None,
    inner_null_extended: bool = False,
) -> GateDecision:
    """Allow `NOT IN` to `NOT EXISTS` only when both columns are NOT NULL, share a collation,
    and neither column is null-extended by an outer join.
    """
    missing: list[str] = []
    nullable: list[str] = []
    for table, column in ((outer_table, outer_column), (inner_table, inner_column)):
        flag = _notnull_flag(conn, table, column)
        qualified = f"{table}.{column}"
        if flag is None:
            missing.append(qualified)
        elif flag != 1:
            nullable.append(qualified)
    if missing:
        return GateDecision(
            False, "Blocked: missing column " + ", ".join(missing) + "."
        )
    if nullable:
        return GateDecision(
            False,
            "Blocked: "
            + ", ".join(nullable)
            + " is nullable; NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    if outer_null_extended:
        target_label = (
            f"{outer_alias}.{outer_column}"
            if outer_alias is not None
            else f"{outer_table}.{outer_column}"
        )
        return GateDecision(
            False,
            f"Blocked: {target_label} can be null-extended by an outer join; "
            "NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    if inner_null_extended:
        inner_label = (
            f"{inner_alias}.{inner_column}"
            if inner_alias is not None
            else f"{inner_table}.{inner_column}"
        )
        return GateDecision(
            False,
            f"Blocked: {inner_label} can be null-extended by an outer join in the NOT IN subquery; "
            "NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    if query is not None:
        outer_join_block = _check_query_outer_join(
            query,
            outer_table,
            outer_column,
            inner_table,
            inner_column,
            outer_alias=outer_alias,
            inner_alias=inner_alias,
        )
        if outer_join_block is not None:
            return outer_join_block
    outer_collation = _column_collation(conn, outer_table, outer_column)
    inner_collation = _column_collation(conn, inner_table, inner_column)
    if outer_collation is None or inner_collation is None:
        return GateDecision(
            False,
            "Blocked: could not determine column collation for comparison safety check.",
        )
    if outer_collation != inner_collation:
        return GateDecision(
            False,
            f"Blocked: collation mismatch ({outer_table}.{outer_column} is {outer_collation}, "
            f"{inner_table}.{inner_column} is {inner_collation}); "
            "NOT IN and NOT EXISTS apply different collation precedence.",
        )
    if query is not None:
        return GateDecision(
            True,
            "Allowed: both columns are NOT NULL, share a collation, "
            "and neither column is null-extended by an outer join.",
        )
    return GateDecision(
        True,
        "Allowed: both columns are NOT NULL with matching collation "
        "(pass query, outer_null_extended, or inner_null_extended to verify outer-join nullability).",
    )
