# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""What the playground page runs in the browser: the package's own gate, with text in and JSON out."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from sql_rewrite_scorecard import ScanReport, load_schema_connection, scan_sql_text


def check(schema: str, dialect: str, queries: str) -> str:
    """Return the report of the gate as JSON, or an object with the key "error"."""
    with tempfile.TemporaryDirectory() as folder:
        schema_file = Path(folder) / "schema.sql"
        schema_file.write_text(schema, encoding="utf-8")
        try:
            conn = load_schema_connection(schema_file, dialect)
        except ValueError as exc:
            # The reader names the file it was given. Here that is a temporary path nobody typed.
            return json.dumps({"error": str(exc).replace(str(schema_file), "the schema")})
        try:
            findings = scan_sql_text(conn, queries, source="queries")
        except ValueError as exc:
            return json.dumps({"error": str(exc)})
        finally:
            conn.close()
    return json.dumps(ScanReport(tuple(findings)).to_dict())
