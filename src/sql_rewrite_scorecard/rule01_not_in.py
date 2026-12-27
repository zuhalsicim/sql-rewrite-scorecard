# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Rule 1 (NOT IN subquery to NOT EXISTS) schema, collation, and outer-join nullability gate."""

from __future__ import annotations

import sqlite3

from sql_rewrite_scorecard.ast_visitors import analyze_query_tokens, collect_not_in_sites, format_ref
from sql_rewrite_scorecard.models import CONSTANT, COUNT_STAR, ColumnRef, GateDecision, JoinNode, NotInSite
from sql_rewrite_scorecard.nullability import (
    IDENT_RE,
    binding_scope,
    column_collation,
    matches_source,
    notnull_flag,
    resolve_column_ref,
    unverified_projection,
)
from sql_rewrite_scorecard.subquery_sites import is_ref_filtered_not_null
from sql_rewrite_scorecard.tokens import tokenize_sql


def _owning_scope(table: str, alias: str | None, scopes: tuple[JoinNode, ...]) -> JoinNode | None:
    """Return the innermost query whose FROM clause names the table."""
    alias_key = alias.lower() if alias is not None else None
    for scope in scopes:
        if any(ref[1] is not None and matches_source(ref, table.lower(), alias_key) for ref in scope.sources):
            return scope
    return None


