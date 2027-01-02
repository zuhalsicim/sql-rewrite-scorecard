# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""PostgreSQL domains, kept apart from the table reader so that file stays small.

A domain is a named type with its own constraints. Only one of them changes a
column: a domain that forbids NULL makes every column of that type NOT NULL, and
ALTER DOMAIN SET NOT NULL or DROP NOT NULL moves that on the columns already
written. Nothing else about a domain is kept.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sql_rewrite_scorecard.models import Token
from sql_rewrite_scorecard.tokens import (
    find_matching_paren,
    is_punct,
    is_word,
    unwrap_parens,
)

if TYPE_CHECKING:
    from sql_rewrite_scorecard.postgres_ddl import Column, PostgresSchema


def _name(token: Token) -> str:
    kind, text = token
    return text.lower() if kind == "WORD" else text


def _is_name(tokens: list[Token], idx: int) -> bool:
    return idx < len(tokens) and tokens[idx][0] in ("WORD", "IDENT")


def _read_name(tokens: list[Token], idx: int) -> tuple[str | None, str, int]:
    """Read name or schema.name, and return the schema, the name and the index after it."""
    if not _is_name(tokens, idx):
        return None, "", idx
    first = _name(tokens[idx])
    if is_punct(tokens, idx + 1, ".") and _is_name(tokens, idx + 2):
        return first, _name(tokens[idx + 2]), idx + 3
    return None, first, idx + 1


def _skip(tokens: list[Token], idx: int, *words: str) -> int:
    while is_word(tokens, idx, *words):
        idx += 1
    return idx


def _check_forbids_null(tokens: list[Token]) -> set[str]:
    """Return the columns a CHECK expression forbids to be NULL, such as y in y IS NOT NULL.

    Only a plain name IS NOT NULL counts, alone or joined by AND at the top level, so
    CHECK (y > 0) and CHECK (y IS NOT NULL OR y > 0) forbid nothing here. A top-level
    BETWEEN or CASE is left alone too, because its ANDs do not join conjuncts.
    """
    tokens = unwrap_parens(tokens)
    conjuncts: list[list[Token]] = []
    depth = 0
    start = 0
    for idx, token in enumerate(tokens):
        if token == ("PUNCT", "("):
            depth += 1
        elif token == ("PUNCT", ")"):
            depth -= 1
        elif depth == 0 and is_word(tokens, idx, "OR", "BETWEEN", "CASE"):
            return set()
        elif depth == 0 and is_word(tokens, idx, "AND"):
            conjuncts.append(tokens[start:idx])
            start = idx + 1
    conjuncts.append(tokens[start:])
    if len(conjuncts) > 1:
        return set().union(*(_check_forbids_null(part) for part in conjuncts))
    if (
        len(tokens) == 4
        and _is_name(tokens, 0)
        and is_word(tokens, 1, "IS")
        and is_word(tokens, 2, "NOT")
        and is_word(tokens, 3, "NULL")
    ):
        return {_name(tokens[0])}
    return set()


def _forbids_null(tokens: list[Token]) -> bool:
    """Whether a domain's constraints make NULL impossible: NOT NULL, or CHECK (VALUE IS NOT NULL)."""
    depth = 0
    for idx in range(len(tokens)):
        if tokens[idx] == ("PUNCT", "("):
            depth += 1
        elif tokens[idx] == ("PUNCT", ")"):
            depth -= 1
        elif depth == 0 and is_word(tokens, idx, "NOT") and is_word(tokens, idx + 1, "NULL"):
            return True
        elif depth == 0 and is_word(tokens, idx, "CHECK") and is_punct(tokens, idx + 1, "("):
            close = find_matching_paren(tokens, idx + 1)
            names = _check_forbids_null(tokens[idx + 1 : close + 1])
            if "VALUE" in {name.upper() for name in names}:
                return True
    return False


