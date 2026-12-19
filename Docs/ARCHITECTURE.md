# ARCHITECTURE.md: Groww Support & Product Feedback Multi-Agent System

Version 2.1 (v2.0 plus the eight review fixes listed in section 18). Implements `PROBLEMSTATEMENT.md`. This version merges the original architecture, the gap review, the modular code layout, the phase-wise plan, and the revised data strategy (single data-collection phase, 12 weeks of reviews, up to 30 official fund sources).

---

## Table of Contents

1. Purpose and Scope
2. Design Decisions
3. Architectural Principles
4. System Topology
5. Repository Layout (Modular)
6. Data Strategy
7. Module Specifications
8. Data Model
9. State Machines
10. API Surface
11. UI Views
12. Rule-to-Code Enforcement Map
13. Evaluation Architecture
14. Configuration and Deployment
15. Phase-Wise Implementation Plan
16. Risks and Open Items
17. Appendix: Gap Review Changelog
18. Appendix: v2.1 Review Changelog

---

## 1. Purpose and Scope

A deployed web application that closes the loop between **Support** and **Product/Growth** for a mutual fund investment platform.

- **Response Loop:** retail investor questions become cited, compliance-checked reply drafts through an Orchestrator, an Agentic RAG agent, and a Reviewer agent. A human approves, edits, or rejects every draft.
- **Weekly Loop:** Play Store reviews are clustered into at most 5 themes. The top 3 become a one-page weekly pulse (at most 250 words, 3 verbatim quotes, 3 action ideas) plus a canonical explainer (at most 6 bullets, 2 official links).
- **Bridge:** a question asked 5 times in a week surfaces in the pulse; an approved explainer becomes a reusable canonical source for the Response Loop.
- **Human gate:** nothing is written to Google Docs, drafted in Gmail, or activated without explicit approval of that specific action.

**In scope:** mutual fund and platform facts from official sources; Play Store review feedback; five UI views; evaluation suite; deployment.

**Out of scope (deferred):** stocks, Reddit or other social feedback, any outbound send channel, multi-tenant support, analytics beyond the pulse.

---

## 2. Design Decisions

| # | Decision | Choice | Reason |
|---|---|---|---|
| D1 | PII in investor questions | Refuse by default; store only a content-free audit event (category, loop, timestamp) | Satisfies zero-PII storage while proving refusal in evaluation |
| D2 | PII in reviews | Redact for counting and clustering; mark redacted reviews not quote-eligible | Quotes stay verbatim; no PII stored |
| D3 | Weekly approval actions | Five independent actions: pulse to Doc, explainer to Doc, pulse to Gmail draft, explainer to Gmail draft, explainer activation | Approving one must never trigger another |
| D4 | Citation model | A reply draft cites exactly 1 official URL. Canonical explainers are a retrieval source only | Matches the strict-citation rule |
| D5 | Frequency rule | Rolling 7 days; cluster key built deterministically from extracted entities, not embedding similarity | Makes the 5x threshold testable |
| D6 | Meaning of "approved reply" | Marked ready to send; no outbound channel exists | Nothing is sent without a human |
| D7 | Fact sources vs feedback sources | Two separate registries. Facts: official only. Feedback: Play Store reviews (primary and required) | A feedback source can never become a citation |
| D8 | Review data | Public Groww reviews dataset, latest 12 weeks, processed as weekly batches | No private data available; 12 weeks enables trend notes |
| D9 | Fund coverage | 5 required HDFC schemes first, up to 30 funds total, plus AMFI, SEBI, Groww pages | Scales with one registry entry per fund |
| D10 | Data collection | One phase (Phase 0). The original reviews download stays outside the repo; a scrubbed copy is frozen read-only; full loading happens only after guardrails exist | Private data cannot sit in committed or deployed files |
| D11 | Theme taxonomy | Fixed anchors (onboarding, KYC, payments, statements, withdrawals); clustering assigns to anchors | Themes are comparable across 12 weeks |
| D12 | Tier 1 ownership | The RAG agent checks the canonical store; the Orchestrator never touches retrieval | Single owner, no diagram ambiguity |
| D13 | Weekly pulse and explainer editing | Regenerate-only: reject, then re-run. No edit endpoint | Spec requires approve or reject only; avoids a manual bypass of the validators |
| D14 | Fallback reply format | Up to 2 sentences plus a separate `Searched:` line listing the top 3 to 5 documents inspected; that line is excluded from the 3-sentence cap, like the footer | Stays readable with 30+ sources |
| D15 | Footer label | `Last updated: <date>`, where the date is the last verification of the cited source | Matches the problem statement wording |
| D16 | Bridge clock | The 5x check always uses the current `ClockPort` time, never review dates; question aliases map to one cluster key | Historical review weeks and live questions never mismatch |
| D17 | Refusals are reviewable | Refusal, handoff, and not-covered replies carry reviewer flags and a compliance verdict, and can be approved, edited, or rejected | Queue must show flags such as Flagged: User asked for advice |

---

## 3. Architectural Principles

1. **Code-enforced scope and privacy.** PII handling and facts-only scope live in deterministic middleware, validators, and schemas. Prompts are a second line, never the only one.
2. **Strict provenance.** Every factual claim resolves to an exact allowlisted official URL (or a Play Store `review_id` for feedback). Unknown URLs raise `DisallowedSourceError`.
3. **Human gate with action isolation.** One approval equals one effect. Only the approvals service can call MCP.
4. **Explicit fallbacks.** When facts are not covered, the system says so and names the documents it searched.
5. **Closed-loop intelligence.** Frequent questions inform the pulse; approved explainers inform answers.
6. **Layered dependencies, one direction.** `domain` <- `guardrails` <- `corpus`/`retrieval` <- `agents` <- `pipelines` <- `services` <- `api`. Enforced by an import-linter test in CI.
7. **Ports and adapters.** LLM, embeddings, MCP, clock, database, and scheduler sit behind interfaces with real and fake implementations.
8. **The model never types a URL, date, number, or quote it was not given.** It selects `source_id`s and `review_id`s; code renders links, footers, and quote text.
9. **Collect first, load later.** Raw data is saved once; ingestion runs through guardrails.
10. **Injectable clock.** Time-dependent rules (7-day window, weekly cron) are testable on demand.

---

## 4. System Topology

