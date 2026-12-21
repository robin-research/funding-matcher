import { useRef, useEffect, useId, useState } from 'react'
import { Loader2, ArrowUp, CheckCircle2, Search, RotateCcw, Info, Paperclip, X, FileText, HelpCircle, AlertTriangle } from 'lucide-react'
import { useExtractProject, useParseFile } from '../hooks/useApi'
import type { AttachmentItem, Project, Applicant, LegalForm, FieldMetadata, ExtractionMetadata } from '../types/api'
import Mark from 'mark.js'

const APPLICANT_KINDS: [Applicant['kind'], string][] = [
  ['individual', 'Einzelperson'],
  ['organization', 'Organisation'],
  ['informal_initiative', 'Nicht eingetragene Initiative'],
]

const LEGAL_FORM_OPTIONS: [LegalForm, string][] = [
  ['eingetragener_verein', 'Eingetragener Verein (e. V.)'],
  ['stiftung', 'Stiftung'],
  ['gemeinnuetzige_gesellschaft', 'Gemeinnützige GmbH / gUG (gGmbH)'],
  ['unternehmen', 'Unternehmen (gewerblich)'],
  ['kommune_oeffentlich', 'Kommune / öffentliche Einrichtung'],
  ['sonstige', 'Sonstige'],
]

