# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Command-line interface and GitHub Actions output formatters for SQL 3VL Rewrite Guard."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from sql_rewrite_scorecard.gate import scan_sql_path, scan_sql_text
from sql_rewrite_scorecard.models import SUPPORTED_RULES, ScanReport, parse_rules
from sql_rewrite_scorecard.nullability import SCHEMA_DIALECTS, load_schema_connection


def _escape_md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def format_step_summary(report: ScanReport) -> str:
    lines = [
        "### SQL 3VL Rewrite Guard",
        "",
        report.summary,
        "",
    ]
    if report.findings:
        lines.append("| Status | Rule | Lean Theorem | Source | Line | Expression | Reason |")
        lines.append("| :--- | :--- | :--- | :--- | ---: | :--- | :--- |")
        for item in report.findings:
            badge = "Allowed" if item.allowed else "Blocked"
            rule_cell = _escape_md_cell(item.rule)
            theorem_cell = f"`{_escape_md_cell(item.lean_theorem)}`" if item.lean_theorem else "-"
            expr_cell = _escape_md_cell(item.display_expression())
            src = _escape_md_cell(item.source)
            reason = _escape_md_cell(item.reason)
            lines.append(
                f"| {badge} | `{rule_cell}` | {theorem_cell} | `{src}` | {item.line} | `{expr_cell}` | {reason} |"
            )
        lines.append("")
    return "\n".join(lines)


def _write_github_output(report: ScanReport, output_path: Path) -> None:
    safe_summary = report.summary.replace("\r", " ").replace("\n", " ")
    lines = [
        f"status={report.status}",
        f"passed={'true' if report.passed else 'false'}",
        f"checked_count={report.checked_count}",
        f"blocked_count={report.blocked_count}",
        f"summary={safe_summary}",
    ]
    with output_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


def _write_github_step_summary(report: ScanReport, summary_path: Path) -> None:
    with summary_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(format_step_summary(report))


def format_text_report(report: ScanReport) -> str:
    lines = [report.summary]
    for item in report.findings:
        tag = "ALLOW" if item.allowed else "BLOCK"
        theorem_suffix = f" [{item.lean_theorem}]" if item.lean_theorem else ""
        expr = item.display_expression()
        lines.append(f"[{tag}] [{item.rule}] {item.source}:{item.line} ({expr}): {item.reason}{theorem_suffix}")
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Check SQL queries against Lean 4-verified three-valued logic equivalence rules "
            "for NULL columns, outer joins, COUNT(col), NOT IN, and tautologies."
        )
    )
    parser.add_argument(
        "--schema",
        required=True,
        type=Path,
        help="Path to SQL DDL schema file.",
    )
    parser.add_argument(
        "--dialect",
        choices=SCHEMA_DIALECTS,
        default="sqlite",
        help="How to read the schema file; 'postgres' reads pg_dump --schema-only and 'mysql' reads mysqldump --no-data (default: sqlite).",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--query",
        type=str,
        help="Inline SQL query string to scan.",
    )
    target.add_argument(
        "--sql-file",
        type=Path,
        nargs="+",
        help="Paths to .sql files or directories of .sql files to scan.",
    )
    parser.add_argument(
        "--rules",
        type=str,
        default="all",
        help=(
            f"Comma-separated list of rules to run or 'all' (supported: {', '.join(SUPPORTED_RULES)}; default: all)."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON output.",
    )
    parser.add_argument(
        "--github-output",
        action="store_true",
        help="Write action outputs to $GITHUB_OUTPUT when set.",
    )
    parser.add_argument(
        "--github-step-summary",
        action="store_true",
        help="Append a Markdown table to $GITHUB_STEP_SUMMARY when set.",
    )
    parser.add_argument(
        "--warn-only",
        action="store_true",
        help="Exit 0 even when queries are blocked.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        active_rules = parse_rules(args.rules)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    try:
        conn = load_schema_connection(args.schema, args.dialect)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    try:
        if args.query is not None:
            findings = scan_sql_text(conn, args.query, source="<inline>", rules=active_rules)
        else:
            findings = [item for path in args.sql_file for item in scan_sql_path(conn, path, rules=active_rules)]
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()

    report = ScanReport(tuple(findings))

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_text_report(report))

    if args.github_output:
        gh_output = os.environ.get("GITHUB_OUTPUT")
        if gh_output:
            _write_github_output(report, Path(gh_output))

    if args.github_step_summary:
        gh_summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if gh_summary:
            _write_github_step_summary(report, Path(gh_summary))

    if report.blocked_count > 0 and not args.warn_only:
        return 1
    return 0