_TYPE_STOP_WORDS = frozenset(
    {
        "COLLATE", "USING", "NOT", "NULL", "PRIMARY", "UNIQUE", "CHECK", "STORAGE", "COMPRESSION",
        "DEFAULT", "REFERENCES", "CONSTRAINT", "GENERATED", "AS", "DEFERRABLE", "INITIALLY",
    }
)


def read_column_type(tokens: list[Token]) -> tuple[str | None, str] | None:
    """Read a scalar domain/type name, returning None for arrays, modifiers, or multi-word types."""
    if not _is_name(tokens, 0):
        return None
    schema, name, pos = _read_name(tokens, 0)
    if pos < len(tokens):
        if is_punct(tokens, pos, "(") or is_word(tokens, pos, "ARRAY") or tokens[pos][0] == "IDENT":
            return None
        if tokens[pos][0] == "WORD" and not is_word(tokens, pos, *_TYPE_STOP_WORDS):
            return None
    return schema, name


_PG_BUILTIN_TYPES = frozenset(
    {
        "abstime", "aclitem", "any", "anyarray", "anycompatible", "anycompatiblearray",
        "anycompatiblemultirange", "anycompatiblenonarray", "anyelement", "anyenum",
        "anymultirange", "anynonarray", "anyrange", "bigint", "bigserial", "bit", "bool",
        "boolean", "box", "bpchar", "bytea", "char", "character", "cid", "cidr", "circle",
        "cstring", "date", "datemultirange", "daterange", "dec", "decimal", "double",
        "event_trigger", "float", "float4", "float8", "gtsvector", "inet", "int", "int2",
        "int2vector", "int4", "int4multirange", "int4range", "int8", "int8multirange",
        "int8range", "integer", "internal", "interval", "json", "jsonb", "jsonpath", "line",
        "lseg", "macaddr", "macaddr8", "money", "name", "nchar", "numeric", "nummultirange",
        "numrange", "nvarchar", "oid", "oidvector", "opaque", "path", "point", "polygon",
        "real", "record", "refcursor", "regclass", "regcollation", "regconfig",
        "regdictionary", "regnamespace", "regoper", "regoperator", "regproc",
        "regprocedure", "regrole", "regtype", "reltime", "serial", "serial2", "serial4",
        "serial8", "smallint", "smallserial", "smgr", "text", "tid", "time", "timestamp",
        "timestamptz", "timetz", "tinterval", "trigger", "tsmultirange", "tsquery",
        "tsrange", "tstzmultirange", "tstzrange", "tsvector", "txid_snapshot", "unknown",
        "uuid", "varbit", "varchar", "void", "xid", "xid8", "xml",
    }
)


def _is_uncertain_builtin(name: str) -> bool:
    """Return True when an unqualified name may resolve to a pg_catalog built-in, alias, or array type."""
    lowered = name.lower()
    return lowered in _PG_BUILTIN_TYPES or lowered.startswith(("_", "pg_"))


