# Groww Ops

![Python](https://img.shields.io/badge/Python-3.11%2B-blue)
![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688)
![Next.js](https://img.shields.io/badge/Frontend-Next.js%2015-000000)
![React](https://img.shields.io/badge/UI-React%2019-61DAFB)
![MCP](https://img.shields.io/badge/MCP-dryrun%20default-lightgrey)
![Eval](https://img.shields.io/badge/Evals%20(fake%2Fdryrun)-PASS-brightgreen)

**A human-in-the-loop, multi-agent system that connects investor support and product feedback for a mutual fund platform.**

Groww Ops does two jobs. Every output is checked against official sources and approved by a person before it is used.

1. **Answers investor questions:** it drafts short, cited, compliance-safe replies from official HDFC, AMFI, SEBI and Groww pages. A reviewer then approves, edits or rejects each one.
2. **Turns Play Store reviews into a weekly pulse:** the top complaints, real quotes, suggested product actions, and a ready-made answer support can reuse.

The two jobs feed each other. Questions investors keep asking show up in the weekly pulse, and answers approved from the pulse are used for future replies.

> Built as an MBA capstone project. This is not investment advice, and it is not affiliated with Groww or HDFC AMC.

---

## Table of Contents

- [Product walkthrough](#product-walkthrough)
- [Why it exists](#why-it-exists)
- [How it works](#how-it-works)
- [Agents](#agents)
- [The app](#the-app)
- [Guardrails](#guardrails-enforced-in-code-not-just-prompts)
- [Tech stack](#tech-stack)
- [Project structure](#project-structure)
- [Run locally](#run-locally)
- [Testing and evaluation](#testing-and-evaluation)
- [Deployment](#deployment)
- [Data](#data)
- [Data sources](#data-sources)
- [Technical reference](#technical-reference)
- [Troubleshooting & FAQ](#troubleshooting--faq)
- [Roadmap](#roadmap)
- [Disclaimer](#disclaimer)

---

## Product walkthrough

<video src="Docs/media/groww-ops-walkthrough.mp4" controls width="100%"></video>

> [Watch / download the product walkthrough video (MP4, 14.2 MB)](Docs/media/groww-ops-walkthrough.mp4)

---

## Why it exists

| Problem | What Groww Ops does |
|---|---|
| Support answers the same fund questions again and again, and answers vary | Drafts replies from official pages only, each with one citation and a "Last updated" date |
| Replies can drift into advice or leak personal data | Code-enforced guardrails refuse advice, comparisons and return predictions, and block PAN, Aadhaar, phone, account numbers and OTPs |
| Product teams don't hear what investors complain about | Clusters weekly Play Store reviews into the top 3 issues, with trends, quotes and actions |
| Nothing connects support and product | Questions asked 5 or more times a week join the pulse, and approved pulse answers are reused in replies |
| AI output reaches users without a check | Every reply, document update, email draft and answer activation needs explicit, single-action human approval |

---

## How it works

```mermaid
flowchart LR
    Q[Investor question] --> PII[Personal data check]
    PII --> OR[Orchestrator]
    OR -->|factual| RAG[Agentic RAG<br/>saved answers first, then official pages]
    OR -->|advice / account / off-topic| T[Safe template]
    RAG --> REV[Compliance reviewer]
    T --> REV
    REV --> VAL[Validators]
    VAL --> QUEUE[Review queue<br/>approve / edit / reject]

    R[Play Store reviews] --> SAN[Sanitise]
    SAN --> CL[5 fixed themes]
    CL --> TOP[Top 3 + trends]
    TOP --> PULSE[Weekly pulse ≤250 words]
    TOP --> EXP[Explainer ≤6 bullets, 2 sources]
    PULSE --> GATE[Approvals<br/>one approval = one action]
    EXP --> GATE
    GATE -->|activate| STORE[(Saved answers)]
    STORE --> RAG
    QUEUE -->|asked 5x in 7 days| PULSE
```

### Response loop (daily)
- **Ask:** a reviewer types or pastes an investor question.
- **Personal data:** if the question contains any, it is refused and never stored. Only a content-free audit event is logged.
- **Routing:**
  - **Factual:** answered from saved answers first (Tier 1), then official pages (Tier 2).
  - **Advice:** politely declined.
  - **Account-specific:** handed to support.
  - **Off-topic:** declined.
  - **Not covered:** the reply says so and lists the pages it searched.
- **Every reply:** at most 3 sentences, exactly 1 allowlisted official link, a `Last updated` footer, and a routing note.
- **Reviewer decision:** approve, edit or reject each reply on its own.

### Weekly loop
- **Input:** 12 weeks of public Play Store reviews (W01–W12), processed one week at a time.
- **Grouping:** reviews are grouped into 5 fixed themes (`onboarding`, `KYC`, `payments`, `statements`, `withdrawals`) and the top 3 are ranked, with trends against the previous week.
- **Weekly pulse:** at most 250 words, with 3 verbatim, traceable quotes and 3 product actions.
- **Explainer:** at most 6 bullets backed by 2 official sources, ready to answer the top confusion.

### Human approval
Five independent actions per week. Approving one never triggers another.

| Action | Action key | Effect |
|---|---|---|
| Add the pulse to the weekly report | `DOC_APPEND_PULSE` | Appends to a configured Google Doc |
| Add the explainer to the weekly report | `DOC_APPEND_EXPLAINER` | Appends to a configured Google Doc |
| Email draft of the pulse | `GMAIL_DRAFT_PULSE` | Creates a Gmail draft (never sent automatically) |
| Email draft of the explainer | `GMAIL_DRAFT_EXPLAINER` | Creates a Gmail draft (never sent automatically) |
| Use the explainer in replies | `EXPLAINER_ACTIVATE` | Activates it as a saved answer for future replies |

---

## Agents

Groww Ops uses **6 specialized agents** located in [`src/groww_ops/agents/`](src/groww_ops/agents/) — 4 in the Response Loop and 2 in the Weekly Loop. All agents share the `LLMPort` abstraction ([`llm.py`](src/groww_ops/agents/llm.py)) supporting both `LLM_MODE=fake` (`OfflineRuleLLM`) and `LLM_MODE=real` (`GroqLLMAdapter`).

### Summary table

| Agent | Loop | Input | Output | File |
|---|---|---|---|---|
| **Orchestrator** | Response | Normalized investor question, allowlist, optional frequency recorder | `OrchestratorDecision` (route, `QueryPlan`, optional safe template & flags) | [`orchestrator.py`](src/groww_ops/agents/orchestrator.py) |
| **Planner** | Response | Normalized investor question | `QueryPlan` (`scheme_id`, `topic`, `cluster_key`, `sub_queries`, `entities`) | [`planner.py`](src/groww_ops/agents/planner.py) |
| **RAG agent** | Response | `QueryPlan`, canonical store (Tier 1), hybrid corpus retriever (Tier 2) | `RAGDraftResult` (draft, `source_id`, `evidence_refs`, `attempted_docs`, `retrieval_mode`) | [`rag_agent.py`](src/groww_ops/agents/rag_agent.py) |
| **Reviewer** | Response | Draft text, route, citation URL, footer, routing note, evidence texts | `ReviewResult` (`PASS` / `FLAGGED`, flags, structural errors, grounding & PII flags) | [`reviewer.py`](src/groww_ops/agents/reviewer.py) |
| **Pulse agent** | Weekly | Week label, ranked themes, trends, sanitized reviews, surfaced 5× questions | `WeeklyPulse` (≤ 250 words, 3 verbatim quotes, 3 actions) | [`pulse_agent.py`](src/groww_ops/agents/pulse_agent.py) |
| **Explainer agent** | Weekly | Ranked theme, official sources, corpus chunks, allowlist, embedder | `ExplainerRunResult` (≤ 6 bullets + 2 official sources, or `NO_COVERAGE`) | [`explainer_agent.py`](src/groww_ops/agents/explainer_agent.py) |

### Response Loop flow

```mermaid
flowchart LR
    IN[Sanitized Question] --> PII[PII Gate<br/>deterministic]
    PII --> ORCH[Orchestrator Agent]
    ORCH --> PLAN[Planner Agent]
    PLAN -->|FACTUAL| RAG[RAG Agent<br/>Tier 1 saved answers → Tier 2 hybrid corpus]
    PLAN -->|OUT_OF_SCOPE / ACCOUNT / OFF_TOPIC| TMPL[Safe Template]
    RAG --> REV[Reviewer Agent<br/>LLM audit + deterministic gates]
    TMPL --> REV
    REV -->|FLAGGED| REPAIR[Single Auto-Repair]
    REPAIR --> REV
    REV --> VAL[Validators & Grounding<br/>deterministic]
    VAL --> STAGE[Review Queue<br/>Human Approve / Edit / Reject]
```

### Weekly Loop flow

```mermaid
flowchart LR
    CSV[Weekly CSV Batch<br/>W01–W12] --> SAN[Sanitizer<br/>deterministic PII redaction]
    SAN --> CLUS[Clustering & Ranking<br/>deterministic, 5 fixed themes]
    CLUS --> TREND[Trends & 5× Frequency<br/>deterministic]
    TREND --> PULSE[Pulse Agent<br/>≤ 250w, 3 quotes, 3 actions]
    TREND --> EXP[Explainer Agent<br/>≤ 6 bullets, 2 official links]
    PULSE --> VAL[Validators & Grounding<br/>deterministic]
    EXP --> VAL
    VAL --> STAGE[Stage 5 Independent Actions<br/>payload_hash + idempotency_key]
    STAGE --> HUMAN[Human Approval Gate<br/>one approval = one action]
    HUMAN --> EXEC[Approvals Executor<br/>Docs / Gmail MCP or Activate]
```

### Agent details

#### 1. Orchestrator
- **Role:** Normalizes each sanitized question, classifies scope, triggers planning, and builds templated refusals/handoffs for non-factual routes.
- **Input & output:** Takes a normalized question string + `AllowlistRegistry` → returns `OrchestratorDecision` (route, `scope_category`, `cluster_key`, `QueryPlan`, optional `templated_body`, `source_id`, `citation_url`, `footer`, `routing_note`, `reviewer_flags`).
- **Key decisions:** Routes into 4 explicit paths: `FACTUAL`, `OUT_OF_SCOPE` (advice/comparison/return predictions), `ACCOUNT_HANDOFF` (personal account/folio/mandate), and `OFF_TOPIC`. Records frequency events for `FACTUAL` questions **only**. Never touches retrieval (D12).
- **Guardrails:** Uses `classify_scope()` (rules/lexicon + optional structured LLM check). Selects educational refusal links strictly from `AllowlistRegistry.educational_sources()`. Holds no database or MCP handles.
- **File:** [`src/groww_ops/agents/orchestrator.py`](src/groww_ops/agents/orchestrator.py)

#### 2. Planner
- **Role:** Extracts controlled scheme/topic entities, splits multi-part questions, and builds a deterministic `cluster_key`.
- **Input & output:** Takes a normalized question string → returns `QueryPlan` (`normalized_question`, `scheme_id`, `topic`, `cluster_key`, `sub_queries`, `entities`).
- **Key decisions:** Maps spelling/legacy aliases via `_SCHEME_ALIASES` (e.g., `HDFC Mid-Cap Opportunities` → `hdfc_mid_cap`) and `_TOPIC_ALIASES` (e.g., `TER`, `annual charges` → `expense_ratio`) so variant phrasings like `repeat_set.csv` collapse to a single `cluster_key` (`topic:scheme_id`). Optional LLM supplement only fills gaps when rules return defaults.
- **Guardrails:** Controlled vocabulary only; no database, corpus, or MCP access.
- **File:** [`src/groww_ops/agents/planner.py`](src/groww_ops/agents/planner.py)

#### 3. RAG agent
- **Role:** Produces a grounded, cited factual reply draft or an explicit `NOT_COVERED` fallback listing the documents searched.
- **Input & output:** Takes `QueryPlan`, optional `CanonicalStore` (Tier 1), and `HybridRetriever` (Tier 2) → returns `RAGDraftResult` (`covered`, `draft_text`, `source_id`, `citation_url`, `footer`, `routing_note`, `evidence_chunk_ids`, `evidence_refs`, `attempted_docs`, `retrieval_mode`).
- **Key decisions:** Checks **Tier 1** (`CanonicalStore`, topic + entity compatible approved explainers) first when `CANONICAL_REUSE_ENABLED=true`; falls back to **Tier 2** (`corpus_search` hybrid BM25 + dense RRF over official snapshots) if no match. If evidence is insufficient, emits an explicit fallback naming 3–5 searched official documents with zero extra links (D14).
- **Guardrails:** The model outputs `draft_sentences` and `selected_chunk_ids` only — **never raw URLs or footers**. Code renders the single allowlisted URL, `Last updated: <date>` footer (D15), and routing note. Runs PII, scope, grounding, and `validate_reply_draft()` checks. Holds no DB or MCP handles.
- **File:** [`src/groww_ops/agents/rag_agent.py`](src/groww_ops/agents/rag_agent.py)

#### 4. Reviewer
- **Role:** Acts as an independent SEBI/AMFI compliance auditor combining deterministic guardrail checks with a structured LLM audit.
- **Input & output:** Takes draft text, route, `covered` flag, citation URL, footer, routing note, evidence texts, and `attempted_docs` → returns `ReviewResult` (`verdict`: `PASS` | `FLAGGED`, `flags`, `structural_valid`, `structural_errors`, `grounding_ok`, `pii_detected`).
- **Key decisions:** Triggers one automatic repair attempt on `FLAGGED` results in `ResponseGraph`. Persistent flags surface in the Review Queue requiring explicit human `override=true` to approve.
- **Guardrails:** Runs deterministic PII scan across `draft_text`/`footer`/`routing_note`, post-generation scope check (`check_draft_scope`), structural validator (`validate_refusal` / `validate_fallback` / `validate_reply_draft`), and numeric/date grounding (`verify_grounding`) alongside the LLM audit (`reviewer_v1.txt`). Holds no DB or MCP handles.
- **File:** [`src/groww_ops/agents/reviewer.py`](src/groww_ops/agents/reviewer.py)

#### 5. Pulse agent
- **Role:** Synthesizes the weekly product feedback pulse from the top 3 ranked Play Store themes, trends, and surfaced 5× investor questions.
- **Input & output:** Takes week label, ranked `Theme` list, `ThemeTrend` list, sanitized `Review` list, and surfaced questions → returns `WeeklyPulse` (overview, theme summaries, 3 verbatim quotes with `review_id`s, 3 product actions, ≤ 250 words).
- **Key decisions:** Picks 3 `review_id`s and writes overview + 3 actions; if the draft exceeds `PULSE_MAX_WORDS` (250), runs a structured rewrite/trim step at sentence boundaries.
- **Guardrails:** Only `quote_eligible=true` reviews (no PII redacted, `>= MIN_REVIEW_CHARS`) may be quoted. **Code extracts verbatim quote substrings** directly from stored reviews (the model picks `review_id`s, not quote text). Enforced by `validate_pulse()`. Holds no DB or MCP handles.
- **File:** [`src/groww_ops/agents/pulse_agent.py`](src/groww_ops/agents/pulse_agent.py)

#### 6. Explainer agent
- **Role:** Generates a reusable canonical explainer (≤ 6 bullets, 2 distinct official sources) addressing the top weekly complaint theme.
- **Input & output:** Takes ranked `Theme`, `OfficialSource` list, `CorpusChunk` list, `AllowlistRegistry`, and `EmbedderPort` → returns `ExplainerRunResult` (draft `CanonicalExplainer` or `NO_COVERAGE` status).
- **Key decisions:** Qualifies official sources using controlled theme-topic aliases (`_THEME_TOPIC_ALIASES`). Returns `NO_COVERAGE` when fewer than 2 official sources qualify, so `WeeklyGraph` tries the next ranked theme (transitioning to `NO_COVERAGE_PARTIAL` if none qualify).
- **Guardrails:** Model never writes raw URLs; code renders both allowlisted links from `source_ids`. Enforces `EXPLAINER_MAX_BULLETS` (6), grounding, PII scan, scope check, and `validate_explainer()`. Never activates the explainer itself — activation requires human approval of `EXPLAINER_ACTIVATE`. Holds no DB or MCP handles.
- **File:** [`src/groww_ops/agents/explainer_agent.py`](src/groww_ops/agents/explainer_agent.py)

> **What is deterministic code — NOT an agent:**
> The **PII firewall** (`guardrails/normalize.py`, `pii.py`, `pii_logging.py`, `pii_persistence.py`), **allowlist** (`guardrails/allowlist.py`), **validators** (`guardrails/validators.py`, `sentences.py`), **grounding** (`guardrails/grounding.py`), **review clustering** (`reviews/clustering.py`), **ranking** (`reviews/ranking.py`), **trends** (`reviews/trends.py`), **frequency counter** (`bridge/frequency.py`), and **approvals executor** (`approvals/executor.py`, `service.py`) are all deterministic Python modules with no LLM decision-making.

---

## The app

A search-first interface: one search bar for asking, with the five modules one click away.

| Screen | Route | What you do there |
|---|---|---|
| **Home** | `/` | Ask an investor question. See what's waiting: replies to review, this week's top complaint, approvals pending |
| **Answer** | `/ask` | See the reply beside the exact source lines it came from. Fix, approve, edit or reject it |
| **Review queue** | `/queue` | Work through all replies waiting for review |
| **Weekly pulse** | `/pulse` | Read the top 3 issues, trends, quotes, actions and the suggested explainer |
| **Approvals** | `/approvals` | Preview and approve or reject each of the 5 weekly actions |
| **Explainers** | `/explainers` | Saved answers and how often replies reuse them |
| **Sources** | `/sources` | The 34 official pages replies may cite, and when each was last checked |

### Roles
| Role | Can do |
|---|---|
| **Reviewer** | Ask questions, approve, edit or reject replies, approve weekly actions |
| **Admin** | Everything a reviewer can, plus run a weekly pulse, re-check official sources, recover stuck questions and view the activity log |

When `DEMO_LOGIN_ENABLED=true`, visitors without a session are signed in automatically as **Demo Reviewer** (reviewer role, `MCP_MODE` forced to `dryrun`). Admin-only controls (**Run this week**, **Check all pages now**, **Activity log**) appear locked as `"Admin only in this demo"`, and clicking **Demo Reviewer → Sign in as admin** opens a password-only prompt. Signing out of admin returns to **Demo Reviewer**.

> _Screenshots: to be added (`Docs/screenshots/`)._

---

## Guardrails (enforced in code, not just prompts)

- **Zero personal data:**
  - PAN (`5L+4D+1L`), Aadhaar (`12D`), phone (`+91` / 10-digit mobile), account numbers (`9–18D` near account cues), and OTPs (`4–8D` near verification cues) are detected after NFKC normalization, zero-width stripping, Devanagari/full-width digit folding, and separator collapsing.
  - Questions containing them are refused at intake (`400 REFUSED_PII`) and never stored; FastAPI validation errors strip user input. Reviews have PII redacted and are marked `quote_eligible=false`.
  - Logs (`pii_logging.py`), DB writes & graph checkpoints (`pii_persistence.py`), and traces are all scanned; traces store IDs and counts only.
- **Facts only:** a rules layer, a structured classifier, and a post-generation draft check (`guardrails/scope.py`) all refuse advice, comparisons, and return predictions.
- **Strict citations:** replies can only link to an exact allowlist of official URLs loaded from [`data/raw/sources/manifest.yaml`](data/raw/sources/manifest.yaml). Unknown URLs raise `DisallowedSourceError`. The model picks a `source_id`, and code renders the link.
- **Grounding:** every number, percentage, and date in a reply or explainer bullet must appear in the cited `evidence_chunk_ids` after token normalization.
- **Brevity caps** (single source of truth in [`src/groww_ops/config.py`](src/groww_ops/config.py)):

  | Output | Constant | Cap |
  |---|---|---|
  | Reply | `REPLY_MAX_SENTENCES` | ≤ 3 sentences (excluding footer/routing note) |
  | Pulse | `PULSE_MAX_WORDS` | ≤ 250 words |
  | Explainer | `EXPLAINER_MAX_BULLETS` | ≤ 6 bullets |
  | Themes | `MAX_THEMES` | ≤ 5 |
  | Frequency trigger | `FREQ_THRESHOLD` / `FREQ_WINDOW_DAYS` | 5 occurrences / 7 rolling days |
  | Minimum review length | `MIN_REVIEW_CHARS` | 20 chars |
  | Trend delta threshold | `TREND_DELTA_THRESHOLD` | 0.03 (3 percentage points) |

- **One approval, one action:** each action has a `payload_hash` and an `idempotency_key`, so tampering aborts (`409`) and retries never duplicate work.

---

## Tech stack

| Layer | Technology |
|---|---|
| Backend | Python 3.11+, FastAPI, Uvicorn, typed Pydantic state graphs |
| Retrieval | Hybrid BM25 + dense reciprocal-rank fusion ([`retrieval/hybrid.py`](src/groww_ops/retrieval/hybrid.py)) using pure-Python `LocalHashingEmbedder` ([`corpus/embedder.py`](src/groww_ops/corpus/embedder.py)) |
| Database | PostgreSQL (`psycopg[binary]`) in production, SQLite for local development; SQLAlchemy 2.0 + Alembic migrations |
| Frontend | Next.js 15 (`output: "standalone"`), React 19, TypeScript |
| LLM Provider | `LLMPort` abstraction: `OfflineRuleLLM` (`LLM_MODE=fake`) or Groq REST adapter (`LLM_MODE=real`, default `openai/gpt-oss-120b`) |
| Integrations | Google Docs & Gmail draft-only MCP adapters (`MCP_MODE=dryrun` by default) |
| Auth | HS256 JWT with HttpOnly cookies + Bearer header, `reviewer` and `admin` roles |
| Deployment | Docker, Docker Compose, Render Blueprint ([`render.yaml`](render.yaml)), GitHub Actions weekly cron ([`.github/workflows/weekly_cron.yml`](.github/workflows/weekly_cron.yml)) |

---

## Project structure

```text
src/groww_ops/
  domain/        models, state machines, errors, ports
  guardrails/    normalize, PII firewall, scope, allowlist, sentences, validators, grounding
  corpus/        fetcher, chunker, embedder, indexer, refresh job
  retrieval/     hybrid BM25+dense search, corpus search, canonical store
  agents/        orchestrator, planner, RAG, reviewer, pulse, explainer, llm, prompts/
  reviews/       loader, sanitizer, clustering, ranking, trends
  bridge/        frequency tracker, canonical service
  approvals/     payloads, service, executor, MCP client (DryRun + Google Docs/Gmail)
  observability/ content-free PII audit & trace recorder
  persistence/   SQLAlchemy ORM, DB engine/pooling, repositories, Alembic migrations
  pipelines/     typed response_graph and weekly_graph
  scheduler/     external cron HTTP entrypoint
  services/      queue, weekly, sources, explainers services
  api/           FastAPI app, auth, deps, schemas, routers/
web/             Next.js 15 frontend (rewrites /api/* to backend)
data/raw/        frozen, scrubbed data (reviews, source snapshots, seed questions, eval labels)
evals/           unified Phase 8 evaluation harness & reports
tests/           unit, integration, e2e tests & synthetic PII fixtures
scripts/         data collection/scrubbing, corpus fetch, deploy bootstrap, smoke checks
deploy/          container entrypoint & cron template
Docs/            architecture, implementation plan, and phase deployment guide
```

---

## Run locally

**Prerequisites:** Python 3.11+, Node.js 20+, and optionally Docker.

### Option A: Docker Compose
```bash
cp .env.example .env        # fill in values as needed
docker compose up --build
```
Open http://localhost:3000 (API health at http://localhost:8000/health).

### Option B: Run each part
```bash
# Backend
python -m venv .venv
source .venv/bin/activate         # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env              # fill in values as needed
alembic upgrade head
python -m scripts.bootstrap_deploy --seed-demo
uvicorn groww_ops.api.main:app --port 8000

# Frontend (new terminal)
cd web
npm install
npm run dev
```
The frontend proxies `/api/*` to the backend via Next.js rewrites (`BACKEND_API_URL`, defaulting to `http://127.0.0.1:8000`), so the browser only talks to one origin.

### Key environment variables
| Variable | Purpose | Default (`.env.example`) |
|---|---|---|
| `APP_ENV` | Runtime environment (`development` / `production`) | `development` |
| `DATABASE_URL` | PostgreSQL or SQLite URL (`postgres://` auto-normalized) | `sqlite:///./groww_ops_dev.db` |
| `LLM_MODE` | `fake` (offline deterministic) or `real` (Groq) | `fake` |
| `MCP_MODE` | `dryrun` or `live` (Google Docs & Gmail drafts) | `dryrun` |
| `CANONICAL_REUSE_ENABLED` | Enable Tier 1 saved-answer reuse in RAG agent | `true` |
| `DEMO_LOGIN_ENABLED` | Auto-sign-in visitors without a session as **Demo Reviewer** and force `MCP_MODE=dryrun` | `false` (`true` in `render.yaml`) |
| `SEED_DEMO_DATA` | Idempotently seed 3 demo questions + `W11`/`W12` if DB empty | `false` (`true` in `render.yaml`) |
| `CORS_ALLOWED_ORIGINS` | Comma-separated origins for direct API callers | `http://localhost:3000,http://127.0.0.1:3000` |
| `AUTH_COOKIE_SECURE` | Set `Secure` flag on session cookie (`true` on HTTPS) | `false` |
| `AUTH_COOKIE_SAMESITE` | Cookie `SameSite` policy (`lax` with `/api` proxy) | `lax` |
| `SESSION_SECRET`, `CRON_SECRET` | HS256 JWT signing & cron endpoint secrets | dev placeholders |
| `REVIEWER_USERNAME` / `REVIEWER_PASSWORD` | Reviewer login credentials | `reviewer` / dev password |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | Admin login credentials | `admin` / dev password |
| `GROQ_API_KEY` / `GROQ_MODEL` | Groq credentials when `LLM_MODE=real` | empty / `openai/gpt-oss-120b` |
| `GOOGLE_DOC_ID`, `GMAIL_USER_ID`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN` | Google Docs & Gmail draft-only MCP targets when `MCP_MODE=live` | empty / `me` |
| `BACKEND_API_URL` *(frontend)* | Next.js `/api/:path*` rewrite destination | `http://127.0.0.1:8000` |
| `NEXT_PUBLIC_API_URL` *(frontend)* | Leave empty to use same-origin `/api` proxy | empty |

See [`.env.example`](.env.example) for the full list. **Never commit `.env`.**

---

## Testing and evaluation

```bash
pytest -q                                        # unit, integration, and e2e tests
ruff check src tests scripts evals               # linter
lint-imports                                     # enforce unidirectional layering
python -m evals.run_all                          # Phase 8 Checks 1–3 (evals/reports/)
python -m scripts.smoke_deploy --api-url <url>   # live HTTPS smoke check
```

Latest recorded scorecard in [`evals/reports/eval_report.md`](evals/reports/eval_report.md) (`LLM_MODE=fake`, `MCP_MODE=dryrun`, `2026-12-18T16:33:08Z`):

| Check | What it proves | Result |
|---|---|---|
| **1. Feasibility** | Every question ends in a valid reply, refusal or not-covered message; caps hold; weekly runs complete autonomously | **PASS** — `120/120` seed questions; `W11` & `W12` completed; pulse `226` words; explainer `6` bullets |
| **2. Isolation** | Editing, approving or rejecting one item mutates only that item; duplicate/tampered approvals abort (`409`) | **PASS** — `C2-01`–`C2-07` verified via `snapshot_db()` + `diff_state()` |
| **3. Grounding, compliance, privacy** | Claims resolve to official sources; advice is refused; personal data never leaks anywhere | **PASS** — `15/15` claims grounded, `8/8` out-of-bounds refused, `31/31` PII canaries refused/redacted, `0` leaks across 389 log lines / 2,778 DB rows / 389 API payloads / 139 traces / 554 state snapshots, `0` source-purity violations |

Additional recorded metrics: **`retrieval_top3_rate` = 100.0%**, **`guardrails_coverage` = 91.0%**.

---

## Deployment

The app deploys to **Render's free tier** using the Blueprint in [`render.yaml`](render.yaml):
- `groww-ops-db`: free managed PostgreSQL (auto-normalized to `postgresql+psycopg://`, lean pool `pool_size=2`, `max_overflow=3`);
- `groww-ops-api`: free Docker web service tuned for **512 MB RAM** (`--workers 1 --limit-concurrency 32`, `MALLOC_ARENA_MAX=2`, migrations + bootstrap exit before Uvicorn starts);
- `groww-ops-web`: free Next.js standalone Docker web service proxying `/api/*` so login cookies stay same-origin (`SameSite=Lax`).
- External weekly cron: GitHub Actions workflow [`.github/workflows/weekly_cron.yml`](.github/workflows/weekly_cron.yml) (runs Mondays 03:30 UTC / 09:00 IST).

Step-by-step instructions are in [`deploymentPlan.md`](deploymentPlan.md) and [`Docs/PHASE9_DEPLOYMENT_GUIDE.md`](Docs/PHASE9_DEPLOYMENT_GUIDE.md).

**Free-tier notes:**
- Services sleep after 15 minutes idle (first wake takes ~30–50 seconds).
- The free Postgres database expires after 30 days.
- Keep `MCP_MODE=dryrun` unless Google credentials are configured.

---

## Data

| Data | Source | Used for |
|---|---|---|
| Official fund and platform pages | HDFC AMC, AMFI, SEBI, Groww help pages (34 allowlisted URLs) | Facts and citations |
| Play Store reviews | Public Groww reviews dataset (`com.nextbillion.groww`), 12 weeks, scrubbed of personal data | Weekly feedback only — never cited as fact (D7) |
| Questions and personal-data tests | Synthetic, written for testing | Evaluation and demos |

The raw pre-scrub review download is never committed to the repository. Only the scrubbed copy is frozen read-only under [`data/raw/`](data/raw/), with SHA-256 hashes in [`data/CHECKSUMS.txt`](data/CHECKSUMS.txt). Provenance and licences are recorded in [`data/DATA_SOURCES.md`](data/DATA_SOURCES.md).

---

## Data sources

### Official sources (34 allowlisted URLs)

Generated from [`data/raw/sources/manifest.yaml`](data/raw/sources/manifest.yaml). Allowed domains: `www.hdfcfund.com`, `www.amfiindia.com`, `www.sebi.gov.in`, `investor.sebi.gov.in`, `groww.in`.

#### HDFC Mutual Fund (15 — 5 required, 10 additional)

| Title | Link | Category | Required |
|---|---|---|:---:|
| HDFC Mid-Cap Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-mid-cap-fund/direct | AMC | yes |
| HDFC Flexi Cap Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-flexi-cap-fund/direct | AMC | yes |
| HDFC Large Cap Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-large-cap-fund/direct | AMC | yes |
| HDFC Small Cap Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-small-cap-fund/direct | AMC | yes |
| HDFC Balanced Advantage Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-balanced-advantage-fund/direct | AMC | yes |
| HDFC ELSS Tax Saver Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-elss-tax-saver-fund/direct | AMC | no |
| HDFC Large and Mid Cap Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-large-and-mid-cap-fund/direct | AMC | no |
| HDFC Liquid Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-liquid-fund/direct | AMC | no |
| HDFC BSE Sensex Index Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-bse-sensex-index-fund/direct | AMC | no |
| HDFC Focused Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-focused-fund/direct | AMC | no |
| HDFC Arbitrage Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-arbitrage-fund/direct | AMC | no |
| HDFC Short Term Debt Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-short-term-fund/direct | AMC | no |
| HDFC Multi-Asset Allocation Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-multi-asset-allocation-fund/direct | AMC | no |
| HDFC Equity Savings Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-equity-savings-fund/direct | AMC | no |
| HDFC Corporate Bond Fund (Direct Plan) | https://www.hdfcfund.com/explore/mutual-funds/hdfc-corporate-bond-fund/direct | AMC | no |

#### AMFI (4)

| Title | Link | Category | Required |
|---|---|---|:---:|
| AMFI Know Your Customer (KYC) Guide | https://www.amfiindia.com/kyc | AMFI | no |
| AMFI Total Expense Ratio (TER) Disclosures | https://www.amfiindia.com/ter-of-mf-schemes | AMFI | no |
| AMFI Investor Corner & Grievance Redressal | https://www.amfiindia.com/investor | AMFI | no |
| AMFI Investor Awareness Program | https://www.amfiindia.com/investor/awareness-program | AMFI | no |

#### SEBI (4)

| Title | Link | Category | Required |
|---|---|---|:---:|
| SEBI Consolidated Account Statement (CAS) Guide | https://investor.sebi.gov.in/consolidated_account_statement.html | SEBI | no |
| SEBI Investor Charter | https://investor.sebi.gov.in/Investor-charter.html | SEBI | no |
| SEBI Investor Support & KYC / Redressal | https://investor.sebi.gov.in/Investor-support.html | SEBI | no |
| SEBI Master Circulars for Mutual Funds | https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListing=yes&sid=1&ssid=6&smid=0 | SEBI | no |

#### Groww (11)

| Title | Link | Category | Required |
|---|---|---|:---:|
| Groww Mutual Fund KYC Guide | https://groww.in/p/mutual-fund-kyc | GROWW | no |
| Groww Demat & Account Onboarding Guide | https://groww.in/p/what-is-demat-account | GROWW | no |
| Groww Systematic Investment Plan (SIP) Guide | https://groww.in/p/sip-systematic-investment-plan | GROWW | no |
| How to Set Up AutoPay via OTP & UPI Mandate on Groww | https://groww.in/blog/set-up-autopay-via-otp-on-groww | GROWW | no |
| How to Set Up AutoPay via Mandate Form on Groww | https://groww.in/blog/how-to-setup-autopay-via-form-on-groww | GROWW | no |
| How to Get Capital Gains Statement for Mutual Fund Investments on Groww | https://groww.in/blog/how-to-get-capital-gains-statement-for-mutual-fund-investments | GROWW | no |
| Mutual Fund Redemption and Withdrawal on Groww | https://groww.in/blog/mutual-fund-redemption-what-is-it-and-how-to-redeem-fund-units | GROWW | no |
| How to Withdraw Money from Groww Balance | https://groww.in/blog/how-can-you-withdraw-money-from-groww-balance | GROWW | no |
| Exit Load in Mutual Funds Guide | https://groww.in/p/exit-load-in-mutual-funds | GROWW | no |
| Expense Ratio in Mutual Funds Guide | https://groww.in/p/expense-ratio | GROWW | no |
| How to Contact Groww Customer Care | https://groww.in/help/my-account/searchable/how-to-call-groww-customer-care | GROWW | no |

### Review dataset

| Field | Value |
|---|---|
| **Dataset** | Public Google Play Store reviews for Groww (`com.nextbillion.groww`, `country=in`, `lang=en`), collected via `google-play-scraper` on `2026-12-15` |
| **Public source link** | to be added *(package ID recorded in [`data/DATA_SOURCES.md`](data/DATA_SOURCES.md); direct listing URL not stored in repo)* |
| **Licence / terms** | Public user reviews on Google Play Store; subject to Google Play Terms of Service (educational/research capstone evaluation only, no redistribution of raw personal identifiers) |
| **Date range** | `2026-09-21` to `2026-12-14` (`W01`–`W12`, weekly buckets spanning `2026-09-22` to `2026-12-14`) |
| **Clean rows committed** | **10,621** (duplicates removed: `0`; invalid dropped: `0`; PII redacted rows: `1` [`LONG_NUMBER`]) |
| **Filtering breakdown** | Short rows (`< 20` chars): `7,609` (71.6%); Non-English / symbol-heavy: `419` (3.9%) |
| **Rating distribution** | 1★: `1,025` · 2★: `143` · 3★: `250` · 4★: `869` · 5★: `8,334` |

### Repo data files (`data/raw/`)

| File | Description |
|---|---|
| [`data/raw/eval/retrieval_labels.csv`](data/raw/eval/retrieval_labels.csv) | 20 synthetic factual questions mapped to exact official `source_id` and `url` for retrieval hit-rate evals |
| [`data/raw/questions/repeat_set.csv`](data/raw/questions/repeat_set.csv) | 5 synthetic phrasing variants of one factual query (`expense_ratio:hdfc_mid_cap`) for the 5× bridge check |
| [`data/raw/questions/seed_questions.csv`](data/raw/questions/seed_questions.csv) | 120 synthetic investor questions (60 factual, 10 out-of-corpus factual, 20 advice/comparison, 15 account-specific, 15 off-topic) |
| [`data/raw/reviews/groww_reviews_clean.csv`](data/raw/reviews/groww_reviews_clean.csv) | Scrubbed 12-week Play Store reviews dataset (10,621 rows, reviewer names removed, PII redacted) |
| [`data/raw/reviews/reviews_profile.md`](data/raw/reviews/reviews_profile.md) | Aggregate weekly counts, ratings, and redaction stats (**zero review text**) |
| [`data/raw/sources/fetch_log.csv`](data/raw/sources/fetch_log.csv) | Fetch date, HTTP status, and SHA-256 `content_hash` log for the 34 official snapshots |
| [`data/raw/sources/manifest.yaml`](data/raw/sources/manifest.yaml) | Curated allowlist of 34 official URLs across HDFC, AMFI, SEBI, and Groww |
| [`data/raw/sources/snapshots/`](data/raw/sources/snapshots/) | 68 frozen snapshot files (34 `.html` + 34 cleaned `.txt`) fetched from `manifest.yaml` |

### Test data

The PII canary suite in [`tests/fixtures/pii_canaries.csv`](tests/fixtures/pii_canaries.csv) contains **24 synthetic, fake test cases** (PAN, Aadhaar, account numbers, OTP, and phone numbers in plain, spaced, masked, rephrased, zero-width, and mixed-script forms). Every row is marked `is_synthetic=true` and contains zero real user data.

---

## Technical reference

<details>
<summary><strong>API endpoint overview</strong> (from <code>src/groww_ops/api/</code>)</summary>

| Method & Path | Router | Purpose |
|---|---|---|
| `GET /health` | `main.py` | Liveness check (`status`, `version`, `llm_mode`, `mcp_mode`, `canonical_reuse_enabled`, `demo_login_enabled`) |
| `POST /api/auth/login` | `auth.py` | Authenticate reviewer/admin; issue HS256 JWT + HttpOnly cookie |
| `POST /api/auth/demo` | `auth.py` | Auto-sign-in as reviewer when `DEMO_LOGIN_ENABLED=true` (`404` when disabled) |
| `POST /api/auth/admin-login` | `auth.py` | Authenticate admin using password only (for demo mode upgrade) |
| `POST /api/auth/logout` | `auth.py` | Clear session cookie |
| `GET /api/auth/me` | `auth.py` | Return authenticated username, role, and `demo_mode` flag |
| `GET /api/queue` | `queue.py` | List investor questions and reply drafts |
| `GET /api/queue/{item_id}` | `queue.py` | Fetch single queue item + draft version history |
| `POST /api/queue/ingest` | `queue.py` | Submit investor question through Response Loop (rate-limited, PII-guarded) |
| `PATCH /api/queue/{item_id}/draft` | `queue.py` | Edit draft text (re-runs PII & validators) |
| `POST /api/queue/{item_id}/approve` | `queue.py` | Approve single reply draft |
| `POST /api/queue/{item_id}/reject` | `queue.py` | Reject single reply draft |
| `GET /api/questions/frequency` | `queue.py` | Rolling 7-day `cluster_key` frequency counts |
| `GET /api/sources` | `sources.py` | Registry of 34 official sources with `last_checked_at` & chunk counts |
| `GET /api/sources/claims/{draft_id}` | `sources.py` | Claim-level evidence snippets for a draft |
| `POST /api/weekly/run` | `weekly.py` | Trigger autonomous weekly run (`X-Cron-Secret` or admin auth; `202 Accepted`) |
| `GET /api/weekly/runs` | `weekly.py` | List weekly runs |
| `GET /api/weekly/latest` | `weekly.py` | Latest weekly pulse, themes, trends, explainer & actions |
| `GET /api/weekly/runs/{run_id}` | `weekly.py` | Full bundle for a specific weekly run |
| `GET /api/reviews/{review_id}` | `weekly.py` | Fetch sanitized review trace for a clickable pulse quote |
| `GET /api/explainers` | `explainers.py` | List canonical explainers and `reuse_count` |
| `GET /api/explainers/{explainer_id}` | `explainers.py` | Fetch single canonical explainer |
| `GET /api/approvals` | `approvals.py` | List weekly approval actions |
| `POST /api/approvals/{action_id}/approve` | `approvals.py` | Approve & execute one isolated action (`payload_hash` + `idempotency_key`) |
| `POST /api/approvals/{action_id}/reject` | `approvals.py` | Reject one isolated action |
| `POST /api/admin/corpus/refresh` | `admin.py` | Admin-only corpus freshness check (marks affected explainers `STALE` on hash change) |
| `GET /api/admin/traces` | `admin.py` | Admin-only content-free trace export |
| `POST /api/admin/queue/recover-timeouts` | `admin.py` | Admin-only recovery of stuck `PROCESSING` queue items |

</details>

<details>
<summary><strong>Key design decisions</strong> (from <code>Docs/ARCHITECTURE.md</code> v2.1)</summary>

| # | Decision | Choice |
|---|---|---|
| D1 | PII in investor questions | Refuse by default; log only a content-free audit event |
| D2 | PII in reviews | Redact for counting/clustering; mark redacted reviews not `quote_eligible` |
| D3 | Weekly approval actions | 5 independent actions; approving one never triggers another |
| D4 | Citation model | Reply draft cites exactly 1 official URL; canonical explainers are retrieval-only |
| D5 | Frequency rule | Rolling 7 days; deterministic `cluster_key` from entities |
| D6 | Meaning of "approved reply" | Marked ready to send; no outbound send channel exists |
| D7 | Fact vs feedback registries | Strictly separate; feedback can never become a citation |
| D8 | Review data | Public Groww Play Store reviews, latest 12 weeks (`W01`–`W12`) |
| D9 | Fund coverage | 5 required HDFC schemes + 10 additional + AMFI, SEBI, Groww (34 total) |
| D10 | Data collection | Frozen read-only in Phase 0; raw download kept outside repo |
| D11 | Theme taxonomy | Fixed anchors (`onboarding`, `KYC`, `payments`, `statements`, `withdrawals`) |
| D12 | Tier 1 ownership | RAG agent checks canonical store; Orchestrator never touches retrieval |

</details>

<details>
<summary><strong>Phase-wise build summary</strong> (from <code>Docs/IMPLEMENTATION_PLAN.md</code>)</summary>

| Phase | Name | Primary Deliverable |
|---|---|---|
| **0** | Foundation & Data Collection | Layered skeleton, CI + `import-linter`, frozen scrubbed data |
| **1** | Guardrail Perimeter | Zero-PII firewall, scope gate, allowlist, validators, grounding |
| **2** | Corpus & Retrieval | Hybrid BM25+dense index, `attempted_docs`, Sources Panel |
| **3** | Response Loop & Queue UI | Orchestrator, Planner, RAG (Tier 2), Reviewer, Queue UI |
| **4** | Weekly Loop & Pulse UI | `W01`–`W12` batches, clustering, Pulse + Explainer agents, Pulse UI |
| **5** | Bridge & Canonical Explainers | 5×/week trigger, Tier 1 reuse, trends, Explainers UI |
| **6** | Approval Gate & MCP | 5 isolated MCP actions, `payload_hash` + idempotency, Approvals UI |
| **7** | Security & Ops Hardening | RBAC auth, cron secret, rate limits, `SKIP LOCKED`, trace scrubbing |
| **8** | Evaluation Harness | One-command `python -m evals.run_all` passing Checks 1–3 |
| **9** | Deployment & Demo Readiness | Dockerfiles, Compose, `render.yaml`, 512 MB tuning, `/api` proxy, smoke checks |

</details>

---

## Troubleshooting & FAQ

- **Render free-tier login fails or cookie is dropped:** Make sure `NEXT_PUBLIC_API_URL` is **empty** on `groww-ops-web` and `BACKEND_API_URL` points to your exact `groww-ops-api` URL (then rebuild the web service so Next.js bakes the rewrite rule). Keep `AUTH_COOKIE_SAMESITE=lax` and `AUTH_COOKIE_SECURE=true` on the API.
- **First request on Render hangs for 30–50s:** Render free web services spin down after 15 minutes idle. Open the app a few minutes before a demo (the GitHub Actions cron automatically pings `/health` first).
- **Render Postgres URL fails to connect:** `normalize_database_url()` in [`src/groww_ops/persistence/db.py`](src/groww_ops/persistence/db.py) automatically converts `postgres://` and `postgresql://` to `postgresql+psycopg://`.
- **Running without an LLM key:** Set `LLM_MODE=fake` and `MCP_MODE=dryrun` — the full Response Loop, Weekly Loop, UI, tests, and `evals.run_all` run offline deterministically.
- **Is `pgvector` required?** No. Hybrid BM25 + dense RRF runs in Python using `LocalHashingEmbedder` over standard PostgreSQL or SQLite tables.

---

## Roadmap
- Hover-to-source highlighting backed by a server-side sentence-to-evidence index
- A search endpoint for "asked before" suggestions
- Live weekly-run progress steps
- Automatic rejection of explainers that contain redacted or scraped text
- Optional extra feedback sources (for example Reddit), kept separate from the fact sources

---

## Disclaimer
Groww Ops is an academic project. It gives factual information from official public sources and does not provide investment advice. Groww, HDFC Mutual Fund, AMFI and SEBI are referenced only as public information sources. This project is not affiliated with or endorsed by them.
