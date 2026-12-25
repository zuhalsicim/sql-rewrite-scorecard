# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Give several SQL engines the same small random questions about NULL and show where they disagree.

DuckDB is the reference, and DuckDB itself is checked against SQLite. The conditions are not fully
random: many put a comparison next to its own opposite, because that is where a rewrite that forgets
NULL goes wrong. A disagreement is shrunk to the fewest rows that still show it.

    python engines/compare.py polars --seconds 30
    python engines/compare.py --replay
"""

from __future__ import annotations

import argparse
import random
import sqlite3
import sys
import time
import weakref
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

COLUMNS = {"r": ("a", "b", "c"), "s": ("x", "y", "z")}
OPPOSITE = {"=": "<>", "<>": "=", "<": ">=", ">=": "<", ">": "<=", "<=": ">"}

Tables = dict[str, list[tuple[int | None, ...]]]
Run = Callable[[str], list[tuple[Any, ...]]]
Engine = Callable[[Tables, bool], Run]  # the flag says whether the columns are declared nullable


@dataclass(frozen=True)
class Finding:
    """A disagreement reduced by hand. PostgreSQL 19 gives `right` for every one of them."""

    engine: str
    version: str
    query: str
    tables: Tables
    right: list[tuple[Any, ...]]


FINDINGS = (
    Finding(
        "polars",
        "2.2.0",
        "SELECT q.a, t.b FROM (SELECT r.a FROM r LEFT JOIN s ON r.a = s.z) AS q LEFT JOIN r AS t ON q.a = t.b "
        "WHERE t.b = (SELECT min(u.y) FROM s AS u WHERE u.x = q.a)",
        {"r": [(0, 1, 2), (1, None, 2)], "s": [(1, 1, 2)]},
        [(1, 1)],
    ),
    Finding(
        "polars",
        "2.2.0",
        "SELECT a, count(*) AS n FROM r GROUP BY ROLLUP (a) HAVING EXISTS (SELECT 1 FROM s WHERE s.x = r.a)",
        {"r": [(1, None, None), (2, None, None)], "s": [(1, None, None)]},
        [(1, 1)],
    ),
    Finding(
        "sqlglot",
        "30.41.0",
        "SELECT a, count(*) AS n FROM r GROUP BY ROLLUP (a) HAVING (a = 1 AND a <> 1) IS NULL",
        {"r": [(1, 1, 1), (2, 1, 1)], "s": []},
        [(None, 2)],
    ),
    Finding(
        "datafusion",
        "56.0.0",
        "SELECT count(*) AS n FROM r HAVING (SELECT count(*) FROM s) = 1 AND NULL",
        {"r": [(1, 1, 1)], "s": [(1, 1, 1)]},
        [],
    ),
)


def random_tables(rng: random.Random, nullable: bool) -> Tables:
    values = [None, None, 0, 1, 1, 2] if nullable else [0, 1, 1, 2]
    return {
        table: [tuple(rng.choice(values) for _ in cols) for _ in range(rng.randint(0, 4))]
        for table, cols in COLUMNS.items()
    }


def condition(rng: random.Random, cols: list[str], depth: int = 0) -> str:
    col, other, number = rng.choice(cols), rng.choice(cols), rng.randint(0, 2)
    op = rng.choice(list(OPPOSITE))
    right = rng.choice([other, str(number)])
    this, opposite = f"{col} {op} {right}", f"{col} {OPPOSITE[op]} {right}"
    where = rng.choice(["", f" WHERE u.x = {other}", " WHERE u.y IS NOT NULL"])
    shapes = [
        this,
        f"{this} OR {opposite}",
        f"NOT ({this} AND {opposite})",
        f"({this} AND {opposite}) IS NULL",
        f"{col} = {col}",
        f"{col} IS NULL",
        f"{col} NOT IN ({number}, NULL)",
        f"coalesce({col}, {number}) = {number}",
        f"{col} IN (SELECT u.x FROM s AS u{where})",
        f"{col} NOT IN (SELECT u.x FROM s AS u{where})",
        f"EXISTS (SELECT 1 FROM s AS u WHERE u.x = {col})",
        f"NOT EXISTS (SELECT 1 FROM s AS u WHERE u.x = {col})",
        f"(SELECT count(u.y) FROM s AS u WHERE u.x = {col}) = {number}",
        f"{other} = (SELECT min(u.y) FROM s AS u WHERE u.x = {col})",
    ]
    if depth < 2:
        first, second = condition(rng, cols, depth + 1), condition(rng, cols, depth + 1)
        shapes += [f"{this} OR ({opposite} AND {first})", f"{first} AND {second}", f"{first} OR {second}"]
        shapes += [f"NOT {first}"]
    return f"({rng.choice(shapes)})"


def random_source(rng: random.Random) -> tuple[str, list[str]]:
    """One table, a join, or a join on top of a subquery that hides columns of its own."""
    joins, r, s = ["JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL JOIN"], ["r.a", "r.b", "r.c"], ["s.x", "s.y", "s.z"]
    kind = rng.choice(["table", "join", "nested"])
    if kind == "table":
        return "r", r
    if kind == "join":
        return f"r {rng.choice(joins)} s ON {rng.choice(r)} = {rng.choice(s)}", r + s
    inner = f"SELECT r.a FROM r {rng.choice(joins)} s ON {rng.choice(r)} = {rng.choice(s)}"
    return f"({inner}) AS q {rng.choice(joins)} r AS t ON q.a = {rng.choice(['t.b', 't.c'])}", ["q.a", "t.b", "t.c"]


def random_query(rng: random.Random) -> str:
    source, cols = random_source(rng)
    where = f" WHERE {condition(rng, cols)}" if rng.random() < 0.7 else ""
    k1, k2, value = rng.sample(cols, 3)
    aggregate = rng.choice(["count(*)", "count({})", "sum({})", "min({})", "count(DISTINCT {})"]).format(value)
    shape = rng.choice(["rows", "distinct", "group", "sets", "window"])
    if shape == "rows":
        case = f"CASE WHEN {condition(rng, cols)} THEN 1 ELSE 0 END"
        return f"SELECT {k1} AS k1, {k2} AS k2, {case} AS v FROM {source}{where}"
    if shape == "distinct":
        return f"SELECT DISTINCT {k1} AS k1, {k2} AS k2 FROM {source}{where}"
    if shape == "window":
        order = f"{k2} {rng.choice(['ASC', 'DESC'])} NULLS {rng.choice(['FIRST', 'LAST'])}"
        window = f"{rng.choice(['count(*)', f'sum({value})', 'rank()'])} OVER (PARTITION BY {k1} ORDER BY {order})"
        return f"SELECT {k1} AS k1, {k2} AS k2, {window} AS v FROM {source}{where}"
    keys = f"{k1}, {k2}"
    if shape == "sets":
        keys = rng.choice([f"ROLLUP ({keys})", f"CUBE ({keys})", f"GROUPING SETS (({k1}), ({keys}), ())"])
    having = f" HAVING {condition(rng, [k1, k2])}" if rng.random() < 0.7 else ""
    return f"SELECT {k1} AS k1, {k2} AS k2, {aggregate} AS v FROM {source}{where} GROUP BY {keys}{having}"


def sqlite(tables: Tables, _nullable: bool) -> Run:
    con = sqlite3.connect(":memory:")
    for table, cols in COLUMNS.items():
        con.execute(f"CREATE TABLE {table} ({', '.join(f'{c} INTEGER' for c in cols)})")
        con.executemany(f"INSERT INTO {table} VALUES (?, ?, ?)", tables[table])

    def run(query: str) -> list[tuple[Any, ...]]:
        return con.execute(query).fetchall()

    weakref.finalize(run, con.close)  # Python 3.13 and newer warn about every connection left open
    return run


def duckdb(tables: Tables, _nullable: bool) -> Run:
    import duckdb as module

    con = module.connect()
    for table, cols in COLUMNS.items():
        con.execute(f"CREATE TABLE {table} ({', '.join(f'{c} INTEGER' for c in cols)})")
        if tables[table]:
            con.executemany(f"INSERT INTO {table} VALUES (?, ?, ?)", tables[table])
    return lambda query: con.execute(query).fetchall()


def sqlglot(tables: Tables, nullable: bool) -> Run:
    """The optimizer only rewrites SQL, so DuckDB runs what it wrote."""
    from sqlglot import exp
    from sqlglot.optimizer import optimize

    column = exp.DataType.build("INT", nullable=nullable)
    schema = {table: dict.fromkeys(cols, column) for table, cols in COLUMNS.items()}
    run = duckdb(tables, nullable)
    return lambda query: run(optimize(query, schema=schema, dialect="duckdb").sql("duckdb"))


def _columns(tables: Tables, table: str) -> dict[str, list[int | None]]:
    return {c: [row[i] for row in tables[table]] for i, c in enumerate(COLUMNS[table])}


def datafusion(tables: Tables, _nullable: bool) -> Run:
    import pyarrow as pa
    from datafusion import SessionContext

    ctx = SessionContext()
    for table in COLUMNS:
        arrays = {c: pa.array(values, pa.int64()) for c, values in _columns(tables, table).items()}
        ctx.register_record_batches(table, [[pa.record_batch(arrays)]])
    return lambda query: [tuple(row.values()) for batch in ctx.sql(query).collect() for row in batch.to_pylist()]


def polars(tables: Tables, _nullable: bool) -> Run:
    import polars as pl

    frames = {t: pl.DataFrame(_columns(tables, t), schema=dict.fromkeys(COLUMNS[t], pl.Int64)) for t in COLUMNS}
    return lambda query: pl.SQLContext(frames, eager=True).execute(query).rows()


ENGINES = {"duckdb": duckdb, "sqlglot": sqlglot, "datafusion": datafusion, "polars": polars}


def result(run: Run, query: str) -> list[tuple[Any, ...]] | str:
    """The rows in a fixed order, or the first line of the error."""
    try:
        rows = run(query)
    except Exception as error:  # noqa: BLE001 - every engine has its own error types
        return f"{type(error).__name__}: {error}".splitlines()[0]
    return sorted((tuple(None if v is None else int(v) for v in row) for row in rows), key=repr)


def shrink(tables: Tables, differs: Callable[[Tables], bool]) -> Tables:
    """Drop one row at a time for as long as the engines still disagree."""
    for table in COLUMNS:
        for i in range(len(tables[table])):
            fewer = {**tables, table: tables[table][:i] + tables[table][i + 1 :]}
            if differs(fewer):
                return shrink(fewer, differs)
    return tables


def compare(
    engine: Engine, reference: Engine, seed: int, seconds: float, nullable: bool
) -> tuple[Counter[str], dict[str, Tables]]:
    """Count the outcomes, and keep the shrunk tables for every query with different rows."""
    rng, counts, different = random.Random(seed), Counter[str](), {}
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        tables = random_tables(rng, nullable)
        expected_run, actual_run = reference(tables, nullable), engine(tables, nullable)
        for query in (random_query(rng) for _ in range(20)):
            expected = result(expected_run, query)
            if isinstance(expected, str):
                counts["reference cannot run it"] += 1
                continue
            actual = result(actual_run, query)
            if isinstance(actual, str):
                counts["engine error"] += 1
            elif actual == expected:
                counts["same rows"] += 1
            else:
                counts["different rows"] += 1

                def differs(smaller: Tables, query: str = query) -> bool:
                    return result(engine(smaller, nullable), query) != result(reference(smaller, nullable), query)

                different[query] = shrink(tables, differs)
    return counts, different


def replay() -> int:
    """Run every finding on the installed versions and return how many are still wrong."""
    wrong = 0
    for finding in FINDINGS:
        got = result(ENGINES[finding.engine](finding.tables, False), finding.query)
        wrong += got != finding.right
        state = "fixed" if got == finding.right else f"still wrong, got {got} instead of {finding.right}"
        print(f"{finding.engine} (found in {finding.version}): {state}\n    {finding.query}")
    return wrong


def main() -> int:
    """Return 1 when the engine gave different rows, so that a CI step fails."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("engine", nargs="?", choices=ENGINES)
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--not-null", action="store_true", help="declare and fill every column without NULL")
    parser.add_argument("--replay", action="store_true", help="run the confirmed findings on the installed versions")
    args = parser.parse_args()
    if args.replay:
        print(f"{replay()} of {len(FINDINGS)} still wrong")
        return 0
    if not args.engine:
        parser.error("name an engine, or use --replay")
    reference = sqlite if args.engine == "duckdb" else duckdb
    counts, different = compare(ENGINES[args.engine], reference, args.seed, args.seconds, not args.not_null)
    print(args.engine, dict(counts))
    for query, tables in sorted(different.items(), key=lambda item: len(item[0]))[:5]:
        expected, actual = (result(e(tables, not args.not_null), query) for e in (reference, ENGINES[args.engine]))
        print(f"\n{query}\n    {tables}\n    {reference.__name__}: {expected}\n    {args.engine}: {actual}")
    return int(bool(different))


if __name__ == "__main__":
    sys.exit(main())
