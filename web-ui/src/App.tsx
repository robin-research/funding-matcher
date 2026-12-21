import { useState } from 'react'
import { AlertTriangle, X, Check, Info } from 'lucide-react'
import ErrorBoundary from './components/ErrorBoundary'
import ProjectInput from './components/ProjectInput'
import SearchResults from './components/SearchResults'
import AdvisorPanel from './components/AdvisorPanel'
import AdvisorFab from './components/AdvisorFab'
import { AdvisorProvider } from './hooks/useAdvisor'
import type { AttachmentItem, Project, SearchResponse, ExtractionMetadata } from './types/api'

/* ── Step indicator ─────────────────────────────────────────────── */

const STEPS = [
  { n: 1 as const, label: 'Projekt beschreiben' },
  { n: 2 as const, label: 'Felder prüfen & anpassen' },
  { n: 3 as const, label: 'Programme suchen' },
]

// Known datasets. `value` is the stored dataset (→ Milvus `programs_{value}`).
const DATASETS = [
  { value: 'default', label: 'ROBIN' },
  { value: 'scraped', label: 'Scraped' },
] as const
type Dataset = (typeof DATASETS)[number]['value']

function StepIndicator({
  current,
  maxStep,
  onNavigate,
}: {
  current: 1 | 2 | 3
  maxStep: 1 | 2 | 3
  onNavigate: (step: 1 | 2 | 3) => void
}) {
  return (
    <div className="bg-white border-b border-gray-100 shadow-sm sticky top-0 z-20">
      <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-3">
        <ol className="flex items-center justify-center" role="list" aria-label="Fortschritt">
          {STEPS.map((step, idx) => {
            const isDone = step.n < current
            const isActive = step.n === current
            const isForwardVisited = step.n > current && step.n <= maxStep
            const isClickable = (isDone || isForwardVisited)

            const circleClass = isDone
              ? 'bg-blue-600 text-white'
              : isActive
              ? 'bg-blue-600 text-white ring-4 ring-blue-100'
              : isForwardVisited
              ? 'bg-white border-2 border-blue-300 text-blue-500'
              : 'bg-white border-2 border-gray-200 text-gray-400'

            const labelClass = isActive
              ? 'font-semibold text-gray-900'
              : isClickable
              ? 'text-gray-500'
              : 'text-gray-400'

            return (
              <li key={step.n} className="flex items-center">
                <button
                  onClick={() => isClickable && onNavigate(step.n)}
                  disabled={!isClickable}
                  aria-current={isActive ? 'step' : undefined}
                  aria-label={`Schritt ${step.n}: ${step.label}${isDone ? ' (abgeschlossen)' : isActive ? ' (aktuell)' : isForwardVisited ? ' (besucht)' : ' (noch nicht erreicht)'}`}
                  className="flex items-center gap-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 rounded disabled:cursor-default active:scale-[0.90] transition-transform"
                >
                  <span
                    className={`inline-flex items-center justify-center w-6 h-6 rounded-full text-xs font-semibold transition-all duration-300 ${circleClass} ${isClickable ? 'hover:opacity-80' : ''}`}
                    aria-hidden="true"
                  >
                    {isDone ? <Check className="w-3.5 h-3.5" /> : step.n}
                  </span>
                  <span className={`text-sm transition-colors duration-300 hidden sm:inline ${labelClass} ${isClickable ? 'underline-offset-2 hover:underline' : ''}`}>
                    {step.label}
                  </span>
                </button>

                {idx < STEPS.length - 1 && (
                  <div
                    className={`mx-3 h-px w-8 sm:w-14 flex-shrink-0 transition-colors duration-500 ${
                      step.n < current ? 'bg-blue-400' : 'bg-gray-200'
                    }`}
                    aria-hidden="true"
                  />
                )}
              </li>
            )
          })}
        </ol>
      </div>
    </div>
  )
}

/* ── App ────────────────────────────────────────────────────────── */

