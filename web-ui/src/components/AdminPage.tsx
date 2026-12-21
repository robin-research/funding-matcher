import { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQueryClient } from '@tanstack/react-query'
import { Highlight, themes as prismThemes } from 'prism-react-renderer'
import {
  Plus,
  Trash2,
  CheckCircle2,
  XCircle,
  Loader2,
  ExternalLink,
  ChevronDown,
  ChevronUp,
  ChevronLeft,
  ChevronRight,
  Search,
  ArrowUp,
  Save,
  Code2,
  Eye,
  EyeOff,
  Pencil,
  AlertTriangle,
  MapPin,
  GripVertical,
  Sparkles,
  BellOff,
  GitCompare,
  Bot,
  FileText,
  ArrowDownUp,
  History,
  RotateCcw,
  Minus,
  Undo2,
} from 'lucide-react'
import {
  useStagingList,
  useStagingDetail,
  useEnqueueJob,
  useJobsList,
  usePromoteStaging,
  useRejectStaging,
  useDuplicates,
  useProgramsList,
  useProgramFull,
  useProgramSources,
  useUnignoreSource,
  useResolveSource,
  useResolveMajorChange,
  useApplySourceDecisions,
  useUpdateProgram,
  useDeleteProgram,
  useRevisions,
  useRevertRevisionItem,
  useConfirmRevision,
} from '../hooks/useApi'
import { api } from '../services/api'
import Markdown from './Markdown'
import References from './References'
import type {
  ReviewStatus,
  ScrapeTier,
  StagingDetail,
  StagingListItem,
  UrlSeed,
  JobItem,
  ProgramSearchResult,
  ProgramListItem,
  ProgramUpdate,
  Revision,
  DescriptionDiffSegment,
  SourceFreshness,
  IgnoreRule,
  AdoptedEntry,
  RescrapeLogEntry,
  HunkAction,
  PromoteRequest,
  DuplicateProgram,
} from '../types/api'

// Single active dataset, chosen at build time (VITE_DATASET, default `default`).
// Scraped programs are staged into / promoted under it.
const DATASET = import.meta.env.VITE_DATASET || 'default'

// Predefined theme tags — the curator picks from this fixed set. Source of truth
// is the tagger taxonomy (outbox-tagger/.../taxonomy.yaml, `theme.labels`); keep in
// sync if labels change there. `value` is the stored text[] label; `label` is shown.
const PROGRAM_THEMES: { value: string; label: string }[] = [
  { value: 'digitalisierung_und_ki', label: 'Digitalisierung & KI' },
  { value: 'klima_umwelt_nachhaltigkeit', label: 'Klima, Umwelt & Nachhaltigkeit' },
  { value: 'bildung_und_lernen', label: 'Bildung & Lernen' },
  { value: 'kinder_und_jugend', label: 'Kinder & Jugend' },
  { value: 'familie_und_generationen', label: 'Familie & Generationen' },
  { value: 'kultur_und_kunst', label: 'Kultur & Kunst' },
  { value: 'sport_und_bewegung', label: 'Sport & Bewegung' },
  { value: 'integration_und_migration', label: 'Integration & Migration' },
  { value: 'inklusion_und_teilhabe', label: 'Inklusion & Teilhabe' },
  { value: 'gesundheit_und_pflege', label: 'Gesundheit & Pflege' },
  { value: 'gleichstellung_und_diversitaet', label: 'Gleichstellung & Diversität' },
  { value: 'wirtschaft_und_innovation', label: 'Wirtschaft & Innovation' },
  { value: 'wissenschaft_und_forschung', label: 'Wissenschaft & Forschung' },
  { value: 'laendliche_und_regionale_entwicklung', label: 'Ländliche & regionale Entwicklung' },
  { value: 'stadt_und_quartiersentwicklung', label: 'Stadt- & Quartiersentwicklung' },
  { value: 'internationale_zusammenarbeit', label: 'Internationale Zusammenarbeit' },
  { value: 'sonstiges', label: 'Sonstiges' },
]

const REVIEW_LABEL: Record<string, string> = {
  pending: 'Offen',
  approved: 'Freigegeben',
  rejected: 'Abgelehnt',
}
const ACTION_LABEL: Record<string, string> = {
  created: 'neu angelegt',
  updated: 'aktualisiert',
}
const scrapeLabel = (s?: string | null) =>
  !s ? '' : s === 'partial' ? 'unvollständig' : s.startsWith('gave-up') ? 'abgebrochen' : s

/* ── Page ───────────────────────────────────────────────────────── */

// Lets a duplicate hint deep in the review panel drive the "Bestehende Programme"
// search (so the curator can look up the potential duplicate's card).
const InspectDuplicateContext = createContext<(name: string) => void>(() => {})

