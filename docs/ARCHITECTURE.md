# Architecture

How the code is organised, which patterns it uses, and why. For running it, see the [README](../README.md).
For the product decisions (models, cost, what goes to a person), see [SUBMISSION.md](../SUBMISSION.md).

## The job

```
file ─► page pictures ─► 2 AI readings ─► (3rd if they disagree) ─► combine ─► checks ─► decision ─► register / person / stop
```

The AI only **copies what is printed**. Everything that decides money — arithmetic, tax, supplier match,
duplicates, handwriting, scan quality — is ordinary code that can be tested and explained.

## Layers

```
            ┌──────────────────────────────────────────────┐
            │ web/app.py (FastAPI)      cli.py             │  entry points: HTTP and command line
            └──────────────────────┬───────────────────────┘
                                   ▼
            ┌──────────────────────────────────────────────┐
            │ service.py  IntakeService                    │  use cases: submit, read, decide, register,
            │                                              │  approve, reject, retry; queue + workers
            └───────┬──────────────────────────────┬───────┘
                    ▼                              ▼
  ┌───────────────────────────────┐   ┌──────────────────────────────────┐
  │ core/  (pure)                 │   │ adapters/  (I/O)                 │
  │ document  extract  consensus  │   │ llm.GatewayClient   AI service   │
  │ partners  validate  pipeline  │   │ accounting          accounting   │
  │ normalize                     │   │ store               SQLite       │
  └───────────────────────────────┘   │ ingest              PDF / images │
                                      └──────────────────────────────────┘
                 settings.py — every setting, read once from the environment
```

**Dependency rule:** `core` imports nothing from the rest of the package. It does no network, disk or
environment access, so every business rule is a plain function that a test can call with plain data.
`service` is the only place that wires `core` to `adapters`.

| Package | Knows about | Does not know about |
|---|---|---|
| `core/` | invoices, tax, partners, decisions | HTTP, SQLite, the AI vendor, environment variables |
| `adapters/` | one outside system each | business rules |
| `service.py` | the order of the steps, locks, the queue | how a check works inside |
| `web/`, `cli.py` | requests and responses | how a decision is made |

## Patterns used

- **Ports and adapters (dependency injection).** The core needs an AI, but only as a function:
  `ChatFn = (model, messages) -> response` (`core/extract.py`). The app passes `GatewayClient`, the
  benchmark passes the same client behind a cache, and the tests pass a fake that fails if called.
  `IntakeService(settings, store, api, chat)` takes every dependency in its constructor, with defaults
  built from `Settings`, so tests never patch module globals.
- **One settings object.** `settings.Settings` is a frozen dataclass filled once by `Settings.from_env()`.
  It also lists configuration problems, which the website shows and `/readyz` reports. The AI key is
  deliberately *not* stored on it, only whether it exists.
- **Pure pipeline.** `pipeline.process(doc, partners, extractions, …)` takes the AI readings as input and
  returns the decision. The slow part (`run_extractions`) is separate, so the service can run it outside
  the lock and the benchmark can replay cached readings through the exact production logic.
- **Policy as a value.** `policy="majority" | "strict"` and `min_scan_dpi` are parameters, not globals,
  so the benchmark and the parity tests pin them explicitly.
- **Fail safe, not fail open.** Every problem becomes an `Issue` with a severity: `block` (cannot be
  registered), `review` (a person must tick it off), `info`. `decide()` is the only place that turns issues
  into a decision. Errors from the AI or a bad file mark the invoice `failed`, never crash the queue.
- **Serialised critical section.** Reading runs in parallel; "is it a duplicate? → register" runs under one
  lock, so two copies arriving together cannot both pass. Same-file uploads are recognised by SHA-256 and
  never sent to the AI twice.
- **Durable queue.** Uploads return at once; the ledger is the queue. After a restart, invoices left in
  `queued` / `processing` are picked up again.
