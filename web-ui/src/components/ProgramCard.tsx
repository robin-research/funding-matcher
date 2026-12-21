import { useState, useEffect } from 'react'
import {
  ChevronDown,
  ChevronUp,
  CheckCircle2,
  XCircle,
  AlertTriangle,
  Info,
  ExternalLink,
  Loader2,
  Building2,
  MapPin,
} from 'lucide-react'
import { useProgramDetail, useFieldDescriptions } from '../hooks/useApi'
import { useAdvisor } from '../hooks/useAdvisor'
import Markdown from './Markdown'
import References from './References'
import type {
  SearchItem,
  ProgramDetail,
  EligibilityStatus,
  FundingTags,
  EntitySpan,
} from '../types/api'
import { Sparkles } from 'lucide-react'

// Card-surface threshold for theme chips (two-threshold strategy, see
// docs/program-tagging.md): only high-confidence themes earn space on the card.
const THEME_CHIP_THRESHOLD = 0.9
const CHIP_VISIBLE_WHEN_COLLAPSED = 3

// German display names for theme labels.
const THEME_DISPLAY: Record<string, string> = {
  digitalisierung_und_ki: 'Digitalisierung & KI',
  klima_umwelt_nachhaltigkeit: 'Klima & Umwelt',
  bildung_und_lernen: 'Bildung & Lernen',
  kinder_und_jugend: 'Kinder & Jugend',
  familie_und_generationen: 'Familie & Generationen',
  kultur_und_kunst: 'Kultur & Kunst',
  sport_und_bewegung: 'Sport & Bewegung',
  integration_und_migration: 'Integration & Migration',
  inklusion_und_teilhabe: 'Inklusion & Teilhabe',
  gesundheit_und_pflege: 'Gesundheit & Pflege',
  gleichstellung_und_diversitaet: 'Gleichstellung & Diversität',
  wirtschaft_und_innovation: 'Wirtschaft & Innovation',
  wissenschaft_und_forschung: 'Wissenschaft & Forschung',
  laendliche_und_regionale_entwicklung: 'Ländliche Entwicklung',
  stadt_und_quartiersentwicklung: 'Stadt & Quartier',
  internationale_zusammenarbeit: 'Internationale Zusammenarbeit',
  sonstiges: 'Sonstiges',
}

/* Strip Markdown to a clean one-liner for the collapsed card teaser, so syntax
   (#, **, *, lists, links, …) doesn't show up literally. Line-anchored rules remove
   block markers; the inline class removes emphasis without touching mid-word hyphens
   (e.g. "ehrenWERT.-Programm" is preserved). */
