# Submission

- Name: Emtiaz Uddin Ahmed
- Submission date (YYYY-MM-DD): 2026-12-14
- Hours actually spent: 8
- Repository: https://github.com/EMTIAZ-RUET/ai-invoice-intake
- How to run it: `cp .env.example .env` (add `LLM_BASE_URL` and `LLM_API_KEY` from any OpenAI-compatible AI provider), then `docker compose up --build` and open http://localhost:8000 → **Load sample invoices**. Full system online (Cloudflare, free plan): https://invoice-intake-demo-crf.pages.dev (benchmark: `/benchmark`). It is open to everyone, with no password: the 12 samples are already processed, and **Reset → Load sample invoices** runs them again. To protect the AI budget, it reads up to 60 new invoices per day (Japan time); a file it has already read does not count. Screenshots: `docs/screenshots/`.

## 1. Understanding the request

**What the client described:** staff type every supplier invoice into the accounting system by hand. Month-end close means overtime, and a typo nearly caused the same invoice to be paid twice. They asked whether "AI can read invoices" and want to see something working.

**The problem I set out to solve:** *cut the typing without adding a new way to pay the wrong amount.* The CEO's own example is not about slowness: it is a near double payment. An AI that reads invoices quickly but occasionally registers a wrong total, or a re-scanned copy, is worse than the current process, because staff will stop checking. So the product is not "AI enters invoices". It is:

1. AI pre-fills everything (no typing for any invoice).
2. Deterministic code verifies what the AI read, using the redundancy every Japanese invoice already prints.
3. Only invoices that pass every check are registered automatically. Everything else goes to a person with the image, the pre-filled fields and the exact reason.
4. Duplicates are blocked by design (same supplier + number, same file, or same supplier/date/total), including re-scans of invoices still waiting for review.

Success is measured as **zero wrong auto-registrations first**, and the share of invoices that need no human touch second.

## 2. What you would have asked the client

| What you wanted to ask | The assumption you made | Why |
|---|---|---|
| Who may change an invoice by hand (e.g. "→ 3/15 に変更" on 08), and does that change count? | Handwriting that touches a payable field (due date, amount, bank account, supplier) is never applied automatically. A person decides. Receipt stamps such as 受領 1/20 are recorded but ignored. | Hand-altered due dates and bank details are a classic payment-fraud vector, and nobody on the paper says who authorised the change. |
| When the printed total disagrees with the lines (09: ¥1 off), do you pay the printed or the recalculated amount? | Never auto-correct what the supplier billed. Flag it; staff ask the supplier or correct it and acknowledge. | The API refuses the printed numbers anyway (AMOUNT_MISMATCH). Changing a supplier's bill is an accounting decision, not a data-entry one. |
| How are new suppliers added to the partner master (10 is not in it)? | Unknown suppliers are blocked. We show the printed name and registration number so staff can add the partner, then re-check. | We cannot change the API, and adding vendors is a controlled process (fake-vendor fraud). |
| Is fully automatic registration acceptable, or must a person approve every invoice? | Auto-register only when every check passes. One switch (`AUTO_REGISTER=false`) makes every invoice wait for a click. | The CEO wants less overtime, but the double-payment scare says risk tolerance is low. I made the conservative mode one setting away. |
| Volume, and how peaked is month-end? | Hundreds to ~1,000 invoices/month, mostly in the last week. | "Every month", a small trading company, staff typing by hand. Drives cost and rate-limit estimates (section 7). |
| May invoice images (bank details included) be sent to an external AI service? | Yes for this prototype, via the gateway available to me. Production needs a provider with a data-processing agreement. | The assignment allows any cloud service, but this is a real constraint to settle before go-live. |
| How do invoices arrive (email, post, copier)? | Files are uploaded in the UI or dropped in a folder. | Samples are PDFs and copier scans; email ingestion is an easy later addition. |
| Can two suppliers use the same invoice number? | Yes: duplicates are defined per (supplier, number), the same as the API. | Matches the API's own DUPLICATE_INVOICE rule. |
| The accounting API keeps data in memory. Is it the system of record? | No. We keep our own ledger (SQLite) of every document, AI output, human edit and API reply, and run the duplicate check against both. | A restart of the API must not reopen the double-payment hole. |

## 3. Scoping decisions

**What you built**

