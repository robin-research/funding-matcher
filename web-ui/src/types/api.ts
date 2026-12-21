/**
 * TypeScript types matching the backend API schemas
 */

/** Applicant legal form (controlled vocabulary; mirrors models/project.py LegalForm). */
export type LegalForm =
  | 'eingetragener_verein'
  | 'stiftung'
  | 'gemeinnuetzige_gesellschaft'
  | 'unternehmen'
  | 'kommune_oeffentlich'
  | 'sonstige'

/** Who is applying — a flat object (mirrors the backend Project.applicant). `kind` selects the type;
 *  `age` applies to an individual, `legal_form`/`is_gemeinnuetzig` to an organization. */
export interface Applicant {
  kind?: 'individual' | 'organization' | 'informal_initiative' | null
  age?: number | null
  legal_form?: LegalForm | null
  is_gemeinnuetzig?: boolean | null
}

/** Eligibility profile — hard knockouts only. Offer terms (amount/rate/duration) are handled by the
 *  soft search facets, not here. See docs/eligibility-schema.md. */
export interface Project {
  project_location_nuts?: string | null
  project_has_started?: boolean | null
  project_is_noncommercial?: boolean | null
  applicant?: Applicant | null
}

export type EligibilityStatus = 'ELIGIBLE' | 'INELIGIBLE' | 'NEEDS_REVIEW'

export interface EligibilityResult {
  status: EligibilityStatus
  violations: string[]
  successes: string[]
  missing_fields: string[]
  unmodeled_requirements: string[]
  error?: string
}

export interface EntitySpan {
  text: string
  confidence: number
  start: number
  end: number
}

export interface ThemeLabel {
  label: string
  confidence: number
}

export interface FundingTags {
  funding_amount?: EntitySpan[]
  important_dates?: EntitySpan[]
  target_region?: EntitySpan[]
  eligible_applicant?: EntitySpan[]
  theme?: ThemeLabel[]
}

export interface FundingProgramListing {
  name: string
  organization: string
  url: string
  description: string
  tags?: FundingTags | null
  themes?: string[] | null
}

export interface SearchItem {
  id: string
  text?: string
  distance?: number
  reranker_score?: number
  eligibility_result?: EligibilityResult
  composite_score?: number
  program_data?: FundingProgramListing
}

export interface SearchResponse {
  items: SearchItem[]
  metadata?: {
    missing_fields_counts?: Record<string, {
      count: number
      user: string
    }>
  }
  debug?: unknown
}

export interface SearchRequest {
  text?: string
  project?: Project
  retrieve_limit?: number
  conformance_top_k?: number
  ranking_strategy?: 'bucketed' | 'additive' | 'multiplicative'
  dataset?: string
  attachments?: AttachmentItem[]
}

/** One uploaded document carried alongside extract/search/advisor requests.
 *  Shape mirrors `AttachmentItem` on the backend; populated client-side via
 *  the `/attachments/parse` endpoint. State lives in `App.tsx` so all three
 *  consumers see the same set. */
export interface AttachmentItem {
  filename: string
  text: string
}

export interface ProgramDetail {
  id: string
  created_at: string
  name: string
  organization: string
  url: string
  description?: string
  tags?: FundingTags | null
  themes?: string[] | null
  /** Scraper provenance (null for seeded programs). See ScrapeSourceMeta. */
  source_meta?: ScrapeSourceMeta | null
}

export interface ProgramBatchRequest {
  ids: string[]
}

export interface ProgramBatchResponse {
  programs: Record<string, ProgramDetail>
}

export interface ExtractRequest {
  text: string
  attachments?: AttachmentItem[]
}

export interface FieldMetadata {
  value?: any
  quote?: string | null
  reasoning: string
}

/** Metadata for the nested applicant: one FieldMetadata PER sub-field (each with its own quote +
 *  reasoning), or null when no applicant was extracted. Mirrors the backend's recursive metadata. */
export interface ApplicantMetadata {
  kind?: FieldMetadata | null
  age?: FieldMetadata | null
  legal_form?: FieldMetadata | null
  is_gemeinnuetzig?: FieldMetadata | null
}

/** Extraction metadata for the whole Project: leaf fields → FieldMetadata; `applicant` → nested. */
export interface ExtractionMetadata {
  project_location_nuts?: FieldMetadata
  project_has_started?: FieldMetadata
  project_is_noncommercial?: FieldMetadata
  applicant?: ApplicantMetadata | null
}

export interface ExtractResponse {
  project: Project
  metadata: ExtractionMetadata
}

export interface ParseFileResponse {
  text: string
  char_count: number
  filename: string
}

export type AdvisorScenario = 'clarify_fit' | 'project_chat'

