# dbt Studio

A local page for this dbt project: upload a CSV or Excel file as a seed, run `dbt build`, and read the results.

Double-click `Start dbt Studio.cmd` in the project folder. The first time, it sets everything up after asking,
then opens the page in your browser. Closing its window stops the app.

You need 64-bit Python 3.11 or newer, and Node.js 22.12 or newer to prepare the page. If either is missing, the
start file says where to get it. In a folder with no dbt project, it creates an empty one.

From a terminal, in the project folder:

    python webapp\setup.py
    .venv\Scripts\python webapp\run.py --open

Add a port number to use one other than 8000. While working on the frontend, leave that
running on 8000 and use `npm --prefix webapp/frontend run dev` as well.

Tests (real dbt runs, in temporary folders):

    .venv\Scripts\python -m pip install -r webapp\requirements-dev.txt
    .venv\Scripts\python -m pytest webapp

The Postgres tests need a throwaway server, and are skipped without one:

    docker run -d --rm --name studio-test -e POSTGRES_PASSWORD=temporary -p 127.0.0.1:55432:5432 postgres:17-alpine
    $env:DBT_STUDIO_TEST_POSTGRES = "postgresql://postgres:temporary@127.0.0.1:55432/postgres"

Tests of building in Postgres also need dbt Core, which the page can install.

The tests in `webapp/browser_tests` click through the page in Microsoft Edge. They use the built page, so build it
first. Add `--headed --slowmo 500` to watch them:

    npm --prefix webapp/frontend run build
    .venv\Scripts\python -m pytest webapp/browser_tests

When one fails on GitHub, the "app check" run has a `browser-results` download with a picture and a recording. To
play the recording, unzip the download and use the path of its `trace.zip`:

    .venv\Scripts\python -m playwright show-trace trace.zip

## How it works

- dbt always runs as a separate process, one build at a time.
- The DuckDB file is opened read-only for a single preview query, then closed. Builds, uploads
  and previews share one lock, because dbt fails on Windows if anything has the file open.
- Excel files (`.xlsx`, `.xlsm`) are converted to CSV in `backend/excel.py`. It uses saved formula
  results and includes hidden or filtered rows. With several sheets, you pick one.
- Column names are tidied on upload ("Customer Name" becomes `customer_name`), because Postgres treats capitals as
  part of a name and DuckDB doesn't. Replacing a file keeps the names the seed already has.
- "Keep as text" writes `seeds/_<seed>_columns.yml`, which sets dbt's `column_types`. After each build the
  app compares those columns with the real table, because dbt doesn't change an existing one.
- "New model" writes `models/<name>.sql`, plus `models/_<name>.yml` when checks are chosen. It never changes
  a file it didn't write. The choices behind each one are kept in `dbt_studio/`, which belongs in Git. A model
  edited by hand can no longer be changed from the page.
- "Descriptions" writes what tables and columns hold, and tags, for dbt's docs site. For a model made here they're kept
  with its choices, so Undo covers them and an edit keeps them. For a seed they're in `seeds/_<seed>_columns.yml`, for a
  database table in its own file, and for a model written by hand in a new `_<name>.yml` beside it. Text that someone
  wrote in another file is shown, but not changed. dbt treats descriptions as templates, so `{{` is written as
  `{{ "{{" }}`. Snapshots and sources written by hand aren't listed.
- A model can combine up to six tables, each matched on one column with any table before it. Its choices are saved as
  version 2 once there are more than two, so an older copy of the app refuses them instead of dropping tables.
  For each table, the preview counts rows that are dropped, left
  blank or repeated.
- Calculated columns are maths on two parts, if/then labels or joined text. Each can use those above it. A blank or a
  division by zero gives a blank, and division keeps its decimals, so DuckDB and Postgres agree. DuckDB stops when a
  product of decimals gets too long, so the SQL widens them, or uses a floating-point number past 12 decimals.
- Rounding is the last step, so totals and other calculations use the exact values. Postgres can't round floating-point
  numbers and DuckDB rounds some of them down, so those become exact decimals first.
- "Calculate from the totals" does maths on a summary's totals and row count, such as profit ÷ revenue for a margin.
- Filters keep the rows that pass all of them, before any totals. Text is compared without capitals or outer
  spaces, and "is not" keeps blank rows.
- A model can also be a summary: grouped columns, totals and a row count. Previews show numbers to 15 digits, as
  Excel does; the stored values aren't rounded.
- "Database tables" are dbt sources, one file each: `models/_source_<schema>.<table>.yml`. The rows are copied into the
  same schema and name in DuckDB, so the same SQL reads the copy here and the real table in production.
- Postgres is read in a read-only session. Its address is in `.studio/postgres.json`, and the password in the computer's
  password store (`keyring`). What was copied, and when, is in `.studio/copies.json`.
- Column types without an equal in DuckDB, such as enums, `uuid` and `jsonb`, are read as text. `numeric` without a size
  becomes a floating-point number in the copy.
- "Build in Postgres" runs dbt Core, because `dbt-oss` can't write to Postgres yet. It's installed in `.venv-postgres`,
  with the versions in `deploy/requirements.txt`. dbt's files for it are in `.studio/postgres`. Before each build, the
  login is refused if it's an administrator, or if the schema holds tables someone else made.
- Error wording lives in `backend/errors.py`. Unrecognised errors show dbt's own text.
- `.studio/` holds the last result and one earlier version of each changed or deleted seed or model, for Undo.
  Delete `.studio/deleted/` to remove deleted seeds from this computer for good.
- Each section of the page has its own address, such as `#models`. They all stay loaded, so a half-finished form isn't lost.
- "How tables connect" is worked out from the files and dbt's manifest, so it includes models that aren't built yet.
- "Show these rows" on a failed check runs dbt's own compiled SQL, read-only, to find them.
- Downloads hold the whole table. Excel keeps 15 digits, so longer numbers are written as text.
- "Publish" pushes a new `studio/...` branch to `origin`, built on top of GitHub's main branch in a separate Git index.
  It never pushes to main or changes your files, branch or staged changes. Only dbt's folders, `dbt_studio/` and
  `dbt_project.yml` are included. What was sent is remembered in `.studio/published.json`.
- "Get latest" moves this folder forward to GitHub's main branch. It keeps files changed here since they were published,
  and does nothing at all if the same file changed in both places, or if there are staged changes or unpushed commits.
- The top of "Publish" compares this folder with GitHub each time it's opened or returned to. That only reads, and never
  opens a window to sign in. "Switch to main" is offered once the branch's work is merged, with the same checks as "Get
  latest". A squash merge can't be recognised.
- A chart is worked out by DuckDB from every row of a built table, not from the 100 rows on the page. Names become bars,
  the 20 largest first, and dates become a line with gaps where a period has no rows. Choices are kept in the browser only.
- There is no login. The server only listens on this computer and refuses other websites.
- The page's title is in `dbt_studio/title.txt`. Without it, the page shows dbt's project name.
- `DBT_STUDIO_PROJECT` points it at a different dbt project folder.
