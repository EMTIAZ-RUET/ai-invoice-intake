# Invoice Intake

This tool reads supplier invoices with AI and puts them into the accounting system.

- The **AI reads** each invoice (PDF or scan).
- **Checks** look for mistakes: wrong totals, wrong tax, unknown suppliers, copies of old invoices.
- If everything is correct, the invoice is **registered automatically**.
- If something looks wrong, a **person checks it** on the screen first.

**Two ways to run it:**
- **Online, nothing to install:** https://invoice-intake-demo-crf.pages.dev (runs on Cloudflare, free plan). See [section 7](#7-the-online-version-cloudflare).
- **On your own computer:** with Docker (section 1).

![The inbox](docs/screenshots/inbox.png)

More pictures: [checking a handwritten change](docs/screenshots/review_08_handwriting.png), [a total that is ¥1 off](docs/screenshots/review_09_total_mismatch.png), [Japanese screen](docs/screenshots/inbox_japanese.png).

---

## 1. Start it

You need:
- **Docker Desktop** (installed and running)
- **An API key from any AI provider with an OpenAI-compatible API** (OpenRouter, Together, DeepInfra, your own vLLM server, ...)

Steps:

1. Copy the settings file:
   ```bash
   cp .env.example .env
   ```
2. Open `.env`. Put your provider's address after `LLM_BASE_URL=` and your key after `LLM_API_KEY=`.
   If your provider names the models differently, change `EXTRACTION_MODELS` too.
3. Start everything with one command:
   ```bash
   docker compose up --build
   ```
4. Open **http://localhost:8000** in your browser.

To stop it: press `Ctrl + C`, or run `docker compose down`.

**"Port is already in use"?** Change `APP_HOST_PORT` or `ACCOUNTING_API_HOST_PORT` in `.env`, then start again.

---

## 2. Use it

### Add invoices
- Drag invoice files onto the page, or click **Upload invoices**.
- Or click **Load sample invoices** to try the 12 examples.
- You can keep working. The AI reads the files in the background (about 10–20 seconds each), and the page updates by itself.

### Read the inbox
Each invoice gets one status:

| Status | Meaning | What you do |
|---|---|---|
| **Registered** | All checks passed. It is in the accounting system. | Nothing. |
| **Needs you** | Something must be checked by a person. | Open it and follow the steps below. |
| **Duplicate – stopped** | This invoice is already in the system. Registering it would pay twice. | Nothing. It was not sent. |
| **Could not read** | The AI failed (often a short outage). | Open it and click **Try again**. |
| **Reading with AI** | Still being read. | Wait a few seconds. |

Use the tabs (**All, Need you, Registered…**) and the search box to find invoices.

### Check an invoice ("Needs you")
1. Open the invoice. The paper is on the left. The data is on the right.
2. Read **What needs your attention**. Each item says what is wrong and what to do.
3. Fix any wrong values. The **Totals check** shows ✓ or ✕ as you type.
4. Tick **I checked this** on each yellow item.
5. Type your name and click **Approve & register**.

Red items cannot be approved. Fix them, or click **Reject**.
Your name, your changes and the time are saved in the **History**.

### Other buttons
- **Model benchmark** (top right), or the evaluation card under the numbers: how accurate the AI is — precision, recall, field-level accuracy, a confusion matrix, and a comparison of 12 AI pipelines.
- **Export CSV**: download a list of all invoices (opens in Excel).
- **日本語 / EN**: change the language.
- **Moon / sun icon**: dark or light screen.
- **Trash icon** (red): delete everything and start again (for demos only).

---

## 3. What the 12 sample invoices show

| Invoice | What happens | Why |
|---|---|---|
| 01–06, 11, 12 | Registered | Everything checks out |
| 07 | Stopped as duplicate | It is a second scan of invoice 01 |
| 08 | Needs you | Someone wrote a change by hand ("→ 3/15 に変更") |
| 09 | Needs you | The printed total is ¥1 off |
| 10 | Needs you | The supplier is not in the partner list |

