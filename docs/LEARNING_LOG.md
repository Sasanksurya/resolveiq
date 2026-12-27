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

---

## 2026-11-29 · Stage 2: mock bank (data + read-only API)

### `services/*/.gitkeep`
- **What:** Empty placeholder files in `services/gateway-api`, `pipeline-worker`, `ml-service` and `notification-service`.
- **Why:** Git doesn't track empty folders. The placeholders make the planned service layout visible now, and each one goes away once its service has real files.

### `services/mock-bank/pyproject.toml`, `.python-version`, `uv.lock`
- **What:** The mock bank's own uv project (Python 3.12). Dependencies: FastAPI, uvicorn, psycopg 3 + psycopg-pool, Pydantic, Faker, python-dotenv. Dev only: pytest, httpx.
- **Run:** `cd services/mock-bank && uv run pytest`.

### `services/mock-bank/sql/schema.sql`
- **What:** The four tables `customers`, `accounts`, `loans` and `transactions` (channels UPI, ATM, CARD, LOAN_EMI, FEE), with foreign keys, CHECK constraints and an index on `(account_id, created_at)`.
- **Why:** This is the stand-in for a bank's core-banking records, which the Verify step will later check complaints against. It lives in its own Postgres schema, `bank`, so it stays separate from `public.cfpb_complaints` in the same database.
- **Key concepts:**
  - *Postgres schema:* a namespace inside one database. `bank.transactions` and `public.transactions` could both exist. The file uses unqualified table names, and the seed script picks the target with `SET LOCAL search_path`, which lets the tests build an identical `bank_test` schema.
  - *Money as `NUMERIC(14,2)`:* exact decimal arithmetic. A float can't store 0.1 exactly, which is unacceptable for rupees.
  - *CHECK constraints:* the database itself rejects bad data, e.g. `amount > 0`, or an EMI row without a `loan_id`.

### `services/mock-bank/seed.py`
- **What:** Generates 200 customers, 304 accounts, 60 loans and exactly 5,000 transactions with `Faker("en_IN")`, then drops and reloads the `bank` schema in one transaction using `COPY`.
- **Why:** Stage 2 needs realistic, reproducible bank data. Later the "planted mistakes" (failed UPI with a pending refund, etc.) will be added on top of it.
- **Run:** `docker compose exec mock-bank python seed.py`, or locally `uv run python seed.py`.
- **Key concepts:**
  - *Determinism:* Faker and `random.Random` are both seeded with 42, and every date comes from a fixed range (transactions run from 1 Dec 2025 to 28 Nov 2026), never from "today". The same seed always gives byte-identical data, and a test proves it.
  - *Generate, then load:* building the data in memory as pure Python objects, separately from the database code, means the data rules can be tested without a database.
  - *EMI formula:* `P·r·(1+r)^n / ((1+r)^n − 1)`, where r is the monthly rate. It's computed with `Decimal` in Python and rounded half-up to paise (per the project rule that money maths stays in Python).
  - *Fictional identifiers:* emails use `example.com`, the IFSC prefix `RIQB0` is not a real bank's, and PANs only follow the format. None of it is real data.

### `services/mock-bank/app/config.py`, `app/db.py`, `app/models.py`, `app/main.py`
- **What:** The FastAPI service. `config` reads `DATABASE_URL` and `BANK_SCHEMA` from the environment. `db` builds a psycopg connection pool. `models` defines the Pydantic response shapes. `main` exposes `GET /health`, `/customers/{id}` (with accounts and loans), `/accounts/{id}/transactions` (newest first, `limit`/`offset`) and `/transactions/{ref}`.
- **Why:** The pipeline will fetch account and transaction data over HTTP, the same way it would call a real bank's read-only connector.
- **Key concepts:**
  - *Read-only in depth:* only GET routes exist, and every pooled connection runs `SET default_transaction_read_only = on`, so Postgres refuses writes even if a bug tried one. A test checks that an `UPDATE` raises `ReadOnlySqlTransaction`.
  - *App factory (`create_app(settings)`):* tests can build the app against `bank_test` without touching environment variables.
  - *Lifespan:* the pool opens when the app starts and closes when it stops, instead of on import.
  - *Decimal to JSON string:* amounts are sent as `"78950.10"`, not as a float, so no precision is lost on the wire. Timestamps come back in IST (`+05:30`).
  - *Validation for free:* `limit` must be 1 to 500, otherwise FastAPI returns 422. Unknown ids return 404.

### `services/mock-bank/tests/`
- **What:** `test_seed.py` checks determinism, counts, channels, the date window, ref format, EMI-to-loan links, Indian phone and PAN formats, and the EMI formula against independently computed values. `test_api.py` seeds a throwaway `bank_test` schema and tests all four endpoints, 404s, 422s, pagination, the GET-only rule and read-only sessions. `conftest.py` holds the shared fixtures.
- **Gotcha caught:** an EMI expected value I first wrote from memory was wrong (₹21,695.53 vs ₹21,695.58). An independent float calculation confirmed the code was right.

### `services/mock-bank/Dockerfile`, `.dockerignore`, `docker-compose.yml` (mock-bank service)
- **What:** A `python:3.12-slim` image with a pinned uv binary. `uv sync --frozen --no-dev` installs exactly what's in `uv.lock`, and the container runs as a non-root user with an HTTP healthcheck. Compose starts it after `db` is healthy and publishes it on `127.0.0.1:8001`.
- **Key concepts:**
  - *Layer caching:* dependency files are copied and installed before the code, so a code change doesn't reinstall packages.
  - *Service DNS:* inside compose the DB host is `db`, not `localhost`, so compose builds its own `DATABASE_URL` from the `POSTGRES_*` variables.

### Interview prep: mock bank
- **In one line:** a read-only FastAPI service over a deterministic, Faker-generated Indian core-banking dataset (200 customers, 5,000 UPI/ATM/card/EMI/fee transactions), in its own Postgres schema, containerised and tested.
- **Q: Why a mock bank?** No fresher gets real banking data. A seeded mock gives realistic shapes and, later, planted errors with a known answer key, so the Verify step's accuracy can actually be measured.
- **Q: How do you guarantee it's read-only?** In two layers: no write routes, and the database session itself is read-only, so a write raises an error in Postgres. In a real bank you'd also use a DB role with only SELECT grants.
- **Q: How are tests isolated from real data?** They seed a separate `bank_test` schema with the same generator, run against it, then drop it.
- **Result:** 26 pytest tests pass, and all four endpoints return seeded data from the running container.

### `services/mock-bank/plant.py` and `sql/answer_key.sql`
- **What:** Plants five kinds of known mistakes on top of the seeded bank data, 30 to 50 of each: a failed UPI debit whose refund is pending, an ATM debit where no cash came out, a duplicate card charge, an undisclosed loan fee, and a minimum-balance charge on an account that kept the minimum. It also adds one real test customer (from `TEST_CUSTOMER_EMAIL` / `TEST_CUSTOMER_PHONE`) with a failed Rs 12,000 UPI payment. Every planted transaction gets a row in `answer_key` with its correct category, refund and compensation.
- **Why:** You can only measure the pipeline's accuracy (did it find the right transaction, category and amount owed?) against an answer you already know.
- **Key concepts:**
  - *RBI turnaround time (TAT):* under the 2019 circular, a failed UPI debit must be reversed by T+1 and an ATM debit with no cash by T+5 (T = transaction date, calendar days). After that the bank owes Rs 100 for every day of delay. `delay_days = max(0, (as_of − T) − TAT)`.
  - *Fixed "as of" date:* refunds are still pending, so the delay is counted up to `AS_OF_DATE = 2026-11-28` instead of today. Otherwise the answer key would change every day.
  - *Separate random stream:* planting uses its own `Random(42)`, so the 5,000 base rows stay byte-identical and planted rows are appended after them.
  - *Answer key in a separate schema (`bank_eval`):* the API's connections can only see `bank`, so the system being evaluated can't peek at the answers. Caveat: the same DB user could still read it with a fully qualified name. Real isolation would need a separate read-only DB role.
  - *No look-alikes in the filler:* the base generator no longer creates pending UPI debits or min-balance fees on funded accounts. Otherwise there would be real mistakes with no answer-key row.

### `services/mock-bank/tests/test_planted.py`
- **What:** Checks the compensation maths at the edges (reversed on the deadline day = Rs 0, one day late = Rs 100, across February and year end). Checks that every mistake type appears 30 to 50 times and that each answer-key row matches its transaction. Checks the test customer's Rs 12,000 refund + Rs 700 compensation, that planting is deterministic, and that the counts per category in the database match Python. Checks that the API connection can't see `answer_key`.

### `services/mock-bank/tests/test_api_role.py` (and the read-only API role)
- **What:** `seed.py` now creates a Postgres login role `mock_bank_api` (name and password from `MOCK_BANK_DB_USER` / `MOCK_BANK_DB_PASSWORD`) and grants it `USAGE` + `SELECT` on the `bank` schema only. The API, both locally and in Docker, logs in as that role. The tests prove the role gets `InsufficientPrivilege` when it reads `bank_eval.answer_key`, holds no grants on that schema, can't write even after switching off read-only sessions, and has no special powers (superuser, createrole and so on).
- **Why:** Before this, the answer key was hidden only by `search_path`. The API used the admin user, which could still read `bank_eval.answer_key` by its full name. Now Postgres itself refuses.
- **Key concepts:**
  - *Least privilege:* give each component only the access it needs. The API reads bank data, so it gets SELECT on `bank` and nothing else.
  - *Grants live on objects:* `DROP SCHEMA … CASCADE` deletes the grants too, so `load()` re-grants on every seed, inside the same transaction.
  - *Admin vs app credentials:* seeding needs admin rights, so it runs on the host. The API container only receives the read-only role's credentials.

### `data/rbi/sources.md`
- **What:** Lists the three RBI documents ResolveIQ cites: the Integrated Ombudsman Scheme 2021, the Sept 2019 circular on TAT and compensation for failed transactions, and the July 2017 circular on customer liability for unauthorised electronic transactions. Each entry has its reference number, official rbi.org.in links, local file name and what we use it for. The PDFs themselves go in `data/raw/rbi/`, which is git-ignored.
- **Why:** Every rule the system applies (T+1 / T+5 deadlines, Rs 100 per day, zero liability within 3 working days) should be traceable to an official source. An interviewer or a bank's compliance team will ask where a number came from.
- **Key concepts:**
  - *Primary sources:* cite the regulator's own circular (reference number and date), not a blog summary.
  - *Raw data stays out of git:* the PDFs are large and re-downloadable, so the repo keeps only the list and the checksums.
  - *rbidocs blocks scripts:* the PDF host shows a CAPTCHA to automated downloads, so the PDFs are saved by hand from a browser.

### `config/category_map.yaml`
- **What:** Maps each CFPB product (and, where needed, each issue) to an RBI-style complaint category such as `DIGITAL_BANKING`, `LOANS_AND_ADVANCES`, `CREDIT_INFORMATION` or `FAIR_PRACTICES_CODE`. Each entry also names the RBI rule that governs the remedy (`TAT_2019`, `LIABILITY_2017`, `IOS_2021`) and, where one fits, the closest planted mock-bank mistake type. Every mapping has a one-line comment explaining it.
- **Why:** The training data is US complaints, but ResolveIQ files complaints the way an Indian bank reports them. The map lets us reuse 100,000 CFPB complaints with Indian labels.
- **Key concepts:**
  - *Lookup order:* product-specific issue, then an issue that means the same for every product (e.g. credit-report errors), then the product's default.
  - *Honest gaps:* products with no Indian equivalent (US debt-settlement firms, income share agreements) are `null` with a reason, not forced into a wrong bucket. They are 114 of 100,000 complaints.
  - *Class imbalance:* 76% of the mapped complaints land in `CREDIT_INFORMATION`, which Stage 3's classifiers will need to handle (stratified splits, class weights or downsampling).

---

## 2026-11-29 · Stage 3: complaint classifier (`services/ml-service`)

### `services/ml-service/pyproject.toml`, `.python-version`, `.gitignore`
- **What:** A uv project pinned to Python 3.12 with the ML libraries (scikit-learn, sentence-transformers/torch, LightGBM, MLflow, Groq client, Pydantic). `.gitignore` keeps the generated `artifacts/` folder (models, embedding cache, split IDs, MLflow store) out of git.
- **Why:** Each service has its own dependencies; 3.12 because the newest Python is too new for some ML wheels.

### `ml_service/labels.py` and `tests/test_labels.py`
- **What:** `normalise_product(product, sub_product)` turns the 14 raw CFPB product names into the 11 current ones. `rbi_category(product)` looks up the RBI category in `config/category_map.yaml`.
- **Why:** CFPB renamed products on 2023-08-25. Without normalising, "Credit card" and "Credit card or prepaid card" would be two classes for the same thing, and the model would be punished for not guessing the date.
- **Key concepts:**
  - *Split by sub-product:* the old "Credit card or prepaid card" became two products, so the rule needs the sub-product (gift card → Prepaid card).
  - *Fail loudly:* an unknown name raises an error instead of being guessed, so a future CFPB rename shows up as a failure, not as silently wrong labels.
  - *Product-level RBI mapping only:* the map can also use the issue, but the classifier predicts the product, so only `products.<p>.default` is used.

### `ml_service/data.py` and `tests/test_data.py`
- **What:** Loads the 100k complaints from Postgres, adds clean labels, removes duplicate narratives, and makes a stratified 70/15/15 split with seed 42. The split IDs are written to `artifacts/splits/`.
- **Why:** A fair comparison needs the same split for every model and a test set nobody tunes on.
- **Key concepts:**
  - *Duplicate leakage:* about a quarter of narratives are exact copies (form letters). If one copy is in train and another in test, the test score measures memory, not skill. We keep one row per distinct text (majority label).
  - *Stratified split:* every split keeps the same class shares, which matters when one class is ~75% of the data.
  - *Train / validation / test:* train fits the model, validation picks settings and the winner, test is scored once at the end.

