"""Turn dbt and DuckDB errors into plain English.

Each rule was written against output captured from dbt-oss 2.0.15. Anything
unrecognised falls through to a general message, and the raw text is always kept.
"""
import re

from .excel import table_name

REBUILD = "full_refresh"  # the UI offers "Rebuild from scratch" for this action

ANSI = re.compile(r"\x1b\[[0-9;]*m")
BLOCK = re.compile(r"^\[(error|warning|warn)\](?: \[[^\]]*\])?: ", re.M)
LOCATION = re.compile(r"^\s*--> (.+?):(\d+):(\d+)\s*$", re.M)


def problem(title, explanation, fix, raw="", action=None, sql=None):
    """`fix` is for anyone; `sql` is a second line for whoever edits the project's files."""
    return {"title": title, "explanation": explanation, "fix": fix, "sql": sql, "raw": raw.strip(), "action": action}


def split_stderr(text: str) -> list[dict]:
    """The separate entries under dbt's "Errors and Warnings" heading."""
    text = ANSI.sub("", text).replace("\r\n", "\n")
    starts = list(BLOCK.finditer(text))
    blocks = []
    for i, match in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        body = text[match.end():end].strip()
        where = LOCATION.search(body)
        blocks.append({
            "level": "error" if match[1] == "error" else "warn",
            "text": body,
            "file": where[1].replace("\\", "/") if where else None,
            "line": int(where[2]) if where else None,
        })
    return blocks


def _seed_columns(m, raw):
    expected = re.search(r"they contain: (\d+) columns.*?by the sniffer: (\d+)", raw, re.S)
    if not expected:
        return problem(
            "The CSV layout couldn't be read",
            "DuckDB couldn't work out how this file is laid out.",
            "Check that it is comma-separated, saved as UTF-8, and has the same number of values on every row.")
    return problem(
        "The columns in this CSV have changed",
        f"The table from the last build has {expected[1]} columns, but the file now has {expected[2]}. "
        "A normal build reloads the rows but keeps the old columns.",
        "If the new columns are right, use “Rebuild from scratch”. If not, fix the CSV and upload it again.",
        action=REBUILD)