1. **Pipeline:** ingest (PDF text layer + page images) → two vision models from different vendors read the invoice independently → a third model only if they disagree → deterministic checks → decide: *register / needs review / duplicate*.
2. **Verification layer (the core):** line arithmetic, Σlines = 小計, tax recomputed per rate and rounded down (the API's rule), 小計 + 税 = 合計, 合計 = the boxed 御請求金額, invoice number printed in header and footer, partner match by registration number *and* name/alias, date sanity, handwriting, scan resolution, model agreement, duplicates.
3. **Registration** through the API exactly as specified, with every API error routed to a person rather than retried blindly.
4. **Review screen:** image next to editable fields, live recalculation the way the API does it, and plain-language reasons. Yellow items must be ticked ("I checked this"), red items cannot be overridden, and a reviewer name is required (audit trail).
5. **Benchmark** of models and combinations against labelled ground truth, including degraded scans.
6. **Engineering:** Docker Compose (one command), background workers (upload returns at once; unfinished work resumes after a restart; one lock around duplicate-check + register so two copies arriving together cannot both pass), JSON logs, health/readiness checks, 62 Python tests (no network; they run the real `accounting_api.py` logic in-process), ruff, CI workflow, and the full system on Cloudflare (19 more tests, including a parity test that replays all 432 cached AI answers through both versions).

**What you left out, and why**

- **Japanese UI, login per user, roles.** The real users are Japanese accounting staff, so this is first on the production list, but it does not change whether the approach works. A shared token protects actions today.
- **Email/folder watching, multi-server queue.** Uploads go to an in-process background queue (2 workers). That's enough for one office and 1,000/month; several servers would need a shared queue (section 7).
- **Partner-master onboarding workflow.** It belongs in the accounting system, which we cannot change.
- **Learning per-supplier rules** (e.g. P-1005 numbers look like `MIT-YYYY-NNN`). It needs history I don't have; it's listed in section 8.
- **Fine-tuning, OCR engines, layout templates per supplier.** Twelve samples cannot justify them, and general vision models already read every clean sample correctly.

Order of work: verification and routing first (they decide whether this is safe at all), then the benchmark (to choose models on evidence), then the UI (a review queue is useless without a screen), then packaging and deployment.

## 4. Design and technology choices

```
upload / folder ─► ingest: PDF → page JPEGs (+ text layer if present); image → JPEG ≤1800 px
                   │
                   ├─► DeepSeek V4.1 Flash ─┐  (parallel, temperature 0, JSON only,
                   └─► GLM 5.3 Flash ───────┤   "transcribe what is printed, do not compute")
                                            ▼
                          agree on every money/identity field? ── no ─► MiniMax M3 breaks the tie
                                            ▼
                code: normalise (令和 dates, △ = minus, rate → T10/T08) and verify (section 5)
                                            ▼
          duplicate? ─► blocked      any check open? ─► review queue (UI)      all pass ─► POST /invoices
                                                                │ human edits + acknowledges
                                                                └──────────────► POST /invoices
       SQLite ledger: every file, every model's raw output, every edit, every API reply (audit + dedupe)
```

**Key choices and what I decided against**

- **LLM transcribes; code decides.** The prompt forbids arithmetic and conversions. Era dates, the △ minus sign and rate → tax code are deterministic, tested code. *Against:* letting the model output final API JSON. It would "fix" 09's ¥1 error silently, which is exactly what must not happen.
- **Two different vendors, not one big model.** Independent readers make different mistakes; agreement is real evidence. *Against:* LLM self-reported confidence, which is uncalibrated and not evidence.
- **Vote on the resolved supplier, not the 13-digit registration number.** On poor scans the tiny 登録番号 was the most-disagreed field while every amount agreed. What matters is *which partner*, confirmed when at least one model's number exactly equals the master's for that partner.
- **Cascade, not always-three.** On realistic scans the tie-breaker was never needed: 2 calls per invoice.
- **LLM provider: any OpenAI-compatible API**, set with `LLM_BASE_URL` and `LLM_API_KEY`; nothing in the code is tied to one vendor. For this work I used a prepaid multi-model gateway I already had. I tested all 7 vision models it offered. GPT-6 Luna, Claude Haiku 5.5 and Muse Ember returned 402 (budget); Kimi K2.7 failed 21 of 36 calls. I benchmarked the reliable ones. A reseller cannot prove which model it serves, so for production I would contract a provider directly.
- **Docker Compose** runs the accounting API exactly as delivered plus the app: one command on any office PC. **Cloudflare:** the free plan cannot run containers (Containers needs Workers Paid), and the accounting system lives on the client's network (`localhost:8080`), so a public cloud copy can only register into a stand-in. The online version is a JavaScript port on Cloudflare Pages + D1 (free plan): the browser renders PDFs/photos to page images with pdf.js (the step the free plan cannot do), the Pages worker runs the same cascade, checks and decision, and D1 holds the ledger, the queue, a decide-lock and a copy of the mock accounting system (same rules and error codes). Invoices are read one at a time, so at most 2 AI calls run at once, as in Python. *The risk of two codebases drifting apart* is handled by tests: a parity test replays every cached benchmark AI answer (432 cases), plus edge cases and the accounting API's answers, through both versions and requires identical decisions, issues, wording and payloads; CI also checks the shared prompt and partner master are in sync. A real-browser end-to-end run (real AI) gave the same 8 / 1 / 3 outcome on the 12 samples.

**Benchmark** (`benchmark/results/LEADERBOARD.md`; 36 documents = 12 invoices × {as delivered, skewed/blurred/noisy copier scan, ~70 dpi low-res fax-like scan}):

| System | Wrong auto-registrations | Routing correct (clean / skew / low-res) | Field accuracy | Priced cost / invoice |
|---|---|---|---|---|
| **Default: DeepSeek + GLM → MiniMax tie-break** | **0** | 100% / 100% / 25%* | 98.4% | $0.0022 + DeepSeek |
| DeepSeek alone | 0 (1 before the low-res guard) | 100% / 100% / 25%* | 98.4% | DeepSeek only |
| GLM alone | 0 | 100% / 83% / 25%* | 97.8% | $0.0014 |
| MiniMax alone | 0 (1 before the low-res guard) | 83% / 75% / 25%* | 93.9% | $0.0026 |

\* On ~70 dpi scans everything goes to a person by design (see section 5). Honest reading: on realistic scans a single DeepSeek pass did as well as the cascade on this small sample. The second model is insurance (about $1.30/month at 1,000 invoices) against wrong dates or invoice numbers, which arithmetic cannot catch and 24 documents cannot rule out.

## 5. How you used AI, and how you checked it

**What you delegated to AI**

- **Reading invoices:** vision LLMs transcribe what is printed into a fixed JSON shape (prompt in `invoice_intake/core/extract.py`): issuer vs addressee (御中), copy dates as printed, △ means negative, list every handwritten mark separately and never apply it to printed fields.
- **Building:** I used Claude Code (an AI coding agent) to write most of the code, tests and documents, directing the design and reviewing the results. It also read the 12 invoice images to create the ground-truth labels, independently of the pipeline under test. Those labels are verified by arithmetic tests, and a human spot-check is still advisable.

**How you verified the output**

- **AI extraction, per invoice, at run time:** every amount is printed more than once, so code checks they all agree: qty × price = amount, Σ = 小計, tax per rate rounded down (the API's own rule), 小計 + 税 = 合計 = the boxed 御請求金額. A misread digit breaks at least one equality. Identity fields that arithmetic can't check are covered by two-vendor agreement, header vs footer invoice number, registration number + name against the partner master, date rules, and a scan-resolution floor. I chose arithmetic first because it needs no second source of truth and is exactly what the accounting system enforces, so anything that passes will not bounce.
- **The system as a whole:** a benchmark against labelled data, with the safety metric "wrong auto-registrations" ranked above accuracy. Every registered record of the final live run was compared field by field with the labels: **8/8 exact**.
- **AI-written code:** tests run the real accounting API's code in-process. They caught a real bug in the generated code: after a human edit, revalidation dropped the handwriting flags, so a handwritten due-date change could be approved without being acknowledged.

**A case where the AI got it wrong**

On the ~70 dpi version of invoice 05, **DeepSeek and GLM both read `MIT-2026-011` as `MT-2026-011`**, consistently in header and footer. Two models agreeing on the same wrong value defeats cross-checking, and DeepSeek alone would have registered it under the wrong number. It went to review only because the models happened to disagree on a different field. That's luck, not design. Fix: below 90 dpi (estimated for A4), agreement no longer counts as evidence and the invoice always goes to a person, with the form still pre-filled. I first set 120 dpi, but the live run flagged the real sample scan 07 (~108 dpi, read perfectly), so the floor now sits between what worked and what failed.

Also worth reporting:
- On 08, both default models read the red "→ 3/15 に変更" as a *bank-account* change. It sits on the bank line, but "3/15" reads as a date. It is routed to a person either way, which is the right outcome for ambiguous handwriting. When the two readers write the same scribble slightly differently, the reviewer now sees one card with both readings.
- The first Docker run blocked all three text PDFs. The container had no Japanese fonts, so pdfium rendered the page without any Japanese and dropped 個/式 from the text layer; the models faithfully returned empty units. The checks blocked registration (the API requires a unit). The image now installs a font, and the Docker build fails if Japanese text does not render.

## 6. Integrating with the accounting system

Constraints handled: dates normalised to `YYYY-MM-DD` (including 令和8年), integer JPY with △ discounts as negative lines, rate → `T10`/`T08`, unit required (missing unit = blocked), partner code only from the master, and the API's tax rule (per code, rounded down) re-implemented locally so we know the answer before calling it. API errors are never retried blindly: `DUPLICATE_INVOICE` marks the document as duplicate, and anything else goes to review with the API's message.

| Invoice | Result | How you handled it |
|---|---|---|
| 01, 02, 03 (text PDFs) | Registered ACC-0001..0003 | 02: 26 lines across 2 pages; 03: mixed 8%/10% recomputed per rate (6,067.2 → 6,067). |
| 04 | Registered ACC-0004 | Handwritten 受領 1/20 stamp recorded as a note, not used as the issue date. |
| 05, 06 | Registered ACC-0005/0006 | 06 printed as alias ヤマダ製作所 → P-1001 via registration number + alias. |
| 07 | **Blocked: duplicate** | Skewed re-scan of 01 (P-1001 YM-2026-0107). Caught before the API; also caught if 01 is still waiting for review. |
| 08 | **Needs review** | Handwritten change next to due date/bank line. A person decides; the edited due date is registered only after they acknowledge it. |
| 09 | **Needs review** | Printed total 147,497 ≠ 134,088 + 13,408 = 147,496 (supplier rounded the total). The API rejects it as printed; we never "fix" a supplier's bill silently. |
| 10 | **Needs review (blocked)** | 新星ロジスティクス (T9090009000909) not in the partner master → PARTNER_NOT_FOUND. The partner must be added in the accounting system first. |
| 11 | Registered ACC-0007 | 令和8年2月5日 → 2026-02-05. |
| 12 | Registered ACC-0008 | △30,000 discount as a −30,000 line; subtotal 540,000 matches. |

## 7. Cost, limits, and risk in production

- **Cost per invoice:** about $0.002–0.004 in LLM calls. Measured on the live run: GLM + the occasional MiniMax tie-break = $0.0206 for 12 invoices ($0.0017 each). DeepSeek's price was not published by the gateway; at ~1,600 input / ~800 output tokens, even priced like MiniMax it is ≤ $0.0024. Images dominate input tokens. Text-layer PDFs cost the same, because we still send the image for layout.
- **Monthly cost at 1,000 invoices per month:** about $2–4 LLM, plus $0 hosting on an existing office PC (or about $5–10 for a small VM). The real cost is human review: ~25% of the samples needed a person. At about 1–2 minutes each with the pre-filled screen, that's roughly 4–8 staff-hours a month, against typing all 1,000.
- **Processing time per invoice:** ~7 s median model latency, 10–20 s end to end. 12 invoices take about 2 minutes with 2 background workers, limited by the gateway's 3 parallel calls.
- **Where this breaks first:**
  1. **The LLM provider.** The gateway I used allows 3 parallel requests and ~30/min per account, which is about 12 invoices/min at 2.4 calls each. That's enough for 1,000/month, but a month-end batch competes with any other use of the account. Model availability was also unreliable: 3 models out of wallet, 1 failing 58% of calls. Mitigation: a direct provider contract and fallback models (already configurable).
  2. **One machine:** the work queue lives inside one process (SQLite + threads). More volume or several servers needs a shared queue and database.
  3. **Partner master gaps:** every new supplier blocks until staff add it.
  4. **SQLite + one process:** fine for one office, not for several concurrent sites.
  5. **Bad scans:** below 90 dpi nothing auto-registers, so a bad copier setting silently turns automation off. This should be monitored and alerted.
- **How you would find out if something was registered incorrectly:**
  - Every record keeps the raw output of each model and the audit trail, so any error can be traced to its source.
  - A weekly random 5% sample of auto-registered invoices goes to re-review, to measure the real error rate.
  - Reconcile against the bank payment run and supplier statements at month-end.
  - Alert on outliers: amount far above the supplier's usual, a due-date or bank change, a first invoice from a supplier.
  - Every human correction is a new labelled example. The benchmark re-runs on any prompt or model change, and cached calls carry a prompt fingerprint so stale results are never scored.

## 8. What you would do with another 8 hours

1. **Shadow run on real invoices** (`AUTO_REGISTER=false` for 2–4 weeks): staff approve everything while we measure auto-eligible accuracy on hundreds of real documents. Twelve samples prove the design, not the error rate, and nothing else should come before evidence.
2. **Japanese UI, per-user login and roles** (approver vs. clerk): the real users need it, and the audit trail is only as good as the identity behind it.
3. **Queue + email intake + per-supplier history checks** (usual invoice-number pattern, amount range, payment terms): this handles the month-end peak, and the history checks would have caught `MT-2026-011` from a supplier whose numbers always start `MIT-`, even on a scan above the resolution floor.
