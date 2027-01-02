# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Top-level SQL 3VL schema gate scanning SQL text and file trees across enabled rules."""

from __future__ import annotations

import sqlite3
from collections.abc import Collection
from dataclasses import replace
from pathlib import Path

from sql_rewrite_scorecard.ast_visitors import (
    analyze_query_tokens,
    collect_not_in_sites,
    extract_join_on_clauses,
    has_not_in_tokens,
    parse_with_clauses,
    split_compound_branches,
)
from sql_rewrite_scorecard.models import (
    SUPPORTED_RULES,
    GateDecision,
    JoinNode,
    QueryFinding,
    ScanReport,
    Token,
    normalize_rules,
    parse_rules,
)
from sql_rewrite_scorecard.nullability import load_schema_catalog, load_schema_connection
from sql_rewrite_scorecard.rewrite_rules import (
    allow_not_in_to_not_exists,
    check_rule02_count,
    check_rule04_expr,
    check_rule05_where,
    check_rule07_not_in_null_list,
    check_rule10_self_equality,
    check_rule12_avg,
    check_rule15_is_distinct_from,
    evaluate_not_in_site,
    rule01_theorem,
)
from sql_rewrite_scorecard.rule09_coalesce import check_rule09_coalesce_add
from sql_rewrite_scorecard.rule10_where_filter import build_rule10_where_context
from sql_rewrite_scorecard.rule11_set_operations import check_rule11_set_operations
from sql_rewrite_scorecard.rule13_min_limit import check_rule13_min_limit
from sql_rewrite_scorecard.rule16_null_comparison import check_rule16_null_comparison
from sql_rewrite_scorecard.rule_sum import check_rule14_sum_of_addition
from sql_rewrite_scorecard.tokens import (
    extract_case_when_predicates,
    extract_clause_slices,
    find_matching_paren,
    is_punct,
    is_subquery_tokens,
    is_word,
    split_sql_statements,
    tokenize_sql,
    unwrap_parens,
)


def _scan_block_extra_rules(
    conn: sqlite3.Connection,
    tokens: list[Token],
    active_rules: frozenset[str],
    tables: dict[str, str],
    columns: dict[str, dict[str, str]],
    *,
    source: str,
    stmt_index: int,
    line: int,
    stmt_sql: str,
    outer_ctes: dict[str, JoinNode] | None = None,
    enclosing: JoinNode | None = None,
) -> list[QueryFinding]:
    unwrapped = unwrap_parens(tokens)
    ctes, pos, _, cte_bodies = parse_with_clauses(unwrapped, outer_ctes)
    findings: list[QueryFinding] = []
    for body_tokens, body_ctes in cte_bodies:
        findings.extend(
            _scan_block_extra_rules(
                conn,
                body_tokens,
                active_rules,
                tables,
                columns,
                source=source,
                stmt_index=stmt_index,
                line=line,
                stmt_sql=stmt_sql,
                outer_ctes=body_ctes,
                enclosing=enclosing,
            )
        )

    ctx = {"source": source, "stmt_index": stmt_index, "line": line, "stmt_sql": stmt_sql}
    if "rule11" in active_rules:
        findings.extend(
            check_rule11_set_operations(conn, unwrapped[pos:], ctes, enclosing, tables, columns, **ctx)
        )
    for branch in split_compound_branches(unwrapped[pos:]):
        branch_unwrapped = unwrap_parens(branch)
        if is_word(branch_unwrapped, 0, "WITH") or len(split_compound_branches(branch_unwrapped)) > 1:
            findings.extend(
                _scan_block_extra_rules(
                    conn,
                    branch_unwrapped,
                    active_rules,
                    tables,
                    columns,
                    source=source,
                    stmt_index=stmt_index,
                    line=line,
                    stmt_sql=stmt_sql,
                    outer_ctes=ctes,
                    enclosing=enclosing,
                )
            )
            continue
        branch_analysis = analyze_query_tokens(branch_unwrapped, ctes)
        node = branch_analysis.outer
        scope = replace(node, enclosing=enclosing) if enclosing is not None else node
        if "rule02" in active_rules:
            findings.extend(check_rule02_count(conn, branch_unwrapped, scope, tables, columns, **ctx))
        where_clauses = (
            extract_clause_slices(branch_unwrapped, frozenset({"WHERE"}))
            if active_rules & frozenset({"rule04", "rule05", "rule10", "rule15", "rule16"})
            else []
        )
        join_on_clauses = (
            extract_join_on_clauses(branch_unwrapped)
            if active_rules & frozenset({"rule10", "rule15", "rule16"})
            else []
        )
        if "rule04" in active_rules:
            for clause in where_clauses:
                findings.extend(check_rule04_expr(conn, clause, scope, tables, columns, **ctx))
        if "rule05" in active_rules:
            for clause in where_clauses:
                findings.extend(check_rule05_where(conn, clause, scope, tables, columns, **ctx))
        if "rule07" in active_rules:
            findings.extend(check_rule07_not_in_null_list(conn, branch_unwrapped, scope, tables, columns, **ctx))
        if "rule09" in active_rules:
            findings.extend(check_rule09_coalesce_add(conn, branch_unwrapped, scope, tables, columns, **ctx))
        if active_rules & frozenset({"rule10", "rule15", "rule16"}):
            non_where_clauses = list(join_on_clauses)
            non_where_clauses.extend(extract_clause_slices(branch_unwrapped, frozenset({"HAVING"})))
            non_where_clauses.extend(extract_case_when_predicates(branch_unwrapped))
            predicate_clauses = [*where_clauses, *non_where_clauses]

            if "rule10" in active_rules:
                where_context = build_rule10_where_context(branch_unwrapped, scope, tables, columns)
                for clause in where_clauses:
                    findings.extend(
                        check_rule10_self_equality(
                            conn, clause, scope, tables, columns, where_context=where_context, **ctx
                        )
                    )
                for clause in non_where_clauses:
                    findings.extend(check_rule10_self_equality(conn, clause, scope, tables, columns, **ctx))

            if "rule15" in active_rules:
                for clause in predicate_clauses:
                    findings.extend(
                        check_rule15_is_distinct_from(
                            conn, clause, scope, tables, columns, **ctx
                        )
                    )

            if "rule16" in active_rules:
                for clause in predicate_clauses:
                    findings.extend(
                        check_rule16_null_comparison(clause, **ctx)
                    )
        if "rule12" in active_rules:
            findings.extend(check_rule12_avg(conn, branch_unwrapped, scope, tables, columns, **ctx))
        if "rule13" in active_rules:
            findings.extend(check_rule13_min_limit(conn, branch_unwrapped, scope, tables, columns, **ctx))
        if "rule14" in active_rules:
            findings.extend(check_rule14_sum_of_addition(conn, branch_unwrapped, scope, tables, columns, **ctx))

        idx = 0
        end = len(branch_unwrapped)
        while idx < end:
            if is_punct(branch_unwrapped, idx, "("):
                close_idx = find_matching_paren(branch_unwrapped, idx)
                inner_tokens = branch_unwrapped[idx + 1 : close_idx]
                if is_subquery_tokens(inner_tokens):
                    findings.extend(
                        _scan_block_extra_rules(
                            conn,
                            inner_tokens,
                            active_rules,
                            tables,
                            columns,
                            outer_ctes=ctes,
                            enclosing=scope,
                            **ctx,
                        )
                    )
                    idx = close_idx + 1
                    continue
            idx += 1
    return findings