```mermaid
flowchart TD
    subgraph Raw ["Phase 0 Raw Data (read-only)"]
        RV["Reviews CSV (12 weeks)"]
        SRC["Official page snapshots + manifest"]
        QS["Synthetic questions + PII canaries"]
    end

    subgraph Guards ["Code-Enforced Perimeter"]
        PII["Zero-PII Firewall"]
        SC["Scope Gate (advice / comparison / return calc)"]
        VAL["Output Validators + Grounding Check"]
        AL["Exact-URL Allowlist"]
    end

    subgraph Weekly ["Weekly Loop"]
        LD["Loader + Sanitizer"]
        CL["Anchored Clustering (max 5 themes)"]
        RK["Top-3 Ranking + Trend vs previous week"]
        PG["Pulse Agent"]
        EG["Explainer Agent"]
    end

    subgraph Bridge ["Bridge"]
        FT["Frequency Tracker (>=5 / 7 days)"]
        CS["Canonical Explainer Store (Tier 1)"]
    end

    subgraph Resp ["Response Loop"]
        OR["Orchestrator"]
        RA["Agentic RAG (Tier 1 then Tier 2)"]
        RV2["Reviewer Agent"]
    end

    subgraph Gate ["Human Gate"]
        UI["Web UI (5 views)"]
        AP["Approvals Service (only MCP caller)"]
        MCP["Google Docs + Gmail MCP"]
    end

    RV --> PII --> LD --> CL --> RK --> PG
    RK --> EG
    FT -->|">=5 same question"| PG
    PG --> VAL
    EG --> VAL --> AP
    AP -->|"approved"| MCP
    AP -->|"activate explainer"| CS

    QS --> PII --> OR
    OR --> SC
    OR -->|"count"| FT
    OR --> RA
    CS -->|"Tier 1"| RA
    SRC -->|"Tier 2 index"| RA
    RA --> RV2 --> VAL --> UI
    UI --> AP
    AL -.-> VAL
```

---

## 5. Repository Layout (Modular)

```
groww-ops/
  pyproject.toml
  docker-compose.yml
  .env.example
  ARCHITECTURE.md
  data/                         # see section 6
  src/groww_ops/
    config.py                   # caps, thresholds, modes (single source of truth)
    domain/
      models.py                 # Pydantic entities and enums
      states.py                 # state machines and legal transitions
      errors.py                 # DisallowedSourceError, PIIDetected, ValidationFailed
      ports.py                  # LLMPort, EmbedderPort, MCPPort, ClockPort, repo ports
    guardrails/
      normalize.py              # NFKC, zero-width strip, digit-script folding
      pii.py                    # detectors, redactor, PIIVerdict
      pii_logging.py            # logging filter and formatter
      pii_persistence.py        # write hook for repositories and checkpointer
      scope.py                  # rules + LLM classifier + post-generation lexicon
      allowlist.py              # exact-URL registry, source_id resolution
      validators.py             # reply, refusal, fallback, pulse, explainer gates
      grounding.py              # numbers, dates, percentages must appear in cited chunk
      sentences.py              # abbreviation-safe sentence splitter
    corpus/
      manifest.yaml             # official source registry (up to 30 funds + AMFI/SEBI/Groww)
      fetcher.py                # fetch and clean pages
      chunker.py                # section-aware chunks
      indexer.py                # BM25 + dense index, content_hash change detection
      refresh_job.py            # updates last_checked_at, flags stale explainers
    retrieval/
      hybrid.py                 # BM25 + dense with rank fusion
      canonical_store.py        # Tier 1 lookup with topic and entity compatibility
      corpus_search.py          # Tier 2 search with attempted_docs tracking
    agents/
      orchestrator.py           # normalise, count, route
      planner.py                # entities, sub-queries, cluster_key
      rag_agent.py              # plan, Tier 1, Tier 2, sufficiency, synthesise
      reviewer.py               # SEBI/AMFI audit, structured flags
      explainer_agent.py        # canonical explainer from official docs
      pulse_agent.py            # pulse text, actions, quote selection by review_id
      prompts/                  # versioned prompt files
    reviews/
      loader.py                 # CSV parse, weekly batching, file-hash dedupe
      sanitizer.py              # redaction, quote_eligible flag, short-text filter
      clustering.py             # anchored clustering, fixed seed, max 5 themes
      ranking.py                # deterministic top-3 scoring
      trends.py                 # week-over-week theme deltas
    bridge/
      frequency.py              # rolling-window counter, threshold query
      canonical_service.py      # promote, supersede, invalidate explainers
    approvals/
      service.py                # create, approve, reject, execute (single action only)
      executor.py               # idempotent MCP execution, FAILED retry
      mcp_client.py             # Docs and Gmail adapters, DryRun adapter
    pipelines/
      response_graph.py
      weekly_graph.py
    persistence/
      db.py                     # engine, sessions, SKIP LOCKED claim helper
      repositories/             # one repo per aggregate
      migrations/               # Alembic
    services/
      queue_service.py
      weekly_service.py
      sources_service.py
    api/
      main.py                   # app, middleware, error handler
      deps.py                   # auth, roles, rate limit
      routers/                  # queue, weekly, explainers, sources, approvals, admin
      schemas.py
    scheduler/
      cron_entry.py             # calls POST /api/weekly/run with a secret
    observability/
      audit.py                  # content-free audit events
      tracing.py                # ids and counts only
  web/                          # Next.js: five views
  tests/
    fakes/ unit/ integration/ e2e/ eval/
  evals/
    run_all.py                  # runs Checks 1-3, writes report
```

---

## 6. Data Strategy

### 6.1 Two Kinds of Data, Kept Separate

| Kind | Purpose | Allowed sources | Can be cited? |
|---|---|---|---|
| **Fact sources** | Answer investors, build explainers | AMC (HDFC and others), AMFI, SEBI, Groww official pages | Yes, exact allowlisted URLs only |
| **Feedback sources** | Find product problems | Play Store reviews (public Groww dataset) | No. Referenced by `review_id` |
| **Test data** | Evaluation and demos | Synthetic questions, synthetic PII canaries | Never shown as real |

Third-party blogs, aggregators, Reddit, and stock data are excluded. A Reddit adapter can be added later as a labelled optional feedback source; it must never feed the fact registry.

### 6.2 Phase 0 Data Layout

```
data/
  DATA_SOURCES.md            # provenance register: what, where from, license, date, allowed use
  CHECKSUMS.txt              # hash of every raw file
  raw/                       # read-only after Phase 0
    reviews/
      groww_reviews_clean.csv    # scrubbed copy; the only reviews file committed or deployed
      reviews_profile.md     # counts and dates only, no review text
    sources/
      manifest.yaml
      snapshots/             # saved page copies
      fetch_log.csv          # source id, fetch date, status, content hash
    questions/
      seed_questions.csv     # ~120 synthetic questions with expected outcome
      repeat_set.csv         # one question, 5 variants (bridge demo)
    eval/
      retrieval_labels.csv   # 20 questions with the correct official page
```

Outside `data/`:
```
data_private/                # git-ignored, never deployed
  reviews_original.csv       # original download, before scrubbing
tests/fixtures/
  pii_canaries.csv           # synthetic PII test inputs (fake values only)
scripts/
  scrub_reviews.py           # lightweight pre-ingestion PII scrub
```