/** Compact program record used by the @-mention autocomplete dropdown
 *  and to track which programs are inline-attached in a chat message.
 *  `organization` disambiguates similarly-named programs in the dropdown
 *  (inline @-text only renders the program name to stay compact). */
export interface ProgramSearchResult {
  id: string
  name: string
  organization?: string
}

export interface AdvisorStartRequest {
  scenario: AdvisorScenario
  project_text?: string
  /** User-authored opening line. The backend wraps it with the scenario's
   *  context block. The frontend always provides one (FAB → typed text /
   *  starter chip; Klären → "Passt mein Projekt zu @X?" template). */
  initial_message: string
  /** Programs the user @-mentioned in the first turn. The backend fetches
   *  each program's full description and appends it to the HumanMessage as
   *  a context block. */
  attached_program_ids?: string[]
  /** Step-1 uploaded documents. Captured at session start; frozen for the
   *  session's lifetime (new uploads require "Neuer Chat" to take effect). */
  attachments?: AttachmentItem[]
}

export interface AdvisorMessageRequest {
  message: string
  /** Programs the user @-mentioned in this follow-up turn. */
  attached_program_ids?: string[]
}

export type AdvisorStreamEvent =
  | { type: 'session'; session_id: string }
  | { type: 'chunk'; text: string }
  | { type: 'done' }
  | { type: 'error'; message: string }

/* ── Ingestion (scraper) admin ──────────────────────────────────── */

/** One seed URL handed to the scraper, with an optional curator comment/hint. */
export interface UrlSeed {
  url: string
  comment?: string
}

/** A URL with optional annotations: `role` (agent-assigned) or `comment` (curator). */
export interface UrlRef {
  url: string
  role?: string | null
  comment?: string | null
}

/** Scraping budget tier — caps SGAI credits + selects the reasoning model. */
export type ScrapeTier = 'sparsam' | 'standard' | 'gruendlich'

export interface EnqueueJobRequest {
  provided_urls: UrlSeed[]
  dataset: string
  requested_by?: string
  tier?: ScrapeTier
}

export interface EnqueueJobResponse {
  job_id: string
  status: string
}

export type JobStatus = 'queued' | 'claimed' | 'generating' | 'done' | 'error'

/** A scrape job row from GET /ingest/jobs (the queue + its lifecycle). */
export interface JobItem {
  id: string
  provided_urls: UrlSeed[]
  dataset: string
  tier?: ScrapeTier | null
  status: JobStatus
  requested_by?: string | null
  attempts: number
  error?: string | null
  result_count?: number | null
  created_at: string
  claimed_at?: string | null
  processed_at?: string | null
}

/** Provenance bag carried on a staged program (maps to source_meta). The scraper
 *  emits a single ranked `sources` list (sources[0] = main page); `provided_urls`
 *  are the caller's input seeds, stored for audit. */
export interface ScrapeSourceMeta {
  provided_urls?: UrlRef[] | null
  sources?: { title: string; url: string; type: 'html' | 'pdf'; check?: boolean }[] | null
  notes?: string | null
}

export type ReviewStatus = 'pending' | 'approved' | 'rejected'
export type GenStatus = 'idle' | 'running' | 'done' | 'error'

/** Row shape from GET /ingest/staging (list view — no description/source_meta). */
export interface StagingListItem {
  id: string
  job_id?: string | null
  name: string
  organization: string
  url: string
  dataset: string
  group_id?: string | null
  scrape_status?: string | null
  confidence?: string | null
  review_status: ReviewStatus
  promotion_target?: string | null
  promoted_program_id?: string | null
  reviewer?: string | null
  reviewed_at?: string | null
  promoted_at?: string | null
  created_at: string
  code_status?: GenStatus | null
  tags_status?: GenStatus | null
}

/** Full row from GET /ingest/staging/{id} (adds the body + metadata + review-time generation). */
export interface StagingDetail extends StagingListItem {
  description?: string | null
  language?: string | null
  source_meta?: ScrapeSourceMeta | null
  generated_code?: string | null
  generated_themes?: string[] | null
  generated_tags?: FundingTags | null
  code_error?: string | null
  tags_error?: string | null
}

export interface PromoteRequest {
  staging_id: string
  /** null = create a new program; a funding_programs id = update it. */
  promotion_target?: string | null
  reviewer?: string
  overrides?: Partial<{
    name: string
    organization: string
    url: string
    description: string
    themes: string[]
    source_meta: ScrapeSourceMeta
    tags: FundingTags
  }>
}

export interface PromoteResponse {
  program_id: string
  action: 'created' | 'updated'
}

export interface PromoteAllRequest {
  dataset?: string
  reviewer?: string
}

export interface PromoteAllResponse {
  promoted: number
  failed: number
  errors: { id: string; name: string; error: string }[]
}

export interface RejectRequest {
  staging_id: string
  reviewer?: string
  reason?: string
}

