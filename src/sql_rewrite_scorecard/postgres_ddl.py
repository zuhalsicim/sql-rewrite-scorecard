# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Read the tables of a PostgreSQL schema, such as the output of pg_dump --schema-only.

Only what the rules need is kept: column names, NOT NULL and collations. No statement of the file is
executed. When a statement is unclear, the column counts as nullable or the table is left out, and every
rule blocks on an unknown table.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from dataclasses import dataclass, field

from sql_rewrite_scorecard.models import Token
from sql_rewrite_scorecard.postgres_domains import Domains, _check_forbids_null, read_column_type
from sql_rewrite_scorecard.tokens import (
    find_matching_paren,
    is_punct,
    is_word,
    split_sql_statements,
    split_top_level_commas,
    tokenize_sql,
)

# Text that the shared tokenizer would misread: psql commands, COPY data, $$ bodies and E'' strings.
# Comments and plain quotes come first, so that a $$ inside them stays what it is.
PG_TEXT_RE = re.compile(
    r"""
    (?P<KEEP>--[^\n]*|/\*[\s\S]*?\*/|"(?:[^"]|"")*")
    | (?P<COPY>^COPY\b[^;]*\bFROM\s+stdin\b[^;]*;[^\n]*\n[\s\S]*?^\\\.$)
    | (?P<PSQL>^\\[^\n]*)
    | (?P<ESCAPED>\b[eE]'(?:[^'\\]|\\[\s\S]|'')*')
    | (?P<PLAIN>'(?:[^']|'')*')
    | (?<![\w$])\$(?P<TAG>(?:[A-Za-z_]\w*)?)\$(?P<BODY>[\s\S]*?)\$(?P=TAG)\$
    """,
    re.VERBOSE | re.MULTILINE,
)
SERIAL_TYPES = frozenset({"SMALLSERIAL", "SERIAL", "BIGSERIAL", "SERIAL2", "SERIAL4", "SERIAL8"})
BYTEWISE_COLLATIONS = frozenset({"default", "c", "posix", "ucs_basic"})
# What a DO block can do to make a known NOT NULL wrong.
RISKY_BLOCK_RE = re.compile(r"\b(?:DROP|RENAME|EXECUTE|SET\s+SCHEMA|CREATE\s+(?:TABLE|VIEW))\b", re.IGNORECASE)
TABLE_CONSTRAINTS = ("CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK", "FOREIGN", "EXCLUDE", "NOT")


@dataclass
class Column:
    name: str
    not_null: bool = False
    collation: str | None = None
    type_name: tuple[str | None, str] | None = None  # as written, for a type that may be a domain
    domain_not_null: bool = False  # the NOT NULL comes from its domain, so DROP NOT NULL takes it away


@dataclass
class Table:
    schema: str | None
    name: str
    columns: dict[str, Column] = field(default_factory=dict)
    not_null_names: dict[str, set[str] | None] = field(default_factory=dict)  # constraint -> columns
    constraint_names: set[str] = field(default_factory=set)  # every constraint name the table has
    children: list[Table] = field(default_factory=list)  # partitions included
    readable: bool = True

    def set_not_null(self, key: str, constraint: str | None = None) -> None:
        if key in self.columns:
            self.columns[key].not_null = True
            self.columns[key].domain_not_null = False
            if constraint is not None:
                self.constraint_names.add(constraint)
                recorded = self.not_null_names.get(constraint)
                if isinstance(recorded, set):
                    recorded.add(key)
                else:
                    self.not_null_names[constraint] = {key}

    def family(self) -> list[Table]:
        """Return this table and everything that inherits from it."""
        family = [self]
        for member in family:
            family.extend(child for child in member.children if not any(child is known for known in family))
        return family

    def copy_columns(self, parent: Table) -> None:
        self.readable = self.readable and parent.readable
        for key, col in parent.columns.items():
            mine = self.columns.setdefault(key, Column(col.name, collation=col.collation, type_name=col.type_name))
            if col.not_null:
                if not mine.not_null:
                    mine.not_null = True
                    mine.domain_not_null = col.domain_not_null
                elif not col.domain_not_null:
                    mine.domain_not_null = False


