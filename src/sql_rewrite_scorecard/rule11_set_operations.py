# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 11: EXCEPT to NOT EXISTS and INTERSECT to EXISTS."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, replace

from sql_rewrite_scorecard.ast_visitors import analyze_query_tokens
from sql_rewrite_scorecard.compound import split_compound
from sql_rewrite_scorecard.models import COALESCE, CONSTANT, COUNT_STAR, JoinNode, QueryFinding, Token
from sql_rewrite_scorecard.mysql_ddl import is_mysql_schema
from sql_rewrite_scorecard.nullability import column_collation, inspect_column_nullability, resolve_binding_scope
from sql_rewrite_scorecard.subquery_sites import (
    extract_select_target,
    format_ref,
    has_total_row,
    is_ref_filtered_not_null,
    not_null_filtered_refs,
)
from sql_rewrite_scorecard.tokens import (
    FROM_STOP_KEYWORDS,
    extract_clause_slices,
    find_matching_paren,
    format_tokens,
    is_from_clause,
    is_null_literal,
    is_punct,
    is_word,
    split_top_level_commas,
    unwrap_parens,
)

REWRITES = {"EXCEPT": "NOT EXISTS", "INTERSECT": "EXISTS"}
# Words that can stand before a parenthesis without being a function that aggregates.
_NO_AGGREGATE = frozenset(
    {"ALL", "AND", "AS", "BETWEEN", "BY", "CASE", "CAST", "DISTINCT", "ELSE", "EXISTS", "FILTER", "FROM", "IN", "LIKE"}
    | {"NOT", "ON", "OR", "OVER", "SELECT", "THEN", "WHEN", "WHERE"}
)


# The words that show one of these starts a clause. Otherwise it is a column, which the shared parser may
# still read as the start of a clause, and so miss a column or a join.
_CLAUSE_OPENERS = {"FETCH": ("FIRST", "NEXT"), "FOR": ("UPDATE", "SHARE", "NO", "KEY")}
_INTEGER_TYPE = re.compile(r"\b(?:(?:TINY|SMALL|MEDIUM|BIG)?INT|INTEGER|INT[248])\b")


def _has_column_named_like_a_clause(tokens: list[Token]) -> bool:
    for pos, (kind, text) in enumerate(tokens):
        # r.window is read correctly.
        if kind != "WORD" or (pos and tokens[pos - 1][1] == "."):
            continue
        word = text.upper()
        if word == "WINDOW" and not is_word(tokens, pos + 2, "AS"):
            return True
        if word in _CLAUSE_OPENERS and not is_word(tokens, pos + 1, *_CLAUSE_OPENERS[word]):
            return True
    return False


@dataclass(frozen=True)
class _Column:
    """One selected column, with the reason it may be NULL or cannot be checked."""

    label: str
    problem: str | None = None
    # True if the schema or the query lets NULL in, False if that is only unknown.
    nullable: bool = False
    # The base table and column, to compare collations.
    base: tuple[str, str] | None = None
    # "text", "number", another type name, "" if the schema names no type, None if unknown.
    kind: str | None = None


def _select_items(branch: list[Token]) -> list[list[Token]]:
    """Split the SELECT list of one branch, or return [] if it is not a plain SELECT."""
    if len(split_compound(branch)) > 1:
        return []
    depth = 0
    start: int | None = None
    end = len(branch)
    for pos in range(len(branch)):
        if is_punct(branch, pos, "("):
            depth += 1
        elif is_punct(branch, pos, ")"):
            depth -= 1
        elif depth > 0:
            continue
        elif start is None:
            # INSERT INTO t SELECT ... starts later. The names a WITH defines there are not known here.
            if is_word(branch, pos, "WITH"):
                return []
            if is_word(branch, pos, "SELECT"):
                start = pos + 1
        elif is_from_clause(branch, pos) or (
            is_word(branch, pos, *FROM_STOP_KEYWORDS) and branch[pos - 1][1] != "."
        ):
            end = pos
            break
    if start is None:
        return []
    if is_word(branch, start, "DISTINCT", "ALL"):
        start += 1
    return split_top_level_commas(branch[start:end])


