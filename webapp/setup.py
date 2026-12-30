"""Get dbt Studio ready to start. The start file runs this every time.

When everything is in place it finishes at once and prints nothing. It uses only
Python's standard library, because on a new computer nothing else is there yet.
"""
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

WEBAPP = Path(__file__).resolve().parent
ROOT = WEBAPP.parent
PROJECT = Path(os.environ.get("DBT_STUDIO_PROJECT") or ROOT)
VENV = ROOT / ".venv"
SCRIPTS = VENV / ("Scripts" if os.name == "nt" else "bin")
PYTHON = SCRIPTS / ("python.exe" if os.name == "nt" else "python")
REQUIREMENTS = WEBAPP / "requirements.txt"
INSTALLED = VENV / "studio-requirements.txt"  # what was last installed
FRONTEND = WEBAPP / "frontend"
LOG = ROOT / ".studio" / "setup.log"
NODE = (22, 12)


class Stop(Exception):
    """Setup can't go on; the text says why and what to do."""


def main():
    try:
        python = python_step()
        page = page_step()
        if python or page:
            set_up(python, page)
        if not (PROJECT / "dbt_project.yml").is_file():
            new_project()
    except Stop as reason:
        sys.exit(f"\n{reason}")
    except KeyboardInterrupt:
        sys.exit("\nSetup was stopped. Double-click the start file to try again.")


# --- what is needed ---

def python_step() -> str | None:
    if not PYTHON.exists():
        return "install"
    if not works(PYTHON):
        return "replace"  # for example, the folder was copied from another computer
    wanted = REQUIREMENTS.read_text("utf-8")
    if INSTALLED.exists():
        return None if INSTALLED.read_text("utf-8") == wanted else "install"
    names = [re.split(r"[^\w.-]", line.strip())[0] for line in wanted.splitlines() if line.strip()]
    check = "import sys, importlib.metadata as m; [m.version(n) for n in sys.argv[1:]]"
    return None if quiet([PYTHON, "-c", check, *names]) else "install"


def page_step() -> str | None:
    built = FRONTEND / "dist" / "index.html"
    if not built.is_file():
        return "build"
    sources = [p for p in (FRONTEND / "src").rglob("*") if p.is_file()]
    sources += [FRONTEND / n for n in ("index.html", "package.json", "package-lock.json", "vite.config.js")]
    changed = max(p.stat().st_mtime for p in sources if p.is_file()) > built.stat().st_mtime
    return "rebuild" if changed else None


def works(python: Path) -> bool:
    return quiet([python, "-c", "import sys; sys.exit(sys.version_info < (3, 11))"])


def quiet(command: list) -> bool:
    try:
        return subprocess.run([str(c) for c in command], stdin=subprocess.DEVNULL, capture_output=True).returncode == 0
    except OSError:
        return False


def find_npm() -> tuple[str | None, str]:
    """npm, or the reason it can't be used."""
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        return None, "Node.js isn't installed."
    shown = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip()
    version = tuple(int(n) for n in re.findall(r"\d+", shown)[:2])
    if version < NODE:
        return None, f"Node.js is too old ({shown})."
    return npm, ""


# --- doing it ---

def set_up(python: str | None, page: str | None):
    npm, why = find_npm() if page else (None, "")
    if page and not npm:
        if page == "rebuild":
            print(f"{why} The page will work, but without its latest changes.")
            page = None
        else:
            raise Stop(
                f"dbt Studio needs Node.js to prepare its page. {why}\n\n"
                "  1. Download the LTS version from https://nodejs.org\n"
                "  2. Run the installer and keep the suggested settings.\n"
                "  3. Double-click the start file again."
            )
    if not python and not page:
        return

    # An interrupted first setup leaves a .venv without dbt in it.
    first_time = python == "install" and not PYTHON.with_name("dbt.exe").exists()
    print("Welcome to dbt Studio.\n" if first_time else "dbt Studio needs an update before it starts.\n")
    if python == "replace":
        print("Its Python files don't work on this computer, perhaps because the folder was copied or Python was\n"
              "updated. Setup will replace the .venv folder. Your data and models aren't touched.\n")
    print("Setup will:")
    if python:
        print("  - download the Python packages it needs, including dbt, into the .venv folder (about 400 MB)")
    if page:
        print("  - prepare the page, using Node.js (about 50 MB)")
    print("\nIt needs the internet and can take a few minutes. The rest of your project isn't changed.\n"
          "The download tools, and dbt itself, also keep some files in your Windows user folder.\n")
    if not ask("Set it up now?"):
        raise Stop("Nothing was changed. Double-click the start file when you're ready.")

    LOG.parent.mkdir(exist_ok=True)
    LOG.write_text("", "utf-8")
    if python:
        if not PYTHON.exists() or python == "replace":
            step("Creating the .venv folder", [sys.executable, "-m", "venv", *(["--clear"] if VENV.exists() else []), VENV])
        step("Downloading Python packages", [PYTHON, "-m", "pip", "install", "--disable-pip-version-check", "-r", REQUIREMENTS])
        INSTALLED.write_text(REQUIREMENTS.read_text("utf-8"), "utf-8")
    if page:
        step("Downloading what the page needs", [npm, "ci", "--no-fund", "--no-audit"], FRONTEND)
        step("Preparing the page", [npm, "run", "build"], FRONTEND)
    print("\nSetup is finished.\n")


