# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Core data models, rule identifiers, and AST node structures for SQL 3VL rewrite checks."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

SUPPORTED_RULES: tuple[str, ...] = (
    "rule01",
    "rule02",
    "rule04",
    "rule05",
    "rule07",
    "rule09",
    "rule10",
    "rule11",
    "rule12",
    "rule13",
    "rule14",
    "rule15",
    "rule16",
)
SUPPORTED_RULE_SET: frozenset[str] = frozenset(SUPPORTED_RULES)

Token = tuple[str, str]
# (table, name). A CTE or derived table has no table, and the tables inside it have no name.
SourceRef = tuple[str | None, str | None]
ColumnRef = tuple[str | None, str]
# Stands in for a subquery column that is a number or a string, such as SELECT 1.
CONSTANT = "<constant>"
COUNT_STAR = "COUNT(*)"
COALESCE = "COALESCE with a non-NULL constant fallback"


def parse_rules(rules_spec: str) -> frozenset[str]:
    """Parse a comma-separated rule list or 'all' into validated rule IDs."""
    raw = rules_spec.strip()
    if not raw:
        raise ValueError(f"Empty --rules specification. Supported rules: all, {', '.join(SUPPORTED_RULES)}.")
    parts = [part.strip().lower() for part in raw.split(",")]
    if any(not part for part in parts):
        raise ValueError(
            f"Malformed --rules specification {rules_spec!r}. Supported rules: all, {', '.join(SUPPORTED_RULES)}."
        )
    valid_tokens = SUPPORTED_RULE_SET | {"all"}
    unknown = [part for part in parts if part not in valid_tokens]
    if unknown:
        raise ValueError(
            f"Unknown rule ID(s): {', '.join(unknown)}. Supported rules: all, {', '.join(SUPPORTED_RULES)}."
        )
    if "all" in parts:
        return SUPPORTED_RULE_SET
    return frozenset(parts)


def normalize_rules(rules: Collection[str] | str | None) -> frozenset[str]:
    """Normalize None, a comma-separated string, or a collection of rule names."""
    if rules is None:
        return SUPPORTED_RULE_SET
    if isinstance(rules, str):
        return parse_rules(rules)
    joined = ",".join(rules)
    return parse_rules(joined)


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    reason: str


@dataclass(frozen=True)
class QueryFinding:
    source: str
    statement_index: int
    line: int
    outer_column: str
    inner_column: str
    allowed: bool
    reason: str
    query: str
    rule: str = "rule01"
    lean_theorem: str = ""
    display_operator: str = "="

    def display_expression(self) -> str:
        if self.rule in ("rule01", "rule07"):
            return f"{self.outer_column} NOT IN {self.inner_column}"
        if self.rule == "rule02":
            return f"COUNT({self.outer_column})"
        if self.rule == "rule04":
            return f"{self.outer_column} = {self.inner_column} OR {self.outer_column} <> {self.inner_column}"
        if self.rule == "rule05":
            return f"WHERE {self.outer_column} {self.inner_column}"
        if self.rule in ("rule10", "rule11"):
            return f"{self.outer_column} {self.display_operator} {self.inner_column}"
        if self.rule == "rule12":
            return f"AVG({self.outer_column})"
        if self.rule == "rule13":
            return f"ORDER BY {self.outer_column} ASC LIMIT 1"
        if self.rule == "rule14":
            return f"SUM({self.outer_column})"
        if self.rule in ("rule15", "rule16"):
            return f"{self.outer_column} {self.display_operator} {self.inner_column}".strip()
        return f"{self.outer_column} {self.inner_column}".strip()

    def to_dict(self) -> dict[str, object]:
        return {
            "rule": self.rule,
            "lean_theorem": self.lean_theorem,
            "source": self.source,
            "statement_index": self.statement_index,
            "line": self.line,
            "outer_column": self.outer_column,
            "inner_column": self.inner_column,
            "allowed": self.allowed,
            "reason": self.reason,
            "query": self.query,
        }


@dataclass(frozen=True)
class ScanReport:
    findings: tuple[QueryFinding, ...]

    @property
    def checked_count(self) -> int:
        return len(self.findings)

    @property
    def blocked_count(self) -> int:
        return sum(1 for item in self.findings if not item.allowed)

    @property
    def passed(self) -> bool:
        return self.blocked_count == 0

    @property
    def status(self) -> str:
        return "passed" if self.passed else "blocked"

    @property
    def summary(self) -> str:
        allowed_count = self.checked_count - self.blocked_count
        noun = "check" if self.checked_count == 1 else "checks"
        return (
            f"Checked {self.checked_count} SQL rewrite {noun}: {allowed_count} allowed, {self.blocked_count} blocked."
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "passed": self.passed,
            "checked_count": self.checked_count,
            "blocked_count": self.blocked_count,
            "summary": self.summary,
            "findings": [item.to_dict() for item in self.findings],
        }


@dataclass(frozen=True)
class ColumnNullability:
    label: str
    is_not_null: bool
    is_null_extended: bool
    error: str | None
    resolved_key: tuple[str, str, str | None] | None


@dataclass(frozen=True)
class JoinNode:
    sources: frozenset[SourceRef]
    null_extended: frozenset[SourceRef]
    # A total row of ROLLUP, CUBE or GROUPING SETS can hold NULL in these sources.
    total_row: bool = False
    enclosing: JoinNode | None = None
    # Columns that top-level WHERE conjunctions guarantee are not NULL (no top-level OR).
    where_not_null: tuple[ColumnRef, ...] = ()
    # Set when this query is exactly SELECT * FROM one table: that table's name.
    passthrough: str | None = None


@dataclass(frozen=True)
class QueryAnalysis:
    outer: JoinNode
    not_in_subqueries: tuple[JoinNode, ...]


@dataclass(frozen=True)
class NotInSite:
    outer_node: JoinNode
    lhs_ref: ColumnRef | None
    inner_branches: tuple[tuple[JoinNode, ColumnRef | str | None], ...]
    # The queries around this one, innermost first.
    enclosing: tuple[JoinNode, ...] = ()
    # NOT (x IN (...) AND x IS NOT NULL): a NULL x cannot change the result.
    lhs_guarded: bool = False
    outer_where_not_null: tuple[ColumnRef, ...] = ()
