# SQL Rewrite Soundness Scorecard

<p>
  <a href="https://github.com/marketplace/actions/sql-3vl-rewrite-guard"><img src="https://img.shields.io/badge/GitHub%20Marketplace-SQL%203VL%20Rewrite%20Guard-blue?logo=github" alt="GitHub Marketplace"></a>
  <a href="https://github.com/zuhalsicim/sql-rewrite-scorecard/actions/workflows/ci.yml"><img src="https://github.com/zuhalsicim/sql-rewrite-scorecard/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://doi.org/10.5281/zenodo.24952532"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.24952532.svg" alt="DOI"></a>
  <a href="lean-toolchain"><img src="https://img.shields.io/badge/Lean-4.36.0-1B6B73.svg" alt="Lean 4.36.0"></a>
  <a href="SqlScorecard/AxiomsCheck.lean"><img src="https://img.shields.io/badge/sorry-0-1B6B73.svg" alt="0 sorry"></a>
  <a href="https://zuhalsicimkaradavut.com/sql-null/"><img src="https://img.shields.io/badge/Author-zuhalsicimkaradavut.com-2C3E50.svg" alt="zuhalsicimkaradavut.com"></a>
</p>

A standalone, machine-checked Lean 4.36.0 verification suite auditing 10 common SQL query rewrites under Kleene strong three-valued logic, nullable columns, and outer joins.

Query optimizers, engineers, and Text-to-SQL models routinely rewrite SQL predicates and joins using intuitions from classical two-valued logic. Under SQL three-valued logic (`TRUE`, `FALSE`, `UNKNOWN`), several familiar rewrites silently change query results unless specific schema constraints hold. Other rewrites remain universally sound even when `NULL` values appear.

Every soundness proof and counterexample in this repository is checked constructively by the Lean 4 kernel with zero external dependencies, zero `sorry`, zero custom `axiom` declarations, and zero `Classical.choice`.

## What Is Formalized

- [SqlScorecard/ThreeValued.lean](SqlScorecard/ThreeValued.lean): Kleene strong three-valued logic (`SQLBool` with `kNot`, `kAnd`, `kOr`), `WHERE` clause filtering (`whereAccepts`), nullable `Option Int` comparisons (`sqlEq`, `sqlNeq`, `sqlLt`, `sqlLe`, `sqlGt`, `sqlGe`, `sqlBetween`), set predicates (`sqlIn`, `sqlNotIn`, `sqlNotExists`), aggregates (`sqlCountStar`, `sqlCountCol`), nullable arithmetic (`sqlAdd`, `sqlCoalesce`), and `LEFT OUTER JOIN` (`sqlLeftJoin`).
- [SqlScorecard/Rules.lean](SqlScorecard/Rules.lean): Machine-checked theorems for all 10 rewrite rules, pairing concrete counterexamples for unsound rewrites with exact schema or totality gates that restore universal equivalence.
- [SqlScorecard/AxiomsCheck.lean](SqlScorecard/AxiomsCheck.lean): Constructive axiom audit printing `#print axioms` for every scorecard theorem.
- [SCORECARD.md](SCORECARD.md): Full 10-rule summary table with verdicts, concrete counterexamples, required schema gates, and Lean theorem names.
- [OPTIMIZER_AUDIT.md](OPTIMIZER_AUDIT.md): Empirical execution audit against real SQLite3 3.54.1, DuckDB 2.0.1, and `sqlglot 30.38.0` (`sqlglot.optimizer.optimize`), backed by [optimizer_audit.py](optimizer_audit.py) and [results/optimizer_audit.json](results/optimizer_audit.json).
- [tests/test_sqlite_oracle.py](tests/test_sqlite_oracle.py): Zero-dependency Python `sqlite3` oracle test suite verifying all 10 Lean 4 counterexamples and soundness theorems in CI.
- [schema_gate.py](schema_gate.py): Rejects Rule 1 (`NOT IN` to `NOT EXISTS`) unless `PRAGMA table_info` reports `NOT NULL` on both the outer column and the subquery column, both columns share the same SQLite collation, and neither column is null-extended by a `LEFT`, `RIGHT`, or `FULL OUTER JOIN` (via `query` analysis or `outer_null_extended=True` / `inner_null_extended=True`). [tests/test_schema_gate.py](tests/test_schema_gate.py) checks the base-table NULL counterexamples in [SCORECARD.md](SCORECARD.md), outer-join null-extended `NOT NULL` columns on both the outer query and the `NOT IN` subquery, SQL keyword and case-insensitive identifiers, and `BINARY` vs `NOCASE` collation divergence.

## Scorecard Summary

