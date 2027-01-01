# SQL Rewrite Soundness Scorecard

[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/18874/badge)](https://www.bestpractices.dev/projects/18874)

<p>
  <a href="https://github.com/zuhalsicim/sql-rewrite-scorecard/stargazers"><img src="https://img.shields.io/github/stars/zuhalsicim/sql-rewrite-scorecard?style=social" alt="GitHub Stars"></a>
  <a href="https://github.com/marketplace/actions/sql-3vl-rewrite-guard"><img src="https://img.shields.io/badge/GitHub%20Marketplace-SQL%203VL%20Rewrite%20Guard-blue?logo=github" alt="GitHub Marketplace"></a>
  <a href="https://github.com/zuhalsicim/sql-rewrite-scorecard/releases/latest"><img src="https://img.shields.io/github/v/release/zuhalsicim/sql-rewrite-scorecard" alt="Latest Release"></a>
  <a href="https://github.com/zuhalsicim/sql-rewrite-scorecard/actions/workflows/ci.yml"><img src="https://github.com/zuhalsicim/sql-rewrite-scorecard/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://codecov.io/gh/zuhalsicim/sql-rewrite-scorecard"><img src="https://codecov.io/gh/zuhalsicim/sql-rewrite-scorecard/graph/badge.svg" alt="Codecov"></a>
  <a href="https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/SqlScorecard/AxiomsCheck.lean"><img src="https://img.shields.io/badge/Lean_4.36.0-0_sorry-1B6B73.svg" alt="Lean 4.36.0, 0 sorry"></a>
  <a href="https://doi.org/10.5281/zenodo.24952531"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.24952531.svg" alt="DOI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-1B6B73.svg" alt="License: Apache-2.0"></a>
  <a href="https://codespaces.new/zuhalsicim/sql-rewrite-scorecard"><img src="https://img.shields.io/badge/Open_in-GitHub_Codespaces-black?logo=github" alt="Open in GitHub Codespaces"></a>
</p>

<p align="center">
  <a href="https://zuhalsicimkaradavut.com/sql-null/"><img src="assets/sql-scorecard-og.png" alt="SQL Rewrite Soundness Scorecard: 10 rules proved in Lean 4, 8/10 sqlglot outer-join flips, wrong rows in Polars, sqlglot, and DataFusion, 16 LLMs tested" width="100%"></a>
</p>

Which SQL rewrites are safe when a column can be `NULL`? `NOT IN` becomes `NOT EXISTS`, `COUNT(col)` becomes
`COUNT(*)`, the query still runs, and it returns other rows without an error. Of the ten common rewrites
here, seven are unsafe until the schema or the query meets a condition, two always hold, and one holds only
in a `WHERE`.

- **Proved.** Each of the ten is proved in Lean 4, the unsafe ones with a counterexample ([SCORECARD.md](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/SCORECARD.md)).
- **Checked before merge.** A Python package without dependencies, a pre-commit hook and a GitHub Action read your queries against your SQLite or PostgreSQL schema and block the unsafe ones.
- **Tried on real engines.** Random queries on five SQL engines found wrong rows in Polars, sqlglot and DataFusion ([engines](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/engines/README.md)).
- **Asked of 16 language models.** The strongest made no mistake. GPT-5.4 nano called 16 of 57 unsafe rewrites safe, and one model found an error in the answer key ([study](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/study/README.md)).

<p align="center">
  <a href="https://zuhalsicimkaradavut.com/sql-rewrite-scorecard/">
    <img src="https://raw.githubusercontent.com/zuhalsicim/sql-rewrite-scorecard/main/assets/playground-live.png" alt="Live browser checker flagging an unsafe NOT IN rewrite on a nullable column with Lean 4 proof rule01_unsound_nullable" width="100%">
  </a>
</p>

- **Try it in your browser:** [paste a schema and your queries](https://zuhalsicimkaradavut.com/sql-rewrite-scorecard/), nothing to install and nothing sent anywhere · **HF Space:** [SQL Rewrite Scorecard Live](https://huggingface.co/spaces/ZuhalSicim/sql-rewrite-scorecard-live)
- **Interactive SQL 3VL Lab:** [https://zuhalsicimkaradavut.com/sql-null/](https://zuhalsicimkaradavut.com/sql-null/) · **10-rule table:** [SCORECARD.md](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/SCORECARD.md) · **Engine & optimizer audit:** [OPTIMIZER_AUDIT.md](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/OPTIMIZER_AUDIT.md)
- **Install Python package:** `pip install sql-rewrite-scorecard`
- **GitHub Marketplace Action (`rule01` to `rule16`):** `uses: zuhalsicim/sql-rewrite-scorecard@v1`
- **Zenodo Archive:** [https://doi.org/10.5281/zenodo.24952531](https://doi.org/10.5281/zenodo.24952531)
- **Docs & Community:** [Wiki](https://github.com/zuhalsicim/sql-rewrite-scorecard/wiki) · [Discussions](https://github.com/zuhalsicim/sql-rewrite-scorecard/discussions) · Optional: starring the repo helps reach 10 stars to unlock automatic CodeRabbit reviews on contributor PRs.

## Production Engine & Optimizer Bugs Caught

Differential testing (`engines/compare.py`) and the Lean 4 outer-join audit (`OPTIMIZER_AUDIT.md`) reproduced silent wrong-row bugs in three production SQL engines/optimizers (verified against PostgreSQL 19, DuckDB 2.0.1, and SQLite 3.54.1):

| Engine / Optimizer | Finding | Reference |
| :--- | :--- | :--- |
| **`sqlglot` `30.38.0` / `30.41.0`** | 8/8 silent outer-join flips on `NOT NULL` columns (`meta["nonnull"]` not cleared on outer-join nullable side) + 5/1,320 mismatches above `ROLLUP` | [tobymao/sqlglot#9542](https://github.com/tobymao/sqlglot/issues/9542), [tobymao/sqlglot#9562](https://github.com/tobymao/sqlglot/issues/9562) |
| **`Polars` `2.2.0`** | 33/2,940 wrong-row queries (`join_order` pushes filter onto a dropped column; `HAVING` subquery evaluated before `ROLLUP`/`CUBE` `NULL` total rows) | [pola-rs/polars#31920](https://github.com/pola-rs/polars/issues/31920), [pola-rs/polars#31835](https://github.com/pola-rs/polars/pull/31835), [engines/README.md](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/engines/README.md) |
| **`DataFusion` `56.0.0`** | 1/4,040 wrong-row queries (constant `NULL` in `HAVING` pushed below aggregate) | [apache/datafusion#27117](https://github.com/apache/datafusion/pull/27117) |

## Try It on Your Own Queries

```sh
pip install sql-rewrite-scorecard
pg_dump --schema-only mydb > schema.sql
sql-rewrite-gate --schema schema.sql --dialect postgres --sql-file queries/
```

```text
[BLOCK] [rule01] queries/inactive.sql:1 (customers.id NOT IN orders.customer_id): Blocked: orders.customer_id is
nullable; NOT IN to NOT EXISTS is unsound under SQL three-valued logic. [rule01_unsound_nullable]
```
To export blocked findings for GitHub Code Scanning, run `sql-rewrite-gate --schema schema.sql --sql-file queries/ --format sarif > results.sarif`. Use repository-relative paths for source links. Inline queries use `inline.sql`. Blocked queries still exit with status 1 unless you pass `--warn-only`. The default is `--format text`, and `--json` remains an alias for `--format json`.


For MySQL or MariaDB, export the schema without rows and select the MySQL reader:

```sh
mysqldump --no-data mydb > schema.sql
sql-rewrite-gate --schema schema.sql --dialect mysql --sql-file queries/
```

The MySQL reader inspects table definitions without executing the dump. If an ALTER TABLE statement cannot be interpreted safely, the affected table is omitted and checks using it block rather than assuming stale nullability.

Leave out `--dialect postgres` when the schema is written for SQLite. The PostgreSQL reader was compared with PostgreSQL 19 on the public schemas of eight projects, GitLab and Discourse among them. 22,536 columns were compared and all had the same `NOT NULL`.

Missing a rule or a database? [These tasks](https://github.com/zuhalsicim/sql-rewrite-scorecard/labels/good%20first%20issue) are small and need no Lean to start. [CONTRIBUTING.md](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/CONTRIBUTING.md) shows the first steps.

### With Django

[`examples/django_queries.py`](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/examples/django_queries.py) runs sample Django ORM queries, exports the SQLite schema without `sqlite_sequence`, and saves `connection.queries` to a folder:

```sh
pip install django
python examples/django_queries.py --out django_out
python schema_gate.py --schema django_out/schema.sql --sql-file django_out/queries.sql
```

All three queries are blocked: `exclude(id__in=Order.objects.values("customer"))` and `exclude(id__in=Order.objects.filter(customer__isnull=False).values("customer"))` are blocked by `rule01` because `customer_id` is nullable in the DDL (the gate does not read `IS NOT NULL` filters yet), and `aggregate(Count("coupon_code"))` is blocked by `rule02` because `coupon_code` is nullable.

### With SQLAlchemy

[`examples/sqlalchemy_queries.py`](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/examples/sqlalchemy_queries.py) passes safe and blocked queries (`NOT IN`, `COUNT(col)`, `LEFT OUTER JOIN` with a `WHERE` filter on the nullable right side) directly into `scan_sql_text`. It uses SQLAlchemy Core compilation when installed and falls back to the equivalent SQL strings with zero extra required packages:

```sh
python examples/sqlalchemy_queries.py
```

## What You Can Use It For

- **CI gates on hand-written and ORM-emitted SQL:** Block pull requests where `NOT IN (SELECT ...)`, `COUNT(col)`, or tautology predicates target nullable or outer-join null-extended columns, even when base DDL columns declare `NOT NULL`.
- **Text-to-SQL and LLM query verification:** Catch generated analytical or clinical SQL queries that silently drop every row on `NOT IN (..., NULL)` or collapse `LEFT JOIN` unmatched rows into inner joins via `WHERE` filters.
- **Query optimizer and transpiler regression testing:** Audit AST rewrite passes (such as `sqlglot.optimizer`, custom federated query planners, or migration rewriters) against constructive 3VL counterexamples and real SQLite3 and DuckDB execution.
- **Schema migration impact checks:** Re-scan existing `.sql` query directories when relaxing a column from `NOT NULL` to nullable so silent result shifts are caught before deployment.

## How It Compares to Existing Tools

| Capability | `sql-rewrite-scorecard` | `sqlglot.optimizer` alone | SQL syntax linters (SQLFluff) | Manual DBA review |
| :--- | :--- | :--- | :--- | :--- |
| Constructive Lean 4 proof for every gate | Yes (`0 sorry`, `0 Classical.choice`) | No | No | No |
| Tracks outer-join null extension on `NOT NULL` base columns | Yes (`LEFT`, `RIGHT`, `FULL`, CTEs) | Partial (missed outer-join `nonnull` clearing in [sqlglot#9542](https://github.com/tobymao/sqlglot/issues/9542)) | No | Error-prone on nested joins |
| Checks column collation mismatches on `NOT IN` and swapped `OR` | Yes (via SQLite `EXPLAIN` plan inspection) | No | No | Rarely checked |
| Runtime dependencies for CI gate | Zero (Python stdlib `sqlite3` only) | `sqlglot` package | Python linter stack | Human review latency |
| Fails closed on unverified derived expressions | Yes | Best-effort AST pass | Style and formatting focus | Varies by reviewer |

## Drop Into Your Codebase in 3 Lines

### Python API

```python
from pathlib import Path
from sql_rewrite_scorecard import load_schema_connection, scan_sql_text

with load_schema_connection(Path("db/schema.sql")) as conn:
    findings = scan_sql_text(conn, "SELECT s.id FROM s LEFT JOIN m ON s.id = m.id WHERE m.x NOT IN (SELECT y FROM r)")
```

Run `python examples/quickstart.py` for a self-contained walkthrough across five sound and unsound queries.

### GitHub Actions

```yaml
- name: Check SQL queries under three-valued logic
  uses: zuhalsicim/sql-rewrite-scorecard@v1
  with:
    schema-file: db/schema.sql
    dialect: postgres
    sql-file: queries/
```

### pre-commit

```yaml
- repo: https://github.com/zuhalsicim/sql-rewrite-scorecard
  rev: v1.4.1
  hooks:
    - id: sql-rewrite-gate
      files: ^queries/
      args: [--schema, db/schema.sql, --dialect, postgres, --sql-file]
```

`--sql-file` comes last because pre-commit adds the changed files after it.

### Companion `v1.2.0` Verification Suites

- [`vericore`](https://github.com/zuhalsicim/vericore): Zero-dependency Rust, C11/C++20, and Lean 4.36.0 verification kernel across 10 systems and formal-methods domains.
- [`invaria`](https://github.com/zuhalsicim/invaria): 22 deterministic Python and NumPy invariant gates for silent numerical, physical, statistical, and SQL/sandbox failures.
- [`physdeck`](https://github.com/zuhalsicim/physdeck): Interactive WebGPU and deterministic CPU visual failure-trace workbench.

## Empirical Engine and Optimizer Audit

Full tables and reproducible queries are in [OPTIMIZER_AUDIT.md](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/OPTIMIZER_AUDIT.md), backed by `sql-optimizer-audit` ([optimizer_audit.py](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/optimizer_audit.py)) and [results/optimizer_audit.json](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/results/optimizer_audit.json).

- **SQLite3 3.54.1 and DuckDB 2.0.1 match the Lean 4 Kleene 3VL theorems 10/10:** Every counterexample diverges as predicted, every gated theorem matches once its constraint holds, and Rule 6 exhibits the exact `WHERE` vs raw 3VL `SELECT` split.
- **`sqlglot 30.38.0` preserves semantics 10/10 on the standalone rules under nullable schemas:** Its passes guard `NOT IN (SELECT ...)`, `LEFT JOIN ... WHERE`, `IN`/`NOT IN` with `NULL`, `COALESCE` arithmetic, and self-equality.
- **Real outer-join `NOT NULL` bug found in `sqlglot 30.38.0` (8/8 boundary flips in both DuckDB and SQLite3):** When a schema declares base table columns as `NOT NULL` (`nullable=False`), `sqlglot/optimizer/annotate_types.py:555` marks those columns `meta["nonnull"] = True` without clearing that metadata on the `NULL`-producing side of `LEFT`, `RIGHT`, or `FULL OUTER JOIN`s. Downstream `simplify` passes (`remove_complements`, `absorb_and_eliminate`, `_simplify_comparison`, and `propagate_constants`) then drop `WHERE` filters or fold `NULL`-yielding expressions to `FALSE`, silently altering query output on unmatched outer-join rows across `duckdb`, `sqlite`, and `postgres` dialects. Reported upstream in [tobymao/sqlglot#9542](https://github.com/tobymao/sqlglot/issues/9542) and confirmed and fixed upstream.

### Which engines get it wrong today?

[engines/](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/engines/README.md) gives the same random questions about `NULL` to five engines and shrinks every disagreement to a few rows. DuckDB and SQLite never disagreed. Polars 2.2.0 returns wrong rows in two cases, one of them without any SQL.

## Scorecard Summary

Full 10-rule verdicts, counterexamples, and Lean theorem names are in [SCORECARD.md](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/SCORECARD.md).

- **2 rules are universally sound in full three-valued logic:** Rule 3 (`x <> c` to `NOT (x = c)`) and Rule 8 (`x BETWEEN a AND b` to `NOT (x < a OR x > b)`).
- **1 rule is sound only in positive `WHERE` position:** Rule 6 (`WHERE x IN (a, NULL)` to `WHERE x = a`), because `WHERE` drops both `FALSE` and `UNKNOWN`. Outside `WHERE` (for example under `NOT`), the three-valued results diverge, which causes Rule 7 to fail.
- **7 rules are unsound without a schema or join-coverage gate:** Rules 1, 2, 4, 5, 7, 9, and 10 each have a machine-checked counterexample and a corresponding conditional soundness theorem stating the exact constraint required for equivalence.

## Supported Schema Gate Rules and Action Reference

| Rule ID | SQL Pattern Checked | Blocked Condition | Lean Theorems |
| :--- | :--- | :--- | :--- |
| `rule01` | `x NOT IN (SELECT y FROM R)` and `NOT (x IN (SELECT y FROM R) AND x IS NOT NULL)` | Either column is nullable (`x` is allowed to be nullable in the guarded `NOT (x IN (...) AND x IS NOT NULL)` form), null-extended by an outer join, `NULL` in a total row of `ROLLUP`, `CUBE` or `GROUPING SETS`, or has a mismatched collation. | `rule01_unsound_nullable`, `rule01_unsound_outer_null`, `rule01_sound_not_null`, `rule01_sound_guarded` |
| `rule02` | `COUNT(col)` vs `COUNT(*)` | Column is nullable, null-extended by an outer join, `NULL`, or an unverified expression. | `rule02_unsound_nullable`, `rule02_sound_not_null` |
| `rule04` | `WHERE x = c OR x <> c` (or `!=`) | Either operand is nullable, null-extended by an outer join, `NULL`, or swapped with mismatched collations. | `rule04_unsound_nullable`, `rule04_sound_not_null` |
| `rule05` | `OUTER JOIN ... WHERE r.col <op> ...` | `WHERE` filters a null-producing outer-join column with `=`, `<>`, `!=`, `<`, `<=`, `>`, `>=`, `IN`, `LIKE`, or `BETWEEN` (excluding `IS NULL` and `IS NOT NULL`). | `rule05_unsound_outer_join` |
| `rule07` | `x NOT IN (a, b, ...)` | A literal `NULL` drops every row. A nullable list column, including one made nullable by an outer join, drops rows where its value is `NULL`. | `rule07_not_in_with_null_always_false`, `rule07_unsound_nullable` |
| `rule10` | `WHERE x = x` | Column `x` is nullable or null-extended by an outer join. | `rule10_unsound_nullable`, `rule10_sound_not_null` |
| `rule11` | `SELECT x FROM r EXCEPT SELECT y FROM s` and `INTERSECT` | A compared column is nullable, null-extended by an outer join, `NULL` in a total row, next to an aggregate without `GROUP BY`, or cannot be verified; the collations or types differ; or `INTERSECT` is mixed with another set operator, because engines disagree on the order. A nullable column is allowed if `WHERE` filters out its `NULL`s. | `rule11_except_unsound_nullable`, `rule11_except_sound_not_null`, `rule11_intersect_unsound_nullable`, `rule11_intersect_sound_not_null` |
| `rule14` | `SUM(a + b)` | A term is nullable, null-extended by an outer join, or cannot be verified. | Lean theorem not written yet |

### Action Inputs and Outputs

| Input | Required | Default | Description |
| :--- | :--- | :--- | :--- |
| `schema-file` | Yes | | Path to the SQL DDL file defining tables, columns, and `NOT NULL` constraints. |
| `dialect` | No | `"sqlite"` | How to read the schema file: `sqlite`, or `postgres` for the output of `pg_dump --schema-only`. |
| `sql-file` | No | `""` | Path to a `.sql` file or a directory of `.sql` files to scan. |
| `query` | No | `""` | Inline SQL query string to scan instead of `sql-file`. |
| `rules` | No | `"all"` | Comma-separated rule IDs (`rule01`, `rule02`, `rule04`, `rule05`, `rule07`, `rule10`, `rule11`, `rule12`, `rule14`) or `"all"`. |
| `fail-on-blocked` | No | `"true"` | Exit non-zero when any SQL rewrite check is blocked. Set to `"false"` for warning mode. |

Outputs: `status` (`passed` or `blocked`), `passed` (`"true"` or `"false"`), `checked_count`, `blocked_count`, and `summary`.

## Can a Language Model Do This?

[study/](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/study/README.md) asks 16 models whether two queries always return the same rows, and runs every example they claim. The strongest models made no mistake. GPT-5.4 nano called 16 of 57 unsafe rewrites safe. One model proved an entry of the answer key wrong.

## Architecture, Scope, and Limits

See [ARCHITECTURE.md](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/ARCHITECTURE.md) for the subsystem diagram and extension guide.

- **What is formalized:** [SqlScorecard/ThreeValued.lean](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/SqlScorecard/ThreeValued.lean), [SqlScorecard/Rules.lean](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/SqlScorecard/Rules.lean), and [SqlScorecard/AxiomsCheck.lean](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/SqlScorecard/AxiomsCheck.lean) model Kleene strong three-valued logic, nullable integer relations, `IN`/`NOT IN`/`NOT EXISTS`, `COUNT`, `COALESCE`, and `LEFT OUTER JOIN` in pure constructive Lean 4.36.0.
- **Schema gate boundaries:** `sql_rewrite_scorecard` loads SQLite DDL into an authorizer-sandboxed `:memory:` catalog. With `--dialect postgres` it reads the tables of a PostgreSQL schema instead and executes none of its statements. It does not know the search path, so a table name that exists in two schemas is blocked. When a query projects through an opaque derived table, CTE expression, or arithmetic expression whose non-nullability cannot be proved from base `NOT NULL` constraints, the gate fails closed and blocks the rewrite.

## Running the Gate on a dbt Project

These commands worked on Windows with dbt-core 1.12.8 and dbt-duckdb 1.12.0, using the `jaffle_shop_duckdb` example project.

```sh
dbt deps
dbt build --profiles-dir .
dbt compile --profiles-dir .
```

The gate needs a schema file with the `CREATE TABLE` statements for the tables behind `ref()`. Export it from the database that `dbt build` created, using this script saved as `export_schema.py`:

```python
import duckdb, sys
from collections import defaultdict

con = duckdb.connect(sys.argv[1], read_only=True)
cols = con.sql("""
    select table_name, column_name, data_type, is_nullable
    from information_schema.columns
    where table_schema = 'main'
    order by table_name, ordinal_position
""").fetchall()

tables = defaultdict(list)
for table, column, dtype, nullable in cols:
    defn = f'"{column}" {dtype}'
    if nullable == 'NO':
        defn += ' NOT NULL'
    tables[table].append(defn)

with open("schema.sql", "w") as f:
    for table, defs in tables.items():
        f.write(f'CREATE TABLE "{table}" ({", ".join(defs)});\n')

print("wrote", len(tables), "tables")
```

Run it on the built database, then scan the compiled models:

```sh
python export_schema.py jaffle_shop.duckdb
sql-rewrite-gate --schema schema.sql --sql-file target/compiled/
```

The script treats views and tables alike, so the staging models are included. A hand-written schema can give different results from the real one, so export it from the database when you can.

## Build and Verify Locally

```sh
lake build
lake env lean SqlScorecard/AxiomsCheck.lean
python3 -m unittest discover -s tests -v
python3 examples/quickstart.py
python3 scripts/check_spdx.py
```

## Contributors

Thanks to everyone who has added SQL rules, tests, proofs, and examples to this project.

[![Contributors](https://contrib.rocks/image?repo=zuhalsicim/sql-rewrite-scorecard)](https://github.com/zuhalsicim/sql-rewrite-scorecard/graphs/contributors)

If this caught a bug in your queries or you want to help unlock automatic CodeRabbit PR reviews (requires 10 stars), starring the repository helps.

## Related Verification and Scientific Tools

| Repository | What it checks or simulates | Live / Docs |
| :--- | :--- | :--- |
| [invaria](https://github.com/zuhalsicim/invaria) | Python verification library catching silent float32/bf16/TF32, conservation, adjoint, and statistical-power failures (`SARIF 2.1.0`, `SimulationDAG`) | [Blackwell sm_120 Atlas](https://zuhalsicimkaradavut.com/blackwell-atlas/) |
| [vericore](https://github.com/zuhalsicim/vericore) | Zero-dependency verification kernel pairing 861 constructive Lean 4 theorems with 13 safe Rust crates and a C11/C++20 header | [Interactive Lab](https://zuhalsicimkaradavut.com/vericore/) |
| [tenant-guard](https://github.com/zuhalsicim/tenant-guard) | PostgreSQL 16 Row-Level Security (`FORCE ROW LEVEL SECURITY`) + Keycloak JWKS multi-tenant isolation harness (0/252 leaks) | [Repo](https://github.com/zuhalsicim/tenant-guard) |
| [when-tests-pass](https://github.com/zuhalsicim/when-tests-pass) | Interactive Rust-to-WASM invariant mysteries and `pytest --invariants` checks for bugs that survive green CI | [Browser Bench](https://zuhalsicimkaradavut.com/when-tests-pass/) |
| [tunnel-taught](https://github.com/zuhalsicim/tunnel-taught) | 2D/3D lattice-Boltzmann wind tunnel on NVIDIA Warp and browser WebGPU (`arXiv:2612.35076`) | [Play in Browser](https://zuhalsicimkaradavut.com/tunnel-taught/) |
| [prob-consistency-guard](https://github.com/zuhalsicim/prob-consistency-guard) | Exact 128-bit rational probability interval propagator in zero-unsafe Rust with 71 constructive Lean 4 proofs | [Repo](https://github.com/zuhalsicim/prob-consistency-guard) |

## Citation and License

Citation metadata is in [CITATION.cff](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/CITATION.cff) (DOI: [10.5281/zenodo.24952531](https://doi.org/10.5281/zenodo.24952531)).
Author: Zuhal Karadavut ([zuhalsicimkaradavut.com](https://zuhalsicimkaradavut.com), ORCID [0009-0008-0228-3282](https://orcid.org/0009-0008-0228-3282)).
Licensed under the [Apache License, Version 2.0](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/LICENSE); see [NOTICE](https://github.com/zuhalsicim/sql-rewrite-scorecard/blob/main/NOTICE).

## Multi-Architecture Bare-Metal Verification

Verified on 2026-12-29 across five bare-metal GCC Compile Farm architectures (including big-endian IBM s390x and RISC-V RVV 1.0) using pure Python stdlib (`PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py"`):

| Host | Architecture | Endianness | OS / Python | Result |
| :--- | :--- | :--- | :--- | :--- |
| `cfarm191` | `s390x` (IBM Z) | Big-endian | Debian 13.8 / Python 3.13.5 | 207 tests OK (4 skipped, 4.4s) |
| `cfarm95` | `riscv64` (Spacemit X60, RVV 1.0) | Little-endian | Debian 13.8 / Python 3.13.5 | 207 tests OK (4 skipped, 22.0s) |
| `cfarm29` | `ppc64le` (POWER9) | Little-endian | Debian 13.8 / Python 3.13.5 | 207 tests OK (4 skipped, 5.4s) |
| `cfarm103` | `aarch64` (Apple M1) | Little-endian | Asahi Debian / Python 3.14.10 | 207 tests OK (4 skipped, 4.3s) |
| `cfarm107` | `aarch64` (NVIDIA GB10 Spark) | Little-endian | Ubuntu 24.04 / Python 3.12.3 | 207 tests OK (4 skipped, 3.9s) |