function plainPreview(md: string): string {
  return md
    .replace(/```[\s\S]*?```/g, ' ') // fenced code blocks
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1') // images -> alt text
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1') // links -> text
    .replace(/^\s{0,3}#{1,6}\s+/gm, '') // ATX headings
    .replace(/^\s{0,3}>\s?/gm, '') // blockquotes
    .replace(/^\s{0,3}(?:[-*+]|\d+\.)\s+/gm, '') // list markers
    .replace(/^\s*([-*_])\1{2,}\s*$/gm, ' ') // horizontal rules (---, ***, ___)
    .replace(/[*_`~]/g, '') // inline emphasis / code / strikethrough
    .replace(/\s+/g, ' ')
    .trim()
}

/* Hide the consistent leading "## Kurzbeschreibung" heading (kept in the stored
   markdown so that intro section stays independently extractable) without touching
   the other section headings. */
function hideIntroHeading(md: string): string {
  return md
    .replace(/^[ \t]{0,3}#{1,6}[ \t]*Kurzbeschreibung[ \t]*\r?\n?/im, '')
    .replace(/^\s+/, '')
}

/* Just the body of the "## Kurzbeschreibung" section (until the next heading), used
   for the collapsed card teaser. Falls back to the whole body for older programs
   that don't carry the header yet. */
function introSection(md: string): string {
  const lines = md.split('\n')
  const start = lines.findIndex((l) =>
    /^[ \t]{0,3}#{1,6}[ \t]*Kurzbeschreibung[ \t]*$/i.test(l),
  )
  if (start === -1) return md
  const out: string[] = []
  for (let j = start + 1; j < lines.length; j++) {
    if (/^[ \t]{0,3}#{1,6}\s/.test(lines[j])) break // next section heading
    out.push(lines[j])
  }
  return out.join('\n').trim()
}

interface ProgramCardProps {
  item: SearchItem
  isExpanded: boolean
  onExpand: () => void
  projectText: string
}

export default function ProgramCard({ item, isExpanded, onExpand, projectText }: ProgramCardProps) {
  const [detail, setDetail] = useState<ProgramDetail | null>(null)
  const advisor = useAdvisor()

  const { data: fetchedDetail, isLoading, error } = useProgramDetail(
    isExpanded && !detail ? item.id : null
  )

  const { data: fieldDescriptions } = useFieldDescriptions()

  useEffect(() => {
    if (fetchedDetail) {
      setDetail(fetchedDetail)
    }
  }, [fetchedDetail])

  const status = item.eligibility_result?.status
  const programData = item.program_data
  const programName = programData?.name || 'Unbenanntes Programm'
  const collapsedPreview = programData?.description
    ? plainPreview(introSection(programData.description))
    : ''

  const statusBorder =
    status === 'ELIGIBLE' ? 'border-l-4 border-green-400' :
    status === 'NEEDS_REVIEW' ? 'border-l-4 border-blue-400' :
    status === 'INELIGIBLE' ? 'border-l-4 border-red-400' :
    'border-l-4 border-gray-200'

  return (
    <div className={`card overflow-hidden ${statusBorder}`}>
      {/* Card Header — Always Visible */}
      <div className="p-5">
        {/* Title and Status Badge */}
        <div className="flex items-start justify-between gap-3 mb-2">
          <div className="flex-1 min-w-0">
            {programData?.url ? (
              <a
                href={programData.url}
                target="_blank"
                rel="noopener noreferrer"
                className="group inline-flex items-baseline gap-1.5 mb-1 hover:text-blue-600 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 rounded"
                aria-label={`${programName} (öffnet in neuem Tab)`}
                onClick={(e) => e.stopPropagation()}
              >
                <h3 className="text-base font-semibold text-gray-900 group-hover:text-blue-600 leading-snug tracking-tight transition-colors">
                  {programName}
                </h3>
                <ExternalLink className="w-3.5 h-3.5 text-gray-300 group-hover:text-blue-400 flex-shrink-0 transition-colors" aria-hidden="true" />
              </a>
            ) : (
              <h3 className="text-base font-semibold text-gray-900 mb-1 leading-snug tracking-tight">
                {programName}
              </h3>
            )}
            <div className="flex items-center gap-1.5 text-sm text-gray-600">
              <Building2 className="w-3.5 h-3.5 flex-shrink-0" aria-hidden="true" />
              <span className="truncate">{programData?.organization || 'Unknown Organization'}</span>
            </div>
          </div>
          <div className="flex items-center gap-1.5 flex-shrink-0">
            <StatusBadge status={status} />
            <ClarifyPill
              disabled={!projectText.trim()}
              onClick={() =>
                advisor.clarify({ projectText, programId: item.id, programName })
              }
            />
          </div>
        </div>

        {/* Theme chips (from GLiNER tagger, conf >= 0.9 on the surface) */}
        <ThemeChips
          tags={programData?.tags ?? null}
          isExpanded={isExpanded}
          onExpand={onExpand}
        />

        {/* Location chips (target_region NER entities) */}
        <LocationChips
          tags={programData?.tags ?? null}
          isExpanded={isExpanded}
          onExpand={onExpand}
        />

        {/* Short Description (Collapsed) — the Kurzbeschreibung section, markdown
            stripped, clamped to keep the card compact but show the full intro. */}
        {!isExpanded && collapsedPreview && (
          <p className="text-sm text-gray-600 mb-2.5 line-clamp-4 leading-relaxed">
            {collapsedPreview}
          </p>
        )}

        {/* Expand/Collapse Button */}
        <button
          onClick={onExpand}
          aria-expanded={isExpanded}
          aria-controls={`program-detail-${item.id}`}
          aria-label={isExpanded ? `${programName} einklappen` : `Details zu ${programName} anzeigen`}
          className="flex items-center gap-1.5 text-sm font-medium text-blue-600 hover:text-blue-700 active:text-blue-900 active:scale-[0.97] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 rounded transition-[color,transform]"
        >
          {isExpanded ? (
            <>
              <ChevronUp className="w-4 h-4" aria-hidden="true" />
              <span>Weniger anzeigen</span>
            </>
          ) : (
            <>
              <ChevronDown className="w-4 h-4" aria-hidden="true" />
              <span>Mehr anzeigen</span>
            </>
          )}
        </button>
      </div>

      {/* Expanded Content */}
      <div
        id={`program-detail-${item.id}`}
        className={`expand-grid ${isExpanded ? 'grid-rows-[1fr]' : 'grid-rows-[0fr]'}`}
        aria-hidden={!isExpanded}
      >
        <div className="min-h-0 overflow-hidden">
          <div className="border-t border-gray-200 bg-gray-50/30">
            {isLoading ? (
              <div className="p-5 flex items-center justify-center gap-2 text-gray-600">
                <Loader2 className="w-5 h-5 animate-spin" aria-hidden="true" />
                <span>Details werden geladen&#8230;</span>
              </div>
            ) : error ? (
              <div className="p-5 bg-red-50 text-red-700 text-sm" role="alert">
                Programmdetails konnten nicht geladen werden. Bitte klappen Sie die Karte ein und wieder aus.
              </div>
            ) : detail ? (
              <div className="p-4 space-y-5">
                {/* Full description, rendered as Markdown (scraper output). The
                    leading "## Kurzbeschreibung" heading is hidden here. */}
                {detail.description && (
                  <div className="bg-white rounded-lg border border-gray-200 p-4">
                    <Markdown>{hideIntroHeading(detail.description)}</Markdown>
                  </div>
                )}

                {/* References — funder pages / PDFs the program was built from.
                    No heading — the cards are self-explanatory. */}
                <References items={detail.source_meta?.sources ?? []} />

                {/* Eligibility Breakdown */}
                {item.eligibility_result && (
                  <EligibilityBreakdown
                    result={item.eligibility_result}
                    fieldDescriptions={fieldDescriptions}
                  />
                )}
              </div>
            ) : null}
          </div>
        </div>
      </div>
    </div>
  )
}

/* Clarify pill — small AI action button next to StatusBadge.
   Solid filled (vs. the soft-tinted StatusBadge) so it reads as an action,
   not a tag. Drop shadow + active scale reinforce "button". */
function ClarifyPill({
  disabled,
  onClick,
}: {
  disabled: boolean
  onClick: () => void
}) {
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation()
        onClick()
      }}
      disabled={disabled}
      title={
        disabled
          ? 'Projektbeschreibung fehlt'
          : 'Mit KI klären, ob das Programm passt'
      }
      aria-label="Mit KI klären"
      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-semibold bg-purple-600 text-white shadow-sm hover:bg-purple-700 hover:shadow hover:scale-105 active:scale-[0.96] disabled:bg-gray-300 disabled:text-gray-100 disabled:shadow-none disabled:cursor-not-allowed disabled:hover:scale-100 disabled:hover:shadow-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-purple-400 focus-visible:ring-offset-1 transition-all whitespace-nowrap cursor-pointer"
    >
      <Sparkles className="w-3.5 h-3.5" aria-hidden="true" />
      <span>Klären</span>
    </button>
  )
}

/* Status Badge — pill with icon + label */
function StatusBadge({ status }: { status?: EligibilityStatus | string }) {
  if (!status) {
    return (
      <span
        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium bg-gray-100 text-gray-600 whitespace-nowrap"
        role="img"
        aria-label="Nicht geprüft"
      >
        <Info className="w-3.5 h-3.5" aria-hidden="true" />
        Nicht geprüft
      </span>
    )
  }

  const normalizedStatus = status.toUpperCase()

  const variants: Record<string, {
    bg: string
    text: string
    icon: React.ComponentType<{ className?: string }>
    label: string
  }> = {
    ELIGIBLE: {
      bg: 'bg-green-100 text-green-800',
      text: 'Passt',
      icon: CheckCircle2,
      label: 'Passt — erfüllt alle bekannten Anforderungen',
    },
    NEEDS_REVIEW: {
      bg: 'bg-blue-100 text-blue-800',
      text: 'Unklar',
      icon: Info,
      label: 'Unklar — fehlende Informationen oder manuelle Prüfung nötig',
    },
    INELIGIBLE: {
      bg: 'bg-red-100 text-red-800',
      text: 'Unpassend',
      icon: XCircle,
      label: 'Unpassend — Anforderungen nicht erfüllt',
    },
  }

  const variant = variants[normalizedStatus]

  if (!variant) {
    return (
      <span
        className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium bg-gray-100 text-gray-600 whitespace-nowrap"
        role="img"
        aria-label={status}
      >
        <Info className="w-3.5 h-3.5" aria-hidden="true" />
        {status}
      </span>
    )
  }

  const Icon = variant.icon

  return (
    <span
      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium whitespace-nowrap ${variant.bg}`}
      role="img"
      aria-label={variant.label}
    >
      <Icon className="w-3.5 h-3.5" aria-hidden="true" />
      {variant.text}
    </span>
  )
}

/* Eligibility Breakdown */
function EligibilityBreakdown({
  result,
  fieldDescriptions,
}: {
  result: NonNullable<SearchItem['eligibility_result']>
  fieldDescriptions?: Record<string, string>
}) {
  const missingFieldsDescriptions = result.missing_fields.map((fieldName) => {
    return fieldDescriptions?.[fieldName] || fieldName
  })

  const sections = [
    {
      title: 'Erfüllt',
      items: result.successes,
      icon: CheckCircle2,
      iconColor: 'text-emerald-500/80',
      bgColor: 'bg-gray-50',
      dotColor: 'bg-emerald-300',
    },
    {
      title: 'Unerfüllt',
      items: result.violations,
      icon: XCircle,
      iconColor: 'text-red-500/80',
      bgColor: 'bg-gray-50',
      dotColor: 'bg-red-300',
    },
    {
      title: 'Fehlend',
      items: missingFieldsDescriptions,
      icon: AlertTriangle,
      iconColor: 'text-amber-500/80',
      bgColor: 'bg-gray-50',
      dotColor: 'bg-amber-300',
    },
    {
      title: 'Hinweise',
      items: result.unmodeled_requirements,
      icon: Info,
      iconColor: 'text-blue-500/80',
      bgColor: 'bg-gray-50',
      dotColor: 'bg-blue-300',
    },
  ]

  return (
    <div className="space-y-3">
      {sections
        .filter((section) => section.items && section.items.length > 0)
        .map((section) => {
          const Icon = section.icon

          return (
            <div key={section.title} className={`rounded-lg p-3 ${section.bgColor}`}>
              <div className="flex items-center gap-2 mb-2">
                <Icon className={`w-4 h-4 ${section.iconColor}`} aria-hidden="true" />
                <h5 className="text-sm font-medium text-gray-700 flex items-center gap-2">
                  <span>{section.title}</span>
                  <span
                    className="inline-flex items-center justify-center min-w-5 h-5 px-1.5 rounded-full bg-white ring-1 ring-gray-200 text-xs font-medium text-gray-600 tabular-nums"
                    aria-label={`${section.items.length} Einträge`}
                  >
                    {section.items.length}
                  </span>
                </h5>
              </div>

              <ul className="space-y-1 text-sm text-gray-700 ml-6">
                {section.items.map((item, idx) => (
                  <li key={idx} className="flex items-start gap-2">
                    <span className={`mt-1.5 w-1.5 h-1.5 rounded-full ${section.dotColor} flex-shrink-0 opacity-70`} aria-hidden="true" />
                    <span>{item}</span>
                  </li>
                ))}
              </ul>
            </div>
          )
        })}

      {result.error && (
        <div className="rounded-lg p-3 bg-red-50 border border-red-200" role="alert">
          <div className="flex items-center gap-2 mb-1">
            <AlertTriangle className="w-4 h-4 text-red-600" aria-hidden="true" />
            <h5 className="font-medium text-sm text-red-900">Ausführungsfehler</h5>
          </div>
          <p className="text-sm text-red-700">{result.error}</p>
        </div>
      )}
    </div>
  )
}

/* Theme chips. Collapsed: 3 confident themes + "+N" overflow.
   Expanded: all confident themes inline. */
function ThemeChips({
  tags,
  isExpanded,
  onExpand,
}: {
  tags: FundingTags | null
  isExpanded: boolean
  onExpand: () => void
}) {
  const all = (tags?.theme ?? [])
    .filter((t) => t.confidence >= THEME_CHIP_THRESHOLD)
    .sort((a, b) => b.confidence - a.confidence)

  if (all.length === 0) return null

  const visible = isExpanded ? all : all.slice(0, CHIP_VISIBLE_WHEN_COLLAPSED)
  const hidden = isExpanded ? 0 : Math.max(0, all.length - CHIP_VISIBLE_WHEN_COLLAPSED)

  return (
    <div className="flex flex-wrap gap-1.5 mb-2">
      {visible.map((t) => (
        <span
          key={t.label}
          className="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-blue-50 text-blue-800 ring-1 ring-blue-200"
        >
          {THEME_DISPLAY[t.label] || t.label}
        </span>
      ))}
      {hidden > 0 && (
        <OverflowChip
          count={hidden}
          onClick={onExpand}
          ariaLabel={`${hidden} weitere Themen anzeigen`}
          className="bg-blue-50 text-blue-700 ring-1 ring-blue-200 hover:bg-blue-100"
        />
      )}
    </div>
  )
}

/* Location chips. Source: target_region NER entities (deduped by lowercased text). */
function LocationChips({
  tags,
  isExpanded,
  onExpand,
}: {
  tags: FundingTags | null
  isExpanded: boolean
  onExpand: () => void
}) {
  const seen = new Set<string>()
  const all: EntitySpan[] = []
  for (const e of tags?.target_region ?? []) {
    const key = (e.text ?? '').trim().toLowerCase()
    if (!key || seen.has(key)) continue
    seen.add(key)
    all.push(e)
  }

  if (all.length === 0) return null

  const visible = isExpanded ? all : all.slice(0, CHIP_VISIBLE_WHEN_COLLAPSED)
  const hidden = isExpanded ? 0 : Math.max(0, all.length - CHIP_VISIBLE_WHEN_COLLAPSED)

  return (
    <div className="flex flex-wrap gap-1.5 mb-2.5">
      {visible.map((e, i) => (
        <span
          key={`${e.text}-${i}`}
          className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium bg-gray-100 text-gray-700 ring-1 ring-gray-200"
        >
          <MapPin className="w-3 h-3" aria-hidden="true" />
          {e.text}
        </span>
      ))}
      {hidden > 0 && (
        <OverflowChip
          count={hidden}
          onClick={onExpand}
          ariaLabel={`${hidden} weitere Standorte anzeigen`}
          className="bg-gray-100 text-gray-600 ring-1 ring-gray-200 hover:bg-gray-200"
        />
      )}
    </div>
  )
}

/* "+N" overflow pill — clickable to expand the card. */
function OverflowChip({
  count,
  onClick,
  ariaLabel,
  className,
}: {
  count: number
  onClick: () => void
  ariaLabel: string
  className: string
}) {
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation()
        onClick()
      }}
      aria-label={ariaLabel}
      className={`inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 ${className}`}
    >
      +{count}
    </button>
  )
}

