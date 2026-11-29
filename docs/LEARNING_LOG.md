# Learning Log

A plain-English note for every new file: what it does, why it exists, and the key concepts behind it.

---

## 2026-11-29 · Stage 1: repo skeleton

### `.gitignore`
- **What:** Tells git which files never to track.
- **Why:** Keeps secrets (`.env`), bulky or generated files (`node_modules/`, `.venv/`, `__pycache__/`), raw datasets (`data/raw/`) and trained model files out of GitHub.
- **Key concepts:**
  - Patterns match anywhere in the repo unless they start with `/`. So `/models/` ignores only the top-level folder, and code folders such as `app/models/` stay tracked.
  - `!.env.example` re-includes a file that an earlier rule (`.env.*`) excluded.

### `.env.example`
- **What:** A template listing every environment variable the project uses, with empty values.
- **Why:** New contributors (and future you) can see what config is needed without seeing real secrets. The rule: every new variable gets added here.
- **Key concepts:**
  - Config lives in environment variables, not code (the "12-factor app" idea).
  - `.env` holds the real values and is git-ignored. `.env.example` is committed.

### `.env` (local only, not committed)
- **What:** Your real local values. For now that's just the Postgres user, a random password, the DB name and port, plus `NOTIFY_MODE=console`.
- **Why:** docker compose reads `.env` automatically and substitutes `${VARS}` in `docker-compose.yml`.
- **Key concepts:** `DATABASE_URL` format is `postgresql://user:password@host:port/dbname`.

### `docker-compose.yml`
- **What:** Defines the local stack. For now it's one service, `db`, running Postgres 17 with the pgvector extension.
- **Why:** One command (`docker compose up -d`) gives everyone the same database, with no local Postgres install.
- **Key concepts:**
  - **Image** `pgvector/pgvector:pg17`: the official pgvector build on top of Postgres 17.
  - **Named volume** `pgdata`: data survives `docker compose down` and is removed only with `down -v`.
  - **`${VAR:?msg}`**: compose fails loudly if the variable is missing from `.env`.
  - **`127.0.0.1:` port binding**: the DB is reachable only from this machine.
  - **Healthcheck** (`pg_isready`): Docker knows when Postgres is actually ready, not just started. `$$` escapes `$` so the variable is expanded inside the container.

### `README.md`
- **What:** The project's front page on GitHub, with a short pitch and quick start.
- **Why:** Recruiters and reviewers read this first, and the plan requires setup in one `docker compose up`.

### `docs/LEARNING_LOG.md`
- **What:** This file.
- **Why:** It builds understanding as the project grows, and it's useful for interview prep.

### pgvector, briefly
- An extension that adds a `vector(n)` column type and distance operators to Postgres: `<->` for L2 distance, `<=>` for cosine distance and `<#>` for negative inner product.
- `CREATE EXTENSION vector;` turns it on per database.
- Later stages store sentence-transformer embeddings in it for retrieval (RAG).

### Interview prep: Stage 1 skeleton
- **Why Docker for the DB?** It gives the same Postgres version and extensions on every machine and in CI with one command. It's also disposable, and there's no local install to drift.
- **Why pgvector instead of a separate vector DB?** Complaints, customers and embeddings live in one database, so we get SQL joins, transactions, backups and filters in a single query, at zero cost. A dedicated vector DB only pays off at very large scale.
- **How are secrets kept safe?** Real values live only in a git-ignored `.env`, `.env.example` documents the names, the DB port binds to localhost, and the password is random. Later: GitHub Actions secrets and Kubernetes Secrets.
- **Container vs image vs volume:** An image is the read-only template, a container is a running instance of it, and a volume is storage that outlives the container. That's why `down` keeps the data and `down -v` deletes it.
- **Gate passed:** `CREATE EXTENSION vector` succeeded (pgvector 0.8.7 on Postgres 17.12), and an L2 nearest-neighbour query returned the expected order.

### `pipelines/pyproject.toml`, `pipelines/.python-version`, `pipelines/uv.lock`
- **What:** The pipelines folder's own uv project, pinned to Python 3.12, with pandas, pyarrow, psycopg 3, requests and python-dotenv (plus pytest for dev).
- **Why:** Each part of the repo keeps its own isolated environment. `uv.lock` pins exact versions so every machine and CI installs the same thing.
- **Run:** `cd pipelines && uv run pytest` / `uv run python ingest_cfpb.py`.

