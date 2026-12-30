# Which engines get NULL wrong today?

[compare.py](compare.py) writes random queries, runs them on two engines and compares the rows. Many conditions put a comparison next to its own opposite, such as `a = 1 OR a <> 1`, because a rewrite that forgets `NULL` breaks there first. A disagreement is shrunk to the fewest rows that still show it.

DuckDB is the reference. DuckDB itself is checked against SQLite. 30 seconds per engine, seed 1, 22 December 2026:

| Engine | Same rows | Different rows |
| :--- | ---: | ---: |
| DuckDB 2.0.1, against SQLite | 6,436 | 0 |
| sqlglot 30.41.0, nullable columns | 1,440 | 0 |
| sqlglot 30.41.0, `NOT NULL` columns | 1,315 | 5 |
| DataFusion 56.0.0 | 4,039 | 1 |
| Polars 2.2.0 | 2,907 | 33 |

SQLite could not run another 1,564 of the DuckDB queries, because it has no `ROLLUP`, `CUBE` or `GROUPING SETS`.

## What is behind the differences

They come down to four queries. PostgreSQL 19 gives the expected rows for all four. They are in `FINDINGS`, and CI runs them on the pinned versions.

**Polars: a filter reads the wrong column.** The optimizer moves an inner join below a left join and takes the filter along. On the way down it only asks whether a column of that name exists. Here `status` should come from `shipments`, but the filter ends up on the `status` that `select("id")` had removed:

```python
import polars as pl

orders = pl.LazyFrame({"id": [1], "status": [7]})
notes = pl.LazyFrame({"id": [1]})
shipments = pl.LazyFrame({"id": [1], "status": [2]})
wanted = pl.LazyFrame({"id": [1], "expected": [7]})

query = (
    orders.join(notes, on="id", how="left")
    .select("id")
    .join(shipments, on="id", how="left")
    .join(wanted, on="id")
    .filter(pl.col("status") == pl.col("expected"))
)
print(query.collect().rows())  # [(1, 2, 7)], but 2 is not 7
print(query.collect(optimizations=pl.QueryOptFlags(join_order=False)).rows())  # []
```

Polars 1.35.2, 2.0.0 and 2.1.0 return no row, which is right. Reported upstream in [pola-rs/polars#31920](https://github.com/pola-rs/polars/issues/31920).

**Polars: a subquery in `HAVING` above `ROLLUP`.** The subquery is computed before the key becomes `NULL` in the total row, so the total row is kept or dropped by the value of some other row. `CUBE` and `GROUPING SETS` do the same. Fixed on Polars main in [pola-rs/polars#31835](https://github.com/pola-rs/polars/pull/31835).

**sqlglot: a `NOT NULL` key above `ROLLUP`.** The total row has `NULL` in a column that was declared `NOT NULL`, and the optimizer still trusts the declaration. Known as [tobymao/sqlglot#9562](https://github.com/tobymao/sqlglot/issues/9562), closed as not planned.

**DataFusion: a constant `NULL` in `HAVING`.** It is moved below the aggregate, which then counts no rows and still returns one. The main branch has a fix for this cause ([apache/datafusion#27117](https://github.com/apache/datafusion/pull/27117)).

## Run it

```sh
pip install -r engines/requirements.txt
python engines/compare.py polars --seconds 30
python engines/compare.py --replay
```

No difference is not a proof. The tables have at most four rows of small integers, and only the shapes in `random_query` are tried.
