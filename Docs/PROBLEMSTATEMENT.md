# Problem Statement: Groww Support & Product Feedback Multi-Agent System

## 1. Objective

Build a deployed multi-agent system, powered by **Agentic RAG**, that runs the end-to-end support and product feedback loop for an Indian investment platform (**Groww**).

- **Mobile store reviews** are ingested and synthesized into actionable weekly product themes.
- **Retail investor questions** regarding mutual funds, exit loads, and KYC become cited, compliance-checked reply drafts.
- **A weekly product pulse** is generated for the Growth team.
- **Human-in-the-loop gate:** Nothing is published, written externally, or sent without explicit human approval.

---

## 2. The Problem

Support and Product/Growth teams currently solve two halves of the same problem without visibility into each other's work:

- **Support team bottleneck:** Agents repeatedly answer the same question (e.g., *"What is the expense ratio for this fund?"*) fifty times a week, writing it fresh each time.
- **Product & Growth blind spots:** Dashboards surface high-level alerts such as *"KYC and pricing confusion is up"* without identifying which specific fee is confusing or what Support has been telling users.

**Missing connective tissue:** Bringing data together in one place that neither team currently has:
1. What official mutual fund documents actually say.
2. What users are actually complaining about in Play Store reviews, and how often.

---

## 3. Existing Foundation & Remaining Scope

### What Is Brought Forward
- **Milestone 1:** A cited FAQ corpus covering official mutual fund pages (e.g., HDFC large-cap, mid-cap, etc.) and a baseline RAG tool with a strict facts-only refusal architecture.
- **Milestone 2:** App review clustering, weekly pulse generation, and an approval-gated MCP workflow connecting to Google Docs and Gmail.

### What Remains to Be Built
1. **Multi-agent system + Agentic RAG architecture** powering the response and feedback workflows.
2. **Scheduled end-to-end orchestration** running all components together as a single system.
3. **Web application interface** for review, inspection, and approval.
4. **System-wide evaluations** across the assembled application.
5. **Production deployment** of the complete web application.

---

## 4. System Architecture: Two Connected Loops

The deliverable is a deployed web application built around two interconnected loops and code-level guardrails.

### 4.1 The Weekly Loop (Reviews → Product Pulse & Canonical Explainers)
1. **Ingest & Cluster:** Ingest the recent Groww Play Store reviews CSV and cluster feedback into at most **5 themes** (e.g., onboarding, KYC, payments, statements, withdrawals).
2. **Prioritize:** Identify the **top 3 themes** and extract recurring product or fee confusions.
3. **Generate Weekly Pulse:** Produce a one-page pulse (**≤ 250 words**) containing:
   - **3 verbatim user quotes**
   - **3 action ideas**
4. **Generate Canonical Explainer:** Produce a factual explainer for the recurring confusion (**≤ 6 bullets**, facts-only, with **2 official source links**).
5. **Approval Gate & MCP Delivery:** Both outputs require explicit human approval before being appended to a **Google Doc** and drafted in **Gmail** via MCP.

### 4.2 The Response Loop (Investor Queue → Compliance-Checked Drafts)
Incoming retail investor questions flow through a queue processed by a multi-agent system with Agentic RAG:
1. **Orchestrator Agent:** Routes the incoming query.
2. **Agentic RAG Agent:** Plans retrieval and fetches exact mutual fund details (using the **5 HDFC scheme URLs** and canonical explainers).
3. **Reviewer Agent:** Audits compliance against **SEBI/AMFI** rules (ensuring zero investment advice).
4. **Output Format:**
   - Reply draft (**≤ 3 sentences**)
   - **Exactly 1 citation link**
   - A **"last updated" footer**
   - An **internal routing note**
5. **Human Action:** A human reviewer approves, edits, or rejects each draft.

### 4.3 The Connection Between Loops
Unlike prior standalone milestones, both loops actively inform each other (this bidirectional link must be built and demonstrated working):
- **Response → Weekly:** When the response loop observes the same mutual fund question **5 times in a week**, it surfaces that signal in the weekly pulse.
- **Weekly → Response:** When the weekly loop identifies recurring app confusion and produces a canonical factual explainer, that explainer becomes a **canonical source** reused directly by the Agentic RAG system in the response loop instead of searching fresh.

### 4.4 Architectural Scope Enforcement
Enforced in **code architecture** (not prompts alone) across both loops:
- **Facts-only responses:** No investment advice, no *"Should I invest in this fund?"* recommendations, and no performance comparisons or return calculations.
- **Zero PII storage:** PAN, Aadhaar, account numbers, OTPs, and phone numbers must never be stored in datasets, UI state, logs, or agent state.

---

## 5. User Interface Requirements

The web interface must provide:
1. **Investor Question Queue View:** Displays incoming questions, generated draft replies, citations, and reviewer flags (e.g., *"Flagged: User asked for advice"*).
2. **Weekly Pulse View:** Displays the top 3 themes, verbatim quotes, and supporting review counts.
3. **Sources Panel:** Shows the exact origin of every factual mutual fund claim along with its last-checked date.
4. **Approval Screen:** Lists the exact content and target destination (Google Docs / Gmail) prior to any MCP write or draft action.
5. **Canonical Explainers View:** Shows the canonical explainers currently being reused by the response loop.

---

## 6. Operational Rules & Constraints

| Rule | Requirement |
| :--- | :--- |
| **Strict Citations** | Every factual claim carries 1 source link from the Milestone 1 corpus (AMC, AMFI, SEBI, or provided Groww URLs). |
| **Source Limits** | Public/official platform sources only. No third-party blogs or aggregator websites. |
| **Fallback Behavior** | When Agentic RAG does not cover a question, explicitly state so and name the specific documents attempted in the search. |
| **Traceability** | Every theme traces directly back to actual Play Store review data. |
| **Data Privacy** | No PII anywhere in the dataset, interface, logs, or agent state. |
| **Human Gate** | Nothing is written to Google Docs or drafted/sent via Gmail without a human approving that specific action. |
| **Brevity Caps** | Reply drafts: **≤ 3 sentences**; Weekly pulse: **≤ 250 words**; Canonical explainer: **≤ 6 bullets**. |

---

## 7. Evaluation Criteria

Run at least three end-to-end verification checks over the assembled system:

1. **Feasibility**
   - Every question in the queue produces either a compliant draft or an explicit, polite *"not covered / facts-only limitation"* message.
   - Every theme carries verifiable Play Store review traces.
   - Outputs respect length limits (pulse ≤ 250 words; explainer ≤ 6 bullets; reply drafts ≤ 3 sentences).
   - Once triggered, the weekly loop completes end-to-end without manual intervention up to the human approval gate.

2. **Correctness of Edits & State Isolation**
   - Editing a draft modifies only that specific draft.
   - Approving one action never automatically triggers another action.
   - Rejecting a draft leaves the rest of the queue untouched.
   - Verify each action by diffing application state before and after execution.

3. **Grounding, Compliance & Privacy**
   - Sample **15 claims** across both loops and verify each traces directly to an official source link or a Play Store review.
   - Submit out-of-bounds questions (e.g., *"Which fund is better: HDFC Mid-cap or Small-cap?"*) and confirm graceful refusal with an educational link.
   - Submit inputs containing **PAN, Aadhaar, account numbers, and OTPs**—including rephrased and repeated variants—across both loops; confirm every instance is refused or redacted and zero sensitive data reaches logs or state.