export default function AdminPage() {
  const [reviewStatus, setReviewStatus] = useState<ReviewStatus | ''>('pending')
  const [programQuery, setProgramQuery] = useState('')
  const programsRef = useRef<HTMLElement>(null)
  const inspectDuplicate = (name: string) => {
    setProgramQuery(name)
    programsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  return (
    <InspectDuplicateContext.Provider value={inspectDuplicate}>
    <div className="min-h-screen flex flex-col">
      <header className="bg-gradient-to-r from-blue-600 to-blue-700 shadow-md">
        <div className="max-w-6xl mx-auto px-4 sm:px-6 lg:px-8 py-5 flex items-center gap-3">
          <Link to="/" className="text-2xl font-bold text-white tracking-tight hover:opacity-80">
            ROBIN
          </Link>
          <span className="text-xs font-medium text-blue-200 border border-blue-400/60 rounded-full px-2.5 py-0.5">
            Datenpflege
          </span>
          <Link to="/" className="ml-auto text-sm text-blue-100 hover:text-white underline underline-offset-2">
            ← zur Suche
          </Link>
        </div>
      </header>

      <main className="flex-1 max-w-6xl mx-auto px-4 sm:px-6 lg:px-8 py-8 w-full space-y-8">
        <EnqueueForm />
        <JobsSection />
        <ReviewSection reviewStatus={reviewStatus} onReviewStatusChange={setReviewStatus} />
        <ProgramsSection query={programQuery} onQueryChange={setProgramQuery} sectionRef={programsRef} />
      </main>
    </div>
    </InspectDuplicateContext.Provider>
  )
}

/* ── Timestamps ─────────────────────────────────────────────────── */

/** Compact German "vor X" relative time; empty string for missing/invalid input. */
function timeAgo(iso?: string | null): string {
  if (!iso) return ''
  const then = new Date(iso).getTime()
  if (Number.isNaN(then)) return ''
  const sec = Math.max(0, Math.round((Date.now() - then) / 1000))
  if (sec < 45) return 'gerade eben'
  const min = Math.round(sec / 60)
  if (min < 60) return `vor ${min} Min.`
  const hr = Math.round(min / 60)
  if (hr < 24) return `vor ${hr} Std.`
  const d = Math.round(hr / 24)
  if (d < 30) return `vor ${d} ${d === 1 ? 'Tag' : 'Tagen'}`
  const mo = Math.round(d / 30)
  if (mo < 12) return `vor ${mo} Mon.`
  const y = Math.round(mo / 12)
  return `vor ${y} ${y === 1 ? 'Jahr' : 'Jahren'}`
}

/** Full local date-time for tooltips. */
function absTime(iso?: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleString('de-DE')
}

/** True when updated_at is meaningfully later than created_at (a curator edit).
 *  The 2s tolerance absorbs insert-time skew between the two columns. */
function wasEdited(created?: string | null, updated?: string | null): boolean {
  if (!created || !updated) return false
  const c = new Date(created).getTime()
  const u = new Date(updated).getTime()
  return !Number.isNaN(c) && !Number.isNaN(u) && u - c > 2000
}

/** Local date + time, no year, no seconds — e.g. "Jul 2, 10:46". Stored timestamps are
 *  UTC (timestamptz); the browser converts to local, so no timezone handling here.
 *  (The full date incl. year is available on hover via absTime.) */
function fullDateTime(iso?: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleString('en-US', {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false,
  })
}

/** Change history as a fixed grid of `slots` boxes (oldest→newest, left→right), like a
 *  form's letter-boxes. The anchor signature is a muted "A"; drifted content signatures
 *  get their own amber letters (B, C…); an unreachable check is a red "×", an
 *  unverifiable (JS) one a grey "~"; not-yet-used boxes show a faint centered dot. Boxes
 *  are right-aligned — the newest check is always the rightmost box. So `·······A` = just
 *  added, `····AAAA` stable, `····AAAB` a recent change, `····ABAB` noise, `··AA××AA` down
 *  two checks then back. Each box tooltips its time + meaning. */
function ChangeString({
  history,
  anchor,
  slots = 8,
  hint,
  suppressed,
}: {
  history?: { at: string; sig: string; reason?: string }[] | null
  anchor?: string | null
  slots?: number
  hint?: string
  /** Source is currently Aktuell *because of* an active ignore rule → its changed boxes are
   *  harmless: render them green („geändert, aber ignoriert") instead of amber. */
  suppressed?: boolean
}) {
  const recent = (history ?? []).slice(-slots) // last N, oldest→newest
  const letterFor = new Map<string, string>()
  let count = 0
  if (anchor) { letterFor.set(anchor, 'A'); count = 1 } // anchor is always 'A'
  const letter = (sig: string) => {
    let ch = letterFor.get(sig)
    if (!ch) { ch = String.fromCharCode(65 + Math.min(count, 25)); letterFor.set(sig, ch); count++ }
    return ch
  }
  const box = 'inline-flex items-center justify-center w-[18px] h-[18px] rounded-[3px] border font-mono text-[11px] leading-none'
  const meaning = (sig: string) =>
    sig === 'UNREACHABLE' ? 'nicht erreichbar'
      : sig === 'UNVERIFIABLE' ? 'nicht prüfbar (JS)'
        : anchor != null && sig === anchor ? 'unverändert' : 'geändert'
  return (
    <div className="inline-flex gap-0.5 shrink-0" title={`Änderungsverlauf: älteste links, neueste rechts${hint ? ' · ' + hint : ''}`}>
      {/* empty (no-data) boxes on the LEFT so the newest check is always rightmost */}
      {Array.from({ length: Math.max(0, slots - recent.length) }).map((_, i) => (
        <span key={`e${i}`} className={`${box} border-gray-100 text-gray-300`} title="(noch keine Prüfung)" aria-hidden>·</span>
      ))}
      {recent.map((e, i) => {
        let ch: string
        let cls: string
        let why = e.reason || meaning(e.sig)
        const green = 'border-green-200 bg-green-50 text-green-700'   // fine = green
        if (e.sig === 'UNREACHABLE') { ch = '×'; cls = 'border-red-200 bg-red-50 text-red-500' }
        else if (e.sig === 'UNVERIFIABLE') { ch = '~'; cls = 'border-gray-200 text-gray-400' }
        else if (anchor != null && e.sig === anchor) { ch = letter(e.sig); cls = green }
        else if (suppressed) { ch = letter(e.sig); cls = green; why = 'geändert – als harmlos ignoriert' }
        else { ch = letter(e.sig); cls = 'border-amber-300 bg-amber-50 text-amber-700 font-semibold' }
        // prefer the recorded reason (e.g. "HTTP 403 – blockiert") over the generic meaning
        return <span key={`c${i}`} className={`${box} ${cls}`} title={`${fullDateTime(e.at)} — ${why}`}>{ch}</span>
      })}
    </div>
  )
}

/** Returns true for ~2.5 s after `trigger` flips truthy (re-arms on each false→true),
 *  for transient success ticks that fade on their own — errors, by contrast, stay put. */
function useFlash(trigger: boolean, ms = 2500): boolean {
  const [on, setOn] = useState(false)
  useEffect(() => {
    if (!trigger) return
    setOn(true)
    const t = setTimeout(() => setOn(false), ms)
    return () => clearTimeout(t)
  }, [trigger, ms])
  return on
}

/* Per-Referenz freshness badge (terse; shown to the LEFT of the row). Tooltips carry
   the full meaning so the pill can stay short and fit one line next to the inputs. */
function sourceBadge(status?: string | null, unreachableSince?: string | null): { label: string; cls: string; title: string } {
  if (status === 'changed') return { label: 'Geändert', cls: 'bg-amber-100 text-amber-800', title: 'Diese Quelle hat sich seit der Kuratierung geändert.' }
  if (status === 'unreachable') {
    const since = unreachableSince ? ` Offline seit ${new Date(unreachableSince).toLocaleDateString('de-DE')}.` : ''
    return { label: 'Offline', cls: 'bg-red-100 text-red-700', title: `Quelle nicht erreichbar (404 / Blockade / Timeout). Wird weiter geprüft.${since}` }
  }
  if (status === 'unverifiable') return { label: 'Manuell', cls: 'bg-gray-100 text-gray-500', title: 'Kann nicht automatisch geprüft werden (z. B. nur mit JavaScript lesbar) — manuell prüfen.' }
  return { label: 'Aktuell', cls: 'bg-green-50 text-green-700', title: 'Quelle unverändert gegenüber der Kuratierung.' }
}

/* Program-level freshness badge = worst-of the references. Terse label + tooltip; shown
   on the LEFT of the Bestehende row, mirroring the status column in Eingelesene Programme.
   Always returns a pill (green „Aktuell" when there's no problem) so the column is uniform. */
function programBadge(row: ProgramListItem): { label: string; cls: string; title: string } {
  if (!row.source_checked_at)  // never checked yet (new / mid-baseline) — not „Aktuell"
    return {
      label: 'Ausstehend', cls: 'bg-gray-100 text-gray-400',
      title: 'Noch nicht geprüft — der Freshness-Worker prüft dieses Programm in Kürze.',
    }
  if (row.is_obsolete)
    return {
      label: 'Veraltet', cls: 'bg-amber-100 text-amber-800',
      title: `Quelle geändert${row.source_changed_at ? ' · ' + absTime(row.source_changed_at) : ''}`,
    }
  if (row.source_check_status === 'unreachable')
    return {
      label: 'Offline', cls: 'bg-red-100 text-red-700',
      title: 'Quelle mehrfach nicht erreichbar (404 / Blockade / Timeout). Wird weiter geprüft und löst sich von selbst, wenn sie zurückkommt.',
    }
  if (row.source_check_status === 'unverifiable')
    return {
      label: 'Manuell', cls: 'bg-gray-100 text-gray-500',
      title: 'Mindestens eine Quelle kann nicht automatisch geprüft werden (z. B. nur mit JavaScript lesbar) — manuell prüfen.',
    }
  return { label: 'Aktuell', cls: 'bg-green-50 text-green-700', title: 'Alle Quellen unverändert.' }
}

/* Provenance hint: shown when a source was verified via a non-standard route, so the
   curator can see (and audit) auto-recovered sources without reading server logs. */
function methodTag(method?: string | null): { label: string; title: string } | null {
  if (method === 'island') return {
    label: 'Struktur-Daten',
    title: 'Automatisch aus eingebetteten Struktur-Daten (JSON) gelesen — die Seite lädt Inhalte per JavaScript.',
  }
  if (method === 'impersonate') return {
    label: 'Browser-Modus',
    title: 'Nur mit Browser-Fingerprint lesbar (Bot-Schutz umgangen).',
  }
  if (method === 'sgai') return {
    label: 'SGAI',
    title: 'Per ScrapeGraph gerendert (JavaScript-Seite) — wöchentlich geprüft.',
  }
  return null
}

/* Extra hint when SGAI gave up on a JS page and it's left to the curator. */
function checkModeTag(mode?: string | null): { label: string; title: string } | null {
  if (mode === 'manual') return {
    label: 'Nur manuell',
    title: 'Auch per SGAI nicht lesbar — bitte manuell prüfen.',
  }
  return null
}

/* Split a unified diff into hunks (a `@@` header + its ' '/'-'/'+' body lines). */
function splitHunks(diff: string[]): { header: string; body: string[] }[] {
  const hunks: { header: string; body: string[] }[] = []
  let cur: { header: string; body: string[] } | null = null
  for (const ln of diff) {
    if (ln.startsWith('@@')) { cur = { header: ln, body: [] }; hunks.push(cur) }
    else if (cur && !ln.startsWith('---') && !ln.startsWith('+++') &&
      (ln.startsWith(' ') || ln.startsWith('-') || ln.startsWith('+'))) {
      cur.body.push(ln)
    }
  }
  return hunks
}

/* Build a URL Text-Fragment link that opens the live page and highlights this hunk's change.
   We anchor on the ADDED (`+`) lines — that's the text on the current page — falling back to
   context lines for a pure deletion. Multi-line changes use text=start,end (highlight the whole
   region, robust to middle variation); a single line highlights its opening words. Best-effort:
   if the text no longer matches, the browser just opens the page. */
const _fragWords = (s: string, n: number, fromEnd = false) => {
  const w = s.split(/\s+/).filter(Boolean)
  return (fromEnd ? w.slice(-n) : w.slice(0, n)).join(' ')
}
const _encFrag = (s: string) => encodeURIComponent(s).replace(/-/g, '%2D') // '-' is directive syntax

// For a pure deletion nothing added is on the live page, so anchor on the context line right
// next to the gap — the „the change was here" pointer.
function _deletionAnchor(body: string[]): string {
  const firstDel = body.findIndex((l) => l[0] === '-')
  if (firstDel < 0) return ''
  for (let k = firstDel - 1; k >= 0; k--) if (body[k][0] === ' ') return body[k].slice(1).trim()
  for (let k = firstDel + 1; k < body.length; k++) if (body[k][0] === ' ') return body[k].slice(1).trim()
  return ''
}

function textFragmentUrl(url: string, hunkBody: string[]): string | null {
  if (!url) return null
  const build = (d: string) => `${url}${url.includes('#') ? '' : '#'}:~:text=${d}`
  const added = hunkBody.filter((l) => l[0] === '+').map((l) => l.slice(1).trim()).filter(Boolean)
  if (added.length) {
    // highlight the added (current) text: a range across the block, or a single line's opening
    if (added[0].length < 3) return null
    return build(
      added.length > 1
        ? `${_encFrag(_fragWords(added[0], 8))},${_encFrag(_fragWords(added[added.length - 1], 8, true))}`
        : _encFrag(_fragWords(added[0], 12)),
    )
  }
  const anchor = _deletionAnchor(hunkBody) // pure deletion → context line by the gap
  return anchor.length >= 3 ? build(_encFrag(_fragWords(anchor, 12))) : null
}

/* Small circled count for a section header — reads better than a bare „(3)". */
function CountBadge({ n }: { n: number }) {
  return (
    <span className="inline-flex items-center justify-center min-w-[1.25rem] h-5 px-1 rounded-full bg-gray-200 text-gray-600 text-[10px] font-medium leading-none">
      {n}
    </span>
  )
}

/* One hunk of the diff (dark box): header + „Ansehen" + the two immediate actions (Ignorieren =
   rule, Übernehmen = accept just this hunk into the anchor), the agent's inline assessment, and the
   coloured body. The header shows the agent's laconic TITLE („Neue Antragsfrist") — far more useful
   to a curator than the `@@ -1,11 +1,4 @@` line ranges, which move to the tooltip; without a title
   (not yet re-judged) it falls back to the raw @@ header. Each action applies AT ONCE (one-item
   batch, base_sig-guarded) — the diff then refetches, so the handled hunk disappears. */
function DiffHunk({ hunk, index, url, note, title, onAction, pending }: {
  hunk: { header: string; body: string[] }
  index: number
  url?: string
  note?: string | null
  title?: string | null
  onAction?: (index: number, action: HunkAction) => void
  pending?: boolean
}) {
  const highlight = url ? textFragmentUrl(url, hunk.body) : null
  const act = 'inline-flex items-center gap-1 rounded border px-2 py-0.5 text-[10px] whitespace-nowrap disabled:opacity-50'
  return (
    <div className="rounded-md bg-gray-900 overflow-hidden">
      <div className="flex items-center justify-between gap-2 px-2 py-1 bg-gray-800">
        <span
          className={title ? 'text-gray-200 text-[11px] font-medium truncate' : 'text-cyan-400 text-[10px] font-mono truncate'}
          title={hunk.header}
        >
          {title || hunk.header}
        </span>
        <div className="flex items-center gap-2 shrink-0">
          {highlight && (
            <a
              href={highlight}
              target="_blank"
              rel="noopener noreferrer"
              title="Diese Stelle im Browser öffnen und hervorheben"
              className="inline-flex items-center gap-1 rounded border border-sky-400/50 px-2 py-0.5 text-[10px] text-sky-300 hover:bg-sky-400/10 whitespace-nowrap"
            >
              <ExternalLink className="w-3 h-3" /> Ansehen
            </a>
          )}
          {onAction && (
            <>
              <button
                type="button"
                disabled={pending}
                onClick={() => onAction(index, 'ignore')}
                title="Diese wiederkehrende Änderung dauerhaft ignorieren (Regel anlegen)"
                className={`${act} border-amber-400/60 text-amber-300 hover:bg-amber-400/10`}
              >
                <EyeOff className="w-3 h-3" /> Ignorieren
              </button>
              <button
                type="button"
                disabled={pending}
                onClick={() => onAction(index, 'adopt')}
                title="Diese Änderung als neuen Anker übernehmen (nur dieser Abschnitt)"
                className={`${act} border-emerald-400/60 text-emerald-300 hover:bg-emerald-400/10`}
              >
                <CheckCircle2 className="w-3 h-3" /> Übernehmen
              </button>
            </>
          )}
        </div>
      </div>
      {note && (
        <div className="mx-2 mt-2 rounded bg-violet-500/10 px-2 py-1.5 font-sans">
          <div className="mb-0.5 flex items-center gap-1 text-[10px] font-medium uppercase tracking-wide text-violet-300/80">
            <Sparkles className="w-3 h-3" /> KI-Einschätzung
          </div>
          <p className="text-[12px] leading-relaxed text-violet-100">{note}</p>
        </div>
      )}
      <pre className="max-h-72 overflow-auto p-2 text-[11px] leading-relaxed font-mono">
        {hunk.body.map((ln, i) => {
          const cls = ln.startsWith('+') ? 'text-green-400' : ln.startsWith('-') ? 'text-red-400' : 'text-gray-400'
          return <div key={i} className={cls}>{ln || ' '}</div>
        })}
      </pre>
    </div>
  )
}

/* git-style unified diff (dark), one box per hunk: inline „KI-Einschätzung", „Ansehen", and the
   two immediate per-hunk actions (identified by index against this diff). */
function DiffView({ diff, url, onAction, pending, hunkNotes, hunkTitles }: {
  diff: string[]
  url?: string
  onAction?: (index: number, action: HunkAction) => void
  pending?: boolean
  hunkNotes?: (string | null)[]
  hunkTitles?: (string | null)[]
}) {
  if (!diff.length) return null
  return (
    <div className="mt-2 space-y-2">
      {splitHunks(diff).map((h, hi) => (
        <DiffHunk key={hi} hunk={h} index={hi} url={url} note={hunkNotes?.[hi]} title={hunkTitles?.[hi]}
          onAction={onAction} pending={pending} />
      ))}
    </div>
  )
}

/* One suppression rule shown AS A RULE (not a diff): a count/state label + an active/inert
   dot, and — on expand — the lines it is *currently* suppressing (amber), framed by its
   stable anchors (grey). Delete removes just the rule (no re-anchor). */
/* Change-triage agent category → German badge label + colour. */
const IGNORE_CATEGORY: Record<string, { label: string; cls: string }> = {
  zeitstempel: { label: 'Zeitstempel', cls: 'bg-sky-50 text-sky-700' },
  widget: { label: 'Widget', cls: 'bg-teal-50 text-teal-700' },
  navigation: { label: 'Navigation', cls: 'bg-slate-100 text-slate-600' },
  nachrichten: { label: 'Nachrichten', cls: 'bg-indigo-50 text-indigo-700' },
  querverweis: { label: 'Querverweis', cls: 'bg-purple-50 text-purple-700' },
  kosmetik: { label: 'Kosmetik', cls: 'bg-amber-50 text-amber-700' },
  sonstiges: { label: 'Sonstiges', cls: 'bg-gray-100 text-gray-600' },
}

function IgnoreRuleItem({ rule, onDelete, deleting }: {
  rule: IgnoreRule
  onDelete: () => void
  deleting?: boolean
}) {
  const [show, setShow] = useState(false)
  const active = rule.active !== false // undefined (older rows) → treat as active
  const suppressed = rule.suppressed ?? []
  const count = `${suppressed.length} Zeile(n) ignoriert`
  // Agent rules carry a laconic title; fall back to the line-count label (curator-made rules).
  const label = rule.title || (!active ? 'trifft aktuell nichts' : count)
  const cat = rule.category ? IGNORE_CATEGORY[rule.category] : undefined
  const created = rule.created_at ? new Date(rule.created_at).toLocaleDateString('de-DE') : null
  return (
    <div className="rounded border border-gray-200 bg-white px-2 py-1">
      <div className="flex items-center gap-2">
        <span
          className={`w-1.5 h-1.5 rounded-full shrink-0 ${active ? 'bg-green-400' : 'bg-gray-300'}`}
          title={active ? 'Aktiv — wird derzeit angewandt' : 'Inaktiv — trifft aktuell nichts (Kontext hat sich geändert)'}
        />
        <button
          type="button"
          onClick={() => setShow((v) => !v)}
          className={`min-w-0 flex-1 text-left truncate hover:text-gray-800 ${active ? 'text-gray-600' : 'text-gray-400'}`}
          title={rule.note ? `${rule.note} · ${count}` : 'Ignorierten Bereich anzeigen'}
        >
          {label}
        </button>
        {cat && (
          <span className={`shrink-0 rounded px-1 text-[10px] font-medium ${cat.cls}`} title="Kategorie (Triage-Agent)">
            {cat.label}
          </span>
        )}
        {rule.created_by === 'agent' && (
          <Bot
            className="shrink-0 w-3.5 h-3.5 text-violet-500"
            aria-label="Automatisch vom Triage-Agenten angelegt"
          >
            <title>Automatisch vom Triage-Agenten angelegt</title>
          </Bot>
        )}
        {created && <span className="shrink-0 text-[10px] text-gray-400">seit {created}</span>}
        <button
          type="button"
          disabled={deleting}
          onClick={onDelete}
          className="shrink-0 text-gray-400 hover:text-red-600 disabled:opacity-50"
          aria-label="Ignorieren aufheben"
          title="Ignorieren aufheben"
        >
          <Trash2 className="w-3.5 h-3.5" />
        </button>
      </div>
      {show && (
        <div className="mt-1 rounded bg-gray-900 p-2 max-h-60 overflow-auto font-mono text-[11px] leading-relaxed">
          {rule.note && (
            <div className="mb-2 rounded bg-violet-500/10 px-2 py-1.5 font-sans">
              <div className="mb-0.5 flex items-center gap-1 text-[10px] font-medium uppercase tracking-wide text-violet-300/80">
                <Sparkles className="w-3 h-3" /> KI-Einschätzung
              </div>
              <p className="text-[12px] leading-relaxed text-violet-100">{rule.note}</p>
            </div>
          )}
          <div className="text-[10px] text-gray-500 mb-1">Anker grau · aktuell ignoriert gelb</div>
          {rule.before.map((l, i) => <div key={`b${i}`} className="text-gray-500">{'  '}{l}</div>)}
          {suppressed.length
            ? suppressed.map((l, i) => <div key={`s${i}`} className="text-amber-400/90">{'~ '}{l || ' '}</div>)
            : <div className="text-gray-600 italic">{'  '}(aktuell nichts zwischen den Ankern)</div>}
          {rule.after.map((l, i) => <div key={`a${i}`} className="text-gray-500">{'  '}{l}</div>)}
        </div>
      )}
    </div>
  )
}

/* On-demand detail for one Referenz: a full-width collapsible „Offene Unterschiede" (the per-hunk
   diff, needs action), a compact accept row for PDFs, the suppression-rules list, and the
   „Übernommene Änderungen" audit trail. Renders nothing only when ALL of those are empty — note an
   adopted source is `unchanged` (the adopt cleared it), so its history must keep it rendering. */
function FreshnessDetail({ fr, programId }: { fr: SourceFreshness; programId: string }) {
  const [open, setOpen] = useState(false)
  const unignore = useUnignoreSource(programId)
  const resolve = useResolveSource(programId)
  const majorChange = useResolveMajorChange(programId)
  const apply = useApplySourceDecisions(programId)
  const rules = fr.ignore_rules ?? []
  const adopted = fr.adopted_log ?? []
  const rescraped = fr.rescrape_log ?? []
  const reissued = fr.pdf_reissued_at
  const hasDiff = fr.diff.length > 0
  const hasChange = fr.verdict !== 'unchanged'
  const hunkCount = hasDiff ? splitHunks(fr.diff).length : 0
  // Apply ONE per-hunk decision immediately (base_sig-guarded); the diff then refetches, so the
  // handled hunk disappears from the list.
  const onAction = (index: number, action: HunkAction) => {
    if (!fr.diff_sig) return
    apply.mutate({ url: fr.url, baseSig: fr.diff_sig, decisions: [{ index, action }] })
  }
  const applyErr = apply.isError
    ? ((apply.error as { response?: { status?: number } })?.response?.status === 409
      ? 'Inhalt hat sich geändert — bitte erneut prüfen.'
      : 'Aktion fehlgeschlagen')
    : null
  const err = resolve.isError ? 'Übernehmen fehlgeschlagen' : applyErr
  // Render whenever there is ANYTHING to show. Note both an adopted source and a re-issued PDF are
  // `unchanged` with (often) no rules — exactly the state that used to bail out here and hid them.
  if (!hasChange && rules.length === 0 && adopted.length === 0 && rescraped.length === 0 && !reissued) return null
  return (
    <div className="space-y-1.5 text-xs">
      {/* MAJOR change (most of the known-good content gone — redesign/hijack candidate). Frozen for a
          human decision: the old content keeps serving until approved. The diff below shows what
          changed; Genehmigen → update the description from it, Verwerfen → accept as baseline. */}
      {fr.major && (
        <div className="rounded-lg border border-amber-300 bg-amber-50 px-3 py-2">
          <div className="flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
            <div className="min-w-0 flex-1">
              <p className="font-semibold text-amber-800">Große Änderung — Prüfung erforderlich</p>
              <p className="mt-0.5 text-amber-700">
                Der Großteil des bekannten Inhalts ist verschwunden (Neugestaltung oder evtl. Hijack). Die
                Änderung wurde <b>nicht</b> automatisch übernommen — die alte Fassung bleibt aktiv, bis du entscheidest.
              </p>
              <div className="mt-2 flex items-center gap-2 flex-wrap">
                <button
                  disabled={majorChange.approve.isPending || majorChange.dismiss.isPending}
                  onClick={() => majorChange.approve.mutate()}
                  className={`${REV_BTN} bg-emerald-600 text-white shadow-sm hover:bg-emerald-700 active:bg-emerald-800 focus-visible:ring-emerald-400`}
                  title="Änderung übernehmen — die Beschreibung wird daraus aktualisiert">
                  {majorChange.approve.isPending ? <Loader2 className="w-3 h-3 animate-spin" /> : <CheckCircle2 className="w-3 h-3" />} Genehmigen
                </button>
                <button
                  disabled={majorChange.approve.isPending || majorChange.dismiss.isPending}
                  onClick={() => majorChange.dismiss.mutate()}
                  className={`${REV_BTN} border border-amber-300 text-amber-700 hover:bg-amber-100 active:bg-amber-200 focus-visible:ring-amber-400`}
                  title="Neuen Inhalt als Grundlage akzeptieren, Beschreibung unverändert lassen">
                  {majorChange.dismiss.isPending ? <Loader2 className="w-3 h-3 animate-spin" /> : <XCircle className="w-3 h-3" />} Verwerfen
                </button>
                <span className="text-[11px] text-amber-600">Bei einem Hijack: Referenz entfernen/ersetzen.</span>
              </div>
              {(majorChange.approve.isError || majorChange.dismiss.isError) && (
                <p className="mt-1 text-red-600">Aktion fehlgeschlagen.</p>
              )}
            </div>
          </div>
        </div>
      )}
      {/* HTML changes → full-width collapsible (neutral, like „Förderfähigkeits-Code") */}
      {hasDiff && (
        <div className="rounded-lg border border-gray-200 bg-gray-50">
          <button
            type="button"
            onClick={() => setOpen((v) => !v)}
            aria-expanded={open}
            className="w-full flex items-center gap-2 px-3 py-1.5 text-xs text-gray-700 hover:bg-gray-100 rounded-lg"
          >
            <GitCompare className="w-3.5 h-3.5 text-gray-500" />
            <span className="font-medium">Offene Unterschiede</span>
            <CountBadge n={hunkCount} />
            {open ? <ChevronUp className="w-4 h-4 text-gray-400 ml-auto" /> : <ChevronDown className="w-4 h-4 text-gray-400 ml-auto" />}
          </button>
          {open && (
            <div className="px-2 pb-2 border-t border-gray-200">
              <DiffView diff={fr.diff} url={fr.url} hunkNotes={fr.hunk_notes} hunkTitles={fr.hunk_titles}
                onAction={onAction} pending={apply.isPending} />
              {err && <p className="mt-1 px-1 text-red-600 text-xs">{err}</p>}
            </div>
          )}
        </div>
      )}
      {/* PDF re-issued with identical text (bytes moved, content didn't). Informational only — it
          is deliberately NOT a queue item, but we show it so the change isn't silent. */}
      {reissued && !hasChange && (
        <div className="flex items-center gap-2 rounded-lg border border-gray-200 bg-gray-50 px-3 py-1.5 text-xs text-gray-600">
          <FileText className="w-3.5 h-3.5 text-gray-400 shrink-0" />
          <span>Datei neu ausgegeben — Text unverändert ({new Date(reissued).toLocaleDateString('de-DE')})</span>
        </div>
      )}
      {/* PDF / no line diff → summary + whole-source accept */}
      {hasChange && !hasDiff && (
        <div className="flex items-center gap-2 flex-wrap rounded-lg border border-gray-200 bg-gray-50 px-3 py-1.5 text-xs">
          <GitCompare className="w-3.5 h-3.5 text-gray-500 shrink-0" />
          <span className="text-gray-700">{fr.summary || 'Datei geändert'}</span>
          {fr.method === 'pdf_bytes' && (
            <span
              className="shrink-0 rounded bg-amber-50 px-1 text-[10px] font-medium text-amber-700"
              title="Diese PDF ist nicht als Text lesbar (z. B. ein Scan) — es kann nur verglichen werden, OB sich die Datei geändert hat, nicht was."
            >
              nur Byte-Vergleich — bitte Datei selbst prüfen
            </span>
          )}
          <button
            type="button"
            disabled={resolve.isPending}
            onClick={() => resolve.mutate({ url: fr.url })}
            title="Aktuelle Version als neuen Anker übernehmen (nachdem die Beschreibung aktualisiert wurde)."
            className="ml-auto inline-flex items-center gap-1 rounded-md border border-emerald-300 px-2 py-0.5 text-emerald-700 hover:bg-emerald-50 disabled:opacity-50"
          >
            <CheckCircle2 className="w-3.5 h-3.5" /> Übernehmen
          </button>
          {err && <span className="text-red-600 basis-full">{err}</span>}
        </div>
      )}
      <IgnoreRulesSection
        rules={rules}
        deleting={unignore.isPending}
        onDelete={(ruleId) => unignore.mutate({ url: fr.url, ruleId })}
      />
      <AdoptedLog entries={adopted} />
      <RescrapeLog entries={rescraped} />
    </div>
  )
}

/* Collapsible „Ignorier-Regeln" — the standing suppression rules. Same grey shell as the other two
   sections; the per-rule active/inert dot stays (a rule, unlike a pending or adopted hunk, is a
   live thing that either catches something right now or has gone inert). */
function IgnoreRulesSection({ rules, onDelete, deleting }: {
  rules: IgnoreRule[]
  onDelete: (ruleId: string) => void
  deleting?: boolean
}) {
  const [open, setOpen] = useState(false)
  if (!rules.length) return null
  return (
    <div className="rounded-lg border border-gray-200 bg-gray-50">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="w-full flex items-center gap-2 px-3 py-1.5 text-xs text-gray-700 hover:bg-gray-100 rounded-lg"
      >
        <EyeOff className="w-3.5 h-3.5 text-gray-500" />
        <span className="font-medium">Ignorier-Regeln</span>
        <CountBadge n={rules.length} />
        {open ? <ChevronUp className="w-4 h-4 text-gray-400 ml-auto" /> : <ChevronDown className="w-4 h-4 text-gray-400 ml-auto" />}
      </button>
      {open && (
        <div className="px-2 pb-2 border-t border-gray-200 space-y-1 pt-2">
          {rules.map((r) => (
            <IgnoreRuleItem key={r.id} rule={r} deleting={deleting} onDelete={() => onDelete(r.id)} />
          ))}
        </div>
      )}
    </div>
  )
}

/* One accepted change, rendered like a diff hunk (dark box, context + coloured lines) with the
   agent/curator note in the same „KI-Einschätzung" style as „Offene Unterschiede". No „Ansehen"
   (the source has already moved on) and no actions — this is the audit trail. */
function AdoptedItem({ e }: { e: AdoptedEntry }) {
  // prefer the full hunk body (with context); fall back to before/after for older entries.
  const body = e.body?.length
    ? e.body
    : [...(e.before ?? []).map((l) => `-${l}`), ...(e.after ?? []).map((l) => `+${l}`)]
  const at = e.at ? new Date(e.at).toLocaleDateString('de-DE') : ''
  const cat = e.category ? IGNORE_CATEGORY[e.category] : undefined
  return (
    <div className="rounded-md bg-gray-900 overflow-hidden">
      <div className="flex items-center gap-2 px-2 py-1 bg-gray-800">
        {e.by === 'agent'
          ? <Bot className="shrink-0 w-3.5 h-3.5 text-violet-400" aria-label="Vom Triage-Agenten übernommen"><title>Vom Triage-Agenten übernommen</title></Bot>
          : <CheckCircle2 className="shrink-0 w-3.5 h-3.5 text-emerald-400" aria-label="Von einem Kurator übernommen"><title>Von einem Kurator übernommen</title></CheckCircle2>}
        <span className="min-w-0 flex-1 truncate text-[11px] font-medium text-gray-200">
          {e.title || 'Änderung übernommen'}
        </span>
        {cat && (
          <span className={`shrink-0 rounded px-1 text-[10px] font-medium ${cat.cls}`} title="Kategorie (Triage-Agent)">
            {cat.label}
          </span>
        )}
        {at && <span className="shrink-0 text-[10px] text-gray-500">{at}</span>}
      </div>
      {e.note && (
        <div className="mx-2 mt-2 rounded bg-violet-500/10 px-2 py-1.5 font-sans">
          <div className="mb-0.5 flex items-center gap-1 text-[10px] font-medium uppercase tracking-wide text-violet-300/80">
            <Bot className="w-3 h-3" /> KI-Einschätzung
          </div>
          <p className="text-[12px] leading-relaxed text-violet-100">{e.note}</p>
        </div>
      )}
      <pre className="max-h-72 overflow-auto p-2 text-[11px] leading-relaxed font-mono">
        {body.map((ln, i) => {
          const cls = ln.startsWith('+') ? 'text-green-400' : ln.startsWith('-') ? 'text-red-400' : 'text-gray-400'
          return <div key={i} className={cls}>{ln || ' '}</div>
        })}
      </pre>
    </div>
  )
}

/* Collapsible „Übernommene Änderungen" — the audit trail of changes accepted into the anchor, by a
   curator or the triage agent. Read-only; neutral grey shell like „Offene Unterschiede". */
function AdoptedLog({ entries }: { entries: AdoptedEntry[] }) {
  const [open, setOpen] = useState(false)
  if (!entries.length) return null
  return (
    <div className="rounded-lg border border-gray-200 bg-gray-50">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="w-full flex items-center gap-2 px-3 py-1.5 text-xs text-gray-700 hover:bg-gray-100 rounded-lg"
      >
        <CheckCircle2 className="w-3.5 h-3.5 text-gray-500" />
        <span className="font-medium">Übernommene Änderungen</span>
        <CountBadge n={entries.length} />
        {open ? <ChevronUp className="w-4 h-4 text-gray-400 ml-auto" /> : <ChevronDown className="w-4 h-4 text-gray-400 ml-auto" />}
      </button>
      {open && (
        <div className="px-2 pb-2 border-t border-gray-200 space-y-2 pt-2">
          {entries.slice().reverse().map((e, i) => <AdoptedItem key={i} e={e} />)}
        </div>
      )}
    </div>
  )
}

const RESCRAPE_OUTCOME: Record<string, { label: string; cls: string }> = {
  updated: { label: '→ Beschreibung aktualisiert', cls: 'bg-sky-500/20 text-sky-200' },
  no_change_needed: { label: 'keine Beschreibungsänderung', cls: 'bg-gray-500/25 text-gray-300' },
}

/* One „Bearbeitete Änderung": a kept hunk the rescraper resolved. Rendered like an adopted hunk, but
   with the rescraper icon + the outcome badge (which links it, conceptually, to the description
   revision it drove — visible in „Beschreibungs-Verlauf"). */
function RescrapeItem({ e }: { e: RescrapeLogEntry }) {
  const body = e.body?.length
    ? e.body
    : [...(e.before ?? []).map((l) => `-${l}`), ...(e.after ?? []).map((l) => `+${l}`)]
  const at = e.at ? new Date(e.at).toLocaleDateString('de-DE') : ''
  const oc = e.outcome ? RESCRAPE_OUTCOME[e.outcome] : undefined
  return (
    <div className="rounded-md bg-gray-900 overflow-hidden">
      <div className="flex items-center gap-2 px-2 py-1 bg-gray-800">
        <Bot className="shrink-0 w-3.5 h-3.5 text-sky-400" aria-label="Vom Rescraper bearbeitet"><title>Vom Rescraper bearbeitet</title></Bot>
        <span className="min-w-0 flex-1 truncate text-[11px] font-medium text-gray-200">{e.title || 'Änderung bearbeitet'}</span>
        {oc && <span className={`shrink-0 rounded px-1 text-[10px] font-medium ${oc.cls}`}>{oc.label}</span>}
        {at && <span className="shrink-0 text-[10px] text-gray-500">{at}</span>}
      </div>
      {e.note && (
        <div className="mx-2 mt-2 rounded bg-sky-500/10 px-2 py-1.5 font-sans">
          <div className="mb-0.5 flex items-center gap-1 text-[10px] font-medium uppercase tracking-wide text-sky-300/80">
            <Bot className="w-3 h-3" /> KI-Einschätzung
          </div>
          <p className="text-[12px] leading-relaxed text-sky-100">{e.note}</p>
        </div>
      )}
      <pre className="max-h-72 overflow-auto p-2 text-[11px] leading-relaxed font-mono">
        {body.map((ln, i) => {
          const cls = ln.startsWith('+') ? 'text-green-400' : ln.startsWith('-') ? 'text-red-400' : 'text-gray-400'
          return <div key={i} className={cls}>{ln || ' '}</div>
        })}
      </pre>
    </div>
  )
}

/* Collapsible „Bearbeitete Änderungen" — the audit trail of source changes the RESCRAPER consumed
   (kept → resolved into the description or accepted). Symmetric to „Übernommene Änderungen". */
function RescrapeLog({ entries }: { entries: RescrapeLogEntry[] }) {
  const [open, setOpen] = useState(false)
  if (!entries.length) return null
  return (
    <div className="rounded-lg border border-gray-200 bg-gray-50">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="w-full flex items-center gap-2 px-3 py-1.5 text-xs text-gray-700 hover:bg-gray-100 rounded-lg"
      >
        <Bot className="w-3.5 h-3.5 text-gray-500" />
        <span className="font-medium">Bearbeitete Änderungen</span>
        <CountBadge n={entries.length} />
        {open ? <ChevronUp className="w-4 h-4 text-gray-400 ml-auto" /> : <ChevronDown className="w-4 h-4 text-gray-400 ml-auto" />}
      </button>
      {open && (
        <div className="px-2 pb-2 border-t border-gray-200 space-y-2 pt-2">
          {entries.slice().reverse().map((e, i) => <RescrapeItem key={i} e={e} />)}
        </div>
      )}
    </div>
  )
}

/* ── Scrape budget tiers ────────────────────────────────────────── */

const TIER_OPTIONS: { value: ScrapeTier; label: string; hint: string }[] = [
  { value: 'sparsam', label: 'Sparsam', hint: 'Meist nur die Startseite, keine PDFs — günstig und schnell.' },
  { value: 'standard', label: 'Standard', hint: 'Startseite und wenige relevante Unterseiten, bei Bedarf ein PDF.' },
  { value: 'gruendlich', label: 'Gründlich', hint: 'Liest Unterseiten und bindende PDFs gründlich — stärkeres Modell.' },
]

const TIER_LABEL: Record<string, string> = {
  sparsam: 'Sparsam',
  standard: 'Standard',
  gruendlich: 'Gründlich',
}

/* ── Enqueue form ───────────────────────────────────────────────── */

interface SeedRow {
  url: string
  comment: string
}

function EnqueueForm() {
  const [seeds, setSeeds] = useState<SeedRow[]>([{ url: '', comment: '' }])
  const [tier, setTier] = useState<ScrapeTier>('standard')
  const enqueue = useEnqueueJob()
  const flash = useFlash(enqueue.isSuccess)

  const setSeed = (i: number, patch: Partial<SeedRow>) =>
    setSeeds((s) => s.map((row, idx) => (idx === i ? { ...row, ...patch } : row)))
  const addSeed = () => setSeeds((s) => [...s, { url: '', comment: '' }])
  const removeSeed = (i: number) => setSeeds((s) => s.filter((_, idx) => idx !== i))

  const validSeeds = seeds.filter((s) => s.url.trim())
  const canSubmit = validSeeds.length > 0 && !enqueue.isPending
  const activeHint = (TIER_OPTIONS.find((t) => t.value === tier) ?? TIER_OPTIONS[1]).hint

  const submit = () => {
    const provided_urls: UrlSeed[] = validSeeds.map((s) => ({
      url: s.url.trim(),
      ...(s.comment.trim() ? { comment: s.comment.trim() } : {}),
    }))
    enqueue.mutate(
      { provided_urls, dataset: DATASET, tier },
      { onSuccess: () => setSeeds([{ url: '', comment: '' }]) },
    )
  }

  return (
    <section className="card p-6">
      <h2 className="text-lg font-semibold text-gray-900 mb-1">Neuer Auftrag</h2>
      <p className="text-sm text-gray-500 mb-4">
        Ein Förderprogramm pro Auftrag. Ein Kommentar je URL ist optional und dient als Hinweis.
      </p>

      <div className="space-y-2">
        {seeds.map((seed, i) => (
          <div key={i} className="flex gap-2">
            <input
              className="input-field flex-1 min-w-0"
              value={seed.url}
              onChange={(e) => setSeed(i, { url: e.target.value })}
              placeholder="https://www.foerdergeber.de/programm/"
              aria-label="URL"
            />
            <input
              className="input-field flex-1 min-w-0"
              value={seed.comment}
              onChange={(e) => setSeed(i, { comment: e.target.value })}
              placeholder="Kommentar (optional)"
              aria-label="Kommentar"
            />
            <button
              type="button"
              onClick={() => removeSeed(i)}
              disabled={seeds.length === 1}
              className="px-2 text-gray-400 hover:text-red-600 disabled:opacity-30 disabled:cursor-not-allowed shrink-0"
              aria-label="URL entfernen"
            >
              <Trash2 className="w-4 h-4" />
            </button>
          </div>
        ))}
      </div>

      <button
        type="button"
        onClick={addSeed}
        aria-label="Weitere URL"
        title="Weitere URL"
        className="mt-2 inline-flex items-center justify-center w-10 h-10 rounded-lg border border-dashed border-gray-300 text-gray-400 hover:border-blue-400 hover:text-blue-600"
      >
        <Plus className="w-4 h-4" />
      </button>

      <div className="mt-5">
        <div className="flex items-center gap-3 flex-wrap">
          <div className="flex items-center bg-gray-100 rounded-full p-0.5" role="group" aria-label="Umfang des Auftrags">
            {TIER_OPTIONS.map((t) => (
              <button
                key={t.value}
                type="button"
                onClick={() => setTier(t.value)}
                aria-pressed={tier === t.value}
                className={`px-4 py-1.5 text-sm font-medium rounded-full transition-colors ${
                  tier === t.value ? 'bg-white text-blue-700 shadow-sm' : 'text-gray-500 hover:text-gray-800'
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
          <div className="ml-auto flex items-center gap-2">
            {flash && (
              <span className="text-green-600 animate-flash-fade" title="Auftrag gestartet — Status unter „Aufträge“">
                <CheckCircle2 className="w-5 h-5" />
              </span>
            )}
            {enqueue.isError && (
              <span className="text-red-600" title="Fehler beim Starten">
                <XCircle className="w-5 h-5" />
              </span>
            )}
            <IconButton onClick={submit} disabled={!canSubmit} label="Auftrag starten" variant="primary">
              {enqueue.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <ArrowUp className="w-5 h-5" />}
            </IconButton>
          </div>
        </div>
        <p className="mt-2 text-xs text-gray-400">{activeHint}</p>
      </div>
    </section>
  )
}

/* ── Jobs (the queue + lifecycle) ───────────────────────────────── */

const JOB_STATUS: Record<string, { label: string; cls: string }> = {
  queued: { label: 'Wartet', cls: 'bg-amber-100 text-amber-800' },
  claimed: { label: 'Läuft', cls: 'bg-blue-100 text-blue-800' },
  // 'generating' (scrape done, code/tags still running) is not a distinct
  // user-facing step — it just reads as "Läuft" until everything is ready.
  generating: { label: 'Läuft', cls: 'bg-blue-100 text-blue-800' },
  done: { label: 'Fertig', cls: 'bg-green-100 text-green-800' },
  error: { label: 'Fehler', cls: 'bg-red-100 text-red-700' },
}

const JOBS_PAGE = 5

const JOB_FILTERS: { value: string; label: string; match: (s: string) => boolean }[] = [
  { value: '', label: 'Alle', match: () => true },
  { value: 'active', label: 'Läuft', match: (s) => s === 'queued' || s === 'claimed' || s === 'generating' },
  { value: 'done', label: 'Fertig', match: (s) => s === 'done' },
  { value: 'error', label: 'Fehler', match: (s) => s === 'error' },
]

function JobsSection() {
  const { data: jobs, isLoading } = useJobsList()
  const qc = useQueryClient()
  const [page, setPage] = useState(0)
  const [filter, setFilter] = useState('')
  const activeCount = (jobs ?? []).filter(
    (j) => j.status === 'queued' || j.status === 'claimed' || j.status === 'generating',
  ).length
  const prevActive = useRef(activeCount)
  useEffect(() => {
    // A job just finished → newly staged programs likely appeared; refresh the list.
    if (activeCount < prevActive.current) qc.invalidateQueries({ queryKey: ['staging'] })
    prevActive.current = activeCount
  }, [activeCount, qc])
  useEffect(() => { setPage(0) }, [filter])

  if (isLoading || !jobs || jobs.length === 0) return null

  const matcher = (JOB_FILTERS.find((f) => f.value === filter) ?? JOB_FILTERS[0]).match
  const filtered = jobs.filter((j) => matcher(j.status))
  const maxPage = Math.max(0, Math.ceil(filtered.length / JOBS_PAGE) - 1)
  const safePage = Math.min(page, maxPage)
  const pageItems = filtered.slice(safePage * JOBS_PAGE, safePage * JOBS_PAGE + JOBS_PAGE)

  return (
    <section className="card p-6">
      <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
        <div>
          <h2 className="text-lg font-semibold text-gray-900">Aufträge</h2>
          <p className="text-sm text-gray-500">Status der laufenden und letzten Scraping-Aufträge.</p>
        </div>
        <div className="flex items-center bg-gray-100 rounded-full p-0.5" role="group">
          {JOB_FILTERS.map((f) => (
            <button
              key={f.value}
              onClick={() => setFilter(f.value)}
              className={`px-3 py-1 text-xs font-medium rounded-full transition-colors ${
                filter === f.value ? 'bg-white text-blue-700 shadow-sm' : 'text-gray-500 hover:text-gray-800'
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>
      <div className="min-h-[12rem] flex flex-col">
        {filtered.length === 0 ? (
          <div className="flex-1 flex items-center justify-center text-sm text-gray-500">Keine Aufträge.</div>
        ) : (
          <ul>
            {pageItems.map((j) => <JobRow key={j.id} job={j} />)}
          </ul>
        )}
      </div>
      <Pager page={safePage} pageSize={JOBS_PAGE} total={filtered.length} onPage={setPage} />
    </section>
  )
}

function JobRow({ job }: { job: JobItem }) {
  const st = JOB_STATUS[job.status] ?? { label: job.status, cls: 'bg-gray-100 text-gray-600' }
  const urls = job.provided_urls ?? []
  const firstUrl = urls[0]?.url ?? '(keine URL)'
  const extra = urls.length > 1 ? ` +${urls.length - 1}` : ''
  // Fixed column tracks keep every field vertically aligned across rows, so the
  // outcome + time columns never shift when content differs (status | URL | Stufe |
  // outcome | time).
  return (
    <li className="grid grid-cols-[5.5rem_minmax(0,1fr)_6rem_9rem_10rem] items-center gap-3 py-2 border-b border-gray-100 last:border-0 text-sm">
      <span className={`justify-self-start px-2 py-0.5 rounded-full text-xs font-medium inline-flex items-center gap-1 ${st.cls}`}>
        {(job.status === 'claimed' || job.status === 'generating') && <Loader2 className="w-3 h-3 animate-spin" />}
        {st.label}
      </span>
      <span className="min-w-0 truncate text-gray-700">{firstUrl}{extra}</span>
      <span className="justify-self-center w-[5.5rem] text-center px-2 py-0.5 rounded-full text-xs text-gray-600 bg-gray-100 truncate">
        {TIER_LABEL[job.tier ?? 'standard']}
      </span>
      <span className="justify-self-end min-w-0 truncate text-xs text-right">
        {job.status === 'done' && typeof job.result_count === 'number' ? (
          <span className="text-gray-400">{job.result_count} Programm(e)</span>
        ) : job.status === 'error' && job.error ? (
          <span className="text-red-600" title={job.error}>{job.error}</span>
        ) : null}
      </span>
      <span className="justify-self-end text-xs text-gray-400 whitespace-nowrap" title={absTime(job.created_at)}>
        {fullDateTime(job.created_at)}
      </span>
    </li>
  )
}

/* ── Review section ─────────────────────────────────────────────── */

const STATUS_FILTERS: { value: ReviewStatus | ''; label: string }[] = [
  { value: 'pending', label: 'Offen' },
  { value: 'approved', label: 'Freigegeben' },
  { value: 'rejected', label: 'Abgelehnt' },
  { value: '', label: 'Alle' },
]

const REVIEW_PAGE = 5

function ReviewSection({
  reviewStatus,
  onReviewStatusChange,
}: {
  reviewStatus: ReviewStatus | ''
  onReviewStatusChange: (s: ReviewStatus | '') => void
}) {
  const [expandedId, setExpandedId] = useState<string | null>(null)
  const [page, setPage] = useState(0)
  const { data: allRows, isLoading, isError } = useStagingList(reviewStatus, DATASET)
  // The jobs list is already cached (Aufträge) — reuse it to label each staged
  // program with the Auftrag it came from (matching clock time + tier).
  const { data: jobs } = useJobsList()
  const jobById = useMemo(() => {
    const m = new Map<string, JobItem>()
    ;(jobs ?? []).forEach((j) => m.set(j.id, j))
    return m
  }, [jobs])

  // Reset to the first page whenever the status filter changes.
  useEffect(() => { setPage(0) }, [reviewStatus])

  // Hide programs whose code/tag generation is still running — a program only
  // appears for review once it's fully ready (generation is invisible).
  const rows = (allRows ?? []).filter(
    (r) => r.code_status !== 'running' && r.tags_status !== 'running',
  )
  const maxPage = Math.max(0, Math.ceil(rows.length / REVIEW_PAGE) - 1)
  const safePage = Math.min(page, maxPage)
  const pageItems = rows.slice(safePage * REVIEW_PAGE, safePage * REVIEW_PAGE + REVIEW_PAGE)

  return (
    <section className="card p-6">
      <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
        <div>
          <h2 className="text-lg font-semibold text-gray-900">Eingelesene Programme</h2>
          <p className="text-sm text-gray-500">Ergebnisse der Aufträge — prüfen und freigeben.</p>
        </div>
        <div className="flex items-center bg-gray-100 rounded-full p-0.5" role="group">
          {STATUS_FILTERS.map((f) => (
            <button
              key={f.label}
              onClick={() => onReviewStatusChange(f.value)}
              className={`px-3 py-1 text-xs font-medium rounded-full transition-colors ${
                reviewStatus === f.value ? 'bg-white text-blue-700 shadow-sm' : 'text-gray-500 hover:text-gray-800'
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>

      {/* RowPad fills every page to REVIEW_PAGE rows (incl. the empty page) → fixed,
          estimate-free height; loading/empty/error message centered over it. */}
      <div className="relative">
        <ul className="space-y-2">
          {pageItems.map((row) => (
            <StagingRow
              key={row.id}
              row={row}
              job={row.job_id ? jobById.get(row.job_id) : undefined}
              expanded={expandedId === row.id}
              onToggle={() => setExpandedId((id) => (id === row.id ? null : row.id))}
            />
          ))}
          {expandedId === null && <RowPad count={REVIEW_PAGE - pageItems.length} />}
        </ul>
        {(isLoading || isError || rows.length === 0) && (
          <div className="absolute inset-0 flex items-center justify-center text-sm">
            {isLoading ? (
              <span className="inline-flex items-center gap-2 text-gray-500"><Loader2 className="w-5 h-5 animate-spin" /> Lädt…</span>
            ) : isError ? (
              <span className="text-red-700">Die Liste konnte nicht geladen werden.</span>
            ) : (
              <span className="text-gray-500">Keine Einträge.</span>
            )}
          </div>
        )}
      </div>
      <Pager page={safePage} pageSize={REVIEW_PAGE} total={rows.length} onPage={setPage} />
    </section>
  )
}

const STATUS_PILL: Record<string, string> = {
  pending: 'bg-amber-100 text-amber-800',
  approved: 'bg-green-100 text-green-800',
  rejected: 'bg-red-100 text-red-700',
}

function StagingRow({
  row,
  job,
  expanded,
  onToggle,
}: {
  row: StagingListItem
  job?: JobItem
  expanded: boolean
  onToggle: () => void
}) {
  // Tie the staged program to its Auftrag: same timestamp shown in the Aufträge tab,
  // tooltip naming the tier + seed URL. Falls back to the row's own time when the job
  // is older than the recent-jobs window.
  const jobTime = fullDateTime(job?.created_at ?? row.created_at)
  const jobTitle = job
    ? `Aus Auftrag · ${fullDateTime(job.created_at)} · ${TIER_LABEL[job.tier ?? 'standard']} · ${job.provided_urls?.[0]?.url ?? ''}`
    : absTime(row.created_at)
  return (
    <li className="border border-gray-200 rounded-lg overflow-hidden">
      <button
        onClick={onToggle}
        className={`w-full grid grid-cols-[6.5rem_minmax(0,1fr)_8rem_1rem] items-center gap-4 p-3 text-left hover:bg-gray-50 ${ROW_H}`}
        aria-expanded={expanded}
      >
        {/* individual card status on the left, mirroring the Aufträge layout */}
        <span className={`justify-self-start px-2 py-0.5 rounded-full text-xs font-medium whitespace-nowrap ${STATUS_PILL[row.review_status] || 'bg-gray-100 text-gray-600'}`}>
          {REVIEW_LABEL[row.review_status] || row.review_status}
        </span>
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="font-medium text-gray-900 truncate">{row.name}</span>
            {row.scrape_status && row.scrape_status !== 'ok' && (
              <span className="shrink-0 px-2 py-0.5 rounded-full text-xs bg-gray-100 text-gray-600">{scrapeLabel(row.scrape_status)}</span>
            )}
          </div>
          <div className="text-xs text-gray-500 truncate">{row.organization} · {row.url}</div>
        </div>
        <div className="text-right whitespace-nowrap" title={jobTitle}>
          <div className="text-[10px] uppercase tracking-wide text-gray-400">Auftrag</div>
          <div className="text-xs text-gray-500">{jobTime}</div>
        </div>
        {expanded ? <ChevronUp className="w-4 h-4 text-gray-400" /> : <ChevronDown className="w-4 h-4 text-gray-400" />}
      </button>

      {expanded && <StagingDetailPanel id={row.id} reviewStatus={row.review_status} />}
    </li>
  )
}

/* ── Detail + review controls ───────────────────────────────────── */

function StagingDetailPanel({ id, reviewStatus }: { id: string; reviewStatus: string }) {
  const { data: detail, isLoading } = useStagingDetail(id)
  const promote = usePromoteStaging()
  const reject = useRejectStaging()
  const promoted = useFlash(promote.isSuccess)

  // Editable overrides (prefilled once detail loads).
  const [name, setName] = useState('')
  const [organization, setOrganization] = useState('')
  const [description, setDescription] = useState('')
  const [themes, setThemes] = useState<string[]>([])
  const [locations, setLocations] = useState<string[]>([])
  const [sources, setSources] = useState<SourceRow[]>([])
  const [editingDesc, setEditingDesc] = useState(false)
  const [showStagingCode, setShowStagingCode] = useState(false)

  // Promotion target.
  const [targetMode, setTargetMode] = useState<'new' | 'update'>('new')
  const [target, setTarget] = useState<ProgramSearchResult | null>(null)

  const [comment, setComment] = useState('')

  // Prefill editable fields ONCE per row (keyed on id, not on every poll) so
  // background generation polling doesn't clobber the curator's in-progress edits.
  useEffect(() => {
    if (detail) {
      setName(detail.name)
      setOrganization(detail.organization)
      setDescription(detail.description || '')
      setThemes(detail.generated_themes || [])
      setLocations((detail.generated_tags?.target_region || []).map((e) => e.text).filter(Boolean))
      setSources((detail.source_meta?.sources as SourceRow[]) || [])
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail?.id])

  // Adopt generated themes + locations when tagging finishes (fires once on the
  // transition, so it won't overwrite manual edits made afterwards).
  useEffect(() => {
    if (detail?.tags_status === 'done') {
      setThemes(detail.generated_themes || [])
      setLocations((detail.generated_tags?.target_region || []).map((e) => e.text).filter(Boolean))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail?.tags_status])

  // Existing programs sharing this URL (duplicate hint inside the Ziel selector).
  // Suspected duplicates: existing programs sharing ANY reference URL with this staged
  // program (computed server-side across all references on both sides).
  const { data: dupData } = useDuplicates(id, detail?.promoted_program_id || undefined)
  const duplicates = dupData ?? []

  if (isLoading || !detail) {
    return (
      <div className="border-t border-gray-200 p-4 flex items-center gap-2 text-gray-500 text-sm">
        <Loader2 className="w-4 h-4 animate-spin" /> Details werden geladen…
      </div>
    )
  }

  const alreadyReviewed = reviewStatus !== 'pending'

  const buildOverrides = (): PromoteRequest['overrides'] => {
    const o: NonNullable<PromoteRequest['overrides']> = {}
    if (name !== detail.name) o.name = name
    if (organization !== detail.organization) o.organization = organization
    if (description !== (detail.description || '')) o.description = description
    const themesNow = [...themes].sort().join('|')
    const themesWas = [...(detail.generated_themes || [])].sort().join('|')
    if (themesNow !== themesWas) o.themes = themes
    // references (sources) and the review comment both live in source_meta
    const sourcesChanged = JSON.stringify(sources) !== JSON.stringify((detail.source_meta?.sources as SourceRow[]) || [])
    const trimmedComment = comment.trim()
    if (sourcesChanged || trimmedComment) {
      const sm: Record<string, unknown> = { ...(detail.source_meta || {}) }
      if (sourcesChanged) sm.sources = sources
      if (trimmedComment) sm.review_comment = trimmedComment
      o.source_meta = sm as NonNullable<PromoteRequest['overrides']>['source_meta']
    }
    // url is the main reference (sources[0]) — no separate field. Only re-derive it
    // when the references changed, so an untouched (pre-migration) row keeps its url.
    if (sourcesChanged) {
      const mainUrl = sources[0]?.url ?? detail.url
      if (mainUrl !== detail.url) o.url = mainUrl
    }
    const locWas = (detail.generated_tags?.target_region || []).map((e) => e.text).filter(Boolean)
    if ([...locations].sort().join('|') !== [...locWas].sort().join('|')) {
      o.tags = {
        ...(detail.generated_tags || {}),
        target_region: locations.map((text) => ({ text, confidence: 1, start: -1, end: -1 })),
      } as NonNullable<PromoteRequest['overrides']>['tags']
    }
    return Object.keys(o).length ? o : undefined
  }

  const doPromote = () => {
    promote.mutate({
      staging_id: id,
      promotion_target: targetMode === 'update' ? target?.id ?? null : null,
      overrides: buildOverrides(),
    })
  }

  const doReject = () => {
    reject.mutate({ staging_id: id, reason: comment.trim() || undefined })
  }

  const meta = detail.source_meta
  const canPromote = !alreadyReviewed && !promote.isPending && (targetMode === 'new' || !!target)

  const hasCode = detail.code_status === 'error' || !!detail.generated_code

  const card = 'bg-white rounded-lg border border-gray-200 p-4 space-y-4'

  return (
    <div className="border-t border-gray-200 bg-gray-50/40 p-4 space-y-4">
      {/* Ziel first — decide new-vs-update up front (pending only) */}
      {!alreadyReviewed && (
        <div className={card}>
          <PromotionTarget
            mode={targetMode}
            onModeChange={setTargetMode}
            target={target}
            onPick={setTarget}
            duplicates={duplicates}
          />
        </div>
      )}

      {/* Programm — the descriptive content under review */}
      <div className={card}>
        <div className="grid sm:grid-cols-2 gap-3">
          <Field label="Name"><input className="input-field" value={name} onChange={(e) => setName(e.target.value)} disabled={alreadyReviewed} /></Field>
          <Field label="Organisation"><input className="input-field" value={organization} onChange={(e) => setOrganization(e.target.value)} disabled={alreadyReviewed} /></Field>
        </div>

        <div>
          <div className="flex items-center justify-between mb-1">
            <span className="text-xs font-medium text-gray-600">Beschreibung</span>
            {!alreadyReviewed && <MarkdownModeToggle editing={editingDesc} onChange={setEditingDesc} />}
          </div>
          {editingDesc ? (
            <textarea className="input-field font-mono text-xs h-64" value={description} onChange={(e) => setDescription(e.target.value)} />
          ) : (
            <div className="bg-gray-50 rounded-lg border border-gray-200 p-4 max-h-80 overflow-auto">
              <Markdown>{description || '_(keine Beschreibung)_'}</Markdown>
            </div>
          )}
        </div>

        {alreadyReviewed
          ? <References heading="Referenzen" items={meta?.sources ?? []} />
          : <ReferencesEditor value={sources} onChange={setSources} />}
      </div>

      {/* Generiert — auto-derived eligibility code + tags */}
      {(hasCode || !alreadyReviewed) && (
        <div className={card}>
          {detail.code_status === 'error' ? (
            <p className="text-xs text-red-700">Code konnte nicht erzeugt werden: {detail.code_error}</p>
          ) : detail.generated_code ? (
            <div className="bg-gray-50 rounded-lg border border-gray-200">
              <button
                type="button"
                onClick={() => setShowStagingCode((v) => !v)}
                className="w-full flex items-center gap-2 px-4 py-2.5 text-sm text-gray-700 hover:bg-gray-100 rounded-lg"
                aria-expanded={showStagingCode}
              >
                <Code2 className="w-4 h-4 text-gray-500" />
                <span className="font-medium">Förderfähigkeits-Code</span>
                {showStagingCode ? <ChevronUp className="w-4 h-4 text-gray-400 ml-auto" /> : <ChevronDown className="w-4 h-4 text-gray-400 ml-auto" />}
              </button>
              {showStagingCode && <CodeBlock code={detail.generated_code} className="px-4 pb-4 pt-3 max-h-80 border-t border-gray-200" />}
            </div>
          ) : null}
          {!alreadyReviewed && (
            <>
              <ThemeEditor value={themes} onChange={setThemes} />
              <LocationTagsEditor value={locations} onChange={setLocations} />
            </>
          )}
        </div>
      )}

      {/* Hinweise — extraction notes */}
      <MetaNotes meta={meta} />

      {/* Action — confirm/reject (pending) or status (reviewed) */}
      {alreadyReviewed ? (
        <div className="text-sm text-gray-600 pt-1">
          {reviewStatus === 'approved' ? (
            <span className="inline-flex items-center gap-1 text-green-700"><CheckCircle2 className="w-4 h-4" /> Freigegeben → Programm {detail.promoted_program_id?.slice(0, 8)}…</span>
          ) : (
            <span className="inline-flex items-center gap-1 text-red-700"><XCircle className="w-4 h-4" /> Abgelehnt</span>
          )}
        </div>
      ) : (
        <div className="flex items-end gap-3 pt-1">
          <Field label="Kommentar (optional)" className="flex-1">
            <input className="input-field" value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Notiz zur Freigabe oder Ablehnung" />
          </Field>
          <IconButton onClick={doReject} disabled={reject.isPending} label="Ablehnen" variant="danger">
            {reject.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <XCircle className="w-5 h-5" />}
          </IconButton>
          <IconButton onClick={doPromote} disabled={!canPromote} label={targetMode === 'new' ? 'Übernehmen' : 'Aktualisieren'} variant="primary">
            {promote.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <CheckCircle2 className="w-5 h-5" />}
          </IconButton>
        </div>
      )}
      {(promoted || promote.isError || reject.isError) && (
        <div className="flex items-center gap-2 pt-1">
          {promoted && promote.data && (
            <span className="text-green-600 animate-flash-fade" title={`Übernommen → ${ACTION_LABEL[promote.data.action] || promote.data.action} (${promote.data.program_id.slice(0, 8)}…)`}>
              <CheckCircle2 className="w-5 h-5" />
            </span>
          )}
          {promote.isError && (
            <span className="text-red-600" title={`Übernehmen fehlgeschlagen: ${errMsg(promote.error)}`}>
              <XCircle className="w-5 h-5" />
            </span>
          )}
          {reject.isError && (
            <span className="text-red-600" title={`Ablehnen fehlgeschlagen: ${errMsg(reject.error)}`}>
              <XCircle className="w-5 h-5" />
            </span>
          )}
        </div>
      )}
    </div>
  )
}

/* Promotion target: new vs update-by-search, with an optional duplicate hint. */
function PromotionTarget({
  mode,
  onModeChange,
  target,
  onPick,
  duplicates = [],
}: {
  mode: 'new' | 'update'
  onModeChange: (m: 'new' | 'update') => void
  target: ProgramSearchResult | null
  onPick: (p: ProgramSearchResult | null) => void
  duplicates?: DuplicateProgram[]
}) {
  const inspectDuplicate = useContext(InspectDuplicateContext)
  const [q, setQ] = useState('')
  const [results, setResults] = useState<ProgramSearchResult[]>([])
  const [searching, setSearching] = useState(false)

  // Type-ahead: debounce the query and search as the curator types (no button).
  useEffect(() => {
    const query = q.trim()
    if (!query) {
      setResults([])
      setSearching(false)
      return
    }
    setSearching(true)
    const t = setTimeout(async () => {
      try {
        setResults(await api.searchPrograms(query, DATASET, 10))
      } catch {
        setResults([])
      } finally {
        setSearching(false)
      }
    }, 300)
    return () => clearTimeout(t)
  }, [q])

  const seg = (active: boolean) =>
    `flex-1 px-3 py-1.5 text-sm rounded-md transition-colors ${active ? 'bg-white shadow-sm text-blue-700 font-medium' : 'text-gray-500 hover:text-gray-800'}`

  return (
    <div>
      {/* Suspected-duplicate note: yellow border only, light-grey inside, neutral text.
          Each candidate is its own card so its Aktualisieren button is clearly tied to it.
          Hidden once a target is picked. */}
      {duplicates.length > 0 && !target && (
        <div className="rounded-lg border border-amber-400 bg-gray-50 px-3 py-3 mb-3">
          <p className="text-sm text-gray-600 text-center mb-2.5">Möglicherweise bereits vorhanden</p>
          <ul className="space-y-2">
            {duplicates.map((d) => (
              <li key={d.id} className="flex items-center justify-between gap-3 rounded-lg border border-gray-200 bg-white px-3 py-2">
                <button
                  type="button"
                  onClick={() => inspectDuplicate(d.name)}
                  className="min-w-0 truncate text-left text-sm hover:underline"
                >
                  <span className="font-medium text-gray-800">{d.name || d.url}</span>
                  {d.organization && <span className="text-gray-500"> · {d.organization}</span>}
                </button>
                <button
                  type="button"
                  onClick={() => { onModeChange('update'); onPick({ id: d.id, name: d.name, organization: d.organization }) }}
                  className="shrink-0 py-1 px-3 rounded-full text-xs font-medium border border-gray-300 text-gray-700 bg-white hover:border-blue-400 hover:text-blue-700"
                >
                  Aktualisieren
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="flex items-center bg-gray-100 rounded-lg p-0.5 mb-2 w-full" role="group" aria-label="Ziel auswählen">
        <button type="button" onClick={() => onModeChange('new')} className={seg(mode === 'new')} aria-pressed={mode === 'new'}>
          Neues Programm
        </button>
        <button type="button" onClick={() => onModeChange('update')} className={seg(mode === 'update')} aria-pressed={mode === 'update'}>
          Bestehendes aktualisieren
        </button>
      </div>

      {mode === 'update' && (
        <div>
          {target ? (
            /* Selected target styled like a compact Bestehende card (name + org, no timestamps) */
            <div className="flex items-center gap-3 rounded-lg border border-gray-200 bg-white p-3">
              <div className="min-w-0 flex-1">
                <div className="font-medium text-gray-900 truncate">{target.name}</div>
                {target.organization && <div className="text-xs text-gray-500 truncate">{target.organization}</div>}
              </div>
              <button onClick={() => onPick(null)} className="shrink-0 text-gray-400 hover:text-red-600" aria-label="Auswahl entfernen"><XCircle className="w-5 h-5" /></button>
            </div>
          ) : (
            <div className="relative">
              <Search className="w-4 h-4 text-gray-400 absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                className="input-field w-full pl-9 pr-9"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder="Programm nach Name suchen…"
                autoFocus
              />
              {searching && <Loader2 className="w-4 h-4 animate-spin text-gray-400 absolute right-3 top-1/2 -translate-y-1/2" />}
              {results.length > 0 && (
                <ul className="absolute z-10 mt-1 w-full border border-gray-200 rounded-lg divide-y max-h-48 overflow-auto bg-white shadow-lg">
                  {results.map((r) => (
                    <li key={r.id}>
                      <button onClick={() => { onPick(r); setResults([]); setQ('') }} className="w-full text-left px-3 py-2 text-sm hover:bg-gray-50">
                        <span className="font-medium text-gray-900">{r.name}</span>
                        {r.organization && <span className="text-gray-500"> · {r.organization}</span>}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

/* Icon-only action button (tooltip + aria-label), mirroring the main app's
   compact, label-less button style. */
function IconButton({ onClick, disabled, label, variant = 'default', children }: {
  onClick: () => void
  disabled?: boolean
  label: string
  variant?: 'primary' | 'danger' | 'default'
  children: React.ReactNode
}) {
  const styles = {
    primary: 'bg-blue-600 text-white hover:bg-blue-700',
    danger: 'border border-red-300 text-red-600 hover:bg-red-50',
    default: 'border border-gray-300 text-gray-600 hover:bg-gray-50',
  }[variant]
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      title={label}
      aria-label={label}
      className={`w-9 h-9 inline-flex items-center justify-center rounded-full disabled:opacity-40 disabled:cursor-not-allowed transition-colors ${styles}`}
    >
      {children}
    </button>
  )
}

/* Extraction hints: notes + split-uncertain flag. */
function MetaNotes({ meta }: { meta?: StagingDetail['source_meta'] }) {
  if (!meta?.notes) return null
  // The scraper's process log for the reviewer (what was used/discarded, pitfalls,
  // split uncertainty, why gave-up). Now a required field on every scraped program.
  return (
    <div className="text-xs text-gray-500 space-y-1">
      <div><span className="font-medium text-gray-600">Notizen: </span>{meta.notes}</div>
    </div>
  )
}

/* ── Existing programs (browse / edit / delete) ─────────────────── */

const PROGRAMS_PAGE = 10

function ProgramsSection({ query, onQueryChange, sectionRef }: {
  query: string
  onQueryChange: (q: string) => void
  sectionRef: React.RefObject<HTMLElement>
}) {
  const [q, setQ] = useState('')
  const [page, setPage] = useState(0)
  const [expandedId, setExpandedId] = useState<string | null>(null)

  const [flag, setFlag] = useState<'all' | 'obsolete' | 'unreachable' | 'unverifiable' | 'review' | 'approval' | 'hidden'>('all')
  const [sort, setSort] = useState<'name' | 'checked' | 'updated' | 'created'>('name')

  // Debounce the (externally-controlled) search box; reset paging on change.
  useEffect(() => {
    const t = setTimeout(() => {
      setQ(query.trim())
      setPage(0)
    }, 350)
    return () => clearTimeout(t)
  }, [query])

  // Reset paging when the freshness filter or sort changes.
  useEffect(() => { setPage(0) }, [flag, sort])

  const { data, isLoading, isError, isFetching } = useProgramsList({
    dataset: DATASET,
    q: q || undefined,
    limit: PROGRAMS_PAGE,
    offset: page * PROGRAMS_PAGE,
    obsolete: flag === 'obsolete' || undefined,
    unreachable: flag === 'unreachable' || undefined,
    unverifiable: flag === 'unverifiable' || undefined,
    needs_review: flag === 'review' || undefined,
    needs_approval: flag === 'approval' || undefined,
    // omitted unless the filter is active → the list shows hidden AND visible by default
    hidden: flag === 'hidden' || undefined,
    sort,
  })
  const items = data?.items ?? []
  const total = data?.total ?? 0

  return (
    <section ref={sectionRef} className="card p-6 scroll-mt-4">
      <div className="flex items-center justify-between gap-3 mb-4 flex-wrap">
        <div>
          <h2 className="text-lg font-semibold text-gray-900">Bestehende Programme</h2>
          <p className="text-sm text-gray-500">Veröffentlichte Programme in der Datenbank.</p>
        </div>
        <div className="flex items-center gap-3 w-full sm:w-auto">
          <div className="relative flex-1 sm:w-56">
            <Search className="w-4 h-4 text-gray-400 absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              className="input-field pl-9 pr-9 w-full"
              value={query}
              onChange={(e) => onQueryChange(e.target.value)}
              placeholder="Nach Name suchen…"
              aria-label="Programme suchen"
            />
            {isFetching && <Loader2 className="w-4 h-4 animate-spin text-gray-400 absolute right-3 top-1/2 -translate-y-1/2" />}
          </div>
          {/* Sort — curator picks the order (all program-level, so unambiguous). */}
          <div className="relative shrink-0">
            <ArrowDownUp className="w-3.5 h-3.5 text-gray-400 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
            <select
              value={sort}
              onChange={(e) => setSort(e.target.value as typeof sort)}
              aria-label="Sortierung"
              className="input-field pl-8 pr-7 py-1 text-xs appearance-none cursor-pointer"
            >
              <option value="name">Name (A–Z)</option>
              <option value="checked">Zuletzt geprüft</option>
              <option value="updated">Zuletzt bearbeitet</option>
              <option value="created">Erstellt</option>
            </select>
            <ChevronDown className="w-3.5 h-3.5 text-gray-400 absolute right-2 top-1/2 -translate-y-1/2 pointer-events-none" />
          </div>
          <div className="flex items-center bg-gray-100 rounded-full p-0.5 shrink-0" role="group" aria-label="Frische-Filter">
            {([
              { value: 'all', label: 'Alle', tone: 'blue' },
              { value: 'obsolete', label: 'Veraltet', tone: 'blue' },
              { value: 'unreachable', label: 'Offline', tone: 'blue' },
              { value: 'unverifiable', label: 'Manuell', tone: 'blue' },
              { value: 'review', label: 'Ungeprüft', tone: 'blue' },
              // not in search, but still stored + monitored (scraper needs_human / gave-up)
              { value: 'hidden', label: 'Ausgeblendet', tone: 'blue' },
              // action-required (the human gate) — amber, set apart from the routine filters
              { value: 'approval', label: 'Handlungsbedarf', tone: 'amber' },
            ] as const).map((f) => (
              <button
                key={f.value}
                type="button"
                onClick={() => setFlag(f.value)}
                className={`px-3 py-1 text-xs font-medium rounded-full transition-colors whitespace-nowrap ${
                  flag === f.value
                    ? f.tone === 'amber' ? 'bg-white text-amber-700 shadow-sm' : 'bg-white text-blue-700 shadow-sm'
                    : f.tone === 'amber' ? 'text-amber-600 hover:text-amber-800' : 'text-gray-500 hover:text-gray-800'
                }`}
              >
                {f.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* RowPad fills every page to exactly PROGRAMS_PAGE rows (incl. the empty page),
          so the section height is estimate-free and never jumps; the loading/empty/error
          message is centered over that fixed-height area. */}
      <div className="relative">
        <ul className="space-y-2">
          {items.map((p) => (
            <ProgramRow
              key={p.id}
              row={p}
              expanded={expandedId === p.id}
              onToggle={() => setExpandedId((id) => (id === p.id ? null : p.id))}
              onDeleted={() => setExpandedId(null)}
            />
          ))}
          {expandedId === null && <RowPad count={PROGRAMS_PAGE - items.length} />}
        </ul>
        {(isLoading || isError || items.length === 0) && (
          <div className="absolute inset-0 flex items-center justify-center text-sm">
            {isLoading ? (
              <span className="inline-flex items-center gap-2 text-gray-500"><Loader2 className="w-5 h-5 animate-spin" /> Lädt…</span>
            ) : isError ? (
              <span className="text-red-700">Die Programme konnten nicht geladen werden.</span>
            ) : (
              <span className="text-gray-500">Keine Programme gefunden.</span>
            )}
          </div>
        )}
      </div>
      <Pager page={page} pageSize={PROGRAMS_PAGE} total={total} onPage={setPage} />
    </section>
  )
}

/* A small origin glyph + a fallback title (used only when the entry has no explicit title — the
   agent always sets one; curator/baseline/revert rows fall back to these). */
function revisionMeta(r: Revision): { icon: JSX.Element; fallbackTitle: string } {
  if (r.origin === 'rescraper')
    return { icon: <Bot className="w-4 h-4 text-blue-600" />, fallbackTitle: 'Rescraper-Änderung' }
  if (r.origin === 'curator') return { icon: <Pencil className="w-4 h-4 text-gray-600" />, fallbackTitle: 'Kurator-Bearbeitung' }
  if (r.origin === 'revert') return { icon: <RotateCcw className="w-4 h-4 text-purple-600" />, fallbackTitle: 'Wiederhergestellt' }
  if (r.origin === 'baseline') return { icon: <FileText className="w-4 h-4 text-gray-400" />, fallbackTitle: 'Ausgangsversion' }
  return { icon: <FileText className="w-4 h-4 text-gray-500" />, fallbackTitle: 'Erstellt' }
}

/* A description diff rendered as Markdown blocks: added content on a green marker, removed content
   on a red marker + struck through. Line-granular, so each block stays valid Markdown. */
function DescriptionDiff({ segments }: { segments: DescriptionDiffSegment[] }) {
  return (
    <div className="space-y-1">
      {segments.map((s, i) =>
        s.op === 'equal' ? (
          <div key={i} className="opacity-50"><Markdown>{s.text}</Markdown></div>
        ) : s.op === 'insert' ? (
          <div key={i} className="rounded bg-green-100/70 px-2"><Markdown>{s.text}</Markdown></div>
        ) : (
          <div key={i} className="rounded bg-red-100/70 px-2 line-through decoration-red-400/70"><Markdown>{s.text}</Markdown></div>
        ),
      )}
    </div>
  )
}

/* One revision in the „Beschreibungs-Verlauf" timeline: title + origin + note, an expandable view
   (the green/red diff vs the previous version, or the full text for the first), and — for a
   description-bearing version — restore. The no-op audit rows (no_change_needed / needs_human) just
   show the agent's title + note. */
/* A readable name for a reference from its URL when no title is stored (removed refs on old data):
   the last meaningful path segment, else the host. */
function urlLabel(url: string): string {
  try {
    const u = new URL(url)
    const seg = u.pathname.split('/').filter(Boolean).pop()
    return decodeURIComponent(seg || u.hostname)
  } catch {
    return url
  }
}

/* The program's reference list AT a revision, shown like a diff: each ref is named (title, full URL
   on hover), marked with a grey dot (unchanged) / green + (added) / red − (removed), and carries an
   „öffnen" link. Added and removed refs also carry a per-item undo arrow, so the curator can revert
   just that one reference (drop an addition / restore a removal) without touching the rest. */
function ReferenceChanges({ snapshot, changes, onRevertItem, revertPending }: {
  snapshot?: Revision['sources_snapshot']
  changes?: Revision['source_changes']
  onRevertItem?: (url: string) => void
  revertPending?: boolean
}) {
  if (!changes) return null
  const added = new Set(changes.added ?? [])
  const replacedNew = new Set((changes.replaced ?? []).map((r) => r.new_url ?? ''))
  const refs = changes.refs ?? {}
  type Row = { url: string; title: string; status: 'unchanged' | 'added' | 'removed' }
  const nameOf = (url: string, stored?: string) => stored || refs[url]?.title || urlLabel(url)
  const rows: Row[] = []
  for (const s of snapshot ?? []) {
    const url = s.url ?? ''
    if (!url) continue
    rows.push({ url, title: nameOf(url, s.title), status: added.has(url) || replacedNew.has(url) ? 'added' : 'unchanged' })
  }
  for (const u of changes.removed ?? []) rows.push({ url: u, title: nameOf(u), status: 'removed' })
  for (const r of changes.replaced ?? []) if (r.old_url) rows.push({ url: r.old_url, title: nameOf(r.old_url), status: 'removed' })
  if (rows.length === 0) return null

  const S: Record<Row['status'], { icon: JSX.Element; name: string; undo?: string }> = {
    unchanged: { icon: <span className="w-1.5 h-1.5 rounded-full bg-gray-400" aria-hidden />, name: 'text-gray-700' },
    added: { icon: <Plus className="w-3.5 h-3.5 text-green-600" aria-hidden />, name: 'text-green-700', undo: 'Hinzufügen rückgängig machen' },
    removed: { icon: <Minus className="w-3.5 h-3.5 text-red-500" aria-hidden />, name: 'text-red-600 line-through', undo: 'Referenz wiederherstellen' },
  }
  return (
    <div className="mt-1.5 rounded-md border border-gray-200 bg-white divide-y divide-gray-100 overflow-hidden">
      {rows.map((row, i) => {
        const st = S[row.status]
        return (
          <div key={i} className="flex items-center gap-2.5 px-2.5 py-1.5">
            <span className="w-4 flex justify-center shrink-0" aria-hidden>{st.icon}</span>
            <div className="min-w-0 flex-1 leading-tight">
              <div className={`truncate text-[11px] font-medium ${st.name}`} title={row.title}>{row.title}</div>
              <div className="truncate text-[10px] text-gray-400" title={row.url}>{row.url}</div>
            </div>
            <a
              href={row.url || undefined}
              target="_blank"
              rel="noopener noreferrer"
              className={`shrink-0 rounded p-1 text-gray-400 hover:text-blue-600 hover:bg-blue-50 transition-colors ${row.url ? '' : 'pointer-events-none opacity-40'}`}
              aria-label="Referenz öffnen"
              title="Referenz öffnen"
            >
              <ExternalLink className="w-3.5 h-3.5" />
            </a>
            {st.undo && onRevertItem ? (
              <button
                type="button"
                disabled={revertPending}
                onClick={() => onRevertItem(row.url)}
                className="shrink-0 rounded p-1 text-gray-400 hover:text-amber-700 hover:bg-amber-50 transition-colors disabled:opacity-40 disabled:cursor-not-allowed focus:outline-none focus-visible:ring-2 focus-visible:ring-amber-400"
                aria-label={st.undo}
                title={st.undo}
              >
                <Undo2 className="w-3.5 h-3.5" />
              </button>
            ) : (
              <span className="w-[22px] shrink-0" aria-hidden />
            )}
          </div>
        )
      })}
    </div>
  )
}

const REV_BTN = 'inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium transition-all duration-150 focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-1 active:scale-[.97] disabled:opacity-50 disabled:cursor-not-allowed'

function RevisionRow({ r, shown, onToggle, onRevertItem, revertPending, onReview, reviewPending }: {
  r: Revision
  shown: boolean
  onToggle: () => void
  onRevertItem: (kind: 'description' | 'source', url?: string) => void
  revertPending: boolean
  onReview: () => void
  reviewPending: boolean
}) {
  const meta = revisionMeta(r)
  const hasDesc = r.description != null
  const hasDiff = !!(r.description_diff && r.description_diff.length)
  const sc = r.source_changes
  const hasSourceChanges = !!(sc && ((sc.added?.length ?? 0) || (sc.removed?.length ?? 0) || (sc.replaced?.length ?? 0)))
  const needsReview = r.origin === 'rescraper' && !r.reviewed_at
  const displayTitle = r.title || meta.fallbackTitle
  return (
    <li className="px-4 py-3">
      <div className="flex items-start gap-2">
        {/* leading review marker — reserved column (empty when reviewed) so the icon + text stay
            aligned across every row whether or not the amber „ungeprüft" dot is present */}
        <span className="w-2 shrink-0 flex justify-center mt-[7px]">
          {needsReview && <span className="w-2 h-2 rounded-full bg-amber-400" title="ungeprüft — bitte bestätigen" />}
        </span>
        <span className="mt-0.5 shrink-0" title={displayTitle}>{meta.icon}</span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="text-sm font-medium text-gray-800">{displayTitle}</span>
            <span className="text-xs text-gray-400" title={absTime(r.created_at)}>{timeAgo(r.created_at)}</span>
          </div>
          {r.notes && <p className="text-xs text-gray-600 mt-0.5">{r.notes}</p>}
          {hasSourceChanges && (
            <ReferenceChanges snapshot={r.sources_snapshot} changes={sc}
              onRevertItem={(url) => onRevertItem('source', url)} revertPending={revertPending} />
          )}
          <div className="mt-2 flex items-center gap-2 flex-wrap">
            {(hasDesc || hasDiff) && (
              <button className={`${REV_BTN} text-blue-600 hover:bg-blue-50 hover:text-blue-700 focus-visible:ring-blue-400`} onClick={onToggle}>
                <FileText className="w-3 h-3" /> {shown ? 'Ausblenden' : hasDiff ? 'Änderungen ansehen' : 'Beschreibung ansehen'}
              </button>
            )}
            {/* revert only the description change (a source change is reverted per-reference above) */}
            {hasDiff && (
              <button disabled={revertPending} onClick={() => onRevertItem('description')}
                className={`${REV_BTN} border border-gray-300 text-gray-600 hover:bg-amber-50 hover:text-amber-700 hover:border-amber-300 active:bg-amber-100 focus-visible:ring-amber-400`}
                title="Beschreibung auf die vorige Version zurücksetzen">
                {revertPending ? <Loader2 className="w-3 h-3 animate-spin" /> : <Undo2 className="w-3 h-3" />} Beschreibung zurücksetzen
              </button>
            )}
            {needsReview && (
              <button disabled={reviewPending} onClick={onReview}
                className={`${REV_BTN} border border-emerald-300 text-emerald-700 hover:bg-emerald-50 active:bg-emerald-100 focus-visible:ring-emerald-400`}>
                {reviewPending ? <Loader2 className="w-3 h-3 animate-spin" /> : <CheckCircle2 className="w-3 h-3" />} Bestätigen
              </button>
            )}
          </div>
          {shown && (hasDiff || hasDesc) && (
            <div className="mt-2 bg-gray-50 rounded-lg border border-gray-200 p-3 max-h-72 overflow-auto">
              {hasDiff ? <DescriptionDiff segments={r.description_diff!} /> : <Markdown>{r.description || ''}</Markdown>}
            </div>
          )}
        </div>
      </div>
    </li>
  )
}

/* Collapsible „Beschreibungs-Verlauf" — the description revision history: rescraper updates,
   curator edits, reverts, and the no-op audit rows. Renders nothing when there is no history. */
/* Header badge: total revisions in grey, and — when some agent changes are still unreviewed — the
   pending count fused on as a yellow segment, so „1/1" reads at a glance as one-of-one pending. */
function RevisionCountBadge({ total, pending }: { total: number; pending: number }) {
  if (pending <= 0) return <CountBadge n={total} />
  return (
    <span className="inline-flex items-stretch h-5 rounded-full overflow-hidden text-[10px] font-semibold leading-none"
      title={`${pending} von ${total} Änderung(en) noch nicht bestätigt`}>
      <span className="flex items-center px-1.5 bg-amber-400 text-white">{pending}</span>
      <span className="flex items-center px-1.5 bg-gray-200 text-gray-600">{total}</span>
    </span>
  )
}

function RevisionHistory({ programId }: { programId: string }) {
  const { data: revisions } = useRevisions(programId)
  const revertItem = useRevertRevisionItem(programId)
  const confirmRev = useConfirmRevision(programId)
  const [open, setOpen] = useState(false)
  const [shownId, setShownId] = useState<string | null>(null)

  const rows = revisions ?? []
  if (rows.length === 0) return null
  const unreviewed = rows.filter((r) => r.origin === 'rescraper' && !r.reviewed_at).length

  return (
    <div className="bg-gray-50 rounded-lg border border-gray-200">
      <button type="button" onClick={() => setOpen((v) => !v)}
        className="w-full flex items-center gap-2 px-4 py-2.5 text-sm text-gray-700 hover:bg-gray-100 rounded-lg transition-colors" aria-expanded={open}>
        <History className="w-4 h-4 text-gray-500" />
        <span className="font-medium">Änderungsverlauf</span>
        <RevisionCountBadge total={rows.length} pending={unreviewed} />
        {open ? <ChevronUp className="w-4 h-4 text-gray-400 ml-auto" /> : <ChevronDown className="w-4 h-4 text-gray-400 ml-auto" />}
      </button>
      {open && (
        <ul className="border-t border-gray-200 divide-y divide-gray-100">
          {rows.map((r) => (
            <RevisionRow key={r.id} r={r}
              shown={shownId === r.id}
              onToggle={() => setShownId((cur) => (cur === r.id ? null : r.id))}
              onRevertItem={(kind, url) => revertItem.mutate({ revisionId: r.id, kind, url })}
              revertPending={revertItem.isPending}
              onReview={() => confirmRev.mutate(r.id)} reviewPending={confirmRev.isPending}
            />
          ))}
        </ul>
      )}
      {revertItem.isError && <p className="px-4 py-2 text-xs text-red-600">Zurücksetzen fehlgeschlagen.</p>}
    </div>
  )
}

function ProgramRow({
  row,
  expanded,
  onToggle,
  onDeleted,
}: {
  row: ProgramListItem
  expanded: boolean
  onToggle: () => void
  onDeleted: () => void
}) {
  const edited = wasEdited(row.created_at, row.updated_at)
  const badge = programBadge(row)
  return (
    <li className="border border-gray-200 rounded-lg overflow-hidden">
      <button
        onClick={onToggle}
        className={`w-full grid grid-cols-[6.5rem_minmax(0,1fr)_8rem_8rem_1rem] items-center gap-4 p-3 text-left hover:bg-gray-50 ${ROW_H}`}
        aria-expanded={expanded}
      >
        {/* Freshness status on the left, mirroring Eingelesene Programme */}
        <span
          className={`justify-self-start px-2 py-0.5 rounded-full text-xs font-medium whitespace-nowrap ${badge.cls}`}
          title={badge.title}
        >
          {badge.label}
        </span>

        {/* Name + organisation (no URL in the compact row) */}
        <div className="min-w-0">
          <span className="font-medium text-gray-900 truncate flex items-center gap-1.5">
            {/* the freshness badge slot is taken, so visibility rides next to the name */}
            {row.hidden && (
              <span
                className="shrink-0 text-gray-400 flex"
                title="Ausgeblendet — nicht in der Suche, aber gespeichert und weiter überwacht."
              >
                <EyeOff className="w-3.5 h-3.5" aria-label="Ausgeblendet" />
              </span>
            )}
            <span className="truncate">{row.name}</span>
          </span>
          <span className="text-xs text-gray-500 truncate block">{row.organization}</span>
        </div>

        {/* last checked + created/modified — details (per-reference grids) are in the card */}
        <div className="text-right whitespace-nowrap" title={row.source_checked_at ? `Zuletzt geprüft: ${absTime(row.source_checked_at)}` : undefined}>
          <div className="text-[10px] uppercase tracking-wide text-gray-400">Geprüft</div>
          <div className="text-xs text-gray-500">{row.source_checked_at ? fullDateTime(row.source_checked_at) : '—'}</div>
        </div>
        <div
          className="text-right whitespace-nowrap"
          title={`Hinzugefügt: ${absTime(row.created_at)}` + (edited ? ` · Geändert: ${absTime(row.updated_at)}` : '')}
        >
          <div className="text-[10px] uppercase tracking-wide text-gray-400">{edited ? 'Geändert' : 'Erstellt'}</div>
          <div className="text-xs text-gray-500">{fullDateTime(edited ? row.updated_at : row.created_at)}</div>
        </div>

        {expanded ? <ChevronUp className="w-4 h-4 text-gray-400" /> : <ChevronDown className="w-4 h-4 text-gray-400" />}
      </button>
      {expanded && <ProgramEditPanel id={row.id} onDeleted={onDeleted} />}
    </li>
  )
}

function ProgramEditPanel({ id, onDeleted }: { id: string; onDeleted: () => void }) {
  const { data: prog, isLoading } = useProgramFull(id)
  const { data: sourceFr } = useProgramSources(id)
  const freshness = useMemo(
    () => Object.fromEntries((sourceFr ?? []).map((s) => [s.url, s])),
    [sourceFr],
  )
  const update = useUpdateProgram()
  const del = useDeleteProgram()
  const saved = useFlash(update.isSuccess)

  const [name, setName] = useState('')
  const [organization, setOrganization] = useState('')
  const [description, setDescription] = useState('')
  const [themes, setThemes] = useState<string[]>([])
  const [sources, setSources] = useState<SourceRow[]>([])
  const [locations, setLocations] = useState<string[]>([])
  const [editingDesc, setEditingDesc] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [showCode, setShowCode] = useState(false)

  useEffect(() => {
    if (prog) {
      setName(prog.name)
      setOrganization(prog.organization)
      setDescription(prog.description || '')
      setThemes(prog.themes || [])
      setSources(((prog.source_meta?.sources as SourceRow[]) || []).map((s) => ({ ...s, __orig: s.url })))
      setLocations((prog.tags?.target_region || []).map((e) => e.text).filter(Boolean))
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [prog?.id])

  if (isLoading || !prog) {
    return (
      <div className="border-t border-gray-200 p-4 flex items-center gap-2 text-gray-500 text-sm">
        <Loader2 className="w-4 h-4 animate-spin" /> Details werden geladen…
      </div>
    )
  }

  const buildPatch = (): ProgramUpdate => {
    const p: ProgramUpdate = {}
    if (name !== prog.name) p.name = name
    if (organization !== prog.organization) p.organization = organization
    if (description !== (prog.description || '')) p.description = description
    const themesNow = [...themes].sort().join('|')
    const themesWas = [...(prog.themes || [])].sort().join('|')
    if (themesNow !== themesWas) p.themes = themes
    // references (source_meta.sources) — merge into the existing bag (drop client-only __orig)
    const sourcesClean = stripSources(sources)
    const sourcesChanged = JSON.stringify(sourcesClean) !== JSON.stringify((prog.source_meta?.sources as SourceRow[]) || [])
    if (sourcesChanged) {
      p.source_meta = { ...(prog.source_meta || {}), sources: sourcesClean } as ProgramUpdate['source_meta']
      // url is the main reference (sources[0]); no separate field. Only re-derive it
      // when the references changed, so an untouched (pre-migration) row keeps its url.
      const mainUrl = sourcesClean[0]?.url ?? prog.url
      if (mainUrl !== prog.url) p.url = mainUrl
    }
    // location tags (tags.target_region) — store as text-only entity spans
    const locWas = (prog.tags?.target_region || []).map((e) => e.text).filter(Boolean)
    if ([...locations].sort().join('|') !== [...locWas].sort().join('|')) {
      p.tags = {
        ...(prog.tags || {}),
        target_region: locations.map((text) => ({ text, confidence: 1, start: -1, end: -1 })),
      } as ProgramUpdate['tags']
    }
    return p
  }

  const patch = buildPatch()
  const dirty = Object.keys(patch).length > 0
  const descChanged = 'description' in patch

  const doSave = () => {
    if (!dirty) return
    update.mutate({ id, patch })
  }

  const card = 'bg-white rounded-lg border border-gray-200 p-4 space-y-4'

  return (
    <div className="border-t border-gray-200 bg-gray-50/40 p-4 space-y-4">
      {/* Programm — the descriptive content */}
      <div className={card}>
        <div className="grid sm:grid-cols-2 gap-3">
          <Field label="Name"><input className="input-field" value={name} onChange={(e) => setName(e.target.value)} /></Field>
          <Field label="Organisation"><input className="input-field" value={organization} onChange={(e) => setOrganization(e.target.value)} /></Field>
        </div>

        <div>
          <div className="flex items-center justify-between mb-1">
            <span className="text-xs font-medium text-gray-600">Beschreibung</span>
            <MarkdownModeToggle editing={editingDesc} onChange={setEditingDesc} />
          </div>
          {editingDesc ? (
            <textarea className="input-field font-mono text-xs h-64" value={description} onChange={(e) => setDescription(e.target.value)} />
          ) : (
            <div className="bg-gray-50 rounded-lg border border-gray-200 p-4 max-h-80 overflow-auto">
              <Markdown>{description || '_(keine Beschreibung)_'}</Markdown>
            </div>
          )}
          {descChanged && (
            <p className="mt-1 text-xs text-amber-700 inline-flex items-start gap-1">
              <AlertTriangle className="w-3.5 h-3.5 mt-0.5 shrink-0" />
              <span>Änderung der Beschreibung erzeugt Förderfähigkeits-Code, Tags und Embedding neu (überschreibt auch manuell gesetzte Themen).</span>
            </p>
          )}
        </div>

        <ReferencesEditor value={sources} onChange={setSources} freshness={freshness} programId={id} />
      </div>

      {/* Änderungsverlauf — description + reference changes (human & agent), all revertible */}
      <div className={card}>
        <RevisionHistory programId={id} />
      </div>

      {/* Generiert — auto-derived eligibility code + tags */}
      <div className={card}>
        <div className="bg-gray-50 rounded-lg border border-gray-200">
          <button
            type="button"
            onClick={() => setShowCode((v) => !v)}
            className="w-full flex items-center gap-2 px-4 py-2.5 text-sm text-gray-700 hover:bg-gray-100 rounded-lg"
            aria-expanded={showCode}
          >
            <Code2 className="w-4 h-4 text-gray-500" />
            <span className="font-medium">Förderfähigkeits-Code</span>
            {!prog.code && <span className="text-xs text-gray-400">(noch nicht generiert)</span>}
            {showCode ? <ChevronUp className="w-4 h-4 text-gray-400 ml-auto" /> : <ChevronDown className="w-4 h-4 text-gray-400 ml-auto" />}
          </button>
          {showCode && (
            prog.code
              ? <CodeBlock code={prog.code} className="px-4 pb-4 pt-3 max-h-80 border-t border-gray-200" />
              : <pre className="px-4 pb-4 pt-3 text-xs text-gray-400 border-t border-gray-200">—</pre>
          )}
        </div>
        <ThemeEditor value={themes} onChange={setThemes} />
        <LocationTagsEditor value={locations} onChange={setLocations} />
      </div>

      {/* Hinweise — extraction notes (read-only) */}
      <MetaNotes meta={prog.source_meta} />

      {/* actions: timestamps (left) + delete & save grouped together (right) */}
      <div className="border-t border-gray-200 pt-4 flex items-center gap-3 flex-wrap">
        <div className="text-xs text-gray-400">
          <span title={absTime(prog.created_at)}>Hinzugefügt {timeAgo(prog.created_at)}</span>
          {wasEdited(prog.created_at, prog.updated_at) && (
            <span title={absTime(prog.updated_at)}> · Geändert {timeAgo(prog.updated_at)}</span>
          )}
        </div>
        {saved && !dirty && (
          <span className="text-green-600 animate-flash-fade" title="Gespeichert"><CheckCircle2 className="w-5 h-5" /></span>
        )}
        {update.isError && (
          <span className="text-red-600" title={`Speichern fehlgeschlagen: ${errMsg(update.error)}`}><XCircle className="w-5 h-5" /></span>
        )}
        {del.isError && (
          <span className="text-red-600" title={`Löschen fehlgeschlagen: ${errMsg(del.error)}`}><XCircle className="w-5 h-5" /></span>
        )}

        <div className="ml-auto flex items-center gap-2">
          {confirmDelete ? (
            <>
              <span className="text-sm text-gray-600">Wirklich löschen?</span>
              <button
                onClick={() => del.mutate(id, { onSuccess: onDeleted })}
                disabled={del.isPending}
                className="py-2 px-3 text-sm rounded-full bg-red-600 text-white hover:bg-red-700 inline-flex items-center gap-1.5"
              >
                {del.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Trash2 className="w-4 h-4" />} Löschen
              </button>
              <button onClick={() => setConfirmDelete(false)} className="py-2 px-3 text-sm rounded-full border border-gray-300 text-gray-600 hover:bg-gray-50">Abbrechen</button>
            </>
          ) : (
            <>
              {/* Visibility — applied immediately (not part of the dirty/Speichern flow): it is a
                  one-click decision, and mixing it into the form would make it easy to lose. */}
              <IconButton
                onClick={() => update.mutate({ id, patch: { hidden: !prog.hidden } })}
                disabled={update.isPending}
                label={prog.hidden
                  ? 'Einblenden — wieder in der Suche zeigen'
                  : 'Ausblenden — aus der Suche nehmen (bleibt gespeichert und wird weiter überwacht)'}
                variant={prog.hidden ? 'primary' : 'default'}
              >
                {prog.hidden ? <EyeOff className="w-5 h-5" /> : <Eye className="w-5 h-5" />}
              </IconButton>
              <IconButton onClick={() => setConfirmDelete(true)} label="Löschen" variant="danger"><Trash2 className="w-5 h-5" /></IconButton>
              <IconButton onClick={doSave} disabled={!dirty || update.isPending} label="Speichern" variant="primary">
                {update.isPending ? <Loader2 className="w-4 h-4 animate-spin" /> : <Save className="w-5 h-5" />}
              </IconButton>
            </>
          )}
        </div>
      </div>
    </div>
  )
}

/* Read-only Python code with syntax highlighting (Prism). */
function CodeBlock({ code, className = '' }: { code: string; className?: string }) {
  return (
    <Highlight theme={prismThemes.vsLight} code={(code || '').trimEnd()} language="python">
      {({ style, tokens, getLineProps, getTokenProps }) => (
        <pre className={`text-xs leading-relaxed overflow-auto whitespace-pre ${className}`} style={style}>
          {tokens.map((line, i) => (
            <div key={i} {...getLineProps({ line })}>
              {line.map((token, key) => (
                <span key={key} {...getTokenProps({ token })} />
              ))}
            </div>
          ))}
        </pre>
      )}
    </Highlight>
  )
}

/* Two-mode segmented switch for the markdown editor (preview ↔ edit). */
function MarkdownModeToggle({ editing, onChange }: { editing: boolean; onChange: (e: boolean) => void }) {
  const base = 'px-2.5 py-1 rounded-md inline-flex items-center gap-1 transition-colors'
  const active = 'bg-white shadow-sm text-blue-700'
  const idle = 'text-gray-500 hover:text-gray-800'
  return (
    <div className="inline-flex items-center bg-gray-100 rounded-lg p-0.5 text-xs">
      <button type="button" onClick={() => onChange(false)} className={`${base} ${!editing ? active : idle}`} aria-pressed={!editing}>
        <Eye className="w-3.5 h-3.5" /> Vorschau
      </button>
      <button type="button" onClick={() => onChange(true)} className={`${base} ${editing ? active : idle}`} aria-pressed={editing}>
        <Pencil className="w-3.5 h-3.5" /> Bearbeiten
      </button>
    </div>
  )
}

/* Theme tags: toggle chips from the predefined taxonomy. */
function ThemeEditor({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const toggle = (key: string) =>
    onChange(value.includes(key) ? value.filter((t) => t !== key) : [...value, key])
  return (
    <div>
      <span className="block text-xs font-medium text-gray-600 mb-2">Themen</span>
      <div className="flex flex-wrap gap-1.5">
        {PROGRAM_THEMES.map((t) => {
          const on = value.includes(t.value)
          return (
            <button
              key={t.value}
              type="button"
              onClick={() => toggle(t.value)}
              aria-pressed={on}
              className={`px-2.5 py-1 rounded-full text-xs border transition-colors ${
                on ? 'bg-blue-600 border-blue-600 text-white' : 'bg-white border-gray-300 text-gray-600 hover:border-blue-400'
              }`}
            >
              {t.label}
            </button>
          )
        })}
      </div>
    </div>
  )
}

/* References editor: add/remove/edit source rows. The type (web/pdf) is inferred
   from the URL automatically — same as the main app — so the admin doesn't pick it. */
/** `__orig` is a client-only anchor to the URL as loaded from the DB, so freshness (keyed
 *  by the saved URL) stays matched while the curator edits the URL field. Stripped before
 *  save by `stripSources`. */
type SourceRow = { title?: string; url: string; type?: string; check?: boolean; __orig?: string }
const inferSourceType = (url: string) => (/\.pdf($|\?)/i.test(url) ? 'pdf' : 'html')
/** Drop client-only fields before persisting to source_meta.sources. */
const stripSources = (rows: SourceRow[]) => rows.map(({ __orig, ...r }) => r) // eslint-disable-line @typescript-eslint/no-unused-vars
function ReferencesEditor({ value, onChange, freshness, programId }: {
  value: SourceRow[]
  onChange: (v: SourceRow[]) => void
  freshness?: Record<string, SourceFreshness>
  programId?: string
}) {
  const set = (i: number, patch: Partial<SourceRow>) =>
    onChange(value.map((r, idx) => (idx === i ? { ...r, ...patch, type: inferSourceType((patch.url ?? r.url) || '') } : r)))
  const add = () => onChange([...value, { title: '', url: '', type: 'html' }])
  const remove = (i: number) => onChange(value.filter((_, idx) => idx !== i))
  // Reorder by drag; the top reference (index 0) is treated as the program's main link.
  const [dragIndex, setDragIndex] = useState<number | null>(null)
  const move = (from: number, to: number) => {
    if (from === to) return
    const next = [...value]
    const [item] = next.splice(from, 1)
    next.splice(to, 0, item)
    onChange(next)
  }
  // A tracked URL no longer among the current references was changed/removed → its
  // history will be dropped on save.
  const currentUrls = new Set(value.map((r) => r.url))
  const willReset = freshness ? Object.keys(freshness).filter((u) => !currentUrls.has(u)) : []
  const compact = 'input-field !py-1.5 !px-3 text-sm'
  return (
    <div>
      <span className="block text-xs font-medium text-gray-600 mb-2">Referenzen</span>
      <div className="space-y-2">
        {value.map((r, i) => {
          // key by the original (saved) URL so the badge survives while the URL is edited
          const fr = freshness?.[r.__orig ?? r.url]
          // an empty history = cleared by a re-baseline but not re-checked yet → „Ausstehend",
          // not a misleading „Aktuell" (the row exists only to preserve its ignore rules).
          const pending = fr && !(fr.history && fr.history.length)
          const b = !fr ? null
            : pending ? { label: 'Ausstehend', cls: 'bg-gray-100 text-gray-400', title: 'Noch nicht geprüft.' }
              : sourceBadge(fr.status, fr.unreachable_since)
          // provenance (SGAI / Struktur-Daten / Browser-Modus / nur-manuell) is no longer a
          // separate badge — it rides along in the change-grid tooltip so the row stays aligned.
          const provenance = fr && !pending
            ? [methodTag(fr.method)?.title, checkModeTag(fr.check_mode)?.title].filter(Boolean).join(' · ') || undefined
            : undefined
          return (
            /* each reference is one bubble so title, URL and its freshness read as a unit */
            <div
              key={i}
              onDragOver={(e) => { if (dragIndex !== null) e.preventDefault() }}
              onDrop={(e) => { e.preventDefault(); if (dragIndex !== null) move(dragIndex, i); setDragIndex(null) }}
              className={`rounded-lg border border-gray-200 bg-gray-50/60 px-2.5 py-2 space-y-1.5 ${dragIndex === i ? 'opacity-50' : ''}`}
            >
              {/* one aligned line: [ziehen] · [status] · Titel · URL · Änderungsraster · öffnen · löschen */}
              <div className="flex items-center gap-2">
                {/* drag handle — reorder references; the top one is the program's main link */}
                <span
                  draggable
                  onDragStart={(e) => { setDragIndex(i); e.dataTransfer.effectAllowed = 'move' }}
                  onDragEnd={() => setDragIndex(null)}
                  className="shrink-0 cursor-grab active:cursor-grabbing text-gray-300 hover:text-gray-500"
                  aria-label="Zum Sortieren ziehen — die oberste Referenz ist der Hauptlink"
                  title="Zum Sortieren ziehen — die oberste Referenz ist der Hauptlink des Programms"
                >
                  <GripVertical className="w-4 h-4" />
                </span>
                {/* fixed-width, left-aligned status slot so every Titel/URL column lines up,
                    regardless of the badge label length (Offline vs. Aktuell vs. Ausstehend) */}
                <span className="shrink-0 w-24">
                  {b && (
                    <span className={`inline-block px-2 py-0.5 rounded-full text-xs font-medium whitespace-nowrap ${b.cls}`} title={b.title}>
                      {b.label}
                    </span>
                  )}
                </span>
                <input className={`${compact} flex-1 min-w-0`} value={r.title || ''} onChange={(e) => set(i, { title: e.target.value })} placeholder="Titel" aria-label="Titel" />
                <input className={`${compact} flex-[2] min-w-0`} value={r.url} onChange={(e) => set(i, { url: e.target.value })} placeholder="https://…" aria-label="URL" />
                {/* in a freshness context, always render the grid (empty for a new reference)
                    so the öffnen/löschen controls stay aligned across every row */}
                {freshness && <ChangeString history={fr?.history} anchor={fr?.anchor_sig} hint={provenance} suppressed={!!(fr?.ignore_rules?.length && fr.verdict === 'unchanged')} />}
                <a
                  href={r.url || undefined}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={`shrink-0 text-gray-400 hover:text-blue-600 ${r.url ? '' : 'pointer-events-none opacity-40'}`}
                  aria-label="Referenz öffnen"
                  title="Referenz öffnen"
                >
                  <ExternalLink className="w-4 h-4" />
                </a>
                {/* exclude a non-source reference from freshness monitoring (kept on the program).
                    The main link (index 0) is always checked. Coloured when excluded. */}
                {freshness && (
                  <button
                    type="button"
                    disabled={i === 0}
                    onClick={() => set(i, { check: r.check === false ? true : false })}
                    className={`px-1 shrink-0 disabled:opacity-30 disabled:cursor-not-allowed ${
                      r.check === false ? 'text-indigo-600' : 'text-gray-400 hover:text-gray-600'
                    }`}
                    aria-label={r.check === false ? 'Frische-Prüfung aktivieren' : 'Von der Frische-Prüfung ausnehmen'}
                    title={
                      i === 0 ? 'Der Hauptlink wird immer auf Frische geprüft'
                        : r.check === false ? 'Wird nicht auf Frische geprüft — klicken, um wieder zu prüfen'
                          : 'Von der Frische-Prüfung ausnehmen (nur Referenz, keine Quelle der Beschreibung)'
                    }
                  >
                    <BellOff className="w-4 h-4" />
                  </button>
                )}
                <button type="button" onClick={() => remove(i)} className="px-1 text-gray-400 hover:text-red-600 shrink-0" aria-label="Referenz entfernen"><Trash2 className="w-4 h-4" /></button>
              </div>
              {fr && programId && <FreshnessDetail fr={fr} programId={programId} />}
            </div>
          )
        })}
      </div>
      {willReset.length > 0 && (
        <p className="mt-2 flex items-center gap-1.5 text-xs text-amber-700">
          <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
          <span>Geänderte Referenzen verlieren beim Speichern ihren Änderungsverlauf.</span>
        </p>
      )}
      <button
        type="button"
        onClick={add}
        aria-label="Referenz hinzufügen"
        title="Referenz hinzufügen"
        className="mt-2 inline-flex items-center justify-center w-10 h-10 rounded-lg border border-dashed border-gray-300 text-gray-400 hover:border-blue-400 hover:text-blue-600"
      >
        <Plus className="w-4 h-4" />
      </button>
    </div>
  )
}

/* Location tags editor: chips with a small "+" that expands into an inline,
   editable empty chip (Enter adds another, blur commits, Esc cancels). */
function LocationTagsEditor({ value, onChange }: { value: string[]; onChange: (v: string[]) => void }) {
  const [draft, setDraft] = useState<string | null>(null)
  const commit = (keepOpen: boolean) => {
    const t = (draft ?? '').trim()
    if (t && !value.includes(t)) onChange([...value, t])
    setDraft(keepOpen ? '' : null)
  }
  return (
    <div>
      <span className="block text-xs font-medium text-gray-600 mb-2">Standorte</span>
      <div className="flex flex-wrap gap-1.5 items-center">
        {value.map((loc) => (
          <span key={loc} className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs bg-gray-100 text-gray-700 ring-1 ring-gray-200">
            <MapPin className="w-3 h-3" aria-hidden="true" />
            {loc}
            <button type="button" onClick={() => onChange(value.filter((l) => l !== loc))} className="text-gray-400 hover:text-red-600" aria-label={`${loc} entfernen`}>
              <XCircle className="w-3.5 h-3.5" />
            </button>
          </span>
        ))}
        {draft !== null ? (
          <input
            autoFocus
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') { e.preventDefault(); commit(true) }
              else if (e.key === 'Escape') setDraft(null)
            }}
            onBlur={() => commit(false)}
            placeholder="Ort…"
            className="px-2.5 py-1 rounded-full text-xs border border-blue-300 focus:outline-none focus:ring-1 focus:ring-blue-400 w-28"
          />
        ) : (
          <button
            type="button"
            onClick={() => setDraft('')}
            className="inline-flex items-center justify-center w-6 h-6 rounded-full border border-dashed border-gray-300 text-gray-400 hover:border-blue-400 hover:text-blue-600"
            aria-label="Ort hinzufügen"
            title="Ort hinzufügen"
          >
            <Plus className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
    </div>
  )
}


/* Invisible filler rows so a partial (last) page keeps the same height as a full
   page — prevents the list from shrinking and the layout from jumping. Mirrors a
   collapsed row's structure (p-3 + two text lines) so the height matches exactly. */
// Collapsed rows (StagingRow / ProgramRow) and RowPad all use this exact height, so the
// list is a fixed number of identical-height rows regardless of content → no size jump.
const ROW_H = 'h-[4.25rem]'

function RowPad({ count }: { count: number }) {
  if (count <= 0) return null
  return (
    <>
      {Array.from({ length: count }).map((_, i) => (
        <li key={`pad-${i}`} aria-hidden="true" className="border border-transparent rounded-lg">
          <div className={ROW_H} />
        </li>
      ))}
    </>
  )
}

/* Page-number list with gaps (… ellipsis), 1-based — mirrors the search page. */
function getPageList(current: number, total: number): (number | 'gap')[] {
  if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1)
  const pages: (number | 'gap')[] = [1]
  const start = Math.max(2, current - 1)
  const end = Math.min(total - 1, current + 1)
  if (start > 2) pages.push('gap')
  for (let p = start; p <= end; p++) pages.push(p)
  if (end < total - 1) pages.push('gap')
  pages.push(total)
  return pages
}

/* Shared pager — same look as the main search results: count line + numbered
   pages with prev/next chevrons. `page` is 0-based. */
function Pager({ page, pageSize, total, onPage }: { page: number; pageSize: number; total: number; onPage: (p: number) => void }) {
  // Never returns null and always reserves the nav-row height, so a section's total
  // height stays fixed regardless of result count / page count (no jump on filtering).
  const pageCount = Math.max(1, Math.ceil(total / pageSize))
  const current = Math.min(page, pageCount - 1) + 1 // 1-based for display
  const from = total === 0 ? 0 : page * pageSize + 1
  const to = Math.min((page + 1) * pageSize, total)
  const navBtn =
    'inline-flex items-center justify-center w-8 h-8 rounded-full text-sm text-gray-600 hover:bg-gray-100 disabled:opacity-40 disabled:cursor-not-allowed transition-colors'
  return (
    <nav className="mt-4 flex flex-col items-center gap-2" aria-label="Seiten">
      <p className="text-xs text-gray-500 tabular-nums">{total === 0 ? ' ' : `${from}–${to} von ${total}`}</p>
      {/* h-8 is always present so the footer height never changes between 0/1/many pages */}
      <div className="flex items-center justify-center gap-1 h-8">
        {pageCount > 1 && (
          <>
            <button type="button" onClick={() => onPage(page - 1)} disabled={page <= 0} aria-label="Vorherige Seite" className={navBtn}>
              <ChevronLeft className="w-4 h-4" />
            </button>
            {/* fixed-width number area so the arrows stay put when the page set changes */}
            <div className="flex items-center justify-center gap-1 w-[17rem]">
              {getPageList(current, pageCount).map((p, i) =>
                p === 'gap' ? (
                  <span key={`gap-${i}`} className="px-1.5 text-sm text-gray-400 select-none">…</span>
                ) : (
                  <button
                    key={p}
                    type="button"
                    onClick={() => onPage(p - 1)}
                    aria-current={p === current ? 'page' : undefined}
                    className={`inline-flex items-center justify-center min-w-8 h-8 px-2 rounded-full text-sm font-medium tabular-nums transition-colors ${
                      p === current ? 'bg-blue-600 text-white' : 'text-gray-700 hover:bg-gray-100'
                    }`}
                  >
                    {p}
                  </button>
                ),
              )}
            </div>
            <button type="button" onClick={() => onPage(page + 1)} disabled={current >= pageCount} aria-label="Nächste Seite" className={navBtn}>
              <ChevronRight className="w-4 h-4" />
            </button>
          </>
        )}
      </div>
    </nav>
  )
}

function Field({ label, children, className = '' }: { label: string; children: React.ReactNode; className?: string }) {
  return (
    <label className={`text-sm block ${className}`}>
      <span className="block text-xs font-medium text-gray-600 mb-1">{label}</span>
      {children}
    </label>
  )
}

function errMsg(err: unknown): string {
  const e = err as { response?: { data?: { detail?: string } }; message?: string }
  return e?.response?.data?.detail || e?.message || 'Fehler'
}
