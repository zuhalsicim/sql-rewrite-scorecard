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
    # Consume the entire parameter even without a Tcl suffix. A trailing $
    # or :: belongs to the name and must not hide a following operator.
    | (?P<BIND_NAME>(?:(?<!:):|[@$#])(?:[\w$\x80-\U0010ffff]|::)++(?:\([^\t-\r )]*\))?)
    | (?P<NUM>[0-9]+(?:\.[0-9]*)?)
    | (?P<OP>==|<>|!=|<=|>=|=|<|>)
    | (?P<WORD>[A-Za-z_\x80-\U0010ffff][\w$\x80-\U0010ffff]*)
    | (?P<PUNCT>[(),;.])
    | (?P<OTHER>.)
    """,
    re.VERBOSE,
)

FROM_STOP_KEYWORDS = frozenset(
    {"WHERE", "GROUP", "HAVING", "WINDOW", "ORDER", "LIMIT", "UNION", "INTERSECT", "EXCEPT", "VALUES"}
)
JOIN_START_KEYWORDS = frozenset({"JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "NATURAL", "OUTER"})
NON_ALIAS_KEYWORDS = (
    FROM_STOP_KEYWORDS | JOIN_START_KEYWORDS
    | frozenset({"ON", "USING", "SET", "INTO", "FOR", "FETCH", "OFFSET", "ISNULL", "NOTNULL"})
)
LHS_BOUNDARY_WORDS = frozenset(
    {"WHERE", "AND", "OR", "NOT", "ON", "HAVING", "WHEN", "THEN", "ELSE", "CASE", "SELECT", "DISTINCT", "ALL"}
)
LITERAL_KEYWORDS = frozenset({"NULL", "TRUE", "FALSE", "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP"})
CLAUSE_STOP_KEYWORDS = frozenset(
    {"WHERE", "GROUP", "HAVING", "WINDOW", "ORDER", "LIMIT", "UNION", "INTERSECT", "EXCEPT", "FETCH", "OFFSET", "FOR"}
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
        if kind == "OP" and text == "==":
            # SQLite accepts both spellings of equality.
            tokens.append(("OP", "="))
        elif kind == "DQUOTE":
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
    """Match keywords, excluding parameter names and qualified identifiers."""
    if idx >= len(tokens):
        return False
    kind, val = tokens[idx]
    # SQLite folds ASCII only. Uppercasing a column like lımıt can invent a keyword.
    if kind != "WORD" or not val.isascii() or val.upper() not in words:
        return False
    return idx == 0 or not is_punct(tokens, idx - 1, ".")


def is_punct(tokens: list[Token], idx: int, ch: str) -> bool:
    return idx < len(tokens) and tokens[idx] == ("PUNCT", ch)


def is_function_call(tokens: list[Token], idx: int, name: str) -> bool:
    """Recognize a quoted or unquoted function name followed by an opening parenthesis."""
    if not 0 <= idx < len(tokens):
        return False
    kind, value = tokens[idx]
    return kind in ("WORD", "IDENT") and value.upper() == name.upper() and is_punct(tokens, idx + 1, "(")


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


def _is_join_boundary(tokens: list[Token], pos: int) -> bool:
    if is_word(tokens, pos, "NATURAL"):
        pos += 1
    if is_word(tokens, pos, "LEFT", "RIGHT", "FULL"):
        pos += 1 + int(is_word(tokens, pos + 1, "OUTER"))
    elif is_word(tokens, pos, "INNER", "CROSS"):
        pos += 1
    return is_word(tokens, pos, "JOIN")


def _after_expression(tokens: list[Token], pos: int) -> bool:
    """A clause boundary or CASE terminator cannot occur where an operand is required."""
    if pos == 0:
        return False
    kind, value = tokens[pos - 1]
    if kind == "OP" or (kind == "OTHER" and value != "?") or (kind == "PUNCT" and value != ")"):
        return False
    if kind != "WORD":
        return True
    if is_word(tokens, pos - 1, "LIKE", "GLOB", "MATCH", "REGEXP", "ESCAPE"):
        # ELSE match END uses a column. A pattern operator (including NOT LIKE)
        # still needs its right operand, even when the left side is a parameter.
        return pos > 1 and is_word(tokens, pos - 2, "THEN", "ELSE")
    return not is_word(
        tokens, pos - 1, "WHERE", "ON", "HAVING", "AND", "OR", "NOT", "IS", "FROM", "BETWEEN", "COLLATE",
        "IN", "CASE", "WHEN", "THEN", "ELSE",
    )


def is_case_end(tokens: list[Token], pos: int) -> bool:
    """SQLite permits end and t.end as columns inside a CASE expression."""
    return is_word(tokens, pos, "END") and _after_expression(tokens, pos)


def _ends_clause(tokens: list[Token], pos: int) -> bool:
    # Treat a bare column as part of the predicate so we don't lose a trailing OR.
    if is_word(tokens, pos, "WINDOW", "OFFSET", "FETCH", "FOR"):
        return _after_expression(tokens, pos)
    return is_word(tokens, pos, *CLAUSE_STOP_KEYWORDS)


def extract_clause_slices(tokens: list[Token], target_keywords: frozenset[str]) -> list[list[Token]]:
    clauses: list[list[Token]] = []
    pos = depth = 0
    while pos < len(tokens):
        if is_punct(tokens, pos, "("):
            depth += 1
        elif is_punct(tokens, pos, ")"):
            depth = max(0, depth - 1)
        elif depth == 0 and is_word(tokens, pos, *target_keywords):
            stop_at_join = tokens[pos][1].upper() == "ON"
            pos += 1
            clause_start = pos
            inner_depth = 0
            while pos < len(tokens):
                if is_punct(tokens, pos, "("):
                    inner_depth += 1
                elif is_punct(tokens, pos, ")"):
                    if inner_depth == 0:
                        break
                    inner_depth -= 1
                elif inner_depth == 0 and (
                    is_punct(tokens, pos, ";")
                    or _ends_clause(tokens, pos)
                    or (stop_at_join and _is_join_boundary(tokens, pos))
                ):
                    break
                pos += 1
            if pos > clause_start:
                clauses.append(tokens[clause_start:pos])
            continue
        pos += 1
    return clauses


def is_from_clause(tokens: list[Token], pos: int) -> bool:
    """Exclude the FROM in IS [NOT] DISTINCT FROM, but allow a DISTINCT alias."""
    if not is_word(tokens, pos, "FROM"):
        return False
    if pos < 2 or not is_word(tokens, pos - 1, "DISTINCT"):
        return True
    return not (
        is_word(tokens, pos - 2, "IS")
        or (pos >= 3 and is_word(tokens, pos - 2, "NOT") and is_word(tokens, pos - 3, "IS"))
    )


def runs_before_grouping(tokens: list[Token], idx: int) -> bool:
    """Return True if position idx of a SELECT lies in FROM or WHERE, where no total row exists yet."""
    depth = 0
    seen_from = False
    for pos in range(idx):
        if is_punct(tokens, pos, "("):
            depth += 1
        elif is_punct(tokens, pos, ")"):
            depth -= 1
        elif depth == 0 and is_from_clause(tokens, pos):
            seen_from = True
        elif depth == 0 and is_word(tokens, pos, "GROUP"):
            return False
    return seen_from


def top_level_positions(tokens: list[Token]) -> list[int]:
    """Operator candidates outside parentheses and CASE expressions."""
    positions: list[int] = []
    parens = cases = 0
    for idx in range(len(tokens)):
        if is_punct(tokens, idx, "("):
            parens += 1
        elif is_punct(tokens, idx, ")"):
            parens = max(0, parens - 1)
        elif not parens:
            if is_word(tokens, idx, "CASE"):
                cases += 1
            elif cases and is_case_end(tokens, idx):
                cases -= 1
            elif not cases:
                positions.append(idx)
    # An ambiguous CASE can hide a later OR. Do not prove anything from its prefix.
    return [] if cases else positions


def split_top_level_bool(tokens: list[Token], keyword: str) -> list[list[Token]]:
    parts: list[list[Token]] = []
    start = 0
    in_between = False
    for idx in top_level_positions(tokens):
        if is_word(tokens, idx, "BETWEEN"):
            in_between = True
        elif is_word(tokens, idx, "AND", "OR"):
            separator = in_between and is_word(tokens, idx, "AND")
            in_between = False
            if not separator and is_word(tokens, idx, keyword):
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
    op_idx: int | None = None
    for idx in top_level_positions(unwrapped):
        kind, val = unwrapped[idx]
        if kind == "OP" and val in COMPARISON_OPS:
            if op_idx is not None:
                return None
            op_idx = idx
    if op_idx is None or op_idx == 0 or op_idx == len(unwrapped) - 1:
        return None
    return unwrapped[:op_idx], unwrapped[op_idx][1], unwrapped[op_idx + 1 :]


def is_is_null_predicate(tokens: list[Token]) -> bool:
    for idx in top_level_positions(tokens):
        if is_word(tokens, idx, "IS"):
            rhs = idx + 1 + int(is_word(tokens, idx + 1, "NOT"))
            if is_word(tokens, rhs, "NULL"):
                return True
    return False


def extract_case_when_predicates(tokens: list[Token]) -> list[list[Token]]:
    """Return the predicate tokens between WHEN and THEN of every CASE expression."""
    predicates: list[list[Token]] = []
    depth = 0
    pos = 0
    end = len(tokens)
    while pos < end:
        if is_punct(tokens, pos, "("):
            depth += 1
            pos += 1
            continue
        if is_punct(tokens, pos, ")"):
            depth = max(0, depth - 1)
            pos += 1
            continue
        if is_word(tokens, pos, "WHEN"):
            base = depth
            start = pos + 1
            inner = pos
            while inner < end:
                if is_punct(tokens, inner, "("):
                    depth += 1
                elif is_punct(tokens, inner, ")"):
                    depth = max(0, depth - 1)
                elif depth == base and is_word(tokens, inner, "THEN"):
                    break
                inner += 1
            predicate = tokens[start:inner]
            if predicate:
                predicates.append(predicate)
            depth = base
            pos = inner + 1 if inner < end else end
            continue
        pos += 1
    return predicates