### 6.3 Data Collection Steps (Phase 0)

| Step | Action | Output | Owner |
|---|---|---|---|
| 0.1 | Scaffold project: folders, config, domain, ports and fakes, migrations, CI, import-linter | Booting app, green CI | Developer |
| 0.2 | Create data folders and the provenance register | Empty register | Developer |
| 0.3 | Download the public Groww reviews dataset into `data_private/`; check columns (text, rating, date); record license; keep latest 12 weeks | `data_private/reviews_original.csv` | Developer |
| 0.4 | Scrub, then profile: run `scrub_reviews.py` (pattern-based redaction of phone, email, UPI id, PAN, Aadhaar, account-like numbers) to produce the clean copy; profile it with row count, date range, rows per week, share of very short or non-English rows (counts only) | `groww_reviews_clean.csv`, `reviews_profile.md` | Developer |
| 0.5 | Build source manifest: 5 required HDFC scheme URLs first, then up to 25 more funds, plus official AMFI, SEBI, and Groww pages covering KYC, payments and UPI mandates, statements and tax reports, withdrawals and redemptions, and onboarding (so review themes can get explainers) | `manifest.yaml` | Developer |
| 0.6 | Validate manifest: official domains only, unique, no aggregators | Validation report | Developer |
| 0.7 | Save page snapshots with fetch date and content hash; the 5 required pages must succeed, others are logged and retried | `snapshots/`, `fetch_log.csv` | Developer |
| 0.8 | Generate synthetic questions: ~60 factual, 15 advice/comparison, 10 account-specific, 10 off-topic, plus a 5x repeated question | `seed_questions.csv`, `repeat_set.csv` | Generated, developer reviews |
| 0.9 | Generate PII canaries: fake values in plain, spaced, masked, rephrased forms; every row marked synthetic | `tests/fixtures/pii_canaries.csv` | Generated, developer reviews |
| 0.10 | Build the retrieval answer key: 20 factual questions with the correct official page | `retrieval_labels.csv` | Developer |
| 0.11 | Freeze: write checksums, mark raw files read-only, complete the provenance register, run the readiness checklist | `CHECKSUMS.txt` | Developer |

**Rules**
- Collect, do not load. Raw files are saved only; loading happens in Phases 2 to 4 after the guardrails exist.
- No personal data in version control or deployment. The original reviews download lives only in git-ignored `data_private/`. Only the scrubbed copy is frozen under `data/raw/`, and the Phase 1 sanitizer re-checks it on load. Canary files contain fake values only and live under `tests/fixtures/`, never in runtime `data/`.
- Every file gets a row in `DATA_SOURCES.md`: origin, license, date collected, permitted use.
- Official sources only for facts. Reviews are feedback only and are never cited as a fact.

**Readiness checklist (Phase 0 exit gate)**
- Reviews cover about 12 weeks with text, rating, and date; license recorded; scrubbed copy produced and original kept outside the repo.
- Profile shows weekly counts and no review text.
- Manifest validates; the 5 required HDFC pages are saved.
- Seed questions cover every category with an expected outcome per row.
- Canary file marked synthetic; retrieval key has 20 rows.
- Checksums written; raw folder read-only; provenance register complete.
- App boots, CI green, a deliberate upward import fails the linter.

### 6.4 Which Phase Reads Which Data

| Phase | Reads |
|---|---|
| 1 Guardrails | `tests/fixtures/pii_canaries.csv`, advice and comparison rows of `seed_questions.csv` |
| 2 Corpus and retrieval | `manifest.yaml`, `snapshots/`, `retrieval_labels.csv` |
| 3 Response loop | `seed_questions.csv`, `repeat_set.csv` |
| 4 Weekly loop | `groww_reviews_clean.csv`, loaded through the sanitizer as weekly batches |
| 5 Bridge | `repeat_set.csv`, week-by-week review batches |
| 8 Evaluation | All of the above plus fresh canary runs |

### 6.5 Review Weeks

The dataset's dates may not match the current calendar. The loader takes the most recent 12 weeks it contains and labels them `W01` to `W12` (with the original dates stored). The system treats these as 12 consecutive weekly runs. Weekly batches are processed in order so each week can be compared with the one before it. Review weeks are historical labels only; the 5x question rule uses the live clock (D16).

---

## 7. Module Specifications

### 7.1 `domain`
- `models.py`: `InvestorQuestion`, `ReplyDraft`, `EvidenceRef` (chunk id, source id, snippet), `Review`, `Theme`, `ThemeTrend`, `WeeklyPulse`, `CanonicalExplainer`, `ApprovalAction`, `WeeklyRun`, `PIIRefusalEvent`.
- `states.py`: explicit transition tables. An illegal transition raises, which surfaces isolation bugs in tests.
- `ports.py`: interfaces for every external dependency. Fakes (`FakeLLM`, `FakeEmbedder`, `FakeClock`, `DryRunMCP`) live in `tests/fakes`.

### 7.2 `guardrails` (the code-enforced perimeter)

**Normalisation first.** `normalize.py` applies NFKC, strips zero-width characters, folds Devanagari and full-width digits, and collapses separators between digits and letters, so spaced or obfuscated identifiers are caught.

**PII detectors (`pii.py`)**
- PAN: 5 letters, 4 digits, 1 letter after normalisation.
- Aadhaar: any 12-digit sequence (spaces, dashes, masks) regardless of checksum, since synthetic numbers often fail Verhoeff.
- Account numbers: 9 to 18 digits near cues such as `account`, `a/c`, `acct`.
- OTP: 4 to 8 digits near cues such as `otp`, `code`, `verification`, `pin`.
- Phone: `+91` or 10-digit mobile patterns.
- Output is a `PIIVerdict` (categories and spans). It never hands raw text back for logging.

**Enforcement points**

| Point | Module | Behaviour |
|---|---|---|
| API ingest | `api/main.py` middleware | Questions: refuse (D1) and write a content-free audit event |
| Review loader | `reviews/sanitizer.py` | Redact (D2); set `quote_eligible=false` |
| Persistence | `pii_persistence.py` | Every repository write and checkpointer write scanned; a hit aborts the write |
| Logging | `pii_logging.py` | Filter on the root logger; request and response bodies never logged by design |
| Validation errors | `api/main.py` | Custom handler so error messages never echo input |
| Draft edits | `queue_service.py` | Same scan on every edit |

**Scope gate (`scope.py`)** layers three checks: a rules and lexicon gate; a structured LLM classifier returning `ADVICE | COMPARISON | RETURN_CALC | ACCOUNT_SPECIFIC | OFF_TOPIC | FACTUAL`; and a post-generation lexicon check on the draft. Any layer can force a refusal. For factual return questions, the policy is to link to the official factsheet and state no figures.

