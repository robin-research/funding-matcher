/**
 * React Query hooks for API operations
 */

import { useMutation, useQuery, useQueryClient, UseQueryOptions } from '@tanstack/react-query'
import { api } from '../services/api'
import type {
  AttachmentItem,
  ProgramDetail,
  EnqueueJobRequest,
  JobItem,
  PromoteRequest,
  PromoteAllRequest,
  RejectRequest,
  ReviewStatus,
  StagingDetail,
  StagingListItem,
  ProgramFull,
  ProgramUpdate,
  SourceDecision,
} from '../types/api'

/**
 * Hook for parsing an uploaded .txt file
 */
export function useParseFile() {
  return useMutation({
    mutationFn: (file: File) => api.parseFile(file),
    onError: (error) => {
      console.error('Parse file error:', error)
    },
  })
}

/**
 * Hook for extracting project from text + optional attachments.
 *
 * Attachments are sent as a separate structured field so the backend can
 * frame them consistently with the other endpoints (search, advisor). No
 * client-side concatenation.
 */
export function useExtractProject() {
  return useMutation({
    mutationFn: ({ text, attachments }: { text: string; attachments?: AttachmentItem[] }) =>
      api.extractProject(text, attachments),
    onError: (error) => {
      console.error('Extract project error:', error)
    },
  })
}

/**
 * Hook for fetching program detail
 */
export function useProgramDetail(
  programId: string | null,
  options?: Omit<UseQueryOptions<ProgramDetail>, 'queryKey' | 'queryFn'>
) {
  return useQuery({
    queryKey: ['program', programId],
    queryFn: () => api.getProgramDetail(programId!),
    enabled: !!programId,
    staleTime: 10 * 60 * 1000, // 10 minutes
    ...options,
  })
}

/**
 * Hook for batch fetching program details
 */
export function useBatchPrograms(ids: string[]) {
  return useQuery({
    queryKey: ['programs', 'batch', ids.sort().join(',')],
    queryFn: () => api.batchGetPrograms(ids),
    enabled: ids.length > 0,
    staleTime: 10 * 60 * 1000, // 10 minutes
  })
}

/**
 * Hook for getting project schema
 */
export function useProjectSchema() {
  return useQuery({
    queryKey: ['project', 'schema'],
    queryFn: () => api.getProjectSchema(),
    staleTime: Infinity, // Schema doesn't change
  })
}

/**
 * Hook for getting field descriptions (user-friendly messages)
 */
export function useFieldDescriptions() {
  return useQuery({
    queryKey: ['project', 'field-descriptions'],
    queryFn: () => api.getFieldDescriptions(),
    staleTime: Infinity, // Field descriptions don't change
  })
}

/* ── Ingestion (scraper) admin ──────────────────────────────────── */

/** Staged programs awaiting review, filtered by status (+ optional dataset).
 * Self-refreshing: refetches on window focus, and polls every 3s while any row is
 * still generating code/tags (so freshly-ready programs appear on their own). */
export function useStagingList(reviewStatus: ReviewStatus | '' = 'pending', dataset?: string) {
  return useQuery({
    queryKey: ['staging', reviewStatus, dataset ?? null],
    queryFn: () => api.listStaging(reviewStatus, dataset),
    staleTime: 0,
    refetchOnWindowFocus: true,
    refetchInterval: (query) => {
      const data = query.state.data as StagingListItem[] | undefined
      const generating = (data ?? []).some((r) => r.code_status === 'running' || r.tags_status === 'running')
      return generating ? 3000 : false
    },
  })
}

/** Full detail for one staged program (lazy — only when an id is set).
 * Polls every 2s while review-time generation (code/tags) is running. */
