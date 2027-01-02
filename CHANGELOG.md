# Changelog

All notable changes to `sql-rewrite-scorecard` are documented in this file.

## [Unreleased]

### Added
- Rule 9 also checks `IFNULL(x, 0) + y`, `y + COALESCE(x, 0)` and `y + IFNULL(x, 0)`, including quoted function names (#155).

### Fixed
- Rule 9 no longer reports a call that belongs to the operator before it, as in `2 * COALESCE(x, 0) + y`.
- Rule 16 now flags simple `CASE <expr> WHEN NULL THEN ...` comparisons, which compare the operand with `=` and never match a row (#136).

## [1.9.0] - 2026-12-29

### Added
- `action.yml`: documented `rule16` in `inputs.rules` and added optional `sarif-file` input and `sarif_file` output for GitHub Code Scanning (`upload-sarif`).
- Rule 1 recognizes `COALESCE` subquery projections with a non-NULL constant fallback (#37, #118).
- Codecov coverage reporting in CI (`931caff`).

### Fixed
- Stop `JOIN ... ON` clause extraction cleanly at the next `JOIN` boundary (#122).
- Pass enclosing scope into subquery rules and keep outer `COUNT` blocked when nullable (#123).
- Recognize quoted `SUM` calls in Rule 14 addition checks (#124).

## [1.8.0] - 2026-12-28

### Added
- SARIF 2.1.0 output (`--format sarif`), `JOIN ... ON` predicate checks, quoted aggregate recognition, Rule 15 (`IS [NOT] DISTINCT FROM`) and Rule 16 (`= NULL` / `<> NULL`, skipping `UPDATE ... SET`), and Lean 4 `COUNT(*) = 0` proofs.

## [1.7.0] - 2026-12-27

### Added
- Rule 14 schema gate check for `SUM(a) + SUM(b)` vs `SUM(a + b)` on nullable and outer-joined columns across `SELECT`, `HAVING`, and `CASE` branches, contributed by Tamanna1012 (#24, #107).
- Rule 10 self-comparison detection extended to `CASE WHEN ... THEN` and `HAVING` predicates (including `!=` / `<>`), contributed by Anshieee (#90, #102).

### Fixed
- Resolve `GROUP BY` expression shadowing false negatives when an outer alias shadows a base table column, contributed by Anshieee (#100).

## [1.6.0] - 2026-12-27

### Added
- Rule 9 schema gate check for `COALESCE(x, 0) + y` vs `COALESCE(x + y, 0)` with outer-join and fail-closed coverage, contributed by Srujansa (#86).
- Rule 13 schema gate check for `MIN(x)` vs `ORDER BY x ASC LIMIT 1` when `x` can be `NULL` (allowing `NOT NULL`, `WHERE x IS NOT NULL`, and `NULLS LAST`), contributed by UtkarshSrivastav09 (#105).
- Rule 1 allows `NOT IN (SELECT COUNT(*) FROM r)` when the outer column is `NOT NULL` or guarded, contributed by Jakmaroli (#98).
- Rule 2 treats `COUNT(COALESCE(..., <non-null literal>))` (Anshieee, #95) and `COUNT(IFNULL(col, <non-null literal>))` (A2wkiller, #103) as non-null counts.
- SQLAlchemy query-export example (`examples/sqlalchemy_export.py`), SQLite oracle test for `IS DISTINCT FROM` vs `<>` / `=` (#99), and PostgreSQL `GENERATED ALWAYS AS STORED` `NOT NULL` test coverage (#97), contributed by Anshieee (#97, #99, #101).
- Reproducible cross-engine 3VL NULL, IEEE-754, and 100k-row benchmark suite across SQLite, DuckDB, Polars, DataFusion, and SQLGlot.

## [1.5.0] - 2026-12-27

### Added
- `--dialect mysql` reads MySQL and MariaDB `mysqldump --no-data` schemas with conservative nullability and collation tracking, contributed by Nandaninaulaa (#72).
- Rule 12 checks `AVG(x)` vs `SUM(x) / COUNT(*)` on nullable columns, contributed by vaibhav-0x (#73).
- Rule 1 checks `x <> ALL (...)` and `x != ALL (...)` subqueries, contributed by brevitywithorion (#78), and allows constant non-NULL subqueries such as `SELECT 1 FROM r`, contributed by Jakmaroli (#83).
- Rule 4 detects negated equality tautologies (`y = 5 OR NOT y = 5`), contributed by Naman20101 (#71), and `IN` / `NOT IN` tautology pairs, contributed by snehassneha4578-collab (#84).
- SQLite and PostgreSQL `CHECK (col IS NOT NULL)` constraints are read from schemas, contributed by merna112 (#59, #67).
- Single-table `SELECT * FROM t` CTE passthrough (while staying blocked on column-list renames such as `WITH c(id, a) AS (...)`), contributed by aaqilmohamedkt (#50).
- New SQLite oracle tests and Lean 4 counterexamples for `EXCEPT`/`INTERSECT` (#23, #69), `SUM(a + b)` (#79), correlated `COUNT(*) = 0` (#80), and `COUNT(DISTINCT x)` (#85, contributed by Srujansa), plus Django (#61) and dbt (#49) examples.

### Fixed
- Rule 1 checks `NOT (x IN (...) AND x IS NOT NULL)`, which Django writes for `exclude(x__in=...)` on a nullable column. It blocks when the subquery column can be `NULL`, and allows when that column is `NOT NULL`, even if `x` can be `NULL`. Any other condition after `AND` is still left unchecked. The findings name the Lean theorems `rule01_sound_guarded` and `rule01_unsound_guarded_nullable` (#54, contributed by Siddardha-CH (#56)).
- Rule 1 and Rule 2 accept a column that the top-level `WHERE` filters with `col IS NOT NULL` (alone or joined with `AND`): `x NOT IN (SELECT y FROM r WHERE y IS NOT NULL)` and `COUNT(y) ... WHERE y IS NOT NULL` are allowed. A top-level `OR` still blocks (#36, contributed by saftman (#60)).
- Rule 10 preserves the original comparison operator in reports, contributed by gavloz-dev (#82).

## [1.4.1] - 2026-12-25

### Added
- `pip install sql-rewrite-scorecard` installs the gate from PyPI.
- A page that runs the gate in the browser, <https://zuhalsicimkaradavut.com/sql-rewrite-scorecard/>. The schema and the queries stay in the tab.
- Each release carries the built package, so it can be installed without Git.
- Rule 4 also reads `x > 5 OR x <= 5` and `x < 5 OR x >= 5`, contributed by SanishDalvi (#46).
- Rule 7 also warns about a nullable column in a `NOT IN` list, contributed by jeremyjpj0916 (#51).
- Rule 10 also reads `y >= y` and `y <= y`, contributed by aaqilmohamedkt (#44).

### Fixed
- The gate allowed a rewrite on `orders.id` when `orders` was a CTE or derived table with the name of a real table whose `id` is `NOT NULL`. It read the real table's `NOT NULL`, although the column could hold `NULL`. The gate now blocks these.
- In `FROM t AS o(id, a)` the names in brackets rename the columns by position. The gate ignored them and read `NOT NULL` from the wrong column. It also stopped reading `FROM` there, at a table function and at some other PostgreSQL syntax, so it missed an outer join that came later.
- A correlated column such as `o.id` was looked up in the subquery when its table stood in the query around it.
- A condition inside hundreds of parentheses took many seconds.
- The tests printed more than a thousand warnings on Python 3.13 and newer.

## [1.4.0] - 2026-12-25

### Added
- `--dialect postgres` and the action input `dialect` read a PostgreSQL schema such as the output of `pg_dump --schema-only`. 22,536 columns from the public schemas of eight projects were compared with PostgreSQL 19 and all had the same `NOT NULL`. Tables that need an extension were not compared.
- A pre-commit hook, `sql-rewrite-gate`.
- `--sql-file` takes several files and directories.
- Rule 1 also checks `NOT x IN (SELECT ...)` and `NOT (x IN (SELECT ...))`, contributed by gavloz-dev (#34).

### Changed
- The error for a schema that SQLite cannot read names the PostgreSQL option.

### Fixed
- Names with letters outside ASCII, such as `größe`, were split into pieces.
- Large SQL files were slow to read, because the line number of every statement was counted from the first line.

## [1.3.1] - 2026-12-22

### Fixed
- Rule 1 allowed `x NOT IN (SELECT a FROM t GROUP BY ROLLUP (a))` when `a` is `NOT NULL`. The total row still has `NULL` in `a`, so `NOT IN` drops every row and `NOT EXISTS` does not. The gate now blocks `ROLLUP`, `CUBE` and `GROUPING SETS` in the subquery, in a CTE or derived table it reads from, and around a `NOT IN` in `HAVING`. A `NOT IN` in `WHERE` runs before the total row exists and stays allowed.
- With two or more `NOT IN` in one statement, Rule 1 missed that a column of the surrounding query can be `NULL` after an outer join.
- A `NOT IN` was skipped without a finding when the branches of a `UNION`, `INTERSECT` or `EXCEPT` in its subquery stood in parentheses.

## [1.3.0] - 2026-12-22

### Added
- `engines/`: random queries about `NULL` run on DuckDB, SQLite, sqlglot, DataFusion and Polars. It found two cases where Polars 2.2.0 returns wrong rows.
- `study/`: 38 pairs of queries put to 16 language models. Every claimed counterexample is executed, and the raw replies are kept.

### Changed
- `SCORECARD.md`: rule 9 is sound for `NOT NULL` integers. SQLite also stores `Infinity` in an `INT` column, where the two sides can differ. GPT-6.2 Sol found this in the study.
- The README and the overview picture use `@v1` of the GitHub Action. `@v0` stays at 0.2.0.
- The DOI in the README and in `CITATION.cff` now leads to the newest archived version instead of 0.1.0.

### Fixed
- `assets/overview.svg` was not valid XML, so the overview picture in the README did not show.

## [1.2.0] - 2026-12-21

Not published as a release of its own. Its changes are part of 1.3.0.

### Added
- Modular `src/sql_rewrite_scorecard/` Python package (`models`, `tokens`, `ast_visitors`, `nullability`, `rule_tautology`, `rewrite_rules`, `gate`, `cli`, and `optimizer_audit`) with PEP 561 `py.typed` metadata and `sql-rewrite-gate` / `sql-optimizer-audit` console scripts.
- Runnable `examples/quickstart.py` executed in CI alongside `scripts/check_spdx.py`, `zizmor`, and `typos` checks.
- Architecture guide (`ARCHITECTURE.md`), contributor workflow (`CONTRIBUTING.md`), security policy (`SECURITY.md`), and Apache-2.0 SPDX headers across all Python and Lean 4 sources.
- Mirrored unit test suite (`tests/test_ast_and_nullability.py`, `tests/test_rule01_not_in.py`, `tests/test_rewrite_rules.py`, `tests/test_gate_and_cli.py`, and `tests/test_sqlite_oracle.py`).

### Changed
- Converted root `schema_gate.py` and `optimizer_audit.py` into thin backwards-compatible shims so `action.yml`, direct script invocations, and existing imports continue working without external dependencies.

## [0.2.0] - 2026-12-08

### Added
- Constructive Lean 4.36.0 proofs and counterexamples for all 10 SQL three-valued logic rewrite rules (`0 sorryAx`, `0 Classical.choice`).
- Multi-rule SQL schema gate (`rule01`, `rule02`, `rule04`, `rule05`, `rule07`, `rule10`) and composite GitHub Action (`SQL 3VL Rewrite Guard`).
- Empirical execution audit across SQLite3, DuckDB, and `sqlglot.optimizer`, isolating the outer-join `NOT NULL` annotation bug reported upstream in `tobymao/sqlglot#9542`.
