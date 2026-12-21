import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {
  X,
  ArrowUp,
  Loader2,
  Sparkles,
  AlertTriangle,
  ThumbsUp,
  ThumbsDown,
  Copy,
  Check,
  RotateCcw,
  SquarePen,
  Paperclip,
} from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import {
  useAdvisor,
  type AdvisorChatMessage,
  type AdvisorFeedback,
} from '../hooks/useAdvisor'
import type {
  AdvisorScenario,
  AttachmentItem,
  ProgramSearchResult,
} from '../types/api'
import { api } from '../services/api'

/* ── Suggestion-chip parsing ─────────────────────────────────────────
 * The advisor's system prompt instructs the model to end EVERY response
 * with a `<!-- SUGGESTIONS -->` marker followed by a markdown bullet list
 * of 3 short follow-up questions. We split the streamed content at the
 * marker: the prefix is the visible message body, the suffix is parsed as
 * a bullet list → rendered as clickable chip buttons under the bubble.
 *
 * The marker (HTML comment) is invisible in rendered markdown and unlikely
 * to appear in legitimate output, so collisions are not a concern. If the
 * model misbehaves (no marker, malformed list), we degrade gracefully —
 * we just show no chips that turn.
 */
const SUGGESTIONS_MARKER = '<!-- SUGGESTIONS -->'

function splitMessage(content: string): { visible: string; chips: string[] } {
  const idx = content.indexOf(SUGGESTIONS_MARKER)
  if (idx === -1) return { visible: content, chips: [] }
  const visible = content.slice(0, idx).trimEnd()
  const tail = content.slice(idx + SUGGESTIONS_MARKER.length)
  const chips: string[] = []
  for (const line of tail.split('\n')) {
    const m = line.trim().match(/^[-*+]\s+(.+)$/)
    if (m) {
      const text = m[1].trim()
      // Skip the literal placeholder text from the prompt template, e.g.
      // "(kurze Folgefrage 1, höchstens 10 Wörter)".
      if (!text.startsWith('(')) chips.push(text)
    }
  }
  return { visible, chips: chips.slice(0, 3) }
}

/* Predefined starter chips for the empty pending state (FAB-opened
 * project_chat). LLM-generated chips take over from turn 2 onward.
 *
 * A chip can optionally carry `attachPrograms` — pre-resolved programs
 * that get attached when the chip is tapped. The chip's text should
 * contain the literal `@Name` for each, which we visually render as pills
 * inside the button. The dynamic top-program chip is appended at runtime
 * based on the current search results (see `buildStarterChips`).
 */
interface StarterChip {
  text: string
  attachPrograms?: ProgramSearchResult[]
}
const BASE_STARTER_CHIPS_BY_SCENARIO: Record<AdvisorScenario, StarterChip[]> = {
  project_chat: [
    { text: 'Ist meine Projektidee gut?' },
    { text: 'Welche Förderprogramme könnten passen?' },
  ],
  clarify_fit: [],
}

/** Compose the live starter-chip list for an empty FAB-opened chat. The
 *  dynamic last chip prefers a *comparison* between the user's #1 and #2
 *  *visible* (post-filter) results — that doubles as a multi-attach demo,
 *  teaching the user that they can @-mention more than one program. If
 *  filters wiped everything, falls back to the unfiltered ranking; if
 *  only one program is available, the chip collapses to the single
 *  "wie passt @X?" form; if zero, it's omitted entirely. */
function buildStarterChips(
  scenario: AdvisorScenario,
  visiblePrograms: ProgramSearchResult[],
  allPrograms: ProgramSearchResult[],
): StarterChip[] {
  const base = BASE_STARTER_CHIPS_BY_SCENARIO[scenario] ?? []
  if (scenario !== 'project_chat') return base
  // Build the pool with the same visible-first-then-all + dedup rule as
  // the dropdown, then take the top two.
  const seen = new Set<string>()
  const pool: ProgramSearchResult[] = []
  for (const p of [...visiblePrograms, ...allPrograms]) {
    if (seen.has(p.id)) continue
    seen.add(p.id)
    pool.push(p)
    if (pool.length >= 2) break
  }
  if (pool.length === 0) return base
  if (pool.length === 1) {
    return [
      ...base,
      {
        text: `Wie passt mein Projekt zu @${pool[0].name}?`,
        attachPrograms: [pool[0]],
      },
    ]
  }
  return [
    ...base,
    {
      text: `Was passt besser zu meinem Projekt: @${pool[0].name} oder @${pool[1].name}?`,
      attachPrograms: [pool[0], pool[1]],
    },
  ]
}

/* ── @-mention detection ─────────────────────────────────────────────
 * Given the textarea's current `value` and `cursor` index, returns the
 * currently active @-mention if any. A mention is "active" when:
 *   - text contains `@` before the cursor
 *   - that `@` is at start-of-input or preceded by whitespace (so plain
 *     "email@host" does not trigger the dropdown)
 *   - no newline between the `@` and the cursor
 *   - AND the `@`-text doesn't yet correspond to an already-attached
 *     program. Without this last check, the dropdown would re-open
 *     immediately after a commit: the cursor lands just past
 *     `@SelectedName ` and `inside` is `SelectedName ` — which would
 *     otherwise be treated as an active query for "SelectedName ".
 *
 * On commit, the `@query` substring is REPLACED with `@SelectedName`, so
 * the mention stays inline in the textarea (visually highlighted via the
 * mirror overlay).
 */
interface MentionState {
  startIdx: number
  query: string
}

/** Structural equality on mention state. Used to avoid setting a fresh
 *  `mention` object when the underlying data hasn't actually changed —
 *  otherwise every keystroke (even arrow keys that we preventDefault'd)
 *  churns the reference, re-runs the dropdown effect, and resets
 *  `mentionHighlight` to 0, breaking arrow-key navigation. */