---

## 4. Settings (`.env`)

| Setting | Default | What it does |
|---|---|---|
| `LLM_BASE_URL` | — | Your AI provider's address. Any OpenAI-compatible API. Required. |
| `LLM_API_KEY` | — | Your AI key. Required. |
| `EXTRACTION_MODELS` | DeepSeek, GLM, MiniMax | The AI models. The first two read every invoice. The third only helps when they disagree. |
| `CONSENSUS_POLICY` | `majority` | `strict` = any disagreement goes to a person. |
| `AUTO_REGISTER` | `true` | `false` = nothing is registered until a person approves it. |
| `MIN_SCAN_DPI` | `90` | Scans worse than this always go to a person. |
| `WORKERS` | `2` | How many invoices are read at the same time. |
| `ACTION_TOKEN` | empty | Optional password for upload, approve and reset. **Set it if other people can reach the screen.** |

---

## 5. Is it working?

- **Green dot** at the top right = all good.
- **Red dot** = move your mouse over it to see the problem (for example, a missing key).
- From the command line:
  ```bash
  curl http://localhost:8000/readyz      # "ready": true means all good
  docker compose logs app                # logs, one line per event
  ```

---

## 6. For developers

### Run it without Docker

You need **Python 3.12** and [uv](https://docs.astral.sh/uv/) (and **Node 22+** only for the online version).

```bash
make setup                                        # creates .venv, installs everything, creates .env
# put your provider in .env (LLM_BASE_URL=..., LLM_API_KEY=...)
set -a; . ./.env; set +a                          # load the settings into this terminal
.venv/bin/python accounting_api.py &             # 1. the accounting system on :8080
.venv/bin/python -m invoice_intake serve          # 2. the website on :8000
```

**Port 8080 busy?** The accounting system always uses 8080 (it is given and not changed). Run it in Docker instead
on another port, and tell the app where it is:

```bash
ACCOUNTING_API_HOST_PORT=18080 docker compose up -d accounting-api
ACCOUNTING_API_URL=http://localhost:18080 .venv/bin/python -m invoice_intake serve
```

Or without the website:

```bash
.venv/bin/python -m invoice_intake process invoices/    # read, check and register every sample
.venv/bin/python -m invoice_intake reset                # clear everything
```

### Everyday commands

```bash
make test          # the 62 Python tests (no internet or key needed)
make test-cloud    # the 19 tests of the online version (same answers as Python on all 432 saved AI answers)
make lint          # style check (ruff)
make bench         # measure AI accuracy and cost on the samples (calls the AI; answers are cached)
make bench-score   # recount the results from the cache (free)
make process       # read the samples from the command line (Docker stack must be up)
make help          # list every command
```

Every push runs the tests, the style check, the parity test and a Docker build (`.github/workflows/ci.yml`).

### How it works

```
upload ─► saved, added to the queue (the page does not wait)
            │
            ▼  background worker
        2 AI models read the invoice ─► they disagree? ─► a 3rd model decides
            │
            ▼
        checks: totals, tax, supplier, dates, handwriting, scan quality, duplicates
            │
     ┌──────┼──────────────────────┐
  all OK   something to check    copy of a known invoice
     ▼      ▼                     ▼
 registered  "Needs you"          stopped
```

- Everything is saved in a small database (`data/ledger.sqlite3`). If the app restarts, unfinished invoices continue.
- Only one invoice at a time can pass the "is it a duplicate? → register" step, so two copies arriving together cannot both get in.
- The accounting system (`accounting_api.py`) is used exactly as delivered. It is not changed.

The design, the patterns and the reasons behind them are in **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.

### Files

```
invoice_intake/                the app (Python)
  core/                        business rules only: no network, no disk, no settings
    document.py                  an invoice as page pictures + text
    extract.py                   the AI instructions; turns the AI's answer into clean data
    consensus.py                 compares the answers of several AI models
    partners.py                  finds the supplier in the partner list
    validate.py                  the checks (totals, tax, dates, handwriting…) and the decision
    pipeline.py                  runs the steps in order: read → combine → check → decide
    normalize.py                 numbers, dates, tax rates, invoice numbers
  adapters/                    everything that talks to the outside world
    llm.py                       the AI service (retries, limits, cost, hides the key in errors)
    accounting.py                the accounting system's API
    store.py                     the database and the history
    ingest.py                    turns PDFs and images into page pictures
  web/                         the website
    app.py                       the web API (FastAPI)
    benchmark_page.py            the benchmark page
    static/index.html            the screen
  service.py                   the use cases: queue, workers, approve, reject, register
  settings.py                  every setting, read once from .env
  logs.py, cli.py              JSON logs; the command line
accounting_api.py              the accounting system (given, not changed)
benchmark/                     the accuracy test: right answers, saved AI answers, results
cloudflare/                    the online version (JavaScript; see section 7)
  src/core/                      the same business rules as invoice_intake/core
  src/server/                    the web API, database and AI client for Cloudflare
scripts/                       build helpers (Cloudflare build, parity test data, font check)
tests/                         automatic tests
docs/                          architecture and screenshots
```

---

## 7. The online version (Cloudflare)

The whole system also runs on Cloudflare, on the **free plan**. No Docker and no server of your own.

**How it works online:**
- **Your browser** turns each PDF or photo into page pictures (Cloudflare's free plan cannot do this part).
- **Cloudflare** does the rest: the 2 AI readers, all the checks, the decision, and registering.
- **Cloudflare D1** (a free database) keeps the invoices, the history, and a copy of the accounting system.
- An open screen keeps the queue moving. Invoices are read **one at a time**, so the AI is never asked too much at once.

**Is it the same as the Python version?** Yes. It is written in JavaScript, but a test runs every saved AI answer
(432 cases) through both versions and requires the same decision, the same checks, the same wording and the same data.

**Keys and limits:**
- The AI key and provider address are stored as **Cloudflare secrets**. It is never in the code and never sent to the browser.
- If the AI service ever sends back an error that repeats the key (or part of it), that text is masked as `[hidden]` before it is saved or shown. Before every publish, the build checks that the key is not inside any file it sends to Cloudflare.
- The public demo is **open to everyone, with no password**. To protect the AI budget, it reads at most
  `DAILY_AI_LIMIT` new invoices per day (60, Japan time; set in `cloudflare/wrangler.jsonc`). The count is kept in
  D1 and taken in one step, so two people uploading at once cannot go past it. A file it has already read does
  not count again. When the limit is reached, uploads get a clear message and nothing is registered.
- Want a password as well? Store an `ACTION_TOKEN` secret: then uploading, approving and resetting need it.

**Put it online (first time):**

```bash
cd cloudflare && npm ci && cd ..
# store the AI provider as secrets (you are asked to paste each one; nothing is shown)
cd cloudflare
npx wrangler pages secret put LLM_API_KEY  --project-name invoice-intake-demo
npx wrangler pages secret put LLM_BASE_URL --project-name invoice-intake-demo
# optional: npx wrangler pages secret put ACTION_TOKEN --project-name invoice-intake-demo
cd ..
make deploy        # tests, builds and publishes
```

**Try it on your computer first:** put `LLM_API_KEY=...` and `LLM_BASE_URL=...` in `cloudflare/.dev.vars`, then `make cloud-dev`
and open http://127.0.0.1:8788. `make e2e-cloud` opens a real browser, loads the 12 samples and checks every result (costs about $0.02).

**Limits:**
- TIFF files only work in browsers that can open TIFF (Safari). Save them as PDF or JPG otherwise.
- The accounting system online is a copy of the mock (same rules, same error codes). A real company's accounting
  system lives inside its own network, so in real use the registering part would run there.

More details: [SUBMISSION.md](SUBMISSION.md) (design and decisions), [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (how the code is organised) and [benchmark/results/LEADERBOARD.md](benchmark/results/LEADERBOARD.md) (test results).
