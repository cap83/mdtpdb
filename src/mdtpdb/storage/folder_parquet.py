import duckdb
from pathlib import Path

from sqlglot.expressions import Boolean

from mdtpdb.catalog.metadata import *

def load_parquet_metadata(
    connection: duckdb.DuckDBPyConnection,
    directory: str | Path,
    is_union_by_name: Boolean
) -> list[ColumnMetadata]:
    columns = []
    directory = Path(directory)

    has_subdirectories = any(
        path.is_dir()
        for path in directory.iterdir()
    )

    if has_subdirectories:

        for table_dir in directory.iterdir():
            if not table_dir.is_dir():
                continue

            pattern = str(table_dir / "*.parquet")

            rows = connection.execute(
                """
                DESCRIBE
                SELECT *
                FROM read_parquet(?)
                """,
                [pattern, is_union_by_name],
            ).fetchall()

            columns = [
                ColumnMetadata(
                    table_id = -1,
                    name=row[0],
                    data_type=row[1],
                    nullable=False,
                    comment="",
                    ordinal=i
                )
                for i, row in enumerate(rows)
            ]

            # schema.tables[table_dir.name] = TableMetadata(
            #     name=table_dir.name,
            #     columns=columns,
            # )
    else:
        pattern = str(directory / "*.parquet")

        rows = connection.execute(
            """
            DESCRIBE
            SELECT *
            FROM read_parquet(?, union_by_name = ?)
            """,
            [pattern, is_union_by_name],
        ).fetchall()

        columns = [
            ColumnMetadata(
                table_id=-1,
                name=row[0],
                data_type=row[1],
                nullable=False,
                comment="",
                ordinal=i
            )
            for i, row in enumerate(rows)
        ]

    return columns
