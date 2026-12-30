# Run the project in production

For a database that only your own computer can reach, use **Build in Postgres** on the page instead.

GitHub can build this project on your own Postgres database with dbt Core.

- **When you open a pull request**, GitHub builds the project in temporary databases. It never uses your passwords.
- **When it's merged into `main`**, GitHub runs those checks again. If they pass, it builds your production database.

It's off until you finish the steps below.

## 1. Prepare the database

You need a Postgres database that GitHub's servers can reach over the internet with an encrypted connection. Most hosted
services provide one. For a database on a private network, use a
[self-hosted runner](https://docs.github.com/actions/hosting-your-own-runners) inside that network.

Ask whoever runs the database to create a separate login that can only change its own schema:

```sql
create role dbt_studio login password 'choose a long password';
create schema analytics authorization dbt_studio;
```

To let other people read the finished tables, replace `readers` with their login or group:

```sql
grant usage on schema analytics to readers;
alter default privileges for role dbt_studio in schema analytics grant select on tables to readers;
```

If your models start from tables in this database, let the login read them too. Do this for each schema they're in:

```sql
grant usage on schema sales to dbt_studio;
grant select on all tables in schema sales to dbt_studio;
```

Don't use a schema that holds anything else. dbt replaces tables there that have the same names as yours.

## 2. Add the connection details to GitHub

In your repository, open **Settings > Secrets and variables > Actions**. On the **Secrets** tab, add:

| Secret | Example |
|---|---|
| `DBT_POSTGRES_HOST` | `db.example.com` |
| `DBT_POSTGRES_DATABASE` | `shop` |
| `DBT_POSTGRES_USER` | `dbt_studio` |
| `DBT_POSTGRES_PASSWORD` | The password from step 1 |
| `DBT_POSTGRES_PORT` | Only if it isn't `5432` |

Never put these in a file in the project.

## 3. Switch it on

On the **Variables** tab, add `DBT_PRODUCTION` with the value `on`. To switch production off again, delete it.

These variables are optional:

| Variable | Use it to |
|---|---|
| `DBT_POSTGRES_SCHEMA` | Use a schema other than `analytics` |
| `DBT_POSTGRES_SSLMODE` | Change the encryption setting from `require`, such as to `verify-full` |

To try it, open the **Actions** tab, choose **dbt production**, then **Run workflow**.

## Good to know

- **Checks on GitHub can't see your database.** They use empty tables with the same columns, which finds mistakes in the
  SQL but not in the data. The production build checks the real data.
- **A seed's columns changed?** The production run will fail. Choose **Run workflow** and tick **Rebuild from scratch**.
  This also recreates incremental tables, so any history kept only in them is lost.
- **A check failed in production?** Tables that depend on the failing one aren't updated, but others may already be.
- **Deleted a model or seed?** Its table stays in the production database until someone removes it.
- **To build on a schedule**, follow the comment in `.github/workflows/dbt-production.yml`.
- **Anyone who can push to this repository can use its secrets**, so only give that access to people you trust.