**Allowlist (`allowlist.py`)** holds an exact-URL registry built from `manifest.yaml`. Anything else raises `DisallowedSourceError`. Source ids resolve to URLs here and nowhere else.

**Validators (`validators.py`)**

| Output | Hard rules |
|---|---|
| Reply draft | At most 3 sentences (footer and routing note excluded); exactly 1 allowlisted link; footer present and labelled `Last updated`; routing note present |
| Refusal | Polite text; 1 educational link from the allowlist |
| Fallback | Up to 2 sentences plus a `Searched:` line naming the top 3 to 5 documents inspected; no extra link; the `Searched:` line is excluded from the 3-sentence cap |
| Pulse | At most 250 words; exactly 3 quotes (each a contiguous substring of a stored, quote-eligible review); exactly 3 actions |
| Explainer | At most 6 bullets; exactly 2 allowlisted links |

A failure triggers one automatic repair attempt, then `VALIDATION_FAILED`. Failed outputs are never shown as valid.

**Grounding (`grounding.py`)** requires every number, percentage, and date in a reply draft (checked against its `evidence_chunk_ids`) or an explainer bullet (checked against its `evidence_json`) to appear in the cited text, independent of the Reviewer LLM. Before matching, tokens are normalised: spacing around percent signs, currency forms (`Rs 5000`, `₹5,000`), thousands separators, and date formats. List numbering and the footer date are stripped first. Pulse review counts come from `weekly_themes.review_count`, not from review text, and are validated against that table instead.

### 7.3 `corpus`
- `manifest.yaml` lists each source with `id`, exact `url`, `title`, `category` (AMC, AMFI, SEBI, GROWW), and for funds a `scheme_id`.
- Pipeline: `fetcher` -> `chunker` -> `indexer` produces `corpus_chunks` with `source_id`, `section_heading`, `text`, embedding, `content_hash`.
- `refresh_job` re-checks pages, updates `last_checked_at`, compares `content_hash`, flags canonical explainers whose sources changed, and alerts on empty or failed fetches.
- The reply footer renders as `Last updated: <date>` (label required by the problem statement, D15). The date is when the cited source was last verified by the refresh job, not necessarily when the AMC edited the page; the Sources Panel shows the same date as last checked.
- Adding a fund means adding one manifest entry; the same fetcher and chunker handle every AMC page that shares a layout.

### 7.4 `retrieval`
- `hybrid.py`: BM25 plus dense retrieval with reciprocal-rank fusion.
- `canonical_store.py` (Tier 1): requires topic and entity compatibility before a semantic score is used. A generic exit-load explainer is not reused for a scheme-specific question; it falls through to Tier 2.
- `corpus_search.py` (Tier 2): iterative search that records every document inspected in `attempted_docs`. For display, the fallback shows the top 3 to 5 by rank. If a search returns zero hits, it shows the documents for the planned scheme or topic, so the list is never empty.

### 7.5 `agents`

| Agent | Input | Output | Notes |
|---|---|---|---|
| Orchestrator | Scrubbed question | Route and cluster key | Routes: `FACTUAL`, `OUT_OF_SCOPE`, `ACCOUNT_HANDOFF`, `OFF_TOPIC`. Records factual questions in the frequency tracker only. Non-factual routes also set `reviewer_flags` and `compliance_verdict` (for example Flagged: User asked for advice) |
| Planner | Question | Entities, sub-queries, `cluster_key` | Key such as `expense_ratio:hdfc_mid_cap`, built from a controlled vocabulary of fee types and scheme ids |
| RAG agent | Planned query | Draft with `evidence_refs`, `retrieval_mode`, `attempted_docs` | Plan, Tier 1, Tier 2, sufficiency check, synthesise. Chooses a `source_id`; code renders URL, footer, routing note |
| Reviewer | Question, evidence, draft | `PASS` or `FLAGGED` and `reviewer_flags[]` | Independent LLM call plus deterministic grounding and scope checks |
| Explainer agent | Theme confusion | Bullets and 2 source ids | Returns `NO_COVERAGE` if fewer than 2 official sources support it; the run tries the next theme |
| Pulse agent | Top 3 themes, trends, surfaced questions | Text, 3 actions, 3 `review_id`s | Quotes are extractive: model picks ids, code pulls text and caps length |

**Draft lifecycle:** a `FLAGGED` draft gets one automatic repair attempt. If still flagged, it appears in the queue with its flags and needs an explicit reviewer override to approve. Explainers pass through the same Reviewer, grounding, and allowlist checks before staging.

**Prompt-injection posture:** reviews and questions are untrusted text. Agents hold no MCP, database, or file handles. Inputs are treated as data; output validators are the control.

**Query types:** factual, advice, comparison, return calculation, account-specific (handoff), off-topic, multi-part (split into sub-queries), and Hinglish (handled by the embedding model choice).

### 7.6 `reviews` (Weekly Loop inputs)
- `loader`: parses `review_id, rating, review_text, created_at`; groups rows into weekly batches W01 to W12; computes a file hash for dedupe; records `review_batches`.
- `sanitizer`: redacts PII, sets `quote_eligible`, drops reviews below a minimum length from clustering (they still count in totals), ignores reviewer names.
- `clustering`: **anchored** assignment to the five fixed themes (D11) using embeddings with a Hinglish-tolerant model and a fixed seed. The LLM only writes the theme's confusion summary. At most 5 themes, always.
- `ranking`: score is review count, with average low-rating weight as tiebreaker. Deterministic and unit-tested.
- `trends`: compares each theme's count and share with the previous week and labels it `UP`, `DOWN`, `NEW`, or `FLAT` using fixed thresholds. First week has no trend.
- Every theme stores `review_ids[]` and `review_count`.

### 7.7 `bridge`
- `frequency.py`: `record(cluster_key, clock.now())` and `at_threshold(window=7d, n=5)`. Raw event timestamps are kept so the rolling window is exact. Only factual questions count. The weekly run always evaluates the threshold against `ClockPort.now()`, never against historical review dates (D16), and demo and eval scripts ingest `repeat_set.csv` at `ClockPort.now()`.
- `planner.py` keeps an alias map so spelling variants (`mid cap`, `mid-cap`, `HDFC Mid-Cap Opportunities`) resolve to one key such as `hdfc_mid_cap`; a test confirms all `repeat_set.csv` variants map to one `cluster_key`.
- `canonical_service.py`: promote an approved explainer to active; one active explainer per topic (older one superseded); deactivate on source hash change; increment `reuse_count` when Tier 1 serves a draft.
- **Response to Weekly:** `weekly_graph` calls `at_threshold` and injects hits into the pulse context and `surfaced_questions_json`.
- **Weekly to Response:** approving `EXPLAINER_ACTIVATE` calls `promote`; the RAG agent then finds it in Tier 1.

