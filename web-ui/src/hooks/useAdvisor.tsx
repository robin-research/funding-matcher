import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
} from 'react'
import type { ReactNode } from 'react'
import {
  streamAdvisorMessage,
  streamAdvisorRegenerate,
  streamAdvisorSession,
} from '../services/api'
import type {
  AdvisorScenario,
  AdvisorStreamEvent,
  AttachmentItem,
  ProgramSearchResult,
} from '../types/api'

export interface AdvisorChatMessage {
  role: 'user' | 'assistant'
  content: string
  /** Programs the user @-mentioned in this turn. Rendered as pills above
   *  the user's text inside the bubble. Absent/empty for assistant messages
   *  and for user turns with no mentions. */
  attachedPrograms?: ProgramSearchResult[]
}

export type AdvisorFeedback = 'up' | 'down' | null

interface AdvisorState {
  isOpen: boolean
  isStreaming: boolean
  sessionId: string | null
  messages: AdvisorChatMessage[]
  /** Per-assistant-message feedback. Keyed by message index. UI-only (not stored). */
  feedbackByIndex: Record<number, AdvisorFeedback>
  /** When the panel is opened in "lazy" mode (e.g. FAB → empty project_chat),
   *  no backend session exists yet. These pending fields carry the context
   *  forward until the user's first message creates the session. */
  pendingScenario: AdvisorScenario | null
  pendingProjectText: string | null
  /** Current search results, in rank order — unfiltered. Published by
   *  SearchResults whenever the user runs a new search (or navigates back
   *  to step 3). Used by the @ dropdown for the empty-query fallback and
   *  by the starter-chip fallback when filters return nothing. */
  currentAllPrograms: ProgramSearchResult[]
  /** Currently *visible* search results (post-filter), in rank order. Used
   *  as the primary source for the empty-@ dropdown and the top-program
   *  starter chip. Same lifecycle as currentAllPrograms. */
  currentVisiblePrograms: ProgramSearchResult[]
  /** Current step-1 uploaded documents. Published by AdvisorPanel from the
   *  prop it receives from App. New sessions (clarify/openProjectChat/FAB
   *  first turn) capture this slice and send it to the backend; existing
   *  sessions keep whatever attachments they started with. */
  currentAttachments: AttachmentItem[]
  error: string | null
}

interface AdvisorActions {
  clarify: (args: {
    projectText: string
    programId: string
    programName: string
  }) => Promise<void>
  openProjectChat: (args: { projectText: string }) => void
  sendMessage: (
    text: string,
    attachedPrograms?: ProgramSearchResult[],
  ) => Promise<void>
  regenerate: () => Promise<void>
  setFeedback: (index: number, value: 'up' | 'down') => void
  /** Publish the current search-results context (called by SearchResults).
   *  Both lists are in rank order. Pass `[], []` on unmount. */
  setCurrentPrograms: (
    all: ProgramSearchResult[],
    visible: ProgramSearchResult[],
  ) => void
  /** Publish the current step-1 attachments. Called by AdvisorPanel from
   *  the prop it receives from App. New sessions will capture this slice
   *  into their initial request. */
  setCurrentAttachments: (attachments: AttachmentItem[]) => void
  close: () => void
  reopen: () => void
  reset: () => void
}

const initialState: AdvisorState = {
  isOpen: false,
  isStreaming: false,
  sessionId: null,
  messages: [],
  feedbackByIndex: {},
  pendingScenario: null,
  pendingProjectText: null,
  currentAllPrograms: [],
  currentVisiblePrograms: [],
  currentAttachments: [],
  error: null,
}

const AdvisorContext = createContext<(AdvisorState & AdvisorActions) | null>(null)

/** Compare two program lists by id sequence. Used to short-circuit state
 *  updates from SearchResults when its visibleItems recomputes but the
 *  effective set didn't change (the memoization in SearchResults compares
 *  by reference, not by content, so a re-render can produce a "new" array
 *  with the same items). */
function sameIdList(a: ProgramSearchResult[], b: ProgramSearchResult[]): boolean {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i++) if (a[i].id !== b[i].id) return false
  return true
}