# (pattern, function of (match, raw text)); the first match wins.
RULES = [
    (r"being used by another process|Could not set lock on file", lambda m, raw: problem(
        "The database file is in use",
        "Another program has the DuckDB file open, so dbt couldn't write to it.",
        "Close anything else using it, such as a DuckDB shell, DBeaver or a notebook, then build again.")),
    (r"incorrect number of fields for line (\d+), expected (\d+) got (\d+)", lambda m, raw: problem(
        f"Line {m[1]} of the CSV has the wrong number of values",
        f"The header has {m[2]} columns, but line {m[1]} has {m[3]} values.",
        "Look for a missing or extra comma on that line. A value that contains a comma needs double quotes around it.")),
    (r"invalid utf-8.*?(?:at line (\d+)|$)", lambda m, raw: problem(
        "The CSV isn't saved as UTF-8",
        "It has characters dbt can't read" + (f", first on line {m[1]}." if m[1] else "."),
        "Save it again as “CSV UTF-8”, then upload it.")),
    (r"Error when sniffing file", _seed_columns),
    (r"Error when converting column \"(.+?)\"\. Could not convert string \"(.*?)\" to '(\w+)'", lambda m, raw: problem(
        f"A value in “{m[1]}” doesn't fit the column's type",
        f"The column holds {_type(m[3])}, but the file contains “{m[2]}”"
        + (f" on line {line[1]}." if (line := re.search(r"CSV Error on Line: (\d+)", raw)) else "."),
        f"If “{m[2]}” is a mistake, fix the CSV. If the column should now hold a different kind of value, "
        "use “Rebuild from scratch”.",
        action=REBUILD)),
    (r"Table must have at least one column", lambda m, raw: problem(
        "The CSV is empty", "It has no column names, so there is no table to create.",
        "Add a header row and some data, then upload it again.")),
    (r"Could not convert string '(.*?)' to (\w+)", lambda m, raw: problem(
        f"“{m[1].strip()}” can't be turned into {_type(m[2], one=True)}",
        f"The SQL converts text to {_type(m[2], one=True)}, but at least one value isn't one.",
        "Find that value in your CSV, correct it, then upload the file again.",
        sql="To turn bad values into blanks instead, use try_cast() in the model.")),
    (r"Referenced column \"(.+?)\" not found(?:.*?Candidate bindings: ([^\n]+))?", lambda m, raw: problem(
        f"There is no column called “{m[1]}”",
        "The project asks for a column that its source table doesn't have."
        + (f" The closest matches are {m[2].strip()}." if m[2] else ""),
        "Check the column names in the first row of your CSV. If one was renamed or removed, put it back and upload the file again.",
        sql="If the CSV is right, correct the column name in the model.")),
    (r"Column \"(.+?)\" referenced that exists in the SELECT clause", lambda m, raw: problem(
        f"There is no column called “{m[1]}” in the source table",
        f"The project expects “{m[1]}”, but the table it reads from doesn't have it.",
        "Check the column names in the first row of your CSV. If one was renamed or removed, put it back and upload the file again.",
        sql="If the CSV is right, correct the column name in the model.")),
    (r"Table with name (.+?) does not exist", lambda m, raw: problem(
        f"The table “{m[1]}” doesn't exist", "The project reads from a table that isn't in the database.",
        "If it should come from a CSV, upload the file with exactly that name. If it's a table from Postgres, click "
        "“Get copy” in Data, under “Database tables”.",
        sql="For another model or seed, use {{ ref('name') }} so dbt builds it first.")),
    # The next few are from Postgres.
    (r"column \"(.+?)\" of relation \"(.+?)\" does not exist", lambda m, raw: problem(
        "The columns in this CSV have changed", f"The table “{m[2]}” in Postgres has no column called “{m[1]}”, but the file does. "
        "A normal build reloads the rows but keeps the old columns.",
        "If the new columns are right, use “Rebuild from scratch”. If not, fix the CSV and upload it again.", action=REBUILD)),
    (r"relation \"(.+?)\" does not exist", lambda m, raw: problem(
        f"The table “{m[1]}” doesn't exist in Postgres", "The project reads from a table that isn't in that database.",
        "Check that the table is still there and that its name hasn't changed.",
        sql="For another model or seed, use {{ ref('name') }} so dbt builds it first.")),
    (r"column (?:\"(.+?)\"|(\S+)) does not exist", lambda m, raw: problem(
        f"There is no column called “{m[1] or m[2]}” in Postgres", "The project asks for a column that its source table doesn't have.",
        "If the table has changed in Postgres, click “Refresh copy” in Data, under “Database tables”, then correct the models that use it.",
        sql="Postgres treats capitals as part of a name, so check those too.")),
    (r"permission denied for \w+ (\S+)", lambda m, raw: problem(
        f"The login isn't allowed to use “{m[1]}”", "Postgres refused, so nothing was changed there.",
        "Ask whoever runs the database for access.")),
    (r"invalid input syntax for type (\w+): \"(.*?)\"", lambda m, raw: problem(
        f"“{m[2]}” can't be turned into {_type(m[1], one=True)}", f"A column should hold {_type(m[1])}, but at least one value isn't one.",
        "Find that value in your data and correct it, then build again.")),
    (r"(?:function|type) .+? does not exist|operator does not exist", lambda m, raw: problem(
        "This SQL doesn't work on Postgres", "It uses something that Postgres doesn't have, although it may work on this computer.",
        "This is in the project's SQL, not your data. Ask whoever wrote it.",
        sql="Use functions and types that both DuckDB and Postgres have.")),
    (r"No function matches the given name and argument types '(.+?)'", lambda m, raw: problem(
        "A column holds the wrong kind of value",
        f"A calculation, {m[1]}, doesn't work with that kind of value.",
        "Check your CSV for a column that is completely blank, or that holds numbers where there should be text. "
        "Correct it, then upload the file again.",
        sql="If the CSV is right, convert the value first, for example cast(column as varchar).")),
    (r"syntax error at or near \"(.+?)\"", lambda m, raw: problem(
        f"There is a SQL mistake near “{m[1]}”", "The database couldn't understand the SQL at that point.",
        "This is in the project's SQL, not your CSV. Undo the last change to that file, or ask whoever wrote it.",
        sql="Look there, and just before it, for a typo, a missing comma or an unclosed bracket.")),
    (r"syntax error at end of input", lambda m, raw: problem(
        "The SQL ends too early", "The database reached the end while expecting more.",
        "This is in the project's SQL, not your CSV. Undo the last change to that file, or ask whoever wrote it.",
        sql="Look for an unclosed bracket, or an unfinished clause at the end of the model.")),
    (r"(?:Ref|Source) '(.+?)' not found", lambda m, raw: problem(
        f"Nothing in the project is called “{m[1]}”",
        "Another file in the project needs it, but dbt can't find it.",
        "If it should be a CSV, upload the file with exactly that name.",
        sql="Otherwise, check the spelling in the file that refers to it.")),
    (r"two resources with the database relation.*?Nodes: (.+)", lambda m, raw: problem(
        "Two things have the same name", f"These would create the same table: {m[1].strip()}.",
        "Rename one of the files. If one is a CSV you just added, that's the one to rename.")),
    (r"column_types were not found in seed CSV header: \[(.+?)\]", lambda m, raw: problem(
        "A column set to stay as text is no longer in the CSV", f"The setting names {m[1]}, but the file doesn't have it.",
        "If the column was renamed, upload the file again and choose “Keep as text” when asked. "
        "If it was removed on purpose, you can ignore this.")),
    (r"[Pp]roject name '(.+?)'", lambda m, raw: problem(
        f"dbt can't use the project name “{m[1]}”", "dbt's project name can't contain spaces.",
        f"In dbt_project.yml, change the first setting to name: {table_name(m[1]).lower() or 'my_project'}. "
        "To change the heading on this page, edit dbt_studio/title.txt instead.")),
    (r"Nothing to do\. Try checking your model configs", lambda m, raw: problem(
        "There is nothing to build yet", "The project has no seeds or models.",
        "Upload a CSV or Excel file in Data, then build again.")),
    (r"(?:YAML error: |Error reading \S+: )(.+)", lambda m, raw: problem(
        "A settings file has a formatting mistake", "dbt couldn't read one of the project's .yml files.",
        "This isn't caused by your CSV. Undo the last change to that file, or ask whoever wrote it.",
        sql=f"{m[1].strip()}. Check for wrong indentation, or a missing colon, quote or bracket.")),
    (r"Failed to render SQL", lambda m, raw: problem(
        "A project file has a mistake in its dbt code", "dbt couldn't process the file.",
        "This isn't caused by your CSV. Undo the last change to that file, or ask whoever wrote it.",
        sql="Check that every {{ has a matching }}, every {% has a %}, and all brackets are closed.")),
]


