/**
 * API client for the ROBIN Funding Matcher backend
 */

import axios, { AxiosInstance } from 'axios'
import type {
  AttachmentItem,
  SearchRequest,
  SearchResponse,
  ProgramDetail,
  ProgramBatchRequest,
  ProgramBatchResponse,
  ProgramSearchResult,
  ExtractRequest,
  ExtractResponse,
  ParseFileResponse,
  AdvisorStartRequest,
  AdvisorStreamEvent,
  EnqueueJobRequest,
  EnqueueJobResponse,
  JobItem,
  JobStatus,
  StagingListItem,
  StagingDetail,
  PromoteRequest,
  PromoteResponse,
  PromoteAllRequest,
  PromoteAllResponse,
  RejectRequest,
  ReviewStatus,
  ProgramListResponse,
  ProgramFull,
  Revision,
  SourceFreshness,
  SourceDecision,
  ProgramUpdate,
  DuplicateProgram,
} from '../types/api'

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8030'

class ApiClient {
  private client: AxiosInstance

  constructor(baseURL: string) {
    this.client = axios.create({
      baseURL,
      headers: {
        'Content-Type': 'application/json',
      },
      timeout: 120000, // 2 minutes for conformance checks
    })

    // Add response interceptor for error handling
    this.client.interceptors.response.use(
      (response) => response,
      (error) => {
        console.error('API Error:', error.response?.data || error.message)
        throw error
      }
    )
  }

  /**
   * Extract project from free text description, optionally with attached
   * documents. The backend combines them server-side into a single context
   * for the extractor.
   */
  async extractProject(text: string, attachments?: AttachmentItem[]): Promise<ExtractResponse> {
    const request: ExtractRequest = {
      text,
      ...(attachments && attachments.length > 0 ? { attachments } : {}),
    }
    const response = await this.client.post<ExtractResponse>('/project/extract', request)
    return response.data
  }