def scan_sql_text(
    conn: sqlite3.Connection,
    sql_text: str,
    *,
    source: str = "<inline>",
    rules: Collection[str] | str | None = None,
) -> list[QueryFinding]:
    """Scan SQL statements against enabled Lean 4-verified 3VL equivalence rules."""
    active_rules = normalize_rules(rules)
    extra_rules = active_rules - frozenset({"rule01"})
    tables, columns = load_schema_catalog(conn)
    findings: list[QueryFinding] = []
    for stmt_index, (line, stmt_sql) in enumerate(split_sql_statements(sql_text), start=1):
        tokens = tokenize_sql(stmt_sql)
        if "rule01" in active_rules and has_not_in_tokens(tokens):
            try:
                sites = collect_not_in_sites(tokens)
            except ValueError as exc:
                findings.append(
                    QueryFinding(
                        source=source,
                        statement_index=stmt_index,
                        line=line,
                        outer_column="<unknown>",
                        inner_column="<unknown>",
                        allowed=False,
                        reason=f"Blocked: could not parse query to verify NOT IN safety ({exc}).",
                        query=stmt_sql,
                        rule="rule01",
                        lean_theorem="",
                    )
                )
                continue
            single_site = len(sites) == 1
            for site in sites:
                outer_label, inner_label, decision = evaluate_not_in_site(
                    conn,
                    stmt_sql,
                    site,
                    single_site,
                    tables,
                    columns,
                )
                findings.append(
                    QueryFinding(
                        source=source,
                        statement_index=stmt_index,
                        line=line,
                        outer_column=outer_label,
                        inner_column=inner_label,
                        allowed=decision.allowed,
                        reason=decision.reason,
                        query=stmt_sql,
                        rule="rule01",
                        lean_theorem=rule01_theorem(outer_label, inner_label, decision, guarded=site.lhs_guarded),
                    )
                )
        if extra_rules:
            try:
                findings.extend(
                    _scan_block_extra_rules(
                        conn,
                        tokens,
                        extra_rules,
                        tables,
                        columns,
                        source=source,
                        stmt_index=stmt_index,
                        line=line,
                        stmt_sql=stmt_sql,
                    )
                )
            except ValueError as exc:
                findings.append(
                    QueryFinding(
                        source=source,
                        statement_index=stmt_index,
                        line=line,
                        outer_column="<unknown>",
                        inner_column="<unknown>",
                        allowed=False,
                        reason=f"Blocked: could not parse query for 3VL rule checks ({exc}).",
                        query=stmt_sql,
                        rule=sorted(extra_rules)[0],
                        lean_theorem="",
                    )
                )
    return findings


def scan_sql_path(
    conn: sqlite3.Connection,
    sql_path: Path,
    *,
    rules: Collection[str] | str | None = None,
) -> list[QueryFinding]:
    """Scan a single .sql file or all .sql files under a directory."""
    active_rules = normalize_rules(rules)
    if not sql_path.exists():
        raise ValueError(f"SQL path not found: {sql_path}")
    if sql_path.is_file():
        files = [sql_path]
    elif sql_path.is_dir():
        files = sorted(path for path in sql_path.rglob("*.sql") if path.is_file())
    else:
        raise ValueError(f"Unsupported SQL path: {sql_path}")

    findings: list[QueryFinding] = []
    for file_path in files:
        sql_text = file_path.read_text(encoding="utf-8-sig")
        findings.extend(scan_sql_text(conn, sql_text, source=file_path.as_posix(), rules=active_rules))
    return findings


__all__ = [
    "SUPPORTED_RULES",
    "GateDecision",
    "QueryFinding",
    "ScanReport",
    "allow_not_in_to_not_exists",
    "load_schema_connection",
    "parse_rules",
    "scan_sql_path",
    "scan_sql_text",
]