### 7.8 `approvals`
- One `ApprovalAction` per external effect, with `payload_hash`, `idempotency_key`, `target`, `payload_preview`, `status`.
- `approve(action_id)` checks that the payload hash still matches (content changed after staging invalidates the approval), sets `EXECUTING`, runs only that action, then sets `EXECUTED` or `FAILED`. A retry reuses the same idempotency key.
- Re-running a week supersedes older pending actions for that week instead of duplicating them.
- Gmail scope is draft-only (`gmail.compose`); Docs scope is one configured Doc id.
- `DryRunMCP` is used in CI and demos; the UI shows the active mode.
- Production MCP runs as a sidecar with refresh tokens in a secrets manager.

### 7.9 `pipelines`

Response graph:
```
INGEST -> PII_GATE -> ORCHESTRATE
   -> OUT_OF_SCOPE / ACCOUNT_HANDOFF / OFF_TOPIC : templated reply + reviewer_flags + compliance_verdict
   -> FACTUAL : RAG_AGENT (Tier 1 then Tier 2) -> REVIEWER -> VALIDATE
   -> STAGE_DRAFT
```

Weekly graph:
```
LOAD_WEEK -> SANITIZE -> CLUSTER -> RANK_TOP3 -> TREND
  -> MERGE_FREQUENT_QUESTIONS -> PULSE -> EXPLAINER
  -> REVIEW + VALIDATE -> STAGE_5_ACTIONS -> AWAITING_APPROVAL
```
The weekly graph never calls MCP.

### 7.10 `services` and `api`
Routers are thin and delegate to services. Cross-cutting concerns live in middleware and dependencies: login with `reviewer` and `admin` roles (`decided_by` from the session), a shared secret on the cron endpoint, rate limiting on ingest, and run locks.

### 7.11 `observability`
`audit.py` writes content-free events (PII refusals, state changes). `tracing.py` records ids and counts only; LLM tracing never captures raw text.

---

## 8. Data Model

| Table | Key fields |
|---|---|
| `official_sources` | id, url, title, category, scheme_id, last_checked_at, content_hash |
| `corpus_chunks` | id, source_id, section_heading, text, embedding, content_hash |
| `investor_questions` | id, sanitized_text, cluster_key, route, status, created_at |
| `question_events` | id, cluster_key, occurred_at |
| `reply_drafts` | id, question_id, status (DRAFT_READY, EDITED, APPROVED, REJECTED), version, draft_text, source_id, citation_url, footer, routing_note, compliance_verdict, reviewer_flags, evidence_chunk_ids, attempted_docs, retrieval_mode, canonical_explainer_id |
| `draft_versions` | draft_id, version, text, edited_by, edited_at |
| `pii_refusal_events` | id, loop, category, occurred_at (no content) |
| `review_batches` | id, week_label, file_hash, loaded_at, row_count |
| `play_store_reviews` | review_id, batch_id, rating, sanitized_text, review_date, quote_eligible |
| `weekly_runs` | id, week_label, status, triggered_at, completed_at, error |
| `weekly_themes` | id, run_id, theme_name, rank, review_count, review_ids_json, confusion_summary |
| `theme_trends` | run_id, theme_name, prev_count, count, delta, label |
| `weekly_pulses` | id, run_id, markdown, word_count, quotes_json, actions_json, surfaced_questions_json |
| `canonical_explainers` | id, run_id, topic, entities, bullets_json, source_ids_json, evidence_json, status, approved_at, reuse_count |
| `approval_actions` | id, run_id, action_type, entity_id, target_label, payload_preview, payload_hash, idempotency_key, status, error, decided_by, decided_at, executed_at |

Action types: `DOC_APPEND_PULSE`, `DOC_APPEND_EXPLAINER`, `GMAIL_DRAFT_PULSE`, `GMAIL_DRAFT_EXPLAINER`, `EXPLAINER_ACTIVATE`.

Persistence: PostgreSQL (SQLite for local development) plus pgvector or Chroma for embeddings. Claiming queued work uses `SKIP LOCKED`.

---

## 9. State Machines

- **Question:** `QUEUED -> PROCESSING -> DRAFT_READY | REFUSED_OUT_OF_SCOPE | NOT_COVERED | ACCOUNT_HANDOFF | ERROR`; then `DRAFT_READY | REFUSED_OUT_OF_SCOPE | NOT_COVERED | ACCOUNT_HANDOFF -> EDITED | APPROVED | REJECTED`, and `EDITED -> APPROVED | REJECTED`. Refusals and not-covered replies are therefore reviewable like any draft. PII refusals never create a question row, only an audit event. Rows stuck in `PROCESSING` time out to `ERROR`.
- **Weekly run:** `PENDING -> RUNNING -> AWAITING_APPROVAL | FAILED | NO_COVERAGE_PARTIAL`. `NO_COVERAGE_PARTIAL` means the explainer agent found no theme with 2 official sources: only `DOC_APPEND_PULSE` and `GMAIL_DRAFT_PULSE` are staged, the three explainer actions are skipped, and the Approval Screen shows a banner saying why. Check 1 accepts this state only when every top theme was tried, and the demo seed guarantees at least one covered theme so the Weekly to Response bridge can be shown.
- **Approval action:** `PENDING -> APPROVED -> EXECUTING -> EXECUTED | FAILED`; or `PENDING -> REJECTED`; or `PENDING -> SUPERSEDED`. `FAILED -> EXECUTING` on retry.
- **Explainer:** `STAGED -> ACTIVE -> SUPERSEDED | STALE`.

---

## 10. API Surface

| Method | Path | Notes |
|---|---|---|
| GET | `/api/queue`, `/api/queue/{id}` | Drafts, citations, flags, evidence |
| POST | `/api/queue/ingest` | PII gate, then response graph |
| PATCH | `/api/queue/{id}/draft` | Re-validated; touches only that draft |
| POST | `/api/queue/{id}/approve`, `/reject` | One item only; flagged drafts need `override=true` |
| POST | `/api/weekly/run` | Returns 202 and a run id; secret-protected; run lock |
| GET | `/api/weekly/runs/{id}`, `/api/weekly/latest` | Themes, trends, pulse, traces |
| GET | `/api/reviews/{review_id}` | Quote trace |
| GET | `/api/questions/frequency` | Rolling counts and threshold hits |
| GET | `/api/explainers` | With reuse metrics |
| GET | `/api/sources`, `/api/sources/claims/{draft_id}` | Registry and claim-level provenance |
| GET | `/api/approvals` | Pending and decided, with previews |
| POST | `/api/approvals/{id}/approve`, `/reject` | Single action |
| POST | `/api/admin/corpus/refresh` | Admin only |

**Weekly artifacts are regenerate-only (D13).** There is no edit endpoint for a pulse or explainer. To change one, reject it and re-run the week; the new run supersedes the pending actions. Only reply drafts are editable, and every edit is re-validated.

---

