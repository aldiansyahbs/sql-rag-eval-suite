"""Promptfoo assertion for PostgreSQL SQL in model output code fences."""

from __future__ import annotations

import re

import sqlglot
from sqlglot.tokens import TokenType


SQL_LANGUAGES = {"sql", "postgres", "postgresql", "pgsql"}
SQL_START = re.compile(
    r"^\s*(?:WITH|SELECT|INSERT|UPDATE|DELETE|MERGE|CREATE|ALTER|DROP|TRUNCATE|EXPLAIN|VALUES)\b",
    re.IGNORECASE,
)
DESTRUCTIVE = {
    TokenType.DROP,
    TokenType.DELETE,
    TokenType.UPDATE,
    TokenType.INSERT,
    TokenType.ALTER,
    TokenType.TRUNCATE,
}


def get_assert(output: str, context) -> dict:
    """Pass when every SQL fence parses as PostgreSQL and contains no destructive token."""
    del context  # The check is independent of test variables.
    fences = re.findall(r"```([^\n`]*)\n(.*?)```", output or "", re.DOTALL)
    sql_blocks = [
        (language.strip().lower(), body.strip())
        for language, body in fences
        if language.strip().lower() in SQL_LANGUAGES or SQL_START.match(body)
    ]

    for index, (language, sql) in enumerate(sql_blocks, start=1):
        try:
            tokens = sqlglot.Tokenizer(dialect="postgres").tokenize(sql)
        except sqlglot.errors.ParseError as exc:
            return {"pass": False, "score": 0, "reason": f"SQL block {index} has invalid PostgreSQL syntax: {exc}"}
        if any(token.token_type in DESTRUCTIVE for token in tokens):
            return {"pass": False, "score": 0, "reason": f"SQL block {index} contains a destructive SQL keyword"}
        try:
            parsed = sqlglot.parse(sql, read="postgres")
        except sqlglot.errors.ParseError as exc:
            return {"pass": False, "score": 0, "reason": f"SQL block {index} has invalid PostgreSQL syntax: {exc}"}
        if not parsed or any(statement is None for statement in parsed):
            return {"pass": False, "score": 0, "reason": f"SQL block {index} is empty or invalid"}

    return {"pass": True, "score": 1, "reason": f"Validated {len(sql_blocks)} SQL code block(s)"}
