import { Component, type ErrorInfo, type ReactNode } from 'react';
import { AlertOctagon, Home, RotateCcw } from 'lucide-react';

interface State {
  error: Error | null;
}

/** Last-resort guard so a render fault never leaves the user on a blank screen. */
export default class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error('[Consent-Forensics] Unhandled render error', error, info.componentStack);
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div className="flex min-h-screen items-center justify-center bg-paper p-6">
        <div className="panel w-full max-w-lg p-6">
          <div className="flex items-start gap-3">
            <AlertOctagon className="mt-0.5 h-6 w-6 shrink-0 text-cherry" aria-hidden />
            <div>
              <h1 className="text-lg font-semibold text-ink">The workbench hit an unexpected error</h1>
              <p className="mt-1 text-sm text-ink-muted">
                Your evidence has not been modified. Reload the page, or return to the audit intake to open a case study.
              </p>
              <pre className="mt-3 max-h-32 overflow-auto rounded-md bg-paper-deep p-2 font-mono text-[11px] text-ink-soft">
                {error.message}
              </pre>
            </div>
          </div>
          <div className="mt-5 flex flex-wrap gap-2">
            <button type="button" className="btn-primary" onClick={() => window.location.reload()}>
              <RotateCcw className="h-4 w-4" aria-hidden /> Reload
            </button>
            <button type="button" className="btn-outline" onClick={() => window.location.assign('/')}>
              <Home className="h-4 w-4" aria-hidden /> Audit intake
            </button>
          </div>
        </div>
      </div>
    );
  }
}