### `ml_service/models.py`
- **What:** (a) TF-IDF + logistic regression, with C picked on validation. (b) MiniLM sentence embeddings + LightGBM, with early stopping on validation. Embeddings are cached to disk.
- **Key concepts:**
  - *TF-IDF:* a word/bigram count weighted down for common words; a strong, fast baseline for text.
  - *Sentence embeddings:* a small transformer turns each text into 384 numbers that capture meaning; a tree model then classifies them.
  - *`class_weight="balanced"`:* rare classes count more in the loss, which helps macro-F1.
  - *Macro-F1:* the average F1 over classes, so a tiny class counts as much as credit reporting. Accuracy would hide failures on rare classes.

### `ml_service/llm_zero_shot.py` and `tests/test_llm_zero_shot.py`
- **What:** (c) asks an LLM on Groq (default `qwen/qwen3.8-27b`, set by `GROQ_MODEL`) to pick one product, with no training. The reply must parse into a Pydantic model whose field only allows the 11 labels; anything else counts as `INVALID` (wrong). Every answer is appended to a per-model JSONL cache (`AnswerCache`) the moment it arrives.
- **Why:** It shows whether an LLM with no training data can compete with cheap trained models, and it's a candidate for the "second opinion" on low-confidence cases in Stage 4.
- **Key concepts:**
  - *Zero-shot*, *prompt injection* (the complaint sits in tags and the prompt says to ignore instructions inside it), *validate every LLM output*.
  - *Free-tier limits are real:* the first run hit Groq's 200k tokens/day cap after 531 calls, and those answers were lost because they were only in memory. Hence the cache and resume.
  - *Which errors mean what:* a bad key or retired model (400/401/403/404) stops the run at once. A daily-limit 429 stops it cleanly so you can resume tomorrow. Other failures aren't cached and are retried on the next run, rather than being scored as wrong.
  - *Models get retired:* `llama-3.1-8b-instant` returned 404, so we smoke-test a model before a long run.

### `ml_service/llm_eval.py` and `tests/test_llm_eval.py`
- **What:** Runs or resumes model (c) on a fixed 500-row stratified test sample, then builds the results table: (a) and (b) on the full test set, plus (c) and (a)/(b) on the rows (c) answered. Run it on its own with `uv run python -m ml_service.llm_eval`; `train.py` calls it at the end.
- **Why:** A sample that fits one day's quota, and no retraining when (c) resumes the next day. `train.py` saves each model's per-row test predictions to `artifacts/predictions/`, and this module reads them.
- **Key concepts:**
  - *Same rows for a fair comparison:* (c) is compared with (a)/(b) on exactly the rows it answered.
  - *Shuffled sample:* a run cut short still covers every class, not just the first few in label order.
  - *pandas 3 gotcha:* `groupby(...).apply` drops the grouping column, so the sample picks row indexes per class instead. The test caught this.

### `ml_service/tracking.py` and `ml_service/train.py`
- **What:** `train.py` trains (a) and (b), scores each once on the test set, saves their predictions and registers the winner, then hands over to `llm_eval` for (c) and the table. `tracking.py` sets up MLflow (SQLite store in `artifacts/mlflow.db`) and registers the winning model as `resolveiq-complaint-classifier`.
- **Key concepts:**
  - *Experiment tracking:* every run's settings, scores and per-class report are saved, so results can be compared and reproduced later (`uv run mlflow ui --backend-store-uri sqlite:///artifacts/mlflow.db`).
  - *Pick on validation, report on test:* the winner is chosen by validation macro-F1, so the test number stays an honest estimate.
  - *Model registry:* a named, versioned model that the services can load later instead of a loose file.
  - *Saving gotcha (MLflow 3 + skops):* MLflow's sklearn flavour now saves with skops by default. skops writes every numpy value as its own zip entry and rescans the zip before each write, so the ~200k-entry TF-IDF vocabulary took forever (quadratic). Both models are now saved by one pyfunc wrapper (`ComplaintClassifierPyfunc`) that stores the model with joblib. Found by dumping the stack with Python's built-in `faulthandler`.
  - *pyfunc input contract:* pyfunc turns inputs into a DataFrame. A raw sklearn text pipeline then reads column names instead of text, so the wrapper takes a DataFrame with a `text` column (`as_texts`, tested in `tests/test_tracking.py`).

### `tests/test_encoder.py`
- **What:** Checks the chunked embedding with a fake model: chunks of 256 (4 in the test) are reassembled in order, the on-disk cache is reused, and long texts are cut to 2,000 characters.
- **Why:** The machine has ~3.8 GB RAM, so embeddings are computed 256 texts at a time into a memory-mapped `.npy` file instead of one big in-memory array.

---

## 2026-11-29 · Stage 4 planning

### `docs/stages/stage-4.md`
- **What:** The Stage 4 plan split into 6 sessions: Verify and the money maths; redact, classify and de-duplicate; retrieval, LLM fallback and guardrails; the LangGraph flow and gateway API; the React console; and the gate check. Each session has a goal, files, a "done when" check and the exact prompt to paste.
- **Why:** Stage 4 is the MVP and too big for one sitting. Splitting it means every session ends with something tested.
- **Key concepts:**
  - *Decisions recorded up front:* local demo first (deploy later), Groq → second Groq model → manual reply, RBI clause summaries until the PDFs are downloaded, a demo login with rate limits, a simple de-dup rule, and all 5 planted mistake types verified by code.
  - *Riskiest, most deterministic part first:* Verify and the money maths come before any LLM work, and are proven against the answer key.

---

## 2026-11-29 · Stage 4 Session 1: Verify and the money maths (`services/pipeline-worker`)

### `services/pipeline-worker/pyproject.toml` (+ `uv.lock`, `.python-version`)
- **What:** Makes the pipeline a uv project on Python 3.12, installable as the package `riq_pipeline`. Runtime dependencies are httpx, pydantic and python-dotenv. pytest, respx and psycopg are dev-only.
- **Why:** In Stage 4 the gateway imports the pipeline as a path dependency, and in Stage 6 a worker runs it. Both need it to be a real package, not a folder of scripts.
- **Key concepts:** *build backend* (hatchling turns the folder into an installable package); *dependency groups* (test-only libraries never ship with the app).

### `riq_pipeline/__init__.py`
- **What:** The package entry point. It exposes `verify`, `VerifiedFacts` and `MistakeType`.
- **Why:** Callers write `from riq_pipeline import verify` and don't need to know the internal file layout.

### `riq_pipeline/config.py`
- **What:** `load_env()` finds the repo-root `.env` and loads it without overriding variables that are already set.
- **Why:** The same code runs locally (reading `.env`) and in Docker (real env vars). Tests can still override any value.

### `riq_pipeline/schemas.py`
- **What:** Pydantic models for what the mock bank returns (customer, account, loan, transaction) and what Verify returns (`VerifiedFacts`, `Fact`, `MistakeType`).
- **Why:** Typed data, checked at the boundary. If the bank sends something unexpected, we get a clear error instead of a wrong number later on.
- **Key concepts:** *Decimal money* (the bank sends amounts as strings, which parse exactly into Decimal); *verified flag + reasons* (an honest "I can't confirm this" beats a guess); *`needs_analyst_check`* (verified by code, but one fact needs a human eye, e.g. whether an ATM actually dispensed cash).

### `riq_pipeline/bank_client.py`
- **What:** A small read-only httpx client for the mock bank: `get_customer`, `get_transaction`, and `iter_transactions` (which pages through results). It has a timeout, and every failure becomes `BankNotFound`, `BankUnavailable` or `BankBadResponse`.
- **Why:** The pipeline must never crash or hang on a slow or broken bank. Typed errors let the caller decide what to do: retry when the bank is down, send to a human when a record is missing.
- **Key concepts:** *timeouts* (never wait forever on a network call); *typed errors* (callers catch meaning, not HTTP codes); *read-only by construction* (the client only has GET methods).

### `riq_pipeline/money.py`
- **What:** All refund, compensation and deadline maths, as small pure functions. Deadline = T + TAT (UPI 1 day, ATM 5 days). Days late = days after the deadline. Compensation = Rs 100 × days late. Refunds are rounded to the paisa. Dates are in IST, and "today" comes from `VERIFY_AS_OF_DATE` when it is set.
- **Why:** The project's top rule: money and dates are computed in Python, never by an LLM. Keeping it all in one module means one place to test and one place to audit.
- **Key concepts:** *Decimal, never float* (0.1 + 0.2 ≠ 0.3 in float, and `to_money` refuses floats outright); *IST dates* (a payment at 01:30 IST is 20:00 UTC the day before, and RBI counts Indian calendar days); *deadline day is on time* (a reversal on T+1 itself owes nothing); *a fixed "as of" date* (tests match the answer key forever).

### `riq_pipeline/verify.py`
- **What:** `verify(client, customer_id, txn_ref=None, claimed_issue=None)` reads the bank and checks for 5 mistakes. A UPI debit still pending. An ATM debit the customer says gave no cash. Two identical card charges within 10 minutes. A loan charge that is not in the Key Fact Statement. A minimum-balance fee on an account that met the minimum. With no txn ref, it scans the customer's accounts and accepts the result only if exactly one candidate turns up.
- **Why:** The reply to a customer must rest on facts the bank's own records confirm. Anything that doesn't check out goes to a human with a written reason.
- **Key concepts:**
  - *Independent of the answer key's generator:* it never imports `plant.py`. It only uses what the bank API shows.
  - *Ownership check:* a transaction must be on one of this customer's accounts.
  - *ATM limit:* bank data can't show whether cash came out (a real bank checks the ATM's electronic journal). So an ATM case needs the customer's claim and is flagged for the analyst.
  - *Known simplifications:* the mock bank has no Key Fact Statement data, so the list of disclosed loan charges lives in code. It has no balance history, so the minimum-balance check uses the current balance.

### `tests/test_money.py`
- **What:** Date edge cases (same day, deadline day, one day late, month ends, year end, leap day, an ATM deadline crossing a leap February), IST versus UTC dates, refusing floats, and the test customer's Rs 12,000 / Rs 700 case.
- **Why:** Off-by-one errors in day counting are the most likely money bug. Each edge gets its own test.

### `tests/fakes.py`
- **What:** `FakeBank`, an in-memory stand-in for `BankClient`, plus builders for customers, accounts, loans and transactions.
- **Why:** Unit tests for Verify run in milliseconds and need no database or Docker.
- **Key concepts:** *duck typing* (the fake has the same methods as the real client, so Verify can't tell them apart).

### `tests/test_verify.py`
- **What:** Each mistake type against the fake bank, plus all the cases that must *not* verify: successful, failed or reversed payments, a single genuine card purchase, a fee on an underfunded account, a disclosed loan fee, someone else's transaction. Also the scan mode and claims that disagree with bank data.
- **Why:** A false "yes" here would promise a customer money the bank doesn't owe. The negative cases matter as much as the positive ones.

### `tests/test_bank_client.py`
- **What:** The HTTP client against a mocked network (respx). It checks Decimal parsing, IST timestamps, paging, and that 404, 5xx, other 4xx, bad JSON, timeouts and refused connections each become the right typed error.
- **Why:** Proves the error handling works without needing a broken bank.
- **Key concepts:** *HTTP mocking* (respx intercepts httpx calls and returns canned responses).

### `tests/test_verify_answer_key.py`
- **What:** An integration test. It runs Verify through the live mock-bank API for every row of `bank_eval.answer_key` and requires exact Decimal equality on refund, compensation, delay days, dates and type. It also checks the test customer's case (by txn ref and by scan) and that genuine transactions don't verify.
- **Why:** This is the proof that the code's maths matches the planted ground truth, row by row.
- **Key concepts:** *admin connection only in the test* (Verify itself only ever sees the read-only API, never the answer key); *integration marker* (needs `docker compose up -d` and a seeded bank, and skips cleanly otherwise).

---

## 2026-11-29 · Stage 4 Session 2: redact, classify, de-duplicate

### `services/ml-service/ml_service/api.py`
- **What:** A FastAPI app. `POST /classify` returns the CFPB product, its RBI category, a confidence and the top 3, using the registered Stage 3 TF-IDF model. `POST /embed` returns MiniLM vectors. `GET /health` reports which model version is loaded.
- **Why:** The pipeline needs the classifier and embeddings as a service. Torch and the large TF-IDF model then load once, in one process, instead of in every worker.
- **Key concepts:**
  - *Unwrapping the pyfunc:* MLflow's wrapper only has `predict`, so the API reaches the sklearn pipeline inside it to call `predict_proba` and get a confidence.
  - *Lazy loading:* MiniLM loads on the first `/embed`, so a classify-only workload never pays for torch.
  - *Dependency injection in `create_app`:* tests pass fake models and run in milliseconds.

### `services/ml-service/tests/test_api.py`
- **What:** API tests with fake models (ranking, RBI mapping, input limits), plus one test that loads the real registered model.
- **Why:** Checks the HTTP contract the pipeline relies on, and that the registry still loads.

### `riq_pipeline/signals.py`
- **What:** Plain-code reading of complaint text. Amounts in Indian formats (₹, Rs, INR, rupaye, "12k", "1,50,000", "3,000/-") parsed to Decimal. Dates in day-first order. Transaction refs. India keyword hints. Urgency rules. Prompt-injection phrases.
- **Why:** The Stage 3 model was trained on US complaints and has never seen "UPI". On the test UPI complaint it said "Checking or savings account" with 0.96 confidence. Keyword hints catch these cases, and they also give Verify the customer's claim (e.g. an ATM that didn't dispense cash).
- **Key concepts:** *Deterministic rules next to ML* (cheap, explainable, testable); *protected spans* (amounts, dates and refs are marked so redaction never touches them); *two-pass urgency* (from the text now, and again once Verify knows how late the refund is).