def _type(name: str, one: bool = False) -> str:
    name = name.upper()
    if "INT" in name:
        return "a whole number" if one else "whole numbers"
    if name.startswith(("DOUBLE", "FLOAT", "DECIMAL")):
        return "a number" if one else "numbers"
    if name.startswith("TIMESTAMP"):
        return "a date and time" if one else "dates and times"
    if name == "DATE":
        return "a date" if one else "dates"
    if name.startswith("BOOL"):
        return "true or false" if one else "true/false values"
    return f"a {name} value" if one else f"{name} values"


def explain(raw: str) -> dict:
    for pattern, build in RULES:
        match = re.search(pattern, raw, re.S if "Candidate" in pattern else 0)
        if match:
            return {**build(match, raw), "raw": raw.strip()}
    first = next((line.strip() for line in raw.splitlines() if line.strip()), "")
    return problem("dbt reported an error", first or "dbt didn't give a reason.",
                   "The full message from dbt is below.", raw)


def plain_name(column: str) -> str:
    """dbt keeps the quotes in the name when a column is marked "quote: true"."""
    if len(column) > 2 and column[0] == column[-1] == '"':
        return column[1:-1].replace('""', '"')
    return column


def explain_test(node: dict, failures) -> dict:
    """A failed data test. dbt's own message is only "Error"."""
    meta = node.get("test_metadata") or {}
    kwargs = meta.get("kwargs") or {}
    column = plain_name(node.get("column_name") or kwargs.get("column_name") or "the column")
    table = (node.get("attached_node") or "").split(".")[-1] or "the table"
    count = failures or 0
    kind = meta.get("name")
    raw = f"{node.get('name', 'test')}: {count} failing row(s)"
    fix = "Correct the source data, or change the test if the rule is out of date."
    if kind == "unique":
        return problem(f"“{column}” in {table} has duplicates",
                       f"{_n(count, 'value appears', 'values appear')} more than once, but each should be unique.", fix, raw)
    if kind == "not_null":
        return problem(f"“{column}” in {table} has blanks",
                       f"{_n(count, 'row has', 'rows have')} no value, but the column is required.", fix, raw)
    if kind == "accepted_values":
        allowed = ", ".join(map(str, kwargs.get("values") or []))
        return problem(f"“{column}” in {table} has unexpected values",
                       f"{_n(count, 'value is', 'values are')} not on the allowed list ({allowed}).", fix, raw)
    if kind == "relationships":
        return problem(f"“{column}” in {table} points to missing records",
                       f"{_n(count, 'row has', 'rows have')} no match in the related table.",
                       "Add the missing records, or correct the values.", raw)
    return problem(f"The check “{node.get('name', 'test')}” failed",
                   f"It found {_n(count, 'row', 'rows')} that break its rule.", fix, raw)


def _n(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"
