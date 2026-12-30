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
    from sql_rewrite_scorecard.postgres_ddl import PostgresSchema


def _name(token: Token) -> str:
    return str(token[1])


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


class Domains:
    """The domains of a schema file, and whether each one forbids NULL."""

    def __init__(self) -> None:
        self.forbidden: dict[tuple[str | None, str], bool] = {}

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

    def forbids(self, schema: str | None, name: str) -> bool | None:
        """Whether a domain forbids NULL, or None when the file does not declare it."""
        if (schema, name) in self.forbidden:
            return self.forbidden[schema, name]
        # A file can write public.posint in one place and posint in another.
        same = [value for (_, other), value in self.forbidden.items() if other == name]
        return same[0] if len(same) == 1 else None

    def _create(self, schema: PostgresSchema, tokens: list[Token], idx: int) -> None:
        domain, name, idx = _read_name(tokens, idx)
        # The base type is skipped: only the constraints decide whether the domain forbids NULL.
        self.forbidden[domain, name] = _forbids_null(tokens[idx:])
        self._apply(schema, domain, name)

    def _alter(self, schema: PostgresSchema, tokens: list[Token], idx: int) -> None:
        domain, name, idx = _read_name(tokens, idx)
        action = tokens[idx:]
        if is_word(action, 0, "SET") and is_word(action, 1, "NOT") and is_word(action, 2, "NULL"):
            self.forbidden[domain, name] = True
        elif is_word(action, 0, "DROP") and is_word(action, 1, "NOT") and is_word(action, 2, "NULL"):
            self.forbidden[domain, name] = False
        elif is_word(action, 0, "ADD"):
            if is_word(action, 1, "CONSTRAINT") and _is_name(action, 2):
                action = action[3:]
            if is_word(action, 0, "NOT") and is_word(action, 1, "NULL"):
                self.forbidden[domain, name] = True
            elif is_word(action, 0, "CHECK") and _forbids_null(action):
                self.forbidden[domain, name] = True
            else:
                return
        else:
            return  # RENAME, OWNER and DEFAULT say nothing about NULL
        self._apply(schema, domain, name)

    def _apply(self, schema: PostgresSchema, domain: str | None, name: str) -> None:
        """Carry a domain's NOT NULL to its columns, and take it back on DROP NOT NULL."""
        forbids = self.forbidden.get((domain, name))
        if forbids is None:
            forbids = self.forbids(domain, name)
        for table in schema.tables.values():
            for column in table.columns.values():
                if column.type_name is None or self.forbids(*column.type_name) is None:
                    continue
                if not self._same(column.type_name, (domain, name)):
                    continue
                if forbids and not column.not_null:
                    column.not_null = True
                    column.domain_not_null = True
                elif not forbids and column.domain_not_null:
                    column.not_null = False
                    column.domain_not_null = False

    def _same(self, first: tuple[str | None, str], second: tuple[str | None, str]) -> bool:
        if first[1] != second[1]:
            return False
        return first[0] == second[0] or first[0] is None or second[0] is None