function mentionsEqual(
  a: MentionState | null,
  b: MentionState | null,
): boolean {
  if (a === b) return true
  if (!a || !b) return false
  return a.startIdx === b.startIdx && a.query === b.query
}
function detectMention(
  value: string,
  cursor: number,
  attached: ProgramSearchResult[],
): MentionState | null {
  const before = value.slice(0, cursor)
  const atIdx = before.lastIndexOf('@')
  if (atIdx === -1) return null
  if (atIdx > 0 && !/\s/.test(before[atIdx - 1])) return null
  const inside = before.slice(atIdx + 1)
  if (inside.includes('\n')) return null
  // Settled-mention check: if the @-token already points at an attached
  // program (exact match, or attached name + a trailing whitespace), we're
  // not composing a query — we've already committed. Sort longest-first
  // so a longer name wins over a shorter prefix.
  const sorted = [...attached].sort((a, b) => b.name.length - a.name.length)
  for (const p of sorted) {
    if (inside === p.name) return null
    if (inside.startsWith(p.name) && /^\s/.test(inside.slice(p.name.length))) {
      return null
    }
  }
  return { startIdx: atIdx, query: inside }
}

/* ── Inline-mention tokenizer ────────────────────────────────────────
 * Splits a string into a sequence of plain-text and mention tokens based
 * on which attached programs literally appear as `@Name` substrings. Used
 * both by the textarea's mirror overlay (to render highlight pills behind
 * the transparent textarea text) AND by user message bubbles (so sent
 * messages render the same inline pills as the input did).
 *
 * Names are matched longest-first so "@Foo Bar Baz" wins over "@Foo" when
 * both are attached. (Practically a non-issue today since program names in
 * the corpus are distinct enough, but cheap insurance.)
 */
type InlineToken =
  | { text: string; program?: undefined }
  | { text: string; program: ProgramSearchResult }

function tokenizeMentions(
  text: string,
  attached: ProgramSearchResult[],
): InlineToken[] {
  if (!attached.length || !text) return [{ text }]
  const sorted = [...attached].sort((a, b) => b.name.length - a.name.length)
  let tokens: InlineToken[] = [{ text }]
  for (const p of sorted) {
    const needle = '@' + p.name
    const next: InlineToken[] = []
    for (const tok of tokens) {
      if (tok.program) {
        next.push(tok)
        continue
      }
      let i = 0
      const src = tok.text
      while (true) {
        const found = src.indexOf(needle, i)
        if (found === -1) {
          if (i < src.length) next.push({ text: src.slice(i) })
          break
        }
        if (found > i) next.push({ text: src.slice(i, found) })
        next.push({ text: needle, program: p })
        i = found + needle.length
      }
    }
    tokens = next
  }
  return tokens
}

/** Returns the subset of `attached` whose `@Name` literally appears in
 *  `text`. Used to auto-detach a program when the user erases its inline
 *  `@Name` substring from the textarea. */
function syncAttachedToText(
  text: string,
  attached: ProgramSearchResult[],
): ProgramSearchResult[] {
  if (!attached.length) return attached
  return attached.filter((p) => text.includes('@' + p.name))
}

/** Renders an inline mention pill (used in both the textarea mirror and
 *  user message bubbles).
 *
 *  Critical constraint for the `input` surface: it sits behind a transparent
 *  textarea whose caret is what the user sees. ANY horizontal padding/border
 *  here shifts subsequent characters relative to the textarea's own text
 *  metrics, which makes the visible caret drift further out of place with
 *  every mention. So we keep zero geometry — visible "pill" comes from
 *  background + an outer box-shadow ring, which adds NO layout space.
 *  The bubble surface has no caret to align against, so it can use real
 *  padding for a more prominent pill. */
function MentionPill({
  children,
  onSurface,
}: {
  children: React.ReactNode
  onSurface: 'input' | 'bubble'
}) {
  const className =
    onSurface === 'input'
      ? 'rounded-sm bg-blue-100 text-blue-700 shadow-[0_0_0_2px_rgb(219_234_254)]'
      : 'rounded-md bg-blue-400/30 text-white px-0.5 border border-blue-300/40'
  return <span className={className}>{children}</span>
}

/**
 * Right-side slide-in advisor panel.
 *
 * - Opens when `useAdvisor().isOpen` becomes true (Clarify button triggers
 *   `clarify()` which also flips `isOpen`).
 * - Streams assistant tokens into the last assistant bubble.
 * - Lets the user send follow-up messages on the same session.
 */