def _plain_text(sql: str) -> str:
    def replace(match: re.Match[str]) -> str:
        text = match.group()
        if text.startswith("/*") and "/*" in text[2:]:
            raise ValueError("a comment inside a comment cannot be read")
        if match["KEEP"] is not None or match["PLAIN"] is not None:
            return text
        if match["COPY"] is not None or match["PSQL"] is not None:
            return "\n" * text.count("\n")
        body = match["BODY"]
        if body is None:
            body = re.sub(r"\\([\s\S])", r"\1", text[2:-1].replace("''", "'"))
        return "'" + body.replace("'", "''") + "'"

    return PG_TEXT_RE.sub(replace, sql)


def _is_name(tokens: list[Token], idx: int) -> bool:
    return idx < len(tokens) and tokens[idx][0] in ("WORD", "IDENT")


def _name(token: Token) -> str:
    kind, text = token
    return text.lower() if kind == "WORD" else text  # PostgreSQL folds names without quotes to lower case


def _read_name(tokens: list[Token], idx: int) -> tuple[str | None, str, int]:
    """Read [[database.]schema.]name and return the schema, the name and the next position."""
    if not _is_name(tokens, idx):
        raise ValueError("expected a table name")
    parts = [_name(tokens[idx])]
    idx += 1
    while is_punct(tokens, idx, ".") and _is_name(tokens, idx + 1):
        parts.append(_name(tokens[idx + 1]))
        idx += 2
    return (parts[-2] if len(parts) > 1 else None), parts[-1], idx


def _skip(tokens: list[Token], idx: int, *words: str) -> int:
    """Move past the given words if all of them come next."""
    if all(is_word(tokens, idx + offset, word) for offset, word in enumerate(words)):
        return idx + len(words)
    return idx


def _read_collation(tokens: list[Token]) -> str | None:
    depth = 0
    for idx in range(len(tokens)):
        if is_punct(tokens, idx, "("):
            depth += 1
        elif is_punct(tokens, idx, ")"):
            depth -= 1
        elif depth == 0 and is_word(tokens, idx, "COLLATE"):
            name = _read_name(tokens, idx + 1)[1]
            return None if name.lower() in BYTEWISE_COLLATIONS else name
    # The citext extension compares without regard to case.
    return "NOCASE" if any(is_word(tokens, idx, "CITEXT") for idx in range(min(3, len(tokens)))) else None


