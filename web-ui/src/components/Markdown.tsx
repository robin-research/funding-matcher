import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'

/* Program descriptions are authored as Markdown (scraper output). Render them with
   light Tailwind styling — no @tailwindcss/typography plugin is installed, so we map
   the common elements explicitly. Shared by the search ProgramCard and the admin panel. */
const COMPONENTS = {
  h1: (p: any) => <h1 className="text-lg font-bold text-gray-900 mt-3 mb-1" {...p} />,
  h2: (p: any) => <h2 className="text-base font-semibold text-gray-900 mt-3 mb-1" {...p} />,
  h3: (p: any) => <h3 className="text-sm font-semibold text-gray-800 mt-2 mb-1" {...p} />,
  p: (p: any) => <p className="text-sm text-gray-700 leading-relaxed mb-2" {...p} />,
  ul: (p: any) => <ul className="list-disc ml-5 text-sm text-gray-700 mb-2 space-y-0.5" {...p} />,
  ol: (p: any) => <ol className="list-decimal ml-5 text-sm text-gray-700 mb-2 space-y-0.5" {...p} />,
  li: (p: any) => <li className="leading-relaxed" {...p} />,
  a: (p: any) => <a className="text-blue-600 underline" target="_blank" rel="noopener noreferrer" {...p} />,
  strong: (p: any) => <strong className="font-semibold text-gray-900" {...p} />,
  table: (p: any) => <table className="text-sm border-collapse my-2" {...p} />,
  th: (p: any) => <th className="border border-gray-200 px-2 py-1 text-left bg-gray-50" {...p} />,
  td: (p: any) => <td className="border border-gray-200 px-2 py-1" {...p} />,
}

export default function Markdown({ children }: { children: string }) {
  return (
    <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>
      {children}
    </ReactMarkdown>
  )
}