/* ── Live funding programs (admin browse / edit / delete) ───────── */

/** Row shape from GET /ingest/programs (light list — no description/code). */
export interface ProgramListItem {
  id: string
  name: string
  organization: string
  url: string
  dataset: string
  group_id?: string | null
  created_at: string
  /** Bumped only on a curator edit (admin panel / promote-update), not by the
   *  post-insert enrichment workers — so it equals created_at until truly edited. */
  updated_at?: string | null
  /** Excluded from every search path, but kept in the DB, listed here and still monitored —
   *  a source coming back is exactly what lets a curator un-hide it. Set automatically for
   *  scraper `needs_human` / `gave-up:*` records; only a curator clears it. */
  hidden?: boolean
  /** Freshness worker: set when a referenced source changed or went away. */
  is_obsolete?: boolean
  source_check_status?: 'changed' | 'unreachable' | 'unverifiable' | null
  source_changed_at?: string | null
  source_checked_at?: string | null
}

export interface ProgramListResponse {
  items: ProgramListItem[]
  total: number
}

/** Full row from GET /ingest/programs/{id} (incl. description, code, metadata). */
export interface ProgramFull extends ProgramListItem {
  description?: string | null
  language?: string | null
  code?: string | null
  themes?: string[] | null
  tags?: FundingTags | null
  source_meta?: ScrapeSourceMeta | null
}

/** PATCH body for /ingest/programs/{id} — only set fields are written. */
export type ProgramUpdate = Partial<{
  name: string
  organization: string
  url: string
  description: string
  group_id: string | null
  language: string | null
  themes: string[]
  source_meta: ScrapeSourceMeta
  tags: FundingTags
  /** Exclude from search (kept in the DB and still monitored). Curator-owned. */
  hidden: boolean
}>

/** One description revision (funding_program_revisions). Rows with a null description are the
 *  no-op audit entries (rescraper no_change_needed / needs_human); the rest are revertible
 *  versions. Newest first from GET /ingest/programs/{id}/revisions. */
export interface Revision {
  id: string
  program_id: string
  description?: string | null
  origin: 'rescraper' | 'curator' | 'scraper' | 'revert' | 'baseline' | string
  outcome?: 'updated' | 'no_change_needed' | 'needs_human' | null
  /** Short, spoken title of the change („Neue Antragsfrist ergänzt") — shown next to the note. */
  title?: string | null
  notes?: string | null
  /** Line-level diff vs the PREVIOUS stored description; each segment is Markdown rendered in a
   *  green (insert) / red-strikethrough (delete) container. Null for the first / for audit rows. */
  description_diff?: DescriptionDiffSegment[] | null
  /** Reference-list change this revision made: added / removed / replaced URLs, plus `refs` — a
   *  {url → {title, type}} map naming every touched URL (so a removed ref shows a name, not just its
   *  URL, and a per-item revert can reconstruct it). Null for a description-only revision. */
  source_changes?: {
    added?: string[]
    removed?: string[]
    replaced?: { old_url?: string; new_url?: string }[]
    refs?: Record<string, { title?: string; type?: string }>
  } | null
  /** The full reference list AFTER this revision ({url,title,type}) — used to render a color-coded
   *  reference view (unchanged grey / added green / removed red). Null for a text-only revision. */
  sources_snapshot?: { url?: string; title?: string; type?: string }[] | null
  /** Curator confirmation of an agent change (« Bestätigen »); null = still in the review queue. */
  reviewed_at?: string | null
  triage_refs?: { sources?: { url?: string }[] } | null
  reverts_revision_id?: string | null
  created_at: string
  created_by?: string | null
}

/** One block of a description diff (rendered as Markdown inside a coloured container). */
export interface DescriptionDiffSegment {
  op: 'equal' | 'insert' | 'delete'
  text: string
}

