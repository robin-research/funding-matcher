import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Target,
  Filter,
  ChevronDown,
  ChevronUp,
  ChevronLeft,
  ChevronRight,
  X,
} from 'lucide-react'
import ProgramCard, { ProgramCardSkeleton } from './ProgramCard'
import type { ProgramSearchResult, SearchResponse } from '../types/api'
import { useAdvisor } from '../hooks/useAdvisor'

interface SearchResultsProps {
  searchResults: SearchResponse | null
  isLoading: boolean
  expandedCards: Set<string>
  onExpandCard: (programId: string) => void
  projectText: string
}

// Number of skeleton placeholders to render while a search is in flight.
// Roughly the size of an above-the-fold result list.
const SKELETON_COUNT = 5

// Results are rendered one page at a time to keep the DOM light as the corpus
// grows. The backend still returns the full ranked list in one call; this is a
// purely client-side rendering window over `visibleItems`.
const PAGE_SIZE = 30

// Build the condensed page-number sequence for the pager, e.g.
// [1, 'gap', 4, 5, 6, 'gap', 12]. Always shows the first, last, and the
// current page with one neighbour on each side.
function getPageList(current: number, total: number): (number | 'gap')[] {
  if (total <= 7) {
    return Array.from({ length: total }, (_, i) => i + 1)
  }
  const pages: (number | 'gap')[] = [1]
  const start = Math.max(2, current - 1)
  const end = Math.min(total - 1, current + 1)
  if (start > 2) pages.push('gap')
  for (let p = start; p <= end; p++) pages.push(p)
  if (end < total - 1) pages.push('gap')
  pages.push(total)
  return pages
}

// Mirror of the theme display names used in ProgramCard. Kept in sync manually;
// future refactor candidate: move into a shared module if it grows.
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

