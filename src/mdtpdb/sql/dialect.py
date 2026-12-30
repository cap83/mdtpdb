# Copyright 2026 Anton Kocherin
# SPDX-License-Identifier: Apache-2.0

"""
Custom sqlglot dialect for MDTPDB.

It extends DuckDB with catalog commands that regular SQL does not have:

    CREATE DATABASE <name> [LOCATION '<path>']     -- LOCATION is parsed by DuckDB
    REGISTER TABLE [db.]schema.<name> FROM '<folder>' [TAGS ('a', 'b')]
    SHOW DATABASES | SHOW SCHEMAS                  -- not supported by DuckDB

A dedicated dialect instead of regular expressions is needed for two reasons:

1. catalog commands are parsed by the same parser as regular SQL, with proper
   errors and positions;
2. later this is also where the rules for rewriting catalog tables into
   `read_parquet(...)` and their generator will live.
"""

from sqlglot import exp
from sqlglot.dialects.duckdb import DuckDB
from sqlglot.parser import binary_range_parser
from sqlglot.tokens import TokenType


def _literal_value(value) -> str:
    """sqlglot `_parse_string` returns a Literal; extract its value."""
    if isinstance(value, exp.Literal):
        return value.this
    return str(value)


class RegisterTable(exp.Expression):
    """REGISTER TABLE <name> FROM '<folder>' [TAGS ('a', 'b')]."""

    arg_types = {"this": True, "location": True, "tags": False}

    @classmethod
    def from_parts(cls, parts: list[str], location: str, tags: list[str] | None = None) -> "RegisterTable":
        table = exp.Table(
            this=exp.to_identifier(parts[-1]),
            db=exp.to_identifier(parts[-2]) if len(parts) >= 2 else None,
            catalog=exp.to_identifier(parts[-3]) if len(parts) >= 3 else None,
        )
        return cls(
            this=table,
            location=exp.Literal.string(location),
            tags=[exp.Literal.string(tag) for tag in tags] if tags else None,
        )

    @property
    def parts(self) -> list[str]:
        table = self.this
        result = []
        for key in ("catalog", "db", "this"):
            part = table.args.get(key)
            if part is not None:
                result.append(part.name)
        return result

    @property
    def location(self) -> str:
        return self.args["location"].this

    @property
    def tag_values(self) -> list[str]:
        return [tag.this for tag in self.args.get("tags") or []]


class MdtpDuckDB(DuckDB):
    """DuckDB plus MDTPDB catalog commands."""

    class Tokenizer(DuckDB.Tokenizer):
        # DuckDB 2.0 treats B'...' and X'...' as BIT and BLOB literals.
        BIT_STRINGS = [("b'", "'"), ("B'", "'")]
        HEX_STRINGS = [("x'", "'"), ("X'", "'")]

    class Parser(DuckDB.Parser):
        # DuckDB 2.0 made '~' a partial-match operator (RegexpLike).
        RANGE_PARSERS = {
            **DuckDB.Parser.RANGE_PARSERS,
            TokenType.TILDE: binary_range_parser(exp.RegexpLike),
        }

        def _parse_statement(self):
            if self._match_text_seq("REGISTER", "TABLE"):
                return self._parse_register_table()

            if self._match_text_seq("SHOW", "DATABASES"):
                return exp.Show(this=exp.var("DATABASES"))

            if self._match_text_seq("SHOW", "SCHEMAS"):
                return exp.Show(this=exp.var("SCHEMAS"))

            return super()._parse_statement()

        def _parse_register_table(self) -> RegisterTable:
            table = self._parse_table_parts()

            if not self._match_text_seq("FROM"):
                self.raise_error("REGISTER TABLE: expected FROM '<folder>'")

            location = self._string_value("location")
            tags: list[exp.Expression] = []

            if self._match_text_seq("TAGS"):
                self._match_l_paren()
                for raw in self._parse_csv(self._parse_string):
                    tags.append(exp.Literal.string(_literal_value(raw)))
                self._match_r_paren()

            return RegisterTable(
                this=table,
                location=exp.Literal.string(location),
                tags=tags or None,
            )

        def _string_value(self, what: str) -> str:
            raw = self._parse_string()
            if raw is None:
                self.raise_error(f"expected quoted string for {what}")
            return _literal_value(raw)

    class Generator(DuckDB.Generator):

        def locationproperty_sql(self, expression: exp.LocationProperty) -> str:
            return f"LOCATION {self.sql(expression, 'this')}"

        def create_sql(self, expression: exp.Create) -> str:
            """
            sqlglot does not know where to put LOCATION for CREATE DATABASE,
            so the command is assembled manually for databases/schemas.
            """
            kind = (expression.kind or "").upper()

            if kind not in ("DATABASE", "SCHEMA"):
                return super().create_sql(expression)

            exists = " IF NOT EXISTS" if expression.args.get("exists") else ""
            sql = f"CREATE {kind}{exists} {self.sql(expression, 'this')}"

            properties = expression.args.get("properties")
            if properties:
                for prop in properties.expressions:
                    if isinstance(prop, exp.LocationProperty):
                        sql += f" LOCATION {self.sql(prop, 'this')}"

            return sql

        def registertable_sql(self, expression: RegisterTable) -> str:
            sql = f"REGISTER TABLE {self.sql(expression, 'this')}"
            sql += f" FROM {self.sql(expression, 'location')}"

            tags = expression.args.get("tags")
            if tags:
                rendered = ", ".join(self.sql(tag) for tag in tags)
                sql += f" TAGS ({rendered})"

            return sql

        # sqlglot builds the generator dispatch from TRANSFORMS and built-in
        # expression classes; custom classes must be registered explicitly.
        TRANSFORMS = {
            **DuckDB.Generator.TRANSFORMS,
            RegisterTable: registertable_sql,
            exp.LocationProperty: locationproperty_sql,
        }