// Click-to-open explainer for the NUTS field. Lives at module level (not inside
// ProjectInput) so its open state survives the parent's re-renders.
function NutsHelp() {
  const [open, setOpen] = useState(false)
  const wrapperRef = useRef<HTMLSpanElement>(null)
  const panelId = useId()

  useEffect(() => {
    if (!open) return
    const onPointerDown = (e: PointerEvent) => {
      if (wrapperRef.current && !wrapperRef.current.contains(e.target as Node)) setOpen(false)
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])

  return (
    <span ref={wrapperRef} className="relative inline-flex">
      <button
        type="button"
        onClick={() => setOpen(o => !o)}
        aria-label="Was ist ein NUTS-Code?"
        aria-expanded={open}
        aria-controls={panelId}
        className="text-gray-400 hover:text-gray-600 rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-gray-400"
      >
        <HelpCircle className="w-4 h-4" aria-hidden="true" />
      </button>
      {open && (
        <span
          id={panelId}
          role="note"
          className="absolute left-0 top-6 z-20 w-72 max-w-[calc(100vw-3rem)] p-3 rounded-lg border border-gray-200 bg-white shadow-lg text-xs font-normal leading-snug text-gray-600 space-y-2"
        >
          <span className="block">
            Die NUTS-Systematik ist eine einheitliche Einteilung von Gebieten der Europäischen Union.
            Jeder Ort ist dadurch mit einem bestimmten Code verknüpft und identifizierbar.
          </span>
          <span className="block">
            Mehr Informationen gibt es bei{' '}
            <a
              href="https://www.destatis.de/Europa/DE/Methoden-Metadaten/Klassifikationen/UebersichtKlassifikationen_NUTS.html"
              target="_blank"
              rel="noopener noreferrer"
              className="text-blue-600 underline hover:text-blue-700"
            >
              Destatis
            </a>
            . Den Code Ihres Ortes finden Sie über die{' '}
            <a
              href="https://www.nutscode.de/#/"
              target="_blank"
              rel="noopener noreferrer"
              className="text-blue-600 underline hover:text-blue-700"
            >
              NUTS-Code-Suche
            </a>
            .
          </span>
        </span>
      )}
    </span>
  )
}

interface ProjectInputProps {
  mode: 'text' | 'form'
  projectText: string
  project: Project
  metadata: ExtractionMetadata
  attachments: AttachmentItem[]
  onProjectTextChange: (text: string) => void
  onAttachmentsChange: (attachments: AttachmentItem[]) => void
  onExtracted: (project: Project, metadata: ExtractionMetadata) => void
  onProjectFieldChange: (field: keyof Project, value: unknown) => void
  onSearch: (project: Project) => void
  isSearching: boolean
  onStartOver: () => void
}

export default function ProjectInput({
  mode,
  projectText,
  project,
  metadata,
  attachments,
  onProjectTextChange,
  onAttachmentsChange,
  onExtracted,
  onProjectFieldChange,
  onSearch,
  isSearching,
  onStartOver,
}: ProjectInputProps) {
  const descriptionRef = useRef<HTMLDivElement>(null)
  const markInstance = useRef<Mark | null>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const textareaId = useId()

  const extractMutation = useExtractProject()
  const parseFileMutation = useParseFile()

  const TEXTAREA_MAX_CHARS = 2000
  const MAX_ATTACHMENTS = 3

  // Whether the user has any content to send to extract/search. Replaces the
  // old `buildExtractText().length > 0` check; clearer about intent.
  const hasInputContent = projectText.trim().length > 0 || attachments.length > 0

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (!fileInputRef.current) return
    fileInputRef.current.value = ''
    if (!file) return
    try {
      const result = await parseFileMutation.mutateAsync(file)
      // Replace if same filename already attached, otherwise append.
      const next = attachments.some(a => a.filename === result.filename)
        ? attachments.map(a =>
            a.filename === result.filename
              ? { filename: result.filename, text: result.text }
              : a
          )
        : [...attachments, { filename: result.filename, text: result.text }]
      onAttachmentsChange(next)
    } catch {
      // error surfaced via parseFileMutation.error
    }
  }

  const removeAttachment = (filename: string) => {
    onAttachmentsChange(attachments.filter(a => a.filename !== filename))
  }

  useEffect(() => {
    if (mode === 'form' && descriptionRef.current) {
      markInstance.current = new Mark(descriptionRef.current)
    }
    return () => {
      if (markInstance.current) {
        markInstance.current.unmark()
        markInstance.current = null
      }
    }
  }, [mode])

  const highlightQuote = (quote: string | null | undefined) => {
    if (!markInstance.current) return
    markInstance.current.unmark()
    if (quote) {
      markInstance.current.mark(quote, {
        className: 'quote-highlight',
        accuracy: 'exactly',
        separateWordSearch: false,
        done: (totalMarks) => {
          if (totalMarks === 0) {
            const normalizedQuote = quote.replace(/\s+/g, ' ').trim()
            markInstance.current?.mark(normalizedQuote, {
              className: 'quote-highlight',
              accuracy: 'exactly',
              separateWordSearch: false,
              done: (marks2) => {
                if (marks2 === 0) {
                  markInstance.current?.mark(quote, {
                    className: 'quote-highlight',
                    accuracy: 'partially',
                    separateWordSearch: false,
                  })
                }
              },
            })
          }
        },
      })
    }
  }

  const handleExtract = async () => {
    if (!hasInputContent) return
    try {
      const response = await extractMutation.mutateAsync({
        text: projectText,
        attachments: attachments.length > 0 ? attachments : undefined,
      })
      onExtracted(response.project, response.metadata)
    } catch {
      // error shown via extractMutation.isError
    }
  }

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    // `text + attachments` already live in App.tsx; the parent's onSearch
    // pulls them from its own state. We only forward the structured project.
    onSearch(project)
  }

  const hasValue = (value: unknown): boolean => {
    if (value === undefined || value === null || value === '') return false
    return true
  }

  // Nested applicant (flat object keyed by `kind`). The whole object is set via onProjectFieldChange('applicant', …);
  // switching type preserves the same-type fields, so re-picking a type doesn't wipe entered values.
  const applicant = project.applicant ?? undefined
  const applicantKind = applicant?.kind
  const applicantMeta = metadata.applicant
  const setApplicant = (next: Applicant | undefined) => onProjectFieldChange('applicant', next)
  const setApplicantKind = (kind: Applicant['kind']) => {
    if (kind === 'individual') {
      setApplicant({ kind: 'individual', age: applicant?.kind === 'individual' ? applicant.age : undefined })
    } else if (kind === 'organization') {
      setApplicant({
        kind: 'organization',
        legal_form: applicant?.kind === 'organization' ? applicant.legal_form : undefined,
        is_gemeinnuetzig: applicant?.kind === 'organization' ? applicant.is_gemeinnuetzig : undefined,
      })
    } else {
      setApplicant({ kind: 'informal_initiative' })
    }
  }
  const orgLegalForm = applicant?.kind === 'organization' ? applicant.legal_form : undefined
  const orgGemeinnuetzig = applicant?.kind === 'organization' ? applicant.is_gemeinnuetzig : undefined
  const setOrg = (patch: { legal_form?: LegalForm; is_gemeinnuetzig?: boolean | undefined }) =>
    setApplicant({ kind: 'organization', legal_form: orgLegalForm, is_gemeinnuetzig: orgGemeinnuetzig, ...patch })

  // Renders a field's extraction reasoning line. "needs attention" (amber) means the extractor found
  // NO value — not merely that it lacked a direct quote. A value inferred without a quote is still
  // filled, so its reasoning stays neutral. Used for leaf fields AND each applicant sub-field.
  const MetaLine = ({ meta }: { meta?: FieldMetadata | null }) => {
    if (!meta?.reasoning) return null
    const noValue = meta.value === undefined || meta.value === null
    return (
      <div className={`mt-2 flex items-start gap-1.5 text-xs leading-snug ${noValue ? 'text-amber-700' : 'text-gray-500'}`}>
        <Info className="w-3 h-3 mt-0.5 flex-shrink-0 opacity-70" aria-hidden="true" />
        <span>{meta.reasoning}</span>
      </div>
    )
  }

  const BooleanField = ({
    id,
    label,
    description,
    value,
    reasoning,
    onChange,
    onHighlight,
    onClearHighlight,
  }: {
    id: string
    label: string
    description: string
    value: boolean | undefined | null
    reasoning?: string
    onChange: (value: boolean | undefined) => void
    onHighlight?: () => void
    onClearHighlight?: () => void
  }) => {
    const isEmpty = value === undefined || value === null
    return (
      <div
        className={`p-4 rounded-lg border-l-4 transition-colors ${
          isEmpty
            ? 'bg-amber-50 border-amber-400 border-r border-t border-b border-amber-200 hover:bg-amber-100'
            : 'bg-white border-green-500 border border-green-200 hover:bg-green-50'
        }`}
        onMouseEnter={onHighlight}
        onMouseLeave={onClearHighlight}
        onFocusCapture={onHighlight}
        onBlurCapture={onClearHighlight}
      >
        <div className="flex items-center gap-1.5 mb-2">
          <span id={`${id}-label`} className="text-sm font-medium text-gray-700">{label}</span>
          {!isEmpty && <CheckCircle2 className="w-4 h-4 text-green-600" aria-hidden="true" />}
        </div>
        <p className="text-xs text-gray-500 mb-3">{description}</p>
        <div role="group" aria-labelledby={`${id}-label`} className="flex gap-4">
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="radio"
              name={id}
              checked={value === true}
              onChange={() => onChange(true)}
              className="w-4 h-4 text-blue-600 focus-visible:ring-2 focus-visible:ring-blue-500"
            />
            <span className="text-sm text-gray-700">Ja</span>
          </label>
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="radio"
              name={id}
              checked={value === false}
              onChange={() => onChange(false)}
              className="w-4 h-4 text-blue-600 focus-visible:ring-2 focus-visible:ring-blue-500"
            />
            <span className="text-sm text-gray-700">Nein</span>
          </label>
          {!isEmpty && (
            <button
              type="button"
              onClick={() => onChange(undefined)}
              className="text-xs text-gray-500 hover:text-gray-700 underline ml-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-gray-400 rounded"
            >
              Zurücksetzen
            </button>
          )}
        </div>
        {reasoning && (
          <div className={`mt-2 flex items-start gap-1.5 text-xs leading-snug ${isEmpty ? 'text-amber-700' : 'text-gray-500'}`}>
            <Info className="w-3 h-3 mt-0.5 flex-shrink-0 opacity-70" aria-hidden="true" />
            <span>{reasoning}</span>
          </div>
        )}
      </div>
    )
  }

  return (
    <div className="card p-6">
      {/* key={mode} so the content animates when switching between text and form */}
      <div key={mode} className="animate-step-enter">
        {mode === 'text' ? (
          /* ── Step 1: Free text input ── */
          <div>
            <div className="text-center mb-6">
              <h2 className="text-2xl font-semibold text-gray-900 tracking-tight leading-tight">Was möchten Sie fördern lassen?</h2>
              <p className="mt-1 text-sm text-gray-500">Die Suche umfasst derzeit Förderprogramme in Deutschland.</p>
            </div>

            <textarea
              id={textareaId}
              name="project_description"
              value={projectText}
              onChange={(e) => onProjectTextChange(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault()
                  const canExtract = hasInputContent && projectText.length <= TEXTAREA_MAX_CHARS && !extractMutation.isPending
                  if (canExtract) handleExtract()
                }
              }}
              placeholder="Beschreiben Sie Ihr Projekt — was Sie fördern lassen möchten, wo, für wie lange und wer den Antrag stellt&#8230;"
              className="input-field h-40 resize-none"
              disabled={extractMutation.isPending}
              autoComplete="off"
              aria-label="Projektbeschreibung"
            />

            {/* Controls row: hint · char counter · attach · extract */}
            <div className="flex items-center gap-2 mt-2">
              <p className="text-[11px] text-gray-400 flex-1 select-none">
                <kbd className="px-1 py-0.5 rounded bg-gray-100 text-gray-500 text-[10px] font-medium">Enter</kbd>{' '}
                zum Auswerten &middot;{' '}
                <kbd className="px-1 py-0.5 rounded bg-gray-100 text-gray-500 text-[10px] font-medium">Shift</kbd>+<kbd className="px-1 py-0.5 rounded bg-gray-100 text-gray-500 text-[10px] font-medium">Enter</kbd>{' '}
                für neue Zeile
              </p>

              {projectText.length > 0 && (
                <span className={`text-xs tabular-nums flex-shrink-0 ${projectText.length > TEXTAREA_MAX_CHARS ? 'text-red-500 font-medium' : 'text-gray-400'}`}>
                  {projectText.length.toLocaleString('de-DE')} / {TEXTAREA_MAX_CHARS.toLocaleString('de-DE')}
                </span>
              )}

              {/* Hidden file input */}
              <input
                ref={fileInputRef}
                type="file"
                accept=".txt,.md,.pdf,.docx"
                className="hidden"
                onChange={handleFileChange}
                aria-hidden="true"
              />

              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={extractMutation.isPending || parseFileMutation.isPending || attachments.length >= MAX_ATTACHMENTS}
                aria-label="Datei anhängen"
                title={attachments.length >= MAX_ATTACHMENTS ? `Maximal ${MAX_ATTACHMENTS} Anhänge` : "Datei anhängen (.txt, .md, .pdf, .docx)"}
                className="w-9 h-9 rounded-full border border-gray-300 text-gray-500 flex items-center justify-center hover:bg-gray-100 active:bg-gray-200 active:scale-[0.92] disabled:opacity-30 disabled:cursor-not-allowed transition-[color,background-color,transform] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-gray-400"
              >
                {parseFileMutation.isPending
                  ? <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                  : <Paperclip className="w-4 h-4" aria-hidden="true" />
                }
              </button>

              <button
                onClick={handleExtract}
                disabled={!hasInputContent || projectText.length > TEXTAREA_MAX_CHARS || extractMutation.isPending}
                aria-label="Projektdetails auswerten"
                title="Projektdetails auswerten"
                className="w-9 h-9 rounded-full bg-blue-600 text-white flex items-center justify-center hover:bg-blue-700 active:bg-blue-800 active:scale-[0.92] disabled:opacity-30 disabled:cursor-not-allowed transition-[color,background-color,transform] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 focus-visible:ring-offset-2"
              >
                {extractMutation.isPending
                  ? <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                  : <ArrowUp className="w-4 h-4" aria-hidden="true" />
                }
              </button>
            </div>

            {/* Attachment chips */}
            {attachments.length > 0 && (
              <div className="mt-2 flex flex-wrap gap-2">
                {attachments.map((att) => (
                  <div key={att.filename} className="inline-flex items-center gap-2 px-3 py-1.5 bg-blue-50 border border-blue-200 rounded-lg text-sm text-blue-700">
                    <FileText className="w-3.5 h-3.5 flex-shrink-0" aria-hidden="true" />
                    <span className="font-medium">{att.filename}</span>
                    <span className="text-blue-400 text-xs">({att.text.length.toLocaleString('de-DE')} Zeichen)</span>
                    <button
                      type="button"
                      onClick={() => removeAttachment(att.filename)}
                      aria-label={`${att.filename} entfernen`}
                      className="ml-1 text-blue-400 hover:text-blue-600 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400 rounded transition-colors"
                    >
                      <X className="w-3.5 h-3.5" aria-hidden="true" />
                    </button>
                  </div>
                ))}
              </div>
            )}

            {/* File parse error */}
            {parseFileMutation.isError && (
              <div role="alert" className="mt-2 p-3 bg-red-50 border border-red-200 rounded-lg text-red-700 text-sm">
                {(parseFileMutation.error as { response?: { data?: { detail?: string } } })?.response?.data?.detail
                  ?? 'Datei konnte nicht gelesen werden. Bitte versuchen Sie es erneut.'}
              </div>
            )}

            {extractMutation.isError && (
              <div role="alert" className="mt-4 p-3 bg-red-50 border border-red-200 rounded-lg text-red-700 text-sm">
                Projektdetails konnten nicht ausgewertet werden. Bitte versuchen Sie es erneut.
              </div>
            )}
          </div>
        ) : (
          /* ── Step 2: Editable form with extracted fields ── */
          <form onSubmit={handleSubmit}>
            {/* Original description — sticky so it stays visible while scrolling through fields */}
            <div className="mb-6 sticky top-14 z-10 bg-white rounded-lg pb-2 shadow-sm">
              <div
                ref={descriptionRef}
                className="w-full px-4 py-3 border border-gray-300 rounded-lg bg-gray-50 text-gray-900 max-h-40 overflow-y-auto whitespace-pre-wrap shadow-sm"
                aria-label="Ursprüngliche Projektbeschreibung"
              >
                {projectText || <span className="text-gray-400">Keine Beschreibung vorhanden</span>}
              </div>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-2 gap-x-4 gap-y-5">
              {/* Applicant — nested / conditional (full width): pick the type, then its fields */}
              <div
                className={`md:col-span-2 p-4 rounded-lg border-l-4 transition-colors ${
                  !hasValue(applicantKind)
                    ? 'bg-amber-50 border-amber-400 border-r border-t border-b border-amber-200 hover:bg-amber-100'
                    : 'bg-white border-green-500 border border-green-200 hover:bg-green-50'
                }`}
                onMouseEnter={() => highlightQuote(applicantMeta?.kind?.quote)}
                onMouseLeave={() => highlightQuote(null)}
                onFocusCapture={() => highlightQuote(applicantMeta?.kind?.quote)}
                onBlurCapture={() => highlightQuote(null)}
              >
                <div className="flex items-center gap-1.5 mb-2">
                  <span id="applicant-label" className="text-sm font-medium text-gray-700">Antragsteller</span>
                  {hasValue(applicantKind) && <CheckCircle2 className="w-4 h-4 text-green-600" aria-hidden="true" />}
                </div>
                <p className="text-xs text-gray-500 mb-3">Wer stellt den Antrag?</p>

                <div role="group" aria-labelledby="applicant-label" className="flex flex-wrap items-center gap-4">
                  {APPLICANT_KINDS.map(([val, lbl]) => (
                    <label key={val} className="flex items-center gap-2 cursor-pointer">
                      <input
                        type="radio"
                        name="applicant-kind"
                        checked={applicantKind === val}
                        onChange={() => setApplicantKind(val)}
                        className="w-4 h-4 text-blue-600 focus-visible:ring-2 focus-visible:ring-blue-500"
                      />
                      <span className="text-sm text-gray-700">{lbl}</span>
                    </label>
                  ))}
                  {applicantKind && (
                    <button
                      type="button"
                      onClick={() => setApplicant(undefined)}
                      className="text-xs text-gray-500 hover:text-gray-700 underline ml-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-gray-400 rounded"
                    >
                      Zurücksetzen
                    </button>
                  )}
                </div>

                {/* Reasoning for the type determination itself (kind) */}
                <MetaLine meta={applicantMeta?.kind} />

                {/* Individual → age (own quote + reasoning) */}
                {applicantKind === 'individual' && (
                  <div
                    className="mt-3"
                    onMouseEnter={() => highlightQuote(applicantMeta?.age?.quote)}
                    onMouseLeave={() => highlightQuote(null)}
                    onFocusCapture={() => highlightQuote(applicantMeta?.age?.quote)}
                    onBlurCapture={() => highlightQuote(null)}
                  >
                    <label htmlFor="field-applicant-age" className="block text-sm font-medium text-gray-700 mb-1">Alter der antragstellenden Person</label>
                    <input
                      id="field-applicant-age"
                      type="number"
                      autoComplete="off"
                      value={applicant?.kind === 'individual' && applicant.age != null ? applicant.age : ''}
                      onChange={(e) => setApplicant({ kind: 'individual', age: e.target.value === '' ? undefined : Number(e.target.value) })}
                      className="input-field bg-transparent"
                      placeholder="z. B. 24"
                    />
                    <MetaLine meta={applicantMeta?.age} />
                  </div>
                )}

                {/* Organization → legal form + gemeinnützig (each with own quote + reasoning) */}
                {applicantKind === 'organization' && (
                  <div className="mt-3 space-y-3">
                    <div
                      onMouseEnter={() => highlightQuote(applicantMeta?.legal_form?.quote)}
                      onMouseLeave={() => highlightQuote(null)}
                      onFocusCapture={() => highlightQuote(applicantMeta?.legal_form?.quote)}
                      onBlurCapture={() => highlightQuote(null)}
                    >
                      <label htmlFor="field-legal-form" className="block text-sm font-medium text-gray-700 mb-1">Rechtsform</label>
                      <select
                        id="field-legal-form"
                        value={orgLegalForm ?? ''}
                        onChange={(e) => setOrg({ legal_form: (e.target.value || undefined) as LegalForm | undefined })}
                        className="input-field bg-transparent"
                      >
                        <option value="">— bitte wählen —</option>
                        {LEGAL_FORM_OPTIONS.map(([v, l]) => (
                          <option key={v} value={v}>{l}</option>
                        ))}
                      </select>
                      <MetaLine meta={applicantMeta?.legal_form} />
                    </div>
                    <div
                      onMouseEnter={() => highlightQuote(applicantMeta?.is_gemeinnuetzig?.quote)}
                      onMouseLeave={() => highlightQuote(null)}
                      onFocusCapture={() => highlightQuote(applicantMeta?.is_gemeinnuetzig?.quote)}
                      onBlurCapture={() => highlightQuote(null)}
                    >
                      <span id="gemeinnuetzig-label" className="block text-sm font-medium text-gray-700 mb-1">Gemeinnützig anerkannt?</span>
                      <div role="group" aria-labelledby="gemeinnuetzig-label" className="flex gap-4 items-center">
                        <label className="flex items-center gap-2 cursor-pointer">
                          <input type="radio" name="applicant-gemeinnuetzig" checked={orgGemeinnuetzig === true} onChange={() => setOrg({ is_gemeinnuetzig: true })} className="w-4 h-4 text-blue-600 focus-visible:ring-2 focus-visible:ring-blue-500" />
                          <span className="text-sm text-gray-700">Ja</span>
                        </label>
                        <label className="flex items-center gap-2 cursor-pointer">
                          <input type="radio" name="applicant-gemeinnuetzig" checked={orgGemeinnuetzig === false} onChange={() => setOrg({ is_gemeinnuetzig: false })} className="w-4 h-4 text-blue-600 focus-visible:ring-2 focus-visible:ring-blue-500" />
                          <span className="text-sm text-gray-700">Nein</span>
                        </label>
                        {orgGemeinnuetzig != null && (
                          <button type="button" onClick={() => setOrg({ is_gemeinnuetzig: undefined })} className="text-xs text-gray-500 hover:text-gray-700 underline ml-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-gray-400 rounded">Zurücksetzen</button>
                        )}
                      </div>
                      <MetaLine meta={applicantMeta?.is_gemeinnuetzig} />
                    </div>
                  </div>
                )}
              </div>

              {/* Location (NUTS) */}
              {(() => {
                const fieldId = 'field-location'
                const nuts = project.project_location_nuts?.trim()
                // The corpus is Germany-only; any non-DE code can't match anything meaningful.
                const outsideScope = !!nuts && !nuts.toUpperCase().startsWith('DE')
                return (
                  <div
                    className={`p-4 rounded-lg border-l-4 transition-colors ${
                      !hasValue(project.project_location_nuts) || outsideScope
                        ? 'bg-amber-50 border-amber-400 border-r border-t border-b border-amber-200 hover:bg-amber-100'
                        : 'bg-white border-green-500 border border-green-200 hover:bg-green-50'
                    }`}
                    onMouseEnter={() => highlightQuote(metadata.project_location_nuts?.quote)}
                    onMouseLeave={() => highlightQuote(null)}
                    onFocusCapture={() => highlightQuote(metadata.project_location_nuts?.quote)}
                    onBlurCapture={() => highlightQuote(null)}
                  >
                    <div className="flex items-center gap-1.5 mb-1">
                      <label htmlFor={fieldId} className="text-sm font-medium text-gray-700">Standort (NUTS-Code)</label>
                      <NutsHelp />
                      {hasValue(project.project_location_nuts) && !outsideScope && (
                        <CheckCircle2 className="w-4 h-4 text-green-600" aria-hidden="true" />
                      )}
                    </div>
                    <input
                      id={fieldId}
                      type="text"
                      name="project_location_nuts"
                      autoComplete="off"
                      spellCheck={false}
                      value={project.project_location_nuts || ''}
                      onChange={(e) => onProjectFieldChange('project_location_nuts', e.target.value || undefined)}
                      className="input-field bg-transparent"
                      placeholder="z. B. DE2 für Bayern"
                      aria-describedby={outsideScope ? `${fieldId}-scope` : undefined}
                    />
                    {outsideScope && (
                      <div id={`${fieldId}-scope`} role="status" className="mt-2 flex items-start gap-1.5 text-xs leading-snug text-amber-700">
                        <AlertTriangle className="w-3 h-3 mt-0.5 flex-shrink-0" aria-hidden="true" />
                        <span>Dieser Ort liegt außerhalb des Suchgebiets. Die Suche umfasst derzeit nur Förderprogramme in Deutschland.</span>
                      </div>
                    )}
                    <MetaLine meta={metadata.project_location_nuts} />
                  </div>
                )
              })()}

              <BooleanField
                id="field-project-started"
                label="Projekt hat bereits begonnen"
                description="Wurde mit dem Projekt schon begonnen?"
                value={project.project_has_started}
                reasoning={metadata.project_has_started?.reasoning}
                onChange={(value) => onProjectFieldChange('project_has_started', value)}
                onHighlight={() => highlightQuote(metadata.project_has_started?.quote)}
                onClearHighlight={() => highlightQuote(null)}
              />

              <BooleanField
                id="field-project-noncommercial"
                label="Projekt ist nicht kommerziell"
                description="Ist das Projekt selbst nicht auf Gewinn ausgerichtet?"
                value={project.project_is_noncommercial}
                reasoning={metadata.project_is_noncommercial?.reasoning}
                onChange={(value) => onProjectFieldChange('project_is_noncommercial', value)}
                onHighlight={() => highlightQuote(metadata.project_is_noncommercial?.quote)}
                onClearHighlight={() => highlightQuote(null)}
              />
            </div>{/* end grid */}

            {/* Action Buttons */}
            <div className="flex justify-end gap-2 mt-6">
              <button
                type="button"
                onClick={onStartOver}
                disabled={isSearching}
                aria-label="Neu beginnen"
                title="Neu beginnen"
                className="w-9 h-9 rounded-full border border-gray-300 text-gray-500 flex items-center justify-center hover:bg-gray-100 active:bg-gray-200 active:scale-[0.92] disabled:opacity-30 disabled:cursor-not-allowed transition-[color,background-color,transform] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-gray-400"
              >
                <RotateCcw className="w-4 h-4" aria-hidden="true" />
              </button>

              <button
                type="submit"
                disabled={isSearching}
                aria-label="Passende Programme suchen"
                title="Passende Programme suchen"
                className="w-9 h-9 rounded-full bg-blue-600 text-white flex items-center justify-center hover:bg-blue-700 active:bg-blue-800 active:scale-[0.92] disabled:opacity-30 disabled:cursor-not-allowed transition-[color,background-color,transform] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 focus-visible:ring-offset-2"
              >
                {isSearching
                  ? <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
                  : <Search className="w-4 h-4" aria-hidden="true" />
                }
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  )
}
