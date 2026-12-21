# SQL Rewrite Soundness Scorecard

Seven of ten common SQL query rewrites silently change query results under Kleene three-valued logic when a column is nullable or null-extended by an outer join; this Lean 4.36.0 suite constructively proves or refutes all 10 rules with zero `sorry`, matches SQLite3 and DuckDB 10/10, and exposed an outer-join `NOT NULL` bug in `sqlglot` ([#9542](https://github.com/tobymao/sqlglot/issues/9542)).

<p align="center">
  <a href="https://zuhalsicimkaradavut.com/sql-null/">
    <img src="assets/overview.svg" alt="sql-rewrite-scorecard overview diagram" width="100%">
  </a>
</p>

**Interactive browser demo:** [SQL Three-Valued Logic Lab](https://zuhalsicimkaradavut.com/sql-null/) · **10-rule table:** [SCORECARD.md](SCORECARD.md) · **Engine & optimizer audit:** [OPTIMIZER_AUDIT.md](OPTIMIZER_AUDIT.md) · **Author:** [Zuhal Karadavut](https://zuhalsicimkaradavut.com)

```sh
lake build && lake env lean SqlScorecard/AxiomsCheck.lean
python3 -m unittest discover -s tests -v
```

<p align="left">
  <a href="https://github.com/marketplace/actions/sql-3vl-rewrite-guard"><img src="https://img.shields.io/badge/GitHub%20Marketplace-SQL%203VL%20Rewrite%20Guard-blue?logo=github" alt="GitHub Marketplace"></a>
  <a href="https://github.com/zuhalsicim/sql-rewrite-scorecard/actions/workflows/ci.yml"><img src="https://github.com/zuhalsicim/sql-rewrite-scorecard/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://doi.org/10.5281/zenodo.24952532"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.24952532.svg" alt="DOI"></a>
  <a href="SqlScorecard/AxiomsCheck.lean"><img src="https://img.shields.io/badge/Lean_4.36.0-0_sorry-1B6B73.svg" alt="Lean 4.36.0, 0 sorry"></a>
</p>

Every soundness proof and counterexample in this repository is checked constructively by the Lean 4 kernel with zero external dependencies, zero `sorry`, zero custom `axiom` declarations, and zero `Classical.choice`.

## What Is Formalized

- [SqlScorecard/ThreeValued.lean](SqlScorecard/ThreeValued.lean): Kleene strong three-valued logic (`SQLBool` with `kNot`, `kAnd`, `kOr`), `WHERE` clause filtering (`whereAccepts`), nullable `Option Int` comparisons (`sqlEq`, `sqlNeq`, `sqlLt`, `sqlLe`, `sqlGt`, `sqlGe`, `sqlBetween`), set predicates (`sqlIn`, `sqlNotIn`, `sqlNotExists`), aggregates (`sqlCountStar`, `sqlCountCol`), nullable arithmetic (`sqlAdd`, `sqlCoalesce`), and `LEFT OUTER JOIN` (`sqlLeftJoin`).
- [SqlScorecard/Rules.lean](SqlScorecard/Rules.lean): Machine-checked theorems for all 10 rewrite rules, pairing concrete counterexamples for unsound rewrites with exact schema or totality gates that restore universal equivalence.
- [SqlScorecard/AxiomsCheck.lean](SqlScorecard/AxiomsCheck.lean): Constructive axiom audit printing `#print axioms` for every scorecard theorem.
- [SCORECARD.md](SCORECARD.md): Full 10-rule summary table with verdicts, concrete counterexamples, required schema gates, and Lean theorem names.
- [OPTIMIZER_AUDIT.md](OPTIMIZER_AUDIT.md): Empirical execution audit against real SQLite3 3.54.1, DuckDB 2.0.1, and `sqlglot 30.38.0` (`sqlglot.optimizer.optimize`), backed by [optimizer_audit.py](optimizer_audit.py) and [results/optimizer_audit.json](results/optimizer_audit.json).
- [tests/test_sqlite_oracle.py](tests/test_sqlite_oracle.py): Zero-dependency Python `sqlite3` oracle test suite verifying all 10 Lean 4 counterexamples and soundness theorems in CI.
- [schema_gate.py](schema_gate.py): Multi-rule SQL three-valued logic schema gate backed by the Lean 4 theorems in [SqlScorecard/Rules.lean](SqlScorecard/Rules.lean). Checks `rule01` (`NOT IN` subquery nullability, collation, and outer-join null extension), `rule02` (`COUNT(col)` equivalence to `COUNT(*)`), `rule04` (`WHERE x = c OR x <> c` tautology elimination), `rule05` (outer-join `WHERE` filters on the null-producing side), `rule07` (`NOT IN` lists containing `NULL`), and `rule10` (`WHERE x = x` self-equality). [tests/test_schema_gate.py](tests/test_schema_gate.py) tests every rule across sound `NOT NULL` schemas, nullable columns, outer-join null extension, `--rules` filtering, JSON output, and GitHub step summaries.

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

You can run the Lean 4-verified SQL rewrite guard directly in GitHub Actions to check SQL files or inline queries against a DDL schema before merging. The action uses Python's standard library with no external packages to install.

```yaml
- name: Check SQL queries under three-valued logic
  uses: zuhalsicim/sql-rewrite-scorecard@v0
  with:
    schema-file: db/schema.sql
    sql-file: queries/
    rules: "all"
    fail-on-blocked: "true"
```

### Supported Rules

| Rule ID | SQL Pattern Checked | Blocked Condition | Lean Theorems |
| :--- | :--- | :--- | :--- |
| `rule01` | `x NOT IN (SELECT y FROM R)` | Either column is nullable, null-extended by an outer join, or has a mismatched collation. | `rule01_unsound_nullable`, `rule01_unsound_outer_null`, `rule01_sound_not_null` |
| `rule02` | `COUNT(col)` vs `COUNT(*)` | Column is nullable, null-extended by an outer join, `NULL`, or an unverified expression. | `rule02_unsound_nullable`, `rule02_sound_not_null` |
| `rule04` | `WHERE x = c OR x <> c` (or `!=`) | Either operand is nullable, null-extended by an outer join, or `NULL`. | `rule04_unsound_nullable`, `rule04_sound_not_null` |
| `rule05` | `OUTER JOIN ... WHERE r.col <op> ...` | `WHERE` filters a null-producing outer-join column with `=`, `<>`, `!=`, `<`, `<=`, `>`, `>=`, `IN`, `LIKE`, or `BETWEEN` (excluding `IS NULL` and `IS NOT NULL`). | `rule05_unsound_outer_join` |
| `rule07` | `x NOT IN (..., NULL, ...)` | Always blocked because a `NULL` in a `NOT IN` list drops every row. | `rule07_not_in_with_null_always_false`, `rule07_unsound_nullable` |
| `rule10` | `WHERE x = x` | Column `x` is nullable or null-extended by an outer join. | `rule10_unsound_nullable`, `rule10_sound_not_null` |

### Inputs

| Input | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `schema-file` | Yes | | Path to the SQL DDL file defining tables, columns, and `NOT NULL` constraints. |
| `sql-file` | No | `""` | Path to a `.sql` file or a directory of `.sql` files to scan. |
| `query` | No | `""` | Inline SQL query string to scan instead of `sql-file`. |
| `rules` | No | `"all"` | Comma-separated rule IDs (`rule01`, `rule02`, `rule04`, `rule05`, `rule07`, `rule10`) or `"all"`. |
| `fail-on-blocked` | No | `"true"` | Exit non-zero when any SQL rewrite check is blocked. Set to `"false"` for warning mode. |

Provide either `sql-file` or `query`.

### Outputs

| Output | Description |
| :--- | :--- |
| `status` | `passed` when zero checks are blocked, otherwise `blocked`. |
| `passed` | `"true"` when zero checks are blocked, otherwise `"false"`. |
| `checked_count` | Number of SQL rewrite checks evaluated. |
| `blocked_count` | Number of SQL rewrite checks blocked. |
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

## Related Verification & Scientific Computing Suites

- **Formal Verification (Lean 4 & Safe Rust):** [prob-consistency-guard](https://github.com/zuhalsicim/prob-consistency-guard) · [sql-rewrite-scorecard](https://github.com/zuhalsicim/sql-rewrite-scorecard) ([Interactive SQL 3VL Lab](https://zuhalsicimkaradavut.com/sql-null/)) · [clawvm-lean4-audit](https://github.com/zuhalsicim/clawvm-lean4-audit) · [when-tests-pass](https://github.com/zuhalsicim/when-tests-pass) ([Interactive WASM Mysteries](https://zuhalsicimkaradavut.com/when-tests-pass/)) · [Scientia Finita](https://scientia-finita.github.io)
- **Numerical Reliability & Physics Simulation:** [tunnel-taught](https://github.com/zuhalsicim/tunnel-taught) ([WebGPU Wind Tunnel](https://zuhalsicimkaradavut.com/tunnel-taught/)) · [sciml-precision-audit](https://github.com/zuhalsicim/sciml-precision-audit) · [mixed-precision-stencils](https://github.com/zuhalsicim/mixed-precision-stencils) ([Float32 Microscope](https://zuhalsicimkaradavut.com/float32/)) · [cooling-surrogate](https://github.com/zuhalsicim/cooling-surrogate) · [dynamics-release-gate](https://github.com/zuhalsicim/dynamics-release-gate)
- **Inverse Problems, CompBio & Scientific Imaging:** [differentiable-optics](https://github.com/zuhalsicim/differentiable-optics) · [sparse-tomography-lab](https://github.com/zuhalsicim/sparse-tomography-lab) · [inverse-uq-bench](https://github.com/zuhalsicim/inverse-uq-bench) · [geo-med-vision](https://github.com/zuhalsicim/geo-med-vision) · [esm2-precision-audit](https://github.com/zuhalsicim/esm2-precision-audit)
- **Database Security & Production Verification Gates:** [tenant-guard](https://github.com/zuhalsicim/tenant-guard) · [sim-tools-mcp](https://github.com/zuhalsicim/sim-tools-mcp) · [release-gate](https://github.com/zuhalsicim/release-gate) · [resumable-eval](https://github.com/zuhalsicim/resumable-eval) · [how-many-questions](https://github.com/zuhalsicim/how-many-questions)