### `riq_pipeline/redact.py`
- **What:** Presidio with spaCy `en_core_web_sm`, plus custom recognizers for PAN, Aadhaar (Verhoeff check digit), UPI VPA, IFSC, Indian mobile numbers, and account numbers (only when "a/c", "account" etc. comes just before). Names come from spaCy plus patterns ("my name is", "mera naam", titles, signature lines). Each value becomes a numbered placeholder like `<PERSON_1>`.
- **Why:** No model, ours or Groq's, should ever see a customer's personal data.
- **Key concepts:**
  - *Check digits:* Aadhaar's Verhoeff digit cuts false alarms on random 12-digit numbers such as UPI UTRs.
  - *Context decides:* "a/c 1234…" is an account number, while "UTR 1234…" is a reference to keep.
  - *Trimming spaCy:* the small model tags Hinglish words ("Mera", "ko nahi mile") as names, so its hits are trimmed to 2–4 Capitalised name words. Single names rely on the patterns.
  - *The map stays server-side:* `RedactionMap` hides its values in `repr`, and `RedactedText` is the only type `llm.py` accepts.

### `riq_pipeline/llm.py`
- **What:** A minimal Groq call. JSON mode, temperature 0, 10 s timeout, a Pydantic-validated answer, one retry (sending back the validation error), then `LLMFailed`.
- **Why:** LLM output is untrusted until it parses into the expected shape. If it fails twice, a human takes over rather than the code guessing.
- **Key concepts:** *Delimiting untrusted text* (the complaint sits inside `<complaint>` tags, and a closing tag inside the text is defused so it can't break out); *`max_retries=0` on the SDK* (only our own single retry runs, so one slow model can't take 3 × the timeout).

### `riq_pipeline/ml_client.py`
- **What:** An httpx client for ml-service (`classify`, `embed`). Every failure becomes `MLServiceError`.
- **Why:** If the classifier is down, classify can fall back to the LLM instead of crashing.

