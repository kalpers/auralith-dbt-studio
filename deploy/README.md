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

## Run it with Docker instead

To build from your own server or scheduler instead of GitHub, use the `Dockerfile`. It needs [Docker](https://www.docker.com)
and the database from step 1. In PowerShell, in the project folder, create the image:

```powershell
docker build --tag dbt-studio-build .
```

Then enter your connection details and run it. This way, the password isn't saved in a file or in your command history:

```powershell
$env:DBT_POSTGRES_HOST = "db.example.com"
$env:DBT_POSTGRES_DATABASE = "shop"
$env:DBT_POSTGRES_USER = "dbt_studio"
$env:DBT_ENV_SECRET_POSTGRES_PASSWORD = [Net.NetworkCredential]::new("", (Read-Host "Password" -AsSecureString)).Password
docker run --rm -e DBT_POSTGRES_HOST -e DBT_POSTGRES_DATABASE -e DBT_POSTGRES_USER -e DBT_ENV_SECRET_POSTGRES_PASSWORD dbt-studio-build
```

- **On a server**, keep the password in its secret store and pass it as `DBT_ENV_SECRET_POSTGRES_PASSWORD`.
- **Changed a model or seed?** Create the image again. It holds a copy of them, so only share it with people who may see
  your seeds.
- **Run one build at a time.** Two at once on the same schema get in each other's way and fail, including one from GitHub.
- **To rebuild from scratch**, add `build --full-refresh` to the end of the last command.
- **For a database on the same computer**, use `host.docker.internal` as the host. If it doesn't have encrypted connections,
  add `-e DBT_POSTGRES_SSLMODE=prefer` before `dbt-studio-build`.
- **Other settings** are `DBT_POSTGRES_PORT` and `DBT_POSTGRES_SCHEMA`. Pass them with `-e` in the same way.
- **If anything fails**, the command ends with an error code, so a scheduler can tell.

## Releases

A release is a version of this project that you can always go back to: a tested Docker image, and a page that lists what
changed. It doesn't change your production database.

To make one, open the **Actions** tab on GitHub, choose **Release**, then **Run workflow**. Enter a version number that's
higher than the last one:

| You've made | Raise | Example |
|---|---|---|
| A fix | The last number | `1.0.0` to `1.0.1` |
| An addition, such as a new model | The middle number | `1.0.1` to `1.1.0` |
| A change that could break someone's reports, such as a renamed column | The first number | `1.1.0` to `2.0.0` |

If anything fails, nothing appears under **Releases**. Fix it and use the same number again.

**After the first release**, only you can see the image. To let anyone download it, open your GitHub profile, then
**Packages > auralith-dbt-studio > Package settings > Change visibility**. It holds your models and seeds, and GitHub
doesn't let you make it private again.

To run a release, use its name in place of `dbt-studio-build` in the `docker run` command above. You don't need to create the
image yourself:

```
ghcr.io/kalpers/auralith-dbt-studio:1.0.0
```

To go back to an earlier version, run that version's image. This brings back its models and seeds, but not old data in
your database. `latest` is always the newest release, so use a number if you don't want it to change by itself.

## Good to know

- **Checks on GitHub can't see your database.** They use empty tables with the same columns, which finds mistakes in the
  SQL but not in the data. The production build checks the real data.
- **A seed's columns changed?** The production run will fail. Choose **Run workflow** and tick **Rebuild from scratch**.
  This also recreates incremental tables, so any history kept only in them is lost.
- **A check failed in production?** Tables that depend on the failing one aren't updated, but others may already be.
- **Deleted a model or seed?** Its table stays in the production database until someone removes it.
- **To build on a schedule**, follow the comment in `.github/workflows/dbt-production.yml`.
- **Anyone who can push to this repository can use its secrets**, so only give that access to people you trust.