### `pipelines/ingest_cfpb.py`
- **What:** Downloads a pinned Hugging Face parquet snapshot of the CFPB complaint database into `data/raw/` (files already there are skipped), keeps complaints that have a narrative from the 2 years before the newest complaint date, samples up to 100,000 of them with a fixed seed, and loads them into the Postgres table `cfpb_complaints`.
- **Why:** Stage 1 needs real, labelled complaint text in the database for the classifier and retrieval work later.
- **Key concepts:**
  - *Why a snapshot:* CFPB announced on 14 Aug 2026 that it would stop publishing narratives, and removed them from the published data from Release 24 (Sep 2026), so we use an extract taken before that, pinned to one commit so every run sees the same data (see `docs/data_notes.md`).
  - *Parquet + batches:* parquet stores each column separately, so pass 1 reads only the date column in seconds; pass 2 streams 50k-row batches, so the 7M-row dataset never sits in RAM (peak about 1 GB).
  - *Two passes:* the "last 2 years" cutoff depends on the newest date in the file, so pass 1 reads only the date column to find it, and pass 2 filters against it.
  - *Bottom-k sampling:* each row gets a pseudo-random key from hashing `(complaint_id, seed)`, and only the 100k smallest keys are kept. That's a uniform random sample, it's reproducible, it doesn't depend on chunk size, and memory stays at about 100k rows. (Gotcha caught by a test: pandas ignores `hash_key` for integer columns, so IDs are hashed as strings.)
  - *Atomic, repeatable load:* `CREATE TABLE IF NOT EXISTS`, `TRUNCATE` and `COPY` run in one transaction, so a rerun replaces the data instead of duplicating it, and a failure leaves the old data in place. `COPY` is far faster than row-by-row `INSERT`.
  - *Types:* dates are `date`, Yes/No fields are `boolean` ("N/A" becomes NULL), and `zip_code` is `text` because CFPB masks ZIPs like `123XX`.

### `pipelines/tests/test_cleaning.py`
- **What:** pytest tests for column naming, the 2-year window (inclusive boundary, leap day), narrative filtering, type conversion, dedup, sampling reproducibility, snapshot column renames, and a tiny end-to-end run on generated parquet files.
- **Why:** The cleaning rules decide what training data the models see. Tests use small in-memory data, so they run in seconds with no network or database.

### `docs/data_notes.md`
- **What:** Where the complaint data comes from (the pinned Hugging Face snapshot), why we don't use the live CFPB download (narratives announced for removal on 14 Aug 2026, removed from the published data from Release 24, Sep 2026), the snapshot's row counts and date ranges, exactly what's loaded, and caveats.
- **Why:** Data provenance. Anyone reading results or metrics later can see which data produced them and its limits.
- **Key concept:** *Point-in-time snapshot.* Pinning a dataset to a commit hash makes the pipeline reproducible even when the upstream source changes or disappears.

### Interview prep: CFPB ingest pipeline
- **In one line:** a pipeline that downloads a pinned snapshot of CFPB complaints, keeps the last 2 years of complaints that have text, takes a reproducible 100k sample, and loads it into Postgres, while using about 1 GB of RAM for 7.2M rows.
- **Q: How did you handle a file bigger than your laptop's memory?** Streaming. Parquet is read in 50k-row batches, and only the columns needed (pass 1 reads just the dates). Each batch is filtered, then thrown away, and only the current best 100k rows are kept.
- **Q: How is the sample reproducible?** Each row gets a random-looking number from hashing its complaint ID with a seed, and we keep the 100k smallest. The same IDs and seed always give the same sample, however the file is split into batches. A test caught that pandas ignores the seed for integer columns, so IDs are hashed as text.
- **Q: The official source dropped the data you needed. What did you do?** I verified it (the 15-column CSV, the 14 Aug 2026 press release, Release 24), compared the available snapshots by measuring them, picked the newest one, pinned it to a commit for reproducibility, and documented the source and its limits in `docs/data_notes.md`.
- **Gate passed:** `SELECT count(*) FROM cfpb_complaints` returns 100000, and 26 pytest tests pass.

### `sql/analysis/01_*.sql` … `10_*.sql`, `sql/analysis/run_all.sh`, `sql/analysis/output/`
- **What:** Ten exploratory SQL queries on `cfpb_complaints`: top products, top issues per product, monthly trend, company response shares, timely-response rate, narrative length, top companies, states, submission channel, and product names that changed over time. `run_all.sh` runs them all inside the `resolveiq-db` container and saves each result to `output/`. The findings are written up in `docs/data_notes.md`.
- **Why:** You need to know the data before you model it. These queries surfaced class imbalance (credit reporting is 75%), a product renaming on 2023-08-25 that Stage 3 must normalise, an incomplete Nov–Dec 2024, and a column with no information in it (`submitted_via` is 100% Web).
- **Run:** `sql/analysis/run_all.sh` (the DB must be up: `docker compose up -d`).
- **Key concepts:**
  - *Window functions:* `sum(count(*)) OVER ()` gives a percentage of the total without a second query. `row_number() OVER (PARTITION BY product ORDER BY …)` picks the top N per group (Q2). `lag()` compares each month with the one before it (Q3).
  - *Percentiles:* `percentile_disc(0.5) WITHIN GROUP (ORDER BY …)` gives the median. With skewed data like text length, the median and p90 say more than the mean.
  - *`FILTER (WHERE …)`:* conditional counts in a single pass, e.g. counting not-timely responses next to the total.
  - *`ON_ERROR_STOP=1`:* makes psql exit non-zero on the first SQL error, so the script fails loudly instead of printing errors and carrying on.

### Interview prep: Stage 1 SQL analysis
- **Q: What did EDA change in your plan?** Three things. Product labels have to be mapped old-to-new using `(product, sub_product)`, because two old products split in two. The classifier needs class weighting or stratified sampling because of the 75% credit-reporting share. Spike detection must ignore the incomplete last two months.
- **Q: How did you find the renamed products?** For each product I compared its first and last date seen. Three stopped on 2023-08-24 and five started on 2023-08-25. Joining on sub-product names gave the mapping, with no guessing.
- **Gate passed:** all 10 queries run through `run_all.sh`, and `docker compose up -d` plus `SELECT count(*) FROM cfpb_complaints` returns 100000.