export default function AdvisorPanel({
  projectText,
  attachments,
  dataset,
}: {
  projectText: string
  attachments: AttachmentItem[]
  dataset: string
}) {
  const {
    isOpen,
    isStreaming,
    sessionId,
    messages,
    feedbackByIndex,
    pendingScenario,
    currentAllPrograms,
    currentVisiblePrograms,
    error,
    sendMessage,
    regenerate,
    setFeedback,
    setCurrentAttachments,
    close,
    openProjectChat,
  } = useAdvisor()

  // Push the App-owned attachments slice up to the advisor context so new
  // sessions (clarify / FAB first turn) capture the current set. Has zero
  // effect on already-running sessions — those are frozen at start.
  useEffect(() => {
    setCurrentAttachments(attachments)
  }, [attachments, setCurrentAttachments])

  // Track the attachments that were active when the current session started.
  // When `attachments` later differs, show an unobtrusive hint so the user
  // knows the advisor is reasoning over the old set; the only way to "see"
  // the new files is "Neuer Chat".
  const sessionStartAttachmentsRef = useRef<AttachmentItem[] | null>(null)
  useEffect(() => {
    if (sessionId !== null && sessionStartAttachmentsRef.current === null) {
      sessionStartAttachmentsRef.current = attachments
    } else if (sessionId === null) {
      sessionStartAttachmentsRef.current = null
    }
  }, [sessionId, attachments])
  const attachmentsChangedSinceStart = useMemo(() => {
    const snapshot = sessionStartAttachmentsRef.current
    if (snapshot === null) return false
    if (snapshot.length !== attachments.length) return true
    for (let i = 0; i < snapshot.length; i++) {
      if (snapshot[i].filename !== attachments[i].filename) return true
    }
    return false
    // Re-evaluate when `attachments` changes (the ref is stable across renders
    // until the start-session effect resets it).
  }, [attachments])

  const [input, setInput] = useState('')
  // Programs the user has @-mentioned in the *current draft* message. Sent
  // as `attached_program_ids` on submit, then cleared. Persisted on the
  // message in `useAdvisor` state so each user bubble renders its own pills.
  const [attached, setAttached] = useState<ProgramSearchResult[]>([])
  // The active @-mention being typed (null when no @-search is in progress).
  const [mention, setMention] = useState<MentionState | null>(null)
  // Debounced autocomplete results for the active mention.
  const [mentionResults, setMentionResults] = useState<ProgramSearchResult[]>([])
  const [mentionLoading, setMentionLoading] = useState(false)
  // Keyboard-highlighted item in the dropdown (reset to 0 on every new
  // result set, so the top hit is always pre-selected for Enter-to-commit).
  const [mentionHighlight, setMentionHighlight] = useState(0)
  const scrollRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)
  // Map from program id → 1-based position in the user's currently-visible
  // (filtered + ranked) list. SearchResults renders the same ranking as
  // `#1`, `#2`, … next to each card, so the dropdown can echo the exact
  // position the user sees on the page.
  const visiblePositionById = useMemo(() => {
    const m = new Map<string, number>()
    currentVisiblePrograms.forEach((p, i) => m.set(p.id, i + 1))
    return m
  }, [currentVisiblePrograms])
  // Whether the message list is "pinned" to the bottom. Goes false as soon
  // as the user scrolls up; goes true again when they scroll back near the
  // bottom. Auto-scroll only fires while pinned, so users can read past
  // turns without being yanked down by streaming tokens.
  const [stickToBottom, setStickToBottom] = useState(true)

  const handleScroll = () => {
    const el = scrollRef.current
    if (!el) return
    const distFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight
    setStickToBottom(distFromBottom < 80)
  }

  // Reset to "stuck" whenever a new session opens, so the first answer
  // streams in fully visible.
  useEffect(() => {
    if (isOpen) setStickToBottom(true)
  }, [isOpen, sessionId])

  // Auto-scroll only while pinned to bottom.
  useEffect(() => {
    if (!stickToBottom) return
    const el = scrollRef.current
    if (!el) return
    el.scrollTop = el.scrollHeight
  }, [messages, isStreaming, stickToBottom])

  // Focus input when panel opens / streaming completes
  useEffect(() => {
    if (isOpen && !isStreaming) {
      inputRef.current?.focus()
    }
  }, [isOpen, isStreaming])

  // Auto-grow textarea (1 row default → up to ~6 rows). Reset to "auto"
  // before measuring so it can shrink as well as grow.
  useLayoutEffect(() => {
    const el = inputRef.current
    if (!el) return
    el.style.height = 'auto'
    const maxPx = 6 * 24 // ~6 lines @ leading-6
    el.style.height = `${Math.min(el.scrollHeight, maxPx)}px`
  }, [input])

  // Reset attached programs and any open mention whenever the panel closes
  // or a new conversation starts (so a chip doesn't leak across sessions).
  useEffect(() => {
    if (!isOpen) {
      setAttached([])
      setMention(null)
      setMentionResults([])
    }
  }, [isOpen, sessionId, pendingScenario])

  // Autocomplete results for the active mention.
  //
  // Empty query: build a context-aware list from the user's CURRENT search
  // results — visible-first (post-filter), padded with non-visible top
  // matches, deduped, capped at 10. Only when no search has run at all do
  // we fall back to the corpus alphabetical API (rare, e.g. someone
  // somehow opens the chat off step 3 before search ran).
  //
  // Typed query: search the full corpus via the API. Visible-first ordering
  // is signalled via the "in deiner Liste" tag in render rather than by
  // re-sorting, so the user's typed intent isn't overridden.
  //
  // The 150ms debounce only applies to the API paths; the client-side
  // (empty + has-context) path is synchronous and instant.
  useEffect(() => {
    if (!mention) {
      setMentionResults([])
      setMentionLoading(false)
      return
    }
    const attachedIds = new Set(attached.map((p) => p.id))
    const query = mention.query

    if (!query) {
      // Client-side: visible first, then all, dedup, cap at 10.
      const seen = new Set<string>()
      const out: ProgramSearchResult[] = []
      for (const p of [...currentVisiblePrograms, ...currentAllPrograms]) {
        if (out.length >= 10) break
        if (seen.has(p.id) || attachedIds.has(p.id)) continue
        seen.add(p.id)
        out.push(p)
      }
      if (out.length > 0) {
        setMentionResults(out)
        setMentionHighlight(0)
        setMentionLoading(false)
        return
      }
      // No search context yet — fall back to corpus alphabetical.
      setMentionLoading(true)
      const fallbackHandle = window.setTimeout(async () => {
        try {
          const results = await api.searchPrograms('', dataset, 10)
          setMentionResults(results.filter((r) => !attachedIds.has(r.id)))
          setMentionHighlight(0)
        } catch (err) {
          console.warn('Advisor: program search failed', err)
          setMentionResults([])
        } finally {
          setMentionLoading(false)
        }
      }, 150)
      return () => window.clearTimeout(fallbackHandle)
    }

    // Typed query — debounced corpus search.
    setMentionLoading(true)
    const handle = window.setTimeout(async () => {
      try {
        const results = await api.searchPrograms(query, dataset, 10)
        setMentionResults(results.filter((r) => !attachedIds.has(r.id)))
        setMentionHighlight(0)
      } catch (err) {
        console.warn('Advisor: program search failed', err)
        setMentionResults([])
      } finally {
        setMentionLoading(false)
      }
    }, 150)
    return () => window.clearTimeout(handle)
    // `attached` is intentionally excluded — refetching on every chip
    // add/remove is wasted work; filter-on-render is sufficient and the
    // current behavior since this file was first written.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mention, dataset, currentAllPrograms, currentVisiblePrograms])

  // Re-detect mention from the textarea's current value + caret position.
  // Also auto-detach any attached program whose `@Name` token the user has
  // since edited away (e.g. selected the inline pill text and deleted it).
  // `detectMention` is called with the *post-sync* attached set so a token
  // that no longer literally appears in the text is correctly treated as a
  // composing query (not a settled mention).
  const handleInputChange = (e: React.ChangeEvent<HTMLTextAreaElement>) => {
    const value = e.target.value
    setInput(value)
    const cursor = e.target.selectionStart ?? value.length
    const syncedAttached = syncAttachedToText(value, attached)
    if (syncedAttached.length !== attached.length) setAttached(syncedAttached)
    const next = detectMention(value, cursor, syncedAttached)
    setMention((prev) => (mentionsEqual(prev, next) ? prev : next))
  }

  // Re-detect on click/keyup so moving the caret with arrows or mouse
  // also opens/closes the dropdown appropriately. `attached` is in deps
  // so a Tab/click that completes a selection (which updates `attached`)
  // produces a re-bound handler that sees the new settled mention.
  // Structural comparison via `mentionsEqual` is critical: keyup fires
  // after every key, including arrow keys we already handled in onKeyDown.
  // Without it, the mention object would churn its reference and re-run
  // the dropdown effect, which would reset `mentionHighlight` to 0.
  const handleCaretMove = useCallback(() => {
    const el = inputRef.current
    if (!el) return
    const cursor = el.selectionStart ?? el.value.length
    const next = detectMention(el.value, cursor, attached)
    setMention((prev) => (mentionsEqual(prev, next) ? prev : next))
  }, [attached])

  const closeMention = useCallback(() => {
    setMention(null)
    setMentionResults([])
  }, [])

  // Commit a dropdown selection: REPLACE `@query` with `@SelectedName` so
  // the mention stays visible inline (highlighted via the mirror overlay).
  // Add the program to the attached list and place the caret right after
  // the inserted name.
  const selectMention = useCallback(
    (program: ProgramSearchResult) => {
      if (!mention) return
      const el = inputRef.current
      const cursor = el?.selectionStart ?? input.length
      const replacement = '@' + program.name
      const before = input.slice(0, mention.startIdx)
      const after = input.slice(cursor)
      // Ensure a trailing space so the next keystroke isn't glued to the
      // mention (and so a subsequent `@` opens a fresh dropdown cleanly).
      const tail = after.startsWith(' ') || after === '' ? after : ' ' + after
      const next = before + replacement + (after === '' ? ' ' : tail)
      setInput(next)
      setAttached((prev) =>
        prev.some((p) => p.id === program.id) ? prev : [...prev, program],
      )
      closeMention()
      // Restore focus + place caret right after the inserted name (and the
      // trailing space we added, so typing continues naturally).
      const caretPos = before.length + replacement.length + 1
      window.setTimeout(() => {
        const t = inputRef.current
        if (!t) return
        t.focus()
        t.selectionStart = t.selectionEnd = caretPos
      }, 0)
    },
    [input, mention, closeMention],
  )

  const handleSubmit = async (e?: React.FormEvent) => {
    e?.preventDefault()
    if (isStreaming) return
    if (!input.trim() && attached.length === 0) return
    const text = input
    const attachedSnapshot = attached
    setInput('')
    setAttached([])
    closeMention()
    await sendMessage(text, attachedSnapshot)
  }

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    // When the mention dropdown is open, ↑↓/Enter/Tab/Esc operate on it
    // instead of the textarea / form.
    if (mention && mentionResults.length > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault()
        setMentionHighlight((h) => (h + 1) % mentionResults.length)
        return
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault()
        setMentionHighlight(
          (h) => (h - 1 + mentionResults.length) % mentionResults.length,
        )
        return
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault()
        const pick = mentionResults[mentionHighlight]
        if (pick) selectMention(pick)
        return
      }
    }
    if (mention && e.key === 'Escape') {
      e.preventDefault()
      closeMention()
      return
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSubmit()
    }
  }

  // Starter chips: shown only when the panel was opened "lazily" (FAB →
  // project_chat) and the user hasn't sent anything yet.
  const showStarterChips =
    pendingScenario !== null && messages.length === 0 && !isStreaming

  return (
    <>
      {/* Backdrop — soft dimming, click to minimize (state preserved) */}
      <div
        className={`fixed inset-0 z-30 bg-black/30 backdrop-blur-[1px] transition-opacity duration-300 ${
          isOpen ? 'opacity-100 pointer-events-auto' : 'opacity-0 pointer-events-none'
        }`}
        onClick={close}
        aria-hidden={!isOpen}
      />

      {/* Panel */}
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="KI-Berater"
        className={`fixed top-0 right-0 z-40 h-full w-full sm:w-[480px] lg:w-[560px] xl:w-[640px] bg-white shadow-2xl flex flex-col transform transition-transform duration-300 ease-out ${
          isOpen ? 'translate-x-0' : 'translate-x-full'
        }`}
      >
        {/* Header */}
        <header className="flex items-center gap-3 px-5 py-3.5 border-b border-gray-200 bg-gradient-to-r from-purple-50 via-white to-white">
          <div className="flex-shrink-0 w-9 h-9 rounded-full bg-gradient-to-br from-purple-500 to-purple-700 text-white flex items-center justify-center ring-1 ring-purple-200 shadow-sm">
            <Sparkles className="w-4 h-4" aria-hidden="true" />
          </div>
          <div className="flex-1 min-w-0">
            <h2 className="text-sm font-semibold text-gray-900 leading-tight tracking-tight">
              KI-Berater
            </h2>
          </div>
          {(messages.length > 0 || sessionId !== null) && (
            <button
              onClick={() => openProjectChat({ projectText })}
              disabled={!projectText.trim()}
              aria-label="Neuen Chat starten"
              title={
                !projectText.trim()
                  ? 'Projektbeschreibung fehlt'
                  : 'Neuen Chat starten'
              }
              className="flex-shrink-0 w-8 h-8 rounded-full flex items-center justify-center hover:bg-gray-100 text-gray-400 hover:text-gray-700 active:scale-95 disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:hover:text-gray-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-purple-400 focus-visible:ring-offset-1 transition-all"
            >
              <SquarePen className="w-4 h-4" aria-hidden="true" />
            </button>
          )}
          <button
            onClick={close}
            aria-label="Schließen — Verlauf bleibt erhalten"
            title="Schließen (Verlauf bleibt erhalten)"
            className="flex-shrink-0 w-8 h-8 rounded-full flex items-center justify-center hover:bg-gray-100 text-gray-400 hover:text-gray-700 active:scale-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-purple-400 focus-visible:ring-offset-1 transition-all"
          >
            <X className="w-4 h-4" aria-hidden="true" />
          </button>
        </header>

        {/* Message list */}
        <div
          ref={scrollRef}
          onScroll={handleScroll}
          className="flex-1 overflow-y-auto px-4 py-5 space-y-4 bg-gradient-to-b from-gray-50/40 via-gray-50/60 to-gray-50/40"
          aria-live="polite"
          aria-busy={isStreaming}
        >
          {/* Mid-session attachment change — the active session only sees
              the documents it started with. Surface this so the user
              understands that "Neuer Chat" is the way to bring in newly
              added/removed files. */}
          {attachmentsChangedSinceStart && (
            <div
              role="status"
              className="flex items-start gap-2 px-3 py-2 bg-amber-50 border border-amber-200 rounded-lg text-xs text-amber-900"
            >
              <Paperclip className="w-3.5 h-3.5 flex-shrink-0 mt-0.5 text-amber-600" aria-hidden="true" />
              <span className="flex-1 leading-relaxed">
                Anhänge wurden geändert. Beginnen Sie einen neuen Chat, damit
                der Berater die aktuellen Dokumente sieht.
              </span>
            </div>
          )}
          {messages.map((m, i) => (
            <MessageBubble
              key={i}
              message={m}
              isLastAssistant={
                m.role === 'assistant' && i === messages.length - 1
              }
              isStreaming={isStreaming}
              feedback={feedbackByIndex[i] ?? null}
              onFeedback={(value) => setFeedback(i, value)}
              onRegenerate={regenerate}
              onChipSelect={(text) => sendMessage(text)}
            />
          ))}

          {showStarterChips && pendingScenario && (
            <StarterPrompt
              chips={buildStarterChips(
                pendingScenario,
                currentVisiblePrograms,
                currentAllPrograms,
              )}
              onSelect={(text, attached) => sendMessage(text, attached)}
            />
          )}

          {error && (
            <div
              role="alert"
              className="flex items-start gap-2 p-3 bg-red-50 border border-red-200 rounded-lg text-sm text-red-800 shadow-sm"
            >
              <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5" aria-hidden="true" />
              <span className="flex-1 leading-relaxed">{error}</span>
            </div>
          )}
        </div>

        {/* Input */}
        <form
          onSubmit={handleSubmit}
          className="border-t border-gray-200 bg-white px-4 pt-3 pb-3"
        >
          <div className="flex items-center gap-2 relative">
            {/* Overlay-highlight pattern: the textarea sits on top with its
                text painted transparent (caret stays visible via caret-color).
                Behind it, a mirror div renders the SAME content with @-tokens
                wrapped in soft blue pills. Padding, font, line-height, and
                wrap-width must match exactly. Auto-grow drives the textarea's
                height; the mirror absolutely fills the wrapper.

                Trailing newline note: if `input` ends with "\n", the mirror
                won't render a final empty line (last <br> collapses) — we
                append a zero-width space to force the line height. */}
            <div className="relative flex-1 input-field !p-0 overflow-hidden">
              <div
                aria-hidden="true"
                className="absolute inset-0 px-4 py-2.5 text-sm leading-6 whitespace-pre-wrap break-words pointer-events-none text-gray-900 overflow-hidden"
              >
                {tokenizeMentions(input, attached).map((tok, i) =>
                  tok.program ? (
                    <MentionPill key={i} onSurface="input">
                      {tok.text}
                    </MentionPill>
                  ) : (
                    <span key={i}>{tok.text}</span>
                  ),
                )}
                {input.endsWith('\n') && '​'}
              </div>
              <textarea
                ref={inputRef}
                value={input}
                onChange={handleInputChange}
                onKeyDown={handleKeyDown}
                onKeyUp={handleCaretMove}
                onClick={handleCaretMove}
                onBlur={() => {
                  // Defer the close so a click inside the dropdown can land
                  // before blur tears it down.
                  window.setTimeout(closeMention, 120)
                }}
                placeholder={
                  isStreaming ? 'Antwort wird generiert…' : 'Frage stellen…'
                }
                disabled={isStreaming}
                rows={1}
                style={{ color: 'transparent', caretColor: '#1d4ed8' }}
                className="relative block w-full px-4 py-2.5 text-sm leading-6 resize-none max-h-40 bg-transparent border-0 outline-none placeholder:text-gray-400 disabled:cursor-not-allowed"
              />
            </div>
            <button
              type="submit"
              disabled={(!input.trim() && attached.length === 0) || isStreaming}
              aria-label="Nachricht senden"
              title="Nachricht senden"
              className="flex-shrink-0 w-9 h-9 rounded-full bg-blue-600 text-white flex items-center justify-center hover:bg-blue-700 active:bg-blue-800 active:scale-[0.92] disabled:opacity-30 disabled:cursor-not-allowed transition-[color,background-color,transform] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 focus-visible:ring-offset-2"
            >
              {isStreaming
                ? <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                : <ArrowUp className="w-4 h-4" aria-hidden="true" />
              }
            </button>

            {/* @-mention autocomplete dropdown. Anchored to the bottom of
                the input row so it grows upward (into the message list).
                Mouse-down (not click) on items so the textarea's blur
                doesn't close us first. Each row shows the program name on
                top + organization underneath (for disambiguation). */}
            {mention && (
              <div
                className="absolute bottom-full left-0 right-0 mb-2 z-20 rounded-lg border border-gray-200 bg-white shadow-lg overflow-hidden"
                role="listbox"
                aria-label="Förderprogramme"
              >
                <div className="px-3 py-1.5 text-[11px] text-gray-400 border-b border-gray-100 select-none">
                  Förderprogramm erwähnen{mention.query ? ` — „${mention.query}"` : ''}
                </div>
                <div className="max-h-72 overflow-y-auto">
                  {mentionLoading && mentionResults.length === 0 ? (
                    <div className="px-3 py-2 text-sm text-gray-400 flex items-center gap-2">
                      <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
                      Suche…
                    </div>
                  ) : mentionResults.length === 0 ? (
                    <div className="px-3 py-2 text-sm text-gray-400">
                      Keine Treffer
                    </div>
                  ) : (
                    mentionResults.map((p, i) => (
                      <button
                        key={p.id}
                        type="button"
                        role="option"
                        aria-selected={i === mentionHighlight}
                        onMouseDown={(e) => {
                          e.preventDefault()
                          selectMention(p)
                        }}
                        onMouseEnter={() => setMentionHighlight(i)}
                        className={`w-full text-left px-3 py-2 text-sm flex items-start gap-2 transition-colors ${
                          i === mentionHighlight
                            ? 'bg-blue-50'
                            : 'hover:bg-gray-50'
                        }`}
                      >
                        <span
                          className={`mt-0.5 font-semibold flex-shrink-0 ${
                            i === mentionHighlight ? 'text-blue-700' : 'text-blue-500'
                          }`}
                        >
                          @
                        </span>
                        <span className="flex-1 min-w-0">
                          <span className="flex items-center gap-1.5 min-w-0">
                            <span
                              className={`truncate ${
                                i === mentionHighlight
                                  ? 'text-blue-900 font-medium'
                                  : 'text-gray-800'
                              }`}
                            >
                              {p.name}
                            </span>
                            {visiblePositionById.has(p.id) && (
                              <span
                                className="flex-shrink-0 px-1.5 py-px rounded-full bg-gray-100 text-gray-500 text-[10px] font-medium leading-tight tabular-nums"
                                title="Position in Ihrer aktuellen Liste"
                              >
                                #{visiblePositionById.get(p.id)}
                              </span>
                            )}
                          </span>
                          {p.organization && (
                            <span className="block truncate text-xs text-gray-500 mt-0.5">
                              {p.organization}
                            </span>
                          )}
                        </span>
                      </button>
                    ))
                  )}
                </div>
              </div>
            )}
          </div>
          <p className="mt-1.5 text-[11px] text-gray-400 select-none">
            <kbd className="px-1 py-0.5 rounded bg-gray-100 text-gray-500 text-[10px] font-medium">Enter</kbd>{' '}
            zum Senden ·{' '}
            <kbd className="px-1 py-0.5 rounded bg-gray-100 text-gray-500 text-[10px] font-medium">Shift</kbd>+<kbd className="px-1 py-0.5 rounded bg-gray-100 text-gray-500 text-[10px] font-medium">Enter</kbd>{' '}
            für neue Zeile ·{' '}
            <kbd className="px-1 py-0.5 rounded bg-gray-100 text-gray-500 text-[10px] font-medium">@</kbd>{' '}
            für Programm
          </p>
        </form>
      </aside>
    </>
  )
}