  /**
   * Parse a .txt file and return its text content
   */
  async parseFile(file: File): Promise<ParseFileResponse> {
    const formData = new FormData()
    formData.append('file', file)
    const response = await this.client.post<ParseFileResponse>('/attachments/parse', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
    return response.data
  }

  /**
   * Get project schema for dynamic form generation
   */
  async getProjectSchema(): Promise<unknown> {
    const response = await this.client.get('/project/schema')
    return response.data
  }

  /**
   * Get field name to user-friendly description mapping
   */
  async getFieldDescriptions(): Promise<Record<string, string>> {
    const response = await this.client.get<Record<string, string>>('/project/field-descriptions')
    return response.data
  }

  /**
   * Search for matching funding programs
   */
  async search(request: SearchRequest): Promise<SearchResponse> {
    const response = await this.client.post<SearchResponse>('/matching/search', request)
    return response.data
  }

  /**
   * Get full details for a single program
   */
  async getProgramDetail(programId: string): Promise<ProgramDetail> {
    const response = await this.client.get<ProgramDetail>(`/programs/${programId}`)
    return response.data
  }

  /**
   * Batch fetch program details
   */
  async batchGetPrograms(ids: string[]): Promise<Record<string, ProgramDetail>> {
    const request: ProgramBatchRequest = { ids }
    const response = await this.client.post<ProgramBatchResponse>('/programs/batch', request)
    return response.data.programs
  }

  /**
   * Lightweight name-substring search of funding programs, scoped to one
   * dataset. Used by the advisor's @-mention autocomplete dropdown.
   */
  async searchPrograms(
    q: string,
    dataset: string,
    limit = 10,
  ): Promise<ProgramSearchResult[]> {
    const response = await this.client.get<ProgramSearchResult[]>('/programs/search', {
      params: { q, dataset, limit },
    })
    return response.data
  }

  /* ── Ingestion (scraper) admin ──────────────────────────────── */

  /** Enqueue a scrape job (one program's seed URLs) for the worker. */
  async enqueueScrapeJob(request: EnqueueJobRequest): Promise<EnqueueJobResponse> {
    const response = await this.client.post<EnqueueJobResponse>('/ingest/jobs', request)
    return response.data
  }

  /** Recent scrape jobs and their status (queued/claimed/done/error). */
  async listJobs(status?: JobStatus, limit = 20): Promise<JobItem[]> {
    const response = await this.client.get<JobItem[]>('/ingest/jobs', {
      params: { status, limit },
    })
    return response.data
  }

  /** List staged (scraped) programs, optionally filtered by review status / dataset. */
  async listStaging(
    reviewStatus: ReviewStatus | '' = 'pending',
    dataset?: string,
    limit = 50,
  ): Promise<StagingListItem[]> {
    const response = await this.client.get<StagingListItem[]>('/ingest/staging', {
      params: { review_status: reviewStatus, dataset, limit },
    })
    return response.data
  }

  /** Full detail (body + metadata) for one staged program. */
  async getStaging(id: string): Promise<StagingDetail> {
    const response = await this.client.get<StagingDetail>(`/ingest/staging/${id}`)
    return response.data
  }

  /** Kick off review-time code + tag generation for a staged program. */
  async generateStaging(id: string): Promise<StagingDetail> {
    const response = await this.client.post<StagingDetail>(`/ingest/staging/${id}/generate`)
    return response.data
  }

  /** Approve a staged program and write it into funding_programs. */
  async promoteStaging(request: PromoteRequest): Promise<PromoteResponse> {
    const response = await this.client.post<PromoteResponse>('/ingest/promote', request)
    return response.data
  }

  /** Bulk-promote all pending staged programs (accept-all). */
  async promoteAll(request: PromoteAllRequest): Promise<PromoteAllResponse> {
    const response = await this.client.post<PromoteAllResponse>('/ingest/promote-all', request)
    return response.data
  }

  /** Reject a staged program. */
  async rejectStaging(request: RejectRequest): Promise<unknown> {
    const response = await this.client.post('/ingest/reject', request)
    return response.data
  }

  /* ── Live funding programs (browse / edit / delete) ─────────── */

  /** List live funding programs (name search + paging) for the admin browse. */
  async listPrograms(
    params: { dataset?: string; q?: string; limit?: number; offset?: number; obsolete?: boolean; unreachable?: boolean; unverifiable?: boolean; needs_review?: boolean; needs_approval?: boolean; sort?: string } = {},
  ): Promise<ProgramListResponse> {
    const response = await this.client.get<ProgramListResponse>('/ingest/programs', {
      params,
    })
    return response.data
  }

  /** „Genehmigen" a frozen major source change → the description is updated from the current content. */
  async approveMajorChange(id: string): Promise<{ ok: boolean }> {
    const response = await this.client.post(`/ingest/programs/${id}/major-change/approve`, {})
    return response.data
  }

  /** „Verwerfen" a frozen major source change → accept the new content as baseline, description kept. */
  async dismissMajorChange(id: string): Promise<{ ok: boolean }> {
    const response = await this.client.post(`/ingest/programs/${id}/major-change/dismiss`, {})
    return response.data
  }

  /** Per-reference freshness detail (status/history/diff) for a live program. */
  async getProgramSources(id: string): Promise<SourceFreshness[]> {
    const response = await this.client.get<SourceFreshness[]>(`/ingest/programs/${id}/sources`)
    return response.data
  }

  /** Mark a diff hunk on a reference as a harmless recurring change. */
  async markSourceHarmless(id: string, url: string, hunk: string[]): Promise<unknown> {
    const response = await this.client.post(`/ingest/programs/${id}/sources/ignore`, { url, hunk })
    return response.data
  }

  /** Undo a harmless-mark (remove one ignore rule from a reference). */
  async unignoreSource(id: string, url: string, ruleId: string): Promise<unknown> {
    const response = await this.client.delete(
      `/ingest/programs/${id}/sources/ignore/${ruleId}`, { params: { url } },
    )
    return response.data
  }

  /** Accept a reference's current content as the new baseline (re-anchor; keeps rules). */
  async resolveSource(id: string, url: string): Promise<unknown> {
    const response = await this.client.post(`/ingest/programs/${id}/sources/resolve`, { url })
    return response.data
  }

  /** Apply a batch of per-hunk decisions (ignore = rule, adopt = accept into anchor) atomically.
   *  `baseSig` is the reviewed diff's signature (optimistic-concurrency guard; 409 on drift). */
  async applySourceDecisions(
    id: string, url: string, baseSig: string, decisions: SourceDecision[],
  ): Promise<unknown> {
    const response = await this.client.post(
      `/ingest/programs/${id}/sources/apply`, { url, base_sig: baseSig, decisions },
    )
    return response.data
  }

  /** Full funding program (incl. description + generated code) for the edit form. */
  async getProgram(id: string): Promise<ProgramFull> {
    const response = await this.client.get<ProgramFull>(`/ingest/programs/${id}`)
    return response.data
  }

  /** Patch a live funding program (only set fields are written). */
  async updateProgram(id: string, patch: ProgramUpdate): Promise<ProgramFull> {
    const response = await this.client.patch<ProgramFull>(`/ingest/programs/${id}`, patch)
    return response.data
  }

  /** Description revision history (newest first) — rescraper updates, curator edits, reverts, and
   *  the no-op audit rows (no_change_needed / needs_human). */
  async getRevisions(id: string): Promise<Revision[]> {
    const response = await this.client.get<Revision[]>(`/ingest/programs/${id}/revisions`)
    return response.data
  }

  /** Partially revert ONE part of a revision: `kind='description'` rolls the text back to before
   *  this revision; `kind='source'` undoes just this revision's change to `url` (drop an added ref,
   *  restore a removed one, or reverse a replace). Each is itself recorded and re-revertible. */
  async revertRevisionItem(
    id: string, revisionId: string, kind: 'description' | 'source', url?: string,
  ): Promise<{ ok: boolean; kind: string }> {
    const response = await this.client.post(
      `/ingest/programs/${id}/revisions/${revisionId}/revert-item`,
      { kind, url },
    )
    return response.data
  }

  /** Curator « Bestätigen »: mark one agent revision reviewed (drops it from the review queue). */
  async confirmRevision(id: string, revisionId: string): Promise<{ ok: boolean }> {
    const response = await this.client.post(`/ingest/programs/${id}/revisions/${revisionId}/confirm`, {})
    return response.data
  }

  /** Hard-delete a live funding program. */
  async deleteProgram(id: string): Promise<{ id: string; deleted: boolean }> {
    const response = await this.client.delete<{ id: string; deleted: boolean }>(
      `/ingest/programs/${id}`,
    )
    return response.data
  }

  /** Existing programs sharing a (normalized) URL — duplicate warning at review. */
  async findDuplicates(stagingId: string, excludeId?: string): Promise<DuplicateProgram[]> {
    const response = await this.client.get<DuplicateProgram[]>('/ingest/duplicates', {
      params: { staging_id: stagingId, ...(excludeId ? { exclude_id: excludeId } : {}) },
    })
    return response.data
  }

  /**
   * Health check endpoint
   */
  async healthCheck(): Promise<{ status: string }> {
    const response = await this.client.get<{ status: string }>('/health')
    return response.data
  }
}

// Export singleton instance
export const api = new ApiClient(API_BASE_URL)

// Also export the class for testing
export { ApiClient }

/* ── Advisor (SSE streaming) ────────────────────────────────────── */

/**
 * Stream SSE events from `url` with `body` POSTed as JSON.
 * Caller receives parsed `AdvisorStreamEvent` objects.
 *
 * Aborts cleanly when `signal` fires; resolves once the server closes the
 * stream or `done`/`error` arrives.
 */
async function streamAdvisor(
  url: string,
  body: object,
  onEvent: (ev: AdvisorStreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const resp = await fetch(`${API_BASE_URL}${url}`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
    },
    body: JSON.stringify(body),
    signal,
  })
  if (!resp.ok || !resp.body) {
    let detail = `HTTP ${resp.status}`
    try {
      const text = await resp.text()
      if (text) detail += `: ${text}`
    } catch { /* ignore */ }
    onEvent({ type: 'error', message: detail })
    return
  }

