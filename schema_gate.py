"""Check SQL queries against Lean 4-verified three-valued logic equivalence rules.

Backed by constructive Lean 4.36.0 theorems in SqlScorecard/Rules.lean and SCORECARD.md:
- rule01: NOT IN (SELECT ...) to NOT EXISTS under nullable, outer-join, and collation rules
- rule02: COUNT(col) equivalence to COUNT(*) on nullable or outer-join null-extended columns
- rule04: WHERE x = c OR x <> c (or !=) tautology elimination on nullable columns
- rule05: OUTER JOIN ... WHERE <null-producing-side>.col <op> ... pushdown into ON
- rule07: x NOT IN (..., NULL, ...) value lists containing NULL
- rule10: WHERE x = x self-equality tautology on nullable or outer-join null-extended columns
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

SUPPORTED_RULES: tuple[str, ...] = (
    "rule01",
    "rule02",
    "rule04",
    "rule05",
    "rule07",
    "rule10",
)
_SUPPORTED_RULE_SET: frozenset[str] = frozenset(SUPPORTED_RULES)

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
    | (?P<NUM>[0-9]+(?:\.[0-9]+)?)
    | (?P<OP><>|!=|<=|>=|=|<|>)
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

_CLAUSE_STOP_KEYWORDS = frozenset(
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
        "FETCH",
        "OFFSET",
        "FOR",
    }
)
_COMPARISON_OPS = frozenset({"=", "<>", "!=", "<", "<=", ">", ">="})
_FLIPPED_OPS: dict[str, str] = {
    "=": "=",
    "<>": "<>",
    "!=": "!=",
    "<": ">",
    "<=": ">=",
    ">": "<",
    ">=": "<=",
}

_Token = tuple[str, str]
_SourceRef = tuple[str | None, str]
_ColumnRef = tuple[str | None, str]


def parse_rules(rules_spec: str) -> frozenset[str]:
    """Parse a comma-separated rule list or 'all' into validated rule IDs."""
    raw = rules_spec.strip()
    if not raw:
        raise ValueError(f"Empty --rules specification. Supported rules: all, {', '.join(SUPPORTED_RULES)}.")
    parts = [part.strip().lower() for part in raw.split(",")]
    if any(not part for part in parts):
        raise ValueError(
            f"Malformed --rules specification {rules_spec!r}. Supported rules: all, {', '.join(SUPPORTED_RULES)}."
        )
    valid_tokens = _SUPPORTED_RULE_SET | {"all"}
    unknown = [part for part in parts if part not in valid_tokens]
    if unknown:
        raise ValueError(
            f"Unknown rule ID(s): {', '.join(unknown)}. Supported rules: all, {', '.join(SUPPORTED_RULES)}."
        )
    if "all" in parts:
        return _SUPPORTED_RULE_SET
    return frozenset(parts)


def _normalize_rules(rules: Collection[str] | str | None) -> frozenset[str]:
    if rules is None:
        return _SUPPORTED_RULE_SET
    if isinstance(rules, str):
        return parse_rules(rules)
    joined = ",".join(rules)
    return parse_rules(joined)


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
    rule: str = "rule01"
    lean_theorem: str = ""

    def display_expression(self) -> str:
        if self.rule in ("rule01", "rule07"):
            return f"{self.outer_column} NOT IN {self.inner_column}"
        if self.rule == "rule02":
            return f"COUNT({self.outer_column})"
        if self.rule == "rule04":
            return f"{self.outer_column} = {self.inner_column} OR {self.outer_column} <> {self.inner_column}"
        if self.rule == "rule05":
            return f"WHERE {self.outer_column} {self.inner_column}"
        if self.rule == "rule10":
            return f"{self.outer_column} = {self.inner_column}"
        return f"{self.outer_column} {self.inner_column}".strip()

    def to_dict(self) -> dict[str, object]:
        return {
            "rule": self.rule,
            "lean_theorem": self.lean_theorem,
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
        noun = "check" if self.checked_count == 1 else "checks"
        return (
            f"Checked {self.checked_count} SQL rewrite {noun}: {allowed_count} allowed, {self.blocked_count} blocked."
        )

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
class _ColumnNullability:
    label: str
    is_not_null: bool
    is_null_extended: bool
    error: str | None
    resolved_key: tuple[str, str, str | None] | None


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
        and (proj[-2][0] in ("WORD", "IDENT", "STR", "NUM") or _is_punct(proj, len(proj) - 2, ")"))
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


def _is_source_null_extended(node: _JoinNode, table: str, alias: str | None) -> bool:
    table_key = table.lower()
    alias_key = alias.lower() if alias is not None else None
    return any(_matches_source(ref, table_key, alias_key) for ref in node.null_extended)


def _inspect_column_nullability(
    conn: sqlite3.Connection,
    ref: _ColumnRef,
    node: _JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> _ColumnNullability:
    qual, col = ref
    has_non_base_source = any(tbl is None or tbl not in tables for tbl, _ in node.sources)
    if qual is not None:
        qual_key = qual.lower()
        direct_base_matches = [
            (tbl, als) for tbl, als in node.sources if tbl is not None and als == qual_key and tbl in tables
        ]
        if not direct_base_matches and has_non_base_source:
            return _ColumnNullability(
                label=_format_ref(ref),
                is_not_null=False,
                is_null_extended=any(als == qual_key for _, als in node.null_extended),
                error=f"Blocked: could not verify projection nullability of derived or CTE reference {qual}.{col}.",
                resolved_key=None,
            )
    elif has_non_base_source:
        return _ColumnNullability(
            label=_format_ref(ref),
            is_not_null=False,
            is_null_extended=bool(node.null_extended),
            error=f"Blocked: could not verify projection nullability of {col} across derived table or CTE.",
            resolved_key=None,
        )

    resolved = _resolve_column_ref(ref, node, tables, columns)
    if isinstance(resolved, str):
        return _ColumnNullability(
            label=_format_ref(ref),
            is_not_null=False,
            is_null_extended=False,
            error=resolved,
            resolved_key=None,
        )
    table, col_name, alias = resolved
    label = f"{alias or table}.{col_name}"
    try:
        flag = _notnull_flag(conn, table, col_name)
    except ValueError as exc:
        return _ColumnNullability(
            label=label,
            is_not_null=False,
            is_null_extended=False,
            error=f"Blocked: {exc}",
            resolved_key=None,
        )
    if flag is None:
        return _ColumnNullability(
            label=label,
            is_not_null=False,
            is_null_extended=False,
            error=f"Blocked: missing column {table}.{col_name}.",
            resolved_key=None,
        )
    null_ext = _is_source_null_extended(node, table, alias)
    return _ColumnNullability(
        label=label,
        is_not_null=flag == 1,
        is_null_extended=null_ext,
        error=None,
        resolved_key=(table.lower(), col_name.lower(), alias.lower() if alias is not None else None),
    )


def _format_tokens(tokens: list[_Token]) -> str:
    parts: list[str] = []
    for idx, (kind, val) in enumerate(tokens):
        if idx == 0:
            parts.append(val)
            continue
        prev_kind, prev_val = tokens[idx - 1]
        if (
            (kind == "PUNCT" and val in (",", ")", ".", ";"))
            or (prev_kind == "PUNCT" and prev_val in ("(", "."))
            or (kind == "PUNCT" and val == "(" and prev_kind == "WORD" and prev_val.upper() not in ("IN", "AND", "OR"))
        ):
            parts.append(val)
        else:
            parts.append(" " + val)
    return "".join(parts)


def _is_null_literal(tokens: list[_Token]) -> bool:
    unwrapped = _unwrap_parens(tokens)
    return len(unwrapped) == 1 and unwrapped[0][0] == "WORD" and unwrapped[0][1].upper() == "NULL"


def _is_shadowed_bool_column(
    tokens: list[_Token],
    node: _JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> _ColumnRef | None:
    unwrapped = _unwrap_parens(tokens)
    if len(unwrapped) == 1 and unwrapped[0][0] == "WORD" and unwrapped[0][1].upper() in ("TRUE", "FALSE"):
        col_key = unwrapped[0][1].lower()
        if any(tbl is not None and tbl in tables and col_key in columns[tbl] for tbl, _ in node.sources):
            return None, unwrapped[0][1]
    return None


def _is_nonnull_literal(
    tokens: list[_Token],
    node: _JoinNode | None = None,
    tables: dict[str, str] | None = None,
    columns: dict[str, dict[str, str]] | None = None,
) -> bool:
    unwrapped = _unwrap_parens(tokens)
    if len(unwrapped) == 1:
        kind, val = unwrapped[0]
        if kind in ("NUM", "STR"):
            return True
        if kind == "WORD" and val.upper() in ("TRUE", "FALSE", "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP"):
            if (
                val.upper() in ("TRUE", "FALSE")
                and node is not None
                and tables is not None
                and columns is not None
                and _is_shadowed_bool_column(unwrapped, node, tables, columns) is not None
            ):
                return False
            return True
    if len(unwrapped) == 2 and unwrapped[0] in (("OTHER", "+"), ("OTHER", "-")) and unwrapped[1][0] == "NUM":
        return True
    return False


def _normalize_literal(tokens: list[_Token]) -> str:
    unwrapped = _unwrap_parens(tokens)
    if len(unwrapped) == 1 and unwrapped[0][0] == "WORD":
        return unwrapped[0][1].upper()
    return _format_tokens(unwrapped)


def _split_top_level_commas(tokens: list[_Token]) -> list[list[_Token]]:
    items: list[list[_Token]] = []
    start = 0
    depth = 0
    for idx, tok in enumerate(tokens):
        if tok == ("PUNCT", "("):
            depth += 1
        elif tok == ("PUNCT", ")"):
            depth = max(0, depth - 1)
        elif depth == 0 and tok == ("PUNCT", ","):
            items.append(tokens[start:idx])
            start = idx + 1
    if start <= len(tokens):
        items.append(tokens[start:])
    return [item for item in items if item]


def _extract_clause_slices(tokens: list[_Token], target_keywords: frozenset[str]) -> list[list[_Token]]:
    clauses: list[list[_Token]] = []
    pos = 0
    end = len(tokens)
    depth = 0
    while pos < end:
        if _is_punct(tokens, pos, "("):
            depth += 1
            pos += 1
            continue
        if _is_punct(tokens, pos, ")"):
            depth = max(0, depth - 1)
            pos += 1
            continue
        if depth == 0 and tokens[pos][0] == "WORD" and tokens[pos][1].upper() in target_keywords:
            clause_start = pos + 1
            pos = clause_start
            inner_depth = 0
            while pos < end:
                if _is_punct(tokens, pos, "("):
                    inner_depth += 1
                elif _is_punct(tokens, pos, ")"):
                    if inner_depth == 0:
                        break
                    inner_depth -= 1
                elif inner_depth == 0:
                    if _is_punct(tokens, pos, ";") or _is_word(tokens, pos, *_CLAUSE_STOP_KEYWORDS):
                        break
                pos += 1
            clause_tokens = tokens[clause_start:pos]
            if clause_tokens:
                clauses.append(clause_tokens)
            continue
        pos += 1
    return clauses


def _split_top_level_bool(tokens: list[_Token], keyword: str) -> list[list[_Token]]:
    parts: list[list[_Token]] = []
    start = 0
    paren_depth = 0
    case_depth = 0
    in_between = False
    for idx in range(len(tokens)):
        if _is_punct(tokens, idx, "("):
            paren_depth += 1
        elif _is_punct(tokens, idx, ")"):
            paren_depth = max(0, paren_depth - 1)
        elif paren_depth == 0:
            if _is_word(tokens, idx, "CASE"):
                case_depth += 1
            elif _is_word(tokens, idx, "END"):
                case_depth = max(0, case_depth - 1)
            elif case_depth == 0:
                if _is_word(tokens, idx, "BETWEEN"):
                    in_between = True
                elif _is_word(tokens, idx, "AND"):
                    if in_between:
                        in_between = False
                    elif keyword == "AND":
                        if idx > start:
                            parts.append(tokens[start:idx])
                        start = idx + 1
                elif _is_word(tokens, idx, "OR"):
                    in_between = False
                    if keyword == "OR":
                        if idx > start:
                            parts.append(tokens[start:idx])
                        start = idx + 1
    if start < len(tokens):
        parts.append(tokens[start:])
    return parts


def _strip_leading_not(tokens: list[_Token]) -> list[_Token]:
    cur = _unwrap_parens(tokens)
    while _is_word(cur, 0, "NOT"):
        cur = _unwrap_parens(cur[1:])
    return cur


def _collect_atomic_predicates(tokens: list[_Token]) -> list[list[_Token]]:
    unwrapped = _unwrap_parens(tokens)
    if not unwrapped:
        return []
    or_parts = _split_top_level_bool(unwrapped, "OR")
    if len(or_parts) > 1:
        atoms: list[list[_Token]] = []
        for part in or_parts:
            atoms.extend(_collect_atomic_predicates(part))
        return atoms
    and_parts = _split_top_level_bool(unwrapped, "AND")
    if len(and_parts) > 1:
        atoms = []
        for part in and_parts:
            atoms.extend(_collect_atomic_predicates(part))
        return atoms
    stripped = _strip_leading_not(unwrapped)
    if len(stripped) < len(unwrapped):
        return _collect_atomic_predicates(stripped)
    return [unwrapped]


def _parse_simple_comparison(tokens: list[_Token]) -> tuple[list[_Token], str, list[_Token]] | None:
    unwrapped = _unwrap_parens(tokens)
    if not unwrapped or _is_word(unwrapped, 0, "NOT"):
        return None
    paren_depth = 0
    case_depth = 0
    op_idx: int | None = None
    for idx, (kind, val) in enumerate(unwrapped):
        if kind == "PUNCT" and val == "(":
            paren_depth += 1
        elif kind == "PUNCT" and val == ")":
            paren_depth = max(0, paren_depth - 1)
        elif paren_depth == 0:
            if kind == "WORD" and val.upper() == "CASE":
                case_depth += 1
            elif kind == "WORD" and val.upper() == "END":
                case_depth = max(0, case_depth - 1)
            elif case_depth == 0 and kind == "OP" and val in _COMPARISON_OPS:
                if op_idx is not None:
                    return None
                op_idx = idx
    if op_idx is None or op_idx == 0 or op_idx == len(unwrapped) - 1:
        return None
    return unwrapped[:op_idx], unwrapped[op_idx][1], unwrapped[op_idx + 1 :]


def _is_is_null_predicate(tokens: list[_Token]) -> bool:
    paren_depth = 0
    case_depth = 0
    for idx in range(len(tokens)):
        if _is_punct(tokens, idx, "("):
            paren_depth += 1
        elif _is_punct(tokens, idx, ")"):
            paren_depth = max(0, paren_depth - 1)
        elif paren_depth == 0:
            if _is_word(tokens, idx, "CASE"):
                case_depth += 1
            elif _is_word(tokens, idx, "END"):
                case_depth = max(0, case_depth - 1)
            elif case_depth == 0 and _is_word(tokens, idx, "IS"):
                if _is_word(tokens, idx + 1, "NULL"):
                    return True
                if _is_word(tokens, idx + 1, "NOT") and _is_word(tokens, idx + 2, "NULL"):
                    return True
    return False


def _find_null_extended_ref(
    expr_tokens: list[_Token],
    conn: sqlite3.Connection,
    node: _JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> str | None:
    ref = _parse_bare_column_ref(expr_tokens)
    if ref is None:
        return None
    info = _inspect_column_nullability(conn, ref, node, tables, columns)
    if info.is_null_extended:
        return info.label
    qual, col = ref
    if info.error is not None and qual is not None:
        qual_key = qual.lower()
        if any(als == qual_key for _, als in node.null_extended):
            return f"{qual}.{col}"
    return None


def _check_rule02_count(
    conn: sqlite3.Connection,
    branch_tokens: list[_Token],
    node: _JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    findings: list[QueryFinding] = []
    idx = 0
    end = len(branch_tokens)
    while idx < end:
        if _is_punct(branch_tokens, idx, "("):
            close_idx = _find_matching_paren(branch_tokens, idx)
            if _is_subquery_tokens(branch_tokens[idx + 1 : close_idx]):
                idx = close_idx + 1
                continue
        if idx + 1 < end and _is_word(branch_tokens, idx, "COUNT") and _is_punct(branch_tokens, idx + 1, "("):
            close_idx = _find_matching_paren(branch_tokens, idx + 1)
            arg_tokens = branch_tokens[idx + 2 : close_idx]
            idx = close_idx + 1
            if _is_word(arg_tokens, 0, "DISTINCT"):
                continue
            if _is_word(arg_tokens, 0, "ALL"):
                arg_tokens = arg_tokens[1:]
            if not arg_tokens or arg_tokens == [("OTHER", "*")]:
                continue
            unwrapped_arg = _unwrap_parens(arg_tokens)
            if not unwrapped_arg:
                continue
            if _is_nonnull_literal(unwrapped_arg, node, tables, columns):
                continue
            if _is_null_literal(unwrapped_arg):
                findings.append(
                    QueryFinding(
                        source=source,
                        statement_index=stmt_index,
                        line=line,
                        outer_column="NULL",
                        inner_column="",
                        allowed=False,
                        reason="Blocked: COUNT(NULL) skips NULL values and is not equivalent to COUNT(*).",
                        query=stmt_sql,
                        rule="rule02",
                        lean_theorem="rule02_unsound_nullable",
                    )
                )
                continue
            col_ref = _is_shadowed_bool_column(unwrapped_arg, node, tables, columns) or _parse_bare_column_ref(
                unwrapped_arg
            )
            if col_ref is None:
                expr_label = _format_tokens(unwrapped_arg)
                findings.append(
                    QueryFinding(
                        source=source,
                        statement_index=stmt_index,
                        line=line,
                        outer_column=expr_label,
                        inner_column="",
                        allowed=False,
                        reason=(
                            f"Blocked: COUNT({expr_label}) targets an expression whose non-nullability "
                            "cannot be verified against the schema; equivalence to COUNT(*) is not guaranteed."
                        ),
                        query=stmt_sql,
                        rule="rule02",
                        lean_theorem="rule02_unsound_nullable",
                    )
                )
                continue
            info = _inspect_column_nullability(conn, col_ref, node, tables, columns)
            if info.error is not None:
                allowed, theorem, reason = False, "rule02_unsound_nullable", info.error
            elif not info.is_not_null:
                allowed = False
                theorem = "rule02_unsound_nullable"
                reason = (
                    f"Blocked: {info.label} is nullable; "
                    f"COUNT({info.label}) skips NULL rows and is not equivalent to COUNT(*)."
                )
            elif info.is_null_extended:
                allowed = False
                theorem = "rule02_unsound_nullable"
                reason = (
                    f"Blocked: {info.label} can be null-extended by an outer join; "
                    f"COUNT({info.label}) skips unmatched NULL rows and is not equivalent to COUNT(*)."
                )
            else:
                allowed = True
                theorem = "rule02_sound_not_null"
                reason = (
                    f"Allowed: {info.label} is NOT NULL and not null-extended by an outer join; "
                    f"COUNT({info.label}) equals COUNT(*)."
                )
            findings.append(
                QueryFinding(
                    source=source,
                    statement_index=stmt_index,
                    line=line,
                    outer_column=info.label,
                    inner_column="",
                    allowed=allowed,
                    reason=reason,
                    query=stmt_sql,
                    rule="rule02",
                    lean_theorem=theorem,
                )
            )
            continue
        idx += 1
    return findings


def _classify_operand(
    tokens: list[_Token],
    conn: sqlite3.Connection,
    node: _JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> tuple[str, str, _ColumnNullability | None]:
    unwrapped = _unwrap_parens(tokens)
    if _is_null_literal(unwrapped):
        return "NULL", "NULL", None
    if _is_nonnull_literal(unwrapped, node, tables, columns):
        return "LIT", _normalize_literal(unwrapped), None
    ref = _is_shadowed_bool_column(unwrapped, node, tables, columns) or _parse_bare_column_ref(unwrapped)
    if ref is not None:
        info = _inspect_column_nullability(conn, ref, node, tables, columns)
        if info.resolved_key is not None:
            key = f"{info.resolved_key[0]}.{info.resolved_key[1]}.{info.resolved_key[2] or ''}"
            return "COL", key, info
        key = f"{(ref[0] or '').lower()}.{ref[1].lower()}"
        return "UNRESOLVED_COL", key, info
    return "EXPR", _format_tokens(unwrapped).lower(), None


def _rule04_swapped_collation_reason(
    conn: sqlite3.Connection,
    left_cls: tuple[str, str, _ColumnNullability | None],
    right_cls: tuple[str, str, _ColumnNullability | None],
) -> str | None:
    if left_cls[0] != "COL" or right_cls[0] != "COL":
        return None
    left_info = left_cls[2]
    right_info = right_cls[2]
    if left_info is None or right_info is None or left_info.resolved_key is None or right_info.resolved_key is None:
        return "could not verify column collation for swapped comparison operands"
    left_table, left_col, _ = left_info.resolved_key
    right_table, right_col, _ = right_info.resolved_key
    try:
        left_coll = _column_collation(conn, left_table, left_col)
        right_coll = _column_collation(conn, right_table, right_col)
    except (sqlite3.Error, ValueError):
        return "could not determine column collation for swapped comparison operands"
    if left_coll is None or right_coll is None:
        return "could not determine column collation for swapped comparison operands"
    if left_coll != right_coll:
        return (
            f"collation mismatch on swapped operands ({left_info.label} is {left_coll}, "
            f"{right_info.label} is {right_coll})"
        )
    return None


def _check_rule04_expr(
    conn: sqlite3.Connection,
    expr_tokens: list[_Token],
    node: _JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    unwrapped = _unwrap_parens(expr_tokens)
    if not unwrapped:
        return []
    findings: list[QueryFinding] = []
    or_parts = _split_top_level_bool(unwrapped, "OR")
    if len(or_parts) >= 2:
        _ClassifiedComp = tuple[
            list[_Token],
            str,
            list[_Token],
            tuple[str, str, _ColumnNullability | None],
            tuple[str, str, _ColumnNullability | None],
        ]
        _PairKey = tuple[tuple[str, str], tuple[str, str]]
        eq_by_pair: dict[_PairKey, list[_ClassifiedComp]] = {}
        neq_by_pair: dict[_PairKey, list[_ClassifiedComp]] = {}
        pair_order: list[_PairKey] = []
        for part in or_parts:
            comp = _parse_simple_comparison(part)
            if comp is None or comp[1] not in ("=", "<>", "!="):
                continue
            lhs, op, rhs = comp
            k_a = _classify_operand(lhs, conn, node, tables, columns)
            k_b = _classify_operand(rhs, conn, node, tables, columns)
            key_a = (k_a[0], k_a[1])
            key_b = (k_b[0], k_b[1])
            canon_pair = (key_a, key_b) if key_a <= key_b else (key_b, key_a)
            entry: _ClassifiedComp = (lhs, op, rhs, k_a, k_b)
            if op == "=":
                if canon_pair not in eq_by_pair:
                    eq_by_pair[canon_pair] = []
                    if canon_pair in neq_by_pair:
                        pair_order.append(canon_pair)
                eq_by_pair[canon_pair].append(entry)
            else:
                if canon_pair not in neq_by_pair:
                    neq_by_pair[canon_pair] = []
                    if canon_pair in eq_by_pair:
                        pair_order.append(canon_pair)
                neq_by_pair[canon_pair].append(entry)

        for canon_pair in pair_order:
            eq_entries = eq_by_pair[canon_pair]
            neq_entries = neq_by_pair[canon_pair]
            lhs1, _, rhs1, k1_a, k1_b = eq_entries[0]
            if k1_a[0] == "LIT" and k1_b[0] == "LIT":
                continue
            has_same_order = any(
                (e_a[0], e_a[1]) == (n_a[0], n_a[1]) and (e_b[0], e_b[1]) == (n_b[0], n_b[1])
                for _, _, _, e_a, e_b in eq_entries
                for _, _, _, n_a, n_b in neq_entries
            )
            if k1_a[0] == "LIT" and k1_b[0] != "LIT":
                left_toks, left_cls, right_toks, right_cls = rhs1, k1_b, lhs1, k1_a
            else:
                left_toks, left_cls, right_toks, right_cls = lhs1, k1_a, rhs1, k1_b
            left_label = left_cls[2].label if left_cls[2] is not None else _format_tokens(_unwrap_parens(left_toks))
            right_label = right_cls[2].label if right_cls[2] is not None else _format_tokens(_unwrap_parens(right_toks))
            expr_desc = f"{left_label} = {right_label} OR {left_label} <> {right_label}"
            block_reasons: list[str] = []
            for cls_kind, _, info in (left_cls, right_cls):
                if cls_kind == "LIT":
                    continue
                if cls_kind == "NULL":
                    block_reasons.append("NULL operand makes the predicate evaluate to UNKNOWN")
                elif cls_kind == "EXPR":
                    block_reasons.append("non-column expression cannot be verified as NOT NULL")
                elif info is not None:
                    if info.error is not None:
                        block_reasons.append(info.error.removeprefix("Blocked: ").rstrip("."))
                    elif not info.is_not_null:
                        block_reasons.append(f"{info.label} is nullable")
                    elif info.is_null_extended:
                        block_reasons.append(f"{info.label} can be null-extended by an outer join")
            collation_issue: str | None = None
            if not block_reasons and not has_same_order:
                collation_issue = _rule04_swapped_collation_reason(conn, left_cls, right_cls)
            if block_reasons:
                allowed = False
                theorem = "rule04_unsound_nullable"
                reason = (
                    f"Blocked: {'; '.join(block_reasons)}; {expr_desc} evaluates to UNKNOWN on NULL instead of TRUE."
                )
            elif collation_issue is not None:
                allowed = False
                theorem = ""
                reason = f"Blocked: {collation_issue}; swapped comparisons may use different collation precedence."
            else:
                allowed = True
                theorem = "rule04_sound_not_null"
                reason = (
                    f"Allowed: operands in {expr_desc} are NOT NULL and not null-extended "
                    "by an outer join; the tautology holds."
                )
            findings.append(
                QueryFinding(
                    source=source,
                    statement_index=stmt_index,
                    line=line,
                    outer_column=left_label,
                    inner_column=right_label,
                    allowed=allowed,
                    reason=reason,
                    query=stmt_sql,
                    rule="rule04",
                    lean_theorem=theorem,
                )
            )
        for part in or_parts:
            findings.extend(
                _check_rule04_expr(
                    conn,
                    part,
                    node,
                    tables,
                    columns,
                    source=source,
                    stmt_index=stmt_index,
                    line=line,
                    stmt_sql=stmt_sql,
                )
            )
        return findings

    and_parts = _split_top_level_bool(unwrapped, "AND")
    if len(and_parts) >= 2:
        for part in and_parts:
            findings.extend(
                _check_rule04_expr(
                    conn,
                    part,
                    node,
                    tables,
                    columns,
                    source=source,
                    stmt_index=stmt_index,
                    line=line,
                    stmt_sql=stmt_sql,
                )
            )
        return findings

    stripped = _strip_leading_not(unwrapped)
    if len(stripped) < len(unwrapped):
        return _check_rule04_expr(
            conn,
            stripped,
            node,
            tables,
            columns,
            source=source,
            stmt_index=stmt_index,
            line=line,
            stmt_sql=stmt_sql,
        )
    return findings


def _check_rule05_where(
    conn: sqlite3.Connection,
    where_tokens: list[_Token],
    node: _JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    if not node.null_extended:
        return []
    findings: list[QueryFinding] = []
    for atom in _collect_atomic_predicates(where_tokens):
        if _is_is_null_predicate(atom):
            continue
        match_label: str | None = None
        rhs_desc = ""
        comp = _parse_simple_comparison(atom)
        if comp is not None:
            lhs, op, rhs = comp
            lhs_label = _find_null_extended_ref(lhs, conn, node, tables, columns)
            if lhs_label is not None:
                match_label = lhs_label
                rhs_desc = f"{op} {_format_tokens(rhs)}"
            else:
                rhs_label = _find_null_extended_ref(rhs, conn, node, tables, columns)
                if rhs_label is not None:
                    match_label = rhs_label
                    rhs_desc = f"{_FLIPPED_OPS[op]} {_format_tokens(lhs)}"
        else:
            paren_depth = 0
            for idx in range(len(atom)):
                if _is_punct(atom, idx, "("):
                    paren_depth += 1
                elif _is_punct(atom, idx, ")"):
                    paren_depth = max(0, paren_depth - 1)
                elif paren_depth == 0:
                    if (
                        _is_word(atom, idx, "IN")
                        and not _is_word(atom, idx - 1, "NOT")
                        and _is_punct(atom, idx + 1, "(")
                    ):
                        lhs_label = _find_null_extended_ref(atom[:idx], conn, node, tables, columns)
                        if lhs_label is not None:
                            match_label = lhs_label
                            rhs_desc = f"IN {_format_tokens(atom[idx + 1 :])}"
                        break
                    if _is_word(atom, idx, "LIKE", "ILIKE", "BETWEEN"):
                        op_word = atom[idx][1].upper()
                        op_start = idx - 1 if idx > 0 and _is_word(atom, idx - 1, "NOT") else idx
                        op_prefix = f"NOT {op_word}" if op_start < idx else op_word
                        lhs_label = _find_null_extended_ref(atom[:op_start], conn, node, tables, columns)
                        if lhs_label is not None:
                            match_label = lhs_label
                            rhs_desc = f"{op_prefix} {_format_tokens(atom[idx + 1 :])}"
                        break
        if match_label is not None:
            findings.append(
                QueryFinding(
                    source=source,
                    statement_index=stmt_index,
                    line=line,
                    outer_column=match_label,
                    inner_column=rhs_desc,
                    allowed=False,
                    reason=(
                        f"Blocked: WHERE filters null-producing outer-join column {match_label}; "
                        "pushing this predicate into ON changes output row counts unless every preserved row matches."
                    ),
                    query=stmt_sql,
                    rule="rule05",
                    lean_theorem="rule05_unsound_outer_join",
                )
            )
    return findings


def _check_rule07_not_in_null_list(
    conn: sqlite3.Connection,
    branch_tokens: list[_Token],
    node: _JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    findings: list[QueryFinding] = []
    idx = 0
    end = len(branch_tokens)
    while idx < end:
        if (
            idx + 2 < end
            and _is_word(branch_tokens, idx, "NOT")
            and _is_word(branch_tokens, idx + 1, "IN")
            and _is_punct(branch_tokens, idx + 2, "(")
        ):
            close_idx = _find_matching_paren(branch_tokens, idx + 2)
            inner_tokens = branch_tokens[idx + 3 : close_idx]
            if not _is_subquery_tokens(inner_tokens):
                items = _split_top_level_commas(inner_tokens)
                if any(_is_null_literal(item) for item in items):
                    lhs_ref = _extract_lhs_column_ref(branch_tokens, idx)
                    if lhs_ref is not None:
                        info = _inspect_column_nullability(conn, lhs_ref, node, tables, columns)
                        lhs_label = info.label
                    else:
                        lhs_label = "<expression>"
                    list_label = "(" + ", ".join(_format_tokens(item) for item in items) + ")"
                    findings.append(
                        QueryFinding(
                            source=source,
                            statement_index=stmt_index,
                            line=line,
                            outer_column=lhs_label,
                            inner_column=list_label,
                            allowed=False,
                            reason=(
                                f"Blocked: {lhs_label} NOT IN {list_label} contains NULL; "
                                "under SQL three-valued logic, NOT IN with a NULL element evaluates to "
                                "UNKNOWN or FALSE and drops every row."
                            ),
                            query=stmt_sql,
                            rule="rule07",
                            lean_theorem="rule07_not_in_with_null_always_false",
                        )
                    )
                findings.extend(
                    _check_rule07_not_in_null_list(
                        conn,
                        inner_tokens,
                        node,
                        tables,
                        columns,
                        source=source,
                        stmt_index=stmt_index,
                        line=line,
                        stmt_sql=stmt_sql,
                    )
                )
            idx = close_idx + 1
            continue
        if _is_punct(branch_tokens, idx, "("):
            close_idx = _find_matching_paren(branch_tokens, idx)
            if _is_subquery_tokens(branch_tokens[idx + 1 : close_idx]):
                idx = close_idx + 1
                continue
        idx += 1
    return findings


def _check_rule10_self_equality(
    conn: sqlite3.Connection,
    clause_tokens: list[_Token],
    node: _JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    findings: list[QueryFinding] = []
    for atom in _collect_atomic_predicates(clause_tokens):
        comp = _parse_simple_comparison(atom)
        if comp is None or comp[1] != "=":
            continue
        lhs, _, rhs = comp
        lhs_ref = _is_shadowed_bool_column(lhs, node, tables, columns) or _parse_bare_column_ref(lhs)
        rhs_ref = _is_shadowed_bool_column(rhs, node, tables, columns) or _parse_bare_column_ref(rhs)
        if lhs_ref is None or rhs_ref is None:
            continue
        lhs_info = _inspect_column_nullability(conn, lhs_ref, node, tables, columns)
        rhs_info = _inspect_column_nullability(conn, rhs_ref, node, tables, columns)
        if lhs_info.resolved_key is not None and rhs_info.resolved_key is not None:
            same = lhs_info.resolved_key == rhs_info.resolved_key
        elif lhs_info.resolved_key is None and rhs_info.resolved_key is None:
            lhs_raw = (lhs_ref[0].lower() if lhs_ref[0] is not None else None, lhs_ref[1].lower())
            rhs_raw = (rhs_ref[0].lower() if rhs_ref[0] is not None else None, rhs_ref[1].lower())
            same = lhs_raw == rhs_raw
        else:
            same = False
        if not same:
            continue
        if lhs_info.error is not None:
            allowed, theorem, reason = False, "rule10_unsound_nullable", lhs_info.error
        elif not lhs_info.is_not_null:
            allowed = False
            theorem = "rule10_unsound_nullable"
            reason = (
                f"Blocked: {lhs_info.label} is nullable; "
                f"{lhs_info.label} = {lhs_info.label} evaluates to UNKNOWN on NULL instead of TRUE."
            )
        elif lhs_info.is_null_extended:
            allowed = False
            theorem = "rule10_unsound_nullable"
            reason = (
                f"Blocked: {lhs_info.label} can be null-extended by an outer join; "
                f"{lhs_info.label} = {lhs_info.label} evaluates to UNKNOWN on unmatched rows instead of TRUE."
            )
        else:
            allowed = True
            theorem = "rule10_sound_not_null"
            reason = (
                f"Allowed: {lhs_info.label} is NOT NULL and not null-extended by an outer join; "
                f"{lhs_info.label} = {lhs_info.label} is always TRUE."
            )
        findings.append(
            QueryFinding(
                source=source,
                statement_index=stmt_index,
                line=line,
                outer_column=lhs_info.label,
                inner_column=lhs_info.label,
                allowed=allowed,
                reason=reason,
                query=stmt_sql,
                rule="rule10",
                lean_theorem=theorem,
            )
        )
    return findings


def _scan_block_extra_rules(
    conn: sqlite3.Connection,
    tokens: list[_Token],
    active_rules: frozenset[str],
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
    outer_ctes: dict[str, _JoinNode] | None = None,
) -> list[QueryFinding]:
    unwrapped = _unwrap_parens(tokens)
    ctes, pos, _, cte_bodies = _parse_with_clauses(unwrapped, outer_ctes)
    findings: list[QueryFinding] = []
    for body_tokens, body_ctes in cte_bodies:
        findings.extend(
            _scan_block_extra_rules(
                conn,
                body_tokens,
                active_rules,
                tables,
                columns,
                source=source,
                stmt_index=stmt_index,
                line=line,
                stmt_sql=stmt_sql,
                outer_ctes=body_ctes,
            )
        )

    for branch in _split_compound_branches(unwrapped[pos:]):
        branch_unwrapped = _unwrap_parens(branch)
        if _is_word(branch_unwrapped, 0, "WITH"):
            findings.extend(
                _scan_block_extra_rules(
                    conn,
                    branch_unwrapped,
                    active_rules,
                    tables,
                    columns,
                    source=source,
                    stmt_index=stmt_index,
                    line=line,
                    stmt_sql=stmt_sql,
                    outer_ctes=ctes,
                )
            )
            continue
        branch_analysis = _analyze_query_tokens(branch_unwrapped, ctes)
        node = branch_analysis.outer
        if "rule02" in active_rules:
            findings.extend(
                _check_rule02_count(
                    conn,
                    branch_unwrapped,
                    node,
                    tables,
                    columns,
                    source=source,
                    stmt_index=stmt_index,
                    line=line,
                    stmt_sql=stmt_sql,
                )
            )
        if "rule04" in active_rules:
            for clause in _extract_clause_slices(branch_unwrapped, frozenset({"WHERE"})):
                findings.extend(
                    _check_rule04_expr(
                        conn,
                        clause,
                        node,
                        tables,
                        columns,
                        source=source,
                        stmt_index=stmt_index,
                        line=line,
                        stmt_sql=stmt_sql,
                    )
                )
        if "rule05" in active_rules:
            for clause in _extract_clause_slices(branch_unwrapped, frozenset({"WHERE"})):
                findings.extend(
                    _check_rule05_where(
                        conn,
                        clause,
                        node,
                        tables,
                        columns,
                        source=source,
                        stmt_index=stmt_index,
                        line=line,
                        stmt_sql=stmt_sql,
                    )
                )
        if "rule07" in active_rules:
            findings.extend(
                _check_rule07_not_in_null_list(
                    conn,
                    branch_unwrapped,
                    node,
                    tables,
                    columns,
                    source=source,
                    stmt_index=stmt_index,
                    line=line,
                    stmt_sql=stmt_sql,
                )
            )
        if "rule10" in active_rules:
            for clause in _extract_clause_slices(branch_unwrapped, frozenset({"WHERE"})):
                findings.extend(
                    _check_rule10_self_equality(
                        conn,
                        clause,
                        node,
                        tables,
                        columns,
                        source=source,
                        stmt_index=stmt_index,
                        line=line,
                        stmt_sql=stmt_sql,
                    )
                )

        idx = 0
        end = len(branch_unwrapped)
        while idx < end:
            if _is_punct(branch_unwrapped, idx, "("):
                close_idx = _find_matching_paren(branch_unwrapped, idx)
                inner_tokens = branch_unwrapped[idx + 1 : close_idx]
                if _is_subquery_tokens(inner_tokens):
                    findings.extend(
                        _scan_block_extra_rules(
                            conn,
                            inner_tokens,
                            active_rules,
                            tables,
                            columns,
                            source=source,
                            stmt_index=stmt_index,
                            line=line,
                            stmt_sql=stmt_sql,
                            outer_ctes=ctes,
                        )
                    )
                    idx = close_idx + 1
                    continue
            idx += 1
    return findings


def _rule01_theorem(outer_label: str, inner_label: str, decision: GateDecision) -> str:
    if decision.allowed:
        return "rule01_sound_not_null"
    reason = decision.reason
    if "collation" in reason.lower():
        return ""
    if "can be null-extended by an outer join;" in reason:
        return "rule01_unsound_outer_null"
    if "can be null-extended by an outer join in the NOT IN subquery;" in reason:
        return "rule01_unsound_nullable"
    if "is nullable;" in reason:
        if outer_label in reason and inner_label not in reason:
            return "rule01_unsound_outer_null"
        return "rule01_unsound_nullable"
    return ""


def scan_sql_text(
    conn: sqlite3.Connection,
    sql_text: str,
    *,
    source: str = "<inline>",
    rules: Collection[str] | str | None = None,
) -> list[QueryFinding]:
    """Scan SQL statements against enabled Lean 4-verified 3VL equivalence rules."""
    active_rules = _normalize_rules(rules)
    extra_rules = active_rules - frozenset({"rule01"})
    tables, columns = _load_schema_catalog(conn)
    findings: list[QueryFinding] = []
    for stmt_index, (line, stmt_sql) in enumerate(_split_sql_statements(sql_text), start=1):
        tokens = _tokenize_sql(stmt_sql)
        if "rule01" in active_rules and _has_not_in_tokens(tokens):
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
                        rule="rule01",
                        lean_theorem="",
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
                        rule="rule01",
                        lean_theorem=_rule01_theorem(outer_label, inner_label, decision),
                    )
                )
        if extra_rules:
            try:
                findings.extend(
                    _scan_block_extra_rules(
                        conn,
                        tokens,
                        extra_rules,
                        tables,
                        columns,
                        source=source,
                        stmt_index=stmt_index,
                        line=line,
                        stmt_sql=stmt_sql,
                    )
                )
            except ValueError as exc:
                findings.append(
                    QueryFinding(
                        source=source,
                        statement_index=stmt_index,
                        line=line,
                        outer_column="<unknown>",
                        inner_column="<unknown>",
                        allowed=False,
                        reason=f"Blocked: could not parse query for 3VL rule checks ({exc}).",
                        query=stmt_sql,
                        rule=sorted(extra_rules)[0],
                        lean_theorem="",
                    )
                )
    return findings


def scan_sql_path(
    conn: sqlite3.Connection,
    sql_path: Path,
    *,
    rules: Collection[str] | str | None = None,
) -> list[QueryFinding]:
    """Scan a single .sql file or all .sql files under a directory."""
    active_rules = _normalize_rules(rules)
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
        findings.extend(scan_sql_text(conn, sql_text, source=file_path.as_posix(), rules=active_rules))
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
        lines.append("| Status | Rule | Lean Theorem | Source | Line | Expression | Reason |")
        lines.append("| :--- | :--- | :--- | :--- | ---: | :--- | :--- |")
        for item in report.findings:
            badge = "Allowed" if item.allowed else "Blocked"
            rule_cell = _escape_md_cell(item.rule)
            theorem_cell = f"`{_escape_md_cell(item.lean_theorem)}`" if item.lean_theorem else "-"
            expr_cell = _escape_md_cell(item.display_expression())
            src = _escape_md_cell(item.source)
            reason = _escape_md_cell(item.reason)
            lines.append(
                f"| {badge} | `{rule_cell}` | {theorem_cell} | `{src}` | {item.line} | `{expr_cell}` | {reason} |"
            )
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
        theorem_suffix = f" [{item.lean_theorem}]" if item.lean_theorem else ""
        expr = item.display_expression()
        lines.append(f"[{tag}] [{item.rule}] {item.source}:{item.line} ({expr}): {item.reason}{theorem_suffix}")
    return "\n".join(lines)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Check SQL queries against Lean 4-verified three-valued logic equivalence rules "
            "for NULL columns, outer joins, COUNT(col), NOT IN, and tautologies."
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
        "--rules",
        type=str,
        default="all",
        help=(
            f"Comma-separated list of rules to run or 'all' (supported: {', '.join(SUPPORTED_RULES)}; default: all)."
        ),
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
        active_rules = parse_rules(args.rules)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    try:
        conn = load_schema_connection(args.schema)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    try:
        if args.query is not None:
            findings = scan_sql_text(conn, args.query, source="<inline>", rules=active_rules)
        else:
            findings = scan_sql_path(conn, args.sql_file, rules=active_rules)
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
