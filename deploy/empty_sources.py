"""Create empty versions of the project's Postgres tables, for the checks on GitHub.

    python deploy/empty_sources.py duckdb [folder with profiles.yml]
    python deploy/empty_sources.py postgres

GitHub can't see the real tables, so dbt runs on empty ones with the same columns. That
finds mistakes in the SQL, but not in the data. Only temporary databases are ever used.
"""
import os
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLAIN = re.compile(
    r"smallint|integer|bigint|real|double precision|boolean|date|text|numeric(\(\d+,-?\d+\))?|character varying(\(\d+\))?"
    r"|timestamp(\(\d\))? with(out)? time zone|time(\(\d\))? without time zone")


def statements(root: Path, kind: str):
    config = yaml.safe_load((root / "dbt_project.yml").read_text("utf-8"))
    for folder in config.get("model-paths") or ["models"]:
        for file in sorted((root / folder).glob("_source_*.yml")):
            for source in (yaml.safe_load(file.read_text("utf-8")) or {}).get("sources") or []:
                schema = quoted(source.get("schema") or source["name"])
                yield f"create schema if not exists {schema}"
                for table in source["tables"]:
                    columns = ", ".join(f"{quoted(c['name'])} {column_type(c['data_type'], kind)}" for c in table["columns"])
                    yield f"create table if not exists {schema}.{quoted(table['name'])} ({columns})"


def column_type(name: str, kind: str) -> str:
    if not PLAIN.fullmatch(name):
        return "text"  # such as a type that only exists in the real database
    if kind == "duckdb":
        size = re.fullmatch(r"numeric(?:\((\d+),(-?\d+)\))?", name)
        if size and not (size[1] and 0 <= int(size[2]) <= int(size[1]) <= 38):
            return "double"
        return re.sub(r"(time|timestamp)\(\d\)", r"\1", name)
    return name


def quoted(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def main(kind: str, root: Path = ROOT, profiles: str = "."):
    wanted = list(statements(root, kind))
    if not wanted:
        return print("This project doesn't use any Postgres tables.")
    if kind == "duckdb":
        import duckdb

        config = yaml.safe_load((root / "dbt_project.yml").read_text("utf-8"))
        profile = yaml.safe_load((root / profiles / "profiles.yml").read_text("utf-8"))[config["profile"]]
        path = root / profile["outputs"][profile["target"]]["path"]
        if path.exists():
            sys.exit(f"{path.name} already exists, so nothing was changed. This is only for a temporary database.")
        # dbt can't open the newest file format yet.
        database = duckdb.connect(str(path), config={"storage_compatibility_version": "v1.0.0"})
        run = database.execute
    else:
        import psycopg2  # comes with dbt-postgres

        host = os.environ["DBT_POSTGRES_HOST"]
        if host not in {"localhost", "127.0.0.1"}:
            sys.exit("This is only for a temporary database on the same computer.")
        database = psycopg2.connect(
            host=host, port=os.environ.get("DBT_POSTGRES_PORT") or 5432, dbname=os.environ["DBT_POSTGRES_DATABASE"],
            user=os.environ["DBT_POSTGRES_USER"], password=os.environ["DBT_ENV_SECRET_POSTGRES_PASSWORD"])
        run = database.cursor().execute
    for statement in wanted:
        run(statement)
    if kind == "postgres":
        database.commit()
    database.close()
    print(f"Created {sum(s.startswith('create table') for s in wanted)} empty tables.")


if __name__ == "__main__":
    if sys.argv[1:] != ["postgres"] and not (sys.argv[1:2] == ["duckdb"] and len(sys.argv) <= 3):
        sys.exit(__doc__)
    main(sys.argv[1], profiles=sys.argv[2] if len(sys.argv) == 3 else ".")
