# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""SQLite DDL schema loading, column resolution, collation inspection, and nullability checks."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from sql_rewrite_scorecard.ast_visitors import format_ref, parse_bare_column_ref
from sql_rewrite_scorecard.models import ColumnNullability, ColumnRef, JoinNode, SourceRef, Token
from sql_rewrite_scorecard.postgres_ddl import load_postgres_schema
from sql_rewrite_scorecard.tokens import (
    format_tokens,
    is_null_literal,
    normalize_literal,
    split_sql_statements,
    unwrap_parens,
)

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
COLL_ENC_RE = re.compile(r"-(?:8|16le|16be)$", re.IGNORECASE)
SCHEMA_DIALECTS = ("sqlite", "postgres")
FORBIDDEN_SCHEMA_ACTIONS = frozenset(
    {
        sqlite3.SQLITE_ATTACH,
        sqlite3.SQLITE_DETACH,
        sqlite3.SQLITE_PRAGMA,
    }
)


def validate_identifiers(table: str, column: str) -> None:
    if IDENT_RE.fullmatch(table) is None or IDENT_RE.fullmatch(column) is None:
        raise ValueError(f"Invalid identifier {table}.{column}")


def notnull_flag(conn: sqlite3.Connection, table: str, column: str) -> int | None:
    validate_identifiers(table, column)
    rows = conn.execute('SELECT name, "notnull" FROM pragma_table_info(?)', (table,)).fetchall()
    target = column.lower()
    for name, notnull in rows:
        if str(name).lower() == target:
            return int(notnull)
    return None


def column_collation(conn: sqlite3.Connection, table: str, column: str) -> str | None:
    validate_identifiers(table, column)
    plan = conn.execute('EXPLAIN SELECT "' + column + '" = ? FROM "' + table + '"', ("",)).fetchall()
    result_idx = next((idx for idx, row in enumerate(plan) if row[1] == "ResultRow"), len(plan))
    for row in reversed(plan[:result_idx]):
        if row[1] == "Eq":
            raw = row[5]
            if not raw:
                return "BINARY"
            return COLL_ENC_RE.sub("", str(raw)).upper()
    return None


def _schema_authorizer(
    action: int,
    _arg1: str | None,
    _arg2: str | None,
    _db_name: str | None,
    _trigger_name: str | None,
) -> int:
    if action in FORBIDDEN_SCHEMA_ACTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def load_schema_connection(schema_path: Path, dialect: str = "sqlite") -> sqlite3.Connection:
    """Load SQL DDL statements from a file into an isolated in-memory SQLite database."""
    if dialect not in SCHEMA_DIALECTS:
        raise ValueError(f"Unknown dialect {dialect!r}; use one of: {', '.join(SCHEMA_DIALECTS)}.")
    if not schema_path.is_file():
        raise ValueError(f"Schema file not found: {schema_path}")
    schema_sql = schema_path.read_text(encoding="utf-8-sig")
    if dialect == "postgres":
        conn = sqlite3.connect(":memory:")
        try:
            load_postgres_schema(conn, schema_sql)
        except (sqlite3.Error, ValueError) as exc:
            conn.close()
            raise ValueError(f"Failed to read PostgreSQL schema {schema_path}: {exc}") from exc
        return conn
    statements = split_sql_statements(schema_sql)
    conn = sqlite3.connect(":memory:")
    conn.set_authorizer(_schema_authorizer)
    try:
        for line, stmt in statements:
            try:
                conn.execute(stmt)
            except sqlite3.Error as exc:
                raise ValueError(
                    f"Failed to load schema statement in {schema_path} at line {line}: {exc}. "
                    "The schema is read as SQLite; for a PostgreSQL schema choose the dialect postgres."
                ) from exc
    except (sqlite3.Error, ValueError):
        conn.close()
        raise
    conn.set_authorizer(None)
    return conn


