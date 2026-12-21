import { FileText, Globe, ExternalLink } from 'lucide-react'

export interface ReferenceItem {
  title?: string
  url: string
  type?: 'html' | 'pdf'
}

function hostOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return url
  }
}

/* Sources/references rendered as compact cards: a type icon (PDF vs. web), the
   title, and the domain. Shared by the search ProgramCard and the admin panel.
   Self-hides when there is nothing to show. */
export default function References({
  items,
  heading,
}: {
  items: ReferenceItem[] | null | undefined
  heading?: string
}) {
  if (!items || items.length === 0) return null
  return (
    <div>
      {heading && <h5 className="text-sm font-medium text-gray-700 mb-2">{heading}</h5>}
      <ul className="grid gap-2 sm:grid-cols-2">
        {items.map((s, i) => {
          // Treat anything tagged pdf OR ending in .pdf as a document, so a
          // mistyped/absent type still gets the document icon.
          const isPdf = s.type === 'pdf' || /\.pdf(\?|#|$)/i.test(s.url)
          const Icon = isPdf ? FileText : Globe
          return (
            <li key={`${s.url}-${i}`}>
              <a
                href={s.url}
                target="_blank"
                rel="noopener noreferrer"
                className="group flex items-center gap-3 rounded-lg border border-gray-200 bg-white px-3 py-2 hover:border-blue-300 hover:bg-blue-50/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 transition-colors"
              >
                <span
                  className="flex-shrink-0 w-8 h-8 rounded-md flex items-center justify-center bg-blue-50 text-blue-600"
                  aria-hidden="true"
                >
                  <Icon className="w-4 h-4" />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block text-sm font-medium text-gray-900 truncate group-hover:text-blue-700">
                    {s.title || hostOf(s.url)}
                  </span>
                  <span className="block text-xs text-gray-400 truncate">{hostOf(s.url)}</span>
                </span>
                <ExternalLink
                  className="w-3.5 h-3.5 flex-shrink-0 text-gray-300 group-hover:text-blue-400 transition-colors"
                  aria-hidden="true"
                />
              </a>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