export function useStagingDetail(
  id: string | null,
  options?: Omit<UseQueryOptions<StagingDetail>, 'queryKey' | 'queryFn'>,
) {
  return useQuery({
    queryKey: ['staging', 'detail', id],
    queryFn: () => api.getStaging(id!),
    enabled: !!id,
    staleTime: 0,
    refetchInterval: (query) => {
      const d = query.state.data as StagingDetail | undefined
      const running = d?.code_status === 'running' || d?.tags_status === 'running'
      return running ? 2000 : false
    },
    ...options,
  })
}

/** Kick off review-time code + tag generation; refreshes that staging row. */
export function useGenerateStaging() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => api.generateStaging(id),
    onSuccess: (_data, id) => qc.invalidateQueries({ queryKey: ['staging', 'detail', id] }),
  })
}

/** Bulk-promote all pending staged programs; refreshes the staging list. */
export function usePromoteAll() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (req: PromoteAllRequest) => api.promoteAll(req),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['staging'] }),
  })
}

/** Existing programs sharing the staged program's URL (duplicate warning). */
export function useDuplicates(stagingId: string | null, excludeId?: string) {
  return useQuery({
    queryKey: ['duplicates', stagingId, excludeId ?? null],
    queryFn: () => api.findDuplicates(stagingId!, excludeId),
    enabled: !!stagingId,
    staleTime: 60_000,
  })
}

export function useEnqueueJob() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (req: EnqueueJobRequest) => api.enqueueScrapeJob(req),
    // Show the new job immediately in the Aufträge list.
    onSuccess: () => qc.invalidateQueries({ queryKey: ['jobs'] }),
  })
}

/** Recent scrape jobs. Polls every 3s while any job is queued/running, then stops. */
export function useJobsList() {
  return useQuery({
    queryKey: ['jobs'],
    queryFn: () => api.listJobs(undefined, 50),
    staleTime: 0,
    refetchInterval: (query) => {
      const data = query.state.data as JobItem[] | undefined
      const active = (data ?? []).some(
        (j) => j.status === 'queued' || j.status === 'claimed' || j.status === 'generating',
      )
      return active ? 3000 : false
    },
  })
}

/** Promote a staged program; refreshes the staging list afterwards. */
export function usePromoteStaging() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (req: PromoteRequest) => api.promoteStaging(req),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['staging'] }),
  })
}

/** Reject a staged program; refreshes the staging list afterwards. */
export function useRejectStaging() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (req: RejectRequest) => api.rejectStaging(req),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['staging'] }),
  })
}

/* ── Live funding programs (browse / edit / delete) ─────────────── */

/** Browse live funding programs (name search + paging), scoped to a dataset. */
export function useProgramsList(params: {
  dataset?: string
  q?: string
  limit?: number
  offset?: number
  obsolete?: boolean
  unreachable?: boolean
  unverifiable?: boolean
  needs_review?: boolean
  needs_approval?: boolean
  /** true = only hidden (excluded from search), false = only visible, omit = both. */
  hidden?: boolean
  sort?: string
}) {
  return useQuery({
    queryKey: ['programs', 'list', params],
    queryFn: () => api.listPrograms(params),
    staleTime: 0,
  })
}

/** Approve / dismiss a frozen MAJOR source change (the „Handlungsbedarf" gate). Both refresh the
 *  program's freshness, its detail, and the browse list (the gate flag drives the queue + badge). */
export function useResolveMajorChange(id: string) {
  const qc = useQueryClient()
  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ['programs', 'list'] })
    qc.invalidateQueries({ queryKey: ['programs', 'full', id] })
    invalidateFreshness(qc, id)
  }
  const approve = useMutation({ mutationFn: () => api.approveMajorChange(id), onSuccess: invalidate })
  const dismiss = useMutation({ mutationFn: () => api.dismissMajorChange(id), onSuccess: invalidate })
  return { approve, dismiss }
}

/** Per-reference freshness detail for a live program (lazy — only when an id is set). */
export function useProgramSources(id: string | null) {
  return useQuery({
    queryKey: ['programs', 'sources', id],
    queryFn: () => api.getProgramSources(id!),
    enabled: !!id,
    staleTime: 0,
  })
}

