# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Schema- and scope-aware WHERE IS NOT NULL filter matching for Rule 10."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from sql_rewrite_scorecard.ast_visitors import parse_join_op, parse_optional_alias, skip_join_condition
from sql_rewrite_scorecard.models import JoinNode, Token
from sql_rewrite_scorecard.nullability import is_shadowed_bool_column, unverified_projection
from sql_rewrite_scorecard.sqlite_names import ref_key, sqlite_name_key
from sql_rewrite_scorecard.subquery_sites import parse_bare_column_ref
from sql_rewrite_scorecard.tokens import (
    FROM_STOP_KEYWORDS,
    extract_clause_slices,
    find_matching_paren,
    is_from_clause,
    is_punct,
    is_subquery_tokens,
    is_word,
    split_top_level_bool,
    unwrap_parens,
)

# Normalized (schema_lower | None, qualifier_lower | None, column_lower)
SchemaColumnRef = tuple[str | None, str | None, str]


@dataclass(frozen=True)
class Rule10WhereContext:
    """Same-scope WHERE IS NOT NULL filters and FROM source schema identities for Rule 10."""

    filters: tuple[SchemaColumnRef, ...]
    from_sources: tuple[tuple[str | None, str | None], ...]
    from_verified: bool


def parse_schema_column_ref(
    tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> SchemaColumnRef | None:
    """Parse a bare column ref preserving any explicit schema qualifier.

    Unquoted TRUE/FALSE are recognized only when schema-aware lookup confirms
    they shadow a real column on a source in `node`.
    """
    unwrapped = unwrap_parens(tokens)
    shadowed = is_shadowed_bool_column(unwrapped, node, tables, columns)
    if shadowed is not None:
        return None, None, shadowed[1].lower()
    ref = parse_bare_column_ref(unwrapped)
    if ref is None:
        return None
    schema = sqlite_name_key(unwrapped[0][1]) if len(unwrapped) == 5 else None
    return schema, *ref_key(ref)


def _at_from_boundary(tokens: list[Token], pos: int, end: int) -> bool:
    return (
        pos >= end
        or is_punct(tokens, pos, ";")
        or is_punct(tokens, pos, ")")
        or is_word(tokens, pos, *FROM_STOP_KEYWORDS)
    )


def _is_column_alias_list(tokens: list[Token]) -> bool:
    """Return True only for a non-empty comma-separated list of identifier tokens."""
    if not tokens or len(tokens) % 2 == 0:
        return False
    return all(
        (tokens[idx][0] in ("WORD", "IDENT") if idx % 2 == 0 else is_punct(tokens, idx, ","))
        for idx in range(len(tokens))
    )


def _skip_column_alias_list(tokens: list[Token], pos: int, end: int, alias: str | None) -> tuple[int, bool]:
    if pos >= end or not is_punct(tokens, pos, "("):
        return pos, True
    if alias is None:
        return pos, False
    close = find_matching_paren(tokens, pos)
    if close >= end or not _is_column_alias_list(tokens[pos + 1 : close]):
        return pos, False
    return close + 1, True


def _collect_from_sources(
    tokens: list[Token], start: int, end: int
) -> tuple[list[tuple[str | None, str | None]], bool]:
    """Collect (schema_lower | None, effective_alias_lower | None) and whether FROM parsed cleanly."""
    sources: list[tuple[str | None, str | None]] = []
    pos = start
    if _at_from_boundary(tokens, pos, end):
        return sources, False
    while pos < end:
        if is_punct(tokens, pos, "("):
            close = find_matching_paren(tokens, pos)
            inner = tokens[pos + 1 : close]
            alias, next_pos = parse_optional_alias(tokens, close + 1)
            next_pos, col_list_ok = _skip_column_alias_list(tokens, next_pos, end, alias)
            if not col_list_ok:
                return [], False
            if is_subquery_tokens(inner):
                sources.append((None, alias))
            else:
                inner_sources, inner_ok = _collect_from_sources(inner, 0, len(inner))
                if not inner_ok:
                    return [], False
                sources.extend([(None, alias)] if alias is not None else inner_sources)
            pos = next_pos
        elif tokens[pos][0] in ("WORD", "IDENT"):
            schema: str | None = None
            table = sqlite_name_key(tokens[pos][1])
            pos += 1
            if pos + 1 < end and is_punct(tokens, pos, ".") and tokens[pos + 1][0] in ("WORD", "IDENT"):
                schema = table
                table = sqlite_name_key(tokens[pos + 1][1])
                pos += 2
            if pos < end and is_punct(tokens, pos, "("):
                pos = find_matching_paren(tokens, pos) + 1
            alias, pos = parse_optional_alias(tokens, pos)
            pos, col_list_ok = _skip_column_alias_list(tokens, pos, end, alias)
            if not col_list_ok:
                return [], False
            sources.append((schema, table if alias is None else alias))
        else:
            return [], False
        pos = skip_join_condition(tokens, pos, end)
        if _at_from_boundary(tokens, pos, end):
            return sources, True
        join_kind, next_pos = parse_join_op(tokens, pos)
        if join_kind is None or _at_from_boundary(tokens, next_pos, end):
            return [], False
        pos = next_pos
    return sources, True


def _extract_top_level_from_sources(
    branch_tokens: list[Token],
) -> tuple[tuple[tuple[str | None, str | None], ...], bool]:
    depth = 0
    for idx in range(len(branch_tokens)):
        if is_punct(branch_tokens, idx, "("):
            depth += 1
        elif is_punct(branch_tokens, idx, ")"):
            depth = max(0, depth - 1)
        elif depth == 0 and is_from_clause(branch_tokens, idx):
            sources, verified = _collect_from_sources(branch_tokens, idx + 1, len(branch_tokens))
            return tuple(sources), verified
    return (), False


def iter_where_not_null_operands(tokens: list[Token]) -> list[list[Token]]:
    """Return operand token slices from top-level WHERE AND `... IS NOT NULL` conjuncts."""
    operands: list[list[Token]] = []
    for where in extract_clause_slices(tokens, frozenset({"WHERE"})):
        pending = [where]
        while pending:
            part = unwrap_parens(pending.pop())
            if len(split_top_level_bool(part, "OR")) > 1:
                continue
            and_parts = split_top_level_bool(part, "AND")
            if len(and_parts) > 1:
                pending.extend(reversed(and_parts))
                continue
            if (
                len(part) >= 4
                and is_word(part, len(part) - 3, "IS")
                and is_word(part, len(part) - 2, "NOT")
                and is_word(part, len(part) - 1, "NULL")
            ):
                operands.append(part[:-3])
    return operands


def build_rule10_where_context(
    branch_tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> Rule10WhereContext:
    """Build same-scope WHERE IS NOT NULL filter context for Rule 10."""
    filters: list[SchemaColumnRef] = []
    for operand in iter_where_not_null_operands(branch_tokens):
        parsed = parse_schema_column_ref(operand, node, tables, columns)
        if parsed is not None:
            filters.append(parsed)
    from_sources, from_verified = _extract_top_level_from_sources(branch_tokens)
    return Rule10WhereContext(
        filters=tuple(filters),
        from_sources=from_sources,
        from_verified=from_verified,
    )


def is_rule10_where_filtered(
    lhs_tokens: list[Token],
    rhs_tokens: list[Token],
    resolved_key: tuple[str, str, str | None],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    context: Rule10WhereContext,
) -> bool:
    """Return True only when a same-scope WHERE IS NOT NULL filter provably matches this column."""
    if not context.from_verified or not context.filters:
        return False
    lhs_parsed = parse_schema_column_ref(lhs_tokens, node, tables, columns)
    rhs_parsed = parse_schema_column_ref(rhs_tokens, node, tables, columns)
    if lhs_parsed is None or rhs_parsed is None:
        return False
    lhs_schema, _, _ = lhs_parsed
    rhs_schema, _, _ = rhs_parsed
    if lhs_schema != rhs_schema:
        return False

    target_table, target_col, target_alias = resolved_key
    target_eff_alias = target_table if target_alias is None else target_alias
    alias_counts = Counter(alias for _, alias in context.from_sources if alias is not None)
    schema_alias_counts = Counter(context.from_sources)
    alias_collides = alias_counts[target_eff_alias] > 1

    # When multiple FROM sources share the same effective alias (e.g. `FROM main.a, temp.a`),
    # only matching explicit schema qualifiers on a unique (schema, alias) source can prove identity.
    if alias_collides and (lhs_schema is None or schema_alias_counts[(lhs_schema, target_eff_alias)] != 1):
        return False

    for flt_schema, flt_qual, flt_col in context.filters:
        if flt_col != target_col:
            continue
        if flt_qual is None:
            if lhs_schema is not None or alias_collides:
                continue
            if unverified_projection((None, flt_col), node, tables) is not None:
                continue
            matching = [
                (tbl, alias)
                for tbl, alias in node.sources
                if tbl is not None and tbl in tables and flt_col in columns[tbl]
            ]
            if len(matching) != 1:
                continue
            m_tbl, m_alias = matching[0]
            m_alias_out = m_alias if m_alias != m_tbl else None
            if (m_tbl, flt_col, m_alias_out) == resolved_key and alias_counts[m_alias] <= 1:
                return True
            continue
        if flt_schema != lhs_schema:
            continue
        if flt_schema is not None and schema_alias_counts[(flt_schema, target_eff_alias)] > 1:
            continue
        if target_alias is not None:
            if flt_qual == target_alias:
                return True
        elif flt_qual == target_table:
            return True
    return False
