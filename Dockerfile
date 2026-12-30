# Builds the dbt project on Postgres with dbt Core, for a server or a scheduler. See deploy/README.md.
# The models and seeds are stored in the image, so build it again when they change.
FROM python:3.13-slim-bookworm@sha256:e7eb637a371cde6969075753238611dfda78dc9eeea4b5790708ebf4f1addee7

# Connection details are given when it runs, never stored here.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DBT_PROFILES_DIR=/project/deploy \
    DBT_PROFILE=postgres \
    DBT_POSTGRES_SSLMODE=require

WORKDIR /project

# Before the models, so that changing a model doesn't install dbt again.
COPY deploy/requirements.txt deploy/requirements.txt
RUN pip install --no-cache-dir -r deploy/requirements.txt

COPY dbt_project.yml ./
COPY deploy/profiles.yml deploy/profiles.yml
COPY models models
COPY seeds seeds

# dbt writes its logs and compiled SQL in /project, but can't change the files above.
RUN useradd --create-home dbt && chown dbt /project
USER dbt

ENTRYPOINT ["dbt"]
CMD ["build"]