class Domains:
    """The domains of a schema file, and whether each one forbids NULL."""

    def __init__(self) -> None:
        self.forbidden: dict[tuple[str | None, str], bool] = {}
        self.base_types: dict[tuple[str | None, str], tuple[str | None, str] | None] = {}

    def read(self, schema: PostgresSchema, tokens: list[Token]) -> bool:
        """Handle a CREATE DOMAIN or ALTER DOMAIN statement, and say whether this was one."""
        if is_word(tokens, 0, "CREATE"):
            idx = 1
            while is_word(tokens, idx, "GLOBAL", "LOCAL", "TEMP", "TEMPORARY", "UNLOGGED", "FOREIGN"):
                idx += 1
            if is_word(tokens, idx, "DOMAIN"):
                self._create(schema, tokens, _skip(tokens, idx + 1, "IF", "NOT", "EXISTS"))
                return True
        elif is_word(tokens, 0, "ALTER"):
            idx = _skip(tokens, 1, "FOREIGN")
            if is_word(tokens, idx, "DOMAIN"):
                self._alter(schema, tokens, idx + 1)
                return True
        return False

    def _resolve_key(self, schema: str | None, name: str) -> tuple[str | None, str] | None:
        if schema is None and _is_uncertain_builtin(name):
            return None
        if (schema, name) in self.forbidden:
            return (schema, name)
        if schema == "public" and (None, name) in self.forbidden:
            return (None, name)
        if schema is None:
            matches = [key for key in self.forbidden if key[1] == name]
            if len(matches) == 1 and matches[0][0] == "public":
                return matches[0]
        return None

    def forbids(
        self, schema: str | None, name: str, _seen: frozenset[tuple[str | None, str]] = frozenset()
    ) -> bool | None:
        """Whether a domain forbids NULL, or None when the file does not declare it."""
        key = self._resolve_key(schema, name)
        if key is None or key in _seen:
            return None
        if self.forbidden[key]:
            return True
        base = self.base_types.get(key)
        if base is not None:
            return bool(self.forbids(*base, _seen | {key}))
        return False

    def _create(self, schema: PostgresSchema, tokens: list[Token], idx: int) -> None:
        domain, name, idx = _read_name(tokens, idx)
        if is_word(tokens, idx, "AS"):
            idx += 1
        self.base_types[domain, name] = read_column_type(tokens[idx:])
        self.forbidden[domain, name] = _forbids_null(tokens[idx:])
        self._apply(schema, domain, name)

    def _set_forbidden(self, domain: str | None, name: str, value: bool) -> None:
        """Update domain nullability on the canonical entry (and any existing public/unqualified alias)."""
        target = (domain, name)
        if target not in self.forbidden:
            alias = self._resolve_key(domain, name)
            if alias is not None:
                target = alias
        self.forbidden[target] = value
        if target[0] is None and ("public", name) in self.forbidden:
            self.forbidden["public", name] = value
        elif target[0] == "public" and (None, name) in self.forbidden:
            self.forbidden[None, name] = value

    def _alter(self, schema: PostgresSchema, tokens: list[Token], idx: int) -> None:
        domain, name, idx = _read_name(tokens, idx)
        action = tokens[idx:]
        if is_word(action, 0, "SET") and is_word(action, 1, "NOT") and is_word(action, 2, "NULL"):
            self._set_forbidden(domain, name, True)
        elif is_word(action, 0, "DROP") and is_word(action, 1, "NOT") and is_word(action, 2, "NULL"):
            self._set_forbidden(domain, name, False)
        elif is_word(action, 0, "ADD"):
            if is_word(action, 1, "CONSTRAINT") and _is_name(action, 2):
                action = action[3:]
            if is_word(action, 0, "NOT") and is_word(action, 1, "NULL"):
                self._set_forbidden(domain, name, True)
            elif is_word(action, 0, "CHECK") and _forbids_null(action):
                self._set_forbidden(domain, name, True)
            else:
                return
        else:
            return  # RENAME, OWNER and DEFAULT say nothing about NULL
        self._apply(schema, domain, name)

    def _apply(self, schema: PostgresSchema, _domain: str | None, _name: str) -> None:
        """Carry each domain's NOT NULL to its columns, and take it back on DROP NOT NULL."""
        for table in schema.tables.values():
            for column in table.columns.values():
                if column.type_name is None:
                    continue
                forbids = self.forbids(*column.type_name)
                if forbids is None:
                    continue
                if forbids and not column.not_null:
                    column.not_null = True
                    column.domain_not_null = True
                elif not forbids and column.domain_not_null:
                    column.not_null = False
                    column.domain_not_null = False

    def set_column_type(
        self, column: Column, type_name: tuple[str | None, str] | None, collation: str | None
    ) -> None:
        """Update a column's type, collation, and domain-derived NOT NULL state."""
        column.collation = collation
        column.type_name = type_name
        if column.domain_not_null:
            column.not_null = False
            column.domain_not_null = False
        if type_name is not None and self.forbids(*type_name) and not column.not_null:
            column.not_null = True
            column.domain_not_null = True