- **2 rules are universally sound in full three-valued logic:** Rule 3 (`x <> c` to `NOT (x = c)`) and Rule 8 (`x BETWEEN a AND b` to `NOT (x < a OR x > b)`).
- **1 rule is sound only in positive `WHERE` position:** Rule 6 (`WHERE x IN (a, NULL)` to `WHERE x = a`), because `WHERE` drops both `FALSE` and `UNKNOWN`. Outside `WHERE` (for example under `NOT`), the three-valued results diverge, which causes Rule 7 to fail.
- **7 rules are unsound without a schema or join-coverage gate:** Rules 1, 2, 4, 5, 7, 9, and 10 each have a machine-checked counterexample and a corresponding conditional soundness theorem stating the exact constraint required for equivalence.

## Empirical Engine and Optimizer Audit

Full tables and reproducible queries are in [OPTIMIZER_AUDIT.md](OPTIMIZER_AUDIT.md).

- **SQLite3 3.54.1 and DuckDB 2.0.1 match the Lean 4 Kleene 3VL theorems 10/10:** Every counterexample diverges as predicted, every gated theorem matches once its constraint holds, and Rule 6 exhibits the exact `WHERE` vs raw 3VL `SELECT` split.
- **`sqlglot 30.38.0` preserves semantics 10/10 on the standalone rules under nullable schemas:** Its passes guard `NOT IN (SELECT ...)`, `LEFT JOIN ... WHERE`, `IN`/`NOT IN` with `NULL`, `COALESCE` arithmetic, and self-equality.
- **Real outer-join `NOT NULL` bug found in `sqlglot 30.38.0` (8/8 boundary flips in both DuckDB and SQLite3):** When a schema declares base table columns as `NOT NULL` (`nullable=False`), `sqlglot/optimizer/annotate_types.py:555` marks those columns `meta["nonnull"] = True` without clearing that metadata on the `NULL`-producing side of `LEFT`, `RIGHT`, or `FULL OUTER JOIN`s. Downstream `simplify` passes (`remove_complements`, `absorb_and_eliminate`, `_simplify_comparison`, and `propagate_constants`) then drop `WHERE` filters or fold `NULL`-yielding expressions to `FALSE`, silently altering query output on unmatched outer-join rows across `duckdb`, `sqlite`, and `postgres` dialects. Reported upstream in [tobymao/sqlglot#9542](https://github.com/tobymao/sqlglot/issues/9542) with a tested reference fix branch at [zuhalsicim/sqlglot@fix/outer-join-nonnull](https://github.com/zuhalsicim/sqlglot/tree/fix/outer-join-nonnull).

## GitHub Action

You can run the Rule 1 schema gate directly in GitHub Actions to check SQL files or inline queries against a DDL schema before merging. The action uses Python's standard library with no external packages to install.

```yaml
- name: Check SQL NOT IN subqueries
  uses: zuhalsicim/sql-rewrite-scorecard@v0
  with:
    schema-file: db/schema.sql
    sql-file: queries/
    fail-on-blocked: "true"
```

### Inputs

| Input | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `schema-file` | Yes | | Path to the SQL DDL file defining tables, columns, and `NOT NULL` constraints. |
| `sql-file` | No | `""` | Path to a `.sql` file or a directory of `.sql` files to scan. |
| `query` | No | `""` | Inline SQL query string to scan instead of `sql-file`. |
| `fail-on-blocked` | No | `"true"` | Exit non-zero when any `NOT IN (SELECT ...)` subquery is blocked. Set to `"false"` for warning mode. |

Provide either `sql-file` or `query`.

### Outputs

| Output | Description |
| :--- | :--- |
| `status` | `passed` when zero subqueries are blocked, otherwise `blocked`. |
| `passed` | `"true"` when zero subqueries are blocked, otherwise `"false"`. |
| `checked_count` | Number of `NOT IN (SELECT ...)` subqueries checked. |
| `blocked_count` | Number of `NOT IN (SELECT ...)` subqueries blocked. |
| `summary` | Single-line count of allowed and blocked checks. |

## Build and Verify

Requires Lean 4.36.0 (`leanprover/lean4:v4.36.0`). Because the Lean project uses only Lean core with no external packages, a full build finishes in a few seconds.

```sh
lake build
lake env lean SqlScorecard/AxiomsCheck.lean
python3 -m unittest discover -s tests -v
```

The axiom audit confirms that every theorem depends at most on constructive core Lean axioms (`propext`, and `Quot.sound` in `rule05_sound_when_total`), with zero `sorryAx` and zero `Classical.choice`.

## Citation

Metadata is provided in [CITATION.cff](CITATION.cff) (DOI: [10.5281/zenodo.24952532](https://doi.org/10.5281/zenodo.24952532)).

## Author

Zuhal Sicim Karadavut ([zuhalsicimkaradavut.com](https://zuhalsicimkaradavut.com), ORCID [0009-0008-0228-3282](https://orcid.org/0009-0008-0228-3282))

## License

Apache License 2.0. Copyright (c) 2026 Zuhal Karadavut.
