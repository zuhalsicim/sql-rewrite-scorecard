# Contributing

You do not need to know Lean to help. A wrong answer with a small example, a test, or support for another database is as useful as a proof.

## Start in five minutes

You need Python 3.11 or newer and nothing else:

```sh
git clone https://github.com/<you>/sql-rewrite-scorecard.git
cd sql-rewrite-scorecard
python -m unittest discover -s tests
python examples/quickstart.py
```

On some systems the command is `python3`.

## Pick something

| If you know | You can |
| :--- | :--- |
| SQL | Report a query the gate judges wrong, or propose a rule with two queries and the rows that differ |
| Python and SQL | Add the test for a rule, or teach the gate a query shape it misses |
| Another database | Run the examples there, or read its schema files ([`postgres_ddl.py`](src/sql_rewrite_scorecard/postgres_ddl.py) does it for PostgreSQL) |
| Lean 4 | Prove the counterexample and the condition of a rule |

[Good first issues](https://github.com/zuhalsicim/sql-rewrite-scorecard/labels/good%20first%20issue) are split into steps, and each step can be its own pull request. Say in the issue which step you take, so that two people do not do the same one. Questions are welcome there too.

## A new rule, step by step

1. **Test.** Add both queries to [`tests/test_sqlite_oracle.py`](tests/test_sqlite_oracle.py): one table with `NULL` where the rows differ, one where the rewrite is safe. This step is complete on its own.
2. **Proof.** Add the counterexample and the condition to [`SqlScorecard/Rules.lean`](SqlScorecard/Rules.lean).
3. **Check.** Let the gate find the pattern.

[ARCHITECTURE.md](ARCHITECTURE.md) names the files for steps 2 and 3.

## Before you open the pull request

```sh
pip install -e ".[dev]"
python -m unittest discover -s tests
python scripts/check_spdx.py
python scripts/check_repo_rules.py
ruff check .
vulture
```

For Lean changes, install [elan](https://github.com/leanprover/elan) and run:

```sh
lake build
lake env lean SqlScorecard/AxiomsCheck.lean
```

CI runs all of this again. If something fails and you do not see why, open the pull request anyway and ask.

AI tools are welcome. Say so in the pull request, and only send code that you have run and can explain.

## What a change has to keep

- When the gate cannot prove that a value is never `NULL`, it blocks. A false alarm is annoying, a wrong "allowed" breaks what the tool promises.
- Proofs have no `sorry` and no `Classical.choice`.
- The package itself uses only the Python standard library.
- Every `.py`, `.lean` and `.sql` file starts with the two-line Apache-2.0 header. Python files stay under 450 lines.
- Line endings are LF.

CodeRabbit skips automatic PR reviews while the repository is under 10 stars. Starring the repository helps unlock automatic reviews for upcoming pull requests.

Everyone here follows the [Code of Conduct](CODE_OF_CONDUCT.md).
