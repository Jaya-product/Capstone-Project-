import type {
  ClaimEvidenceItem,
  QueueItem,
  SourceCategory,
  ThemeTrendItem,
  TraceEventItem,
} from "@/lib/types";

/* ---------- Client-side PII detection (mirrors backend guardrails/pii.py) ---------- */

const PII_PATTERNS: Array<[RegExp, string]> = [
  [/\b[A-Z]{5}\s?-?\d{4}\s?-?[A-Z]\b/i, "a PAN"],
  [/(?<![A-Za-z0-9])(?:\d[\s\-]?){11}\d(?![A-Za-z0-9])/, "an Aadhaar number"],
  [/(account|acct|khata|folio|a\/c|acc\s*no)\D{0,15}(?:\d[\s\-]?){9,18}/i, "an account number"],
  [/\b(?:otp|verification\s*code|passcode|mpin|tpin|pin)\D{0,8}\d{4,8}\b/i, "a one-time code"],
  [/(?<![A-Za-z0-9])(?:\+?91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}(?![A-Za-z0-9])/, "a phone number"],
];

export function detectPiiClient(text: string): string | null {
  if (!text) return null;
  const norm = text.normalize("NFKC");
  for (const [regex, label] of PII_PATTERNS) {
    if (regex.test(norm)) return label;
  }
  return null;
}

/* ---------- Abbreviation-safe sentence splitter (mirrors sentences.py) ---------- */

const DOT_PLACEHOLDER = "<DOT>";
const MULTI_DOT_RE = /\b(?:e\.g\.|i\.e\.|w\.e\.f\.|u\.s\.|p\.a\.|a\.m\.|p\.m\.)/gi;
const SINGLE_DOT_RE =
  /\b(?:Rs|Re|Mr|Mrs|Ms|Dr|Prof|Sr|Jr|St|No|Nos|Fig|Ref|Approx|Etc|Vs|Ltd|Pvt|Inc|Co|AMC|Cr|Min|Max)\./gi;
const DOTTED_DATE_RE = /\b\d{1,2}\.\d{1,2}\.\d{2,4}\b/g;
const DECIMAL_RE = /(?<=\d)\.(?=\d)/g;
const LIST_INDEX_RE = /(^|\n)(\s*\d+)\.(?=\s)/g;
const ELLIPSIS_RE = /\.{3}/g;

export function splitSentences(text: string): string[] {
  if (!text || !text.trim()) return [];
  const maskDots = (m: string) => m.replaceAll(".", DOT_PLACEHOLDER);
  const masked = text
    .trim()
    .replace(ELLIPSIS_RE, DOT_PLACEHOLDER.repeat(3))
    .replace(MULTI_DOT_RE, maskDots)
    .replace(DOTTED_DATE_RE, maskDots)
    .replace(DECIMAL_RE, DOT_PLACEHOLDER)
    .replace(LIST_INDEX_RE, (_m, p1: string, p2: string) => `${p1}${p2}${DOT_PLACEHOLDER}`)
    .replace(SINGLE_DOT_RE, maskDots);

  return masked
    .split(/(?<=[.!?])\s+|\n+/)
    .map((part) => part.replaceAll(DOT_PLACEHOLDER, ".").trim())
    .filter(Boolean);
}

/* ---------- Fallback "Searched:" handling ---------- */

const SEARCHED_LINE_RE = /^searched\s*:\s*.+$/im;

export function stripFallbackSearchedLine(text: string): string {
  return text
    .split(/\r?\n/)
    .filter((line) => !SEARCHED_LINE_RE.test(line.trim()))
    .join("\n")
    .trim();
}

export function restoreFallbackSearchedLine(
  editedBody: string,
  attemptedDocs: string[],
): string {
  const clean = editedBody.trim();
  if (SEARCHED_LINE_RE.test(clean)) return clean;
  if (attemptedDocs.length === 0) return clean;
  return `${clean}\nSearched: ${attemptedDocs.slice(0, 5).join(", ")}`;
}

/* ---------- Grounding & figure matching ---------- */

const NUM_OR_PCT_RE = /(?:₹|\bRs\.?\s*|\bINR\s*)?\d+(?:,\d+)*(?:\.\d+)?%?/gi;

export function extractFigures(text: string): string[] {
  const matches = text.match(NUM_OR_PCT_RE) || [];
  return matches.map((raw) => {
    let clean = raw.replace(/[₹,\s]/g, "").replace(/^(?:rs\.?|inr)/i, "");
    if (clean.includes(".")) {
      const hasPct = clean.endsWith("%");
      const numPart = (hasPct ? clean.slice(0, -1) : clean)
        .replace(/0+$/, "")
        .replace(/\.$/, "");
      clean = (numPart || "0") + (hasPct ? "%" : "");
    }
    return clean;
  });
}

