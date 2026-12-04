"""Split project SQL scripts that contain no routines or string semicolons."""

from pathlib import Path


def split_sql(source: str) -> list[str]:
    sql = "\n".join(
        line for line in source.splitlines() if not line.lstrip().startswith("--")
    )
    return [statement.strip() for statement in sql.split(";") if statement.strip()]


def read_sql_file(path: Path) -> list[str]:
    return split_sql(path.read_text(encoding="utf-8-sig"))
