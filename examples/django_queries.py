# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Run sample Django ORM queries and save their SQL and schema for schema_gate.py."""

from __future__ import annotations

import argparse
import sqlite3
import tempfile
from pathlib import Path

import django
from django.conf import settings
from django.db import connection, models


def setup_django(db_path: Path) -> tuple[type[models.Model], type[models.Model]]:
    """Configure minimal Django settings and define Customer and Order models."""
    if not settings.configured:
        settings.configure(
            DEBUG=True,
            DATABASES={
                "default": {
                    "ENGINE": "django.db.backends.sqlite3",
                    "NAME": str(db_path),
                }
            },
            INSTALLED_APPS=["django.contrib.contenttypes"],
            DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
        )
        django.setup()

    class Customer(models.Model):
        name = models.CharField(max_length=100)

        class Meta:
            app_label = "example"
            db_table = "example_customer"

    class Order(models.Model):
        customer = models.ForeignKey(
            Customer, null=True, on_delete=models.SET_NULL
        )
        coupon_code = models.CharField(max_length=32, null=True)

        class Meta:
            app_label = "example"
            db_table = "example_order"

    return Customer, Order


def export_sqlite_schema(db_path: Path, schema_path: Path) -> None:
    """Dump CREATE TABLE statements from the SQLite database."""
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND sql IS NOT NULL"
        ).fetchall()
    finally:
        conn.close()
    ddl = ";\n\n".join(row[0] for row in rows) + ";\n"
    schema_path.write_text(ddl, encoding="utf-8")


def run_demo(out_dir: Path) -> None:
    """Create tables, run ORM queries, and write schema.sql and queries.sql."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "db.sqlite3"
        Customer, Order = setup_django(db_path)

        with connection.schema_editor() as editor:
            editor.create_model(Customer)
            editor.create_model(Order)

        alice = Customer.objects.create(name="Alice")
        Customer.objects.create(name="Bob")
        Order.objects.create(customer=alice, coupon_code="SAVE10")
        Order.objects.create(customer=None, coupon_code=None)

        connection.queries_log.clear()

        # 1. Unsound NOT IN: returns [] because one Order has customer=NULL
        no_orders_buggy = list(
            Customer.objects.exclude(id__in=Order.objects.values("customer"))
        )
        # 2. Safe NOT IN in SQL, but still blocked by the gate until #36 reads IS NOT NULL filters
        no_orders_safe = list(
            Customer.objects.exclude(
                id__in=Order.objects.filter(customer__isnull=False).values("customer")
            )
        )
        # 3. Nullable COUNT(col): counts non-null coupon_code values
        coupon_count = Order.objects.aggregate(models.Count("coupon_code"))

        print(f"exclude(id__in=...) with NULL row returned: {no_orders_buggy}")
        print(f"exclude(id__in=...) excluding NULLs returned: {[c.name for c in no_orders_safe]}")
        print(f"aggregate(Count('coupon_code')) returned: {coupon_count}")

        queries_path = out_dir / "queries.sql"
        sql_statements = [
            f"-- Query {idx}\n{entry['sql'].rstrip(';')};"
            for idx, entry in enumerate(connection.queries, start=1)
            if entry["sql"].lstrip().upper().startswith("SELECT")
        ]
        queries_path.write_text("\n\n".join(sql_statements) + "\n", encoding="utf-8")

        schema_path = out_dir / "schema.sql"
        export_sqlite_schema(db_path, schema_path)

        print(f"Saved {len(sql_statements)} SELECT queries to {queries_path}")
        print(f"Saved SQLite schema to {schema_path}")
        connection.close()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run Django ORM queries and export SQL + schema for schema_gate.py."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("django_out"),
        help="Output directory for schema.sql and queries.sql (default: django_out).",
    )
    args = parser.parse_args()
    run_demo(args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