export function getDisplayFiguresMap(text: string): Map<string, string> {
  const matches = text.match(NUM_OR_PCT_RE) || [];
  const out = new Map<string, string>();
  for (const m of matches) {
    const norm = extractFigures(m)[0];
    if (norm && !out.has(norm)) {
      out.set(norm, m.trim());
    }
  }
  return out;
}

export function highlightFiguresInText(
  snippet: string,
  replyText: string,
): Array<{ text: string; matched: boolean }> {
  const replyNums = new Set(extractFigures(replyText));
  if (replyNums.size === 0) return [{ text: snippet, matched: false }];

  const parts: Array<{ text: string; matched: boolean }> = [];
  const regex = new RegExp(NUM_OR_PCT_RE.source, "gi");
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = regex.exec(snippet)) !== null) {
    if (match.index > lastIndex) {
      parts.push({ text: snippet.slice(lastIndex, match.index), matched: false });
    }
    const raw = match[0];
    const norm = extractFigures(raw)[0] || "";
    const normBare = norm.replace(/%$/, "");
    const matched = replyNums.has(norm) || replyNums.has(normBare) || replyNums.has(`${normBare}%`);
    parts.push({ text: raw, matched });
    lastIndex = match.index + raw.length;
  }
  if (lastIndex < snippet.length) {
    parts.push({ text: snippet.slice(lastIndex), matched: false });
  }
  return parts.length > 0 ? parts : [{ text: snippet, matched: false }];
}

export interface DraftProblem {
  sentenceIndex?: number;
  msg: string;
  isPii?: boolean;
  isBackendFlag?: boolean;
}

const NON_FACTUAL_ROUTES = new Set(["OUT_OF_SCOPE", "ACCOUNT_HANDOFF", "OFF_TOPIC"]);

export function isNonFactualOrUncovered(item: QueueItem): boolean {
  return (
    item.status === "NOT_COVERED" ||
    (item.route !== null && NON_FACTUAL_ROUTES.has(item.route))
  );
}

export function cleanPlainFlag(flag: string): string {
  return flag
    .replace(/^Flagged:\s*/i, "")
    .replace(/\bLLM\b/gi, "automated check")
    .replace(/\bchunk(s)?\b/gi, "passage$1")
    .replace(/\bcluster[_\s]key\b/gi, "topic")
    .trim();
}

export function analyzeDraftChecks(
  item: QueueItem,
  bodyText: string,
  evidence: ClaimEvidenceItem[],
  sourceTitle?: string | null,
): DraftProblem[] {
  const out: DraftProblem[] = [];
  const cleanBody =
    item.status === "NOT_COVERED" ? stripFallbackSearchedLine(bodyText) : bodyText;
  const sentences = splitSentences(cleanBody);
  const cap = item.status === "NOT_COVERED" ? 2 : 3;

  // 1. Numeric/percentage grounding for factual covered drafts with evidence
  if (!isNonFactualOrUncovered(item) && item.route === "FACTUAL" && evidence.length > 0) {
    const evText = evidence.map((e) => e.snippet).join(" ");
    const evFigures = new Set(extractFigures(evText));
    const evBare = new Set(Array.from(evFigures).map((f) => f.replace(/%$/, "")));
    const srcLabel = sourceTitle || "official";

    sentences.forEach((sent, idx) => {
      const figs = extractFigures(sent);
      const dispMap = getDisplayFiguresMap(sent);
      const missing: string[] = [];
      for (const f of figs) {
        const bare = f.replace(/%$/, "");
        if (!evFigures.has(f) && !evBare.has(bare)) {
          missing.push(dispMap.get(f) || f);
        }
      }
      if (missing.length > 0) {
        out.push({
          sentenceIndex: idx,
          msg: `${missing.join(", ")} isn't on the ${srcLabel} page.`,
        });
      }
    });
  }

  // 2. Sentence cap
  if (sentences.length > cap) {
    out.push({
      msg: `The reply has ${sentences.length} sentences. Keep it to ${cap}.`,
    });
  }

  // 3. PII check
  const piiLabel = detectPiiClient(bodyText);
  if (piiLabel) {
    out.push({
      msg: `The reply contains ${piiLabel}.`,
      isPii: true,
    });
  }

  // 4. Backend compliance flags on unedited FACTUAL covered drafts
  if (
    !isNonFactualOrUncovered(item) &&
    item.route === "FACTUAL" &&
    item.status !== "EDITED" &&
    item.draft.compliance_verdict === "FLAGGED" &&
    item.draft.reviewer_flags.length > 0 &&
    out.length === 0
  ) {
    for (const f of item.draft.reviewer_flags) {
      out.push({
        msg: cleanPlainFlag(f),
        isBackendFlag: true,
      });
    }
  }

  return out;
}