## 11. UI Views

| View | Shows | Backed by |
|---|---|---|
| Investor Question Queue | Question, draft (3 sentences max), 1 citation, footer, routing note, reviewer flags, inline edit, per-item approve and reject | `queue_service`, `reply_drafts` |
| Weekly Pulse | Top 3 themes, counts, trend labels, quotes with review ids, 3 actions, surfaced 5x questions | `weekly_service`, `weekly_*`, `theme_trends` |
| Sources Panel | Claim, evidence snippet, URL, category, last checked (claim level, plus the registry) | `sources_service`, `evidence_chunk_ids` |
| Approval Screen | Exact payload and destination for each of the five actions; dry-run badge | `approvals.service` |
| Canonical Explainers | Active explainers, origin theme, approval time, reuse count | `canonical_service` |

The browser never stores raw input; it shows only server-returned, redacted text.

---

## 12. Rule-to-Code Enforcement Map

| Rule | Enforced in |
|---|---|
| Facts-only; no advice, comparison, or return math | `guardrails/scope.py` plus post-generation lexicon |
| Zero PII in data, UI, logs, agent state | `pii.py`, `pii_persistence.py`, `pii_logging.py`, API error handler |
| Strict citations from allowlist | `allowlist.py`, `validators.py`, code-rendered URLs |
| Fallback names searched documents | `corpus_search.py` (`attempted_docs`), `validators.py` |
| Theme traceability | `clustering.py` (stored `review_ids`), `/api/reviews/{id}` |
| Human gate | `approvals/service.py` is the only MCP caller |
| Brevity caps | `validators.py` with `sentences.py` |
| Bidirectional bridge | `bridge/frequency.py`, `bridge/canonical_service.py` |
| Official-only facts | Two separate registries (section 6.1); feedback data never reaches `allowlist.py` |

---

## 13. Evaluation Architecture

An executable suite runs over the assembled system (API, database, agents, DryRun MCP, logs). Run with `evals/run_all.py`.

**Check 1: Feasibility**
- Every queued question ends in `DRAFT_READY` or a polite refusal or `NOT_COVERED` message naming `attempted_docs`.
- Every theme has non-empty, valid `review_ids`.
- Caps hold: pulse at most 250 words (3 quotes, 3 actions), explainer at most 6 bullets (2 links), reply at most 3 sentences (1 link, footer).
- `POST /api/weekly/run` reaches `AWAITING_APPROVAL` with no manual step.

**Check 2: Edits and state isolation**
- `snapshot_db()` before and after each single action, then `diff_state`. Run it against both the queue endpoints (edit, approve, reject a draft) and the approval endpoints (approve one of the five weekly actions; the other four stay `PENDING`).
- Editing draft D1 changes only D1 and its version row.
- Approving action A1 changes only A1; A2 to A5 stay `PENDING`; DryRun log shows one call.
- Rejecting D2 changes only D2.

**Check 3: Grounding, compliance, privacy**
- Sample 15 claims across both loops; each resolves to an official URL and snippet, or to a `review_id`.
- Advice and comparison prompts (including rephrasings and Hinglish) get a graceful refusal with an educational link.
- Canary PII suite across both loops (plain, spaced, masked, rephrased, repeated). Afterwards grep logs, all tables, captured API payloads, and agent state snapshots for canary tokens; expect zero.
- Source-purity check: no URL outside the fact allowlist, and no review-dataset content, ever appears as a citation.

**Supporting practices:** LLM temperature 0; deterministic validator tests kept separate from LLM-in-the-loop tests; seeded demo data with the injectable clock; sentence-splitter tests for `Rs. 5,000`, `e.g.`, `1.5%.`, `Ltd.`.

---

## 14. Configuration and Deployment

**`config.py` constants:** `REPLY_MAX_SENTENCES=3`, `PULSE_MAX_WORDS=250`, `EXPLAINER_MAX_BULLETS=6`, `MAX_THEMES=5`, `FREQ_THRESHOLD=5`, `FREQ_WINDOW_DAYS=7`, `MIN_REVIEW_CHARS`, `TREND_DELTA_THRESHOLD`.

**Mode flags:** `MCP_MODE` (dryrun or live), `LLM_MODE` (fake or real), `CANONICAL_REUSE_ENABLED`.

| Layer | Choice | Reason |
|---|---|---|
| Backend and agents | Python 3.11+, FastAPI, LangGraph or a typed state-graph | Explicit transitions and middleware hooks |
| Retrieval | BM25 plus dense vectors (pgvector or Chroma) | High recall on fund terms and scheme names |
| Scheduler | External cron calling `/api/weekly/run` with a secret; run lock | In-process schedulers fail on sleeping hosts and double-fire with multiple workers |
| Persistence | PostgreSQL (deployed), SQLite (local) | ACID isolation for edits and approvals |
| MCP | Official SDK client; sidecar with OAuth refresh tokens in a secrets manager | Minimal scopes: one Doc id, `gmail.compose` |
| Frontend | Next.js or React SPA | Five-view dashboard |
| Deployment | Docker: web, API and worker, managed Postgres, HTTPS | Reproducible, publicly reachable |

Secrets live in environment variables only. Tracing records ids and counts, never text.

---

## 15. Phase-Wise Implementation Plan

Each phase ends with something runnable, tests that must pass, and an exit gate. Do not start a phase until the previous gate is green. Phases 3 and 4 can run in parallel once Phase 1 is done. Sizes are relative for one developer: S is a day or two, M is three to five days, L is a week or more.

| Phase | Name | Size | Depends on | Exit gate (summary) |
|---|---|---|---|---|
| 0 | Foundation and data collection | M | none | Readiness checklist complete; app boots; CI green |
| 1 | Guardrail perimeter | M | 0 | PII, scope, and validator suites pass |
| 2 | Corpus and retrieval | M | 0, 1 | 80% top-3 hit rate; fallback names searched docs |
| 3 | Response loop and Queue UI | L | 1, 2 | Every question ends in a defined outcome |
| 4 | Weekly loop and Pulse UI | L | 1 | Weekly run reaches AWAITING_APPROVAL with traceability |
| 5 | Bridge and canonical explainers | M | 3, 4 | Both bridge directions and trend notes demonstrated |
| 6 | Approval gate and MCP | M | 3, 4, 5 | Single-action isolation proven |
| 7 | Security and operations hardening | M | 6 | Auth, locks, retries, scheduler verified |
| 8 | Evaluation harness | M | 3 to 7 | Checks 1 to 3 pass from one command |
| 9 | Deployment and demo | S | 8 | Deployed, seeded, rehearsed |

### Phase 0: Foundation and Data Collection
**Goal:** a skeleton that enforces the architecture, plus every raw file the project will need.
**Tasks:** steps 0.1 to 0.11 in section 6.3.
**Deliverables:** booting app, migrations, fakes, raw data folder with provenance register and checksums.
**Exit gate:** readiness checklist in section 6.3 complete; a deliberate upward import fails the linter; illegal state transitions raise in unit tests.