function App() {
  // Project state — lifted so navigation back doesn't lose data, and so the
  // same set of attachments reaches all three downstream consumers
  // (extractor, search, advisor) without going through ProjectInput.
  const [projectText, setProjectText] = useState('')
  const [project, setProject] = useState<Project>({})
  const [metadata, setMetadata] = useState<ExtractionMetadata>({})
  const [attachments, setAttachments] = useState<AttachmentItem[]>([])
  const [projectMode, setProjectMode] = useState<'text' | 'form'>('text')

  // Single active dataset, chosen at build time (VITE_DATASET, default `default` —
  // the dataset the bundled example seed uses); no user-facing dataset selector.
  const dataset = (import.meta.env.VITE_DATASET || 'default') as Dataset

  // Search state
  const [searchResults, setSearchResults] = useState<SearchResponse | null>(null)
  const [isSearching, setIsSearching] = useState(false)
  const [expandedCards, setExpandedCards] = useState<Set<string>>(new Set())
  const [searchError, setSearchError] = useState<string | null>(null)

  // Demo notice — shown once per browser, persisted in localStorage
  const [showNotice, setShowNotice] = useState(() => !localStorage.getItem('robin_demo_ack'))

  const handleAcknowledge = () => {
    localStorage.setItem('robin_demo_ack', '1')
    setShowNotice(false)
  }

  // Navigation: displayed step (current view) vs. highest step ever reached (controls accessibility)
  const [displayedStep, setDisplayedStep] = useState<1 | 2 | 3>(1)
  const [maxReachedStep, setMaxReachedStep] = useState<1 | 2 | 3>(1)
  const [inputResetKey, setInputResetKey] = useState(0)

  const handleNavigateToStep = (step: 1 | 2 | 3) => {
    if (step > maxReachedStep || step === displayedStep) return
    setDisplayedStep(step)
    if (step === 1) setProjectMode('text')
    else if (step === 2) setProjectMode('form')
  }

  const handleExtracted = (newProject: Project, newMetadata: ExtractionMetadata) => {
    setProject(newProject)
    setMetadata(newMetadata)
    setProjectMode('form')
    setDisplayedStep(2)
    setMaxReachedStep(prev => Math.max(prev, 2) as 1 | 2 | 3)
  }

  const handleProjectFieldChange = (field: keyof Project, value: unknown) => {
    setProject(prev => ({ ...prev, [field]: value }))
  }

  const handleStartOver = () => {
    setProjectText('')
    setProject({})
    setMetadata({})
    setAttachments([])
    setProjectMode('text')
    setSearchResults(null)
    setSearchError(null)
    setDisplayedStep(1)
    setMaxReachedStep(1)
    setExpandedCards(new Set())
    setInputResetKey(k => k + 1)
  }

  const handleSearch = async (proj: Project) => {
    setIsSearching(true)
    setSearchResults(null)
    setSearchError(null)
    setExpandedCards(new Set())
    setDisplayedStep(3)
    setMaxReachedStep(3)

    try {
      const { api } = await import('./services/api')
      // `text` + `attachments` flow as separate structured fields; the
      // server combines them into the retrieval query (and into the
      // extractor's input if `project` were absent).
      const results = await api.search({
        text: projectText,
        attachments: attachments.length > 0 ? attachments : undefined,
        project: proj,
        // High enough to return the whole dataset (largest is ~1.3k); Milvus
        // returns all matches when the limit exceeds the collection size.
        retrieve_limit: 5000,
        // Run the eligibility check on every displayed program (= retrieve_limit).
        // The check is a single batched runner exec, so this scales with payload,
        // not Docker calls. Lower this to compare "check all" vs "check top-K".
        conformance_top_k: 5000,
        ranking_strategy: 'bucketed',
        dataset,
      })
      setSearchResults(results)
    } catch (error) {
      console.error('Search error:', error)
      setSearchError('Suche fehlgeschlagen. Bitte prüfen Sie Ihre Verbindung und versuchen Sie es erneut.')
    } finally {
      setIsSearching(false)
    }
  }

  const handleExpandCard = (programId: string) => {
    setExpandedCards(prev => {
      const newSet = new Set(prev)
      if (newSet.has(programId)) {
        newSet.delete(programId)
      } else {
        newSet.add(programId)
      }
      return newSet
    })
  }

  return (
    <ErrorBoundary>
      <AdvisorProvider>
      <div className="min-h-screen flex flex-col">

        {/* Demo notice modal — shown once per browser */}
        {showNotice && (
          <div
            className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/40 backdrop-blur-sm"
            role="dialog"
            aria-modal="true"
            aria-labelledby="demo-notice-title"
          >
            <div className="bg-white rounded-2xl shadow-xl max-w-sm w-full p-6">
              <div className="flex items-start gap-3 mb-5">
                <div className="flex-shrink-0 w-9 h-9 rounded-full bg-amber-100 flex items-center justify-center">
                  <Info className="w-5 h-5 text-amber-600" aria-hidden="true" />
                </div>
                <div>
                  <h2 id="demo-notice-title" className="text-base font-semibold text-gray-900">Hinweis zur Demo</h2>
                  <p className="mt-1.5 text-sm text-gray-600 leading-relaxed">
                    Alles, was Sie eingeben — einschließlich hochgeladener Dateien — wird zur Verarbeitung an ein KI-Modell gesendet. Bitte fügen Sie keine vertraulichen oder sensiblen Informationen ein.
                  </p>
                </div>
              </div>
              <button
                onClick={handleAcknowledge}
                className="btn-primary w-full py-2 text-sm"
                autoFocus
              >
                Verstanden
              </button>
            </div>
          </div>
        )}

        {/* Header */}
        <header className="bg-gradient-to-r from-blue-600 to-blue-700 shadow-md">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6 flex items-center gap-3">
            <button
              onClick={handleStartOver}
              className="text-4xl font-bold text-white tracking-tight hover:opacity-80 active:opacity-60 transition-opacity focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white focus-visible:ring-offset-2 focus-visible:ring-offset-blue-600 rounded"
              aria-label="ROBIN — zur Startseite"
            >
              ROBIN
            </button>
            <span
              className="text-xs font-medium text-blue-200 border border-blue-400/60 rounded-full px-2.5 py-0.5 select-none"
              title="Demo — Ihre Eingaben werden an ein KI-Modell gesendet. Bitte keine sensiblen Informationen teilen."
            >
              Demo
            </span>
          </div>
        </header>

        {/* Step indicator — always visible, interactive for visited steps */}
        <StepIndicator
          current={displayedStep}
          maxStep={maxReachedStep}
          onNavigate={handleNavigateToStep}
        />

        {/* Main Content */}
        <main className="flex-1 max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-10 w-full">

          {/* Steps 1 & 2: project description input + extracted form */}
          {displayedStep <= 2 && (
            <section
              key={`input-${displayedStep}-${inputResetKey}`}
              className="mb-12 animate-step-enter"
              aria-label="Projektbeschreibung"
            >
              <ProjectInput
                mode={projectMode}
                projectText={projectText}
                project={project}
                metadata={metadata}
                attachments={attachments}
                onProjectTextChange={setProjectText}
                onAttachmentsChange={setAttachments}
                onExtracted={handleExtracted}
                onProjectFieldChange={handleProjectFieldChange}
                onSearch={handleSearch}
                isSearching={isSearching}
                onStartOver={handleStartOver}
              />
            </section>
          )}

          {/* Step 3: search results */}
          {displayedStep === 3 && (
            <div
              key="results"
              id="search-results"
              aria-live="polite"
              aria-label="Suchergebnisse"
              className="animate-step-enter"
            >
              {searchError && (
                <div
                  role="alert"
                  className="mb-6 flex items-start gap-3 p-4 bg-red-50 border border-red-200 rounded-lg text-red-800"
                >
                  <AlertTriangle className="w-5 h-5 flex-shrink-0 mt-0.5" aria-hidden="true" />
                  <span className="flex-1 text-sm">{searchError}</span>
                  <button
                    onClick={() => setSearchError(null)}
                    className="flex-shrink-0 text-red-500 hover:text-red-700 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-400 rounded"
                    aria-label="Fehler ausblenden"
                  >
                    <X className="w-4 h-4" aria-hidden="true" />
                  </button>
                </div>
              )}

              {(isSearching || searchResults) && (
                <section aria-label="Passende Förderprogramme">
                  <SearchResults
                    searchResults={searchResults}
                    isLoading={isSearching}
                    expandedCards={expandedCards}
                    onExpandCard={handleExpandCard}
                    projectText={projectText}
                  />
                </section>
              )}
            </div>
          )}
        </main>

        {/* Footer */}
        <footer className="mt-16 bg-gray-50 border-t border-gray-200">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-6">
            <p className="text-center text-sm text-gray-500">
              <a href="https://www.bidt.digital/forschungsprojekt/resilienz-durch-burgergetriebene-innovation-mithilfe-digitaler-plattformen/" target="_blank" rel="noopener noreferrer" className="underline hover:text-gray-700">ROBIN</a>
              {' '}&#8212; Ein Forschungsprojekt gef&#246;rdert vom{' '}
              <a href="https://www.bidt.digital/" target="_blank" rel="noopener noreferrer" className="underline hover:text-gray-700">bidt</a>
              <span className="mx-2 text-base text-gray-400">&#183;</span>
              <a href="https://www.fau.de/" target="_blank" rel="noopener noreferrer" className="underline hover:text-gray-700">FAU Erlangen-N&#252;rnberg</a>
              {', '}
              <a href="https://www.uni-bamberg.de/" target="_blank" rel="noopener noreferrer" className="underline hover:text-gray-700">Universit&#228;t Bamberg</a>
              {' & '}
              <a href="https://www.fortiss.org/" target="_blank" rel="noopener noreferrer" className="underline hover:text-gray-700">fortiss</a>
            </p>
          </div>
        </footer>
      </div>
      <AdvisorPanel projectText={projectText} attachments={attachments} dataset={dataset} />
      {displayedStep === 3 && <AdvisorFab projectText={projectText} />}
      </AdvisorProvider>
    </ErrorBoundary>
  )
}

export default App
