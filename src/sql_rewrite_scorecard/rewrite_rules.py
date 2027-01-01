# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Lean 4-backed SQL 3VL rewrite rule checkers (Rules 1, 2, 4, 5, 7, and 10)."""

from __future__ import annotations

import sqlite3

from sql_rewrite_scorecard.ast_visitors import extract_lhs_column_ref, parse_bare_column_ref
from sql_rewrite_scorecard.models import JoinNode, QueryFinding, Token
from sql_rewrite_scorecard.nullability import (
    classify_operand,
    find_null_extended_ref,
    inspect_column_nullability,
    is_nonnull_literal,
    is_shadowed_bool_column,
    resolve_binding_scope,
    resolve_column_ref,
)
from sql_rewrite_scorecard.rule01_not_in import (
    allow_not_in_to_not_exists,
    evaluate_not_in_site,
    rule01_theorem,
)
from sql_rewrite_scorecard.rule_tautology import check_rule04_expr, check_rule10_self_equality
from sql_rewrite_scorecard.sqlite_names import ref_key
from sql_rewrite_scorecard.subquery_sites import has_total_row, is_ref_filtered_not_null, not_null_filtered_refs
from sql_rewrite_scorecard.tokens import (
    FLIPPED_OPS,
    collect_atomic_predicates,
    find_matching_paren,
    format_tokens,
    is_function_call,
    is_is_null_predicate,
    is_null_literal,
    is_punct,
    is_subquery_tokens,
    is_word,
    parse_simple_comparison,
    split_top_level_commas,
    top_level_positions,
    unwrap_parens,
)


