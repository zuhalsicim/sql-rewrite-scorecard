# Security Policy

## Scope and Threat Model

`sql-rewrite-scorecard` loads user-supplied SQL DDL files into an isolated in-memory SQLite connection (`:memory:`) guarded by a `sqlite3` authorizer (`src/sql_rewrite_scorecard/nullability.py`) that denies `SQLITE_ATTACH`, `SQLITE_DETACH`, and `SQLITE_PRAGMA` statements so schema loading cannot touch external files or mutate engine pragmas. A PostgreSQL schema is only read as text, and none of its statements is executed (`src/sql_rewrite_scorecard/postgres_ddl.py`). Candidate SQL queries are tokenized and inspected statically without executing arbitrary DML against user databases.

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `1.4.x` | Yes |
| `< 1.4.0` | No |

## Reporting a Vulnerability

Please report security issues privately rather than opening a public GitHub issue:

- Use [GitHub Private Vulnerability Reporting](https://github.com/zuhalsicim/sql-rewrite-scorecard/security/advisories/new) on this repository, or
- Email `sicimzuhal@gmail.com` with a minimal SQL schema and query reproduction.

Reports are reviewed promptly, and a regression test is added alongside the fix before disclosure.