- **Adapter for a fixed API.** `accounting_api.py` is used exactly as delivered. `adapters/accounting.py`
  adapts to it; business errors come back as values (`(status, body)`), not exceptions, so the service can
  route them (duplicate → stopped, anything else → a person).

## Two runtimes, one set of rules

The same system runs in two places:

| | Docker (Python) | Cloudflare (JavaScript, free plan) |
|---|---|---|
| Business rules | `invoice_intake/core/` | `cloudflare/src/core/` (same modules and names) |
| Web API, store, AI client | `web/`, `adapters/` | `cloudflare/src/server/` (D1 database, `fetch`) |
| PDF → pictures | server (pypdfium2) | the browser (pdf.js) |
| Background work | worker threads | the open page asks the server to work, one invoice at a time |

**Parity test.** `scripts/make_parity_fixtures.py` runs every saved AI answer from the benchmark (432 cases)
and ~200 unit cases through the Python code and writes the expected results. `cloudflare/test/parity.test.mjs`
requires the JavaScript code to produce exactly the same decisions, issues, messages and payloads.
Shared text is not copied by hand: `scripts/sync_cloudflare.py` generates `prompt.js` (the AI instructions)
and `master.js` (the partner list) from the Python sources, and CI fails if they are out of date.

## Testing

| Test | What it proves | Needs network? |
|---|---|---|
| `tests/test_deterministic.py` | each check and parser, including edge cases | no |
| `tests/test_service.py` | the whole flow against the real `accounting_api.py` logic, in process: auto-register, duplicates, approvals, retries, the background queue, restarts | no |
| `tests/test_benchmark_page.py`, `tests/test_llm_secrets.py` | benchmark page content; the AI key never appears in error text | no |
| `cloudflare/test/*.test.mjs` | parity with Python, the Cloudflare service and API, key masking | no |
| `benchmark/run_benchmark.py` | accuracy and cost of 12 AI setups × 3 scan qualities; replays from cache | only for new calls |
| `cloudflare/test/e2e.mjs` | a real browser loads the 12 samples on a running site | yes (about $0.02) |

CI (`.github/workflows/ci.yml`) runs lint, the Python tests, the parity test, the Cloudflare tests and build,
and a Docker build on every push.

## Security and operations

- **Secrets** come only from the environment (`.env`, Cloudflare secrets) and are git-ignored. Error text from
  the AI service is scrubbed of the key before it is stored or shown. The Cloudflare build refuses to publish
  if the key appears in any output file.
- **Reviewer password** (`ACTION_TOKEN`, optional): when set, uploads, approvals, retries and reset need it;
  reading does not. Compared in constant time. The public Cloudflare demo runs without one.
- **Daily AI limit** (`DAILY_AI_LIMIT`, Cloudflare): caps new AI reads per Japan-time day. Uploads are refused
  up front when the day is full, and each read takes a slot with one atomic D1 upsert
  (`... ON CONFLICT DO UPDATE ... WHERE reads < limit RETURNING`), so concurrent uploads cannot overshoot.
- **Logs** are one JSON object per line with a request id (`logs.py`). `/healthz` says the process is up;
  `/readyz` says it can do the job (settings complete, accounting system reachable, workers alive).
- **Docker image** runs as a non-root user, has a health check, and fails the build if Japanese text would
  not render (`scripts/check_render.py`).

## Adding things

- **A new check:** add it to `core/validate.py` (return an `Issue`), add a test in `tests/test_deterministic.py`,
  mirror it in `cloudflare/src/core/validate.js`, then run `make test-cloud`: the parity test shows any difference.
- **A new AI model:** add its price to `adapters/llm.py` (and `cloudflare/src/server/llm.js`), run `make bench`
  with `--models`, compare on the benchmark page, then change `EXTRACTION_MODELS`.
- **A different accounting system:** write a new adapter with the same methods as `AccountingClient`
  (`partners`, `invoices`, `register`, `health`, `reset`) and pass it to `IntakeService(api=…)`.
