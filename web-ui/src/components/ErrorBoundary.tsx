import { Component, ErrorInfo, ReactNode } from 'react'
import { AlertTriangle } from 'lucide-react'

interface Props {
  children: ReactNode
}

interface State {
  hasError: boolean
  error: Error | null
}

class ErrorBoundary extends Component<Props, State> {
  public state: State = {
    hasError: false,
    error: null,
  }

  public static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error }
  }

  public componentDidCatch(error: Error, errorInfo: ErrorInfo) {
    console.error('Uncaught error:', error, errorInfo)
  }

  public render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen flex items-center justify-center bg-gray-50 px-4">
          <div className="max-w-2xl w-full">
            <div className="bg-red-50 border border-red-200 rounded-lg p-6">
              <div className="flex items-center gap-3 mb-4">
                <AlertTriangle className="w-8 h-8 text-red-600" />
                <h1 className="text-2xl font-bold text-red-900">
                  Etwas ist schiefgelaufen
                </h1>
              </div>

              <p className="text-red-700 mb-4">
                Die Anwendung hat einen Fehler festgestellt und konnte sich nicht erholen.
              </p>

              {this.state.error && (
                <div className="bg-white rounded border border-red-300 p-4 mb-4">
                  <p className="text-sm font-mono text-red-800 mb-2">
                    <strong>Fehler:</strong> {this.state.error.message}
                  </p>
                  {this.state.error.stack && (
                    <pre className="text-xs text-gray-600 overflow-auto max-h-64">
                      {this.state.error.stack}
                    </pre>
                  )}
                </div>
              )}

              <button
                onClick={() => window.location.reload()}
                className="btn-primary"
              >
                Seite neu laden
              </button>
            </div>
          </div>
        </div>
      )
    }

    return this.props.children
  }
}

export default ErrorBoundary