def _may_aggregate_without_group_by(conn: sqlite3.Connection, branch: list[Token], items: list[list[Token]]) -> bool:
    """Return True unless the branch is known to return no row when it reads none."""
    if extract_clause_slices(branch, frozenset({"GROUP"})):
        return False
    if extract_clause_slices(branch, frozenset({"HAVING"})):
        return True
    # A function SQLite does not know may be an aggregate of another engine.
    rows = conn.execute("SELECT name FROM pragma_function_list GROUP BY name HAVING MAX(type <> 's') = 0")
    scalars = {str(row[0]).upper() for row in rows}
    for item in items:
        for pos, (kind, text) in enumerate(item):
            if kind not in ("WORD", "IDENT") or not is_punct(item, pos + 1, "("):
                continue
            # CAST(x AS DECIMAL(10, 2)) names a type here.
            if is_word(item, pos, *_NO_AGGREGATE) or text.upper() in scalars or (pos and is_word(item, pos - 1, "AS")):
                continue
            after = find_matching_paren(item, pos + 1) + 1
            if is_word(item, after, "FILTER") and is_punct(item, after + 1, "("):
                after = find_matching_paren(item, after + 1) + 1
            if not is_word(item, after, "OVER"):
                return True
    return False


def _column_kind(conn: sqlite3.Connection, table: str, column: str) -> str:
    """Group the text types and the number types. Any other type, such as DATE, only matches itself."""
    rows = conn.execute("SELECT type FROM pragma_table_info(?) WHERE lower(name) = ?", (table, column)).fetchall()
    declared = str(rows[0][0]).upper() if rows else ""
    if _INTEGER_TYPE.search(declared):
        return "number"
    if any(name in declared for name in ("CHAR", "CLOB", "TEXT")):
        return "text"
    if "BLOB" in declared:
        return ""
    if any(name in declared for name in ("REAL", "FLOA", "DOUB", "DEC", "NUMERIC", "BOOL")):
        return "number"
    return declared.split("(")[0].strip()


