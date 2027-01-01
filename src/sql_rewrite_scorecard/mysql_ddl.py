# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Conservative MySQL/MariaDB DDL reader for mysqldump --no-data files.

Only column nullability, types, primary keys and collations are retained. No input SQL is
executed. Unrecognized ALTER TABLE statements invalidate their table rather than
allowing a potentially unsafe rewrite from stale schema information.
"""

from __future__ import annotations

import copy
import re
import sqlite3
from dataclasses import dataclass, field

from sql_rewrite_scorecard.models import Token
from sql_rewrite_scorecard.postgres_ddl import Column, _check_forbids_null
from sql_rewrite_scorecard.tokens import (
    find_matching_paren,
    is_punct,
    is_word,
    split_sql_statements,
    split_top_level_commas,
    tokenize_sql,
)

CONSTRAINT_WORDS = frozenset({
    "PRIMARY", "KEY", "INDEX", "UNIQUE", "FOREIGN", "CONSTRAINT", "CHECK", "FULLTEXT", "SPATIAL"
})
MYSQL_STRINGS = re.compile(r"'(?:\\[\s\S]|''|[^'\\])*'")
MYSQL_LINE_COMMENTS = re.compile(r"(?m)^\s*\#[^\n]*$")
MYSQL_DEFAULT_COLLATION = "mysql_default"


def _normalise_strings(sql: str) -> str:
    """Keep backslash-escaped MySQL strings opaque to the shared SQL tokenizer."""
    def replace(match: re.Match[str]) -> str:
        content = match.group()[1:-1].replace("''", "'")
        content = re.sub(r"\\([\s\S])", r"\1", content)
        return "'" + content.replace("'", "''") + "'"

    return MYSQL_STRINGS.sub(replace, MYSQL_LINE_COMMENTS.sub("", sql))


def _is_name(tokens: list[Token], pos: int) -> bool:
    return pos < len(tokens) and tokens[pos][0] in ("WORD", "IDENT")


def _name(tokens: list[Token], pos: int) -> str:
    if not _is_name(tokens, pos):
        raise ValueError("expected an identifier")
    return tokens[pos][1]


def _table_name(tokens: list[Token], pos: int) -> tuple[str | None, str, int]:
    name = _name(tokens, pos)
    pos += 1
    if is_punct(tokens, pos, "."):
        schema, name = name, _name(tokens, pos + 1)
        return schema, name, pos + 2
    return None, name, pos


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _collation(tokens: list[Token]) -> str | None:
    depth = 0
    for i, token in enumerate(tokens):
        if is_punct(tokens, i, "("):
            depth += 1
        elif is_punct(tokens, i, ")"):
            depth -= 1
        elif depth == 0 and is_word(tokens, i, "COLLATE"):
            next_pos = i + 1
            if next_pos < len(tokens) and tokens[next_pos][1] == "=":
                next_pos += 1
            return _name(tokens, next_pos)
    return None


def _explicit_charset(tokens: list[Token]) -> bool:
    """An explicit per-column charset without COLLATE has an unverified default collation."""
    depth = 0
    for i in range(len(tokens)):
        if is_punct(tokens, i, "("):
            depth += 1
        elif is_punct(tokens, i, ")"):
            depth -= 1
        elif depth == 0 and (
            is_word(tokens, i, "CHARSET")
            or (is_word(tokens, i, "CHARACTER") and is_word(tokens, i + 1, "SET"))
        ):
            return True
    return False


def _not_null(tokens: list[Token]) -> bool:
    depth = 0
    for i, token in enumerate(tokens):
        if is_punct(tokens, i, "("):
            depth += 1
        elif is_punct(tokens, i, ")"):
            depth -= 1
        elif depth == 0 and (
            (is_word(tokens, i, "NOT") and is_word(tokens, i + 1, "NULL"))
            or is_word(tokens, i, "AUTO_INCREMENT", "SERIAL")
        ):
            return True
    return False


def _enforced_check_not_null(tokens: list[Token]) -> set[str]:
    """Return lowercased column names forced non-null by enforced CHECK clauses."""
    found: set[str] = set()
    depth = 0
    i = 0
    while i < len(tokens):
        if is_punct(tokens, i, "("):
            depth += 1
            i += 1
        elif is_punct(tokens, i, ")"):
            depth -= 1
            i += 1
        elif depth == 0 and is_word(tokens, i, "CHECK") and is_punct(tokens, i + 1, "("):
            close = find_matching_paren(tokens, i + 1)
            not_enforced = is_word(tokens, close + 1, "NOT") and is_word(tokens, close + 2, "ENFORCED")
            if not not_enforced:
                found.update(name.lower() for name in _check_forbids_null(tokens[i + 2 : close]))
            i = close + 1
        else:
            i += 1
    return found


@dataclass
class MySQLTable:
    schema: str | None
    name: str
    columns: dict[str, Column] = field(default_factory=dict)
    declared_not_null: set[str] = field(default_factory=set)
    check_not_null: set[str] = field(default_factory=set)
    primary_key: set[str] = field(default_factory=set)
    default_collation: str = MYSQL_DEFAULT_COLLATION
    readable: bool = True

    def refresh(self) -> None:
        for key, col in self.columns.items():
            col.not_null = key in self.declared_not_null or key in self.primary_key or key in self.check_not_null


class MySQLSchema:
    def __init__(self) -> None:
        self.tables: dict[tuple[str | None, str], MySQLTable] = {}

    def _find(self, schema: str | None, name: str) -> MySQLTable | None:
        matching = [table for table in self.tables.values() if table.name.lower() == name.lower()
                    and (schema is None or table.schema is None or table.schema.lower() == schema.lower())]
        return matching[0] if len(matching) == 1 else None

    def read(self, sql: str) -> None:
        for _line, stmt in split_sql_statements(_normalise_strings(sql)):
            tokens = tokenize_sql(stmt)
            if is_word(tokens, 0, "CREATE"):
                self._create(tokens)
            elif is_word(tokens, 0, "ALTER") and is_word(tokens, 1, "TABLE"):
                self._alter(tokens)
            elif is_word(tokens, 0, "DROP") and is_word(tokens, 1, "TABLE"):
                self._drop(tokens)
            elif is_word(tokens, 0, "RENAME") and is_word(tokens, 1, "TABLE"):
                # Rename is deliberately not inferred: it could change which bare name is resolvable.
                for table in self.tables.values():
                    table.readable = False

    def _create(self, tokens: list[Token]) -> None:
        pos = 1
        if is_word(tokens, pos, "TEMPORARY"):
            pos += 1
        if not is_word(tokens, pos, "TABLE"):
            return
        pos += 1
        if all(is_word(tokens, pos + i, word) for i, word in enumerate(("IF", "NOT", "EXISTS"))):
            pos += 3
        try:
            schema, name, pos = _table_name(tokens, pos)
        except ValueError:
            return
        existing = self._find(schema, name)
        if existing is not None:
            if not any(is_word(tokens, i, "EXISTS") for i in range(2, pos)):
                existing.readable = False
            return
        table = MySQLTable(schema, name)
        self.tables[schema, name] = table
        if not is_punct(tokens, pos, "("):
            table.readable = False  # CREATE ... LIKE/AS does not describe its columns.
            return
        try:
            close = find_matching_paren(tokens, pos)
            items = split_top_level_commas(tokens[pos + 1 : close])
            for item in items:
                if is_word(item, 0, "CONSTRAINT"):
                    idx = 2 if _is_name(item, 1) and not is_word(item, 1, *CONSTRAINT_WORDS) else 1
                    self._constraint(table, item[idx:])
                elif is_word(item, 0, *CONSTRAINT_WORDS):
                    self._constraint(table, item)
                else:
                    self._column(table, item)
            tail = tokens[close + 1 :]
            if any(is_word(tail, i, "AS", "SELECT", "LIKE") for i in range(len(tail))):
                raise ValueError("unsupported CREATE TABLE variant")
            table.default_collation = _collation(tail) or MYSQL_DEFAULT_COLLATION
            for column in table.columns.values():
                if column.collation is None:
                    column.collation = table.default_collation
            if not table.columns or not table.primary_key.issubset(table.columns):
                raise ValueError("missing columns in PRIMARY KEY")
            table.refresh()
        except (IndexError, ValueError):
            table.readable = False

    def _column(self, table: MySQLTable, item: list[Token]) -> None:
        if len(item) < 2 or not _is_name(item, 0) or not _is_name(item, 1):
            raise ValueError("unsupported column definition")
        name = _name(item, 0)
        key = name.lower()
        if key in table.columns:
            raise ValueError("duplicate column")
        rest = item[1:]
        collate = _collation(rest)
        if collate is None and _explicit_charset(rest):
            raise ValueError("unverified per-column charset collation")
        table.columns[key] = Column(name, collation=collate, type_name=(None, _name(rest, 0)))
        if _not_null(rest):
            table.declared_not_null.add(key)
        table.check_not_null.update(_enforced_check_not_null(rest))
        if any(is_word(rest, i, "PRIMARY") and is_word(rest, i + 1, "KEY") for i in range(len(rest))):
            table.primary_key.add(key)

    def _constraint(self, table: MySQLTable, item: list[Token]) -> None:
        if is_word(item, 0, "CHECK"):
            table.check_not_null.update(_enforced_check_not_null(item))
            return
        if not is_word(item, 0, "PRIMARY"):
            return  # Other indexes and foreign keys do not prove non-nullability.
        pos = 2 if is_word(item, 1, "KEY") else 1
        if not is_punct(item, pos, "("):
            raise ValueError("unsupported PRIMARY KEY")
        end = find_matching_paren(item, pos)
        if end != len(item) - 1:
            raise ValueError("unsupported PRIMARY KEY suffix")
        for part in split_top_level_commas(item[pos + 1 : end]):
            if len(part) != 1 or not _is_name(part, 0):
                raise ValueError("unsupported PRIMARY KEY column")
            table.primary_key.add(_name(part, 0).lower())

    def _alter(self, tokens: list[Token]) -> None:
        try:
            pos = 2
            if all(is_word(tokens, pos + i, word) for i, word in enumerate(("IF", "EXISTS"))):
                pos += 2
            schema, name, pos = _table_name(tokens, pos)
        except ValueError:
            for table in self.tables.values():
                table.readable = False
            return
        table = self._find(schema, name)
        if table is None:
            return
        changed = copy.deepcopy(table)
        try:
            for action in split_top_level_commas(tokens[pos:]):
                if is_word(action, 0, "MODIFY", "CHANGE"):
                    is_change = is_word(action, 0, "CHANGE")
                    idx = 2 if is_word(action, 1, "COLUMN") else 1
                    old = _name(action, idx).lower()
                    new_name = _name(action, idx + 1) if is_change else changed.columns[old].name
                    rest = action[idx + 2 :] if is_change else action[idx + 1 :]
                    if old not in changed.columns or not rest or not _is_name(rest, 0):
                        raise ValueError("unsupported MODIFY/CHANGE")
                    new = new_name.lower()
                    if new != old and new in changed.columns:
                        raise ValueError("duplicate renamed column")
                    column = changed.columns.pop(old)
                    column.name = new_name
                    column.type_name = (None, _name(rest, 0))
                    # MODIFY/CHANGE replaces the column definition; missing NOT NULL means nullable.
                    collate = _collation(rest)
                    if collate is None and _explicit_charset(rest):
                        raise ValueError("unverified per-column charset collation")
                    column.collation = collate or changed.default_collation
                    changed.columns[new] = column
                    changed.declared_not_null.discard(old)
                    changed.check_not_null.discard(old)
                    if _not_null(rest):
                        changed.declared_not_null.add(new)
                    changed.check_not_null.update(_enforced_check_not_null(rest))
                    if old in changed.primary_key:
                        changed.primary_key.remove(old)
                        changed.primary_key.add(new)
                elif is_word(action, 0, "DROP") and is_word(action, 1, "PRIMARY") and is_word(action, 2, "KEY"):
                    changed.primary_key.clear()
                elif is_word(action, 0, "ADD"):
                    part = action[1:]
                    if is_word(part, 0, "CONSTRAINT"):
                        part = part[2:] if _is_name(part, 1) and not is_word(part, 1, *CONSTRAINT_WORDS) else part[1:]
                    if not is_word(part, 0, "PRIMARY"):
                        raise ValueError("unsupported ALTER")
                    changed.primary_key.clear()
                    self._constraint(changed, part)
                else:
                    raise ValueError("unsupported ALTER")
            if not changed.primary_key.issubset(changed.columns):
                raise ValueError("unknown PRIMARY KEY column")
            changed.refresh()
            table.columns = changed.columns
            table.declared_not_null = changed.declared_not_null
            table.check_not_null = changed.check_not_null
            table.primary_key = changed.primary_key
        except (IndexError, KeyError, ValueError):
            table.readable = False

    def _drop(self, tokens: list[Token]) -> None:
        pos = 2
        if is_word(tokens, pos, "IF") and is_word(tokens, pos + 1, "EXISTS"):
            pos += 2
        for part in split_top_level_commas(tokens[pos:]):
            try:
                schema, name, end = _table_name(part, 0)
                if end != len(part):
                    raise ValueError("unsupported DROP TABLE")
            except ValueError:
                for table in self.tables.values():
                    table.readable = False
                return
            table = self._find(schema, name)
            if table is not None:
                del self.tables[table.schema, table.name]


def _register_collation(conn: sqlite3.Connection, name: str) -> None:
    conn.create_collation(name, lambda a, b: (a > b) - (a < b))


def is_mysql_schema(conn: sqlite3.Connection) -> bool:
    """Return True if load_mysql_schema filled this connection. It always registers the default collation."""
    return any(row[1] == MYSQL_DEFAULT_COLLATION for row in conn.execute("PRAGMA collation_list"))


def load_mysql_schema(conn: sqlite3.Connection, sql: str) -> None:
    """Create safe in-memory SQLite metadata from MySQL or MariaDB DDL."""
    _register_collation(conn, MYSQL_DEFAULT_COLLATION)
    schema = MySQLSchema()
    schema.read(sql)
    bare_names = [table.name.lower() for table in schema.tables.values()]
    for table in schema.tables.values():
        if (not table.readable or not table.columns or bare_names.count(table.name.lower()) != 1
                or table.name.lower().startswith("sqlite_")):
            continue
        columns = list(table.columns.values())
        if len({column.name.lower() for column in columns}) != len(columns):
            continue
        pieces = []
        for column in columns:
            collate = column.collation
            if collate is not None:
                _register_collation(conn, collate)
            declared = f" {_quote(column.type_name[1])}" if column.type_name else ""
            pieces.append(_quote(column.name) + declared + (f" COLLATE {_quote(collate)}" if collate else "")
                          + (" NOT NULL" if column.not_null else ""))
        conn.execute(f"CREATE TABLE {_quote(table.name)} ({', '.join(pieces)})")