/* Tailwind-styled overrides for the markdown elements the advisor emits.
   Compact spacing — chat bubbles are narrow and we don't want a long-form
   article feel. */
const MD_COMPONENTS = {
  p: ({ children }: { children?: React.ReactNode }) => (
    <p className="mb-2 last:mb-0 leading-relaxed text-gray-800">{children}</p>
  ),
  ul: ({ children }: { children?: React.ReactNode }) => (
    <ul className="list-disc marker:text-purple-400 ml-5 mb-2 last:mb-0 space-y-1">
      {children}
    </ul>
  ),
  ol: ({ children }: { children?: React.ReactNode }) => (
    <ol className="list-decimal marker:text-purple-400 marker:font-medium ml-5 mb-2 last:mb-0 space-y-1">
      {children}
    </ol>
  ),
  li: ({ children }: { children?: React.ReactNode }) => (
    <li className="leading-relaxed text-gray-800 pl-1">{children}</li>
  ),
  strong: ({ children }: { children?: React.ReactNode }) => (
    <strong className="font-semibold text-gray-900">{children}</strong>
  ),
  em: ({ children }: { children?: React.ReactNode }) => (
    <em className="italic">{children}</em>
  ),
  h1: ({ children }: { children?: React.ReactNode }) => (
    <h1 className="text-base font-semibold text-gray-900 mt-3 mb-2 first:mt-0 pb-1 border-b border-gray-200">
      {children}
    </h1>
  ),
  h2: ({ children }: { children?: React.ReactNode }) => (
    <h2 className="text-sm font-semibold text-gray-900 mt-3 mb-1.5 first:mt-0">
      {children}
    </h2>
  ),
  h3: ({ children }: { children?: React.ReactNode }) => (
    <h3 className="text-sm font-semibold text-gray-800 mt-2 mb-1 first:mt-0">
      {children}
    </h3>
  ),
  code: ({ children }: { children?: React.ReactNode }) => (
    <code className="px-1.5 py-0.5 rounded bg-purple-50 text-purple-800 text-[0.85em] font-mono">
      {children}
    </code>
  ),
  pre: ({ children }: { children?: React.ReactNode }) => (
    <pre className="my-2 p-2.5 rounded-lg bg-gray-50 border border-gray-200 overflow-x-auto text-xs font-mono whitespace-pre-wrap text-gray-800">
      {children}
    </pre>
  ),
  a: ({ href, children }: { href?: string; children?: React.ReactNode }) => (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="text-blue-600 underline decoration-blue-300 underline-offset-2 hover:text-blue-700 hover:decoration-blue-600 transition-colors"
    >
      {children}
    </a>
  ),
  blockquote: ({ children }: { children?: React.ReactNode }) => (
    <blockquote className="border-l-2 border-purple-300 pl-3 my-2 text-gray-700 italic">
      {children}
    </blockquote>
  ),
  hr: () => <hr className="my-3 border-gray-200" />,
  table: ({ children }: { children?: React.ReactNode }) => (
    <div className="my-2 -mx-1 overflow-x-auto rounded-lg border border-gray-200">
      <table className="w-full text-xs border-collapse">{children}</table>
    </div>
  ),
  thead: ({ children }: { children?: React.ReactNode }) => (
    <thead className="bg-gray-50">{children}</thead>
  ),
  tbody: ({ children }: { children?: React.ReactNode }) => (
    <tbody>{children}</tbody>
  ),
  tr: ({ children }: { children?: React.ReactNode }) => (
    <tr className="border-b border-gray-100 last:border-b-0 align-top">
      {children}
    </tr>
  ),
  th: ({ children }: { children?: React.ReactNode }) => (
    <th className="px-2.5 py-1.5 text-left font-semibold text-gray-700 border-r border-gray-100 last:border-r-0">
      {children}
    </th>
  ),
  td: ({ children }: { children?: React.ReactNode }) => (
    <td className="px-2.5 py-1.5 text-gray-700 border-r border-gray-100 last:border-r-0 leading-snug">
      {children}
    </td>
  ),
}