/* Loading-state placeholder shaped like a real card. Maintains the same
   vertical rhythm so the list doesn't jump when results arrive. */
export function ProgramCardSkeleton() {
  return (
    <div
      className="card overflow-hidden border-l-4 border-gray-100 animate-pulse"
      aria-hidden="true"
    >
      <div className="p-5">
        {/* Title + status row */}
        <div className="flex items-start justify-between gap-3 mb-3">
          <div className="flex-1 min-w-0 space-y-2">
            <div className="h-4 bg-gray-200 rounded w-3/4" />
            <div className="h-3 bg-gray-200 rounded w-1/3" />
          </div>
          <div className="h-6 w-24 bg-gray-200 rounded-full flex-shrink-0" />
        </div>

        {/* Theme chips row */}
        <div className="flex flex-wrap gap-1.5 mb-2">
          <div className="h-5 w-28 bg-gray-200 rounded-full" />
          <div className="h-5 w-20 bg-gray-200 rounded-full" />
        </div>

        {/* Location chips row */}
        <div className="flex flex-wrap gap-1.5 mb-2.5">
          <div className="h-5 w-16 bg-gray-200 rounded-full" />
        </div>

        {/* Description lines */}
        <div className="space-y-1.5 mb-3">
          <div className="h-3 bg-gray-200 rounded w-full" />
          <div className="h-3 bg-gray-200 rounded w-11/12" />
        </div>

        {/* Expand button */}
        <div className="h-4 w-20 bg-gray-200 rounded" />
      </div>
    </div>
  )
}
