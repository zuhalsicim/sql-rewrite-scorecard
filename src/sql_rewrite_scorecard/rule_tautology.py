# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Tautology rewrite checks for Rule 4 (x = c OR x <> c) and Rule 10 (x = x)."""
from __future__ import annotations

import sqlite3

from sql_rewrite_scorecard.ast_visitors import parse_bare_column_ref
from sql_rewrite_scorecard.models import ColumnNullability, JoinNode, QueryFinding, Token
from sql_rewrite_scorecard.nullability import (
    classify_operand,
    column_collation,
    inspect_column_nullability,
    is_shadowed_bool_column,
    resolve_binding_scope,
)
from sql_rewrite_scorecard.rule04_between import check_rule04_between
from sql_rewrite_scorecard.rule10_where_filter import Rule10WhereContext, is_rule10_where_filtered
from sql_rewrite_scorecard.sqlite_names import ref_key
from sql_rewrite_scorecard.tokens import (
    collect_atomic_predicates,
    format_tokens,
    is_word,
    parse_simple_comparison,
    split_top_level_bool,
    split_top_level_commas,
    strip_leading_not,
    unwrap_parens,
)


def _rule04_swapped_collation_reason(
    conn: sqlite3.Connection,
    left_cls: tuple[str, str, ColumnNullability | None],
    right_cls: tuple[str, str, ColumnNullability | None],
) -> str | None:
    if left_cls[0] != "COL" or right_cls[0] != "COL":
        return None
    left_info = left_cls[2]
    right_info = right_cls[2]
    if left_info is None or right_info is None or left_info.resolved_key is None or right_info.resolved_key is None:
        return "could not verify column collation for swapped comparison operands"
    left_table, left_col, _ = left_info.resolved_key
    right_table, right_col, _ = right_info.resolved_key
    try:
        left_coll = column_collation(conn, left_table, left_col)
        right_coll = column_collation(conn, right_table, right_col)
    except (sqlite3.Error, ValueError):
        return "could not determine column collation for swapped comparison operands"
    if left_coll is None or right_coll is None:
        return "could not determine column collation for swapped comparison operands"
    if left_coll != right_coll:
        return (
            f"collation mismatch on swapped operands ({left_info.label} is {left_coll}, "
            f"{right_info.label} is {right_coll})"
        )
    return None