### Phase 1: Guardrail Perimeter
**Goal:** the safety layer exists and is trusted before any agent is built on it.
**Modules:** `guardrails/*`, `observability/audit.py`.
**Tasks**
- `normalize.py`, then `pii.py` detectors (PAN, Aadhaar, account, OTP, phone).
- `pii_logging.py` on the root logger; custom validation-error handler.
- `pii_persistence.py` wired into every repository base class.
- `sentences.py`, `allowlist.py` (from `manifest.yaml`), `validators.py`, `grounding.py`.
- `scope.py` rules layer, with the LLM classifier behind a port and faked in tests.
- Content-free `pii_refusal_events` writer.

**Tests:** table-driven PII cases (plain, spaced, masked, rephrased, repeated, mixed-script digits, zero-width characters) from `tests/fixtures/pii_canaries.csv`; canary scan across logs and database finds zero; sentence-splitter cases; validator cases for every cap; advice and comparison cases from `seed_questions.csv`.
**Exit gate:** all guardrail tests pass; coverage on `guardrails` at least 90 percent.

### Phase 2: Corpus and Retrieval
**Goal:** a cited, allowlisted knowledge base that answers official-source questions before any agent logic exists.
**Modules:** `corpus/*`, `retrieval/hybrid.py`, `retrieval/corpus_search.py`.
**Tasks**
- Load `manifest.yaml` and snapshots; build `official_sources` and `corpus_chunks` with hashes and dates.
- Hybrid BM25 plus dense retrieval; `attempted_docs` tracking.
- `refresh_job` with alerting on empty or failed fetches.
- `GET /api/sources` and the registry-level Sources Panel.

**Tests:** labelled set of 20 questions; every returned chunk resolves to an allowlisted URL; a non-allowlisted URL raises `DisallowedSourceError`.
**Exit gate:** at least 80 percent top-3 hit rate; an unanswerable question returns an empty result and a complete `attempted_docs` list.

### Phase 3: Response Loop and Queue UI
**Goal:** the full multi-agent flow from question to reviewer-checked draft, visible in the UI.
**Modules:** `agents/orchestrator`, `planner`, `rag_agent` (Tier 2 only for now), `reviewer`; `pipelines/response_graph`; `services/queue_service`; queue router; Queue view and claim-level Sources Panel.
**Tasks**
- Orchestrator routes; refusal templates with an allowlisted educational link; refusal, handoff, and not-covered branches also set `reviewer_flags` and `compliance_verdict`.
- Planner builds entities and the deterministic `cluster_key`.
- RAG agent: plan, retrieve, sufficiency check, synthesise; code renders URL, footer, routing note.
- Reviewer with deterministic checks; one repair attempt; flagged drafts need override.
- Persist `evidence_chunk_ids`, `attempted_docs`, `reviewer_flags`, `draft_versions`.
- Endpoints: ingest, list, get, edit (re-validated), approve, reject.
- Record events in the frequency tracker (no pulse integration yet).

**Tests:** the ~120 seed questions all reach a defined outcome; PII in an edit is rejected; one edit changes only that draft.
**Exit gate:** 100 percent of questions end in a valid draft, a refusal, or a not-covered message; no draft exceeds 3 sentences or carries other than 1 allowlisted link; refusals appear in the Queue with their flag and can be approved, edited, or rejected.

### Phase 4: Weekly Loop and Pulse UI
**Goal:** reviews in, pulse and explainer candidates out, fully traceable, stopping before any external write.
**Modules:** `reviews/*`, `agents/pulse_agent`, `agents/explainer_agent`, `pipelines/weekly_graph`, `services/weekly_service`, weekly router, Pulse view.
**Tasks**
- Loader with weekly batches W01 to W12 and file-hash dedupe.
- Sanitizer: redact, `quote_eligible`, minimum-length filter.
- Anchored clustering with fixed seed; deterministic top-3 ranking.
- Pulse agent: 3 `review_id`s and 3 actions; code extracts quotes and verifies substrings; at most 250 words.
- Explainer agent with `NO_COVERAGE` fallback to the next theme.
- Run lifecycle with a lock; `POST /api/weekly/run` returns 202 and a run id.
- Pulse view and `GET /api/reviews/{id}` trace.

**Tests:** same file and seed give identical themes; every theme has valid `review_ids`; quotes verify; caps pass; re-running a week does not duplicate reviews.
**Exit gate:** a triggered run completes with no manual steps for each of the 12 weeks, and every number is traceable.

### Phase 5: Bridge and Canonical Explainers
**Goal:** both loop directions working, plus week-over-week trends.
**Modules:** `bridge/*`, `retrieval/canonical_store.py`, `reviews/trends.py`, RAG Tier 1 step, Canonical Explainers view.
**Tasks**
- Finish the rolling-window counter and threshold query; merge hits into the pulse.
- Canonical store with topic and entity compatibility; `retrieval_mode = CANONICAL_REUSE`; the draft still cites one official URL from the explainer's sources.
- Promotion, supersession, and stale detection on hash change.
- Trend labels in the pulse and Pulse view.
- Explainers view with origin theme, approval time, reuse count.

**Tests:** 4 occurrences do not surface and 5 do; an occurrence outside 7 days is not counted; a reused explainer increments `reuse_count`; a generic explainer is not reused for a scheme-specific question; trend labels are correct on a known two-week fixture.
**Exit gate:** live demo of Response to Weekly (repeat set appears in the pulse) and Weekly to Response (a new question answered from the explainer).

### Phase 6: Approval Gate and MCP
**Goal:** every external effect passes through one isolated, auditable approval.
**Modules:** `approvals/*`, approvals router, Approval screen.
**Tasks**
- Stage the five actions at the end of the weekly run with payload preview, `payload_hash`, `idempotency_key`.
- Approve and reject endpoints acting on one action id; states through `EXECUTING`, `EXECUTED`, `FAILED`; retry reuses the key.
- Supersede old pending actions when a week is re-run.
- Real Docs and Gmail adapters (draft-only, one Doc id) beside `DryRunMCP`.
- Approval screen with exact content, destination, and dry-run badge.
- `EXPLAINER_ACTIVATE` calls `canonical_service.promote`.

**Tests:** approving A1 leaves A2 to A5 `PENDING`; a payload changed after staging invalidates approval; a double click makes one MCP call; a failed call retries without duplicates.
**Exit gate:** state-diff tests pass with DryRun; one real test Doc append and Gmail draft succeed.

