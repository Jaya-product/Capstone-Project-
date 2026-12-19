# Phase-Wise Implementation Plan: Groww Support & Product Feedback Multi-Agent System

This plan translates [ARCHITECTURE.md](file:///c:/Users/jaya.manocha/Documents/myProjects/Capstone/ARCHITECTURE.md) (v2.1) and [PROBLEMSTATEMENT.md](file:///c:/Users/jaya.manocha/Documents/myProjects/Capstone/PROBLEMSTATEMENT.md) into executable engineering phases (**Phase 0 → Phase 9**).

> **Execution Rule:** Do not begin a phase until the exit gate of every dependency phase is green. **Phases 3 and 4** can proceed in parallel once their dependencies pass (Phase 1 for Phase 4; Phases 1 & 2 for Phase 3).

---

## 1. Master Schedule & Dependency Graph

```mermaid
flowchart LR
    P0["Phase 0: Foundation & Data (M)"] --> P1["Phase 1: Guardrail Perimeter (M)"]
    P0 --> P2["Phase 2: Corpus & Retrieval (M)"]
    P1 --> P2
    P1 --> P4["Phase 4: Weekly Loop & Pulse UI (L)"]
    P1 --> P3["Phase 3: Response Loop & Queue UI (L)"]
    P2 --> P3
    P3 --> P5["Phase 5: Bridge & Canonical Explainers (M)"]
    P4 --> P5
    P3 --> P6["Phase 6: Approval Gate & MCP (M)"]
    P4 --> P6
    P5 --> P6
    P6 --> P7["Phase 7: Security & Ops Hardening (M)"]
    P3 --> P8["Phase 8: Evaluation Harness (M)"]
    P4 --> P8
    P5 --> P8
    P6 --> P8
    P7 --> P8
    P8 --> P9["Phase 9: Deployment & Demo (S)"]
```

| Phase | Name | Size | Depends On | Primary Deliverable |
| :--- | :--- | :---: | :--- | :--- |
| **0** | Foundation & Data Collection | M | — | Booting skeleton, CI + import-linter, frozen scrubbed Phase 0 data |
| **1** | Guardrail Perimeter | M | 0 | Zero-PII firewall, scope gate, allowlist, validators, grounding |
| **2** | Corpus & Retrieval | M | 0, 1 | Hybrid BM25+dense index, `attempted_docs`, registry Sources Panel |
| **3** | Response Loop & Queue UI | L | 1, 2 | Orchestrator + Planner + RAG (Tier 2) + Reviewer + Queue UI |
| **4** | Weekly Loop & Pulse UI | L | 1 | Weekly CSV batches (`W01–W12`), clustering, Pulse + Explainer agents, Pulse UI |
| **5** | Bridge & Canonical Explainers | M | 3, 4 | 5×/week rolling trigger, Tier 1 reuse, trends, Canonical Explainers UI |
| **6** | Approval Gate & MCP | M | 3, 4, 5 | 5 isolated MCP actions, `payload_hash` + idempotency, Approval Screen |
| **7** | Security & Operations Hardening | M | 6 | RBAC auth, cron secret, rate limits, `SKIP LOCKED`, trace scrubbing |
| **8** | Evaluation Harness | M | 3–7 | One-command `evals/run_all.py` passing Checks 1–3 |
| **9** | Deployment & Demo Readiness | S | 8 | Dockerized HTTPS deployment, seeded demo, live MCP smoke check |

*Relative sizing (single developer): `S` ≈ 1–2 days, `M` ≈ 3–5 days, `L` ≈ 5+ days.*

---

## 2. Pre-Phase-0 Inputs & Prerequisites

Before executing Phase 0 Steps 0.3–0.7, confirm/collect:
- [ ] **Milestone 1 & 2 carry-over check:** Confirm whether existing Milestone 1 FAQ corpus/URLs or Milestone 2 clustering/MCP adapters are being imported or built fresh.
- [ ] **Official Source List:** Confirm the **5 required HDFC scheme URLs**, up to 25 additional scheme URLs, and official AMFI/SEBI/Groww pages covering KYC, payments/UPI mandates, statements/tax reports, withdrawals/redemptions, and onboarding.
- [ ] **Reviews Dataset:** Select the public Groww Play Store reviews dataset (latest 12 weeks) and verify its license for `data/DATA_SOURCES.md`.
- [ ] **LLM / Embedding Provider (for `LLM_MODE=real`):** Choose provider credentials (Phases 0–1 run fully offline with `FakeLLM` and `FakeEmbedder`).

---

## 3. Detailed Phase Breakdown

---

### Phase 0: Foundation & Data Collection (`M`)
**Dependencies:** None  
**Goal:** Establish the layered codebase skeleton with CI/import-linter enforcement and collect, scrub, and freeze all raw datasets without loading them into runtime storage.

#### Tasks — Step 0.1: Code Skeleton
- [ ] Initialize Git repository (`git init`) and `.gitignore` (explicitly ignoring `data_private/`, `.env`, `.venv/`, local DBs).
- [ ] Create `pyproject.toml`, `.env.example`, and `src/groww_ops/config.py` with all constants (`REPLY_MAX_SENTENCES=3`, `PULSE_MAX_WORDS=250`, `EXPLAINER_MAX_BULLETS=6`, `MAX_THEMES=5`, `FREQ_THRESHOLD=5`, `FREQ_WINDOW_DAYS=7`, `MIN_REVIEW_CHARS`, `TREND_DELTA_THRESHOLD`) and mode flags (`MCP_MODE`, `LLM_MODE`, `CANONICAL_REUSE_ENABLED`).
- [ ] Implement `src/groww_ops/domain/`:
  - `models.py`: Pydantic entities (`InvestorQuestion`, `ReplyDraft`, `EvidenceRef`, `Review`, `Theme`, `ThemeTrend`, `WeeklyPulse`, `CanonicalExplainer`, `ApprovalAction`, `WeeklyRun`, `PIIRefusalEvent`).
  - `states.py`: Explicit state transition tables (`Question`, `WeeklyRun`, `ApprovalAction`, `Explainer`) raising on illegal transitions.
  - `errors.py`: `DisallowedSourceError`, `PIIDetected`, `ValidationFailed`.
  - `ports.py`: `LLMPort`, `EmbedderPort`, `MCPPort`, `ClockPort`, and repository ports.
- [ ] Implement `tests/fakes/` (`FakeLLM`, `FakeEmbedder`, `FakeClock`, `DryRunMCP`).
- [ ] Set up `src/groww_ops/persistence/db.py`, Alembic migrations (`persistence/migrations/`), and minimal booting FastAPI app (`api/main.py` with `/health`).
- [ ] Configure CI + import-linter enforcing unidirectional layering: `domain <- guardrails <- corpus/retrieval <- agents <- pipelines <- services <- api`.

#### Tasks — Steps 0.2–0.11: Data Collection & Freeze
- [ ] **0.2:** Create `data/` structure (`data/raw/{reviews,sources,questions,eval}`), `data_private/`, `tests/fixtures/`, `scripts/`, and initialize `data/DATA_SOURCES.md`.
- [ ] **0.3:** Download public Groww Play Store reviews (latest 12 weeks, columns: text, rating, date) into `data_private/reviews_original.csv`; record license in `data/DATA_SOURCES.md`.
- [ ] **0.4:** Implement and run `scripts/scrub_reviews.py` (redacting phone, email, UPI ID, PAN, Aadhaar, account-like numbers) to emit `data/raw/reviews/groww_reviews_clean.csv`; generate `reviews_profile.md` (weekly counts, date ranges, short/non-English counts—**zero review text**).
- [ ] **0.5–0.6:** Author `data/raw/sources/manifest.yaml` (5 required HDFC URLs + up to 25 funds + AMFI/SEBI/Groww pages for KYC, payments/UPI, statements/tax, withdrawals, onboarding) and run manifest domain allowlist/uniqueness validator.
- [ ] **0.7:** Fetch and save HTML/text snapshots to `data/raw/sources/snapshots/` and record `data/raw/sources/fetch_log.csv` (`source_id`, fetch date, status, `content_hash`). Ensure all 5 required HDFC pages succeed.
- [ ] **0.8:** Create synthetic `data/raw/questions/seed_questions.csv` (~60 factual, 15 advice/comparison, 10 account-specific, 10 off-topic + expected outcomes) and `repeat_set.csv` (1 question in 5 variants).
- [ ] **0.9:** Create `tests/fixtures/pii_canaries.csv` (synthetic fake PAN, Aadhaar, account numbers, OTP, phone in plain, spaced, masked, rephrased forms; every row marked synthetic).
- [ ] **0.10:** Create `data/raw/eval/retrieval_labels.csv` (20 factual questions mapped to exact official pages).
- [ ] **0.11:** Write `data/CHECKSUMS.txt`, set `data/raw/` read-only, finalize `data/DATA_SOURCES.md`.

#### Tests & Exit Gate
- [ ] Unit tests verify illegal state transitions raise errors.
- [ ] Import-linter test fails on a deliberate upward import (e.g., `domain` importing `guardrails`).
- [ ] **Exit Gate:** App boots (`/health` 200), CI is green, `data_private/` is git-ignored, `data/CHECKSUMS.txt` validates, and Phase 0 readiness checklist passes.

---

### Phase 1: Guardrail Perimeter (`M`)
**Dependencies:** Phase 0  
**Goal:** Build and verify the deterministic Zero-PII, scope, allowlist, brevity, and grounding perimeter before any agents or data loaders exist.

#### Modules
`src/groww_ops/guardrails/*`, `src/groww_ops/observability/audit.py`, `src/groww_ops/api/main.py` (middleware + error handler).

#### Tasks
- [ ] `normalize.py`: NFKC normalization, zero-width character stripping, Devanagari/full-width digit folding, separator collapsing between digits/letters.
- [ ] `pii.py`: Deterministic detectors for PAN (`5L+4D+1L`), Aadhaar (`12D` regardless of Verhoeff checksum), account numbers (`9–18D` near account cues), OTP (`4–8D` near verification cues), phone (`+91`/10-digit mobile), returning `PIIVerdict` (categories + spans, never raw text for logs).
- [ ] `pii_logging.py`: Root logger filter/formatter stripping any matching PII; enforce no request/response body logging.
- [ ] `pii_persistence.py`: Repository & checkpointer write hook scanning serialized payloads and aborting writes on hit (`PIIDetected`).
- [ ] `observability/audit.py`: Content-free `pii_refusal_events` writer (`loop`, `category`, `occurred_at`).
- [ ] `api/main.py`: Ingest middleware refusing PII questions (`D1`) + custom validation error handler ensuring FastAPI never echoes user input.
- [ ] `sentences.py`: Abbreviation-safe sentence splitter handling `Rs. 5,000`, `e.g.`, `1.5%.`, `Ltd.`.
- [ ] `allowlist.py`: Exact-URL registry loaded from `manifest.yaml`; `source_id -> url` resolution; raises `DisallowedSourceError` on unknown URLs.
- [ ] `validators.py`: Hard gates for Reply Draft (`<= 3` sentences excluding footer/routing note, `1` allowlisted URL, `Last updated` footer, routing note), Refusal (`1` educational allowlisted link), Fallback (`<= 2` sentences + `Searched:` line with 3–5 docs excluded from sentence cap, no extra link), Pulse (`<= 250` words, `3` quotes, `3` actions), Explainer (`<= 6` bullets, `2` allowlisted links).
- [ ] `grounding.py`: Token-normalized (spacing, `Rs`/`₹`, commas, dates) verification that numbers/percentages/dates in drafts/bullets appear in `evidence_chunk_ids` / `evidence_json`, stripping list indices and footer date.
- [ ] `scope.py`: Layered checks (rules/lexicon + structured `LLMPort` classifier + post-generation draft lexicon check).

#### Tests & Exit Gate
- [ ] Table-driven PII suite using `tests/fixtures/pii_canaries.csv` (plain, spaced, masked, rephrased, repeated, mixed-script digits, zero-width chars).
- [ ] Post-test grep across logs and DB tables confirms zero canary strings.
- [ ] Sentence splitter, validator caps, normalized grounding, allowlist rejection (`DisallowedSourceError`), and advice/comparison scope tests from `seed_questions.csv`.
- [ ] **Exit Gate:** All guardrail tests pass and coverage on `guardrails/` is `>= 90%`.

---

### Phase 2: Corpus & Retrieval (`M`)
**Dependencies:** Phases 0, 1  
**Goal:** Index the allowlisted official snapshots into a hybrid retrieval store with freshness tracking and registry-level Sources UI.

#### Modules
`src/groww_ops/corpus/*`, `src/groww_ops/retrieval/hybrid.py`, `src/groww_ops/retrieval/corpus_search.py`, `src/groww_ops/services/sources_service.py`, `src/groww_ops/api/routers/sources.py`, `web/` (Sources Panel — registry view).

#### Tasks
- [ ] Implement `corpus/fetcher.py`, `chunker.py` (section-aware), and `indexer.py` loading `manifest.yaml` and `snapshots/` into `official_sources` and `corpus_chunks` (with `content_hash`, `last_checked_at`, BM25 tokens, and dense embeddings via `EmbedderPort`).
- [ ] Implement `corpus/refresh_job.py` to re-check URLs, update `last_checked_at`, detect `content_hash` changes (flagging affected canonical explainers `STALE`), and alert on empty/failed fetches.
- [ ] Implement `retrieval/hybrid.py` (BM25 + dense with reciprocal-rank fusion) and `retrieval/corpus_search.py` tracking `attempted_docs[]` (displaying top 3–5 by rank, falling back to planned scheme/topic docs on 0 hits so the list is never empty).
- [ ] Implement `GET /api/sources` and initial Sources Panel in `web/`.

#### Tests & Exit Gate
- [ ] Evaluate retrieval against `data/raw/eval/retrieval_labels.csv` (20 questions).
- [ ] Assert every retrieved chunk resolves to an allowlisted URL and unknown URLs raise `DisallowedSourceError`.
- [ ] **Exit Gate:** `>= 80%` top-3 retrieval hit rate on `retrieval_labels.csv`; unanswerable queries return empty evidence with a populated `attempted_docs` list.

---

### Phase 3: Response Loop & Queue UI (`L`)
**Dependencies:** Phases 1, 2 *(can run in parallel with Phase 4)*  
**Goal:** Complete the multi-agent investor response pipeline (`Orchestrator -> Planner -> RAG Agent [Tier 2] -> Reviewer -> Validate -> Stage Draft`) and Queue UI with isolated edit/approve/reject actions.

#### Modules
`agents/{orchestrator,planner,rag_agent,reviewer}.py`, `agents/prompts/*`, `pipelines/response_graph.py`, `bridge/frequency.py` (event recording only), `persistence/repositories/*`, `services/queue_service.py`, `api/routers/queue.py`, `web/` (Investor Question Queue + claim-level Sources Panel).

#### Tasks
- [ ] Implement `agents/orchestrator.py`: routes `FACTUAL`, `OUT_OF_SCOPE`, `ACCOUNT_HANDOFF`, `OFF_TOPIC`; records `question_events` for `FACTUAL` only; populates `reviewer_flags` and `compliance_verdict` on refusal/handoff/not-covered paths (`D17`).
- [ ] Implement `agents/planner.py`: extracts scheme/topic entities, sub-queries, and deterministic `cluster_key` (`fee_type:scheme_id`) using controlled vocabulary + alias map.
- [ ] Implement `agents/rag_agent.py` (Tier 2 retrieval initially): query plan → `corpus_search` → sufficiency check → draft synthesis selecting `source_id` + `evidence_chunk_ids`. Code renders URL, `Last updated: <date>` footer (`D15`), routing note, and `Searched:` fallback (`D14`).
- [ ] Implement `agents/reviewer.py`: independent compliance check + deterministic `scope.py` & `grounding.py`; triggers 1 automatic repair on `FLAGGED`, then surfaces flags in queue requiring `override=true` to approve.
- [ ] Wire `pipelines/response_graph.py` and `services/queue_service.py` with atomic DB updates syncing `investor_questions.status` and `reply_drafts.status`, plus `draft_versions` history.
- [ ] Implement Queue API endpoints (`GET /api/queue`, `GET /api/queue/{id}`, `POST /api/queue/ingest`, `PATCH /api/queue/{id}/draft` with PII + validator re-check, `POST /api/queue/{id}/approve`, `POST /api/queue/{id}/reject`) and `GET /api/sources/claims/{draft_id}`.
- [ ] Build `web/` Investor Question Queue View (drafts, 1 citation, footer, routing note, reviewer flags, inline edit, isolated approve/reject) and claim-level Sources Panel.

#### Tests & Exit Gate
- [ ] Run full `data/raw/questions/seed_questions.csv` (~120 questions) through the Response Loop.
- [ ] Test PII injection during `PATCH /api/queue/{id}/draft` (rejected) and state diff verifying editing/approving/rejecting 1 draft mutates only that draft.
- [ ] **Exit Gate:** 100% of seed questions end in a valid `DRAFT_READY`, `REFUSED_OUT_OF_SCOPE`, `NOT_COVERED`, or `ACCOUNT_HANDOFF`; all outputs satisfy `<= 3` sentences & `1` allowlisted URL (or `Searched:` fallback); refusals show `Flagged: ...` in Queue UI and support edit/approve/reject.

---

### Phase 4: Weekly Loop & Pulse UI (`L`)
**Dependencies:** Phase 1 *(can run in parallel with Phase 3)*  
**Goal:** Process historical Play Store review batches (`W01–W12`) autonomously through sanitization, anchored clustering, top-3 ranking, Pulse & Explainer generation, stopping at `AWAITING_APPROVAL`.

#### Modules
`reviews/{loader,sanitizer,clustering,ranking,trends}.py`, `agents/{pulse_agent,explainer_agent}.py`, `pipelines/weekly_graph.py`, `services/weekly_service.py`, `api/routers/weekly.py`, `web/` (Weekly Pulse View).

#### Tasks
- [ ] Implement `reviews/loader.py`: parses `groww_reviews_clean.csv`, groups latest 12 weeks into `W01–W12` (preserving original dates), deduplicates by `file_hash` in `review_batches`.
- [ ] Implement `reviews/sanitizer.py`: runs `guardrails/pii.py` redaction, sets `quote_eligible=false` on redacted rows, excludes `< MIN_REVIEW_CHARS` from clustering while keeping total counts.
- [ ] Implement `reviews/clustering.py`: anchored embedding clustering (fixed seed, Hinglish-tolerant embeddings) into the 5 fixed themes (`onboarding`, `KYC`, `payments`, `statements`, `withdrawals`); stores exact `review_ids_json` and `review_count` per theme.
- [ ] Implement `reviews/ranking.py`: deterministic top-3 scoring (review count + low-rating tiebreaker).
- [ ] Implement `agents/pulse_agent.py`: selects 3 `review_id`s and writes 3 actions + summary; code extracts verbatim quote substrings (verifying `quote_eligible=true`) and enforces `<= 250` words.
- [ ] Implement `agents/explainer_agent.py`: generates `<= 6` bullets + `2` official `source_id`s from `corpus` for top theme confusion; returns `NO_COVERAGE` if `< 2` sources qualify and iterates to next ranked theme (transitioning run to `NO_COVERAGE_PARTIAL` if none qualify).
- [ ] Wire `pipelines/weekly_graph.py` with a run lock, `POST /api/weekly/run` (202 Accepted + `run_id`), `GET /api/weekly/runs/{id}`, `GET /api/weekly/latest`, and `GET /api/reviews/{review_id}`.
- [ ] Build `web/` Weekly Pulse View (top 3 themes, counts, clickable `review_id` quote traces, 3 actions, `NO_COVERAGE_PARTIAL` notice if applicable).

#### Tests & Exit Gate
- [ ] Reproducibility test: identical CSV + seed yields identical theme assignments; re-running a week does not duplicate `play_store_reviews`.
- [ ] Substring quote check, `review_ids` non-empty check, and `<= 250` words / `<= 6` bullets assertions.
- [ ] **Exit Gate:** Autonomous weekly runs succeed with zero manual steps across all 12 batches (`W01–W12`), with every quote and theme count traceable to `play_store_reviews`.

---

### Phase 5: Bridge & Canonical Explainers (`M`)
**Dependencies:** Phases 3, 4  
**Goal:** Activate both cross-loop bridges (`Response -> Weekly` 5× rule and `Weekly -> Response` Tier 1 canonical reuse) plus week-over-week theme trends.

#### Modules
`bridge/{frequency,canonical_service}.py`, `retrieval/canonical_store.py`, `agents/rag_agent.py` (Tier 1 step), `reviews/trends.py`, `api/routers/explainers.py`, `web/` (Canonical Explainers View + Pulse trends).

#### Tasks
- [ ] Finalize `bridge/frequency.py`: exact rolling 7-day window against `ClockPort.now()` (`D16`), `at_threshold(window=7d, n=5)`, and `GET /api/questions/frequency`.
- [ ] Wire `MERGE_FREQUENT_QUESTIONS` in `weekly_graph.py` so `>= 5×` questions inject into `pulse_agent` and `weekly_pulses.surfaced_questions_json`.
- [ ] Verify `planner.py` alias map routes all 5 variants in `data/raw/questions/repeat_set.csv` to a single `cluster_key`.
- [ ] Implement `retrieval/canonical_store.py` (Tier 1) enforcing **topic + entity compatibility** before semantic matching (preventing generic explainers from hijacking scheme-specific questions) and `bridge/canonical_service.py` (promote, supersede prior active per topic, mark `STALE` on source hash change, increment `reuse_count`).
- [ ] Enable Tier 1 → Tier 2 flow in `agents/rag_agent.py` (`retrieval_mode = CANONICAL_REUSE`, citing 1 official URL from the explainer's `source_ids`).
- [ ] Implement `reviews/trends.py` (`UP`, `DOWN`, `NEW`, `FLAT` vs. previous week) and surface in Weekly Pulse UI.
- [ ] Build `web/` Canonical Explainers View (`GET /api/explainers`: active bullets, 2 official links, origin theme, approval timestamp, `reuse_count`).

#### Tests & Exit Gate
- [ ] Bridge unit tests: 4 occurrences do not surface, 5 do; events >7 days old are excluded via `FakeClock`; generic explainer does not match scheme-specific query; reuse increments `reuse_count`; two-week trend fixture produces exact labels.
- [ ] **Exit Gate:** Live end-to-end demo passes for both directions (`repeat_set.csv` appears in Weekly Pulse; follow-up investor question answers via `CANONICAL_REUSE`).

---

### Phase 6: Approval Gate & MCP (`M`)
**Dependencies:** Phases 3, 4, 5  
**Goal:** Wire the 5 isolated weekly approval actions to Google Docs & Gmail MCP (plus `DryRunMCP`) behind `payload_hash` and `idempotency_key` guarantees and build the Approval Screen.

#### Modules
`approvals/{service,executor,mcp_client}.py`, `api/routers/approvals.py`, `web/` (Approval Screen).

#### Tasks
- [ ] Stage the 5 independent `ApprovalAction` records at the end of `weekly_graph.py` (`DOC_APPEND_PULSE`, `DOC_APPEND_EXPLAINER`, `GMAIL_DRAFT_PULSE`, `GMAIL_DRAFT_EXPLAINER`, `EXPLAINER_ACTIVATE`) with `payload_preview`, `payload_hash`, `idempotency_key` (or pulse-only 2 actions on `NO_COVERAGE_PARTIAL`).
- [ ] Implement `approvals/service.py` and `executor.py`: verify `payload_hash` unchanged, transition `PENDING -> APPROVED -> EXECUTING -> EXECUTED | FAILED`, support `FAILED -> EXECUTING` retry with identical `idempotency_key`, supersede stale pending actions on week re-run, and connect `EXPLAINER_ACTIVATE` to `canonical_service.promote()`.
- [ ] Implement `approvals/mcp_client.py`: `DryRunMCP` adapter + real Google Docs (single configured Doc ID) and Gmail (`gmail.compose` draft-only) MCP sidecar adapters.
- [ ] Implement `GET /api/approvals`, `POST /api/approvals/{id}/approve`, `POST /api/approvals/{id}/reject`, and the `web/` Approval Screen (preview, destination target, `NO_COVERAGE_PARTIAL` banner, `DryRun` mode badge).

#### Tests & Exit Gate
- [ ] Isolation tests: approving `A1` leaves `A2–A5` `PENDING` with 1 MCP call; payload tampering invalidates approval; duplicate approve clicks trigger only 1 MCP execution; failed MCP call retries cleanly.
- [ ] **Exit Gate:** State-diff tests pass in `DryRunMCP` mode, and 1 real sandbox Google Doc append + 1 Gmail draft succeed via MCP.

---

### Phase 7: Security & Operations Hardening (`M`)
**Dependencies:** Phase 6  
**Goal:** Harden authentication, concurrency, error recovery, and observability for public deployment.

#### Tasks
- [ ] Implement session/JWT auth with `reviewer` and `admin` roles (`api/deps.py`); derive `decided_by` and `edited_by` strictly from authenticated session; restrict `/api/admin/corpus/refresh` to `admin`.
- [ ] Protect `POST /api/weekly/run` with shared cron secret header; add `scheduler/cron_entry.py` and external cron configuration.
- [ ] Add rate limiting on `POST /api/queue/ingest`, single-run lock on weekly runs, PostgreSQL `SKIP LOCKED` worker claiming, and timeout recovery (`PROCESSING -> ERROR`).
- [ ] Conduct prompt-injection & tool-isolation audit verifying agents hold zero MCP/DB/file handles.
- [ ] Verify `observability/tracing.py` exports IDs and counts only (zero free text) and LangGraph/state checkpointer writes pass `pii_persistence.py`.

#### Exit Gate
- [ ] Unauthenticated write requests return `401/403`; concurrent workers never claim the same queue item; trace exports contain zero user/review text.

---

### Phase 8: Evaluation Harness (`M`)
**Dependencies:** Phases 3–7  
**Goal:** Implement the automated end-to-end verification suite over the assembled system matching all 3 mandatory checks in [PROBLEMSTATEMENT.md](file:///c:/Users/jaya.manocha/Documents/myProjects/Capstone/PROBLEMSTATEMENT.md#L104-L124).

#### Modules
`evals/run_all.py`, `tests/eval/*`.

#### Tasks
- [ ] **Check 1 (Feasibility):** Automated queue batch verifying 100% defined outcomes + `attempted_docs` on `NOT_COVERED`, theme `review_ids` traceability, strict word/bullet/sentence/link caps, and autonomous weekly execution to `AWAITING_APPROVAL`.
- [ ] **Check 2 (Edits & State Isolation):** `snapshot_db()` + `diff_state()` wrapper validating isolated draft edit, single draft approval/rejection, and single weekly approval (`A1` executed while `A2–A5` remain `PENDING` with 1 `DryRunMCP` call).
- [ ] **Check 3 (Grounding, Compliance & Privacy):** 15-claim cross-loop provenance audit; adversarial advice/comparison/Hinglish refusal + educational link check; adversarial PII matrix (`PAN`, `Aadhaar`, `account`, `OTP` — plain, spaced, masked, rephrased, repeated) across both loops followed by full scan of logs, DB tables, API payloads, and agent state snapshots (must return 0 hits); source-purity check (no non-allowlisted URL or review text cited as fact).
- [ ] Generate structured pass/fail evaluation report with evidence artifacts.

#### Exit Gate
- [ ] `python -m evals.run_all` passes all checks in one command against the assembled system (`DryRunMCP` mode).

---

### Phase 9: Deployment & Demo Readiness (`S`)
**Dependencies:** Phase 8  
**Goal:** Deploy the containerized application with HTTPS and verify a repeatable end-to-end demo.

#### Tasks
- [ ] Build `Dockerfile`s & `docker-compose.yml` for `web/` (Next.js), FastAPI API + worker, MCP sidecar, and managed PostgreSQL (+ pgvector/Chroma).
- [ ] Configure HTTPS, secrets manager (LLM keys, OAuth refresh tokens, cron secret), automated DB migrations, corpus indexing, and initial demo seed on deploy.
- [ ] Configure external cron calling `POST /api/weekly/run`.
- [ ] Smoke-test deployed public URL with `evals/run_all.py` (`DryRunMCP`) and verify all 5 UI views.
- [ ] Run live scripted demo: PII refusal, advice refusal (`Flagged: User asked for advice`), 5× question bridge → Weekly Pulse, week-over-week trends, Canonical Explainer activation → Response Loop `CANONICAL_REUSE`, and isolated Google Doc append + Gmail draft approval.

#### Exit Gate
- [ ] Public HTTPS URL serves all 5 UI views cleanly, `evals/run_all.py` passes, and one live Google Doc append + Gmail draft succeed via human approval.

---

## 4. Requirement Traceability Matrix

| Problem Statement Requirement | Implementing Phase(s) | Key Verification |
| :--- | :--- | :--- |
| Multi-agent Response Loop (Orchestrator, Agentic RAG over 5 HDFC URLs, SEBI/AMFI Reviewer) | Phases 2, 3, 5 | Phase 3 exit gate, Check 1 & 3 |
| Weekly Loop (CSV ingest, `<= 5` themes, top 3, `<= 250w` pulse w/ 3 quotes & 3 actions, `<= 6` bullet explainer w/ 2 links) | Phase 4 | Phase 4 exit gate, Check 1 |
| Bidirectional Bridge (`>= 5×/week` surfacing + canonical explainer reuse) | Phase 5 | Phase 5 live demo |
| Code-enforced facts-only & zero-PII architecture | Phase 1 (+ Phase 0 scrub) | Phase 1 suite (`>= 90%` cov), Check 3 |
| 5 UI Views (Queue, Weekly Pulse, Sources, Approval Screen, Canonical Explainers) | Phases 2, 3, 4, 5, 6 | Phase 9 UI smoke test |
| Strict citations, official-only sources, explicit fallback naming searched docs | Phases 1, 2, 3 | Source-purity & Check 1/3 |
| Human approval gate + state isolation (Docs & Gmail MCP) | Phase 6 | Check 2 `diff_state` tests |
| Scheduled orchestration + deployment + 3 system evaluations | Phases 7, 8, 9 | `evals/run_all.py` + live deploy |

---

## 5. Cross-Phase Governance

- **Regression Gate:** Run Phase 1 guardrail and PII canary suites in CI on every commit across Phases 2–9.
- **Definition of Done per Phase:** Code & migrations merged, unit/integration tests passing, guardrail regression green, no unguarded log sink, phase exit gate verified.
- **Feature Flags:** Use `LLM_MODE=fake|real`, `MCP_MODE=dryrun|live`, and `CANONICAL_REUSE_ENABLED=true|false` so early phases remain testable and demonstrable independently.