/** Three-dot bouncing typing indicator. Used when an assistant bubble is
 *  streaming but no tokens have arrived yet — replaces the previous "block
 *  cursor over empty bubble" look. */
function TypingDots() {
  return (
    <span
      className="inline-flex items-center gap-1 py-1"
      aria-label="Antwort wird formuliert"
    >
      <span
        className="w-1.5 h-1.5 rounded-full bg-purple-400 animate-bounce"
        style={{ animationDelay: '0ms' }}
      />
      <span
        className="w-1.5 h-1.5 rounded-full bg-purple-400 animate-bounce"
        style={{ animationDelay: '150ms' }}
      />
      <span
        className="w-1.5 h-1.5 rounded-full bg-purple-400 animate-bounce"
        style={{ animationDelay: '300ms' }}
      />
    </span>
  )
}

function MessageBubble({
  message,
  isLastAssistant,
  isStreaming,
  feedback,
  onFeedback,
  onRegenerate,
  onChipSelect,
}: {
  message: AdvisorChatMessage
  isLastAssistant: boolean
  isStreaming: boolean
  feedback: AdvisorFeedback
  onFeedback: (value: 'up' | 'down') => void
  onRegenerate: () => void
  onChipSelect: (text: string) => void
}) {
  const isUser = message.role === 'user'

  if (isUser) {
    const attachedPrograms = message.attachedPrograms ?? []
    const tokens = tokenizeMentions(message.content, attachedPrograms)
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] px-3.5 py-2 rounded-2xl rounded-br-md text-sm leading-relaxed break-words whitespace-pre-wrap bg-blue-600 text-white shadow-sm">
          {/* Same tokenizer as the input mirror — @-mentions render inline
              as soft pills, so the sent bubble mirrors what the user saw
              while composing. */}
          {tokens.map((tok, i) =>
            tok.program ? (
              <MentionPill key={i} onSurface="bubble">
                {tok.text}
              </MentionPill>
            ) : (
              <span key={i}>{tok.text}</span>
            ),
          )}
        </div>
      </div>
    )
  }

  // Assistant message — split content into visible body + chip suggestions.
  const { visible, chips } = splitMessage(message.content)
  const showTypingDots =
    isLastAssistant && isStreaming && visible.length === 0
  // Cursor only while the model is still emitting the body. Once the
  // marker appears it's done with the visible answer; no need to pulse.
  const markerSeen = message.content.includes(SUGGESTIONS_MARKER)
  const showStreamingCursor =
    isLastAssistant && isStreaming && visible.length > 0 && !markerSeen

  // Actions appear once this turn is finished streaming. Chips can appear
  // earlier — the moment the marker arrives — since they grow naturally.
  const showActions =
    message.content.length > 0 && !(isLastAssistant && isStreaming)

  return (
    <div>
      {/* AI bubble + actions live in the left-aligned avatar column. */}
      <div className="flex items-start gap-2">
        <div className="flex-shrink-0 w-7 h-7 rounded-full bg-gradient-to-br from-purple-500 to-purple-700 text-white flex items-center justify-center ring-1 ring-purple-200 mt-0.5">
          <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
        </div>
        <div className="flex-1 min-w-0 max-w-[calc(100%-2.25rem)]">
          <div className="inline-block max-w-full px-3.5 py-2.5 rounded-2xl rounded-bl-md text-sm leading-relaxed break-words bg-white text-gray-900 border border-gray-200 shadow-card">
            {showTypingDots ? (
              <TypingDots />
            ) : (
              <ReactMarkdown
                components={MD_COMPONENTS}
                remarkPlugins={[remarkGfm]}
              >
                {visible || ''}
              </ReactMarkdown>
            )}
            {showStreamingCursor && (
              <span className="inline-block w-1.5 h-3.5 bg-purple-400 align-middle ml-0.5 animate-pulse rounded-sm" />
            )}
          </div>
          {showActions && (
            <MessageActions
              content={visible || message.content}
              feedback={feedback}
              onFeedback={onFeedback}
              isLast={isLastAssistant}
              onRegenerate={onRegenerate}
            />
          )}
        </div>
      </div>
      {/* Suggested follow-up questions: stacked right-aligned outside the
          avatar column, mirroring where real user bubbles sit. Outlined
          blue = "user message in waiting"; clicking flips it to filled. */}
      {chips.length > 0 && (
        <SuggestionChips
          chips={chips}
          disabled={isStreaming}
          onSelect={onChipSelect}
        />
      )}
    </div>
  )
}