class PostgresSchema:
    """The tables of a schema file after all of its statements."""

    def __init__(self) -> None:
        self.tables: dict[tuple[str | None, str], Table] = {}
        self.created_twice: set[str] = set()
        self.domains = Domains()  # the domains of the file, and whether each forbids NULL

    def read(self, sql: str) -> None:
        for line, stmt in split_sql_statements(_plain_text(sql)):
            try:
                self._statement(tokenize_sql(stmt))
            except ValueError as exc:
                raise ValueError(f"line {line}: {exc}") from exc
            except IndexError as exc:
                raise ValueError(f"line {line}: the statement ends too early") from exc

    def _find(self, schema: str | None, name: str) -> Table | None:
        if (schema, name) in self.tables:
            return self.tables[schema, name]
        # A file can write public.orders in one place and orders in another.
        same_name = [table for (_, other), table in self.tables.items() if other == name]
        other_spelling = [table for table in same_name if schema is None or table.schema is None]
        return other_spelling[0] if len(same_name) == 1 and other_spelling else None

    def _statement(self, tokens: list[Token]) -> None:
        if self.domains.read(self, tokens):
            return
        if is_word(tokens, 0, "CREATE"):
            idx = 1
            while is_word(tokens, idx, "GLOBAL", "LOCAL", "TEMP", "TEMPORARY", "UNLOGGED", "FOREIGN"):
                idx += 1
            if is_word(tokens, idx, "TABLE"):
                self._create_table(tokens, idx + 1)
            elif is_word(tokens, 1, "SCHEMA") and any(is_word(tokens, pos, "TABLE") for pos in range(2, len(tokens))):
                raise ValueError("a table inside CREATE SCHEMA cannot be read; write its CREATE TABLE out")
            else:
                self._create_view(tokens)
        elif is_word(tokens, 0, "ALTER"):
            idx = _skip(tokens, _skip(tokens, 1, "FOREIGN"), "MATERIALIZED")
            if is_word(tokens, idx, "TABLE", "VIEW"):
                self._alter_table(tokens, idx + 1)
            elif is_word(tokens, idx, "SCHEMA") and is_word(tokens, 3, "RENAME"):
                old = _name(tokens[2])
                for table in [table for table in self.tables.values() if table.schema == old]:
                    self._move(table, _name(tokens[5]), table.name)
        elif is_word(tokens, 0, "DROP") and is_word(tokens, 1, "TABLE", "SCHEMA"):
            for item in split_top_level_commas(tokens[_skip(tokens, 2, "IF", "EXISTS") :]):
                schema, name, _ = _read_name(item, 0)
                if is_word(tokens, 1, "SCHEMA"):
                    dropped = [table for table in self.tables.values() if table.schema == name]
                else:
                    found = self._find(schema, name)
                    dropped = [found] if found is not None else []
                for table in dropped:
                    del self.tables[table.schema, table.name]
        elif is_word(tokens, 0, "ROLLBACK"):
            raise ValueError("ROLLBACK cannot be read; leave out the statements it takes back")
        elif is_word(tokens, 0, "DO"):
            body = " ".join(text for kind, text in tokens if kind == "STR")
            if RISKY_BLOCK_RE.search(body):
                raise ValueError("a DO block that changes tables cannot be read; write its statements out")

    def _move(self, table: Table, schema: str | None, name: str) -> None:
        del self.tables[table.schema, table.name]
        table.schema, table.name = schema, name
        self.tables[schema, name] = table

    def _create_view(self, tokens: list[Token]) -> None:
        # A view can share its name with a table of another schema, so its name has to be known.
        idx = 1
        while is_word(tokens, idx, "OR", "REPLACE", "TEMP", "TEMPORARY", "RECURSIVE", "MATERIALIZED"):
            idx += 1
        if is_word(tokens, idx, "VIEW"):
            schema, name, _ = _read_name(tokens, _skip(tokens, idx + 1, "IF", "NOT", "EXISTS"))
            self.tables.setdefault((schema, name), Table(schema, name, readable=False))

    def _create_table(self, tokens: list[Token], idx: int) -> None:
        start = _skip(tokens, idx, "IF", "NOT", "EXISTS")
        schema, name, idx = _read_name(tokens, start)
        if (schema, name) in self.tables:
            if not is_word(tokens, start - 1, "EXISTS"):
                self.created_twice.add(name)
            return
        table = self.tables[schema, name] = Table(schema, name)
        partition = is_word(tokens, idx, "PARTITION") and is_word(tokens, idx + 1, "OF")
        if partition:
            idx = self._inherit(table, tokens, idx + 2)
        if is_punct(tokens, idx, "("):
            close = find_matching_paren(tokens, idx)
            items = split_top_level_commas(tokens[idx + 1 : close])
            constraints = [item for item in items if is_word(item, 0, *TABLE_CONSTRAINTS)]
            for item in items:
                if item not in constraints:
                    self._add_column(table, item)
            for item in constraints:
                self._add_constraint(table, item)
            idx = close + 1
        elif not partition:
            table.readable = False  # CREATE TABLE ... AS and OF do not state their columns
        if is_word(tokens, idx, "INHERITS") and is_punct(tokens, idx + 1, "("):
            for item in split_top_level_commas(tokens[idx + 2 : find_matching_paren(tokens, idx + 1)]):
                self._inherit(table, item, 0)
        elif any(is_word(tokens, pos, "AS") for pos in range(idx, len(tokens))):
            table.readable = False

    def _inherit(self, table: Table, tokens: list[Token], idx: int) -> int:
        schema, name, idx = _read_name(tokens, idx)
        parent = self._find(schema, name)
        if parent is None:
            table.readable = False
        else:
            table.copy_columns(parent)
            parent.children.append(table)
        return idx

    def _add_column(self, table: Table, tokens: list[Token]) -> None:
        if is_word(tokens, 0, "LIKE"):
            schema, name, _ = _read_name(tokens, 1)
            source = self._find(schema, name)
            if source is None:
                table.readable = False
            else:
                table.copy_columns(source)
            return
        if not _is_name(tokens, 0):
            raise ValueError("expected a column name")
        key = _name(tokens[0])
        rest = tokens[1:]
        column = table.columns.setdefault(key, Column(key, collation=_read_collation(rest)))
        if rest:
            column.type_name = read_column_type(rest)
            if column.type_name is not None and self.domains.forbids(*column.type_name):
                table.set_not_null(key)
                column.domain_not_null = True
        if rest and rest[0][0] == "WORD" and rest[0][1].upper() in SERIAL_TYPES:
            table.set_not_null(key)
        depth = 0
        for idx in range(len(rest)):
            if rest[idx] == ("PUNCT", "("):
                depth += 1
            elif rest[idx] == ("PUNCT", ")"):
                depth -= 1
            elif depth == 0 and is_word(rest, idx, "CONSTRAINT") and _is_name(rest, idx + 1):
                table.constraint_names.add(_name(rest[idx + 1]))
            elif depth == 0 and is_word(rest, idx, "CHECK"):
                named = idx >= 2 and is_word(rest, idx - 2, "CONSTRAINT") and _is_name(rest, idx - 1)
                self._read_check(table, rest, idx, _name(rest[idx - 1]) if named else None, key)
            elif depth == 0 and (
                (is_word(rest, idx, "NOT") and is_word(rest, idx + 1, "NULL") and not is_word(rest, idx + 2, "NO"))
                or (is_word(rest, idx, "PRIMARY") and is_word(rest, idx + 1, "KEY"))
                or (is_word(rest, idx, "AS") and is_word(rest, idx + 1, "IDENTITY"))
            ):
                named = idx >= 2 and is_word(rest, idx - 2, "CONSTRAINT") and is_word(rest, idx, "NOT")
                table.set_not_null(key, _name(rest[idx - 1]) if named else None)
                column.domain_not_null = False  # the column's own NOT NULL outlives ALTER DOMAIN DROP NOT NULL

    def _add_constraint(
        self, table: Table, tokens: list[Token], children: list[Table] = ()  # type: ignore[assignment]
    ) -> None:
        constraint = None
        if is_word(tokens, 0, "CONSTRAINT") and _is_name(tokens, 1):
            constraint = _name(tokens[1])
            tokens = tokens[2:]
        if constraint is not None:
            table.constraint_names.add(constraint)
        if is_word(tokens, 0, "CHECK"):
            self._read_check(table, tokens, 0, constraint, children=children)
        elif is_word(tokens, 0, "PRIMARY") and is_punct(tokens, 2, "("):
            for item in split_top_level_commas(tokens[3 : find_matching_paren(tokens, 2)]):
                for member in (table, *children):
                    member.set_not_null(_name(item[0]))
        elif is_word(tokens, 0, "NOT") and is_word(tokens, 1, "NULL") and _is_name(tokens, 2) and len(tokens) == 3:
            for member in (table, *children):
                member.set_not_null(_name(tokens[2]), constraint)

    def _read_check(
        self, table: Table, tokens: list[Token], idx: int, constraint: str | None,
        column: str | None = None, children: list[Table] = (),  # type: ignore[assignment]
    ) -> None:
        """Read CHECK (expr) at idx and mark the columns expr forbids to be NULL.

        An unnamed check gets the name PostgreSQL gives it, t_y_check on a column and
        t_check on a table, with a number added while the name is taken, so that a later
        DROP CONSTRAINT t_check takes the right one away. NOT VALID leaves old rows
        unchecked and NO INHERIT leaves out the inheriting tables, so neither counts.
        """
        if idx + 1 >= len(tokens) or tokens[idx + 1] != ("PUNCT", "("):
            return
        close = find_matching_paren(tokens, idx + 1)
        rest = tokens[close + 1 :]
        ignored = False
        while len(rest) >= 2 and (
            (is_word(rest, 0, "NOT") and is_word(rest, 1, "VALID"))
            or (is_word(rest, 0, "NO") and is_word(rest, 1, "INHERIT"))
        ):
            ignored = True
            rest = rest[2:]
        if constraint is None:
            base = f"{table.name}_{column}_check" if column is not None else f"{table.name}_check"
            constraint = base
            suffix = 1
            while constraint in table.constraint_names:
                constraint = f"{base}{suffix}"
                suffix += 1
        table.constraint_names.add(constraint)
        if not ignored:
            for key in _check_forbids_null(tokens[idx + 2 : close]):
                for member in (table, *children):
                    member.set_not_null(key, constraint)

    def _alter_table(self, tokens: list[Token], idx: int) -> None:
        idx = _skip(tokens, idx, "IF", "EXISTS")
        only = is_word(tokens, idx, "ONLY")
        if only:
            idx += 1
        if is_word(tokens, idx, "ALL"):
            return  # ALTER TABLE ALL IN TABLESPACE
        schema, name, idx = _read_name(tokens, idx)
        table = self._find(schema, name)
        if table is None:
            return
        if is_punct(tokens, idx, "*") or (idx < len(tokens) and tokens[idx] == ("OTHER", "*")):
            idx += 1
        for action in split_top_level_commas(tokens[idx:]):
            self._alter_action(table, action, only=only)

    def _alter_action(self, table: Table, action: list[Token], *, only: bool = False) -> None:
        # Inheriting tables follow every change that adds, drops or renames a column or takes NOT NULL away.
        family = table.family()
        if is_word(action, 0, "ADD"):
            idx = _skip(action, _skip(action, 1, "COLUMN"), "IF", "NOT", "EXISTS")
            if is_word(action, 1, *TABLE_CONSTRAINTS):
                self._add_constraint(table, action[1:], () if only else family[1:])  # type: ignore[arg-type]
            elif _is_name(action, idx) and _name(action[idx]) not in table.columns:
                self._add_column(table, action[idx:])
                for child in family[1:]:
                    key = _name(action[idx])
                    child.columns.setdefault(key, Column(key, collation=table.columns[key].collation))
        elif is_word(action, 0, "DROP") and is_word(action, 1, "CONSTRAINT"):
            self._drop_constraint(table, family, _name(action[_skip(action, 2, "IF", "EXISTS")]))
        elif is_word(action, 0, "DROP"):
            for member in family:
                member.columns.pop(_name(action[_skip(action, _skip(action, 1, "COLUMN"), "IF", "EXISTS")]), None)
        elif is_word(action, 0, "ALTER") and is_word(action, 1, "CONSTRAINT"):
            if any(is_word(action, idx, "INHERIT") for idx in range(3, len(action))):
                self._drop_constraint(table, [table], _name(action[2]))
        elif is_word(action, 0, "ALTER"):
            self._alter_column([table] if only else family, action[_skip(action, 1, "COLUMN") :])
        elif is_word(action, 0, "RENAME"):
            self._rename(table, family, action[1:])
        elif is_word(action, 0, "SET") and is_word(action, 1, "SCHEMA"):
            self._move(table, _name(action[2]), table.name)
        elif is_word(action, 0, "INHERIT", "ATTACH"):
            schema, name, _ = _read_name(action, _skip(action, 1, "PARTITION"))
            other = self._find(schema, name)
            if other is not None:
                parent, child = (other, table) if is_word(action, 0, "INHERIT") else (table, other)
                parent.children.append(child)

    def _alter_column(self, targets: list[Table], action: list[Token]) -> None:
        key = _name(action[0])
        if is_word(action, 1, "SET") and is_word(action, 2, "NOT") and is_word(action, 3, "NULL"):
            for member in targets:
                member.set_not_null(key)
        elif is_word(action, 1, "DROP") and is_word(action, 2, "NOT") and is_word(action, 3, "NULL"):
            self._allow_null(targets, key)
        elif is_word(action, 1, "TYPE") or (
            is_word(action, 1, "SET") and is_word(action, 2, "DATA") and is_word(action, 3, "TYPE")
        ):
            type_tokens = action[4:] if is_word(action, 1, "SET") else action[2:]
            type_name = read_column_type(type_tokens)
            collation = _read_collation(type_tokens)
            for member in targets:
                if key in member.columns:
                    self.domains.set_column_type(member.columns[key], type_name, collation)

    def _allow_null(self, family: list[Table], key: str | None) -> None:
        for member in family:
            for name, column in member.columns.items():
                if key is None or name == key:
                    column.not_null = False
                    column.domain_not_null = False

    def _drop_constraint(self, _table: Table, family: list[Table], constraint: str) -> None:
        # Since version 18 NOT NULL has a generated name such as orders_id_not_null. It can be shortened
        # and it survives a rename, so it does not tell the column.
        known = any(constraint in member.constraint_names or constraint in member.not_null_names for member in family)
        unknown = any(member.not_null_names.get(constraint, True) is None for member in family)
        recorded: set[str] = set()
        for member in family:
            member.constraint_names.discard(constraint)
            columns = member.not_null_names.pop(constraint, None)
            if columns:
                recorded.update(columns)
        if recorded:
            still = {key for member in family for cols in member.not_null_names.values() if cols for key in cols}
            for key in recorded - still:
                self._allow_null(family, key)
        elif unknown or (not known and "not_null" in constraint):
            self._allow_null(family, None)

    def _rename(self, table: Table, family: list[Table], action: list[Token]) -> None:
        if is_word(action, 0, "TO"):
            self._move(table, table.schema, _name(action[1]))
            return
        constraint = is_word(action, 0, "CONSTRAINT")
        action = action[1:] if constraint else action[_skip(action, 0, "COLUMN") :]
        old, new = _name(action[0]), _name(action[2])
        for member in family:
            names = member.not_null_names
            if constraint:
                known = old in member.constraint_names or old in names
                if old in member.constraint_names:
                    member.constraint_names.discard(old)
                    member.constraint_names.add(new)
                if old in names:
                    names[new] = names.pop(old)
                elif not known and "not_null" in old:
                    names[new] = None
            elif old in member.columns:
                member.columns[new] = member.columns.pop(old)
                member.columns[new].name = new
                member.not_null_names = {
                    name: ({new if key == old else key for key in cols} if cols else cols)
                    for name, cols in names.items()
                }


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def load_postgres_schema(conn: sqlite3.Connection, sql: str) -> None:
    """Create an empty SQLite table for every PostgreSQL table that has one meaning in the file."""
    schema = PostgresSchema()
    schema.read(sql)
    names = Counter(name.lower() for _, name in schema.tables)
    for table in schema.tables.values():
        key = table.name.lower()
        columns = {column.name.lower() for column in table.columns.values()}
        # The rules look a table up by its bare name and ignore case, so whatever is ambiguous then is left out.
        if (
            not table.readable
            or not columns
            or len(columns) < len(table.columns)
            or names[key] > 1
            or table.name in schema.created_twice
            or key.startswith("sqlite_")
        ):
            continue
        parts = []
        for column in table.columns.values():
            collate = ""
            if column.collation is not None:
                if column.collation.upper() != "NOCASE":
                    conn.create_collation(column.collation, lambda a, b: (a > b) - (a < b))
                collate = f" COLLATE {_quote(column.collation)}"
            parts.append(_quote(column.name) + collate + (" NOT NULL" if column.not_null else ""))
        conn.execute(f"CREATE TABLE {_quote(table.name)} ({', '.join(parts)})")
