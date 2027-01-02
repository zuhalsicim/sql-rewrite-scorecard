# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""SARIF 2.1.0 output for blocked SQL rewrites."""

import json
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from urllib.parse import quote

from sql_rewrite_scorecard.models import SUPPORTED_RULES, ScanReport

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
TOOL_INFO_URI = "https://github.com/zuhalsicim/sql-rewrite-scorecard"

RULE_DESCRIPTIONS: dict[str, str] = {
    "rule01": "NOT IN subquery rewrite to NOT EXISTS under SQL 3VL",
    "rule02": "COUNT(col) equivalence to COUNT(*) on nullable or outer-joined columns",
    "rule04": "Excluded-middle predicate (x = c OR x <> c) equivalence to TRUE",
    "rule05": "OUTER JOIN WHERE filter on null-producing columns pushed into ON",
    "rule07": "NOT IN list containing literal NULL or nullable columns",
    "rule09": "COALESCE(x, 0) + y equivalence to COALESCE(x + y, 0)",
    "rule10": "Self-equality predicate (x = x) equivalence to TRUE",
    "rule11": "EXCEPT / INTERSECT rewrite to NOT EXISTS / EXISTS",
    "rule12": "AVG(col) equivalence to SUM(col) / COUNT(*)",
    "rule13": "ORDER BY x ASC LIMIT 1 equivalence to MIN(x)",
    "rule14": "SUM(a + b) equivalence to SUM(a) + SUM(b)",
    "rule15": "IS DISTINCT FROM (IS / IS NOT) rewrite to <> / =",
    "rule16": "Comparison against literal NULL always evaluates to UNKNOWN",
}


def _tool_version() -> str:
    try:
        return version("sql-rewrite-scorecard")
    except PackageNotFoundError:
        return "0.0.0"


def _driver_rules() -> list[dict[str, object]]:
    return [
        {"id": rule_id, "shortDescription": {"text": RULE_DESCRIPTIONS.get(rule_id, rule_id)}}
        for rule_id in SUPPORTED_RULES
    ]


def _artifact_uri(source: str) -> str:
    if source == "<inline>":
        return "inline.sql"
    path = Path(source)
    return path.as_uri() if path.is_absolute() else quote(path.as_posix())


def format_sarif(report: ScanReport) -> str:
    results = []
    for item in report.findings:
        if item.allowed:
            continue
        location = {
            "artifactLocation": {"uri": _artifact_uri(item.source)},
            "region": {"startLine": item.line},
        }
        results.append(
            {
                "ruleId": item.rule,
                "level": "error",
                "message": {"text": f"{item.display_expression()}: {item.reason}"},
                "locations": [{"physicalLocation": location}],
            }
        )
    driver = {
        "name": "sql-rewrite-gate",
        "version": _tool_version(),
        "informationUri": TOOL_INFO_URI,
        "rules": _driver_rules(),
    }
    payload = {
        "$schema": SARIF_SCHEMA,
        "version": "2.1.0",
        "runs": [{"tool": {"driver": driver}, "results": results}],
    }
    return json.dumps(payload, indent=2)