/** Clickable follow-up question chips. Visually aligned with the user's
 *  side of the chat — right-aligned vertical stack, blue outline (no fill)
 *  to read as "a user message you haven't sent yet". Click → that text is
 *  posted as the next user turn and the chip is replaced by a real filled
 *  user bubble at the same right edge. */
function SuggestionChips({
  chips,
  disabled,
  onSelect,
}: {
  chips: string[]
  disabled: boolean
  onSelect: (text: string) => void
}) {
  return (
    <div className="flex flex-col items-end gap-1.5 mt-2">
      {chips.map((text, i) => (
        <button
          key={i}
          type="button"
          onClick={() => onSelect(text)}
          disabled={disabled}
          className="max-w-[85%] inline-flex items-center px-3 py-1.5 rounded-full text-xs font-medium bg-white text-blue-600 border border-blue-300 hover:bg-blue-50 hover:border-blue-400 hover:text-blue-700 active:scale-[0.97] disabled:opacity-40 disabled:cursor-not-allowed focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400 transition-all text-left whitespace-normal leading-snug"
        >
          {text}
        </button>
      ))}
    </div>
  )
}

/** Renders a starter-chip's label with each `@Name` highlighted as an
 *  inline pill. Re-uses `tokenizeMentions` so single- and multi-program
 *  chips share the same code path — and so multi-word program names
 *  (e.g. "Förderung von X") get highlighted in full, not just the first
 *  word. Without `attachPrograms`, the text is returned as plain. */