def step(title: str, command: list, folder: Path = ROOT):
    print(f"{title}...", end=" ", flush=True)
    with LOG.open("a", encoding="utf-8") as log:
        log.write(f"\n== {title}\n")
        log.flush()
        try:
            code = subprocess.run([str(c) for c in command], cwd=folder, stdin=subprocess.DEVNULL,
                                  stdout=log, stderr=subprocess.STDOUT).returncode
        except OSError as exc:
            log.write(str(exc))
            code = 1
    if code:
        print("failed.")
        raise Stop(f"{explain(LOG.read_text('utf-8', 'replace').split('== ')[-1])}\n\nThe details are in {LOG}")
    print("done.")


def explain(log: str) -> str:
    if re.search(r"No space left|ENOSPC|not enough space", log, re.I):
        return "The disk is full. Free up at least 1 GB, then double-click the start file again."
    if re.search(r"CERTIFICATE_VERIFY_FAILED|SELF_SIGNED|UNABLE_TO_(GET|VERIFY)", log):
        return ("A secure connection couldn't be made. This often happens on a work network that inspects traffic. "
                "Ask your IT team for help, or try another network.")
    if re.search(r"from versions: none|network connectivity|getaddrinfo|ENOTFOUND|ETIMEDOUT|ECONNREFUSED|ECONNRESET|NewConnectionError|ConnectTimeout|ReadTimeout|Failed to establish", log):
        return "The download failed. Check your internet connection, then double-click the start file again."
    if re.search(r"Access is denied|PermissionError|EPERM|EBUSY|WinError (5|32)\b", log):
        return "Some files are in use or can't be changed. Close any other dbt Studio window, then try again."
    return "Something went wrong. Double-click the start file to try again."


# --- a starter project ---

def new_project():
    print("There's no dbt project in this folder yet, so let's create one.\n")
    title = ""
    while not title:
        title = " ".join(answer("What should it be called? For example, Shop reports: ").split())[:100]
        if title and not slug(title):
            print("Please include some letters from A to Z.\n")
            title = ""
    name = slug(title)
    profile = name
    profiles = PROJECT / "profiles.yml"
    if profiles.exists():  # keep connection settings that are already there
        found = re.search(r"^([A-Za-z_][\w-]*):", profiles.read_text("utf-8"), re.M)
        if not found:
            raise Stop("There's a profiles.yml in this folder, but it has no settings dbt can use. Fix or remove it, then try again.")
        profile = found[1]

    add(profiles, f"{profile}:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: ./warehouse.duckdb\n")
    add(PROJECT / "dbt_studio" / "title.txt", f"{title}\n")
    add(PROJECT / ".gitignore", ".venv/\ntarget/\nlogs/\n*.duckdb\nnode_modules/\nwebapp/frontend/dist/\n__pycache__/\n.studio/\n")
    for folder in ("seeds", "models"):
        (PROJECT / folder).mkdir(exist_ok=True)
    # Last, because this file is what marks the project as created.
    add(PROJECT / "dbt_project.yml", f'name: {name}\nversion: "1.0"\nprofile: {profile}\n')
    print(f"\nCreated {title}. Upload a CSV or Excel file on the page to get started.\n")


def add(path: Path, text: str):
    """Create a file, leaving one that already exists as it is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8", newline="\n") as out:
            out.write(text)
    except FileExistsError:
        pass


def slug(title: str) -> str:
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    name = re.sub(r"[^a-z0-9]+", "_", plain).strip("_")
    if not re.search(r"[a-z]", name):
        return ""
    return (f"project_{name}" if name[0].isdigit() else name)[:60]


# --- questions ---

def answer(question: str) -> str:
    try:
        return input(question).strip()
    except EOFError:
        raise Stop("Setup needs an answer. Double-click the start file and type it in the window that opens.")


def ask(question: str) -> bool:
    while True:
        reply = answer(f"{question} Type y or n, then press Enter: ").lower()
        if reply in {"y", "yes", "n", "no"}:
            return reply.startswith("y")


if __name__ == "__main__":
    main()