/* ---------- Sentence -> Evidence mapping for hover highlighting ---------- */

export function mapSentencesToEvidence(
  sentences: string[],
  evidence: ClaimEvidenceItem[],
): Array<number | null> {
  if (evidence.length === 0) return sentences.map(() => null);
  return sentences.map((sent) => {
    const sWords = new Set(
      sent
        .toLowerCase()
        .split(/[^a-z0-9%.₹]+/)
        .filter((w) => w.length >= 3),
    );
    const sNums = new Set(extractFigures(sent));
    let bestIdx = 0;
    let bestScore = -1;
    evidence.forEach((ev, idx) => {
      const evLow = ev.snippet.toLowerCase();
      let score = 0;
      sWords.forEach((w) => {
        if (evLow.includes(w)) score += 1;
      });
      sNums.forEach((n) => {
        if (evLow.includes(n.replace(/%$/, ""))) score += 3;
      });
      if (score > bestScore) {
        bestScore = score;
        bestIdx = idx;
      }
    });
    return bestScore > 0 ? bestIdx : 0;
  });
}

/* ---------- Formatting & Plain-Word Maps ---------- */

export const THEME_LABELS: Record<string, string> = {
  payments: "Payments and charges",
  onboarding: "Onboarding and support",
  statements: "Statements and portfolio",
  kyc: "KYC",
  withdrawals: "Withdrawals",
};

export function readableThemeName(raw: string): string {
  const key = raw.trim().toLowerCase();
  return THEME_LABELS[key] || raw;
}

export const SOURCE_CATEGORY_LABELS: Record<SourceCategory, string> = {
  AMC: "HDFC",
  AMFI: "AMFI",
  SEBI: "SEBI",
  GROWW: "Groww",
};

export function domainOfUrl(url: string | null | undefined): string {
  if (!url) return "";
  return url.replace(/^https?:\/\/(www\.)?/i, "").split("/")[0] || "";
}

export function stripChunkPrefix(
  snippet: string,
  sourceTitle: string,
  sectionHeading: string,
): string {
  const clean = snippet.replace(/\s+/g, " ").trim();
  const marker = `— ${sectionHeading}:`;
  const idx = clean.indexOf(marker);
  if (idx !== -1 && idx < 180) {
    const rest = clean.slice(idx + marker.length).trim();
    if (rest) return rest;
  }
  const dashPrefix = `${sourceTitle} - ${sectionHeading}:`;
  if (clean.startsWith(dashPrefix)) {
    return clean.slice(dashPrefix.length).trim();
  }
  return clean;
}

export function formatShortDate(iso: string | null | undefined): string {
  if (!iso) return "15 Dec";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}

