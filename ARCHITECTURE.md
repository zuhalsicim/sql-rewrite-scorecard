# Architecture

`sql-rewrite-scorecard` pairs a zero-dependency Lean 4.36.0 proof kernel with a zero-dependency Python 3.11+ schema gate and an optional empirical SQLite3, DuckDB, and `sqlglot` optimizer audit harness.

## Subsystem Map

```mermaid
flowchart TD
    DDL["SQL DDL Schema (.sql)"] --> Null["nullability.py (SQLite In-Memory Catalog & Authorizer)"]
    SQL["Candidate Queries (.sql / inline)"] --> Tok["tokens.py (SQL Lexer & Clause Slicer)"]
    Tok --> AST["ast_visitors.py (FROM/JOIN Null-Extension & CTE Visitor)"]
    Null --> Rules["rewrite_rules.py & rule_tautology.py (Rules 1, 2, 4, 5, 7, 10)"]
    AST --> Rules
    Lean["SqlScorecard/*.lean (Kleene 3VL Proofs, 0 sorry)"] -. "Theorem Attribution" .-> Rules
    Rules --> Gate["gate.py (ScanReport & QueryFinding)"]
    Gate --> CLI["cli.py & action.yml (CLI, JSON, GitHub Step Summary)"]
    Lean -. "Counterexamples & Soundness" .-> Audit["optimizer_audit.py (SQLite3, DuckDB & sqlglot Harness)"]
```

## Module Responsibilities

### Lean 4 Proof Kernel (`SqlScorecard/`)
- `SqlScorecard/ThreeValued.lean`: Defines Kleene strong three-valued truth values (`SQLBool`: `t`, `f`, `u`), logical connectives (`kNot`, `kAnd`, `kOr`), `WHERE` filtering (`whereAccepts`), nullable `Option Int` comparisons, `IN`/`NOT IN`/`NOT EXISTS`, `COUNT(*)` vs `COUNT(col)`, `COALESCE` addition, and `LEFT OUTER JOIN` (`sqlLeftJoin`).
- `SqlScorecard/Rules.lean`: Proves constructive counterexamples and exact schema or join-totality soundness theorems for all 10 SQL rewrite rules.
- `SqlScorecard/AxiomsCheck.lean`: Prints `#print axioms` for every theorem; CI verifies zero `sorryAx` and zero `Classical.choice`.

### Python Schema Gate (`src/sql_rewrite_scorecard/`)
- `models.py`: Immutable dataclasses (`GateDecision`, `QueryFinding`, `ScanReport`, `JoinNode`, `QueryAnalysis`, `NotInSite`, `ColumnNullability`) and rule ID validation (`SUPPORTED_RULES`, `parse_rules`).
- `tokens.py`: Regex-based SQL lexer stripping comments while preserving quoted identifiers, top-level statement splitting, parenthesis matching, and `WHERE`/boolean clause slicing.
- `ast_visitors.py`: Tracks base table sources, CTE scopes, compound `UNION`/`INTERSECT`/`EXCEPT` branches, `NOT IN (SELECT ...)` sites, and which table aliases become null-extended across `LEFT`, `RIGHT`, `FULL`, and nested `OUTER JOIN` trees.
- `nullability.py`: Loads SQL DDL into an isolated `:memory:` SQLite connection guarded by an authorizer that denies `ATTACH`, `DETACH`, and `PRAGMA`, then inspects base `NOT NULL` flags, `EXPLAIN` comparison collations, and outer-join null extension.
- `postgres_ddl.py`: Reads the tables of a PostgreSQL schema without executing it, follows later `ALTER TABLE` statements, inheritance and partitions, and hands column names, `NOT NULL` and collations to the same in-memory catalog. A table it is not sure about is left out, so the rules block on it.
- `rule_tautology.py`: Implements `rule04` (`WHERE x = c OR x <> c` with swapped-operand collation checks) and `rule10` (`WHERE x = x` self-equality).
- `rewrite_rules.py`: Implements `rule01` (`allow_not_in_to_not_exists`), `rule02` (`COUNT(col)` vs `COUNT(*)`), `rule05` (outer-join `WHERE` predicate pushdown hazards), and `rule07` (`NOT IN` literal lists containing `NULL`).
- `gate.py` & `cli.py`: Orchestrates multi-statement and directory scans, formats CLI text/JSON reports, and writes GitHub Actions `$GITHUB_OUTPUT` and `$GITHUB_STEP_SUMMARY` tables. Root `schema_gate.py` is a thin compatibility shim so `action.yml` and direct script invocations run without installing external packages.

### Empirical Optimizer Harness
- `optimizer_engine.py`, `optimizer_rules.py`, and `optimizer_audit.py`: Executes all 10 rewrite rules and 10 outer-join `NOT NULL` boundary cases on real SQLite3, DuckDB, and `sqlglot.optimizer` passes, writing structured output to `results/optimizer_audit.json`. Root `optimizer_audit.py` re-exports the module for direct CLI execution.
- `engines/compare.py`: Runs random queries on several engines and reports where the rows differ. It needs the packages in `engines/requirements.txt`, so it is not part of the package.

### Browser Playground (`playground/`)
- `index.html`, `app.js`, `examples.js`, `style.css`: The page. It has no build tools and no JavaScript packages.
- `worker.js` and `check.py`: Start Python in the browser with Pyodide and hand both texts to the package, unchanged. A new rule shows up on the page without any work there, apart from its title in `app.js`.
- `scripts/build_playground.py` packs the page and the package into one folder; `.github/workflows/playground.yml` publishes it from `main`. To try a change: `python scripts/build_playground.py site`, then `python -m http.server --directory site`.

## Extending the Suite with a New Rewrite Rule

1. **Prove the counterexample and gate in Lean 4:** Add the operator (if needed) to `SqlScorecard/ThreeValued.lean`, prove both the nullable/outer-join counterexample and the gated equivalence theorem in `SqlScorecard/Rules.lean`, and register `#print axioms` in `SqlScorecard/AxiomsCheck.lean`.
2. **Add an oracle test:** Add a concrete SQLite3 execution test in `tests/test_sqlite_oracle.py` confirming that real SQLite3 row sets match both the counterexample and the gated theorem.
3. **Implement the AST/schema check:** Register the rule ID in `SUPPORTED_RULES` (`src/sql_rewrite_scorecard/models.py`), add a check function in `rewrite_rules.py` (or a focused sibling module under 450 lines) that attributes each finding to the corresponding Lean theorem name, and wire it into `_scan_block_extra_rules` in `gate.py`.
4. **Add mirrored unit tests:** Add sound `NOT NULL`, nullable, outer-join null-extended, CTE/derived-table fail-closed, and CLI `--rules` tests under `tests/`.
