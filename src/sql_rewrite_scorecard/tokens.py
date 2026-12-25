# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""SQL tokenization, parenthesis matching, and top-level boolean/clause slicing."""

from __future__ import annotations

import re

from sql_rewrite_scorecard.models import Token

TOKEN_RE = re.compile(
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
    | (?P<WORD>[^\W\d][\w$]*)
    | (?P<PUNCT>[(),;.])
    | (?P<OTHER>.)
    """,
    re.VERBOSE,
)

FROM_STOP_KEYWORDS = frozenset(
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
JOIN_START_KEYWORDS = frozenset({"JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "NATURAL", "OUTER"})
NON_ALIAS_KEYWORDS = (
    FROM_STOP_KEYWORDS | JOIN_START_KEYWORDS | frozenset({"ON", "USING", "SET", "INTO", "FOR", "FETCH", "OFFSET"})
)
LHS_BOUNDARY_WORDS = frozenset(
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
LITERAL_KEYWORDS = frozenset(
    {
        "NULL",
        "TRUE",
        "FALSE",
        "CURRENT_DATE",
        "CURRENT_TIME",
        "CURRENT_TIMESTAMP",
    }
)
CLAUSE_STOP_KEYWORDS = frozenset(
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
COMPARISON_OPS = frozenset({"=", "<>", "!=", "<", "<=", ">", ">="})
FLIPPED_OPS: dict[str, str] = {
    "=": "=",
    "<>": "<>",
    "!=": "!=",
    "<": ">",
    "<=": ">=",
    ">": "<",
    ">=": "<=",
}


def tokenize_sql(sql: str) -> list[Token]:
    """Tokenize SQL text while stripping whitespace and SQL comments."""
    tokens: list[Token] = []
    for match in TOKEN_RE.finditer(sql):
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


def split_sql_statements(sql: str) -> list[tuple[int, str]]:
    """Split SQL text on top-level semicolons outside quotes and comments."""
    statements: list[tuple[int, str]] = []
    stmt_start: int | None = None
    stmt_end = 0
    line = 1
    counted = 0  # line is the line number of this position
    for match in TOKEN_RE.finditer(sql):
        kind = match.lastgroup
        if kind in ("WS", "LCOMMENT", "BCOMMENT") or kind is None:
            continue
        if kind == "PUNCT" and match.group() == ";":
            if stmt_start is not None:
                statements.append((line, sql[stmt_start:stmt_end].strip()))
                stmt_start = None
            continue
        if stmt_start is None:
            stmt_start = match.start()
            line += sql.count("\n", counted, stmt_start)
            counted = stmt_start
        stmt_end = match.end()
    if stmt_start is not None:
        statements.append((line, sql[stmt_start:stmt_end].strip()))
    return statements


def is_word(tokens: list[Token], idx: int, *words: str) -> bool:
    if idx >= len(tokens):
        return False
    kind, val = tokens[idx]
    return kind == "WORD" and val.upper() in words


def is_punct(tokens: list[Token], idx: int, ch: str) -> bool:
    return idx < len(tokens) and tokens[idx] == ("PUNCT", ch)


def find_matching_paren(tokens: list[Token], open_idx: int) -> int:
    depth = 0
    for idx in range(open_idx, len(tokens)):
        if tokens[idx] == ("PUNCT", "("):
            depth += 1
        elif tokens[idx] == ("PUNCT", ")"):
            depth -= 1
            if depth == 0:
                return idx
    raise ValueError("Unmatched parenthesis in SQL query.")


def find_matching_open_paren(tokens: list[Token], close_idx: int) -> int | None:
    depth = 0
    for idx in range(close_idx, -1, -1):
        if is_punct(tokens, idx, ")"):
            depth += 1
        elif is_punct(tokens, idx, "("):
            depth -= 1
            if depth == 0:
                return idx
    return None


def unwrap_parens(tokens: list[Token]) -> list[Token]:
    """Remove the parentheses around the whole expression, reading the tokens only once."""
    if not is_punct(tokens, 0, "("):
        return tokens
    open_idxs: list[int] = []
    close_of: dict[int, int] = {}
    for idx, token in enumerate(tokens):
        if token == ("PUNCT", "("):
            open_idxs.append(idx)
        elif token == ("PUNCT", ")") and open_idxs:
            close_of[open_idxs.pop()] = idx
    start, end = 0, len(tokens)
    while end - start >= 2 and tokens[start] == ("PUNCT", "("):
        if start not in close_of:
            raise ValueError("Unmatched parenthesis in SQL query.")
        if close_of[start] != end - 1:
            break
        start, end = start + 1, end - 1
    return tokens[start:end]


def is_subquery_tokens(tokens: list[Token]) -> bool:
    unwrapped = unwrap_parens(tokens)
    if is_punct(unwrapped, 0, "("):
        close_idx = find_matching_paren(unwrapped, 0)
        return is_word(unwrapped, close_idx + 1, "UNION", "INTERSECT", "EXCEPT") and is_subquery_tokens(
            unwrapped[1:close_idx]
        )
    return is_word(unwrapped, 0, "SELECT", "WITH")


def format_tokens(tokens: list[Token]) -> str:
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


def is_null_literal(tokens: list[Token]) -> bool:
    unwrapped = unwrap_parens(tokens)
    return len(unwrapped) == 1 and unwrapped[0][0] == "WORD" and unwrapped[0][1].upper() == "NULL"


def normalize_literal(tokens: list[Token]) -> str:
    unwrapped = unwrap_parens(tokens)
    if len(unwrapped) == 1 and unwrapped[0][0] == "WORD":
        return unwrapped[0][1].upper()
    return format_tokens(unwrapped)


def split_top_level_commas(tokens: list[Token]) -> list[list[Token]]:
    items: list[list[Token]] = []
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


def extract_clause_slices(tokens: list[Token], target_keywords: frozenset[str]) -> list[list[Token]]:
    clauses: list[list[Token]] = []
    pos = 0
    end = len(tokens)
    depth = 0
    while pos < end:
        if is_punct(tokens, pos, "("):
            depth += 1
            pos += 1
            continue
        if is_punct(tokens, pos, ")"):
            depth = max(0, depth - 1)
            pos += 1
            continue
        if depth == 0 and tokens[pos][0] == "WORD" and tokens[pos][1].upper() in target_keywords:
            clause_start = pos + 1
            pos = clause_start
            inner_depth = 0
            while pos < end:
                if is_punct(tokens, pos, "("):
                    inner_depth += 1
                elif is_punct(tokens, pos, ")"):
                    if inner_depth == 0:
                        break
                    inner_depth -= 1
                elif inner_depth == 0 and (is_punct(tokens, pos, ";") or is_word(tokens, pos, *CLAUSE_STOP_KEYWORDS)):
                    break
                pos += 1
            clause_tokens = tokens[clause_start:pos]
            if clause_tokens:
                clauses.append(clause_tokens)
            continue
        pos += 1
    return clauses


def runs_before_grouping(tokens: list[Token], idx: int) -> bool:
    """Return True if position idx of a SELECT lies in FROM or WHERE, where no total row exists yet."""
    depth = 0
    seen_from = False
    for pos in range(idx):
        if is_punct(tokens, pos, "("):
            depth += 1
        elif is_punct(tokens, pos, ")"):
            depth -= 1
        elif depth == 0 and is_word(tokens, pos, "FROM"):
            seen_from = True
        elif depth == 0 and is_word(tokens, pos, "GROUP"):
            return False
    return seen_from


def split_top_level_bool(tokens: list[Token], keyword: str) -> list[list[Token]]:
    parts: list[list[Token]] = []
    start = 0
    paren_depth = 0
    case_depth = 0
    in_between = False
    for idx in range(len(tokens)):
        if is_punct(tokens, idx, "("):
            paren_depth += 1
        elif is_punct(tokens, idx, ")"):
            paren_depth = max(0, paren_depth - 1)
        elif paren_depth == 0:
            if is_word(tokens, idx, "CASE"):
                case_depth += 1
            elif is_word(tokens, idx, "END"):
                case_depth = max(0, case_depth - 1)
            elif case_depth == 0:
                if is_word(tokens, idx, "BETWEEN"):
                    in_between = True
                elif is_word(tokens, idx, "AND"):
                    if in_between:
                        in_between = False
                    elif keyword == "AND":
                        if idx > start:
                            parts.append(tokens[start:idx])
                        start = idx + 1
                elif is_word(tokens, idx, "OR"):
                    in_between = False
                    if keyword == "OR":
                        if idx > start:
                            parts.append(tokens[start:idx])
                        start = idx + 1
    if start < len(tokens):
        parts.append(tokens[start:])
    return parts


def strip_leading_not(tokens: list[Token]) -> list[Token]:
    cur = unwrap_parens(tokens)
    while is_word(cur, 0, "NOT"):
        cur = unwrap_parens(cur[1:])
    return cur


def collect_atomic_predicates(tokens: list[Token]) -> list[list[Token]]:
    unwrapped = unwrap_parens(tokens)
    if not unwrapped:
        return []
    or_parts = split_top_level_bool(unwrapped, "OR")
    if len(or_parts) > 1:
        atoms: list[list[Token]] = []
        for part in or_parts:
            atoms.extend(collect_atomic_predicates(part))
        return atoms
    and_parts = split_top_level_bool(unwrapped, "AND")
    if len(and_parts) > 1:
        atoms = []
        for part in and_parts:
            atoms.extend(collect_atomic_predicates(part))
        return atoms
    stripped = strip_leading_not(unwrapped)
    if len(stripped) < len(unwrapped):
        return collect_atomic_predicates(stripped)
    return [unwrapped]


def parse_simple_comparison(tokens: list[Token]) -> tuple[list[Token], str, list[Token]] | None:
    unwrapped = unwrap_parens(tokens)
    if not unwrapped or is_word(unwrapped, 0, "NOT"):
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
            elif case_depth == 0 and kind == "OP" and val in COMPARISON_OPS:
                if op_idx is not None:
                    return None
                op_idx = idx
    if op_idx is None or op_idx == 0 or op_idx == len(unwrapped) - 1:
        return None
    return unwrapped[:op_idx], unwrapped[op_idx][1], unwrapped[op_idx + 1 :]


def is_is_null_predicate(tokens: list[Token]) -> bool:
    paren_depth = 0
    case_depth = 0
    for idx in range(len(tokens)):
        if is_punct(tokens, idx, "("):
            paren_depth += 1
        elif is_punct(tokens, idx, ")"):
            paren_depth = max(0, paren_depth - 1)
        elif paren_depth == 0:
            if is_word(tokens, idx, "CASE"):
                case_depth += 1
            elif is_word(tokens, idx, "END"):
                case_depth = max(0, case_depth - 1)
            elif case_depth == 0 and is_word(tokens, idx, "IS"):
                if is_word(tokens, idx + 1, "NULL"):
                    return True
                if is_word(tokens, idx + 1, "NOT") and is_word(tokens, idx + 2, "NULL"):
                    return True
    return False