export function formatLongDate(iso: string | null | undefined): string {
  if (!iso) return "15 Dec 2026";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return d.toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

export function formatTimeHHMM(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
}

export function formatRelativeTime(iso: string | null | undefined): string {
  if (!iso) return "recently";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "recently";
  const diffSec = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000));
  if (diffSec < 60) return "just now";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins} min ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs} hour${hrs === 1 ? "" : "s"} ago`;
  const days = Math.floor(hrs / 24);
  if (days === 1) return "Yesterday";
  if (days < 7) return `${days} days ago`;
  return formatShortDate(iso);
}

const WEEK_START_DATES: Record<string, string> = {
  W01: "21 Sep",
  W02: "29 Sep",
  W03: "6 Oct",
  W04: "13 Oct",
  W05: "20 Oct",
  W06: "27 Oct",
  W07: "3 Nov",
  W08: "10 Nov",
  W09: "17 Nov",
  W10: "24 Nov",
  W11: "1 Dec",
  W12: "8 Dec",
};

export function weekDateLabel(weekLabel: string | null | undefined): string {
  if (!weekLabel) return "8 Dec";
  const norm = weekLabel.trim().toUpperCase();
  if (WEEK_START_DATES[norm]) return WEEK_START_DATES[norm];
  const m = norm.match(/^W(\d+)$/);
  if (m) {
    const w = Number(m[1]);
    return new Date(2026, 8, 21 + 7 * (w - 1)).toLocaleDateString("en-GB", {
      day: "numeric",
      month: "short",
    });
  }
  return weekLabel;
}

export function formatTopicLabel(clusterKey: string): string {
  const [topicPart, schemePart] = clusterKey.split(":");
  const topicClean = (topicPart || clusterKey)
    .replace(/_/g, " ")
    .replace(/\bter\b/i, "TER")
    .replace(/\bsip\b/i, "SIP")
    .replace(/\bkyc\b/i, "KYC")
    .replace(/\bnav\b/i, "NAV")
    .replace(/\bcas\b/i, "CAS")
    .replace(/\bautopay\b/i, "AutoPay");
  const titled = topicClean.charAt(0).toUpperCase() + topicClean.slice(1);
  if (!schemePart || schemePart === "general") return titled;
  const schemeClean = schemePart
    .replace(/_/g, " ")
    .replace(/\bhdfc\b/i, "HDFC")
    .replace(/\bamfi\b/i, "AMFI")
    .replace(/\bsebi\b/i, "SEBI")
    .replace(/\bgroww\b/i, "Groww")
    .replace(/\bmid cap\b/i, "Mid-Cap")
    .replace(/\bsmall cap\b/i, "Small Cap")
    .replace(/\bflexi cap\b/i, "Flexi Cap")
    .replace(/\bbaf\b/i, "Balanced Advantage");
  const schemeTitled = schemeClean.replace(/\b[a-z]/g, (ch) => ch.toUpperCase());
  return `${titled} (${schemeTitled})`;
}

export function hasExplainerGap(bullets: string[]): boolean {
  return bullets.some((b) => /\[REDACTED|\[email/i.test(b));
}

export function formatExplainerBullet(bullet: string): { text: string; isGap: boolean } {
  const isGap = /\[REDACTED|\[email/i.test(bullet);
  const text = bullet
    .replace(/\[REDACTED_PHONE\]/gi, "a phone number (removed)")
    .replace(/\[REDACTED_EMAIL\]|\[email\s+protected\]/gi, "an email address (removed)")
    .replace(/\[REDACTED_[A-Z_]+\]/gi, "personal details (removed)");
  return { text, isGap };
}

export function formatTrendLabel(tr: ThemeTrendItem | undefined): {
  text: string;
  pct: number | null;
} {
  if (!tr) return { text: "Top issue", pct: null };
  if (tr.label === "NEW" || tr.prev_count <= 0) {
    return { text: "First week", pct: null };
  }
  const pct = Math.round((tr.delta / tr.prev_count) * 100);
  if (Math.abs(pct) < 8 || tr.label === "FLAT") {
    return { text: "About the same", pct };
  }
  return {
    text: `${pct > 0 ? "Up" : "Down"} ${Math.abs(pct)}%`,
    pct,
  };
}

export function formatTraceSentence(ev: TraceEventItem): string {
  const actor = ev.actor_role === "admin" ? "An admin" : "A reviewer";
  switch (ev.event_name) {
    case "auth.login":
      return ev.status === "FAILED"
        ? "A sign-in attempt failed"
        : `${actor} signed in`;
    case "response.ingest":
      return "A new investor question was answered";
    case "response.ingest.pii_refused":
      return "A question was not saved because it contained personal details";
    case "response.draft.edit":
      return `${actor} edited a reply`;
    case "response.draft.approve":
      return `${actor} approved a reply`;
    case "response.draft.reject":
      return `${actor} rejected a reply`;
    case "weekly.run.triggered":
      return "Weekly pulse started";
    case "weekly.run.completed":
      return "Weekly pulse is ready";
    case "weekly.run.failed":
      return "Weekly pulse could not finish";
    case "approvals.action.approve":
      return `${actor} approved a weekly action`;
    case "approvals.action.reject":
      return `${actor} rejected a weekly action`;
    case "admin.corpus.refresh": {
      const checked = ev.counts.checked ?? 0;
      const updated = ev.counts.updated ?? 0;
      return `Official sources checked: ${checked} pages, ${updated} ${updated === 1 ? "change" : "changes"}`;
    }
    case "admin.queue.recover_timeouts": {
      const recovered = ev.counts.recovered ?? 0;
      return recovered > 0
        ? `${recovered} stuck ${recovered === 1 ? "question was" : "questions were"} marked as failed`
        : "Checked for stuck questions: none found";
    }
    default:
      return ev.event_name.replace(/\./g, " ");
  }
}

export function isQuestionStuck(item: QueueItem): boolean {
  if (item.status !== "PROCESSING" && item.status !== "QUEUED") return false;
  const ageMs = Date.now() - new Date(item.created_at).getTime();
  return ageMs > 5 * 60 * 1000;
}

export function minutesWaiting(createdAt: string): number {
  const ageMs = Math.max(0, Date.now() - new Date(createdAt).getTime());
  return Math.max(1, Math.round(ageMs / 60000));
}