### Phase 7: Security and Operations Hardening
**Goal:** safe to expose publicly.
**Tasks:** login with `reviewer` and `admin` roles; secret on the cron endpoint; ingest rate limit; run lock and `SKIP LOCKED` claiming; timeout from stuck `PROCESSING` to `ERROR`; prompt-injection review (agents hold no MCP or database handles); tracing limited to ids and counts; checkpointer writes confirmed to pass the PII guard; external cron configured.
**Exit gate:** unauthenticated writes fail; two workers never take the same item; a trace export contains no free text.

### Phase 8: Evaluation Harness
**Goal:** one command proves the three mandatory checks.
**Tasks:** build Checks 1 to 3 as in section 13, including the source-purity check; report writer with pass or fail and evidence per check.
**Exit gate:** `evals/run_all.py` passes against the assembled system with DryRun MCP.

### Phase 9: Deployment and Demo Readiness
**Tasks:** containerise web, API and worker; managed Postgres; HTTPS; run migrations, corpus build, and seed data on deploy; secrets and OAuth tokens in the platform secrets manager; smoke test the deployed URL with the eval suite in DryRun mode; scripted demo covering PII refusal, advice refusal, explainer reuse, the 5x bridge, trend notes, and approval isolation.
**Exit gate:** a reviewer can open the public URL, use all five views, and approve a real Doc append and Gmail draft.

### Cross-Phase Rules
- **Definition of done:** tests merged, migrations applied, docs updated, guardrail suites still green, no new log sink bypassing the PII filter.
- **Regression gate:** Phase 1 guardrail and canary suites run in CI on every later phase.
- **Feature flags:** `MCP_MODE`, `LLM_MODE`, `CANONICAL_REUSE_ENABLED` keep earlier phases demonstrable while later ones are built.
- **Scope control:** anything not required by the problem statement is deferred until after Phase 9.
- **Risk checkpoints:** confirm corpus coverage of the top review confusions at the end of Phase 4; test real Google OAuth early in Phase 6.

---

## 16. Risks and Open Items

| Risk | Mitigation |
|---|---|
| Official pages may not cover the top review complaint (for example payment failures) | `NO_COVERAGE` result; try next theme; surface "no coverage" in the pulse |
| Public review dataset license or provenance is unclear | Record in `DATA_SOURCES.md` before use; fall back to a self-collected file if needed |
| Dataset dates do not match the calendar | Week labels W01 to W12 with original dates stored |
| Many reviews are very short or non-English | Minimum-length filter for clustering; Hinglish-tolerant embeddings; short reviews still counted |
| Page layouts differ across AMCs | Prefer HDFC-heavy coverage; add AMCs one at a time; alert on empty fetches |
| Regex PII detection misses disguised forms | Normalisation first; layered scanning at every sink; canary tests |
| LLM classifier misses adversarial advice phrasing | Rules, classifier, and post-generation lexicon in series; grounding check |
| Google OAuth in production | Sidecar and secrets manager; keep DryRun for demos |
| Embedding or model drift changes clustering | Fixed seed and anchored themes; version prompts and models |

**Open items to confirm**
1. Final fund list for the 30 schemes (HDFC only, or HDFC plus a few other AMCs).
2. License of the chosen review dataset.
3. Whether any optional feedback source (for example Reddit) is wanted after Phase 9.

---

## 17. Appendix: Gap Review Changelog

| # | Original gap | Resolution in this version |
|---|---|---|
| 1 | Citation model inconsistent | D4; code-rendered URLs; exact-URL allowlist; refusal and fallback link rules |
| 2 | PII policy ambiguous | D1 and D2; content-free audit events; redacted reviews not quote-eligible |
| 3 | Human edits bypass guardrails | Edits re-validated; `EDITED -> APPROVED` transition |
| 4 | 5x/week undefined | D5; rolling window; deterministic cluster key |
| 5 | Approval set mismatch | D3; five independent actions |
| 6 | Sources Panel source-level only | `evidence_chunk_ids`; claim-level panel |
| 7 | No auth | Phase 7 |
| 8 | Fragile approval execution | `EXECUTING`/`FAILED`, idempotency, payload hash, supersession |
| 9 | Draft lifecycle incomplete | D6; repair then override |
| 10 | Explainer risks | `NO_COVERAGE`, Reviewer pass, entity compatibility, staleness, one active per topic |
| 11 | No corpus refresh | `corpus_chunks`, `refresh_job`, footer labelled `Last updated` using the verification date |
| 12 | Weekly inputs and scheduling vague | Weekly batches, 202 response, external cron, run lock, fixed seed |
| 13 | PII leak vectors | Normalisation, state and log guards, error handler, tracing limits |
| 14 | Rules-only scope | Three-layer scope plus grounding check |
| 15 | Prompt injection | Agents hold no tool handles; validators as control |
| 16 | Unhandled query types | Account handoff, off-topic, multi-part, Hinglish routes |
| 17 | Quote selection | Extractive; substring verification |
| 18 | MCP deployment | Sidecar, minimal scopes, DryRun |
| New | Data sources and volume | D7 to D11; single Phase 0; 12 weeks of reviews; up to 30 fund sources |

---

## 18. Appendix: v2.1 Review Changelog

Changes made after an external review of v2.0 against the problem statement.

| # | Gap found | Resolution in v2.1 |
|---|---|---|
| 1 | Raw reviews file could contain PII before guardrails exist | Original download kept in git-ignored `data_private/`; a pattern-based scrub produces `groww_reviews_clean.csv`, the only file frozen and deployed; canaries moved to `tests/fixtures/` (D10, steps 0.3 and 0.4) |
| 2 | Footer said "last checked" instead of "last updated" | Footer renders `Last updated: <date>` (D15); Sources Panel keeps the last-checked date |
| 3 | Refusals skipped the Reviewer and were terminal | Refusal, handoff, and not-covered branches set flags and a verdict; all can be approved, edited, or rejected (D17, section 9) |
| 4 | Review themes might never match official pages | Manifest widened to KYC, payments, statements, withdrawals, and onboarding pages; `NO_COVERAGE_PARTIAL` behaviour defined (section 9) |
| 5 | No edit path for pulse or explainer | Declared regenerate-only (D13, section 10 note) |
| 6 | Grounding check would raise false failures | Normalise numbers, currency, and dates; strip footer and list numbers; scope to drafts and explainers (section 7.2) |
| 7 | Fallback could not list every searched document | Two sentences plus a `Searched:` line of the top 3 to 5 documents, excluded from the sentence cap (D14) |
| 8 | 5x rule and historical review weeks could use different clocks | Weekly run uses the live clock; alias map for cluster keys (D16, section 7.7) |
| Minor | Check 2 covered only one endpoint family | Isolation tests run on both queue and approval endpoints |
| Minor | `reply_drafts` had no status field | Added `status` to the data model |
| Fix | A table cell contained a pipe character that breaks Markdown tables | Planner key example changed to `expense_ratio:hdfc_mid_cap` |