def _parse_rule04_in_predicate(
    tokens: list[Token],
    conn: sqlite3.Connection,
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> tuple[
    bool,
    tuple[str, str],
    tuple[str, ...],
    tuple[str, str, ColumnNullability | None],
] | None:
    """Parse a simple column IN/NOT IN predicate with literal values, including NULL."""
    candidate = unwrap_parens(tokens)
    depth = 0
    in_positions: list[int] = []

    for idx, (kind, value) in enumerate(candidate):
        if kind == "PUNCT" and value == "(":
            depth += 1
        elif kind == "PUNCT" and value == ")":
            depth -= 1
        elif depth == 0 and kind == "WORD" and value.upper() == "IN":
            in_positions.append(idx)

    if len(in_positions) != 1:
        return None

    in_idx = in_positions[0]
    negated = in_idx > 0 and is_word(candidate, in_idx - 1, "NOT")
    lhs_end = in_idx - 1 if negated else in_idx
    lhs = candidate[:lhs_end]
    rhs = candidate[in_idx + 1:]

    if not lhs or len(rhs) < 3 or rhs[0] != ("PUNCT", "("):
        return None

    depth = 0
    closing_idx = None
    for idx, token in enumerate(rhs):
        if token == ("PUNCT", "("):
            depth += 1
        elif token == ("PUNCT", ")"):
            depth -= 1
            if depth == 0:
                closing_idx = idx
                break

    if closing_idx != len(rhs) - 1:
        return None

    items = split_top_level_commas(rhs[1:-1])
    if not items:
        return None

    column = classify_operand(lhs, conn, node, tables, columns)
    if column[0] not in ("COL", "UNRESOLVED_COL"):
        return None

    values: list[str] = []
    for item in items:
        classified = classify_operand(item, conn, node, tables, columns)
        if classified[0] == "NULL":
            values.append("NULL")
        elif classified[0] == "LIT":
            values.append(classified[1])
        else:
            return None

    # IN-list order and duplicate entries do not change SQL membership semantics.
    return negated, (column[0], column[1]), tuple(sorted(set(values))), column

def check_rule04_expr(
    conn: sqlite3.Connection,
    expr_tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
) -> list[QueryFinding]:
    """Check Rule 4: WHERE x = c OR x <> c (and > / <=, < / >=) tautology elimination on nullable operands."""
    unwrapped = unwrap_parens(expr_tokens)
    if not unwrapped:
        return []
    findings: list[QueryFinding] = []
    or_parts = split_top_level_bool(unwrapped, "OR")
    if len(or_parts) >= 2:
        _ClassifiedComp = tuple[
            list[Token],
            str,
            list[Token],
            tuple[str, str, ColumnNullability | None],
            tuple[str, str, ColumnNullability | None],
            tuple[tuple[str, str], tuple[str, str]],
        ]
        _PairKey = tuple[tuple[str, str], tuple[str, str]]
        _FLIP_OP = {">": "<", "<": ">", "<=": ">=", ">=": "<="}
        _COMPLEMENT_PAIR = {
            "=": ("eq_neq", True),
            "<>": ("eq_neq", False),
            "!=": ("eq_neq", False),
            ">": ("gt_le", True),
            "<=": ("gt_le", False),
            "<": ("lt_ge", True),
            ">=": ("lt_ge", False),
        }
        _NEGATED_OP = {
            "=": "<>",
            "<>": "=",
            "!=": "=",
            "<": ">=",
            "<=": ">",
            ">": "<=",
            ">=": "<",
        }
        buckets: dict[tuple[str, _PairKey], tuple[list[_ClassifiedComp], list[_ClassifiedComp]]] = {}
        pair_order: list[tuple[str, _PairKey]] = []
        for part in or_parts:
            candidate = unwrap_parens(part)
            negated = False

            # SQL NOT preserves UNKNOWN, so normalise it to the
            # complementary comparison operator, not by dropping NOT.
            while is_word(candidate, 0, "NOT"):
                negated = not negated
                candidate = unwrap_parens(candidate[1:])

            # Do not mistake a compound AND/OR expression for one comparison.
            if (
                len(split_top_level_bool(candidate, "AND")) > 1
                or len(split_top_level_bool(candidate, "OR")) > 1
            ):
                continue

            comp = parse_simple_comparison(candidate)
            if comp is None:
                continue

            lhs, op, rhs = comp
            if negated:
                op = _NEGATED_OP.get(op, "")

            if op not in _COMPLEMENT_PAIR:
                continue
            k_a = classify_operand(lhs, conn, node, tables, columns)
            k_b = classify_operand(rhs, conn, node, tables, columns)
            key_a = (k_a[0], k_a[1])
            key_b = (k_b[0], k_b[1])
            orig_order = (key_a, key_b)
            if key_a <= key_b:
                canon_pair = (key_a, key_b)
                norm_op = op
                entry: _ClassifiedComp = (lhs, op, rhs, k_a, k_b, orig_order)
            else:
                canon_pair = (key_b, key_a)
                norm_op = _FLIP_OP.get(op, op)
                entry = (rhs, norm_op, lhs, k_b, k_a, orig_order)

            family, is_pos = _COMPLEMENT_PAIR[norm_op]
            bucket_key = (family, canon_pair)
            if bucket_key not in buckets:
                buckets[bucket_key] = ([], [])
            pos_list, neg_list = buckets[bucket_key]
            if is_pos:
                if not pos_list and neg_list:
                    pair_order.append(bucket_key)
                pos_list.append(entry)
            else:
                if not neg_list and pos_list:
                    pair_order.append(bucket_key)
                neg_list.append(entry)

        _FAMILY_OPS = {
            "eq_neq": ("=", "<>"),
            "gt_le": (">", "<="),
            "lt_ge": ("<", ">="),
        }
        for bucket_key in pair_order:
            family, _ = bucket_key
            eq_entries, neq_entries = buckets[bucket_key]
            lhs1, _, rhs1, k1_a, k1_b, _ = eq_entries[0]
            if k1_a[0] == "LIT" and k1_b[0] == "LIT":
                continue
            has_same_order = any(
                e_orig == n_orig
                for _, _, _, _, _, e_orig in eq_entries
                for _, _, _, _, _, n_orig in neq_entries
            )
            if k1_a[0] == "LIT" and k1_b[0] != "LIT":
                left_toks, left_cls, right_toks, right_cls = rhs1, k1_b, lhs1, k1_a
                pos_op = _FLIP_OP.get(_FAMILY_OPS[family][0], _FAMILY_OPS[family][0])
                neg_op = _FLIP_OP.get(_FAMILY_OPS[family][1], _FAMILY_OPS[family][1])
            else:
                left_toks, left_cls, right_toks, right_cls = lhs1, k1_a, rhs1, k1_b
                pos_op, neg_op = _FAMILY_OPS[family]
            left_label = left_cls[2].label if left_cls[2] is not None else format_tokens(unwrap_parens(left_toks))
            right_label = right_cls[2].label if right_cls[2] is not None else format_tokens(unwrap_parens(right_toks))
            expr_desc = f"{left_label} {pos_op} {right_label} OR {left_label} {neg_op} {right_label}"
            block_reasons: list[str] = []
            for cls_kind, _, info in (left_cls, right_cls):
                if cls_kind == "LIT":
                    continue
                if cls_kind == "NULL":
                    block_reasons.append("NULL operand makes the predicate evaluate to UNKNOWN")
                elif cls_kind == "EXPR":
                    block_reasons.append("non-column expression cannot be verified as NOT NULL")
                elif info is not None:
                    if info.error is not None:
                        block_reasons.append(info.error.removeprefix("Blocked: ").rstrip("."))
                    elif not info.is_not_null:
                        block_reasons.append(f"{info.label} is nullable")
                    elif info.is_null_extended:
                        block_reasons.append(f"{info.label} can be null-extended by an outer join")
            collation_issue: str | None = None
            if not block_reasons and not has_same_order:
                collation_issue = _rule04_swapped_collation_reason(conn, left_cls, right_cls)
            if block_reasons:
                allowed = False
                theorem = "rule04_unsound_nullable" if family == "eq_neq" else ""
                reason = (
                    f"Blocked: {'; '.join(block_reasons)}; {expr_desc} evaluates to UNKNOWN on NULL instead of TRUE."
                )
            elif collation_issue is not None:
                allowed = False
                theorem = ""
                reason = f"Blocked: {collation_issue}; swapped comparisons may use different collation precedence."
            else:
                allowed = True
                theorem = "rule04_sound_not_null" if family == "eq_neq" else ""
                reason = (
                    f"Allowed: operands in {expr_desc} are NOT NULL and not null-extended "
                    "by an outer join; the tautology holds."
                )
            findings.append(
                QueryFinding(
                    source=source,
                    statement_index=stmt_index,
                    line=line,
                    outer_column=left_label,
                    inner_column=right_label,
                    allowed=allowed,
                    reason=reason,
                    query=stmt_sql,
                    rule="rule04",
                    lean_theorem=theorem,
                )
            )
        in_predicates = []
        for part in or_parts:
            parsed = _parse_rule04_in_predicate(
                part, conn, node, tables, columns
            )
            if parsed is not None:
                in_predicates.append(parsed)

        matched_in_pairs = set()
        for idx, positive in enumerate(in_predicates):
            for negative in in_predicates[idx + 1:]:
                if (
                    positive[0] == negative[0]
                    or positive[1] != negative[1]
                    or positive[2] != negative[2]
                ):
                    continue

                pair_key = (positive[1], positive[2])
                if pair_key in matched_in_pairs:
                    break
                matched_in_pairs.add(pair_key)

                column_cls = positive[3]
                info = column_cls[2]
                column_label = (
                    info.label if info is not None
                    else column_cls[1]
                )
                expr_desc = (
                    f"{column_label} IN (...) OR "
                    f"{column_label} NOT IN (...)"
                )

                block_reasons = []
                if "NULL" in positive[2]:
                    block_reasons.append("the IN list contains NULL")
                if info is None:
                    block_reasons.append(
                        "column nullability could not be verified"
                    )
                elif info.error is not None:
                    block_reasons.append(
                        info.error.removeprefix("Blocked: ").rstrip(".")
                    )
                elif not info.is_not_null:
                    block_reasons.append(f"{column_label} is nullable")
                elif info.is_null_extended:
                    block_reasons.append(
                        f"{column_label} can be null-extended by an outer join"
                    )

                allowed = not block_reasons
                theorem = ""
                if allowed:
                    reason = (
                        f"Allowed: {expr_desc} is a tautology because the column "
                        "is NOT NULL and not null-extended."
                    )
                elif "NULL" in positive[2]:
                    reason = (
                        f"Blocked: {'; '.join(block_reasons)}; a NULL in the "
                        "IN list can make the complementary predicates evaluate "
                        "to UNKNOWN for nonmatching values."
                    )
                else:
                    reason = (
                        f"Blocked: {'; '.join(block_reasons)}; "
                        f"{expr_desc} evaluates to UNKNOWN when the column is NULL."
                    )

                findings.append(
                    QueryFinding(
                        source=source,
                        statement_index=stmt_index,
                        line=line,
                        outer_column=column_label,
                        inner_column="IN list",
                        allowed=allowed,
                        reason=reason,
                        query=stmt_sql,
                        rule="rule04",
                        lean_theorem=theorem,
                    )
                )
                break
        
        findings.extend(check_rule04_between(
            conn, or_parts, node, tables, columns, source=source, stmt_index=stmt_index, line=line, stmt_sql=stmt_sql,))

        for part in or_parts:
            findings.extend(
                check_rule04_expr(
                    conn,
                    part,
                    node,
                    tables,
                    columns,
                    source=source,
                    stmt_index=stmt_index,
                    line=line,
                    stmt_sql=stmt_sql,
                )
            )
        return findings

    and_parts = split_top_level_bool(unwrapped, "AND")
    if len(and_parts) >= 2:
        for part in and_parts:
            findings.extend(
                check_rule04_expr(
                    conn,
                    part,
                    node,
                    tables,
                    columns,
                    source=source,
                    stmt_index=stmt_index,
                    line=line,
                    stmt_sql=stmt_sql,
                )
            )
        return findings

    stripped = strip_leading_not(unwrapped)
    if len(stripped) < len(unwrapped):
        return check_rule04_expr(
            conn,
            stripped,
            node,
            tables,
            columns,
            source=source,
            stmt_index=stmt_index,
            line=line,
            stmt_sql=stmt_sql,
        )
    return findings

def check_rule10_self_equality(
    conn: sqlite3.Connection,
    clause_tokens: list[Token],
    node: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
    where_context: Rule10WhereContext | None = None,
) -> list[QueryFinding]:
    """Check Rule 10: WHERE x = x self-equality tautology on nullable columns."""
    findings: list[QueryFinding] = []
    for atom in collect_atomic_predicates(clause_tokens):
        comp = parse_simple_comparison(atom)
        if comp is None or comp[1] not in ("=", ">=", "<=", "!=", "<>"):
            continue
        lhs, _, rhs = comp
        lhs_ref = is_shadowed_bool_column(lhs, node, tables, columns) or parse_bare_column_ref(lhs)
        rhs_ref = is_shadowed_bool_column(rhs, node, tables, columns) or parse_bare_column_ref(rhs)
        if lhs_ref is None or rhs_ref is None:
            continue
        lhs_info = inspect_column_nullability(conn, lhs_ref, node, tables, columns)
        rhs_info = inspect_column_nullability(conn, rhs_ref, node, tables, columns)
        key = lhs_info.resolved_key
        if key is not None or rhs_info.resolved_key is not None:
            same = key == rhs_info.resolved_key
        else:
            same = ref_key(lhs_ref) == ref_key(rhs_ref)
        if not same:
            continue
        filtered_not_null = (
            where_context is not None and lhs_info.error is None and key is not None
            and resolve_binding_scope(lhs_ref, node) is node and resolve_binding_scope(rhs_ref, node) is node
            and is_rule10_where_filtered(lhs, rhs, key, node, tables, columns, where_context)
        )
        label = lhs_info.label
        expr, truth = f"{label} {comp[1]} {label}", "FALSE" if comp[1] in ("!=", "<>") else "TRUE"
        if lhs_info.error is not None:
            allowed, theorem, reason = False, "rule10_unsound_nullable", lhs_info.error
        elif filtered_not_null:
            allowed, theorem = True, "rule10_sound_not_null"
            reason = f"Allowed: {label} is filtered by IS NOT NULL in the WHERE clause; {expr} is always {truth}."
        elif not lhs_info.is_not_null:
            allowed, theorem = False, "rule10_unsound_nullable"
            reason = f"Blocked: {label} is nullable; {expr} evaluates to UNKNOWN on NULL instead of {truth}."
        elif lhs_info.is_null_extended:
            allowed, theorem = False, "rule10_unsound_nullable"
            reason = (
                f"Blocked: {label} can be null-extended by an outer join; "
                f"{expr} evaluates to UNKNOWN on unmatched rows instead of {truth}."
            )
        else:
            allowed, theorem = True, "rule10_sound_not_null"
            reason = f"Allowed: {label} is NOT NULL and not null-extended by an outer join; {expr} is always {truth}."
        findings.append(
            QueryFinding(
                source, stmt_index, line, label, label, allowed, reason, stmt_sql,
                rule="rule10", lean_theorem=theorem if comp[1] == "=" else "", display_operator=comp[1],
            )
        )
    return findings