function renderChipText(
  text: string,
  attachPrograms?: ProgramSearchResult[],
): React.ReactNode {
  if (!attachPrograms || attachPrograms.length === 0) return text
  const tokens = tokenizeMentions(text, attachPrograms)
  return (
    <>
      {tokens.map((tok, i) =>
        tok.program ? (
          <span
            key={i}
            className="inline-flex items-center px-1.5 py-0 mx-0.5 rounded-md bg-blue-100 text-blue-700 text-[0.95em] font-semibold align-baseline"
          >
            {tok.text}
          </span>
        ) : (
          <span key={i}>{tok.text}</span>
        ),
      )}
    </>
  )
}

/** Empty-state greeting + starter chips, shown only when the panel was
 *  opened lazily (FAB) and the user hasn't sent anything yet.
 *
 *  Chips are passed in pre-built (see `buildStarterChips`) so the dynamic
 *  top-program chip can be derived from the current search results. A
 *  chip carrying `attachProgram` attaches that program when tapped — no
 *  runtime lookup needed. */
function StarterPrompt({
  chips,
  onSelect,
}: {
  chips: StarterChip[]
  onSelect: (text: string, attached?: ProgramSearchResult[]) => void
}) {
  const handleClick = (chip: StarterChip) => {
    if (chip.attachPrograms && chip.attachPrograms.length > 0) {
      onSelect(chip.text, chip.attachPrograms)
    } else {
      onSelect(chip.text)
    }
  }
  return (
    <div className="flex flex-col items-center text-center py-6 px-2 gap-4">
      <div className="w-12 h-12 rounded-full bg-gradient-to-br from-purple-500 to-purple-700 text-white flex items-center justify-center ring-2 ring-purple-100 shadow-sm">
        <Sparkles className="w-5 h-5" aria-hidden="true" />
      </div>
      <div>
        <h3 className="text-sm font-semibold text-gray-900">
          Worüber möchten Sie sprechen?
        </h3>
        <p className="mt-1 text-xs text-gray-500 leading-relaxed">
          Stellen Sie eine Frage oder wählen Sie einen Vorschlag. Tippen Sie{' '}
          <kbd className="px-1 py-0.5 rounded bg-gray-100 text-gray-600 text-[10px] font-medium">@</kbd>{' '}
          im Eingabefeld, um auf ein Förderprogramm zu verweisen.
        </p>
      </div>
      {chips.length > 0 && (
        <div className="flex flex-col items-stretch gap-1.5 w-full max-w-sm">
          {chips.map((chip, i) => (
            <button
              key={i}
              type="button"
              onClick={() => handleClick(chip)}
              className="px-3 py-2 rounded-lg text-sm text-blue-600 bg-white border border-blue-300 hover:bg-blue-50 hover:border-blue-400 hover:text-blue-700 active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400 transition-all text-left"
            >
              {renderChipText(chip.text, chip.attachPrograms)}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

/** Action row under each assistant message: thumbs up/down, copy, regenerate.
 *  Thumbs are UI-only: the feedback is not stored or sent anywhere. Copy puts the raw
 *  markdown on the clipboard (what users typically expect from chat UIs).
 *  Regenerate is only shown for the most recent assistant message. */
function MessageActions({
  content,
  feedback,
  onFeedback,
  isLast,
  onRegenerate,
}: {
  content: string
  feedback: AdvisorFeedback
  onFeedback: (value: 'up' | 'down') => void
  isLast: boolean
  onRegenerate: () => void
}) {
  const [copied, setCopied] = useState(false)
  const copyTimeoutRef = useRef<number | null>(null)

  useEffect(() => {
    return () => {
      if (copyTimeoutRef.current !== null) {
        window.clearTimeout(copyTimeoutRef.current)
      }
    }
  }, [])

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(content)
      setCopied(true)
      if (copyTimeoutRef.current !== null) {
        window.clearTimeout(copyTimeoutRef.current)
      }
      copyTimeoutRef.current = window.setTimeout(() => setCopied(false), 1500)
    } catch (err) {
      console.warn('Advisor: copy to clipboard failed', err)
    }
  }

  return (
    <div className="flex items-center gap-0.5 mt-1.5 ml-1">
      <ActionButton
        onClick={() => onFeedback('up')}
        active={feedback === 'up'}
        activeClass="bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
        title="Hilfreich"
      >
        <ThumbsUp className="w-3.5 h-3.5" aria-hidden="true" />
      </ActionButton>
      <ActionButton
        onClick={() => onFeedback('down')}
        active={feedback === 'down'}
        activeClass="bg-red-50 text-red-700 ring-1 ring-red-200"
        title="Nicht hilfreich"
      >
        <ThumbsDown className="w-3.5 h-3.5" aria-hidden="true" />
      </ActionButton>
      <ActionButton
        onClick={handleCopy}
        active={copied}
        activeClass="bg-blue-50 text-blue-700 ring-1 ring-blue-200"
        title={copied ? 'Kopiert' : 'Antwort kopieren'}
      >
        {copied ? (
          <Check className="w-3.5 h-3.5" aria-hidden="true" />
        ) : (
          <Copy className="w-3.5 h-3.5" aria-hidden="true" />
        )}
      </ActionButton>
      {isLast && (
        <ActionButton
          onClick={onRegenerate}
          title="Neu generieren"
        >
          <RotateCcw className="w-3.5 h-3.5" aria-hidden="true" />
        </ActionButton>
      )}
    </div>
  )
}

function ActionButton({
  onClick,
  active,
  activeClass,
  title,
  children,
}: {
  onClick: () => void
  active?: boolean
  activeClass?: string
  title: string
  children: React.ReactNode
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      aria-label={title}
      aria-pressed={active}
      className={`inline-flex items-center justify-center w-7 h-7 rounded-md transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-purple-400 ${
        active
          ? activeClass
          : 'text-gray-400 hover:bg-gray-100 hover:text-gray-700 active:scale-95'
      }`}
    >
      {children}
    </button>
  )
}
