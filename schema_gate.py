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

import argparse
import json
import os
import re
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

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
_JOIN_START_KEYWORDS = frozenset({"JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "NATURAL", "OUTER"})
_NON_ALIAS_KEYWORDS = (
    _FROM_STOP_KEYWORDS | _JOIN_START_KEYWORDS | frozenset({"ON", "USING", "SET", "INTO", "FOR", "FETCH", "OFFSET"})
)
_LHS_BOUNDARY_WORDS = frozenset(
    {
        "WHERE",
        "AND",
        "OR",
        "NOT",
        "ON",
        "HAVING",
        "WHEN",
        "THEN",
        "ELSE",
        "CASE",
        "SELECT",
        "DISTINCT",
        "ALL",
    }
)
_LITERAL_KEYWORDS = frozenset(
    {
        "NULL",
        "TRUE",
        "FALSE",
        "CURRENT_DATE",
        "CURRENT_TIME",
        "CURRENT_TIMESTAMP",
    }
)
_FORBIDDEN_SCHEMA_ACTIONS = frozenset(
    {
        sqlite3.SQLITE_ATTACH,
        sqlite3.SQLITE_DETACH,
        sqlite3.SQLITE_PRAGMA,
    }
)

_Token = tuple[str, str]
_SourceRef = tuple[str | None, str]
_ColumnRef = tuple[str | None, str]


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: str


@dataclass(frozen=True)
class QueryFinding:
    source: str
    statement_index: int
    line: int
    outer_column: str
    inner_column: str
    allowed: bool
    reason: str
    query: str

    def to_dict(self) -> dict[str, object]:
        return {
            "source": self.source,
            "statement_index": self.statement_index,
            "line": self.line,
            "outer_column": self.outer_column,
            "inner_column": self.inner_column,
            "allowed": self.allowed,
            "reason": self.reason,
            "query": self.query,
        }


@dataclass(frozen=True)
class ScanReport:
    findings: tuple[QueryFinding, ...]

    @property
    def checked_count(self) -> int:
        return len(self.findings)

    @property
    def blocked_count(self) -> int:
        return sum(1 for item in self.findings if not item.allowed)

    @property
    def passed(self) -> bool:
        return self.blocked_count == 0

    @property
    def status(self) -> str:
        return "passed" if self.passed else "blocked"

    @property
    def summary(self) -> str:
        allowed_count = self.checked_count - self.blocked_count
        noun = "subquery" if self.checked_count == 1 else "subqueries"
        return f"Checked {self.checked_count} NOT IN {noun}: {allowed_count} allowed, {self.blocked_count} blocked."

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "passed": self.passed,
            "checked_count": self.checked_count,
            "blocked_count": self.blocked_count,
            "summary": self.summary,
            "findings": [item.to_dict() for item in self.findings],
        }


@dataclass(frozen=True)
class _JoinNode:
    sources: frozenset[_SourceRef]
    null_extended: frozenset[_SourceRef]


@dataclass(frozen=True)
class _QueryAnalysis:
    outer: _JoinNode
    not_in_subqueries: tuple[_JoinNode, ...]


@dataclass(frozen=True)
class _NotInSite:
    outer_node: _JoinNode
    lhs_ref: _ColumnRef | None
    inner_branches: tuple[tuple[_JoinNode, _ColumnRef | None], ...]


def _validate_identifiers(table: str, column: str) -> None:
    if _IDENT.fullmatch(table) is None or _IDENT.fullmatch(column) is None:
        raise ValueError(f"Invalid identifier {table}.{column}")


def _notnull_flag(conn: sqlite3.Connection, table: str, column: str) -> int | None:
    _validate_identifiers(table, column)
    rows = conn.execute('SELECT name, "notnull" FROM pragma_table_info(?)', (table,)).fetchall()
    target = column.lower()
    for name, notnull in rows:
        if str(name).lower() == target:
            return int(notnull)
    return None


def _column_collation(conn: sqlite3.Connection, table: str, column: str) -> str | None:
    _validate_identifiers(table, column)
    plan = conn.execute('EXPLAIN SELECT "' + column + '" = ? FROM "' + table + '"', ("",)).fetchall()
    result_idx = next((idx for idx, row in enumerate(plan) if row[1] == "ResultRow"), len(plan))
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
    while len(tokens) >= 2 and _is_punct(tokens, 0, "(") and _find_matching_paren(tokens, 0) == len(tokens) - 1:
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
            extra: frozenset[_SourceRef] = frozenset({(None, alias)}) if alias is not None else frozenset()
            return _JoinNode(
                inner_analysis.outer.sources | extra,
                inner_analysis.outer.null_extended,
            ), next_idx
        node, _ = _parse_from_clause(tokens, idx + 1, close_idx, ctes, not_in_subqueries)
        return node, close_idx + 1

    kind, val = tokens[idx]
    if kind not in ("WORD", "IDENT"):
        raise ValueError(f"Unexpected token {val!r} in FROM clause.")
    pos = idx + 1
    table_name = val.lower()
    schema_qualified = False
    if pos + 1 < end and _is_punct(tokens, pos, ".") and tokens[pos + 1][0] in ("WORD", "IDENT"):
        table_name = tokens[pos + 1][1].lower()
        pos += 2
        schema_qualified = True
    alias, pos = _parse_optional_alias(tokens, pos)
    ref: _SourceRef = (table_name, alias or table_name)
    if not schema_qualified and table_name in ctes:
        cte_node = ctes[table_name]
        return _JoinNode(cte_node.sources | frozenset({ref}), cte_node.null_extended), pos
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
        node = _JoinNode(sources, null_extended)
    return node, pos


def _parse_with_clauses(
    tokens: list[_Token],
    outer_ctes: dict[str, _JoinNode] | None,
) -> tuple[
    dict[str, _JoinNode],
    int,
    list[_JoinNode],
    list[tuple[list[_Token], dict[str, _JoinNode]]],
]:
    ctes: dict[str, _JoinNode] = dict(outer_ctes) if outer_ctes is not None else {}
    cte_subqueries: list[_JoinNode] = []
    cte_bodies: list[tuple[list[_Token], dict[str, _JoinNode]]] = []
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
            body_tokens = tokens[pos + 1 : close_idx]
            cte_bodies.append((body_tokens, dict(ctes)))
            cte_analysis = _analyze_query_tokens(body_tokens, ctes)
            ctes[cte_name] = cte_analysis.outer
            cte_subqueries.extend(cte_analysis.not_in_subqueries)
            pos = close_idx + 1
            if _is_punct(tokens, pos, ","):
                pos += 1
                continue
            break

    return ctes, pos, cte_subqueries, cte_bodies


def _analyze_query_tokens(
    tokens: list[_Token],
    outer_ctes: dict[str, _JoinNode] | None = None,
) -> _QueryAnalysis:
    tokens = _unwrap_parens(tokens)
    ctes, pos, cte_subqueries, _ = _parse_with_clauses(tokens, outer_ctes)
    sources: set[_SourceRef] = set()
    null_extended: set[_SourceRef] = set()
    not_in_subqueries: list[_JoinNode] = list(cte_subqueries)
    end = len(tokens)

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
            from_node, pos = _parse_from_clause(tokens, pos + 1, end, ctes, not_in_subqueries)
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
    outer_label = f"{outer_alias}.{outer_column}" if outer_alias is not None else f"{outer_table}.{outer_column}"

    if not any(_matches_source(ref, outer_table_key, outer_alias_key) for ref in analysis.outer.sources):
        return GateDecision(
            False,
            f"Blocked: could not locate {outer_alias or outer_table} in query FROM clause "
            "to verify outer-join nullability.",
        )
    if any(_matches_source(ref, outer_table_key, outer_alias_key) for ref in analysis.outer.null_extended):
        return GateDecision(
            False,
            f"Blocked: {outer_label} can be null-extended by an outer join; "
            "NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )

    inner_table_key = inner_table.lower()
    inner_alias_key = inner_alias.lower() if inner_alias is not None else None
    inner_label = f"{inner_alias}.{inner_column}" if inner_alias is not None else f"{inner_table}.{inner_column}"

    if not analysis.not_in_subqueries:
        return GateDecision(
            False,
            "Blocked: could not locate a NOT IN subquery in query "
            f"to verify outer-join nullability for {inner_alias or inner_table}.",
        )
    matching_subqueries = [
        sub
        for sub in analysis.not_in_subqueries
        if any(_matches_source(ref, inner_table_key, inner_alias_key) for ref in sub.sources)
    ]
    if not matching_subqueries:
        return GateDecision(
            False,
            f"Blocked: could not locate {inner_alias or inner_table} in query NOT IN subquery "
            "FROM clause to verify outer-join nullability.",
        )
    if any(
        any(_matches_source(ref, inner_table_key, inner_alias_key) for ref in sub.null_extended)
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
        return GateDecision(False, "Blocked: missing column " + ", ".join(missing) + ".")
    if nullable:
        return GateDecision(
            False,
            "Blocked: "
            + ", ".join(nullable)
            + " is nullable; NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    if outer_null_extended:
        target_label = f"{outer_alias}.{outer_column}" if outer_alias is not None else f"{outer_table}.{outer_column}"
        return GateDecision(
            False,
            f"Blocked: {target_label} can be null-extended by an outer join; "
            "NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    if inner_null_extended:
        inner_label = f"{inner_alias}.{inner_column}" if inner_alias is not None else f"{inner_table}.{inner_column}"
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


def _split_sql_statements(sql: str) -> list[tuple[int, str]]:
    """Split SQL text on top-level semicolons outside quotes and comments."""
    statements: list[tuple[int, str]] = []
    stmt_start: int | None = None
    stmt_end = 0
    for match in _TOKEN_RE.finditer(sql):
        kind = match.lastgroup
        if kind in ("WS", "LCOMMENT", "BCOMMENT") or kind is None:
            continue
        if kind == "PUNCT" and match.group() == ";":
            if stmt_start is not None:
                line = sql.count("\n", 0, stmt_start) + 1
                statements.append((line, sql[stmt_start:stmt_end].strip()))
                stmt_start = None
            continue
        if stmt_start is None:
            stmt_start = match.start()
        stmt_end = match.end()
    if stmt_start is not None:
        line = sql.count("\n", 0, stmt_start) + 1
        statements.append((line, sql[stmt_start:stmt_end].strip()))
    return statements


def _schema_authorizer(
    action: int,
    _arg1: str | None,
    _arg2: str | None,
    _db_name: str | None,
    _trigger_name: str | None,
) -> int:
    if action in _FORBIDDEN_SCHEMA_ACTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def load_schema_connection(schema_path: Path) -> sqlite3.Connection:
    """Load SQL DDL statements from a file into an isolated in-memory SQLite database."""
    if not schema_path.is_file():
        raise ValueError(f"Schema file not found: {schema_path}")
    schema_sql = schema_path.read_text(encoding="utf-8")
    statements = _split_sql_statements(schema_sql)
    conn = sqlite3.connect(":memory:")
    conn.set_authorizer(_schema_authorizer)
    try:
        for line, stmt in statements:
            try:
                conn.execute(stmt)
            except sqlite3.Error as exc:
                raise ValueError(f"Failed to load schema statement in {schema_path} at line {line}: {exc}") from exc
    except (sqlite3.Error, ValueError):
        conn.close()
        raise
    conn.set_authorizer(None)
    return conn


def _load_schema_catalog(
    conn: sqlite3.Connection,
) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    tables: dict[str, str] = {}
    columns: dict[str, dict[str, str]] = {}
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall()
    for (raw_table,) in rows:
        table_name = str(raw_table)
        table_key = table_name.lower()
        tables[table_key] = table_name
        col_map: dict[str, str] = {}
        for col_row in conn.execute("SELECT name FROM pragma_table_info(?)", (table_name,)).fetchall():
            col_name = str(col_row[0])
            col_map[col_name.lower()] = col_name
        columns[table_key] = col_map
    return tables, columns


def _is_column_token(token: _Token) -> bool:
    kind, val = token
    if kind == "IDENT":
        return True
    return kind == "WORD" and val.upper() not in _LITERAL_KEYWORDS


def _parse_bare_column_ref(tokens: list[_Token]) -> _ColumnRef | None:
    unwrapped = _unwrap_parens(tokens)
    if len(unwrapped) == 1 and _is_column_token(unwrapped[0]):
        return None, unwrapped[0][1]
    if (
        len(unwrapped) == 3
        and unwrapped[0][0] in ("WORD", "IDENT")
        and _is_punct(unwrapped, 1, ".")
        and _is_column_token(unwrapped[2])
    ):
        return unwrapped[0][1], unwrapped[2][1]
    if (
        len(unwrapped) == 5
        and unwrapped[0][0] in ("WORD", "IDENT")
        and _is_punct(unwrapped, 1, ".")
        and unwrapped[2][0] in ("WORD", "IDENT")
        and _is_punct(unwrapped, 3, ".")
        and _is_column_token(unwrapped[4])
    ):
        return unwrapped[2][1], unwrapped[4][1]
    return None


def _is_lhs_boundary(tokens: list[_Token], idx: int) -> bool:
    if idx < 0:
        return True
    if _is_punct(tokens, idx, "(") or _is_punct(tokens, idx, ","):
        return True
    return _is_word(tokens, idx, *_LHS_BOUNDARY_WORDS)


def _find_matching_open_paren(tokens: list[_Token], close_idx: int) -> int | None:
    depth = 0
    for idx in range(close_idx, -1, -1):
        if _is_punct(tokens, idx, ")"):
            depth += 1
        elif _is_punct(tokens, idx, "("):
            depth -= 1
            if depth == 0:
                return idx
    return None


def _extract_lhs_column_ref(tokens: list[_Token], not_pos: int) -> _ColumnRef | None:
    end = not_pos - 1
    if end < 0:
        return None
    if _is_punct(tokens, end, ")"):
        open_idx = _find_matching_open_paren(tokens, end)
        if open_idx is None or not _is_lhs_boundary(tokens, open_idx - 1):
            return None
        return _parse_bare_column_ref(tokens[open_idx + 1 : end])
    if not _is_column_token(tokens[end]):
        return None
    start = end
    if start >= 2 and _is_punct(tokens, start - 1, ".") and tokens[start - 2][0] in ("WORD", "IDENT"):
        start -= 2
        if start >= 2 and _is_punct(tokens, start - 1, ".") and tokens[start - 2][0] in ("WORD", "IDENT"):
            start -= 2
    if not _is_lhs_boundary(tokens, start - 1):
        return None
    return _parse_bare_column_ref(tokens[start : end + 1])


def _split_compound_branches(tokens: list[_Token]) -> list[list[_Token]]:
    branches: list[list[_Token]] = []
    start = 0
    depth = 0
    pos = 0
    end = len(tokens)
    while pos < end:
        if _is_punct(tokens, pos, "("):
            depth += 1
        elif _is_punct(tokens, pos, ")"):
            depth = max(0, depth - 1)
        elif depth == 0 and _is_word(tokens, pos, "UNION", "INTERSECT", "EXCEPT"):
            if pos > start:
                branches.append(tokens[start:pos])
            pos += 1
            if _is_word(tokens, pos, "ALL"):
                pos += 1
            start = pos
            continue
        pos += 1
    if start < end:
        branches.append(tokens[start:end])
    return branches


def _extract_select_target(branch: list[_Token]) -> _ColumnRef | None:
    unwrapped = _unwrap_parens(branch)
    if not _is_word(unwrapped, 0, "SELECT"):
        return None
    pos = 1
    if _is_word(unwrapped, pos, "DISTINCT", "ALL"):
        pos += 1
    proj: list[_Token] = []
    depth = 0
    while pos < len(unwrapped):
        tok = unwrapped[pos]
        if tok == ("PUNCT", "("):
            depth += 1
        elif tok == ("PUNCT", ")"):
            depth = max(0, depth - 1)
        elif depth == 0:
            if tok == ("PUNCT", ",") or tok == ("PUNCT", ";"):
                if tok == ("PUNCT", ","):
                    return None
                break
            if _is_word(unwrapped, pos, "FROM", *_FROM_STOP_KEYWORDS):
                break
        proj.append(tok)
        pos += 1
    if not proj:
        return None
    if len(proj) >= 3 and _is_word(proj, len(proj) - 2, "AS") and proj[-1][0] in ("WORD", "IDENT"):
        proj = proj[:-2]
    elif (
        len(proj) >= 2
        and proj[-1][0] in ("WORD", "IDENT")
        and not _is_punct(proj, len(proj) - 2, ".")
        and (proj[-1][0] == "IDENT" or proj[-1][1].upper() not in _NON_ALIAS_KEYWORDS)
        and (proj[-2][0] in ("WORD", "IDENT", "STR") or _is_punct(proj, len(proj) - 2, ")"))
    ):
        proj = proj[:-1]
    return _parse_bare_column_ref(proj)


def _extract_subquery_branches(
    sub_tokens: list[_Token],
    outer_ctes: dict[str, _JoinNode],
) -> list[tuple[_JoinNode, _ColumnRef | None]]:
    unwrapped = _unwrap_parens(sub_tokens)
    ctes, pos, _, _ = _parse_with_clauses(unwrapped, outer_ctes)
    branches = _split_compound_branches(unwrapped[pos:])
    result: list[tuple[_JoinNode, _ColumnRef | None]] = []
    for branch in branches:
        branch_unwrapped = _unwrap_parens(branch)
        if _is_word(branch_unwrapped, 0, "WITH"):
            result.extend(_extract_subquery_branches(branch_unwrapped, ctes))
            continue
        branch_analysis = _analyze_query_tokens(branch_unwrapped, ctes)
        target = _extract_select_target(branch_unwrapped)
        result.append((branch_analysis.outer, target))
    return result


def _collect_not_in_sites(
    tokens: list[_Token],
    outer_ctes: dict[str, _JoinNode] | None = None,
) -> list[_NotInSite]:
    unwrapped = _unwrap_parens(tokens)
    ctes, pos, _, cte_bodies = _parse_with_clauses(unwrapped, outer_ctes)
    sites: list[_NotInSite] = []
    for body_tokens, body_ctes in cte_bodies:
        sites.extend(_collect_not_in_sites(body_tokens, body_ctes))

    for branch in _split_compound_branches(unwrapped[pos:]):
        branch_unwrapped = _unwrap_parens(branch)
        if _is_word(branch_unwrapped, 0, "WITH"):
            sites.extend(_collect_not_in_sites(branch_unwrapped, ctes))
            continue
        branch_analysis = _analyze_query_tokens(branch_unwrapped, ctes)
        idx = 0
        end = len(branch_unwrapped)
        while idx < end:
            if (
                idx + 2 < end
                and _is_word(branch_unwrapped, idx, "NOT")
                and _is_word(branch_unwrapped, idx + 1, "IN")
                and _is_punct(branch_unwrapped, idx + 2, "(")
            ):
                close_idx = _find_matching_paren(branch_unwrapped, idx + 2)
                sub_tokens = branch_unwrapped[idx + 3 : close_idx]
                if _is_subquery_tokens(sub_tokens):
                    lhs_ref = _extract_lhs_column_ref(branch_unwrapped, idx)
                    inner_branches = _extract_subquery_branches(sub_tokens, ctes)
                    sites.append(
                        _NotInSite(
                            outer_node=branch_analysis.outer,
                            lhs_ref=lhs_ref,
                            inner_branches=tuple(inner_branches),
                        )
                    )
                    sites.extend(_collect_not_in_sites(sub_tokens, ctes))
                    idx = close_idx + 1
                    continue
            if _is_punct(branch_unwrapped, idx, "("):
                close_idx = _find_matching_paren(branch_unwrapped, idx)
                inner_tokens = branch_unwrapped[idx + 1 : close_idx]
                if _is_subquery_tokens(inner_tokens):
                    sites.extend(_collect_not_in_sites(inner_tokens, ctes))
                    idx = close_idx + 1
                    continue
            idx += 1
    return sites


def _format_ref(ref: _ColumnRef | None) -> str:
    if ref is None:
        return "<expression>"
    qual, col = ref
    return f"{qual}.{col}" if qual is not None else col


def _resolve_column_ref(
    ref: _ColumnRef,
    node: _JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> tuple[str, str, str | None] | str:
    qual, col = ref
    col_key = col.lower()
    if qual is not None:
        qual_key = qual.lower()
        exact_matches = [
            (tbl, als) for tbl, als in node.sources if tbl is not None and als == qual_key and tbl in tables
        ]
        if len(exact_matches) == 1:
            tbl_key, als_key = exact_matches[0]
            actual_table = tables[tbl_key]
            actual_col = columns[tbl_key].get(col_key, col)
            alias_out = als_key if als_key != tbl_key else None
            return actual_table, actual_col, alias_out
        if len(exact_matches) > 1:
            return f"Blocked: ambiguous table reference {qual}.{col}."
        cte_matches = [tbl for tbl, _ in node.sources if tbl is not None and tbl in tables and col_key in columns[tbl]]
        distinct_cte_tables = set(cte_matches)
        if len(distinct_cte_tables) == 1:
            tbl_key = next(iter(distinct_cte_tables))
            return tables[tbl_key], columns[tbl_key][col_key], None
        if len(distinct_cte_tables) > 1:
            return f"Blocked: ambiguous column {qual}.{col} across CTE or derived sources."
        if qual_key in tables:
            actual_table = tables[qual_key]
            actual_col = columns[qual_key].get(col_key, col)
            return actual_table, actual_col, None
        return f"Blocked: could not resolve {qual}.{col} against loaded schema."

    base_sources = [(tbl, als) for tbl, als in node.sources if tbl is not None and tbl in tables]
    col_matches = [(tbl, als) for tbl, als in base_sources if col_key in columns[tbl]]
    distinct_tables = {tbl for tbl, _ in col_matches}
    if len(distinct_tables) == 1:
        tbl_key = next(iter(distinct_tables))
        matching_aliases = {als for tbl, als in col_matches if tbl == tbl_key}
        alias_out = (
            next(iter(matching_aliases))
            if len(matching_aliases) == 1 and next(iter(matching_aliases)) != tbl_key
            else None
        )
        return tables[tbl_key], columns[tbl_key][col_key], alias_out
    if len(distinct_tables) > 1:
        return f"Blocked: ambiguous unqualified column {col} across multiple tables."
    distinct_base = {tbl for tbl, _ in base_sources}
    if len(distinct_base) == 1:
        tbl_key = next(iter(distinct_base))
        return tables[tbl_key], col, None
    return f"Blocked: could not resolve unqualified column {col} against loaded schema."


def _has_not_in_tokens(tokens: list[_Token]) -> bool:
    for idx in range(len(tokens) - 2):
        if _is_word(tokens, idx, "NOT") and _is_word(tokens, idx + 1, "IN") and _is_punct(tokens, idx + 2, "("):
            return True
    return False


def _evaluate_site(
    conn: sqlite3.Connection,
    stmt_sql: str,
    site: _NotInSite,
    single_site: bool,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> tuple[str, str, GateDecision]:
    outer_label = _format_ref(site.lhs_ref)
    inner_label = ", ".join(_format_ref(ref) for _, ref in site.inner_branches) or "<subquery>"

    if site.lhs_ref is None:
        return (
            outer_label,
            inner_label,
            GateDecision(
                False,
                "Blocked: could not resolve outer expression before NOT IN to a base table column.",
            ),
        )
    outer_resolved = _resolve_column_ref(site.lhs_ref, site.outer_node, tables, columns)
    if isinstance(outer_resolved, str):
        return outer_label, inner_label, GateDecision(False, outer_resolved)
    outer_table, outer_col, outer_alias = outer_resolved
    outer_label = f"{outer_alias or outer_table}.{outer_col}"

    if not site.inner_branches:
        return (
            outer_label,
            inner_label,
            GateDecision(
                False,
                "Blocked: could not inspect NOT IN subquery projection.",
            ),
        )

    last_decision: GateDecision | None = None
    resolved_inner_labels: list[str] = []
    for inner_node, inner_ref in site.inner_branches:
        if inner_ref is None:
            return (
                outer_label,
                inner_label,
                GateDecision(
                    False,
                    "Blocked: could not resolve NOT IN subquery projection to a single base table column.",
                ),
            )
        inner_resolved = _resolve_column_ref(inner_ref, inner_node, tables, columns)
        if isinstance(inner_resolved, str):
            return outer_label, _format_ref(inner_ref), GateDecision(False, inner_resolved)
        inner_table, inner_col, inner_alias = inner_resolved
        cur_inner_label = f"{inner_alias or inner_table}.{inner_col}"
        resolved_inner_labels.append(cur_inner_label)
        try:
            if single_site:
                decision = allow_not_in_to_not_exists(
                    conn,
                    outer_table,
                    outer_col,
                    inner_table,
                    inner_col,
                    query=stmt_sql,
                    outer_alias=outer_alias,
                    inner_alias=inner_alias,
                )
            else:
                outer_null_ext = any(
                    _matches_source(
                        ref,
                        outer_table.lower(),
                        outer_alias.lower() if outer_alias is not None else None,
                    )
                    for ref in site.outer_node.null_extended
                )
                inner_null_ext = any(
                    _matches_source(
                        ref,
                        inner_table.lower(),
                        inner_alias.lower() if inner_alias is not None else None,
                    )
                    for ref in inner_node.null_extended
                )
                decision = allow_not_in_to_not_exists(
                    conn,
                    outer_table,
                    outer_col,
                    inner_table,
                    inner_col,
                    outer_alias=outer_alias,
                    outer_null_extended=outer_null_ext,
                    inner_alias=inner_alias,
                    inner_null_extended=inner_null_ext,
                )
                if decision.allowed:
                    decision = GateDecision(
                        True,
                        "Allowed: both columns are NOT NULL, share a collation, "
                        "and neither column is null-extended by an outer join.",
                    )
        except ValueError as exc:
            decision = GateDecision(False, f"Blocked: {exc}")
        if not decision.allowed:
            return outer_label, cur_inner_label, decision
        last_decision = decision

    assert last_decision is not None
    return outer_label, ", ".join(resolved_inner_labels), last_decision


def scan_sql_text(
    conn: sqlite3.Connection,
    sql_text: str,
    *,
    source: str = "<inline>",
) -> list[QueryFinding]:
    """Scan SQL statements for NOT IN (SELECT ...) subqueries using the Rule 1 schema gate."""
    tables, columns = _load_schema_catalog(conn)
    findings: list[QueryFinding] = []
    for stmt_index, (line, stmt_sql) in enumerate(_split_sql_statements(sql_text), start=1):
        tokens = _tokenize_sql(stmt_sql)
        if not _has_not_in_tokens(tokens):
            continue
        try:
            sites = _collect_not_in_sites(tokens)
        except ValueError as exc:
            findings.append(
                QueryFinding(
                    source=source,
                    statement_index=stmt_index,
                    line=line,
                    outer_column="<unknown>",
                    inner_column="<unknown>",
                    allowed=False,
                    reason=f"Blocked: could not parse query to verify NOT IN safety ({exc}).",
                    query=stmt_sql,
                )
            )
            continue
        single_site = len(sites) == 1
        for site in sites:
            outer_label, inner_label, decision = _evaluate_site(
                conn,
                stmt_sql,
                site,
                single_site,
                tables,
                columns,
            )
            findings.append(
                QueryFinding(
                    source=source,
                    statement_index=stmt_index,
                    line=line,
                    outer_column=outer_label,
                    inner_column=inner_label,
                    allowed=decision.allowed,
                    reason=decision.reason,
                    query=stmt_sql,
                )
            )
    return findings


def scan_sql_path(conn: sqlite3.Connection, sql_path: Path) -> list[QueryFinding]:
    """Scan a single .sql file or all .sql files under a directory."""
    if not sql_path.exists():
        raise ValueError(f"SQL path not found: {sql_path}")
    if sql_path.is_file():
        files = [sql_path]
    elif sql_path.is_dir():
        files = sorted(path for path in sql_path.rglob("*.sql") if path.is_file())
    else:
        raise ValueError(f"Unsupported SQL path: {sql_path}")

    findings: list[QueryFinding] = []
    for file_path in files:
        sql_text = file_path.read_text(encoding="utf-8")
        findings.extend(scan_sql_text(conn, sql_text, source=file_path.as_posix()))
    return findings


def _escape_md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _format_step_summary(report: ScanReport) -> str:
    lines = [
        "### SQL 3VL Rewrite Guard",
        "",
        report.summary,
        "",
    ]
    if report.findings:
        lines.append("| Status | Source | Line | Columns | Reason |")
        lines.append("| :--- | :--- | ---: | :--- | :--- |")
        for item in report.findings:
            badge = "Allowed" if item.allowed else "Blocked"
            cols = _escape_md_cell(f"{item.outer_column} NOT IN {item.inner_column}")
            src = _escape_md_cell(item.source)
            reason = _escape_md_cell(item.reason)
            lines.append(f"| {badge} | `{src}` | {item.line} | `{cols}` | {reason} |")
        lines.append("")
    return "\n".join(lines)


def _write_github_output(report: ScanReport, output_path: Path) -> None:
    safe_summary = report.summary.replace("\r", " ").replace("\n", " ")
    lines = [
        f"status={report.status}",
        f"passed={'true' if report.passed else 'false'}",
        f"checked_count={report.checked_count}",
        f"blocked_count={report.blocked_count}",
        f"summary={safe_summary}",
    ]
    with output_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


def _write_github_step_summary(report: ScanReport, summary_path: Path) -> None:
    with summary_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(_format_step_summary(report))


def _format_text_report(report: ScanReport) -> str:
    lines = [report.summary]
    for item in report.findings:
        tag = "ALLOW" if item.allowed else "BLOCK"
        lines.append(
            f"[{tag}] {item.source}:{item.line} ({item.outer_column} NOT IN {item.inner_column}): {item.reason}"
        )
    return "\n".join(lines)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Check SQL NOT IN (SELECT ...) subqueries against schema NOT NULL, "
            "collation, and outer-join nullability rules verified in Lean 4."
        )
    )
    parser.add_argument(
        "--schema",
        required=True,
        type=Path,
        help="Path to SQL DDL schema file.",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--query",
        type=str,
        help="Inline SQL query string to scan.",
    )
    target.add_argument(
        "--sql-file",
        type=Path,
        help="Path to a .sql file or directory of .sql files to scan.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON output.",
    )
    parser.add_argument(
        "--github-output",
        action="store_true",
        help="Write action outputs to $GITHUB_OUTPUT when set.",
    )
    parser.add_argument(
        "--github-step-summary",
        action="store_true",
        help="Append a Markdown table to $GITHUB_STEP_SUMMARY when set.",
    )
    parser.add_argument(
        "--warn-only",
        action="store_true",
        help="Exit 0 even when queries are blocked.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    try:
        conn = load_schema_connection(args.schema)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    try:
        if args.query is not None:
            findings = scan_sql_text(conn, args.query, source="<inline>")
        else:
            findings = scan_sql_path(conn, args.sql_file)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()

    report = ScanReport(tuple(findings))

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(_format_text_report(report))

    if args.github_output:
        gh_output = os.environ.get("GITHUB_OUTPUT")
        if gh_output:
            _write_github_output(report, Path(gh_output))

    if args.github_step_summary:
        gh_summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if gh_summary:
            _write_github_step_summary(report, Path(gh_summary))

    if report.blocked_count > 0 and not args.warn_only:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