/** Mark harmless / undo / resolve — all refetch the program's source freshness AND the
 *  program list, since each now recomputes the program-level badge (Veraltet filter). */
function invalidateFreshness(qc: ReturnType<typeof useQueryClient>, id: string) {
  qc.invalidateQueries({ queryKey: ['programs', 'sources', id] })
  qc.invalidateQueries({ queryKey: ['programs', 'list'] })
}

export function useMarkHarmless(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ url, hunk }: { url: string; hunk: string[] }) => api.markSourceHarmless(id, url, hunk),
    onSuccess: () => invalidateFreshness(qc, id),
  })
}

export function useUnignoreSource(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ url, ruleId }: { url: string; ruleId: string }) => api.unignoreSource(id, url, ruleId),
    onSuccess: () => invalidateFreshness(qc, id),
  })
}

/** Accept a reference's current content as the new baseline (re-anchor). */
export function useResolveSource(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ url }: { url: string }) => api.resolveSource(id, url),
    onSuccess: () => invalidateFreshness(qc, id),
  })
}

/** Apply per-hunk decisions (ignore = rule, adopt = accept into anchor). Refetch on settle so a
 *  409 (the diff drifted) also refreshes the shown diff, not just the success path. */
export function useApplySourceDecisions(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ url, baseSig, decisions }: { url: string; baseSig: string; decisions: SourceDecision[] }) =>
      api.applySourceDecisions(id, url, baseSig, decisions),
    onSettled: () => invalidateFreshness(qc, id),
  })
}

/** Full detail for one live program (lazy — only when an id is set). */
export function useProgramFull(
  id: string | null,
  options?: Omit<UseQueryOptions<ProgramFull>, 'queryKey' | 'queryFn'>,
) {
  return useQuery({
    queryKey: ['programs', 'full', id],
    queryFn: () => api.getProgram(id!),
    enabled: !!id,
    staleTime: 0,
    ...options,
  })
}

/** Edit a live program; refreshes the browse list + that program's detail. */
export function useUpdateProgram() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, patch }: { id: string; patch: ProgramUpdate }) =>
      api.updateProgram(id, patch),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ['programs', 'list'] })
      qc.invalidateQueries({ queryKey: ['programs', 'full', vars.id] })
    },
  })
}

/** Description revision history for a program (lazy — only when an id is set). */
export function useRevisions(id: string | null) {
  return useQuery({
    queryKey: ['programs', 'revisions', id],
    queryFn: () => api.getRevisions(id!),
    enabled: !!id,
    staleTime: 0,
  })
}

/** Partially revert one part of a revision (a single reference change, or the description).
 *  Refreshes the revision history, the program's freshness, its detail, and the browse list. */
export function useRevertRevisionItem(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ revisionId, kind, url }: { revisionId: string; kind: 'description' | 'source'; url?: string }) =>
      api.revertRevisionItem(id, revisionId, kind, url),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['programs', 'revisions', id] })
      qc.invalidateQueries({ queryKey: ['programs', 'full', id] })
      invalidateFreshness(qc, id)
    },
  })
}

/** Mark an agent revision reviewed (« Bestätigen »); refreshes the revision history + browse list
 *  (the program may drop out of the „ungeprüfte Agenten-Änderungen" filter). */
export function useConfirmRevision(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (revisionId: string) => api.confirmRevision(id, revisionId),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['programs', 'revisions', id] })
      qc.invalidateQueries({ queryKey: ['programs', 'list'] })
    },
  })
}

/** Hard-delete a live program; refreshes the browse list. */
export function useDeleteProgram() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => api.deleteProgram(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['programs', 'list'] }),
  })
}

/**
 * Hook for health check
 */
export function useHealthCheck() {
  return useQuery({
    queryKey: ['health'],
    queryFn: () => api.healthCheck(),
    refetchInterval: 60000, // Check every minute
  })
}