def _has_nonnull_fallback_arg(
    tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> bool:
    """Whether a non-null fallback makes a local COUNT or AVG safe to skip."""
    if not is_word(tokens, 0, "COALESCE", "IFNULL") or not is_punct(tokens, 1, "("):
        return False
    if find_matching_paren(tokens, 1) != len(tokens) - 1:
        return False
    args = split_top_level_commas(tokens[2:-1])
    is_ifnull = is_word(tokens, 0, "IFNULL")
    if is_ifnull and len(args) != 2:
        return False
    fallbacks = args[1:] if is_ifnull else args
    if not any(is_nonnull_literal(arg, node, tables, columns) for arg in fallbacks):
        return False
    if node.enclosing is None:
        return True

    # SQLite can bind an aggregate to the outer query even with a literal fallback.
    # A local column anchors it here. An unqualified name can also refer outwards.
    for arg in args:
        ref = parse_bare_column_ref(arg) or is_shadowed_bool_column(arg, node, tables, columns)
        if ref is None:
            continue
        qual, col = ref_key(ref)
        for table, alias in node.sources:
            if table is not None and (qual is None or alias == qual) and col in columns.get(table, {}):
                return True
    return all(is_null_literal(arg) or is_nonnull_literal(arg, node, tables, columns) for arg in args)


def check_rule02_count(
    conn: sqlite3.Connection,
    branch_tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    """Check Rule 2: COUNT(col) equivalence to COUNT(*) on nullable or outer-joined columns."""
    findings: list[QueryFinding] = []
    filtered_refs = not_null_filtered_refs(branch_tokens)
    idx = 0
    end = len(branch_tokens)
    while idx < end:
        if is_punct(branch_tokens, idx, "("):
            close_idx = find_matching_paren(branch_tokens, idx)
            if is_subquery_tokens(branch_tokens[idx + 1 : close_idx]):
                idx = close_idx + 1
                continue
        if is_function_call(branch_tokens, idx, "COUNT"):
            close_idx = find_matching_paren(branch_tokens, idx + 1)
            arg_tokens = branch_tokens[idx + 2 : close_idx]
            idx = close_idx + 1
            if is_word(arg_tokens, 0, "DISTINCT"):
                continue
            if is_word(arg_tokens, 0, "ALL"):
                arg_tokens = arg_tokens[1:]
            if not arg_tokens or arg_tokens == [("OTHER", "*")]:
                continue
            unwrapped_arg = unwrap_parens(arg_tokens)
            if (
                not unwrapped_arg
                or is_nonnull_literal(unwrapped_arg, node, tables, columns)
                or _has_nonnull_fallback_arg(unwrapped_arg, node, tables, columns)
            ):
                continue
            if is_null_literal(unwrapped_arg):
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
            col_ref = is_shadowed_bool_column(unwrapped_arg, node, tables, columns) or parse_bare_column_ref(
                unwrapped_arg
            )
            if col_ref is None:
                expr_label = format_tokens(unwrapped_arg)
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
            info = inspect_column_nullability(conn, col_ref, node, tables, columns)
            bound_scope = resolve_binding_scope(col_ref, node)
            resolved_col = resolve_column_ref(col_ref, bound_scope, tables, columns)
            filtered_not_null = not isinstance(resolved_col, str) and is_ref_filtered_not_null(
                filtered_refs, resolved_col[1], resolved_col[0], resolved_col[2], len(bound_scope.sources)
            )
            if info.error is not None:
                allowed, theorem, reason = False, "rule02_unsound_nullable", info.error
            elif bound_scope is not node:
                allowed, theorem = False, "rule02_unsound_nullable"
                reason = (
                    f"Blocked: {info.label} binds to an enclosing query; "
                    f"COUNT({info.label}) aggregates the outer query while COUNT(*) aggregates the inner query."
                )
            elif filtered_not_null:
                allowed, theorem = True, "rule02_sound_not_null"
                reason = (
                    f"Allowed: {info.label} is filtered by IS NOT NULL in the WHERE clause; "
                    f"COUNT({info.label}) equals COUNT(*)."
                )
            elif not info.is_not_null:
                allowed, theorem = False, "rule02_unsound_nullable"
                reason = (
                    f"Blocked: {info.label} is nullable; "
                    f"COUNT({info.label}) skips NULL rows and is not equivalent to COUNT(*)."
                )
            elif info.is_null_extended:
                allowed, theorem = False, "rule02_unsound_nullable"
                reason = (
                    f"Blocked: {info.label} can be null-extended by an outer join; "
                    f"COUNT({info.label}) skips unmatched NULL rows and is not equivalent to COUNT(*)."
                )
            else:
                allowed, theorem = True, "rule02_sound_not_null"
                reason = (
                    f"Allowed: {info.label} is NOT NULL and not null-extended by an outer join; "
                    f"COUNT({info.label}) equals COUNT(*)."
                )
            findings.append(
                QueryFinding(
                    source, stmt_index, line, info.label, "", allowed, reason, stmt_sql,
                    rule="rule02", lean_theorem=theorem,
                )
            )
            continue
        idx += 1
    return findings


def check_rule05_where(
    conn: sqlite3.Connection,
    where_tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    """Check Rule 5: OUTER JOIN ... WHERE filter on null-producing outer-join columns."""
    if not node.null_extended:
        return []
    findings: list[QueryFinding] = []
    for atom in collect_atomic_predicates(where_tokens):
        if is_is_null_predicate(atom):
            continue
        match_label: str | None = None
        rhs_desc = ""
        comp = parse_simple_comparison(atom)
        if comp is not None:
            lhs, op, rhs = comp
            lhs_label = find_null_extended_ref(lhs, conn, node, tables, columns)
            if lhs_label is not None:
                match_label = lhs_label
                rhs_desc = f"{op} {format_tokens(rhs)}"
            else:
                rhs_label = find_null_extended_ref(rhs, conn, node, tables, columns)
                if rhs_label is not None:
                    match_label = rhs_label
                    rhs_desc = f"{FLIPPED_OPS[op]} {format_tokens(lhs)}"
        else:
            paren_depth = 0
            for idx in range(len(atom)):
                if is_punct(atom, idx, "("):
                    paren_depth += 1
                elif is_punct(atom, idx, ")"):
                    paren_depth = max(0, paren_depth - 1)
                elif paren_depth == 0:
                    if is_word(atom, idx, "IN") and not is_word(atom, idx - 1, "NOT") and is_punct(atom, idx + 1, "("):
                        lhs_label = find_null_extended_ref(atom[:idx], conn, node, tables, columns)
                        if lhs_label is not None:
                            match_label = lhs_label
                            rhs_desc = f"IN {format_tokens(atom[idx + 1 :])}"
                        break
                    if is_word(atom, idx, "LIKE", "ILIKE", "BETWEEN"):
                        op_word = atom[idx][1].upper()
                        op_start = idx - 1 if idx > 0 and is_word(atom, idx - 1, "NOT") else idx
                        op_prefix = f"NOT {op_word}" if op_start < idx else op_word
                        lhs_label = find_null_extended_ref(atom[:op_start], conn, node, tables, columns)
                        if lhs_label is not None:
                            match_label = lhs_label
                            rhs_desc = f"{op_prefix} {format_tokens(atom[idx + 1 :])}"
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


def _nullable_list_column_reason(
    conn: sqlite3.Connection,
    items: list[list[Token]],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> str | None:
    for item in items:
        ref = is_shadowed_bool_column(item, node, tables, columns) or parse_bare_column_ref(item)
        if ref is None:
            continue
        info = inspect_column_nullability(conn, ref, node, tables, columns)
        if info.error is not None:
            return info.error
        if info.is_null_extended or not info.is_not_null:
            cause = "can be NULL after an outer join" if info.is_null_extended else "is nullable"
            return (
                f"Blocked: {info.label} {cause}. When it is NULL, "
                "NOT IN evaluates to UNKNOWN or FALSE and WHERE drops that row."
            )
    return None


def check_rule07_not_in_null_list(
    conn: sqlite3.Connection,
    branch_tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    """Check Rule 7: NOT IN lists with literal NULLs or potentially NULL columns."""
    findings: list[QueryFinding] = []
    idx = 0
    end = len(branch_tokens)
    while idx < end:
        if (
            idx + 2 < end
            and is_word(branch_tokens, idx, "NOT")
            and is_word(branch_tokens, idx + 1, "IN")
            and is_punct(branch_tokens, idx + 2, "(")
        ):
            close_idx = find_matching_paren(branch_tokens, idx + 2)
            inner_tokens = branch_tokens[idx + 3 : close_idx]
            if not is_subquery_tokens(inner_tokens):
                items = split_top_level_commas(inner_tokens)
                has_null = any(is_null_literal(item) for item in items)
                column_reason = None if has_null else _nullable_list_column_reason(conn, items, node, tables, columns)
                if has_null or column_reason:
                    lhs_ref = extract_lhs_column_ref(branch_tokens, idx)
                    if lhs_ref is not None:
                        info = inspect_column_nullability(conn, lhs_ref, node, tables, columns)
                        lhs_label = info.label
                    else:
                        lhs_label = "<expression>"
                    list_label = "(" + ", ".join(format_tokens(item) for item in items) + ")"
                    findings.append(
                        QueryFinding(
                            source=source,
                            statement_index=stmt_index,
                            line=line,
                            outer_column=lhs_label,
                            inner_column=list_label,
                            allowed=False,
                            reason=column_reason or (
                                f"Blocked: {lhs_label} NOT IN {list_label} contains NULL; "
                                "under SQL three-valued logic, NOT IN with a NULL element evaluates to "
                                "UNKNOWN or FALSE and drops every row."
                            ),
                            query=stmt_sql,
                            rule="rule07",
                            lean_theorem=(
                                "rule07_not_in_with_null_always_false" if has_null else "rule07_unsound_nullable"
                            ),
                        )
                    )
                findings.extend(
                    check_rule07_not_in_null_list(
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
        if is_punct(branch_tokens, idx, "("):
            close_idx = find_matching_paren(branch_tokens, idx)
            if is_subquery_tokens(branch_tokens[idx + 1 : close_idx]):
                idx = close_idx + 1
                continue
        idx += 1
    return findings


def check_rule12_avg(
    conn: sqlite3.Connection,
    branch_tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    """Check Rule 12: AVG(col) equivalence to SUM(col) / COUNT(*) on nullable or outer-joined columns."""
    findings: list[QueryFinding] = []
    filtered_refs = not_null_filtered_refs(branch_tokens)
    window_total = has_total_row(branch_tokens) and any(
        is_word(branch_tokens, i, "OVER") for i in range(len(branch_tokens))
    )
    idx = 0
    end = len(branch_tokens)
    while idx < end:
        if is_punct(branch_tokens, idx, "("):
            close_idx = find_matching_paren(branch_tokens, idx)
            if is_subquery_tokens(branch_tokens[idx + 1 : close_idx]):
                idx = close_idx + 1
                continue
        if is_function_call(branch_tokens, idx, "AVG"):
            close_idx = find_matching_paren(branch_tokens, idx + 1)
            arg_tokens = branch_tokens[idx + 2 : close_idx]
            idx = close_idx + 1
            if is_word(arg_tokens, 0, "DISTINCT"):
                continue
            if is_word(arg_tokens, 0, "ALL"):
                arg_tokens = arg_tokens[1:]
            unwrapped_arg = unwrap_parens(arg_tokens)
            if (
                not unwrapped_arg
                or is_nonnull_literal(unwrapped_arg, node, tables, columns)
                or _has_nonnull_fallback_arg(unwrapped_arg, node, tables, columns)
            ):
                continue
            if is_null_literal(unwrapped_arg):
                findings.append(
                    QueryFinding(
                        source=source,
                        statement_index=stmt_index,
                        line=line,
                        outer_column="NULL",
                        inner_column="",
                        allowed=False,
                        reason="Blocked: AVG(NULL) operates on a literal NULL rather than a verified NOT NULL column.",
                        query=stmt_sql,
                        rule="rule12",
                        lean_theorem="rule12_unsound_nullable",
                    )
                )
                continue
            col_ref = is_shadowed_bool_column(unwrapped_arg, node, tables, columns) or parse_bare_column_ref(
                unwrapped_arg
            )
            if col_ref is None:
                expr_label = format_tokens(unwrapped_arg)
                findings.append(
                    QueryFinding(
                        source=source,
                        statement_index=stmt_index,
                        line=line,
                        outer_column=expr_label,
                        inner_column="",
                        allowed=False,
                        reason=(
                            f"Blocked: AVG({expr_label}) targets an expression whose non-nullability "
                            "cannot be verified against the schema; equivalence to SUM(...) / COUNT(*) "
                            "is not guaranteed."
                        ),
                        query=stmt_sql,
                        rule="rule12",
                        lean_theorem="rule12_unsound_nullable",
                    )
                )
                continue
            info = inspect_column_nullability(conn, col_ref, node, tables, columns)
            bound_scope = resolve_binding_scope(col_ref, node)
            resolved_col = resolve_column_ref(col_ref, bound_scope, tables, columns)
            filtered_not_null = not isinstance(resolved_col, str) and is_ref_filtered_not_null(
                filtered_refs, resolved_col[1], resolved_col[0], resolved_col[2], len(bound_scope.sources)
            )
            if info.error is not None:
                allowed, theorem, reason = False, "rule12_unsound_nullable", info.error
            elif bound_scope is not node:
                allowed, theorem = False, "rule12_unsound_nullable"
                reason = (
                    f"Blocked: {info.label} binds to an enclosing query; "
                    f"AVG({info.label}) aggregates the outer query while COUNT(*) aggregates the inner query."
                )
            elif filtered_not_null and not window_total:
                allowed, theorem = True, "rule12_sound_not_null"
                reason = (
                    f"Allowed: {info.label} is filtered by IS NOT NULL in the WHERE clause; "
                    f"AVG({info.label}) equals SUM({info.label}) / COUNT(*)."
                )
            elif not info.is_not_null:
                allowed, theorem = False, "rule12_unsound_nullable"
                reason = (
                    f"Blocked: {info.label} is nullable; "
                    f"AVG({info.label}) skips NULL rows while SUM({info.label}) / COUNT(*) counts them."
                )
            elif info.is_null_extended:
                allowed, theorem = False, "rule12_unsound_nullable"
                reason = (
                    f"Blocked: {info.label} can be null-extended by an outer join; "
                    f"AVG({info.label}) skips unmatched NULL rows while SUM({info.label}) / COUNT(*) counts them."
                )
            else:
                allowed, theorem = True, "rule12_sound_not_null"
                reason = (
                    f"Allowed: {info.label} is NOT NULL and not null-extended by an outer join; "
                    f"AVG({info.label}) equals SUM({info.label}) / COUNT(*)."
                )
            findings.append(
                QueryFinding(
                    source, stmt_index, line, info.label, "", allowed, reason, stmt_sql,
                    rule="rule12", lean_theorem=theorem,
                )
            )
            continue
        idx += 1
    return findings


def _parse_is_distinct_predicate(
    tokens: list[Token],
) -> tuple[list[Token], str, list[Token]] | None:
    unwrapped = unwrap_parens(tokens)
    if not unwrapped:
        return None

    is_positions = [idx for idx in top_level_positions(unwrapped) if is_word(unwrapped, idx, "IS")]
    if len(is_positions) != 1:
        return None
    idx = is_positions[0]
    if idx == 0 or idx == len(unwrapped) - 1:
        return None

    negated = is_word(unwrapped, idx + 1, "NOT")
    rhs_start = idx + (2 if negated else 1)
    op = "IS NOT" if negated else "IS"
    if is_word(unwrapped, rhs_start, "DISTINCT") and is_word(unwrapped, rhs_start + 1, "FROM"):
        op += " DISTINCT FROM"
        rhs_start += 2
    lhs = unwrapped[:idx]
    rhs = unwrapped[rhs_start:]
    if not lhs or not rhs:
        return None
    if len(rhs) == 1 and is_word(rhs, 0, "NULL", "TRUE", "FALSE", "UNKNOWN"):
        return None
    return lhs, op, rhs


def check_rule15_is_distinct_from(
    conn: sqlite3.Connection,
    where_tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    """Check Rule 15: standard and SQLite null-safe comparison rewrites."""
    findings: list[QueryFinding] = []
    for atom in collect_atomic_predicates(where_tokens):
        parsed = _parse_is_distinct_predicate(atom)
        if parsed is None:
            continue
        lhs, op, rhs = parsed
        lhs_kind, lhs_key, lhs_info = classify_operand(lhs, conn, node, tables, columns)
        rhs_kind, rhs_key, rhs_info = classify_operand(rhs, conn, node, tables, columns)

        operand_labels: list[str] = []
        block_reasons: list[str] = []
        for kind, key, info in ((lhs_kind, lhs_key, lhs_info), (rhs_kind, rhs_key, rhs_info)):
            if kind == "LIT":
                operand_labels.append(key)
                continue
            if kind == "NULL":
                operand_labels.append("NULL")
                block_reasons.append("NULL operand may change the rewrite")
                continue
            if kind == "EXPR":
                operand_labels.append(key)
                block_reasons.append(f"{key} is an expression whose non-nullability cannot be verified")
                continue
            if info is None:
                operand_labels.append(key)
                block_reasons.append(f"{key} could not be verified")
                continue
            operand_labels.append(info.label)
            if info.error is not None:
                block_reasons.append(info.error.removeprefix("Blocked: ").rstrip("."))
            elif not info.is_not_null:
                block_reasons.append(f"{info.label} is nullable")
            elif info.is_null_extended:
                block_reasons.append(f"{info.label} can be null-extended by an outer join")

        lhs_label, rhs_label = operand_labels
        if op in ("IS NOT", "IS DISTINCT FROM"):
            rewrite = f"{lhs_label} <> {rhs_label}"
        else:
            rewrite = f"{lhs_label} = {rhs_label}"

        if block_reasons:
            allowed = False
            reason = f"Blocked: {'; '.join(block_reasons)}; {rewrite} is not equivalent."
        else:
            allowed = True
            reason = (
                f"Allowed: {lhs_label} and {rhs_label} are NOT NULL and not null-extended "
                f"by an outer join; {rewrite} is equivalent."
            )
        findings.append(
            QueryFinding(
                source=source,
                statement_index=stmt_index,
                line=line,
                outer_column=lhs_label,
                inner_column=rhs_label,
                allowed=allowed,
                reason=reason,
                query=stmt_sql,
                rule="rule15",
                lean_theorem="",
                display_operator=op,
            )
        )
    return findings


__all__ = [
    "allow_not_in_to_not_exists",
    "check_rule02_count",
    "check_rule04_expr",
    "check_rule05_where",
    "check_rule07_not_in_null_list",
    "check_rule10_self_equality",
    "check_rule12_avg",
    "check_rule15_is_distinct_from",
    "evaluate_not_in_site",
    "rule01_theorem",
]