export default function SearchResults({
  searchResults,
  isLoading,
  expandedCards,
  onExpandCard,
  projectText,
}: SearchResultsProps) {
  const [filterOpen, setFilterOpen] = useState(false)
  const [selectedThemes, setSelectedThemes] = useState<Set<string>>(new Set())
  const [currentPage, setCurrentPage] = useState(1)
  // Anchor we scroll back to when the page changes, so paging doesn't strand
  // the user in the middle of the previous page's content.
  const topRef = useRef<HTMLDivElement>(null)

  // Threshold mirrors the card-chip threshold in ProgramCard.tsx so the filter
  // only lets users pick from themes that are *actually visible* on cards.
  const FILTER_THEME_THRESHOLD = 0.9

  // Per-program set of chip-eligible themes (conf >= 0.9). Memoized so we
  // don't recompute on every render.
  const chipThemesByItem = useMemo(() => {
    const map = new Map<string, Set<string>>()
    for (const item of searchResults?.items ?? []) {
      const eligible = new Set<string>()
      for (const t of item.program_data?.tags?.theme ?? []) {
        if (t.confidence >= FILTER_THEME_THRESHOLD) eligible.add(t.label)
      }
      map.set(item.id, eligible)
    }
    return map
  }, [searchResults])

  // Theme → count over chip-eligible themes only.
  const themeCounts = useMemo(() => {
    const counts = new Map<string, number>()
    for (const themes of chipThemesByItem.values()) {
      for (const t of themes) counts.set(t, (counts.get(t) ?? 0) + 1)
    }
    return counts
  }, [chipThemesByItem])

  // OR-semantics filter. With no selection, everything passes.
  const visibleItems = useMemo(() => {
    if (selectedThemes.size === 0) return searchResults?.items ?? []
    return (searchResults?.items ?? []).filter((item) => {
      const themes = chipThemesByItem.get(item.id) ?? new Set<string>()
      for (const t of themes) if (selectedThemes.has(t)) return true
      return false
    })
  }, [searchResults, selectedThemes, chipThemesByItem])

  // Publish the ranked + visible programs to the advisor context so the
  // @-mention dropdown and the FAB starter chip can ground their defaults
  // in what the user actually sees on this page. Mapped lazily via useMemo
  // so we don't allocate new arrays on unrelated re-renders.
  const { setCurrentPrograms } = useAdvisor()
  const allProgramsForAdvisor = useMemo<ProgramSearchResult[]>(
    () =>
      (searchResults?.items ?? [])
        .map((item) => ({
          id: item.id,
          name: item.program_data?.name ?? '',
          organization: item.program_data?.organization ?? '',
        }))
        .filter((p) => p.name),
    [searchResults],
  )
  const visibleProgramsForAdvisor = useMemo<ProgramSearchResult[]>(
    () =>
      visibleItems
        .map((item) => ({
          id: item.id,
          name: item.program_data?.name ?? '',
          organization: item.program_data?.organization ?? '',
        }))
        .filter((p) => p.name),
    [visibleItems],
  )
  useEffect(() => {
    setCurrentPrograms(allProgramsForAdvisor, visibleProgramsForAdvisor)
    // Clear on unmount so the advisor doesn't show stale results from a
    // previous step-3 visit while the user is back on step 1 or 2.
    return () => setCurrentPrograms([], [])
  }, [allProgramsForAdvisor, visibleProgramsForAdvisor, setCurrentPrograms])

  // Pagination derives entirely from the (theme-filtered) visibleItems. The
  // advisor still sees the full filtered set above — paging only narrows what
  // is rendered, never what can be @-mentioned.
  const pageCount = Math.max(1, Math.ceil(visibleItems.length / PAGE_SIZE))
  // Reset to page 1 whenever the result set or the active filter changes, so a
  // narrowed filter can't leave the user stranded on a now-empty page.
  useEffect(() => {
    setCurrentPage(1)
  }, [searchResults, selectedThemes])
  // Clamp defensively in case visibleItems shrinks for any other reason.
  const safePage = Math.min(currentPage, pageCount)
  const pageStart = (safePage - 1) * PAGE_SIZE
  const pageItems = visibleItems.slice(pageStart, pageStart + PAGE_SIZE)

  const goToPage = (page: number) => {
    const next = Math.min(Math.max(1, page), pageCount)
    setCurrentPage(next)
    topRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  if (isLoading) {
    return (
      <ol
        className="flex flex-col gap-5 max-w-4xl mx-auto list-none"
        aria-busy="true"
        aria-label="Suche nach passenden Programmen läuft"
      >
        {Array.from({ length: SKELETON_COUNT }).map((_, i) => (
          <li key={i} className="flex items-start gap-3">
            <span
              className="text-sm font-medium text-gray-200 tabular-nums mt-[22px] w-7 text-right flex-shrink-0 select-none"
              aria-hidden="true"
            >
              #{i + 1}
            </span>
            <div className="flex-1 min-w-0">
              <ProgramCardSkeleton />
            </div>
          </li>
        ))}
      </ol>
    )
  }

  if (!searchResults || searchResults.items.length === 0) {
    return (
      <div className="text-center py-12">
        <Target className="w-12 h-12 text-gray-400 mx-auto mb-3" aria-hidden="true" />
        <h3 className="text-lg font-medium text-gray-900 mb-1">Keine Programme gefunden</h3>
        <p className="text-gray-600">
          Bitte passen Sie Ihre Projektangaben oder Suchkriterien an
        </p>
      </div>
    )
  }

  const toggleTheme = (label: string) => {
    setSelectedThemes((prev) => {
      const next = new Set(prev)
      if (next.has(label)) next.delete(label)
      else next.add(label)
      return next
    })
  }

  const clearAll = () => setSelectedThemes(new Set())

  return (
    <div ref={topRef} className="scroll-mt-4">
      {/* Filter panel — collapsible, sits above the list. */}
      {themeCounts.size > 0 && (
        <div className="max-w-4xl mx-auto mb-5 border border-gray-200 rounded-lg bg-white">
          <button
            type="button"
            onClick={() => setFilterOpen((v) => !v)}
            aria-expanded={filterOpen}
            aria-controls="theme-filter-body"
            aria-label={filterOpen ? 'Filter ausblenden' : 'Filter einblenden'}
            className="w-full flex items-center gap-2 px-4 py-2.5 text-sm text-gray-700 hover:bg-gray-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 rounded-lg transition-colors"
          >
            <Filter className="w-4 h-4 text-gray-500" aria-hidden="true" />
            {selectedThemes.size > 0 && (
              <span
                className="inline-flex items-center justify-center min-w-5 h-5 rounded-full bg-blue-100 text-blue-800 text-xs font-semibold px-1.5"
                aria-label={`${selectedThemes.size} Themen ausgewählt`}
              >
                {selectedThemes.size}
              </span>
            )}
            <span className="text-xs text-gray-400 tabular-nums">
              {visibleItems.length} / {searchResults.items.length}
            </span>
            <span className="ml-auto">
              {filterOpen ? (
                <ChevronUp className="w-4 h-4 text-gray-500" aria-hidden="true" />
              ) : (
                <ChevronDown className="w-4 h-4 text-gray-500" aria-hidden="true" />
              )}
            </span>
          </button>

          {filterOpen && (
            <div
              id="theme-filter-body"
              className="px-4 pb-4 pt-1 border-t border-gray-100"
            >
              <div className="flex flex-wrap gap-1.5">
                {Array.from(themeCounts.entries())
                  .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
                  .map(([label, count]) => {
                    const selected = selectedThemes.has(label)
                    return (
                      <button
                        key={label}
                        type="button"
                        onClick={() => toggleTheme(label)}
                        aria-pressed={selected}
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 ${
                          selected
                            ? 'bg-blue-600 text-white ring-1 ring-blue-700 hover:bg-blue-700'
                            : 'bg-blue-50 text-blue-800 ring-1 ring-blue-200 hover:bg-blue-100'
                        }`}
                      >
                        <span>{THEME_DISPLAY[label] || label}</span>
                        <span
                          className={`inline-flex items-center justify-center min-w-4 h-4 rounded-full text-[10px] font-semibold ${
                            selected ? 'bg-white/20 text-white' : 'bg-white/70 text-blue-700'
                          }`}
                        >
                          {count}
                        </span>
                      </button>
                    )
                  })}
              </div>
              {selectedThemes.size > 0 && (
                <button
                  type="button"
                  onClick={clearAll}
                  className="mt-3 inline-flex items-center gap-1 text-xs font-medium text-gray-600 hover:text-gray-900 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 rounded"
                >
                  <X className="w-3.5 h-3.5" aria-hidden="true" />
                  Filter zurücksetzen
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {/* Programs List */}
      {visibleItems.length === 0 ? (
        <div className="text-center py-12 max-w-4xl mx-auto">
          <Target className="w-12 h-12 text-gray-400 mx-auto mb-3" aria-hidden="true" />
          <h3 className="text-lg font-medium text-gray-900 mb-1">Keine Programme passen zu Ihrem Filter</h3>
          <p className="text-gray-600 mb-3">Bitte entfernen Sie ein oder mehrere Themen.</p>
          <button
            type="button"
            onClick={clearAll}
            className="inline-flex items-center gap-1 text-sm font-medium text-blue-600 hover:text-blue-700"
          >
            <X className="w-4 h-4" aria-hidden="true" />
            Filter zurücksetzen
          </button>
        </div>
      ) : (
        <>
          <ol className="flex flex-col gap-5 max-w-4xl mx-auto list-none" aria-label="Förderprogramme nach Rang">
            {pageItems.map((item, index) => (
              <li key={item.id} className="flex items-start gap-3">
                <span className="text-sm font-medium text-gray-300 tabular-nums mt-[22px] w-7 text-right flex-shrink-0 select-none" aria-hidden="true">
                  #{pageStart + index + 1}
                </span>
                <div className="flex-1 min-w-0">
                  <ProgramCard
                    item={item}
                    isExpanded={expandedCards.has(item.id)}
                    onExpand={() => onExpandCard(item.id)}
                    projectText={projectText}
                  />
                </div>
              </li>
            ))}
          </ol>

          {/* Pager — only when the filtered set spans more than one page. */}
          {pageCount > 1 && (
            <nav
              className="max-w-4xl mx-auto mt-6 flex flex-col items-center gap-2"
              aria-label="Seiten der Suchergebnisse"
            >
              <p className="text-xs text-gray-500 tabular-nums" aria-live="polite">
                Programme {pageStart + 1}–{pageStart + pageItems.length} von {visibleItems.length}
              </p>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => goToPage(safePage - 1)}
                  disabled={safePage <= 1}
                  aria-label="Vorherige Seite"
                  className="inline-flex items-center justify-center h-8 px-2.5 rounded-full text-sm text-gray-600 hover:bg-gray-100 disabled:opacity-40 disabled:cursor-not-allowed focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 transition-colors"
                >
                  <ChevronLeft className="w-4 h-4" aria-hidden="true" />
                  <span className="ml-0.5 hidden sm:inline">Zurück</span>
                </button>
                {getPageList(safePage, pageCount).map((p, i) =>
                  p === 'gap' ? (
                    <span
                      key={`gap-${i}`}
                      className="px-1.5 text-sm text-gray-400 select-none"
                      aria-hidden="true"
                    >
                      …
                    </span>
                  ) : (
                    <button
                      key={p}
                      type="button"
                      onClick={() => goToPage(p)}
                      aria-label={`Seite ${p}`}
                      aria-current={p === safePage ? 'page' : undefined}
                      className={`inline-flex items-center justify-center min-w-8 h-8 px-2 rounded-full text-sm font-medium tabular-nums focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 transition-colors ${
                        p === safePage
                          ? 'bg-blue-600 text-white'
                          : 'text-gray-700 hover:bg-gray-100'
                      }`}
                    >
                      {p}
                    </button>
                  ),
                )}
                <button
                  type="button"
                  onClick={() => goToPage(safePage + 1)}
                  disabled={safePage >= pageCount}
                  aria-label="Nächste Seite"
                  className="inline-flex items-center justify-center h-8 px-2.5 rounded-full text-sm text-gray-600 hover:bg-gray-100 disabled:opacity-40 disabled:cursor-not-allowed focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 transition-colors"
                >
                  <span className="mr-0.5 hidden sm:inline">Weiter</span>
                  <ChevronRight className="w-4 h-4" aria-hidden="true" />
                </button>
              </div>
            </nav>
          )}
        </>
      )}
    </div>
  )
}