def _read_columns(
    conn: sqlite3.Connection,
    tokens: list[Token],
    ctes: dict[str, JoinNode],
    enclosing: JoinNode | None,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> list[_Column]:
    branch = unwrap_parens(tokens)
    if branch and branch[-1] == ("OTHER", "*"):
        # PostgreSQL: FROM r * also reads the tables that inherit from r, which have the same columns.
        branch = branch[:-1]
    if _has_column_named_like_a_clause(branch):
        label = format_tokens(branch)
        return [_Column(label, f"{label} has a column named like a clause, such as window; qualify it")]
    items = _select_items(branch)
    if not items:
        return []
    node = replace(analyze_query_tokens(branch, ctes).outer, enclosing=enclosing)
    total_row = node.total_row or has_total_row(branch)
    one_row_for_no_input = _may_aggregate_without_group_by(conn, branch, items)
    filters = not_null_filtered_refs(branch)

    def value_kind(item: list[Token], target: str) -> str | None:
        if target == COALESCE:
            start = next(pos for pos in range(len(item)) if is_word(item, pos, "COALESCE")) + 1
            args = split_top_level_commas(item[start + 1 : find_matching_paren(item, start)])
            kinds = {read(arg).kind for arg in args if not is_null_literal(arg)}
            return kinds.pop() if len(kinds) == 1 else None
        if target == CONSTANT and next(kind for kind, _ in item if kind in ("NUM", "STR")) == "STR":
            return "text"
        return "number"

    def read(item: list[Token]) -> _Column:
        target = extract_select_target([("WORD", "SELECT"), *item])
        if target is None or any(is_word(item, pos, "COLLATE") for pos in range(len(item))):
            label = format_tokens(item)
            return _Column(label, f"{label} cannot be verified as NOT NULL")
        if total_row and target != COUNT_STAR:
            label = format_ref(target)
            return _Column(label, f"{label} is NULL in a total row of ROLLUP, CUBE or GROUPING SETS", nullable=True)
        if isinstance(target, str):
            return _Column(format_tokens(item), kind=value_kind(item, target))
        if resolve_binding_scope(target, node) is not node:
            label = format_ref(target)
            return _Column(label, f"{label} belongs to an enclosing query, which this rule does not check")
        if one_row_for_no_input:
            label = format_ref(target)
            return _Column(label, f"{label} is NULL if an aggregate without GROUP BY reads no rows", nullable=True)
        info = inspect_column_nullability(conn, target, node, tables, columns)
        if info.error is not None or info.resolved_key is None:
            return _Column(info.label, (info.error or "").removeprefix("Blocked: ").rstrip("."))
        table, column, alias = info.resolved_key
        problem = None
        if not is_ref_filtered_not_null(filters, column, table, alias, len(node.sources)):
            if not info.is_not_null:
                problem = f"{info.label} is nullable"
            elif info.is_null_extended:
                problem = f"{info.label} can be null-extended by an outer join"
        kind = _column_kind(conn, table, column)
        return _Column(info.label, problem, nullable=problem is not None, base=(table, column), kind=kind)

    return [read(item) for item in items]


def _judge(
    conn: sqlite3.Connection, operator: str, left: list[list[_Column]], right: list[_Column]
) -> tuple[str | None, str]:
    """Return the first reason to block, if any, and the Lean theorem behind the decision."""
    if not right or not all(left):
        return "a side of it is not a plain SELECT with a column list", ""
    if any(len(side) != len(right) for side in left):
        return "its sides select a different number of columns", ""
    # The theorems compare a single column.
    theorem = f"rule11_{operator.lower()}" if len(right) == 1 else ""
    for pairs in zip(*left, right):
        labels = ", ".join(column.label for column in pairs)
        problem = next((column.problem for column in pairs if column.problem), None)
        if problem is not None:
            both = pairs[-1].nullable and any(column.nullable for column in pairs[:-1])
            return problem, f"{theorem}_unsound_nullable" if theorem and both else ""
        # Text that is not a column has no collation of its own, and a number needs none.
        collations = {
            column_collation(conn, *column.base) if column.base else "BINARY"
            for column in pairs
            if column.base or column.kind != "number"
        }
        if len(collations) > 1 or None in collations:
            return f"{labels} do not share a collation", ""
        # = converts a value to the type of the column on the other side, a set operator does not.
        # MySQL also converts if neither side is a column: 1 = '01' is true there.
        kinds = {column.kind for column in pairs}
        if is_mysql_schema(conn) or any(column.base and column.kind for column in pairs):
            if len(kinds) > 1:
                return f"{labels} have different types, which = converts and {operator} does not", ""
            if None in kinds:
                return f"{labels} may have different types, which = converts and {operator} does not", ""
    return None, f"{theorem}_sound_not_null" if theorem else ""


def check_rule11_set_operations(
    conn: sqlite3.Connection,
    tokens: list[Token],
    ctes: dict[str, JoinNode],
    enclosing: JoinNode | None,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    """Check Rule 11 on every EXCEPT and INTERSECT that joins the branches of one query."""
    parts = split_compound(tokens)
    kinds = {operator.removesuffix(" ALL") for operator, _ in parts[1:]}
    if not kinds & REWRITES.keys():
        return []
    # PostgreSQL and DuckDB run INTERSECT first, SQLite goes from left to right.
    order_differs = "INTERSECT" in kinds and len(kinds) > 1
    sides = [_read_columns(conn, branch, ctes, enclosing, tables, columns) for _, branch in parts]
    findings: list[QueryFinding] = []
    # EXCEPT and INTERSECT only remove rows from the left side, UNION adds the rows of its branch.
    left = [sides[0]]
    for (operator, _), right in zip(parts[1:], sides[1:]):
        if operator.startswith("UNION"):
            left.append(right)
        if operator not in REWRITES:
            continue
        rewrite = REWRITES[operator]
        if order_differs:
            problem: str | None = "engines disagree on the order of INTERSECT and the other set operators here"
            theorem = ""
        else:
            problem, theorem = _judge(conn, operator, left, right)
        if problem is None:
            reason = f"Allowed: no compared column can be NULL; {operator} equals SELECT DISTINCT with {rewrite}."
        else:
            reason = (
                f"Blocked: {problem}. {operator} matches NULL with NULL and = does not, "
                f"so it is not guaranteed to equal SELECT DISTINCT with {rewrite}."
            )
        findings.append(
            QueryFinding(
                source=source,
                statement_index=stmt_index,
                line=line,
                outer_column=" / ".join(", ".join(column.label for column in side) or "<query>" for side in left),
                inner_column=", ".join(column.label for column in right) or "<query>",
                allowed=problem is None,
                reason=reason,
                query=stmt_sql,
                rule="rule11",
                lean_theorem=theorem,
                display_operator=operator,
            )
        )
    return findings