/** Per-reference freshness detail for the expanded Bestehende card. */
export interface SourceFreshness {
  url: string
  source_type?: 'html' | 'pdf' | string | null
  status?: 'changed' | 'unreachable' | 'unverifiable' | null
  /** How the last verified check was obtained: 'direct' (plain fetch), 'impersonate'
   *  (browser fingerprint, past a bot-block), 'island' (embedded JSON content), 'sgai'
   *  (rendered via ScrapeGraph), 'pdf_text' (PDF read as text → real diffs), 'pdf_bytes'
   *  (PDF we could NOT read — scan/encrypted → byte comparison only). Null when un-verified. */
  method?: 'direct' | 'impersonate' | 'island' | 'sgai' | 'pdf_text' | 'pdf_bytes' | string | null
  /** Freshness track: 'free' (HTTP 6h sweep), 'sgai' (SGAI-managed JS page, weekly),
   *  'manual' (SGAI gave up → human-only). */
  check_mode?: 'free' | 'sgai' | 'manual' | string | null
  /** `reason` is set on unreachable/unverifiable checks (e.g. "HTTP 403 – blockiert"). */
  history?: { at: string; sig: string; reason?: string }[]
  anchor_sig?: string | null
  anchor_at?: string | null
  last_success_at?: string | null
  /** When this source first went unreachable (preserved while offline, cleared on recovery) —
   *  shown on hover over the source's „Offline" badge. */
  unreachable_since?: string | null
  /** PDF only: set when the file was re-issued with IDENTICAL extracted text (bytes moved, content
   *  didn't). Informational — deliberately never flags the source. */
  pdf_reissued_at?: string | null
  verdict: 'unchanged' | 'changed' | 'substantive'
  summary: string
  /** A MAJOR change (most of the known-good content gone — redesign/hijack) is FROZEN for human
   *  approval, not auto-triaged: the card shows a „Handlungsbedarf" banner (Genehmigen/Verwerfen). */
  major?: boolean
  /** git-style unified-diff lines (HTML sources); empty for PDF / unchanged. */
  diff: string[]
  /** Signature of `diff` — the optimistic-concurrency base a per-hunk decisions batch is applied
   *  against (a 409 means the source changed since and must be re-reviewed). */
  diff_sig?: string
  /** One entry per shown diff hunk (aligned to `diff`'s hunk order): the change-triage agent's
   *  note — what it thinks the change is — or null where it said nothing. */
  hunk_notes?: (string | null)[]
  /** One entry per shown diff hunk (aligned to `diff`): the agent's laconic title for that change
   *  („Neue Antragsfrist"). Null for hunks judged before titles existed → falls back to the @@ header. */
  hunk_titles?: (string | null)[]
  /** Curator „harmless" marks: context-anchored slots dropped before hashing/diffing. */
  ignore_rules?: IgnoreRule[]
  /** Audit trail of accepted (Übernehmen) changes — by a curator or the triage agent. */
  adopted_log?: AdoptedEntry[]
  /** Audit trail of changes the RESCRAPER consumed (kept → resolved): each hunk + how it was
   *  resolved (outcome) + a link to the description revision. „Bearbeitete Änderungen". */
  rescrape_log?: RescrapeLogEntry[]
}

/** One „Bearbeitete Änderung": a kept hunk the rescraper resolved (mirrors AdoptedEntry + the
 *  outcome and the description revision it drove). */
export interface RescrapeLogEntry extends AdoptedEntry {
  outcome?: 'updated' | 'no_change_needed' | string | null
  revision_id?: string | null
}

/** One „Übernommene Änderung": a change accepted into the anchor (by user or agent). */
export interface AdoptedEntry {
  at?: string | null
  by?: 'user' | 'agent' | string
  region_key?: string | null
  /** The full unified-diff hunk body (' ' context / '-' old / '+' new) — for a rich, contextual
   *  render. Older entries may lack it; fall back to before/after. */
  body?: string[]
  /** The change that was accepted: the old (anchor) lines and the new (current) lines. */
  before?: string[]
  after?: string[]
  title?: string | null
  note?: string | null
  /** Noise category (agent adopts only — an adopt is non-meaningful, so the taxonomy applies). */
  category?: IgnoreCategory | string | null
}

/** Change-triage agent category for an ignored change (badge + trust level). */
export type IgnoreCategory =
  | 'zeitstempel' | 'widget' | 'navigation' | 'nachrichten' | 'querverweis' | 'kosmetik' | 'sonstiges'

/** One per-hunk decision in a batch: `index` into the reviewed diff's hunks; `action` = ignore
 *  (create a suppression rule) or adopt (accept just that hunk into the anchor). */
export type HunkAction = 'ignore' | 'adopt'
export interface SourceDecision {
  index: number
  action: HunkAction
}

/** A curator-marked harmless recurring change (context-anchored). */
export interface IgnoreRule {
  id: string
  before: string[]
  after: string[]
  max_gap: number
  sample: string
  created_at?: string
  /** Provenance: 'agent' = added by the change-triage agent; absent = curator. */
  created_by?: 'agent' | string
  /** Agent-authored laconic label of what the rule ignores (e.g. „Wetter-Widget"). */
  title?: string | null
  /** Agent classification of the ignored change (badge). */
  category?: IgnoreCategory | string | null
  /** Agent's one-line rationale — why this change is harmless. */
  note?: string | null
  /** Whether the rule currently catches anything on the page (false = context drifted). */
  active?: boolean
  /** The lines the rule currently drops from the page — what it actually suppresses now. */
  suppressed?: string[]
}

/** A possible duplicate of a staged program (same normalized URL). */
export interface DuplicateProgram {
  id: string
  name: string
  organization: string
  url: string
}

