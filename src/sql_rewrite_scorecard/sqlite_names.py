# Copyright 2026 Zuhal Karadavut
# SPDX-License-Identifier: Apache-2.0

"""Comparison keys for SQL aliases and qualified references."""

from sql_rewrite_scorecard.models import ColumnRef

_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def sqlite_name_key(name: str) -> str:
    """SQLite folds ASCII letters only. For example, K matches k but K does not."""
    return name.translate(_ASCII_LOWER)


def ref_key(ref: ColumnRef) -> ColumnRef:
    """Match the qualifier using the same key as the FROM binding."""
    qual, col = ref
    return (sqlite_name_key(qual) if qual is not None else None, sqlite_name_key(col))