def load_schema_catalog(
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


def matches_source(ref: SourceRef, table_key: str, alias_key: str | None) -> bool:
    tbl, alias_name = ref
    if alias_key is not None:
        return alias_name == alias_key and (tbl is None or tbl == table_key)
    return tbl == table_key or alias_name == table_key


def resolve_column_ref(
    ref: ColumnRef,
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> tuple[str, str, str | None] | str:
    qual, col = ref
    col_key = col.lower()
    if qual is not None:
        qual_key = qual.lower()
        exact_matches = [
            (tbl, alias_name)
            for tbl, alias_name in node.sources
            if tbl is not None and alias_name == qual_key and tbl in tables
        ]
        if len(exact_matches) == 1:
            tbl_key, alias_key = exact_matches[0]
            actual_table = tables[tbl_key]
            actual_col = columns[tbl_key].get(col_key, col)
            alias_out = alias_key if alias_key != tbl_key else None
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

    base_sources = [(tbl, alias_name) for tbl, alias_name in node.sources if tbl is not None and tbl in tables]
    col_matches = [(tbl, alias_name) for tbl, alias_name in base_sources if col_key in columns[tbl]]
    distinct_tables = {tbl for tbl, _ in col_matches}
    if len(distinct_tables) == 1:
        tbl_key = next(iter(distinct_tables))
        matching_aliases = {alias_name for tbl, alias_name in col_matches if tbl == tbl_key}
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


def is_source_null_extended(node: JoinNode, table: str, alias: str | None) -> bool:
    table_key = table.lower()
    alias_key = alias.lower() if alias is not None else None
    return any(matches_source(ref, table_key, alias_key) for ref in node.null_extended)


def inspect_column_nullability(
    conn: sqlite3.Connection,
    ref: ColumnRef,
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> ColumnNullability:
    qual, col = ref
    # Bind the qualifier before column lookup: a local column with the same
    # name must not hide a correlated reference to a null-extended table.
    if qual is not None and node.enclosing is not None:
        scope: JoinNode | None = node
        while scope is not None:
            if any(alias == qual.lower() for _, alias in scope.sources):
                node = scope
                break
            scope = scope.enclosing
    has_non_base_source = any(tbl is None or tbl not in tables for tbl, _ in node.sources)
    if qual is not None:
        qual_key = qual.lower()
        direct_base_matches = [
            (tbl, alias_name)
            for tbl, alias_name in node.sources
            if tbl is not None and alias_name == qual_key and tbl in tables
        ]
        if not direct_base_matches and has_non_base_source:
            return ColumnNullability(
                label=format_ref(ref),
                is_not_null=False,
                is_null_extended=any(alias_name == qual_key for _, alias_name in node.null_extended),
                error=f"Blocked: could not verify projection nullability of derived or CTE reference {qual}.{col}.",
                resolved_key=None,
            )
    elif has_non_base_source:
        return ColumnNullability(
            label=format_ref(ref),
            is_not_null=False,
            is_null_extended=bool(node.null_extended),
            error=f"Blocked: could not verify projection nullability of {col} across derived table or CTE.",
            resolved_key=None,
        )

    resolved = resolve_column_ref(ref, node, tables, columns)
    if isinstance(resolved, str):
        return ColumnNullability(
            label=format_ref(ref),
            is_not_null=False,
            is_null_extended=False,
            error=resolved,
            resolved_key=None,
        )
    table, col_name, alias = resolved
    label = f"{alias or table}.{col_name}"
    try:
        flag = notnull_flag(conn, table, col_name)
    except ValueError as exc:
        return ColumnNullability(
            label=label,
            is_not_null=False,
            is_null_extended=False,
            error=f"Blocked: {exc}",
            resolved_key=None,
        )
    if flag is None:
        return ColumnNullability(
            label=label,
            is_not_null=False,
            is_null_extended=False,
            error=f"Blocked: missing column {table}.{col_name}.",
            resolved_key=None,
        )
    null_ext = is_source_null_extended(node, table, alias)
    return ColumnNullability(
        label=label,
        is_not_null=flag == 1,
        is_null_extended=null_ext,
        error=None,
        resolved_key=(table.lower(), col_name.lower(), alias.lower() if alias is not None else None),
    )


def find_null_extended_ref(
    expr_tokens: list[Token],
    conn: sqlite3.Connection,
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> str | None:
    ref = parse_bare_column_ref(expr_tokens)
    if ref is None:
        return None
    info = inspect_column_nullability(conn, ref, node, tables, columns)
    if info.is_null_extended:
        return info.label
    qual, col = ref
    if info.error is not None and qual is not None:
        qual_key = qual.lower()
        if any(alias_name == qual_key for _, alias_name in node.null_extended):
            return f"{qual}.{col}"
    return None


def is_shadowed_bool_column(
    tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> ColumnRef | None:
    unwrapped = unwrap_parens(tokens)
    if len(unwrapped) == 1 and unwrapped[0][0] == "WORD" and unwrapped[0][1].upper() in ("TRUE", "FALSE"):
        col_key = unwrapped[0][1].lower()
        if any(tbl is not None and tbl in tables and col_key in columns[tbl] for tbl, _ in node.sources):
            return None, unwrapped[0][1]
    return None


def is_nonnull_literal(
    tokens: list[Token],
    node: JoinNode | None = None,
    tables: dict[str, str] | None = None,
    columns: dict[str, dict[str, str]] | None = None,
) -> bool:
    unwrapped = unwrap_parens(tokens)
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
                and is_shadowed_bool_column(unwrapped, node, tables, columns) is not None
            ):
                return False
            return True
    return len(unwrapped) == 2 and unwrapped[0] in (("OTHER", "+"), ("OTHER", "-")) and unwrapped[1][0] == "NUM"


def classify_operand(
    tokens: list[Token],
    conn: sqlite3.Connection,
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> tuple[str, str, ColumnNullability | None]:
    unwrapped = unwrap_parens(tokens)
    if is_null_literal(unwrapped):
        return "NULL", "NULL", None
    if is_nonnull_literal(unwrapped, node, tables, columns):
        return "LIT", normalize_literal(unwrapped), None
    ref = is_shadowed_bool_column(unwrapped, node, tables, columns) or parse_bare_column_ref(unwrapped)
    if ref is not None:
        info = inspect_column_nullability(conn, ref, node, tables, columns)
        if info.resolved_key is not None:
            key = f"{info.resolved_key[0]}.{info.resolved_key[1]}.{info.resolved_key[2] or ''}"
            return "COL", key, info
        key = f"{(ref[0] or '').lower()}.{ref[1].lower()}"
        return "UNRESOLVED_COL", key, info
    return "EXPR", format_tokens(unwrapped).lower(), None
