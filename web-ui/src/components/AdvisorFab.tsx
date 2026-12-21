import { Sparkles } from 'lucide-react'
import { useAdvisor } from '../hooks/useAdvisor'

/**
 * Floating advisor button. State-aware:
 *  - If a session (or a pending lazy chat) exists and panel is hidden →
 *    "fortsetzen" (restore that conversation).
 *  - Otherwise → "fragen" (open a fresh empty project_chat, lazily — the
 *    backend session is only created once the user sends the first
 *    message, so we don't waste an LLM round-trip if they close the panel
 *    without typing).
 *
 * Caller (App.tsx) decides WHEN to render this (only on step 3). The
 * component itself just smoothly fades when the panel is open.
 */
export default function AdvisorFab({ projectText }: { projectText: string }) {
  const {
    isOpen,
    sessionId,
    pendingScenario,
    openProjectChat,
    reopen,
  } = useAdvisor()

  const hasActiveOrPending = sessionId !== null || pendingScenario !== null
  const canOpenFresh = projectText.trim().length > 0

  const label = hasActiveOrPending
    ? 'KI-Berater fortsetzen'
    : 'KI-Berater fragen'
  const tooltip = !hasActiveOrPending && !canOpenFresh
    ? 'Projektbeschreibung fehlt'
    : label

  const disabled = !hasActiveOrPending && !canOpenFresh
  // Hide while panel is open — keeps the entry/exit choreography clean.
  const visible = !isOpen

  const handleClick = () => {
    if (hasActiveOrPending) {
      reopen()
    } else {
      openProjectChat({ projectText })
    }
  }

  return (
    <button
      type="button"
      onClick={handleClick}
      disabled={disabled}
      aria-label={label}
      title={tooltip}
      className={`fixed bottom-6 right-6 z-30 inline-flex items-center justify-center w-14 h-14 rounded-full bg-gradient-to-br from-purple-500 to-purple-700 text-white shadow-xl ring-1 ring-purple-300 hover:shadow-2xl hover:scale-105 active:scale-95 disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:scale-100 disabled:hover:shadow-xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-purple-400 focus-visible:ring-offset-2 transition-all ${
        visible
          ? 'opacity-100 translate-y-0 pointer-events-auto'
          : 'opacity-0 translate-y-4 pointer-events-none'
      }`}
    >
      <Sparkles className="w-6 h-6" aria-hidden="true" />
    </button>
  )
}
