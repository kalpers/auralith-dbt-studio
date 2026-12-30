# dbt starter studio

## Goal
A local web app that makes dbt easy for people who know SQL or Excel but not the command line, Git or YAML.

## Current state (2026-12-30)
- Windows, PowerShell, VS Code
- Python 3.12 virtual environment in `.venv`, with `dbt-oss` (open-source dbt v2)
- Starter project: `dbt_project.yml`, `profiles.yml` (DuckDB at `./warehouse.duckdb`), `seeds/customers.csv`, `models/stg_customers.sql`
- `dbt build` succeeds

## Stack
FastAPI backend, React frontend (needs Node.js).

## First version
1. Upload a CSV into `seeds`
2. Run `dbt build`
3. Show the results, with plain-English errors

Later: setup wizard, model builder with test checkboxes, lineage view, Excel import (convert to CSV in the app).

## Rules
- Call dbt through the command line and read its output files. Don't import dbt Python internals.
- Don't hold the DuckDB file open while dbt runs: only one process can write to it.
- The built-in DuckDB adapter may not support Python models, plugins, external file output or extension loading. Verify before relying on any of these.
- Stick to `dbt-oss`; don't switch to the proprietary `dbt` package. Use dbt Core (open source) only to build on Postgres, which `dbt-oss` can't write to yet. It has its own folder, `.venv-postgres`.
- Plan first, then build.
