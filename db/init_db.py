"""Create the database and its tables from db/schema.sql.

Run from anywhere in the repo:

    python db/init_db.py            create the database and any missing tables
    python db/init_db.py --reset    delete the database and rebuild it (there is confirmation)
    python db/init_db.py --reset -y same, without asking (yes I am that lazy)

Connection settings come from the .env file in the repo root. DB_HOST, DB_PORT, DB_USER, DB_PASSWORD and DB_SCHEMA (the database name).

Running it again is safe becuase schema.sql uses CREATE TABLE IF NOT EXISTS
schema.sql is split into statements on semicolons, so please don't put a semicolon inside a string on comment in that file :).
"""

import argparse
import os
import re
import sys
from pathlib import Path

import mysql.connector
from dotenv import load_dotenv

DB_DIR = Path(__file__).resolve().parent
SCHEMA_FILE = DB_DIR / "schema.sql"
ENV_FILE = DB_DIR.parent / ".env"

# The database name is put directly into SQL (it can't be a %s parameter),
# so only allow plain names.
_SAFE_NAME = re.compile(r"[A-Za-z0-9_]+")


def read_config() -> dict: #reads config settings from .env and attempts to fallback on the environment
    load_dotenv(ENV_FILE)

    missing = [key for key in ("DB_USER", "DB_SCHEMA") if not os.getenv(key)] #eliminates traceback for incorrectly setup local db.
    if missing:
        raise SystemExit(
            f"Missing {', '.join(missing)}. Copy .env.example to .env and fill it in."
        )

    database = os.environ["DB_SCHEMA"]
    if not _SAFE_NAME.fullmatch(database): #protections against unsafe db names see ln 28 
        raise SystemExit(
            f"DB_SCHEMA must contain only letters, digits and underscores, got {database!r}."
        )

    return {
        "host": os.getenv("DB_HOST", "localhost"),
        "port": int(os.getenv("DB_PORT", "3306")),
        "user": os.environ["DB_USER"],
        "password": os.getenv("DB_PASSWORD", ""),
        "database": database,
    }


def split_statements(sql: str) -> list[str]: #splits a multiline sql file into a list of individual lines. Also drops full line comments.
    lines = [line for line in sql.splitlines() if not line.lstrip().startswith("--")] 
    return [sql_line.strip() for sql_line in "\n".join(lines).split(";") if sql_line.strip()]


def init_database(config: dict, statements: list[str], reset: bool = False) -> list[str]: #create db (drop first if reset), return tables that exist afterward
    database = config["database"]
    server = {key: value for key, value in config.items() if key != "database"} #copy config key-value pairs except for db name (protects against trying to connect to a db that doesn't exist)

    conn = mysql.connector.connect(**server) #unpack dict into keyword args
    try:
        cursor = conn.cursor()
        if reset:
            cursor.execute(f"DROP DATABASE IF EXISTS `{database}`")
        cursor.execute(
            f"CREATE DATABASE IF NOT EXISTS `{database}` "
            "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci" #utf8mb4 is MySQL's name for full Unicode. ci means that db is case insensitive
        )
        cursor.execute(f"USE `{database}`")
        for statement in statements:
            cursor.execute(statement)
        conn.commit()

        cursor.execute("SHOW TABLES")
        return sorted(row[0] for row in cursor.fetchall())
    finally:
        conn.close() #always close connection


def main(argv: list[str] | None = None) -> int: #yes i made command line tools because i am a saint
    parser = argparse.ArgumentParser(description="Create the database.")
    parser.add_argument(
        "--reset", action="store_true",
        help="delete the database and all its data, then rebuild it",
    )
    parser.add_argument(
        "-y", "--yes", action="store_true",
        help="don't ask for confirmation before --reset",
    )
    args = parser.parse_args(argv)

    config = read_config()

    if not SCHEMA_FILE.exists():
        print(f"Schema file not found: {SCHEMA_FILE}", file=sys.stderr)
        return 1
    statements = split_statements(SCHEMA_FILE.read_text(encoding="utf-8"))

    if args.reset and not args.yes:
        answer = input(
            f"This deletes the database '{config['database']}' on "
            f"{config['host']} and all its data. Continue? [y/n] "
        )
        if answer.strip().lower() != "y":
            print("Cancelled.")
            return 1

    try:
        tables = init_database(config, statements, reset=args.reset)
    except mysql.connector.Error as error:
        print(f"Database error: {error}", file=sys.stderr)
        return 1

    action = "Rebuilt:" if args.reset else "Ready:"
    print(f"{action} database '{config['database']}' with tables: {', '.join(tables) or '(none)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())