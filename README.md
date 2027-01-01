# Auralith dbt Studio

Turn spreadsheets and database tables into clean, checked tables, without the command line, Git or YAML.

dbt Studio is a web page that runs on your own computer. You upload CSV or Excel files, tidy and combine them by
choosing options, and download the results. Behind the page, [dbt](https://www.getdbt.com/) does the work and
[DuckDB](https://duckdb.org/) stores the tables. It's made for people who know Excel or SQL.

See [this project's tables and how they connect](https://kalpers.github.io/auralith-dbt-studio/). GitHub updates that page
whenever `main` changes.

## What you can do

- **Upload** CSV and Excel files. Problems such as a title above the table or a repeated column name are explained
  in plain English.
- **Start from Postgres tables** as well. They're copied to your computer, and the database is only read.
- **Tidy** a table: choose and rename columns, trim spaces and change capitals.
- **Combine** up to six tables, **filter** rows, and **summarize** with groups and totals.
- **Check** the data for blanks, duplicates and unexpected values, and see the rows that fail.
- **See how tables connect**, from the uploaded files to the finished tables.
- **Download** any finished table for Excel or as CSV.
- **Undo** a replaced file or an edited model, and bring back deleted ones.

## Get started

You need Windows and:

- [Python](https://www.python.org/downloads/) 3.11 or newer, 64-bit
- [Node.js](https://nodejs.org) 22.12 or newer (the LTS version is fine)

Then:

1. Get the project folder. On GitHub, choose **Code > Download ZIP** and unzip it, or use `git clone`.
2. Double-click `Start dbt Studio.cmd`.
3. The first time, type `y` to let it download what it needs (about 450 MB). This can take a few minutes.

The page opens in your browser. Keep the black window open while you work, and close it to stop.

## The basic steps

The menu on the left switches between **Data**, **Models**, **Results**, **Connections** and **Publish**. **Run dbt build** is
always at the top.

1. **Upload a file** in **Data**, under **Files**. A seed is a file that becomes a table. If an Excel file has several sheets, you
   choose one. If the page says a column's values start with zeros, such as ZIP codes, click **Keep as text**.
2. **Click Run dbt build.** This loads your files and creates your tables. Run it again after any change.
3. **Click New model** in **Models** to make a new table from one you've built. Choose what to start from, pick your options, then
   click **Preview** and **Save model**.
4. **Build again**. **Results** opens when it's done, with any problems first. If a check fails, **Show these rows** lists the rows to fix.
5. **Click View rows**, or **View** beside a model, to see the rows. Then choose **Chart**, **Download for Excel** or **Download CSV**.
6. **Share your work** with **Review and publish** in **Publish**. Tick the changes, describe them and click **Publish**, then open the
   pull request on GitHub. After it's merged, come back to **Publish** and click **Get latest** (not `git pull`), which also brings down other people's work. This needs [Git](https://git-scm.com) and a project you got with `git clone`, not a ZIP.

## Use tables from Postgres

1. In **Data**, open **Database tables** and click **Connect to Postgres**. Enter the details, or paste a whole `postgres://` address
   as the server. Use a login that can only read.
2. Click **Add tables**, tick the ones you need and click **Copy tables**. Large tables are cut off at the number of
   rows you choose, so totals on your computer can be lower than the real ones.
3. In **Models**, click **New model** and start from a copied table. You don't need to build first.
4. Click **Refresh copy** when you want newer data, then build again.

In production, your models read the real tables, so they must be in the same database that production builds in. Dates
with a time zone are read in UTC everywhere, so a sale falls on the same day here and in production.

## Try it with the sample shop

The project comes with a made-up shop: customers, products, orders and returns. To find sales by category:

1. Click **Run dbt build**. When it's done, open **Models** and click **New model**.
2. Start from `Shop_orders_Orders` and name the model `category_sales`.
3. Combine it with `Shop_products`, matching `sku` with `sku`.
4. Under **Filters**, add a filter: `status` **is** `shipped`.
5. Under **Columns**, choose **Totals for each group**. Then tick `category` to group by it, and `amount` to total it.
6. Click **Preview**. You should see:

   | Category | Total |
   |---|---:|
   | Electronics | 21,090.40 |
   | Furniture | 55,187.50 |
   | Lighting | 9,561.32 |
   | Stationery | 1,788.00 |

7. Click **Save model** and build again.

The original workbooks are in `sample_files`. Upload the ones in `Broken on purpose` to see how problems are explained.

## If something goes wrong

| What you see | What to do |
|---|---|
| "The columns in this CSV have changed" | Click **Rebuild from scratch** beside the problem, or in the **▾** menu next to **Run dbt build**. |
| "Everything was built, but 2 checks found problems" | Your tables are ready, but some data broke a rule. Click **Show these rows**, fix the file, and upload it again. |
| A seed or model can't be deleted | Something else uses it. Delete that first. |
| A table or file is in use | Close it in Excel or any other program, then try again. |
| Setup fails | Read the message, then double-click the start file again. Details are in `.studio\setup.log`. |

## Build in Postgres from your computer

Use this to put your finished tables in the Postgres database you're connected to, for reports and other people.

1. In **Publish**, under **Build in Postgres**, click **Set up**. Enter a schema for the finished tables and a login that can only
   change that schema. **No login yet?** shows what to ask for.
2. Click **Install dbt Core** the first time. It takes about 420 MB.
3. After your work is merged on GitHub and you've clicked **Get latest**, click **Build in Postgres**.

If something here isn't merged yet, the page tells you before it builds.

## Put it into production with GitHub

GitHub can also build on Postgres, if the database can be reached over the internet. Each change is tested when
you open a pull request, and built in production when it's merged. This is off until you add your connection details:
see [deploy/README.md](deploy/README.md).

## Good to know

- **Column names are tidied when you upload**, so "Customer Name" becomes `customer_name`. Your original file isn't changed.
- **Your data stays on your computer.** The page isn't open to other computers. Setup and the first build need the
  internet to download software.
- **Copied database tables never go to GitHub**, only their names, columns and types. The password is kept in
  Windows Credential Manager, not in the project.
- **Uploaded files can end up on GitHub.** Files in `seeds` are part of the project, so publishing
  uploads them, and they stay in its history even if you delete them later. Leave private data out of what you publish.
- **Deleted seeds are kept** in `.studio\deleted` so you can bring them back. Delete that folder to remove them for good.
- **Files can be up to 50 MB.** Seeds are meant for small and medium tables.
- **Models edited by hand** can't be changed on the page any more, so your edits are never overwritten.

## What's in the folder

| Item | What it holds |
|---|---|
| `Start dbt Studio.cmd` | Sets up and starts the app |
| `seeds` | Uploaded data, as CSV files |
| `models` | The SQL behind each model |
| `dbt_studio` | The page's title, and the choices behind each model made on the page |
| `sample_files` | Workbooks to practise with |
| `deploy` | How to run the project in production, and its Postgres settings |
| `webapp` | The app itself |
| `dbt_project.yml`, `profiles.yml` | dbt's settings |
| `.venv`, `.venv-postgres` | Installed software. You can delete these, and they'll be installed again. |
| `warehouse.duckdb` | The finished tables, created by the first build and not stored in Git |

To change the page's title, edit `dbt_studio\title.txt`.

## For developers

The backend is FastAPI, the frontend is React, and dbt runs through its command line (`dbt-oss`). It's an ordinary dbt
project, so you can also run `.venv\Scripts\dbt build` yourself.

GitHub builds the project on every push to `main` and every pull request, in temporary databases: once with `dbt-oss` and
DuckDB, as the app does, and once with dbt Core and Postgres. Results are on the repository's **Actions** tab. The steps
are in `.github/workflows`, and the Postgres settings are in `deploy`.

How the app works and how to run its tests are
in [webapp/README.md](webapp/README.md).