  const reader = resp.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''

  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })

      // SSE frames are separated by a blank line.
      let sepIdx: number
      while ((sepIdx = buffer.indexOf('\n\n')) !== -1) {
        const frame = buffer.slice(0, sepIdx)
        buffer = buffer.slice(sepIdx + 2)
        // Each frame may have multiple `data:` lines we concatenate.
        const dataLines = frame
          .split('\n')
          .filter((l) => l.startsWith('data:'))
          .map((l) => l.slice(5).trimStart())
        if (dataLines.length === 0) continue
        const payload = dataLines.join('\n')
        try {
          const ev = JSON.parse(payload) as AdvisorStreamEvent
          onEvent(ev)
        } catch (err) {
          console.warn('Advisor SSE: failed to parse frame', payload, err)
        }
      }
    }
  } catch (err) {
    if ((err as Error).name !== 'AbortError') {
      console.error('Advisor SSE: read error', err)
      onEvent({ type: 'error', message: String(err) })
    }
  } finally {
    try { reader.releaseLock() } catch { /* ignore */ }
  }
}

export function streamAdvisorSession(
  req: AdvisorStartRequest,
  onEvent: (ev: AdvisorStreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamAdvisor('/advisor/sessions', req, onEvent, signal)
}

export function streamAdvisorMessage(
  sessionId: string,
  message: string,
  onEvent: (ev: AdvisorStreamEvent) => void,
  signal?: AbortSignal,
  attachedProgramIds?: string[],
): Promise<void> {
  const body: { message: string; attached_program_ids?: string[] } = { message }
  if (attachedProgramIds && attachedProgramIds.length > 0) {
    body.attached_program_ids = attachedProgramIds
  }
  return streamAdvisor(
    `/advisor/sessions/${encodeURIComponent(sessionId)}/messages`,
    body,
    onEvent,
    signal,
  )
}

export function streamAdvisorRegenerate(
  sessionId: string,
  onEvent: (ev: AdvisorStreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamAdvisor(
    `/advisor/sessions/${encodeURIComponent(sessionId)}/regenerate`,
    {},
    onEvent,
    signal,
  )
}
