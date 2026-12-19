export type UserRole = "reviewer" | "admin";

export interface AuthUser {
  username: string;
  role: UserRole;
  demo_mode?: boolean;
}

export type QuestionRoute =
  | "FACTUAL"
  | "OUT_OF_SCOPE"
  | "ACCOUNT_HANDOFF"
  | "OFF_TOPIC";

export type QuestionStatus =
  | "QUEUED"
  | "PROCESSING"
  | "DRAFT_READY"
  | "REFUSED_OUT_OF_SCOPE"
  | "NOT_COVERED"
  | "ACCOUNT_HANDOFF"
  | "ERROR"
  | "EDITED"
  | "APPROVED"
  | "REJECTED";

export type RetrievalMode = "TIER_2" | "CANONICAL_REUSE" | "NONE";

export interface DraftVersion {
  id: string;
  draft_id: string;
  version: number;
  text: string;
  edited_by: string;
  edited_at: string;
}

export interface ReplyDraft {
  id: string;
  question_id: string;
  status: string;
  version: number;
  draft_text: string;
  source_id: string | null;
  citation_url: string | null;
  footer: string;
  routing_note: string;
  compliance_verdict: string;
  reviewer_flags: string[];
  evidence_chunk_ids: string[];
  attempted_docs: string[];
  retrieval_mode: RetrievalMode;
  canonical_explainer_id: string | null;
}

export interface QueueItem {
  id: string;
  question_id: string;
  sanitized_text: string;
  cluster_key: string | null;
  route: QuestionRoute | null;
  status: QuestionStatus;
  created_at: string;
  draft: ReplyDraft;
  versions: DraftVersion[];
}

export interface QueueListResponse {
  total: number;
  items: QueueItem[];
}

export type SourceCategory = "AMC" | "AMFI" | "SEBI" | "GROWW";

export interface SourceItem {
  id: string;
  url: string;
  title: string;
  category: SourceCategory;
  scheme_id: string | null;
  topics: string[];
  required: boolean;
  last_checked_at: string | null;
  content_hash: string | null;
  chunk_count: number;
}

export interface SourcesListResponse {
  total: number;
  sources: SourceItem[];
}

export interface ClaimEvidenceItem {
  chunk_id: string;
  source_id: string;
  source_title: string;
  section_heading: string;
  snippet: string;
  url: string;
  category: SourceCategory;
  last_checked_at: string | null;
}

export interface ClaimProvenance {
  draft_id: string;
  question_id: string;
  draft_text: string;
  source_id: string | null;
  source_title: string | null;
  citation_url: string | null;
  category: SourceCategory | null;
  last_checked_at: string | null;
  retrieval_mode: RetrievalMode;
  attempted_docs: string[];
  evidence: ClaimEvidenceItem[];
}

export interface QuestionFrequencyItem {
  cluster_key: string;
  count: number;
  meets_threshold: boolean;
  latest_occurred_at: string | null;
}

export interface QuestionFrequencyResponse {
  window_days: number;
  threshold: number;
  as_of: string;
  counts: QuestionFrequencyItem[];
  threshold_hits: QuestionFrequencyItem[];
}

export interface WeeklyRunMeta {
  id: string;
  week_label: string;
  status: string;
  triggered_at: string;
  completed_at: string | null;
  error: string | null;
}

export interface WeeklyBatchStats {
  week_label: string;
  total_reviews: number;
  clusterable_reviews: number;
  short_excluded_count: number;
  redacted_count: number;
}

export interface WeeklyThemeItem {
  id: string;
  run_id: string;
  theme_name: string;
  rank: number;
  review_count: number;
  review_ids: string[];
  confusion_summary: string;
}

export interface ThemeTrendItem {
  run_id: string;
  theme_name: string;
  prev_count: number;
  count: number;
  delta: number;
  label: "UP" | "DOWN" | "NEW" | "FLAT";
}

export interface PulseQuote {
  review_id: string;
  text: string;
}

export interface WeeklyPulseData {
  id: string;
  run_id: string;
  markdown: string;
  word_count: number;
  quotes: PulseQuote[];
  actions: string[];
  surfaced_questions: Array<{ cluster_key?: string; count?: number }>;
}

export interface ExplainerEvidence {
  chunk_id: string;
  source_id: string;
  snippet: string;
  url: string | null;
}

export type ExplainerStatus = "ACTIVE" | "STAGED" | "STALE" | "SUPERSEDED";

export interface CanonicalExplainer {
  id: string;
  run_id: string;
  topic: string;
  origin_theme: string;
  week_label: string | null;
  entities: string[];
  bullets: string[];
  source_ids: string[];
  source_urls: string[];
  evidence: ExplainerEvidence[];
  status: ExplainerStatus;
  approved_at: string | null;
  reuse_count: number;
}

export interface ExplainersListResponse {
  total: number;
  active_count: number;
  explainers: CanonicalExplainer[];
}

export interface WeeklyRunDetail {
  run: WeeklyRunMeta;
  batch_stats: WeeklyBatchStats | null;
  themes: WeeklyThemeItem[];
  trends: ThemeTrendItem[];
  pulse: WeeklyPulseData | null;
  explainer: CanonicalExplainer | null;
}

export interface WeeklyRunsList {
  total: number;
  available_weeks: string[];
  runs: WeeklyRunMeta[];
}

export interface ReviewTrace {
  review_id: string;
  batch_id: string;
  week_label: string | null;
  rating: number;
  sanitized_text: string;
  review_date: string;
  quote_eligible: boolean;
}

export type ApprovalStatus =
  | "PENDING"
  | "APPROVED"
  | "EXECUTING"
  | "EXECUTED"
  | "FAILED"
  | "REJECTED"
  | "SUPERSEDED";

export type ActionType =
  | "DOC_APPEND_PULSE"
  | "DOC_APPEND_EXPLAINER"
  | "GMAIL_DRAFT_PULSE"
  | "GMAIL_DRAFT_EXPLAINER"
  | "EXPLAINER_ACTIVATE";

export interface ApprovalActionItem {
  id: string;
  run_id: string;
  action_type: ActionType;
  entity_id: string;
  target_label: string;
  payload_preview: string;
  payload_hash: string;
  idempotency_key: string;
  status: ApprovalStatus;
  error: string | null;
  decided_by: string | null;
  decided_at: string | null;
  executed_at: string | null;
}

export interface ApprovalsListResponse {
  mcp_mode: "dryrun" | "live";
  google_doc_id_configured: boolean;
  latest_run_id: string | null;
  latest_run_week: string | null;
  latest_run_status: string | null;
  total: number;
  pending_count: number;
  actions: ApprovalActionItem[];
}

export interface TraceEventItem {
  trace_id: string;
  event_name: string;
  occurred_at: string;
  status: string | null;
  actor_role: string | null;
  ids: Record<string, string>;
  counts: Record<string, number>;
}

export interface TraceExportResponse {
  total: number;
  events: TraceEventItem[];
}