/** Structural equality on attachment lists by filename — used to suppress
 *  state churn when AdvisorPanel re-renders with the same prop array but a
 *  fresh reference (e.g. parent rebuilt the array unconditionally). */
function sameAttachmentList(a: AttachmentItem[], b: AttachmentItem[]): boolean {
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i++) if (a[i].filename !== b[i].filename) return false
  return true
}

export function AdvisorProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AdvisorState>(initialState)
  const abortRef = useRef<AbortController | null>(null)

  const handleEvent = useCallback((ev: AdvisorStreamEvent) => {
    setState((prev) => {
      switch (ev.type) {
        case 'session':
          return { ...prev, sessionId: ev.session_id }
        case 'chunk': {
          const msgs = [...prev.messages]
          const last = msgs[msgs.length - 1]
          if (last && last.role === 'assistant') {
            msgs[msgs.length - 1] = { ...last, content: last.content + ev.text }
          } else {
            msgs.push({ role: 'assistant', content: ev.text })
          }
          return { ...prev, messages: msgs }
        }
        case 'done':
          return { ...prev, isStreaming: false }
        case 'error':
          return { ...prev, isStreaming: false, error: ev.message }
      }
    })
  }, [])

  const abortInFlight = useCallback(() => {
    if (abortRef.current) {
      abortRef.current.abort()
      abortRef.current = null
    }
  }, [])

  /** Open the panel in lazy project_chat mode. No backend call yet —
   *  the session is created when the user sends their first message
   *  (either by tapping a starter chip or typing). */
  const openProjectChat = useCallback<AdvisorActions['openProjectChat']>(
    ({ projectText }) => {
      if (!projectText.trim()) return
      abortInFlight()
      // Preserve the search-results context AND step-1 attachments — both
      // are owned outside the chat session lifecycle. Spreading
      // `...initialState` would clobber them and leave the @-dropdown
      // empty / strip attachments from a freshly-opened chat.
      setState((p) => ({
        ...initialState,
        currentAllPrograms: p.currentAllPrograms,
        currentVisiblePrograms: p.currentVisiblePrograms,
        currentAttachments: p.currentAttachments,
        isOpen: true,
        pendingScenario: 'project_chat',
        pendingProjectText: projectText,
      }))
    },
    [abortInFlight],
  )

  const sendMessage = useCallback<AdvisorActions['sendMessage']>(
    async (text, attachedPrograms) => {
      const trimmed = text.trim()
      // Allow empty text iff the user attached programs — "@X tell me about
      // this" is a valid intent on its own, but a fully empty submit is not.
      const attached = attachedPrograms ?? []
      if (!trimmed && attached.length === 0) return

      // Snapshot the relevant state once — handlers below close over these.
      const sid = state.sessionId
      const pendingScenario = state.pendingScenario
      const pendingProjectText = state.pendingProjectText

      if (!sid && !pendingScenario) {
        setState((p) => ({ ...p, error: 'No active advisor session' }))
        return
      }

      abortInFlight()
      const controller = new AbortController()
      abortRef.current = controller

      const attachedIds = attached.map((p) => p.id)
      const userMsg: AdvisorChatMessage = {
        role: 'user',
        content: trimmed,
        ...(attached.length > 0 ? { attachedPrograms: attached } : {}),
      }

      if (sid) {
        // Continuation turn — append user message + assistant placeholder.
        setState((prev) => ({
          ...prev,
          isStreaming: true,
          error: null,
          messages: [
            ...prev.messages,
            userMsg,
            { role: 'assistant', content: '' },
          ],
        }))

        try {
          await streamAdvisorMessage(
            sid,
            trimmed,
            handleEvent,
            controller.signal,
            attachedIds.length > 0 ? attachedIds : undefined,
          )
        } catch (err) {
          if ((err as Error).name !== 'AbortError') {
            setState((p) => ({ ...p, isStreaming: false, error: String(err) }))
          }
        } finally {
          if (abortRef.current === controller) abortRef.current = null
        }
        return
      }

      // First turn for a lazy-opened panel — create the session now,
      // using `initial_message` so the displayed bubble == the user's text.
      setState((prev) => ({
        ...prev,
        isStreaming: true,
        error: null,
        pendingScenario: null,
        pendingProjectText: null,
        messages: [
          ...prev.messages,
          userMsg,
          { role: 'assistant', content: '' },
        ],
      }))

      try {
        await streamAdvisorSession(
          {
            scenario: pendingScenario!,
            project_text: pendingProjectText ?? undefined,
            initial_message: trimmed,
            attached_program_ids: attachedIds.length > 0 ? attachedIds : undefined,
            attachments:
              state.currentAttachments.length > 0
                ? state.currentAttachments
                : undefined,
          },
          handleEvent,
          controller.signal,
        )
      } catch (err) {
        if ((err as Error).name !== 'AbortError') {
          setState((p) => ({ ...p, isStreaming: false, error: String(err) }))
        }
      } finally {
        if (abortRef.current === controller) abortRef.current = null
      }
    },
    [
      abortInFlight,
      handleEvent,
      state.sessionId,
      state.pendingScenario,
      state.pendingProjectText,
      state.currentAttachments,
    ],
  )

  const clarify = useCallback<AdvisorActions['clarify']>(
    async ({ projectText, programId, programName }) => {
      // Use the unified @-attachment path so Klären and manual @-mentions
      // share the same display + LLM-input mechanism: the user bubble
      // renders `@ProgramName` as an inline pill, the server appends the
      // program's full description as a context block. The text the LLM
      // sees and the text the user sees are now identical.
      const displayedMessage = `Passt mein Projekt zum @${programName}?`
      const attachedProgram: ProgramSearchResult = {
        id: programId,
        name: programName,
      }

      // If a conversation is already in flight (running session OR pending
      // FAB-opened chat awaiting its first turn), append/commit the Klären
      // question to it — don't wipe context. sendMessage handles both
      // routing cases. The user explicitly resets via the SquarePen
      // "Neuer Chat" button instead.
      const hasActiveContext =
        state.sessionId !== null || state.pendingScenario !== null
      if (hasActiveContext) {
        setState((prev) => ({ ...prev, isOpen: true, error: null }))
        await sendMessage(displayedMessage, [attachedProgram])
        return
      }

      // No session yet — start a fresh clarify_fit session so the
      // fit-specialized system prompt is loaded.
      abortInFlight()
      const controller = new AbortController()
      abortRef.current = controller

      // Preserve search-results context + attachments (same reasoning as
      // openProjectChat).
      setState((p) => ({
        ...initialState,
        currentAllPrograms: p.currentAllPrograms,
        currentVisiblePrograms: p.currentVisiblePrograms,
        currentAttachments: p.currentAttachments,
        isOpen: true,
        isStreaming: true,
        messages: [
          {
            role: 'user',
            content: displayedMessage,
            attachedPrograms: [attachedProgram],
          },
          { role: 'assistant', content: '' },
        ],
      }))

      try {
        await streamAdvisorSession(
          {
            scenario: 'clarify_fit',
            project_text: projectText,
            initial_message: displayedMessage,
            attached_program_ids: [programId],
            attachments:
              state.currentAttachments.length > 0
                ? state.currentAttachments
                : undefined,
          },
          handleEvent,
          controller.signal,
        )
      } catch (err) {
        if ((err as Error).name !== 'AbortError') {
          setState((p) => ({ ...p, isStreaming: false, error: String(err) }))
        }
      } finally {
        if (abortRef.current === controller) abortRef.current = null
      }
    },
    [
      abortInFlight,
      handleEvent,
      sendMessage,
      state.sessionId,
      state.pendingScenario,
      state.currentAttachments,
    ],
  )

  const regenerate = useCallback(async () => {
    const sid = state.sessionId
    if (!sid) return

    abortInFlight()
    const controller = new AbortController()
    abortRef.current = controller

    setState((prev) => {
      const msgs = [...prev.messages]
      const lastIdx = msgs.length - 1
      if (lastIdx < 0 || msgs[lastIdx].role !== 'assistant') return prev
      msgs[lastIdx] = { ...msgs[lastIdx], content: '' }
      const fb = { ...prev.feedbackByIndex }
      delete fb[lastIdx]
      return {
        ...prev,
        messages: msgs,
        feedbackByIndex: fb,
        isStreaming: true,
        error: null,
      }
    })

    try {
      await streamAdvisorRegenerate(sid, handleEvent, controller.signal)
    } catch (err) {
      if ((err as Error).name !== 'AbortError') {
        setState((p) => ({ ...p, isStreaming: false, error: String(err) }))
      }
    } finally {
      if (abortRef.current === controller) abortRef.current = null
    }
  }, [abortInFlight, handleEvent, state.sessionId])

  const setFeedback = useCallback<AdvisorActions['setFeedback']>(
    (index, value) => {
      setState((prev) => {
        const current = prev.feedbackByIndex[index] ?? null
        const next = current === value ? null : value
        return {
          ...prev,
          feedbackByIndex: { ...prev.feedbackByIndex, [index]: next },
        }
      })
    },
    [],
  )

  // Search-results context owned by SearchResults — pushed up via this
  // setter on mount/visible-items-change, cleared on unmount. Skips the
  // state update when nothing changed (cheap ref-equality check on top
  // ids), since SearchResults' useEffect will fire on every visibleItems
  // recompute even when the set didn't really change.
  const setCurrentPrograms = useCallback<AdvisorActions['setCurrentPrograms']>(
    (all, visible) => {
      setState((prev) => {
        const sameAll = sameIdList(prev.currentAllPrograms, all)
        const sameVisible = sameIdList(prev.currentVisiblePrograms, visible)
        if (sameAll && sameVisible) return prev
        return {
          ...prev,
          currentAllPrograms: sameAll ? prev.currentAllPrograms : all,
          currentVisiblePrograms: sameVisible ? prev.currentVisiblePrograms : visible,
        }
      })
    },
    [],
  )

  // Attachments context owned by App (lifted from ProjectInput). Pushed by
  // AdvisorPanel from its prop. Short-circuits on structural equality so an
  // unrelated re-render doesn't churn state.
  const setCurrentAttachments = useCallback<
    AdvisorActions['setCurrentAttachments']
  >((attachments) => {
    setState((prev) => {
      if (sameAttachmentList(prev.currentAttachments, attachments)) return prev
      return { ...prev, currentAttachments: attachments }
    })
  }, [])

  const close = useCallback(() => {
    abortInFlight()
    setState((p) => ({ ...p, isOpen: false, isStreaming: false }))
  }, [abortInFlight])

  const reopen = useCallback(() => {
    setState((p) =>
      p.sessionId || p.pendingScenario ? { ...p, isOpen: true } : p,
    )
  }, [])

  // Reset preserves the search-results context AND step-1 attachments
  // (both are owned outside the chat session lifecycle). Only the
  // chat-session-scoped state is wiped.
  const reset = useCallback(() => {
    abortInFlight()
    setState((p) => ({
      ...initialState,
      currentAllPrograms: p.currentAllPrograms,
      currentVisiblePrograms: p.currentVisiblePrograms,
      currentAttachments: p.currentAttachments,
    }))
  }, [abortInFlight])

  const value = useMemo(
    () => ({
      ...state,
      clarify,
      openProjectChat,
      sendMessage,
      regenerate,
      setFeedback,
      setCurrentPrograms,
      setCurrentAttachments,
      close,
      reopen,
      reset,
    }),
    [
      state,
      clarify,
      openProjectChat,
      sendMessage,
      regenerate,
      setFeedback,
      setCurrentPrograms,
      setCurrentAttachments,
      close,
      reopen,
      reset,
    ],
  )

  return <AdvisorContext.Provider value={value}>{children}</AdvisorContext.Provider>
}

export function useAdvisor() {
  const ctx = useContext(AdvisorContext)
  if (!ctx) throw new Error('useAdvisor must be used within AdvisorProvider')
  return ctx
}
