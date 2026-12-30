# AI Lead Intelligence API

A FastAPI service that helps a small interior design firm decide which enquiry to call first. An LLM sorts each enquiry as hot, warm or cold, picks out the budget, property, timing and area, and drafts a reply in the customer's language. Every result is stored in PostgreSQL with its latency and token use, and a dashboard shows the enquiries and the model's performance.

This is a demo: no firm uses it yet.

[Dashboard](https://keabuilder-ai-assessment-demo1leadc.vercel.app/dashboard) (sign-in needed) · [API docs](https://keabuilder-ai-assessment-demo1leadc.vercel.app/docs)

![Lead dashboard with synthetic sample data](docs/dashboard.png)

*Synthetic sample data.*

## What It Builds

### 1. Lead Classifier

Sorts interior design and modular kitchen enquiries, written in English, Tamil or Tamil in English letters:

- `HOT`: a job the firm could quote now, with a budget, a near date, or a request for a quote or visit.
- `WARM`: a real customer who is planning ahead or has said too little to quote.
- `COLD`: only browsing, or a job seeker, supplier or spam.

The rules are in [`prompts.py`](demo1_lead_classifier/prompts.py). The prompt tells the model not to state prices, discounts or dates in a reply. Nothing is sent to the customer: the owner copies the draft after checking it.

Key implementation details:

- FastAPI endpoint for structured lead input.
- NVIDIA-powered classification by default, with optional Anthropic support.
- Prompt caching when Anthropic is selected and the prompt is cache-eligible.
- Non-blocking provider requests with explicit timeouts and error handling.
- Pydantic request/response models.
- Optional PostgreSQL storage of leads and classifications, with latency and token counts per LLM call (see [Data model](#data-model)).
- [Dashboard](#dashboard) served by the same app.

### 2. Similarity Search

Finds similar user inputs from a small knowledge base using TF-IDF cosine similarity.

Key implementation details:

- FastAPI search endpoint.
- scikit-learn `TfidfVectorizer`.
- Cosine similarity ranking.
- Documented production path to sentence-transformers plus pgvector.

## Architecture

```text
Client
  -> FastAPI
  -> Lead Classifier
      -> LLM prompt (NVIDIA or Anthropic)
      -> label + job details + draft reply
      -> PostgreSQL (leads, classifications)
  -> Similarity Search
      -> TF-IDF vectors
      -> cosine similarity
      -> ranked matches
```

## Tech Stack

- Python, FastAPI, Pydantic
- NVIDIA NIM-compatible APIs or Anthropic Claude
- PostgreSQL 16, SQLAlchemy 2, Alembic, psycopg 3
- scikit-learn TF-IDF and cosine similarity
- Vercel production deployment with Railway-compatible container configuration

## Run Locally

```bash
git clone https://github.com/Sudharsan2816/ai-lead-intelligence-api
cd ai-lead-intelligence-api
pip install -r requirements.txt
cp .env.example .env
```

Set `NVIDIA_API_KEY` in `.env` before using the classification endpoint. The
health and documentation endpoints remain available when the LLM is not yet
configured.

Start PostgreSQL. To run without storage, skip this and remove `DATABASE_URL` from `.env`.

```bash
docker compose up -d --wait
```

Run the lead classifier:

```bash
cd demo1_lead_classifier
alembic upgrade head
python -m uvicorn app:app --reload --port 8000
```

Run similarity search in another terminal:

```bash
cd demo2_similarity_search
python -m uvicorn app:app --reload --port 8001
```

## Example Requests

`$API_TOKEN` is the value of `API_TOKEN` in `.env`.

```bash
curl -X POST http://localhost:8000/classify-lead \
  -H "Content-Type: application/json" -H "X-API-Key: $API_TOKEN" \
  -d '{
    "name": "Ravi Kumar",
    "email": "ravi@example.com",
    "message": "Getting my 3BHK in Velachery next month. Need a modular kitchen and wardrobes, budget 8 lakhs. Can you visit?",
    "source": "website",
    "reply_language": "Tamil"
  }'
```

`reply_language` is `Same as the enquiry` (the default), `English` or `Tamil`.

```bash
curl -X POST http://localhost:8001/find-similar \
  -H "Content-Type: application/json" \
  -d '{"query": "I want to sell my coaching program online", "top_k": 3}'
```

Stored leads need `DATABASE_URL` and `API_TOKEN` to be set, and the token in the `X-API-Key` header:

```bash
curl -X POST http://localhost:8000/leads \
  -H "Content-Type: application/json" -H "X-API-Key: $API_TOKEN" \
  -d '{"email": "ravi@example.com", "name": "Ravi Kumar", "phone": "90000 00000", "source": "referral"}'

curl -H "X-API-Key: $API_TOKEN" http://localhost:8000/leads/<lead_id>
```

### Dashboard

`/dashboard`, where browsers land by default, shows lead counts, response time, token use, enquiries sorted per day and a filterable list of leads. Paste an enquiry, or pick one of the four examples, to sort it and draft a reply. With [Google sign-in](#google-sign-in) set up, only the listed accounts can open it. Without it, sign in with the value of `API_TOKEN`, which is kept in the browser tab's session storage and is only sent to this API.

The page is plain HTML, CSS and JavaScript in [`static/`](demo1_lead_classifier/static), served by the same FastAPI app, so it needs no build step or second deployment. It reads two endpoints that are also available directly:

- `GET /stats?days=30`: totals, latency percentiles, average tokens and daily counts.
- `GET /leads?days=30&label=HOT&limit=20&offset=0`: leads, most recently active first.

`POST /classify-lead` returns the `lead_id`, or `null` if storage is not configured or the write failed.

### Google Sign-In

1. In the [Google Cloud console](https://console.cloud.google.com/auth/clients), create an OAuth client of type **Web application**. Under **Authorized JavaScript origins**, add the site's address, such as `https://keabuilder-ai-assessment-demo1leadc.vercel.app`. For local use, add `http://localhost` and `http://localhost:8000`. No redirect URI or client secret is needed.
2. Set these variables on the server:

```text
GOOGLE_CLIENT_ID=<client id>.apps.googleusercontent.com
ALLOWED_EMAILS=first@example.com,second@example.com
```

The server verifies Google's signed ID token, checks that the email is in `ALLOWED_EMAILS`, and sets a signed, HTTP-only cookie for 7 days. The list is checked on every request, so removing an address ends that person's access once the server has the new value. `API_TOKEN` must stay set: scripts use it, and it signs the cookies, so changing it signs everyone out. It must be long and random.

The code is in [`auth.py`](demo1_lead_classifier/auth.py).

## Data Model

Schema and queries are in [`db.py`](demo1_lead_classifier/db.py), migrations in [`migrations/versions`](demo1_lead_classifier/migrations/versions).

| `leads` | |
|---|---|
| `id` | uuid, primary key |
| `email` | text, unique, stored lowercase; null for leads without contact details |
| `name`, `phone`, `company`, `source` | text |
| `created_at` | timestamptz, default `now()` |

| `classifications` | |
|---|---|
| `id` | bigint identity, primary key |
| `lead_id` | uuid, foreign key to `leads.id`, `ON DELETE CASCADE` |
| `label` | text, `CHECK` in `HOT`, `WARM`, `COLD` |
| `model`, `prompt_version` | text, which model and prompt produced the label |
| `enquiry` | text, the customer's message; null for rows older than migration `0003` |
| `details` | jsonb, the property, work, budget, timing and area the customer stated |
| `latency_ms` | integer, duration of the LLM call |
| `input_tokens`, `output_tokens` | integer, null if the provider reports no usage |
| `created_at` | timestamptz, default `now()` |

**Constraints and indexes**

- **Unique `email`** makes resubmission idempotent. Writes use `INSERT ... ON CONFLICT (email) DO UPDATE`, so two concurrent requests cannot create duplicates. A resubmission without a name, phone or company keeps the stored one, and the first `source` is kept as the lead's origin.
- **Foreign key with cascade** means a classification cannot exist without its lead, and deleting a lead deletes its history.
- **`(lead_id, created_at DESC)`** matches the query behind `GET /leads/{id}`: the latest classification of one lead. It also covers the lookup the cascade performs.
- There is no index on `label`. `GET /leads?label=` filters on each lead's *latest* label, so it first finds that row through the index above; an index on `label` alone would not help and would slow down inserts.

**Query plan** for the latest classification of one lead, on PostgreSQL 16 with 10,000 leads and 200,000 synthetic classifications:

```sql
EXPLAIN ANALYZE
SELECT * FROM classifications WHERE lead_id = '...' ORDER BY created_at DESC LIMIT 1;
```

Without the index, 10.6 ms, reading the whole table:

```text
Limit  (cost=4743.66..4743.77 rows=1 width=57) (actual time=8.530..10.595 rows=1 loops=1)
  ->  Gather Merge  (cost=4743.66..4745.04 rows=12 width=57) (actual time=8.529..10.593 rows=1 loops=1)
        Workers Planned: 1
        Workers Launched: 1
        ->  Sort  (cost=3743.65..3743.68 rows=12 width=57) (actual time=6.016..6.016 rows=1 loops=2)
              Sort Key: created_at DESC
              Sort Method: top-N heapsort  Memory: 25kB
              Worker 0:  Sort Method: top-N heapsort  Memory: 25kB
              ->  Parallel Seq Scan on classifications  (cost=0.00..3743.59 rows=12 width=57) (actual time=0.266..5.973 rows=10 loops=2)
                    Filter: (lead_id = '...'::uuid)
                    Rows Removed by Filter: 99990
Planning Time: 0.096 ms
Execution Time: 10.611 ms
```

With the index, 0.02 ms, with no sort because the index is already in order:

```text
Limit  (cost=0.42..4.64 rows=1 width=57) (actual time=0.009..0.010 rows=1 loops=1)
  ->  Index Scan using ix_classifications_lead_id_created_at on classifications  (cost=0.42..84.77 rows=20 width=57) (actual time=0.009..0.009 rows=1 loops=1)
        Index Cond: (lead_id = '...'::uuid)
Planning Time: 0.127 ms
Execution Time: 0.018 ms
```

**Migrations**

1. `0001` creates both tables and the index.
2. `0002` adds the required column `prompt_version`. The autogenerated `ADD COLUMN ... NOT NULL` fails on a table that already has rows, so the migration adds the column as nullable, backfills `v1`, then sets `NOT NULL`.
3. `0003` adds the contact and enquiry columns. They are nullable because earlier rows have no such data.

`0002` runs in one transaction, which suits a small table. On a large live table, the backfill should be split into batches that commit separately, and the constraint added as `CHECK (...) NOT VALID` followed by `VALIDATE CONSTRAINT`, to avoid holding a lock during a full scan.

## Tests

The storage tests need a real PostgreSQL. They delete data, so they only use `TEST_DATABASE_URL` and are skipped when it is not set:

```bash
docker compose exec postgres createdb -U leadqual leadqual_test
cd demo1_lead_classifier
pip install pytest
TEST_DATABASE_URL=postgresql+psycopg://leadqual:leadqual@localhost:5432/leadqual_test pytest -q
```

GitHub Actions runs `alembic upgrade head`, `alembic check` (models and migrations match) and the full suite against PostgreSQL 16 on every push.

## Measure Accuracy

[`evals/enquiries.json`](demo1_lead_classifier/evals/enquiries.json) holds 18 labeled enquiries. With the LLM key set, this prints each label and reply, then the score:

```bash
cd demo1_lead_classifier
python evaluate.py
```

## Known Limitations

- No accuracy result is recorded yet. The evaluation enquiries are invented and labeled by the developer, so the score can compare prompts but cannot predict accuracy on a real firm's enquiries.
- Names, phone numbers and messages are stored with no expiry, and there is no endpoint to delete them. The enquiry, including the name, is sent to the LLM provider. Get the firm's agreement before using real enquiries.
- Everyone who can sign in sees every lead. There are no separate accounts per firm yet.
- Customers are matched by email only, so two enquiries from the same phone number appear as two leads.
- The classification endpoint has no rate limiting.
- Similarity search uses a small hardcoded knowledge base held in memory.

## Production Deployment

The lead classifier is deployed on Vercel:

- Dashboard: https://keabuilder-ai-assessment-demo1leadc.vercel.app/dashboard
- API: https://keabuilder-ai-assessment-demo1leadc.vercel.app
- Health check: https://keabuilder-ai-assessment-demo1leadc.vercel.app/health
- Swagger: https://keabuilder-ai-assessment-demo1leadc.vercel.app/docs

`demo1_lead_classifier/vercel.json` declares `app.py` as the FastAPI service
entrypoint.

To store leads on Vercel:

1. Create a PostgreSQL database, for example with Neon.
2. Set `DATABASE_URL` (the pooled URL) and `API_TOKEN` in the Vercel project's production variables.
3. Set the GitHub Actions secret `PRODUCTION_DATABASE_URL` to the direct (unpooled) URL.
4. Merge to `main`, or run the `migrate production database` workflow by hand, to create the tables.
5. Redeploy, because Vercel applies variable changes only to new deployments.

### Railway Alternative

The live demo does not use this configuration.

The `demo1_lead_classifier/Dockerfile` and `railway.json` deploy the lead
classifier from the service's configured monorepo root and verify `GET /health`
before a release is marked healthy. Configure these service variables in Railway:

```text
LLM_PROVIDER=nvidia
NVIDIA_API_KEY=<secret>
NVIDIA_MODEL=nvidia/nemotron-3.5-lightning-30b-a3b
API_TOKEN=<long-random-secret>
```

To store leads, add a PostgreSQL service to the Railway project and set this
variable on the classifier service (`Postgres` is the database service's name):

```text
DATABASE_URL=${{Postgres.DATABASE_URL}}
```

`railway.json` runs `alembic upgrade head` before each release, so set
`DATABASE_URL` before deploying: the migration step fails without it.

After deployment, generate a Railway public domain and verify `/health`, `/docs`,
and an authenticated `POST /classify-lead` request. Supply the deployment token
in the `X-API-Key` header; health and API documentation remain public.
