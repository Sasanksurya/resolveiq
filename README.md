# ResolveIQ

AI complaint intelligence platform for banks and fintechs. It classifies and de-duplicates customer complaints, drafts replies grounded in RBI rules for a human to approve, and alerts managers when a complaint type spikes.

> Portfolio project. Bank data is simulated; complaint text is based on the public CFPB dataset.

See [docs/PROJECT_PLAN.md](docs/PROJECT_PLAN.md) for the full plan and [CLAUDE.md](CLAUDE.md) for architecture and rules.

## Quick start

Requires Docker with Compose v2.

```bash
cp .env.example .env        # then fill in local values (at least POSTGRES_*)
docker compose up -d        # starts Postgres 17 + pgvector
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Inside psql:

```sql
CREATE EXTENSION IF NOT EXISTS vector;
```

Stop with `docker compose down`. Data persists in the `pgdata` volume. To wipe it, run `docker compose down -v`.

## Status

Stage 1 (Foundation) is in progress.
