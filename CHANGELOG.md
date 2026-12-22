# Changelog

All notable changes to `sql-rewrite-scorecard` are documented in this file.

## [Unreleased]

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