### `riq_pipeline/classify.py`
- **What:** Combines the model, the keyword hints and the LLM. The LLM is asked when confidence is below `CLASSIFIER_CONFIDENCE_THRESHOLD`, when the hints disagree with the model, or when ml-service is down. The LLM picks one of the 10 RBI categories from `config/category_map.yaml`. A suspected prompt injection, or an LLM that fails twice, sends the case to a human.
- **Why:** A wrong category leads to the wrong RBI rule and the wrong reply. A second opinion costs one LLM call, and only when it's likely to help.
- **Key concepts:** *Dynamic Pydantic schema* (`Literal[...]` built from the category map, so the LLM can't invent a category); *recording the reasons* (the result says which source won and why, for the analyst and the audit log).

### `riq_pipeline/dedup.py`
- **What:** An exact duplicate is the same customer with a transaction ref in common. A possible duplicate is the same customer within `DEDUP_WINDOW_DAYS` with embedding cosine ≥ `DEDUP_SIM_THRESHOLD`, marked `provisional`.
- **Why:** The same complaint filed twice (app, then email) should become one case, not two refunds.
- **Key concepts:** *Pure function* (it takes the earlier cases as input, and Session 4 reads them from Postgres); *provisional threshold* (two paraphrases of the same UPI complaint scored 0.74 with MiniLM, below the placeholder 0.85, which is why tuning on labelled pairs matters).

### `tests/fixtures/complaints.yaml` (+ `tests/fixtures/__init__.py`)
- **What:** 20 synthetic Indian-style complaints: UPI, ATM, card, loan, minimum balance, NEFT, service, 5 in Hinglish, heavy PII and one prompt injection. Each lists the PII that must go, the values that must stay, and the expected keyword hint.
- **Why:** One shared, realistic test set for redaction and classification. Every value is made up. Aadhaar-shaped numbers pass the checksum but belong to no one.

### `tests/test_redact.py`, `test_signals.py`, `test_llm.py`, `test_classify.py`, `test_dedup.py`, `test_ml_client.py`
- **What:** Unit tests for each module, with ml-service and Groq faked. Redaction runs on all 20 fixtures and must leave the keyword hints working (to catch over-redaction).
- **Why:** These run in seconds with no network, so they can run on every change.

### `tests/test_classify_live.py`
- **What:** The test UPI complaint through the real ml-service and one real Groq call. It only runs with `RUN_LIVE_LLM=1`.
- **Why:** Proves the whole chain works for real, without spending Groq quota on every test run.

---

## 2026-11-29 · Stage 4 Session 3: retrieval, LLM fallback, drafting and guardrails

### `config/rbi_clauses.yaml`
- **What:** 16 RBI clauses ResolveIQ can cite. There are TAT 2019 annex rows (UPI, ATM, IMPS, card-to-card, POS) and definitions; liability 2017 (zero and limited liability, shadow credit, 90 days); and the Ombudsman 2021 escalation. Each has an id, rule, paragraph, URL, text and a `verbatim` flag.
- **Why:** Drafts must cite a real rule, and retrieval needs something to search until the PDFs are downloaded.
- **Key concepts:** *verbatim vs paraphrase* (TAT and liability extracts were copied from rbi.org.in's HTML pages; the scheme text is only in the PDF, so those are labelled paraphrases and drafts may not quote them); *source of truth in git* (the database table is rebuilt from this file).

### `services/pipeline-worker/sql/rbi_chunks.sql`
- **What:** The `riq` schema and the `riq.rbi_chunks` table: clause text, a `vector(384)` embedding, an HNSW cosine index, and a content hash.
- **Key concepts:** *pgvector* (vectors stored in Postgres, searched with `<=>`); *HNSW* (an approximate nearest-neighbour index, overkill for 16 rows, but the same setup scales to real PDF chunks).

### `riq_pipeline/rbi_clauses.py`
- **What:** Loads and validates the YAML (unique ids, known rules, one-line text) into `Clause` models.

### `riq_pipeline/index_rbi.py`
- **What:** `uv run python -m riq_pipeline.index_rbi` embeds each clause via ml-service `/embed` and upserts it. Unchanged clauses are skipped by hash, and removed clauses are deleted.
- **Why:** Re-indexing has to be safe to repeat, and fast when nothing changed. This is the start of the "automatic re-index when a new circular arrives" idea.

### `riq_pipeline/retrieve.py`
- **What:** Hybrid search. It filters to the rules that fit the case, runs pgvector and BM25 side by side, merges them with reciprocal-rank fusion, then reranks with the cross-encoder via ml-service `/rerank`. The top 3 come back, plus the escalation clause.
- **Why:** Vectors catch meaning ("money not received"), BM25 catches exact words ("UPI", "T + 1"), and the cross-encoder reads query and clause together for the final order.
- **Key concepts:**
  - *RRF:* score = Σ 1/(60 + rank); it needs no score calibration between retrievers.
  - *Query expansion from code:* the claimed mistake adds a plain-English description, which fixed most Hinglish misses.
  - *Graceful degradation:* with ml-service down it falls back to BM25 only and the fused order, and says so.

### `riq_pipeline/llm.py` (extended)
- **What:** Now a chain: `GROQ_MODEL` (qwen), then `GROQ_FALLBACK_MODEL` (gpt-oss-20b), then optional local Ollama, then `ManualReplyNeeded`. Each attempt is logged as one JSON line (model, attempt, outcome, latency).
- **Why:** A free-tier quota or an outage shouldn't stop the pipeline. It should fall back, and when nothing works, hand the case to a human.
- **Key concepts:** *fallback chain*; *structured logs* (machine-readable lines that a dashboard can count later).

### `riq_pipeline/draft.py`
- **What:** Builds `DraftFacts` from Verify's output (refund, compensation, total, dates, and credit-by from `money.credit_by`). It gives the LLM those facts plus the retrieved clauses, with the complaint as delimited data, and asks for a Pydantic `Draft` (body, citations, resolution steps, deadline). On failure it retries once with the guardrail errors; after that, the case goes to a human.
- **Why:** The LLM writes words only. Every number in the reply was computed in Python and is checked afterwards.

### `riq_pipeline/guardrails.py`
- **What:** Checks run on every draft:
  - every Rs amount is a computed one, and the refund and compensation both appear;
  - every date is a computed one and includes its year;
  - every "N days" figure is computed or appears in a cited clause;
  - citations are only retrieved clauses;
  - there are no placeholders, and `redact()` finds no personal data.
- **Why:** Catches invented numbers, invented rules, prompt-injected amounts and PII leaks before a human sees the draft.
- **Key concepts:** *reusing the extractors* (the same `signals.py` parsers that read complaints also check drafts); *errors without PII* (they can go back to the LLM and into the audit log).

### `riq_pipeline/money.py` (addition) and `ml_service/api.py` (`/rerank`, preloading)
- **What:** `credit_by(as_of)` is the promised credit date (`REFUND_CREDIT_DAYS`, default 1). ml-service gained `POST /rerank`, and it now loads MiniLM and the cross-encoder at startup (`ML_PRELOAD`), with the model load under a lock.
- **Why:** The first `/embed` call took more than 10 s (the client timeout) while torch loaded, and two first requests could load the model twice.

### Tests: `test_retrieve.py`, `test_rbi_clauses.py`, `test_guardrails.py`, `test_draft.py`, `test_draft_live.py` (+ chain tests in `test_llm.py`)
- **What:** Rule filter, RRF, BM25, rerank and degraded modes with fakes. Live retrieval puts the right TAT row first for the UPI, ATM and Hinglish UPI complaints. Each guardrail is tested with a failing draft. The fallback chain is tested with Groq faked. Prompt injection can't change an amount. One live draft runs only with `RUN_LIVE_LLM=1`.

---

## 2026-11-29 · Stage 4 Session 4: LangGraph flow and the gateway API

### `riq_pipeline/graph.py`
- **What:** The pipeline as a LangGraph `StateGraph`: classify → dedup → verify → retrieve → draft → await_approval → human_gate → finalise. Conditional edges send a case to `needs_human` when the LLM failed, injection is suspected, it's an exact duplicate, the facts don't verify, the bank is down, or the draft fails. Both waiting states lead to `human_gate`, which pauses with `interrupt()`.
- **Why:** A complaint can wait days for an analyst. A checkpointed graph pauses with all its state saved, and resumes exactly where it stopped, even after a restart.
- **Key concepts:**
  - *interrupt / Command(resume=...):* the graph stops and hands control to a person; their decision is the value `interrupt()` returns.
  - *Thread id = case id:* one checkpoint history per case.
  - *Pause in its own node:* LangGraph re-runs the paused node from the top on resume, and a node's update isn't saved until it finishes, so the status is set one node *before* the pause.
  - *Dependency injection:* the graph gets bank, ml, LLM, retrieval store and a `record` callback, so tests run it with fakes and an in-memory checkpointer.

### `services/gateway-api/` (new uv project: `pyproject.toml`, `uv.lock`)
- **What:** The FastAPI gateway. It imports `riq_pipeline` as an editable path dependency.

### `sql/schema.sql` and `app/migrate.py`
- **What:** Tables `riq.cases`, `riq.audit_log` and `riq.idempotency_keys`, the `riq_graph` schema for LangGraph's checkpoint tables, and the `riq_app` role with minimal grants. `uv run python -m app.migrate` runs on the host as admin and is safe to repeat.
- **Why:** The running service should never have more rights than it needs.
- **Key concepts:** *Least privilege* (the gateway can't alter tables); *append-only audit log* (the app role has INSERT and SELECT but no UPDATE, DELETE or TRUNCATE, and a test proves it); *only redacted text is stored*, including in the checkpoints (another test searches every table for the raw name).

### `app/config.py`
- **What:** Settings from env vars. It checks that `JWT_SECRET` is long enough and that password hashes really are argon2.

### `app/auth.py` and `app/hash_password.py`
- **What:** The bank side uses an `X-API-Key` compared with `hmac.compare_digest`. The console side logs in with username and password (argon2 hashes from env) and gets an HS256 JWT valid for 60 minutes, with roles analyst and manager. `hash_password` prompts for a password and prints its hash.
- **Key concepts:** *constant-time comparison* (stops timing attacks on keys and usernames); *dummy hash for unknown users* (a login takes the same time whether or not the user exists); *never store passwords* (only hashes, from env).

### `app/db.py`
- **What:** `CaseRepo`. It creates a case and its idempotency key in one transaction, `record()` applies the pipeline's changes and writes one audit row (before/after of only what changed), and it also handles reads, lists and earlier cases for dedup.
- **Key concepts:** *Idempotency keys* (a retried request returns the same case, while the same key with a different body gets 409); *SELECT … FOR UPDATE* (two updates to one case can't interleave); *JSONB* for structured case data.

### `app/runner.py`
- **What:** `Pipeline.start()` runs the graph as a FastAPI background task and turns any crash into `needs_human`. `Pipeline.decide()` resumes the paused graph with an analyst's decision, and a crashed run can still be escalated.

### `app/models.py`, `app/main.py`, `app/server.py`
- **What:** Request and response models and the endpoints: `POST /v1/complaints` (202 + case id), `GET /v1/cases[/{id}]`, `POST /v1/cases/{id}/approve | edit | escalate`, `POST /v1/auth/login`, `GET /health`. Rate limits come from slowapi. An edited reply goes through the same guardrails as an LLM draft.
- **Key concepts:** *202 Accepted + background task* (the bank isn't kept waiting for LLM calls); *`extra="forbid"`* (a caller can't sneak in fields like `refund`).

### `tests/conftest.py`, `tests/test_api.py`
- **What:** 21 tests against a throwaway `resolveiq_test` database with a separate test role, using fakes for the bank, ml-service and the LLM. They cover the happy path, idempotency, auth, rate limits, routing to needs_human, approve/edit/escalate, resuming after a restart, the append-only audit log, and the "no raw PII anywhere" check.

### `services/ml-service/Dockerfile`, `services/gateway-api/Dockerfile`, `.dockerignore`, `docker-compose.yml`
- **What:** Two new images, built from the repo root so they get `config/` and the sibling service. ml-service installs CPU-only torch (same version as the lock) instead of the 5 GB CUDA build. Compose adds both services on 127.0.0.1, mounts the model artifacts read-only, and caches Hugging Face models in a volume.
- **Key concepts:** *build context* (what Docker can see; `.dockerignore` keeps `.env`, data and artifacts out of images); *health checks + depends_on* (the gateway starts only after db, mock bank and ml-service are healthy); *non-root user* in every image.

### Fixes found by the live end-to-end run (Session 4)
- **Bank text is personal data too.** Verify copied the bank's transaction description ("UPI paid to someone@oksbi") into its facts, which are stored, audited and checkpointed. The complaint text was redacted, but this third-party UPI ID wasn't. `verify._safe()` now redacts bank descriptions. The gateway's fake bank uses a real-looking UPI ID so the "no raw PII anywhere" test covers it; the test was confirmed to fail on the old code.
- **uv's cache was baked into the images** (1.6 GB in ml-service). `UV_NO_CACHE=1` in the Dockerfiles: ml-service 5.03 → 2.87 GB, gateway 1.37 → 0.87 GB.
- **Shell pitfall:** `cmd <<EOF 3<&0` makes fd 3 a copy of the heredoc, not of the pipe, so a password piped that way arrives empty. Pass secrets on stdin to a script *file*, and assert their length before using them.

---

## 2026-11-29 · Stage 4 Session 5: React analyst console (`frontend/`)

- **`package.json`, `tsconfig.json`, `index.html`, `vite.config.ts`, `.gitignore`:** Vite + React 19 + TypeScript 5.9 (7.x isn't supported by openapi-typescript yet) + Tailwind 4. The dev server proxies `/v1` to the gateway, and proxies `/intake/complaints` to `/v1/complaints` while adding `X-API-Key` in Node. *Key concept:* a secret read without the `VITE_` prefix never reaches the browser bundle.
- **`openapi.json`, `src/api/schema.d.ts`:** the gateway's OpenAPI schema (`app.export_openapi`) and TypeScript types generated from it (`npm run api:types`). A gateway change then shows up as a type error.
- **`src/api/client.ts`:** a small typed `fetch` client. Money stays a string, and 401 logs you out.
- **`src/auth.tsx`:** login state (JWT in memory + sessionStorage, dropped on expiry or 401) and `RequireAuth`, which redirects to /login and back.
- **`src/components/ui.tsx`, `src/components/FactsTable.tsx`:** status badge, cards, text helpers, and the verified-facts table that shows server-computed amounts as given and never calculates.
- **`src/pages/*.tsx`, `src/App.tsx`, `src/main.tsx`, `src/index.css`:** the Login, Cases, Case detail and File-a-complaint pages, plus routing. One Idempotency-Key is kept per complaint until it succeeds, so a retry never makes two cases.
- **`src/test/*`:** 9 vitest + Testing Library tests: amounts shown as given, no number conversion anywhere in the source, the login redirect, approve buttons disabled while pending, guardrail errors on edit, and intake headers (an Idempotency-Key, no API key, the same key on retry).
- **`scripts/check-bundle.mjs`:** fails if any secret from `.env` appears in `dist/`. It was confirmed to fail when a key is planted.

---

## 2026-11-29 · Stage 4 Session 6: the gate check

- **`scripts/stage4_gate.sh`:** builds a fresh, throwaway copy of the whole stack as its own compose project (`resolveiq-gate`), seeds the mock bank, migrates the `riq` schema, indexes the RBI clauses and runs the checks three times: with the normal Groq models, with `GROQ_MODEL` set to a model that does not exist, and with both models set that way. Then it restarts the gateway normally so you can record the console. `scripts/stage4_gate.sh down` deletes the gate stack. *Key concepts:* a *compose project name* (`-p`) gives a stack its own containers, network and volumes, so `down -v` on the gate can never delete the normal stack's cases; *shell variables override `.env`* in compose, which is how the gate forces a model failure and uses a one-off analyst password without editing `.env`; *a missing model name* is a real failure (Groq rejects it) that costs no tokens.
- **`scripts/stage4_gate.py`:** files complaints through the real API and prints PASS/FAIL for each gate check: idempotency, PII redaction, category, Verify's facts, refund and compensation against `bank_eval.answer_key`, the draft's citation and amounts, approval and the audit trail, prompt injection, and the two LLM-failure paths. Only this script reads the answer key (with the admin `DATABASE_URL`). *Key concepts:* an end-to-end check grades the system against an answer key it cannot see; amounts are compared as `Decimal`, never floats; each extra case uses a different customer, so the de-duplication rule cannot make a check pass for the wrong reason.
- **`docker-compose.gate.yml`:** an override file used only by the gate. It points the gate stack at the normal stack's model-cache volume so the models are not downloaded again. *Key concept:* compose merges `-f` files in order, so a small override can change one thing without copying the whole file.

---

## 2026-11-29 · Stage 5 Session 2: the golden set (`eval/`)

- **`eval/pyproject.toml`:** a new uv project (`riq-eval`) for evaluation code. It uses no packages the repo didn't already have (psycopg, pydantic, python-dotenv, pytest). Session 4 will add `riq_pipeline` as a path dependency so the scorecard can run the real graph.
- **`eval/riq_eval/golden_schema.py`:** the Pydantic shape of one golden row: the complaint (customer, optional API ref, filing time, text) plus `expected` (status, RBI category, bank at fault, refund, compensation, delay, clause, dedup result, PII values, forbidden amounts). Validators reject impossible labels, such as a bank-fault case without a refund. *Key concepts:* `None` means "not judged", which is different from "should be empty"; `extra="forbid"` catches typos in field names.
- **`eval/riq_eval/bank_snapshot.py`:** reads customers, accounts, transactions and the answer key from the seeded mock bank, using the admin `DATABASE_URL`. *Key concept:* only the evaluation side can read `bank_eval`, so the system under test never sees the answers.
- **`eval/riq_eval/templates.py`:** complaint wording in English, Hinglish and Telugu-English for every mistake type, plus not-the-bank's-fault, vague, injection and re-filed-on-another-channel wording. It also formats amounts and dates in Indian styles (`1,23,456.78`). *Key concept:* the template only picks the words. The numbers come from the bank and the label comes from the answer key, so wording can never change the right answer.
- **`eval/riq_eval/build_golden.py`:** builds the 300 rows (all 188 planted mistakes once, plus 112 tricky cases), assigns ids in filing order, marks the fixed 30-row `llm_subset`, and `--check` re-derives every label from the bank. *Key concepts:* labels come from code, never from an LLM (an LLM-made label would grade the LLM against itself); determinism (a fixed seed makes the same file every time, so a changed score means the system changed, not the test); hard negatives (one customer with two different mistakes tests that de-duplication doesn't merge them).
- **`eval/golden/golden.jsonl`, `README.md`, `HANDCHECK.md`:** the set itself, how it was built and the labelling decisions, and a 50-row sheet for checking by hand.
- **`eval/tests/test_golden.py`:** schema rules, Indian digit grouping, the planned mix and filing order, PII present in the text, and (against the seeded bank) a deterministic rebuild plus a check that catches a tampered amount.
- **Lesson:** the first build failed its own check. Some templates never mention the payee, but the payee's UPI ID was still listed as PII the redactor should remove. Checking labels against the text, not just against the bank, caught it.

---

## 2026-11-29 · Stage 5 Session 3: de-dup tuning tools (`eval/`)

- **`eval/pyproject.toml` (change):** `riq-pipeline` added as an editable path dependency (like the gateway), so evaluation redacts and embeds text with the production code instead of a copy of it.
- **`eval/riq_eval/dedup_pairs.py`:** builds 200 pairs: 75 re-filings of one planted mistake (other wording, channel or language), 75 hard negatives (one customer, two different problems), and 50 real CFPB pairs (same company + ZIP + product within 7 days), picked across similarity bands. *Key concepts:* *hard negatives* (easy negatives make any threshold look good); *stratified sampling by score band* (so the labelled pairs aren't all obvious yes or obvious no); *production parity* (pairs go through the same redact → embed path as the live dedup step).
- **`eval/riq_eval/dedup_label.py`:** a terminal labeller that shows pairs in a fixed shuffled order, without the intended label, the score or the source, and saves every answer straight away to `pairs_labelled.csv` (the latest answer wins). *Key concept:* *blind labelling*. If the labeller saw the score, their labels would drift towards it, and the threshold would be tuned to agree with itself.
- **`eval/riq_eval/dedup_tune.py`:** sweeps thresholds, picks the lowest one with precision ≥ 0.90, and reports recall, a bootstrap 95% CI, results by pair kind and the closest misses. *Key concepts:* *precision vs recall trade-off* (a false "possible duplicate" wastes an analyst's time; a missed one just means a second case); *bootstrap* (resample the pairs 2,000 times to see how much precision could move with a different sample of 200); *optimism* from tuning and measuring on the same data.
- **`eval/dedup/README.md`, `pairs.jsonl`:** how to label and tune, and the pairs themselves.
- **`eval/tests/test_dedup_tuning.py`:** the pair mix, no txn refs in any pair, the labeller (bad keys, skip, quit, latest wins, nothing leaked on screen), and the confusion, choice, bootstrap and report maths.
- **Lesson (preview with the builder's own labels, not the real result):** at the provisional 0.85, almost no re-filings are flagged (recall about 1%). Retold complaints score 0.6–0.8 with MiniLM, so a precision-0.9 threshold sits much lower, and cross-language re-filings are never caught. Measuring before choosing a number matters.

---

## 2026-11-29 · Stage 5 Session 4: scorecard and LLM answer cache (`eval/`)

- **`eval/riq_eval/llm_cache.py`:** a `StructuredLLM` that answers from `eval/cache/llm_answers.jsonl`, keyed by a SHA-256 of model + prompt (system text + JSON schema) + input. `replay` makes no calls; `fill` calls only the main model and stops cleanly on a daily-limit error. Kinds of answer a run doesn't score (drafts, for now) are refused without a call. *Key concepts:* *content-addressed cache* (the key is a hash of everything that could change the answer, so a stale answer can't be replayed for a new prompt); *the same model for every cached answer* (no silent fallback answers mixed in); *no complaint text in the cache*, only hashes and validated answers.
- **`eval/riq_eval/scorecard.py`:** runs every golden complaint through the real LangGraph graph in filing order (real redaction, mock bank, classifier, embeddings and retrieval), with an in-memory case list standing in for the database so de-duplication sees earlier complaints. It reports category accuracy and macro-F1, routing, mistakes caught, exact amounts, false blame, vague complaints acted on, duplicates, injections, PII, the right clause, the second-opinion rate and latency, overall and by group. *Key concepts:* *dependency injection* (the scorecard swaps the database and LLM for its own and keeps the rest real); *an invalid run is labelled, not hidden* (any cache miss means those cases took the "LLM unavailable" path); *routing is scored before drafting*, so Session 4 doesn't depend on draft quality.
- **`eval/tests/test_scorecard.py`:** cache behaviour (miss, fill then replay, the key changing with prompt/schema/model/input, refused kinds, the daily limit, failures not cached), the metric maths on hand-made outcomes, and a 3-case end-to-end run against the stack.
- **`eval/README.md`:** every eval command, and whether it needs Groq.
- **Findings so far (no LLM used):**
  - 288 of the 300 golden complaints trigger the LLM second opinion. The US-trained classifier is rarely confident on Indian complaints, so the "no-LLM scorecard on every push" idea needs the cache.
  - The first replay run found 17 Aadhaar numbers left after redaction. That was the test data's fault: random 12-digit numbers lack the Verhoeff check digit that real Aadhaar numbers have, and the redactor checks it. The golden set now makes checksum-valid numbers (`fake_aadhaar`), and redaction leaves 0 PII values.

---

## 2026-11-30 · Stage 5 Session 6: CI (overnight, unattended)

- **`ruff.toml`:** one lint config for every Python project (pyflakes, pycodestyle, import order, bugbear, pyupgrade; long lines allowed). The autofixes were import order and `datetime.UTC`. Two hand fixes: a lambda that captured a loop variable (`verify.py`) and unused loop variables. *Key concept:* *late binding*. A lambda made in a loop sees the loop variable's value when it is called, not when it was made; `lambda txns=txns: txns` freezes it.
- **`scripts/publish_model.sh` / `scripts/fetch_model.sh` / `config/classifier_model.sha256`:** the registered classifier is packed reproducibly (sorted names, fixed mtime and owner, `gzip -n`), published as the `classifier-v2` GitHub Release, and fetched over plain HTTPS with a pinned SHA-256 check. *Key concepts:* *reproducible archives* (the same model gives the same hash); *integrity pinning* (CI refuses a file whose hash doesn't match, even if the download "worked").
- **`scripts/ci_stack.sh`:** starts what the scorecard needs on a bare runner (seed the mock bank, fetch the model, start mock-bank and ml-service with uvicorn, wait for `/health`, index the RBI clauses). There's no Docker build in CI.
- **`eval/riq_eval/compare.py`:** the eval gate. It fails when a metric drops more than its tolerance below the baseline (2 points for rates, 0 for counts of leaks or errors), crosses a floor in `thresholds.yaml`, or comes from an invalid run. It writes a table to the GitHub job summary. *Key concept:* *ratchet*. The baseline only moves when someone commits a new one.
- **`eval/riq_eval/scorecard.py` (change):** `--llm-subset` (the 30 fixed cases), and the baseline now also stores `subset_metrics` so the PR job compares like with like.
- **`.github/workflows/ci.yml`, `llm-eval.yml`:** every push runs lint, a pytest matrix of 6 projects with a pgvector service container, and the frontend. The scorecard job and the PR-only LLM job skip with a notice until the cache, the baseline and the secret exist. *Key concepts:* *service containers*; *path filters* (the LLM job only runs when prompt or pipeline code changed); *fork safety* (secrets are empty on fork PRs, so the job skips instead of failing).
- **`eval/dedup/pairs_labelled.csv`, `eval/dedup/tune_report.md` / `.json`:** your blind labels for the 200 de-dup pairs and the threshold sweep built from them. The sweep picks the lowest cosine threshold whose precision is at least 0.90 (0.81 here) and shows the cost: recall 0.18. Key concepts: a precision floor, the precision/recall trade-off, a bootstrap confidence interval (resample the pairs 1,000 times to see how much precision could move), and why choosing and measuring on the same pairs flatters the numbers.
- **`services/pipeline-worker/riq_pipeline/dedup_facts.py`:** pulls the amount (Rs / Rs. …/- / INR / ₹ / rupees / rupaye, Indian digit grouping), the date (2026-07-17, 17/07/2026, 17th July 2026, July 17, 2026; day first, impossible dates dropped) and identifiers (UPI ID, account, card ending + merchant, loan number, ATM) out of a complaint with regular expressions, including Hinglish and Telugu-English phrasing like "X pe card" or "X lo card". Two complaints match when they share an amount and an identifier, and a date unless one has none. It exists because embeddings miss a complaint retold in other words or another language, while the facts survive the retelling. Key concepts: a hybrid rule (similarity OR facts), extracting before redaction, and storing identifiers only as keyed HMAC hashes, so the database still holds no PII but equal values still compare equal.
- **`services/pipeline-worker/tests/test_dedup_facts.py`:** format tests for every amount, date and identifier style, plus the matching rule and the hybrid `find_duplicates`, including window, reason and order.
- **`eval/riq_eval/dedup_tune.py` (change):** also scores the hybrid rule (a fact match counts as score 1.01, so "cosine ≥ t OR facts" reuses the same sweep) and adds a held-out check: a fixed, stratified 50/50 split where the threshold is chosen on one half and measured on the other. Key concept: choosing and measuring on the same data flatters the numbers; a held-out half shows what to really expect.
- **`eval/riq_eval/build_golden.py` (change, hand-check fix):** a re-filing is only labelled an *exact* duplicate if the original complaint showed its transaction ref (in the API call or the text). Otherwise the pipeline has nothing to match on, so it's a *possible* duplicate. The hand-check caught this on G293; the same rule fixed G230 and G279. `--check` now rejects an exact duplicate whose original hides its ref. Key concept: a label must be reachable from what the system can actually see, or the eval punishes it for something impossible.

---

## 2026-11-30 · Stage 6 groundwork (overnight, branch `feat/stage-6-reliability`)

- **`docs/stages/stage-6.md`:** the Stage 6 plan, with the decisions made overnight (Telegram alongside email, console sender by default, a hand-rolled Redis queue) and the gate's six failure checks.
- **`riq_pipeline/reliability.py`:** `retry()` with exponential backoff and full jitter, `CircuitBreaker` (closed → open → half-open), `call_with_timeout()`, `BreakerLLM` (each model in the Groq → Groq fallback → Ollama chain is skipped while its breaker is open) and `RetryingBank` (retries `BankUnavailable` only). *Key concepts:* *full jitter* (random waits stop many workers from retrying in lockstep); *circuit breaker* (fail fast while a dependency is down, then probe once before trusting it again); *only retry what can heal* (a 404 is an answer, a timeout is a blip).
- **`riq_pipeline/llm.py` (change):** `LLMChain.from_env()` wraps every model in a `BreakerLLM`. **`gateway-api/app/main.py` (change):** the bank client is wrapped in `RetryingBank`.
- **`riq_pipeline/jobqueue.py`:** `JobQueue` (Redis lists and sorted sets: ready, processing with leases, delayed retries, dead-letter) and `Worker`. *Key concepts:* *at-least-once delivery + idempotency = effectively once* (the idempotency key on enqueue, a lease that is reclaimed when a worker dies, and a done marker so a redelivered finished job is skipped); *dead-letter queue* (after the last attempt a job is parked for a human, not retried forever); *LMOVE* hands each job to exactly one worker.
- **`docker-compose.yml` (change):** a `redis` service (127.0.0.1:6379, append-only file so queued jobs survive a restart).
- **`tests/test_reliability.py`, `tests/test_jobqueue.py`:** backoff maths, breaker state changes, the chain skipping an open model, bank retries, and queue idempotency, FIFO, retry → dead-letter → requeue, lease reclaim, and no double processing. They use fakeredis, with one real-Redis test.
- **`services/notification-service/` (new uv project `riq-notify`):** `models.py` (`Notification`, `Delivery`, masking), `senders.py` (`ConsoleSender`, `SmtpEmailSender` for Gmail over STARTTLS, `TelegramSender` using the Bot API, `AllowlistSender`), `notifier.py` (picks senders from `NOTIFY_MODE`, retries transient errors), `send.py` (a CLI to test your credentials) and `tests/test_notify.py` (SMTP and Telegram mocked). *Key concepts:* *safe by default* (console mode unless `NOTIFY_MODE` says otherwise; test mode is allowlisted); *transient vs permanent failures* (retry a 503, don't retry "chat not found"); *secrets stay out of logs* (the Telegram token is in the URL, so exception text from httpx is never logged).

---

## 2026-11-30 · Stage 6: queue end to end, outbox, dead-letter alerts, gate

- **`services/gateway-api/app/worker.py` (new):** the pipeline-worker process (`python -m app.worker`, compose service `pipeline-worker`, same image as the gateway). Each loop takes at most one job from the Redis queue, runs the case, then sends due outbox rows. `dead` / `requeue <id>` list and retry dead-lettered jobs. *Key concepts:* *at-least-once delivery made exactly-once in effect* (lease + done marker + a pipeline that is safe to re-run); *heartbeat* (the worker renews its lease while a slow case runs, so a live worker is never mistaken for a dead one).
- **`services/gateway-api/app/notify.py` (new):** `OutboxSender` sends each pending `riq.outbox` row (customer reply by email; address looked up from the bank at send time, never stored), retries transient failures with growing waits, then dead-letters and alerts. `dead_job_handler` is the queue's `on_dead` hook: the case goes to `needs_human` and `ALERT_EMAIL` gets an email with the case id and error type only. *Key concepts:* *transactional outbox* (the "send this" row is written in the same transaction as the approval, so a crash can't lose it); *SELECT … FOR UPDATE SKIP LOCKED* (two senders never pick the same row); *test-mode allowlist* (a customer address not on `ALLOWED_EMAILS` is recorded as `blocked`, never sent).
- **`app/main.py`, `app/runner.py`, `app/db.py`, `app/config.py`, `sql/schema.sql` (changes):** with `REDIS_URL` set, `POST /v1/complaints` enqueues only `{case_id}` (idempotency key `case:<id>`, re-enqueued on a replayed request if the case never started; falls back to in-process if Redis is down). `Pipeline.run()` raises (so the queue can retry) and is safe to repeat: no checkpoint → start, mid-run checkpoint → resume, paused/finished → leave alone. `record()` writes the outbox row inside the approval's transaction. **Bug fix found by the queue:** de-dup compared a case with *every* other case of the customer; with a queue, a re-filing can exist before the original runs and made the original look like the duplicate. It now compares only with cases filed earlier.
- **`riq_pipeline/reliability.py`, `jobqueue.py`, `bank_client.py` (changes):** `RetryingBank` now sits behind a circuit breaker (`BANK_BREAKER_FAILURES` calls that fail after their retries → bank skipped for `BANK_BREAKER_RESET_S`; "not found" counts as the bank being up). `JobQueue(on_dead=…)` hook, `Worker` lease heartbeat, `BankClient.get_contact()` (reads only the email field).
- **`scripts/stage6_gate.py` / `.sh` (new):** the Stage 6 gate on a throwaway database and Redis queue: Groq down → Ollama, bank down → retries + breaker, failing job → dead letter + alert email, same complaint twice → processed once, real approval → customer email, worker killed → resume. The Groq SDK is aimed at a closed local port, so no request reaches Groq. *Key concept:* *fault injection at the boundary* (break the real client's connection, not a mock of the code under test).
- **`services/gateway-api/tests/test_stage6.py` (new):** the same behaviours with fakeredis and a recording sender (nothing sent).
- **`docs/stages/stage-6-gate.md` (new):** the latest gate table, written by the gate script.
- **Data fix:** the mock bank's planted test customer (id 201) still had an email from an older seed, so the allowlist correctly blocked the first gate email. That one bank row now matches `TEST_CUSTOMER_EMAIL` (DB backed up first, `~/resolveiq-backups/`).
- **Telegram:** optional and disabled; email is the only delivery channel for now.
- **Gate check 7 (`scripts/stage6_gate.py`):** the Stage 4 prompt-injection check, rerun through the queue with a mocked LLM *scripted to obey* the injected order. It is never called: code flags the injection at classify, so the case goes to a human, no amounts change, and approve is refused. *Key concept:* *test the defence against a model that fails* (a well-behaved mock would pass even with no defence).

---

## 2026-11-30 · Stage 7 Session 1: production images (branch `feat/stage-7-k8s`)

- **`docs/stages/stage-7.md`:** the Stage 7 plan and its decisions (kind, small RAM budget, mock LLM in the cluster, one image per codebase).
- **`riq_pipeline/mock_llm.py` + `LLM_PROVIDER=mock`:** an offline model that copies the code-computed facts and clause ids from the prompt into a `Draft`, so the real guardrails still check it; it has no answer for the classifier's second opinion (that path goes to a human). *Key concept:* *test double at the provider boundary*: the whole pipeline runs for real except the one paid, networked call.
- **`app/notifier_service.py` + `WORKER_OUTBOX`:** the outbox sender as its own process (the Kubernetes `notification-service`); the worker can stop sending with `WORKER_OUTBOX=0`. Both touch a heartbeat file each loop. *Key concepts:* *single responsibility per deployment* (scale the worker without sending twice as many emails); *heartbeat liveness* (a process with no HTTP port proves it is alive by touching a file; the probe checks its age).
- **Dockerfiles (gateway, ml-service, mock-bank) rewritten as multi-stage; new `frontend/Dockerfile` + `nginx.conf.template`:** dependencies are resolved in a `build` stage with uv; the runtime stage gets only the venv and the code, runs as uid 10001 (nginx as 101), and has no uv. The ml image can bake in the classifier and the Hugging Face cache (`BAKE_MODELS=1`). The frontend's nginx does what the Vite dev proxy did, adding the bank API key server-side. *Key concepts:* *multi-stage builds* (build tools never ship); *non-root containers*; *immutable images* (models inside the image, so every pod starts the same, with no download).
- **`scripts/k8s_build.sh`:** copies the model and the HF cache into `deploy/build/` (gitignored) and builds `riq-gateway`, `riq-ml`, `riq-mock-bank`, `riq-frontend` (tag `stage7`).

---

## 2026-11-30 · Stage 7 Sessions 2–4: Helm chart, kind, and the items deferred from Stage 6

- **`deploy/helm/resolveiq/` (Helm chart):** Postgres (pgvector, own PVC) and Redis (append-only, own PVC), mock-bank, ml-service, gateway-api, pipeline-worker (+ HPA 1→2 on CPU), notification-service, frontend, an ingress for `riq.localhost`, a ConfigMap with every non-secret setting, and a bootstrap Job (seed the mock bank → migrate → index the RBI clauses). *Key concepts:* *readiness vs liveness* (ready = can serve now, e.g. the DB answers; alive = the process isn't stuck; a liveness check that depends on the DB would restart healthy pods during a DB blip); *startup probe* (ml-service gets 5 minutes to load models before liveness starts); *requests vs limits* (requests reserve room for scheduling, limits cap usage); *HPA* (adds workers when average CPU passes 60 % of the request).
- **`scripts/k8s_up.sh`, `deploy/kind/cluster.yaml`:** one-node kind cluster, ingress-nginx and metrics-server, ingress on `127.0.0.1:8081`. **`scripts/k8s_secret.sh`:** builds the `resolveiq-secrets` Secret from `.env` with `kubectl create --dry-run | apply`, nothing on disk; the cluster's DB passwords and webhook key are generated. *Key concept:* *the secret lives in the cluster, not in the chart*.
- **Lesson from the first install:** on a 3.8 GB WSL VM, compose + the cluster ran out of RAM; probes timed out after 1 s, pods restarted, each restart reloaded torch, and load average hit 88. Fixes: 5 s probe timeouts, later liveness, HPA capped at 2, compose stopped while the cluster runs, more WSL memory. *Key concept:* *restart storms*: aggressive probes on an overloaded node make things worse.
- **`app/webhook.py` (gateway) + `app/webhooks.py` (mock bank):** HMAC-SHA256 signed webhook (`X-RIQ-Signature: t=…,v1=…` over `"<t>.<body>"`), 5-minute replay window, constant-time compare. The approval writes a `bank_webhook` outbox row in the same transaction; the notification-service posts it, retries with growing waits, then dead-letters and alerts. *Key concepts:* *message authentication* (only someone with the key can make a valid signature); *replay protection* (the timestamp is signed, so an old request can't be resent).
- **Status messages + endpoints:** every change of the public status (Registered / In progress / Resolved) writes one `inbox` outbox row in the same transaction; the sender marks it `logged` (the simulated SMS). `GET /v1/complaints/{id}/status` and `GET /v1/customers/{id}/complaints` (bank API key) return only status, dates and messages, never complaint text or amounts. *Key concept:* *a customer-safe projection* (a separate, smaller view of the case for the outside world).
- **`frontend/src/pages/MyComplaints.tsx`:** the "My complaints" page: each complaint's status badge and its message inbox, polling while a case is open. nginx/Vite add the bank key on `/intake/customers/N/complaints`.

---

## 2026-11-30 · Stage 7 Session 5: gate (PASS 7/7)

- **`scripts/stage7_gate.py` / `.sh`:** fingerprints RIQ-10002, stops compose, starts the kind node, installs the chart into an empty namespace, runs the checks through the ingress, uninstalls, stops the node, starts compose, and fingerprints again. Writes `docs/stages/stage-7-gate.md`.
- **Mock LLM second opinion:** the real classifier wasn't sure about the test complaint and asked the LLM; the mock now answers with a keyword rule (UPI → DIGITAL_BANKING, …), so the case reaches a draft.
- **What the gate runs taught (11 runs):**
  - an unquoted `{1,12}` in an nginx regex location crashed the frontend (the build now runs `nginx -t`);
  - Python on Linux doesn't resolve `*.localhost` (the gate calls 127.0.0.1 with a `Host` header);
  - an HPA "pass" that happened before any load proves nothing (the check now starts from 1 replica);
  - `kubectl delete --force` removes the pod object at once, but the container dies a moment later, so it can't prove "killed mid-job". The check now SIGKILLs the worker process from the node, right after it reserves a job.
  - *Key concepts:* *orphaned job* (reserved, never acknowledged; reclaimed when its lease expires: here 64 s after the crash for a 60 s lease); *a test must be able to fail* (several early passes were really timing luck).

---

## 2026-11-30 · Stage 8 Session 1: Python SDK and shadow mode (branch `feat/stage-8-llmops`)

- **`docs/stages/stage-8.md`:** the Stage 8 plan and its decisions (no Groq calls, prompts in versioned files, Langfuse optional, MLflow for quality runs).
- **`sdk/python/` (package `resolveiq`):** a small client for the bank: `complaints.create` (always sends an `Idempotency-Key`), `complaints.status`, `complaints.wait_until`, `customers.complaints`, `webhooks.verify` / `sign`. One dependency (httpx); tests use `httpx.MockTransport` and a signature made by the gateway's own signer. *Key concepts:* *SDK as a contract* (the bank codes against method names, not URLs); *verify the raw body* (re-serialising JSON changes the bytes and breaks the HMAC); *cross-implementation test vector* (a value produced by one implementation and checked by the other).
- **`SHADOW_MODE` (`app/notify.py`):** with `SHADOW_MODE=1` the outbox records customer replies and bank webhooks as `logged` ("shadow mode: not sent") and logs the reply instead of sending it. *Key concept:* *shadow deployment* (run a new prompt or model on real traffic with its output hidden, then compare).

---

## 2026-11-30 · Stage 8 Session 2: prompt versioning

- **`config/prompts/*.md` + `prompts.lock.json`:** each prompt is a file with front matter (`id`, `version`, `used_by`, `variables`, `description`) and its template. The lock stores the SHA-256 of every version ever locked, so it is also the version history. The two prompts moved out of the code render **byte-identical** text, so the eval LLM cache (keyed on the prompt text) still hits.
- **`riq_pipeline/prompts.py`:** loads, renders and checks prompts. `render()` returns a `PromptText`: a normal `str` that also carries `prompt_id` / `prompt_version` / `prompt_sha`, so no call site had to change. `lock_problems()` fails CI when the text changes without a version bump (or a new version isn't locked). *Key concepts:* *prompts are code* (reviewed, versioned, tested); *content hash pinning*; *str subclass as a tagged value*.
- **`riq_pipeline/llm.py`, `mock_llm.py` (changes):** every LLM attempt logs one line with prompt id/version/sha, model, `tokens_in` / `tokens_out` (from Groq's `usage` or Ollama's counts; estimated from length when the provider gives none, flagged `tokens_estimated`), latency and outcome. **`draft.py` / `classify.py`:** the draft stores `prompt` ("draft_reply@v1") and `usage`; the classification stores `second_opinion_prompt`. So every case shows which prompt version wrote it.
- **`riq_pipeline/tracing.py`:** optional Langfuse export (`LANGFUSE_ENABLED=1`, keys, `uv add langfuse`). Off by default, never breaks a case, and untested without an account.
- **CI:** `config/prompts/**` added to the `llm-eval` path filter; the lock test runs in the normal test job. **`scripts/prompt_change_triggers.py`:** reads the workflows' `pull_request` path filters and says which would run for a set of changed files. *Key concept:* *path-filtered CI* (the expensive LLM eval runs only when prompts or pipeline code change).

---

## 2026-11-30 · Stage 8 Session 3: quality tracking in MLflow

- **`ml_service/quality.py`:** logs each evaluation report (scorecard now; LLM-as-judge and RAGAS reports in the same format later) as a run in the MLflow experiment `riq-quality`: metrics, prompt versions and git commit as params, the report as an artifact. `history` lists runs. Each run is compared with the latest earlier comparable run (same source, same LLM mode, valid). A regression tags the run, writes an alert file and exits 3. *Key concepts:* *experiment tracking* (every run's numbers kept side by side, so a trend is visible); *like-for-like comparison* (a mock run never alerts against a real one); *alert by exit code* (any scheduler or CI fails loudly without extra services).
- **`config/quality_rules.yaml`:** the tolerances and metric directions, now shared by the CI eval gate (`compare.py`) and the tracker, so they can't drift apart.
- **`riq_eval/scorecard.py` (change):** `--mock-llm` runs the golden set offline with the mock model (plumbing checks only: never a baseline, refused by `compare.py`); reports now carry `llm` and `prompts` (versions).
- **`scripts/quality_track.sh`:** score, then log to MLflow in one command.
- **Not built yet:** the RAGAS and LLM-as-judge runners. Both need live LLM calls, so they're queued for the overnight Groq job; the tracker already accepts their reports (`--source judge|ragas`).

---

## 2026-11-30 · Stage 8 Session 4: governance

- **`docs/governance/`:** model card for the classifier (registered v2: TF-IDF + logistic regression, test macro-F1 0.684, accuracy 0.872, read from the MLflow registry), model + prompt card for the LLMs, data and PII handling, audit trail, human-in-the-loop policy, and a risk register where every control names the test that proves it. *Key concepts:* *model card* (what a model is for, how it was measured, where it fails); *risk register* (likelihood × impact, with a control and evidence for each risk); *human-in-the-loop* (people decide, the model drafts).
- **`scripts/check_governance.py` + `tests/test_governance.py`:** reads facts from the code (prompt versions, `redact.ENTITIES`, every audit action written, roles, decision endpoints, env flags, the confidence threshold, the deployed classifier version) and fails when a document disagrees. A second test edits a copy of the docs and proves the check catches the drift. Writing the check found a real mistake straight away: the audit-trail draft listed `approve` / `edit` / `escalate`, but the code records `approved` / `edited_and_approved` / `escalated`. *Key concept:* *docs as tested artifacts* (documentation that can't silently go stale).

---

## 2026-11-30 · Stage 8 Session 5: gate (PASS 7/7)

- **`scripts/stage8_gate.py` / `.sh`:** runs next to the live compose stack without disturbing it. A throwaway database (`resolveiq_gate8`) and app role, this branch's gateway and notification-service started with uvicorn on port 8018, mock LLM, `SHADOW_MODE=1`. Then: the SDK end to end; the prompt version on the case, the audit row and the log line; a real prompt edit committed in a scratch git worktree (the unversioned edit fails the lock, the bumped one triggers `llm-eval`); an offline scorecard logged twice to a scratch MLflow store; a 15-point drop that raises the alert; the governance check; and RIQ-10002 fingerprinted before and after. The database, role and worktree are removed afterwards. *Key concepts:* *isolation without stopping production* (separate database and port, shared read-only services); *testing the alarm by pulling it* (a deliberate drop must fire the alert, or the alert is untested).

---

## 2026-11-30 · Stage 8 Session 6: leftovers (promotion gate, Prefect recall@5, languages, Hugging Face)

- **`ml_service/promotion.py` + `config/promotion_rules.yaml`:** a new classifier version gets the MLflow alias `champion` only if its test macro-F1 beats the champion's AND no category's F1 falls by more than 3 points. Every verdict is written to the version as tags (`promotion`, `promotion_reasons`, `compared_with`), so the registry doubles as the audit trail; `check` exits 4 on a rejection so CI fails. `train.py` now logs per-category F1 (`test_f1.<label>`) for it. *Key concepts:* *champion/challenger* (the new model must win against the one in service, not just score well); *macro-F1 hides collapses* (an average can rise while one small category falls apart, so each category gets its own floor); *registry aliases* (the server loads "champion", and moving the alias is the deploy).
- **`pipelines/rbi_retrieval_flow.py`:** a Prefect 3 flow (local, ephemeral API, no Prefect Cloud) with six tasks: load clauses → embed via ml-service → optional re-index of `riq.rbi_chunks` → load golden cases that name their clause → run the real `retrieve()` over an in-memory store → log recall@5, MRR and per-language recall to MLflow (`riq-retrieval`), flagging a drop beyond the shared 2-point tolerance (exit 3). If ml-service is down it still runs on BM25 and records the mode, so only like-for-like runs are compared. *Key concepts:* *orchestration* (retries, task states and logs for free); *recall@k* (did the right clause make the top k?) and *MRR* (how high it ranked); *measuring a stage in isolation* (the expected category is passed in, so a classifier miss doesn't count against retrieval). First result: recall@5 1.000, MRR 0.994 on 83 cases. That's easy because the rule filter leaves few candidates; it becomes a real test once more circulars are indexed.
- **`tests/test_multilingual.py` + `signals.py` (change):** every Hinglish and Telugu-English golden case goes through `classify()` (classifier down, and classifier confidently wrong) with the mock LLM, plus fact extraction (amount, date, refs) and a check that PII is redacted before the LLM sees the text. Writing it found a real gap: 7 of 15 Telugu-English cases lost their mistake type because the keyword rules didn't know "raaledu" (didn't come), "cash raaledu" or "rendu sarlu" (two times). Those terms were added, and now 15/15 match in both languages. Native Telugu script still gets the category from "UPI" but no mistake type (the rules are Latin-script), so it goes to the LLM or a human; a test pins that behaviour. *Key concept:* *fairness across languages* (a test per language, so a regional customer isn't quietly served worse).
- **`scripts/publish_hf.py` / `.sh`:** stages the registered classifier (with its SHA-256 pin) and `golden.jsonl` with Hub model and dataset cards (YAML front matter; the model card reuses `docs/governance/model-card-classifier.md`), then uploads with `huggingface_hub` (already in ml-service via sentence-transformers, so no new dependency). `--dry-run` stages without network. `HF_TOKEN` added to `.env.example`.
- **`scripts/gate8_promotion_demo.py`:** gate helper. It registers three versions on a scratch registry (baseline, better, better macro-F1 but one collapsed category) and runs the real CLI on each.
- **New dependency:** `prefect` and `mlflow-skinny` in `pipelines/` (asked for in this session); `riq-pipeline` is linked as a local editable path so the flow runs the same retrieval code as the worker.

---

## 2026-11-30 · Stage 9 Session 1: metrics and JSON logs (branch `feat/stage-9-ops`)

- **`docs/stages/stage-9.md`:** the Stage 9 plan: decisions table and five sessions ending in a gate.
- **`riq_pipeline/metrics.py` (+ identical copy `ml_service/metrics.py`):** a small Prometheus exporter written by hand instead of adding `prometheus-client`. Counters (only go up: requests, tokens, fallbacks), gauges (a value now: queue depth, breaker state; a gauge can read its value from a callback at scrape time) and histograms (latency buckets, so Prometheus can compute p95). `render()` writes the text format; `serve(port)` runs a tiny HTTP server for processes without an API; `Cached` keeps an expensive read (SQL, Redis) for 15 s so scrapes don't hammer the DB. *Key concepts:* *pull-based monitoring* (Prometheus scrapes `/metrics`, the app keeps no state about who is watching); *the four golden signals* (rate, errors, latency, saturation); *label cardinality* (label by route template `/v1/cases/{case_id}`, never by the raw id, or every case becomes a new time series).
- **`riq_pipeline/logjson.py` (+ copy in ml-service):** one JSON object per log line with `ts`, `level`, `service`, `logger` and `correlation_id`. The correlation id is the case id, held in a context variable so it follows the work without being passed around; the worker sets it per job, the outbox per row, the gateway per request (and returns it as `X-Correlation-ID`). Messages that are already `json.dumps({...})` are merged, not double-encoded. *Key concepts:* *structured logging* (logs you can query with `jq` instead of grep); *correlation id* (one id to follow a complaint across gateway, worker and notifier).
- **`app/observability.py`:** gateway middleware (requests by route/status, latency) and `/metrics`, plus the ops gauges the alerts use: queue depth by state, dead-letter size (Redis jobs and dead outbox rows), open cases, RBI deadline breaches (open > 30 days) and at-risk cases (25–30 days), the oldest open case's age. One SQL query and one Redis call per 15 s.
- **Instrumented:** `llm.py` (latency per model/outcome, tokens in/out, fallbacks, all-models-failed), `reliability.py` (circuit-breaker state 0/1/2 and opens), `jobqueue.py` (jobs by outcome, job duration, dead-lettered), `notify.py` (outbox deliveries by kind/status, alert emails), ml-service (requests, latency, predictions by category).
- **`app/alert_webhook.py`:** turns an Alertmanager webhook into one email to `ALERT_EMAIL` through riq_notify, so the test-mode allowlist still applies. Needs `Authorization: Bearer $ALERT_WEBHOOK_TOKEN`; no token configured means every call is refused. Served on `POST /alerts` by the worker (compose) and the notification-service (Kubernetes).
- **Tests:** `pipeline-worker/tests/test_metrics.py` (format, callbacks, server, copies in sync, LLM/breaker/job metrics, correlation id in the worker), `gateway-api/tests/test_stage9.py` (`/metrics`, `X-Correlation-ID`, dead letter + RBI breach gauges with back-dated cases, the webhook's auth and allowlist), one ml-service `/metrics` test.

---

## 2026-11-30 · Stage 9 Session 2: Prometheus, Alertmanager, Grafana

- **`docker-compose.yml` (`monitoring` profile):** Prometheus v3.5.0, Alertmanager v0.28.1 and Grafana OSS 12.1.1, off unless you pass `--profile monitoring`. Memory limits (256 / 64 / 256 MB), 7-day / 512 MB metric retention, every port bound to 127.0.0.1. The worker now serves `/metrics` and `/alerts` on 9101 inside the compose network. *Key concept:* *compose profiles* (optional services in the same file that a plain `docker compose up` ignores).
- **`deploy/monitoring/prometheus.yml` + `targets/`:** scrape config. Targets come from files (`file_sd_configs`), so the same config scrapes the compose services (`targets/compose`) or services started on the host (`targets/host`, used by the gate) by swapping one mounted folder. *Key concept:* *service discovery from files*.
- **`deploy/monitoring/rules/resolveiq.rules.yml`:** nine alert rules: dead-letter not empty (immediately), queue backlog (> 20 for 10 min), 5xx rate > 5 % for 5 min, a service not answering, LLM fallback spike (> 5 in 15 min), every model failing, a circuit breaker open for 2 min, RBI deadline breached, RBI deadline at risk. Each names a runbook. *Key concepts:* *`for:`* (how long a condition must hold before it alerts: avoids paging on a blip); *severity labels* (critical = act now, warning = look today); *symptom-based alerting* (alert on what users feel, such as a stuck case, not on CPU).
- **`deploy/monitoring/tests/resolveiq.rules.test.yml`:** promtool unit tests: synthetic time series in, expected alerts out (e.g. the dead-letter alert fires at the first non-zero sample, the backlog alert only after 10 minutes). *Key concept:* *testing alerts like code*.
- **`deploy/monitoring/alertmanager.yml`:** groups alerts by name, waits 10 s to batch, repeats every 4 h, sends "resolved" too, and suppresses "at risk" while "breached" fires (an *inhibit rule*). The receiver is ResolveIQ's own webhook; its URL and bearer token are written to files by the container's entrypoint because Alertmanager can't read env vars.
- **`deploy/monitoring/grafana/`:** provisioning (Prometheus data source with a fixed uid, a file dashboard provider) and `build_dashboard.py`, which writes `dashboards/resolveiq.json`: 15 panels in four rows (service health, pipeline, LLM, RBI deadlines). *Key concept:* *dashboards as code* (provisioned from the repo, not clicked together, so they're reviewed and can't drift).

---

## 2026-11-30 · Stage 9 Session 3: backups and the restore drill

- **`scripts/backup/pg_backup.sh`:** one backup. `pg_dump --format=custom` (compressed, restorable table by table) to a temporary name, `pg_restore --list` to prove the archive is readable, rename, write a `.sha256`, then delete dumps older than `BACKUP_RETENTION_DAYS` (7), never the newest, and only after the new one succeeded. POSIX `sh`, so it runs unchanged in the Postgres image everywhere. *Key concepts:* *atomic rename* (a half-written file never looks like a backup); *retention* (keep enough history to recover from a mistake noticed late, not unlimited disk).
- **`scripts/backup_db.sh`:** runs that script from the host in a throwaway container of the database's own image (`pgvector/pgvector:pg17`), so `pg_dump` matches the server version and nothing new is installed. Includes the crontab line for a host schedule. First run: 29 MB in 7 s.
- **`scripts/backup/nightly.sh` + compose `db-backup` (`backup` profile):** wakes every 5 minutes and backs up once a day in `BACKUP_HOUR_UTC`; a failure retries on the next wake-up.
- **`scripts/restore_drill.sh`:** restores the latest dump into a throwaway database on the same server, checks the checksum, compares RIQ-10002 (case row + audit trail) with the live DB, checks every archived table came back, prints row counts next to live, the restore time and the backup's age, then drops the database (also on failure). First run: restore in 12 s, RIQ-10002 identical, 15/15 tables. *Key concepts:* *a backup isn't real until it's been restored*; *RPO* (recovery point objective: how much data you can lose = time since the last backup) and *RTO* (recovery time objective: how long the restore takes).
- **Helm `templates/backup-cronjob.yaml`:** a CronJob at 02:00 Asia/Kolkata (`timeZone` field) running the same script from a ConfigMap (`files/pg_backup.sh`, a copy kept identical by a test), onto a PVC marked `helm.sh/resource-policy: keep` so `helm uninstall` doesn't delete the backups. `concurrencyPolicy: Forbid`, a 30-minute deadline, runs as the image's postgres user, no capabilities. Also: Prometheus scrape annotations on the gateway, worker, notifier and ml-service pods, a `notification-service` Service on 9102 for Alertmanager, and `ALERT_WEBHOOK_TOKEN` in `k8s_secret.sh`. Chart version 0.9.0. *Key concept:* *CronJob* (Kubernetes' scheduler for run-to-completion jobs).

---

## 2026-11-30 · Stage 9 Session 4: runbooks and SLOs

- **`docs/runbooks/dead-letter.md`, `groq-outage.md`, `db-restore.md`:** what to do when an alert fires: confirm (which dashboard panel, which log query), find the cause (a table from error text to action), fix, retry, close. Every alert rule links to one. The restore runbook renames the damaged database instead of dropping it, so a wrong restore can be undone. *Key concepts:* *runbook* (the steps written down while calm, so nobody improvises at 2 a.m.); *postmortem* (what happened, impact, what to change; blameless).
- **`docs/ops/slos.md`:** six targets with the PromQL that measures each: intake availability 99.5 %, intake p95 < 1 s, pipeline run < 5 min for 95 %, dead-letter list empty, no RBI breach, a fresh verified backup and a monthly restore drill. *Key concepts:* *SLO* (a target for what users feel), *error budget* (the failures the target still allows; once spent, reliability work comes first), *SLI* (the metric behind the SLO).

---

## 2026-11-30 · Stage 9 Session 5: gate (PASS 9/9)

- **`scripts/stage9_gate.py` / `.sh`:** builds a complete monitored copy of the system next to the live one without touching it: a throwaway database and Redis DB 9, this branch's four services started locally on their own ports, and Prometheus + Alertmanager + Grafana started from the compose `monitoring` profile as a separate compose project (`-p riq-gate9`) that scrapes the host through `host.docker.internal`. Then it files three complaints, checks each service's `/metrics` and that Prometheus sees 4/4 targets, asks Grafana (through its own data-source proxy) whether each dashboard panel has data, plants a job for a case that doesn't exist so it dead-letters, and waits for the email to go out through the whole chain (gauge → Prometheus rule → Alertmanager → webhook → riq_notify, allowlisted). After teardown: a real backup with back-dated fake dumps around it (retention), the restore drill, `helm lint` + rendering the CronJob, the promtool rule tests and the RIQ-10002 fingerprint. *Key concepts:* *end-to-end alert test* (an alert that has never fired is an alert you don't know works); *compose project names* (`-p` gives a second, isolated copy of the same services).
- **Result:** 9/9. Dead job to email in 46 s (15 s gauge cache + 15 s scrape + 15 s rule evaluation + 10 s Alertmanager grouping). Backup 29 MB, restore 12 s.

---

## 2026-12-01 · Stage 5 finish: model (c), baseline, Session 5 draft scoring, incident drill (branch `feat/stage-5-finish`)

- **Model (c) result (README, `docs/stages/stage-5.md`):** on the same 500 test rows, Groq zero-shot qwen3.8-27b scores macro-F1 0.718 (TF-IDF 0.718, MiniLM 0.682), RBI macro-F1 0.663 (TF-IDF 0.683), accuracy 0.884, at ~385 tokens per complaint. *What it showed:* a big general LLM with no training only *ties* a small TF-IDF model trained on 52k labelled complaints, and is worse on the categories that matter for routing; it also costs tokens and hits rate limits. So the cheap model classifies and the LLM is a second opinion. *Key concept:* *same-denominator comparison* (all three scored on the same 500 rows, not the LLM on 500 and the others on 11k).
- **`eval/baseline.json`:** the first valid full scorecard (300/300 cases, 0 cache misses), committed on its own. The CI `scorecard` job now runs on every push and compares against it. *Key concept:* *baseline gate* (a drop fails CI even while the score is still above the floor).
- **`eval/thresholds.yaml`:** hard floors/ceilings per metric, set a little below the first measured values (e.g. mistakes caught ≥ 0.95, false blame ≤ 0.02, PII leaks 0, injections to a human 1.0). *Key concept:* *floor vs tolerance* (the tolerance catches a drop from the baseline; the floor catches a slow slide through many small "allowed" drops).
- **`eval/riq_eval/judge.py`:** the LLM-as-judge (gpt-oss-20b, a different model from the drafter so it never grades its own work). `JudgeScore` is a Pydantic 1-5 rubric on five criteria (uses only given facts, cites the right rule, clear next steps, tone, no blame on the customer) with reasons. `ClaimCheck` is RAGAS-style faithfulness: the judge lists the draft's factual claims and marks each supported or not by the FACTS/CLAUSES/complaint; score = supported / all. Built without the `ragas` package (it would add langchain + an OpenAI client: new dependencies not yet approved). Draft and complaint go in as delimited data. *Key concepts:* *LLM-as-judge* (cheap, scalable grading that must be checked against a human before you trust it: the 30-draft calibration is still open); *faithfulness* (does every claim come from the given context, i.e. no hallucination).
- **`eval/riq_eval/scorecard.py --llm`:** lets only the 30 `llm_subset` cases draft (the rest still refuse, so the full run stays cheap), then grades each accepted draft. New subset metrics: drafts passing guardrails, correct rule cited (expected clause in the citations), five judge scores (scaled to 0-1), "every criterion 4+", faithfulness. If drafting hits the daily limit, the drafts already cached are still graded. *Key concept:* *subset evaluation* (a fixed, stratified sample keeps a live-LLM check inside a free tier).
- **`config/quality_rules.yaml` `llm_rate_tolerance` (0.10):** LLM metrics on ~20 drafts get a wider tolerance than deterministic ones (0.02), because one draft moves a share by ~5 points. *Key concept:* *noise-aware thresholds*.
- **`eval/tests/test_judge.py`:** tests the draft metrics, the judge schemas (scores outside 1-5 are rejected), that a `</draft>` inside a draft can't break out of its delimiters, and the wider tolerance.
- **`scripts/stage5_gate.sh`:** the local half of the Stage 5 gate, no Groq tokens: tests, a valid full run passing the gate, two deliberately worse systems that the gate must fail (fewer clauses retrieved; an edited prompt whose answers aren't cached), the subset LLM metrics in the baseline, and model (c) complete. *Key concept:* *testing the test* (a gate that has never failed might not be able to).
- **`scripts/incident_drill.sh` + `docker-compose.drill.yml`:** Stage 9's incident drill on the live stack: Groq made unreachable (the SDK pointed at a closed port by a compose override), then restored, then the worker `SIGKILL`ed mid-case. Checks the human fallback, the fallback metric, recovery, and that the killed case settles exactly once. *Key concepts:* *game day / chaos drill* (break it on purpose, on your schedule); *compose override files* (`-f a.yml -f b.yml` merges b's settings over a's).
- **`docs/ops/postmortem-2026-12-01-incident-drill.md`:** timeline, impact, detection, what went well/wrong, actions. Found: stale compose images after merges, and a 5-minute recovery after a worker crash (the queue lease). *Key concept:* *blameless postmortem* (fix the system, not the person).

### 2026-12-04 · Stage 5 finish, part 2: filling the drafts, recorded judge errors, gate PASS 7/7

- **`eval/riq_eval/llm_cache.py` (per-minute limits):** Groq's free tier also limits tokens *per minute* (qwen: 1,000 output tokens/min; gpt-oss: 8,000 tokens/min), not only per day. A per-minute 429 now waits the "try again in Ns" Groq gives and asks the *same* model again (up to 4 times). *Key concept:* *rate limit vs quota* (a rate limit means "slow down"; a daily quota means "come back tomorrow"; treat them differently).
- **`llm_cache.py` (recorded failures):** for two drafts, Groq rejects gpt-oss's faithfulness answer every time (`json_validate_failed`). At temperature 0 the same input fails the same way, so the judge cache stores the failure and replays it as a judge error. Quota/network errors are never cached. *Key concept:* *deterministic vs transient failures* (cache what will repeat; retry what won't).
- **`scorecard.py`:** rubric and faithfulness are graded separately, so one failing keeps the other; new `faithfulness_graded` count.
- **`scripts/stage5_gate.sh` check 3:** the first "worse pipeline" (`RETRIEVE_TOP_K=1`) only moved a metric by 1.2 points, inside the tolerance, so the gate correctly passed it. Now uses `DEDUP_SIM_THRESHOLD=0.5` (duplicate-flag precision falls to 0.45). *Key concept:* *a regression test must regress* (check that your "bad" input is actually bad).
- **`docs/STAGE5_FINISH_REPORT.md`:** what was done, every number, decisions, and what's left.

## 2026-12-07 · Fresh-clone fixes: deploy/build/ and a repeatable RIQ-10002 (branch `fix/fresh-clone-demo-seed`)

- **`deploy/build/.keep` + `.gitignore`:** the ml-service Dockerfile copies `deploy/build/` (models baked in for Kubernetes), and the folder only existed because `.keep` was meant to be committed. It never was: the Python rule `build/` also matches `deploy/build/`, and the `!deploy/build/.keep` exception can't work, because *git can't re-include a file whose parent folder is excluded*. A fresh clone had no folder, so `docker compose up --build` failed. The fix un-ignores the folder (`!deploy/build/`) and keeps ignoring its contents. *Key concept:* *gitignore negation order* (check with `git check-ignore -v <path>`).
- **`services/gateway-api/app/seed_demo.py`:** recreates demo case RIQ-10002 so it can't be lost with a laptop again (`uv run python -m app.seed_demo`). It files the golden case G021 (customer 33, Rs 16,949.82 UPI debit, payee never credited) through the *real* gateway and pipeline, checks the computed refund, compensation (Rs 700.00 = 7 days × Rs 100) and delay against `bank_eval.answer_key`, and only then approves it as the analyst. On a fresh database it moves the case id sequence so the case gets id 10002. If RIQ-10002 already exists, it only checks it and prints the fingerprint the gates use. "Frozen" comes from the API (approve/edit/escalate refuse an approved case with 409) and the append-only audit log; the script never writes to an existing case. *Key concepts:* *idempotent seed* (safe to run any number of times), *seed through the front door* (use the real API so the data has the shape the app really produces, instead of hand-written rows), and *never let a seed approve what it didn't check*.
- **`services/gateway-api/tests/test_seed_demo.py`:** tests the id planning (fresh database → 10002; already past 10002 → refuse), the checks before and after approval, that a case with wrong amounts, the wrong id or no pinned as-of date is never approved, and the sequence step on a real Postgres test database.

## UI build, part 1: Signature v2, maker-checker, escalation and reports

- **`gateway-api/app/workflow.py`:** who may close a case: over Rs 10,000 needs a maker and a different manager as checker; escalation climbs L1, L2, Nodal, Principal Nodal; a run stuck in processing is flagged. *Key concepts:* *maker-checker (four-eyes)*; *compare-and-set* (apply a change only if the row is still what you read).
- **`gateway-api/app/reports.py`:** dashboard counts, the complaint MIS report and the Quality page, all counted by SQL or Python. *Key concept:* *opening + received - disposed = pending* (a report that must reconcile).
- **`gateway-api/app/assistant.py` + `config/prompts/case_assistant.md`:** a read-only case assistant; code answers the common questions, the model the rest, and an answer with an invented amount is discarded. *Key concept:* *output guardrail*.
- **`gateway-api/tests/test_workflow.py`:** tests for all of the above.
- **`frontend/src/lib/format.ts`:** rupee grouping and dates by rearranging text, so the browser never does money maths.
- **`frontend/src/lib/pipeline.ts`:** turns a case into the seven passed / flagged / stopped steps.
- **`components/Shell.tsx`, `CustomerShell.tsx`:** the staff frame (dark rail) and the customer frame.
- **`components/Hero.tsx`, `Decision.tsx`, `Assistant.tsx`:** the case header with the gold total, the officer's actions, the assistant panel.
- **`pages/CasePrint.tsx`, `Dashboard.tsx`, `Escalations.tsx`, `Mis.tsx`, `Quality.tsx`:** print record, overview, escalation board, MIS report (CSV and print), evaluation results.
- **`frontend/src/test/signature.test.tsx`:** tests for formatting, result states, maker-checker, timeouts and the new pages.

---

## 2026-12-08 · Stage 7 fix: the backup claim never bound

- **Helm `templates/bootstrap-job.yaml`:** now mounts the `postgres-backups` claim read only. kind's storage class is *WaitForFirstConsumer* (a volume is created only when a pod that uses it is scheduled), and the only user was the 02:00 CronJob, so the claim stayed `Pending` and `helm install --wait` timed out although every pod was healthy. *Key concept:* `--wait` waits for volume claims too, not just pods.

---

## 2026-12-08 · UI build, part 2: customer complaint helper (branch `feat/ui-complaint-helper`)

- **`frontend/src/lib/complaint.ts`:** the helper's rules: which evidence each complaint type needs, how each field is checked, and the plain text sent to the existing intake endpoint. The first line uses words the pipeline's keyword hints recognise. *Key concepts:* *untrusted input* (length limits, control characters removed); amounts stay text, so the browser does no money maths.
- **`frontend/src/pages/ComplaintHelper.tsx`:** the `/helper` page: what happened, details, description, preview, then the case ID. No login, no new endpoint, nothing typed is stored or logged. *Key concept:* *idempotency key* (a retry of the same complaint reuses it, an edited one gets a new key).
- **`frontend/src/test/helper.test.tsx`:** rules and page tests: validation, typed HTML stays text, no console output, retry keys.
- **`frontend/src/test/helper.e2e.test.tsx`:** the same page against the running stack; skipped unless `E2E_BASE_URL` is set. It files one test case per run.
- **`docs/screenshots/ui-part2/`:** one screenshot per step, with simulated data.

## RB-IOS 2026 (Ombudsman scheme update)

### `services/pipeline-worker/sql/migrations/001_rbi_chunks_allow_ios_2026.sql`
- **What:** Changes the check rule on `riq.rbi_chunks` so it accepts `IOS_2026`.
- **Why:** RB-IOS 2026 replaced the 2021 scheme on 1 July 2026. `CREATE TABLE IF NOT EXISTS` never changes a table that already exists, so old databases need an `ALTER TABLE`.
- **Key concepts:** *migration* (a numbered, one-time change to a database that already holds data).

### `services/pipeline-worker/riq_pipeline/migrations.py`
- **What:** Runs each file in `sql/migrations/` once and records it in `riq.schema_migrations`. Called by `app.migrate` and by `index_rbi`.
- **Why:** So every database (laptop, CI, Kubernetes) reaches the same shape, without a new dependency such as Alembic.
- **Key concepts:** *ledger table* (remembers what has run); *transaction* (all of it applies or none does); *advisory lock* (two processes starting together can't both run a file).

### `services/pipeline-worker/tests/test_migrations.py`
- **What:** Builds the old table in a throwaway database, migrates it, and checks the new value is accepted, old rows survive and a second run does nothing.
- **Why:** A migration that only works on an empty database is the usual way upgrades break.

### Choosing the Ombudsman scheme (`retrieve.py`)
- **What:** Complaints received before 1 July 2026 (India time) get the 2021 scheme's clauses; later ones get the 2026 scheme's.
- **Why:** Both stay in the corpus, and the draft must never mix them.
- **Key concepts:** *effective date*; *time zones* (18:30 UTC on 30 June is already 1 July in India).

---

## 2026-12-08 · RBI clauses for fee and duplicate-card cases (branch `feat/rbi-ios-2026`)

- **`services/pipeline-worker/riq_pipeline/clause_selection.py`:** names the RBI paragraph for a loan fee, a minimum-balance charge or a card charged twice, from facts the bank gives: loan sanction date and account type. *Why:* these replies could only cite the escalation clause (or a charge-slip rule), because search had nothing better to find. *Key concepts:* *applicability* (a rule can be about the right topic and still not apply, like a rule that starts on 1 October 2024); *safe fallback* (unknown date or type gets the wider rule).
- **`services/pipeline-worker/sql/migrations/002_rbi_chunks_allow_rbc_cards_2025.sql`:** lets `riq.rbi_chunks` hold the two new documents' clauses. *Key concept:* *check constraint* (the database refuses values it doesn't know).
- **`services/pipeline-worker/tests/test_clause_selection.py`:** both sides of 1 October 2024, savings and current accounts, the card case, and that no selected clause carries a date a draft could copy into a reply. *Key concept:* *boundary test* (the day before and the first day).
- **Verbatim quotes:** every new clause in `config/rbi_clauses.yaml` was compared with the PDF word for word. `…` marks text left out.
- **Cards paragraph 85 and the deadline:** `money.resolution_overdue` compares the day the complaint was received plus 30 days with the "as of" date; only then does a duplicate-card reply get paragraph 85. *Key concept:* a rule with two conditions (the bank was at fault *and* took too long) needs both checked in code.

---

## 2026-12-13 · Free public deployment: Render + Vercel (branch `feat/render-deploy`)

- **`Dockerfile.render`:** the whole backend in one image for a 512 MB host. *Why:* the free tier gives one small service. *Key concepts:* *multi-stage build* (scikit-learn is used to convert the model, then left behind); *memory limit* (the kernel kills a container that exceeds it).
- **`render.yaml`:** Render's "Blueprint": the web service, the database, and which values are secrets (`sync: false` = typed into the dashboard, never stored in git). *Key concept:* *infrastructure as code*.
- **`services/pipeline-worker/riq_pipeline/onnx_ml.py`:** embeddings, reranker and classifier without torch or scikit-learn. *Why:* they needed about 300 MB more. *Key concepts:* *ONNX* (a portable model format); *memory mapping* (weights stay in the file and the kernel reads pages as needed); *parity test* (the new code must give the old code's numbers).
- **`services/pipeline-worker/riq_pipeline/redact_engine.py`:** Presidio's recognizers, moved out of `redact.py`. *Why:* importing spaCy cost about 25 s of every cold start at 0.1 CPU. *Key concept:* *lazy import*.
- **`services/pipeline-worker/tests/test_onnx_ml.py`:** the NumPy classifier against scikit-learn on a tiny model.
- **`config/onnx_models.sha256`** and **`scripts/fetch_onnx_models.py`:** download the model files at a fixed version, check each file's fingerprint, and convert the classifier. *Key concept:* *supply-chain pinning*.
- **`services/gateway-api/app/production.py`:** the hosted settings. Safety ones are forced (console notifications, Groq only, demo mode). Database-role passwords are derived from the database password with *HMAC*, so there are fewer secrets to copy.
- **`services/gateway-api/app/bootstrap.py`:** fills an empty database, and does nothing when nothing changed. *Key concepts:* *idempotency* (running twice is safe); *fingerprint* (a hash of the inputs); *advisory lock* (two runs can't overlap).
- **`services/gateway-api/app/render.py`:** starts the container: settings, database, mock bank, API.
- **`services/gateway-api/app/mock_bank.py`:** runs the mock bank in the same process. *Why:* a second Python process costs about 70 MB. Both packages are called `app`, so one is imported with the other set aside.
- **`services/gateway-api/app/outbox_loop.py`:** delivers status messages from a background *thread*, the job the worker does elsewhere.
- **`services/gateway-api/tests/test_render.py`:** forced settings, the daily cap, the second login, seeding twice, and that seeding never skips maker-checker.
- **`config/demo_cases.yaml`:** the six cases the demo starts with, copied from the golden set.
- **`scripts/seed_render.sh`:** the same database setup, run from your terminal.
- **`scripts/render_check.sh`, `render_check.py`, `groq_stub.py`:** run the image with Render's limits and measure memory. *Key concepts:* *cgroup* (how Linux counts a container's memory); *stub* (a stand-in server, so a test spends no API quota); *observer effect* (each `docker exec` used about 60 ms of the container's 100 ms CPU per second, so sampling that way made every timing 2-3 times too slow; one long-running sampler fixed it).
- **Run queue and background seed (`app/runner.py`, `app/main.py`):** production runs two cases at a time, and seeds a new database after the server is listening. *Key concepts:* *bounded concurrency* (a small thread pool with a queue, so waiting cases hold no request thread); *liveness vs readiness* ("the process is up" and "it can serve" are different answers: 200 `starting`, then `ok`).
- **`frontend/vercel.json`:** sends `/v1/*` to Render, so the browser only talks to one origin. *Key concept:* *rewrite* (a server-side proxy).
- **`frontend/api/intake.js`:** a *serverless function* that adds the bank API key, so the key never reaches the browser.
- **`frontend/src/api/wake.ts`** and **`components/WakeBanner.tsx`:** ping the sleeping server until it answers, then send the request once. *Key concept:* *cold start*.
- **`frontend/src/test/intake.test.js`** and **`wake.test.tsx`:** the function, the wake-up, and the demo login box.

---

## 2026-12-27 · HawkXDR guard for the AI calls (branch `feat-hawkxdr-guard`)

- **`services/pipeline-worker/riq_pipeline/hawkxdr.py`:** reads the settings, wraps the model chain so HawkXDR is asked before and after every answer, and reports a few events. *Why:* a second opinion on text that may be an attack, from a system that doesn't share our code. *Key concepts:* *wrapper* (same methods as the chain, so the pipeline doesn't know it is there); *fail closed* (no answer counts as "no"); *defence in depth* (our own guardrails still run).
- **`services/pipeline-worker/riq_pipeline/hawkxdr_client.py`:** the bridge to HawkXDR's SDK. *Why:* the SDK is async and the pipeline is ordinary blocking code. *Key concepts:* *event loop in a background thread* (one place owns the connections, and any thread can ask it a question and wait); *bounded queue* (when HawkXDR hangs, events are dropped instead of filling memory); *lazy import* (loaded only when switched on, because the live server has 512 MB).
- **Three kinds of "allow":** HawkXDR can say "allow" because nothing matched, because its kill switch is on, or because its rule engine failed and it is set to fail open. The last one means nobody checked, so we treat it as a block.
- **`services/pipeline-worker/tests/fake_hawkxdr.py`:** a small web server that behaves like HawkXDR and checks every signature. *Why:* the real SDK runs in the tests, so timeouts, refused keys and dropped connections are real. *Key concepts:* *HMAC signature* (proves who sent the request and that nobody changed it); *nonce* (a number used once, so a copied request can't be replayed).
- **`services/pipeline-worker/tests/test_hawkxdr.py`:** allow, block, down, slow, bad key, broken replies, events and logs. The off-mode test starts a fresh Python process, because modules loaded by other tests would hide a mistake. *Key concept:* *audit hook* (Python reports every connection attempt, so "no network" is measured, not assumed).
- **`services/gateway-api/tests/test_hawkxdr.py`:** the production wiring, the case assistant and login events, without a database.
- **`docs/hawkxdr.md`:** how to turn it on, what is checked, and the limits.
- **Pinned by link, not by git:** the SDK comes from GitHub's archive of one commit, and `uv.lock` holds its fingerprint. *Why:* the Docker build stages have no git. *Key concept:* *supply-chain pinning*.
- **Pseudonyms in login events:** accounts and addresses are hashed with a random key made at start-up. *Key concept:* *pseudonymisation* (equal values stay equal, so failures can be counted, but the value can't be read back).
- **`scripts/hawkxdr_e2e.py`:** one real test against a HawkXDR stack on this laptop, with throwaway credentials that are revoked at the end, also after a failure. *Why:* a fake server only does what we told it to. The real one was sometimes too slow to answer, which no unit test had shown. *Key concepts:* *planted values* (made-up personal data, searched for afterwards on the other side); *comparing hashes* (HawkXDR stores only a hash of each text, so equal hashes show exactly what it received); *least privilege* (its database is read as a restricted role that sees one organization).
