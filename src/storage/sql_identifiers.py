"""Validated SQL identifier and statement composition helpers.

Database drivers cannot bind table or column names as query parameters. This module
keeps identifier validation and quoting in one place. Callers must still use schema
allowlists for columns and internal table names.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_IDENTIFIER_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def validate_sql_identifier(value: object, *, label: str) -> str:
    """Accept only plain ASCII identifier strings, not str subclasses."""
    if type(value) is not str or _IDENTIFIER_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{label} must be a plain ASCII SQL identifier")
    return value


def quote_sql_identifier(value: str) -> str:
    """Quote a previously validated identifier for SQLite and PostgreSQL."""
    return '"' + validate_sql_identifier(value, label="SQL identifier") + '"'


def select_all_statement(table: str) -> str:
    return "".join(("SELECT * FROM ", quote_sql_identifier(table)))


def select_where_statement(table: str, column: str, placeholder: str) -> str:
    return "".join(
        (
            "SELECT * FROM ",
            quote_sql_identifier(table),
            " WHERE ",
            quote_sql_identifier(column),
            " = ",
            placeholder,
        )
    )


def insert_statement(table: str, columns: Sequence[str], placeholders: str) -> str:
    quoted_columns = ", ".join(quote_sql_identifier(column) for column in columns)
    return "".join(
        (
            "INSERT INTO ",
            quote_sql_identifier(table),
            " (",
            quoted_columns,
            ") VALUES (",
            placeholders,
            ")",
        )
    )


def update_statement(
    table: str, columns: Sequence[str], placeholders: Sequence[str], id_placeholder: str
) -> str:
    if not columns or len(columns) != len(placeholders):
        raise ValueError("update columns and placeholders must have the same non-zero length")
    assignments = ", ".join(
        "".join((quote_sql_identifier(column), " = ", placeholder))
        for column, placeholder in zip(columns, placeholders, strict=True)
    )
    return "".join(
        (
            "UPDATE ",
            quote_sql_identifier(table),
            " SET ",
            assignments,
            ' WHERE "id" = ',
            id_placeholder,
        )
    )


def delete_statement(table: str, id_placeholder: str) -> str:
    return "".join(("DELETE FROM ", quote_sql_identifier(table), ' WHERE "id" = ', id_placeholder))