def _total_row_block(
    outer_label: str, outer_scope: JoinNode | None, inner_scopes: list[JoinNode | None]
) -> GateDecision | None:
    """Return a blocking GateDecision if a total row can put NULL into either column."""
    if outer_scope is not None and outer_scope.total_row:
        return GateDecision(
            False,
            f"Blocked: {outer_label} is NULL in a total row of ROLLUP, CUBE or "
            "GROUPING SETS; NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    if any(scope is not None and scope.total_row for scope in inner_scopes):
        return GateDecision(
            False,
            "Blocked: the NOT IN subquery returns a total row of ROLLUP, CUBE or GROUPING SETS, where the key is "
            "NULL; NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    return None


def _resolve_base_column(
    ref: ColumnRef,
    scope: JoinNode,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> tuple[str, str, str | None] | str:
    """Resolve a column to a base table of the scope, or say why it may not be one."""
    return unverified_projection(ref, scope, tables) or resolve_column_ref(ref, scope, tables, columns)


def _check_query_outer_join(
    query: str,
    outer_table: str,
    outer_column: str,
    inner_table: str,
    inner_column: str,
    *,
    outer_alias: str | None = None,
    inner_alias: str | None = None,
    outer_guarded: bool = False,
    inner_filtered_not_null: bool = False,
) -> GateDecision | None:
    """Return a blocking GateDecision if either the outer or inner column can be null-extended.

    With outer_guarded, a null-extended outer column is fine (see allow_not_in_to_not_exists).
    With inner_filtered_not_null, a top-level WHERE filter removes NULLs from the subquery column.
    """
    if outer_alias is not None and IDENT_RE.fullmatch(outer_alias) is None:
        raise ValueError(f"Invalid identifier {outer_alias}")
    if inner_alias is not None and IDENT_RE.fullmatch(inner_alias) is None:
        raise ValueError(f"Invalid identifier {inner_alias}")
    try:
        tokens = tokenize_sql(query)
        analysis = analyze_query_tokens(tokens)
    except ValueError as exc:
        return GateDecision(
            False,
            f"Blocked: could not parse query FROM clause to verify outer-join nullability ({exc}).",
        )

    outer_table_key = outer_table.lower()
    outer_alias_key = outer_alias.lower() if outer_alias is not None else None
    outer_label = f"{outer_alias}.{outer_column}" if outer_alias is not None else f"{outer_table}.{outer_column}"

    if not any(matches_source(ref, outer_table_key, outer_alias_key) for ref in analysis.outer.sources):
        return GateDecision(
            False,
            f"Blocked: could not locate {outer_alias or outer_table} in query FROM clause "
            "to verify outer-join nullability.",
        )
    if not outer_guarded and any(
        matches_source(ref, outer_table_key, outer_alias_key) for ref in analysis.outer.null_extended
    ):
        return GateDecision(
            False,
            f"Blocked: {outer_label} can be null-extended by an outer join; "
            "NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )

    inner_table_key = inner_table.lower()
    inner_alias_key = inner_alias.lower() if inner_alias is not None else None
    inner_label = f"{inner_alias}.{inner_column}" if inner_alias is not None else f"{inner_table}.{inner_column}"

    if not analysis.not_in_subqueries:
        return GateDecision(
            False,
            "Blocked: could not locate a NOT IN subquery in query "
            f"to verify outer-join nullability for {inner_alias or inner_table}.",
        )
    matching_subqueries = [
        sub
        for sub in analysis.not_in_subqueries
        if any(matches_source(ref, inner_table_key, inner_alias_key) for ref in sub.sources)
    ]
    if not matching_subqueries:
        return GateDecision(
            False,
            f"Blocked: could not locate {inner_alias or inner_table} in query NOT IN subquery "
            "FROM clause to verify outer-join nullability.",
        )
    if not inner_filtered_not_null and any(
        any(matches_source(ref, inner_table_key, inner_alias_key) for ref in sub.null_extended)
        for sub in matching_subqueries
    ):
        return GateDecision(
            False,
            f"Blocked: {inner_label} can be null-extended by an outer join in the NOT IN subquery; "
            "NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    for site in collect_not_in_sites(tokens):
        around = (site.outer_node, *site.enclosing)
        block = _total_row_block(
            outer_label,
            _owning_scope(outer_table, outer_alias, around),
            [_owning_scope(inner_table, inner_alias, (node, *around)) for node, _ in site.inner_branches],
        )
        if block is not None:
            return block
    return None


GUARDED_ALLOWED = (
    "Allowed: the subquery column is NOT NULL, not null-extended and shares a collation; "
    "the IS NOT NULL guard makes a NULL outer value true, as NOT EXISTS does."
)


def allow_not_in_to_not_exists(
    conn: sqlite3.Connection,
    outer_table: str,
    outer_column: str,
    inner_table: str,
    inner_column: str,
    *,
    query: str | None = None,
    outer_alias: str | None = None,
    outer_null_extended: bool = False,
    inner_alias: str | None = None,
    inner_null_extended: bool = False,
    outer_guarded: bool = False,
    inner_filtered_not_null: bool = False,
) -> GateDecision:
    """Allow `NOT IN` to `NOT EXISTS` only when both columns are NOT NULL, share a collation,
    and neither column is null-extended by an outer join.

    outer_guarded is for NOT (x IN (...) AND x IS NOT NULL). A NULL x makes that
    predicate true, as NOT EXISTS is, so the outer column may then be nullable or
    null-extended; the subquery column still has to be NOT NULL.

    inner_filtered_not_null is for a top-level WHERE filter that removes NULLs from
    the subquery column before NOT IN compares against it.
    """
    missing: list[str] = []
    nullable: list[str] = []
    for table, column, check_null in (
        (outer_table, outer_column, not outer_guarded),
        (inner_table, inner_column, not inner_filtered_not_null),
    ):
        flag = notnull_flag(conn, table, column)
        qualified = f"{table}.{column}"
        if flag is None:
            missing.append(qualified)
        elif flag != 1 and check_null:
            nullable.append(qualified)
    if missing:
        return GateDecision(False, "Blocked: missing column " + ", ".join(missing) + ".")
    if nullable:
        return GateDecision(
            False,
            "Blocked: "
            + ", ".join(nullable)
            + " is nullable; NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    if outer_null_extended and not outer_guarded:
        target_label = f"{outer_alias}.{outer_column}" if outer_alias is not None else f"{outer_table}.{outer_column}"
        return GateDecision(
            False,
            f"Blocked: {target_label} can be null-extended by an outer join; "
            "NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    if inner_null_extended and not inner_filtered_not_null:
        inner_label = f"{inner_alias}.{inner_column}" if inner_alias is not None else f"{inner_table}.{inner_column}"
        return GateDecision(
            False,
            f"Blocked: {inner_label} can be null-extended by an outer join in the NOT IN subquery; "
            "NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    if query is not None:
        outer_join_block = _check_query_outer_join(
            query,
            outer_table,
            outer_column,
            inner_table,
            inner_column,
            outer_alias=outer_alias,
            inner_alias=inner_alias,
            outer_guarded=outer_guarded,
            inner_filtered_not_null=inner_filtered_not_null,
        )
        if outer_join_block is not None:
            return outer_join_block
    outer_collation = column_collation(conn, outer_table, outer_column)
    inner_collation = column_collation(conn, inner_table, inner_column)
    if outer_collation is None or inner_collation is None:
        return GateDecision(
            False,
            "Blocked: could not determine column collation for comparison safety check.",
        )
    if outer_collation != inner_collation:
        return GateDecision(
            False,
            f"Blocked: collation mismatch ({outer_table}.{outer_column} is {outer_collation}, "
            f"{inner_table}.{inner_column} is {inner_collation}); "
            "NOT IN and NOT EXISTS apply different collation precedence.",
        )
    if outer_guarded:
        return GateDecision(True, GUARDED_ALLOWED)
    if query is not None:
        if inner_filtered_not_null:
            filtered_label = (
                f"{inner_alias}.{inner_column}" if inner_alias is not None else f"{inner_table}.{inner_column}"
            )
            return GateDecision(
                True,
                f"Allowed: the subquery column {filtered_label} is filtered by IS NOT NULL, "
                "both columns share a collation, and the outer column is not null-extended by an outer join.",
            )
        return GateDecision(
            True,
            "Allowed: both columns are NOT NULL, share a collation, "
            "and neither column is null-extended by an outer join.",
        )
    return GateDecision(
        True,
        "Allowed: both columns are NOT NULL with matching collation "
        "(pass query, outer_null_extended, or inner_null_extended to verify outer-join nullability).",
    )


def _check_never_null_subquery(
    conn: sqlite3.Connection,
    table: str,
    column: str,
    alias: str | None,
    scope: JoinNode,
    guarded: bool,
    returns: str,
) -> GateDecision:
    """Check x NOT IN (SELECT 1 FROM r) or (SELECT COUNT(*) FROM r): no NULL inside, so only x matters."""
    label = f"{alias or table}.{column}"
    if guarded:
        return GateDecision(
            True, f"Allowed: the subquery returns {returns}; the IS NOT NULL guard makes a NULL outer value true."
        )
    if notnull_flag(conn, table, column) != 1:
        return GateDecision(
            False, f"Blocked: {label} is nullable; NOT IN to NOT EXISTS is unsound under SQL three-valued logic."
        )
    alias_key = alias.lower() if alias is not None else None
    if any(matches_source(ref, table.lower(), alias_key) for ref in scope.null_extended):
        return GateDecision(
            False,
            f"Blocked: {label} can be null-extended by an outer join; "
            "NOT IN to NOT EXISTS is unsound under SQL three-valued logic.",
        )
    return GateDecision(
        True, f"Allowed: the subquery returns {returns}, and {label} is NOT NULL and not null-extended."
    )


def evaluate_not_in_site(
    conn: sqlite3.Connection,
    stmt_sql: str,
    site: NotInSite,
    single_site: bool,
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
) -> tuple[str, str, GateDecision]:
    outer_label = format_ref(site.lhs_ref)
    inner_label = ", ".join(format_ref(ref) for _, ref in site.inner_branches) or "<subquery>"

    if site.lhs_ref is None:
        return (
            outer_label,
            inner_label,
            GateDecision(
                False,
                "Blocked: could not resolve outer expression before NOT IN to a base table column.",
            ),
        )
    around = (site.outer_node, *site.enclosing)
    outer_scope = binding_scope(site.lhs_ref, around)
    total_row_block = _total_row_block(outer_label, outer_scope, [])
    if total_row_block is not None:
        return outer_label, inner_label, total_row_block
    outer_resolved = _resolve_base_column(site.lhs_ref, outer_scope, tables, columns)
    if isinstance(outer_resolved, str):
        return outer_label, inner_label, GateDecision(False, outer_resolved)
    outer_table, outer_col, outer_alias = outer_resolved
    outer_label = f"{outer_alias or outer_table}.{outer_col}"

    if not site.inner_branches:
        return (
            outer_label,
            inner_label,
            GateDecision(False, "Blocked: could not inspect NOT IN subquery projection."),
        )

    last_decision: GateDecision | None = None
    resolved_inner_labels: list[str] = []
    for inner_node, inner_ref in site.inner_branches:
        if inner_ref is None:
            return (
                outer_label,
                inner_label,
                GateDecision(
                    False,
                    "Blocked: could not resolve NOT IN subquery projection to a single base table column.",
                ),
            )
        if inner_ref in (CONSTANT, COUNT_STAR):
            # GROUP BY ROLLUP (1) groups by the constant itself, so its total row can be NULL.
            # COUNT(*) is still a number in a total row.
            block = _total_row_block(outer_label, None, [inner_node]) if inner_ref == CONSTANT else None
            returns = "a constant" if inner_ref == CONSTANT else COUNT_STAR
            decision = block or _check_never_null_subquery(
                conn, outer_table, outer_col, outer_alias, outer_scope, site.lhs_guarded, returns
            )
            if not decision.allowed:
                return outer_label, inner_ref, decision
            resolved_inner_labels.append(inner_ref)
            last_decision = decision
            continue
        inner_scope = binding_scope(inner_ref, (inner_node, *around))
        total_row_block = _total_row_block(outer_label, None, [inner_scope])
        if total_row_block is not None:
            return outer_label, format_ref(inner_ref), total_row_block
        inner_resolved = _resolve_base_column(inner_ref, inner_scope, tables, columns)
        if isinstance(inner_resolved, str):
            return outer_label, format_ref(inner_ref), GateDecision(False, inner_resolved)
        inner_table, inner_col, inner_alias = inner_resolved
        cur_inner_label = f"{inner_alias or inner_table}.{inner_col}"
        resolved_inner_labels.append(cur_inner_label)
        inner_filtered_not_null = is_ref_filtered_not_null(
            inner_node.where_not_null, inner_col, inner_table, inner_alias, len(inner_node.sources)
        )
        try:
            if single_site:
                decision = allow_not_in_to_not_exists(
                    conn,
                    outer_table,
                    outer_col,
                    inner_table,
                    inner_col,
                    query=stmt_sql,
                    outer_alias=outer_alias,
                    inner_alias=inner_alias,
                    outer_guarded=site.lhs_guarded,
                    inner_filtered_not_null=inner_filtered_not_null,
                )
            else:
                outer_null_ext = any(
                    matches_source(
                        ref,
                        outer_table.lower(),
                        outer_alias.lower() if outer_alias is not None else None,
                    )
                    for ref in outer_scope.null_extended
                )
                inner_null_ext = any(
                    matches_source(
                        ref,
                        inner_table.lower(),
                        inner_alias.lower() if inner_alias is not None else None,
                    )
                    for ref in inner_scope.null_extended
                )
                decision = allow_not_in_to_not_exists(
                    conn,
                    outer_table,
                    outer_col,
                    inner_table,
                    inner_col,
                    outer_alias=outer_alias,
                    outer_null_extended=outer_null_ext,
                    inner_alias=inner_alias,
                    inner_null_extended=inner_null_ext,
                    outer_guarded=site.lhs_guarded,
                    inner_filtered_not_null=inner_filtered_not_null,
                )
                if decision.allowed and not site.lhs_guarded:
                    if inner_filtered_not_null:
                        decision = GateDecision(
                            True,
                            f"Allowed: the subquery column {cur_inner_label} is filtered by IS NOT NULL, "
                            "both columns share a collation, and the outer column is not null-extended "
                            "by an outer join.",
                        )
                    else:
                        decision = GateDecision(
                            True,
                            "Allowed: both columns are NOT NULL, share a collation, "
                            "and neither column is null-extended by an outer join.",
                        )
        except ValueError as exc:
            decision = GateDecision(False, f"Blocked: {exc}")
        if not decision.allowed:
            return outer_label, cur_inner_label, decision
        last_decision = decision

    assert last_decision is not None
    return outer_label, ", ".join(resolved_inner_labels), last_decision


def rule01_theorem(outer_label: str, inner_label: str, decision: GateDecision, *, guarded: bool = False) -> str:
    """Name the Lean theorem behind a decision.

    guarded is for NOT (x IN (...) AND x IS NOT NULL), proved separately because x may be NULL there.
    """
    if decision.allowed:
        return "rule01_sound_guarded" if guarded else "rule01_sound_not_null"
    reason = decision.reason
    if guarded and "is nullable;" in reason:  # only the subquery column is checked then
        return "rule01_unsound_guarded_nullable"
    if "collation" in reason.lower():
        return ""
    if "can be null-extended by an outer join;" in reason:
        return "rule01_unsound_outer_null"
    if "can be null-extended by an outer join in the NOT IN subquery;" in reason:
        return "rule01_unsound_nullable"
    if "is NULL in a total row" in reason:
        return "rule01_unsound_outer_null"
    if "subquery returns a total row" in reason:
        return "rule01_unsound_nullable"
    if "is nullable;" in reason:
        if outer_label in reason and inner_label not in reason:
            return "rule01_unsound_outer_null"
        return "rule01_unsound_nullable"
    return ""
