/** Shared breadcrumb, skeleton and error states for the two audit views. */
import { useEffect } from 'react';
import { AlertOctagon, ChevronRight, FileSearch, Home, LayoutPanelLeft, RefreshCw } from 'lucide-react';
import { usePresets, type AuditState } from '../hooks/useAudit';
import { handleLinkClick, paths } from '../lib/router';
import type { AuditEnvelope } from '../types/forensics';
import { SourceBadge, Spinner } from '../components/ui';

export function Breadcrumbs({ envelope, view }: { envelope: AuditEnvelope; view: 'audit' | 'dossier' }) {
  const { report } = envelope;
  return (
    <div className="z-30 border-b border-hairline bg-white/90 backdrop-blur lg:sticky lg:top-16">
      <div className="mx-auto flex max-w-[1600px] flex-wrap items-center gap-x-3 gap-y-2 px-4 py-2.5 sm:px-6">
        <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1.5 text-[12.5px]">
          <a
            href={paths.landing()}
            onClick={(e) => handleLinkClick(e, paths.landing())}
            className="text-teal hover:text-teal-hover"
            aria-label="Home"
          >
            <Home className="h-3.5 w-3.5" />
          </a>
          <ChevronRight className="h-3.5 w-3.5 text-ink-faint" aria-hidden />
          <span className="text-teal">Audit Sessions</span>
          <ChevronRight className="h-3.5 w-3.5 text-ink-faint" aria-hidden />
          <span className="truncate font-medium text-ink">
            Session #{report.session_code} ({report.title})
          </span>
        </nav>
        <span className="pill pill-neutral font-mono text-[10.5px] uppercase">
          Status: {report.status === 'complete' ? 'Audit complete // evidence preserved' : report.status}
        </span>
        <SourceBadge source={envelope.source} />
        <div className="ml-auto inline-flex rounded-lg border border-hairline bg-white p-0.5" role="group" aria-label="View">
          <a
            href={paths.audit(report.audit_id)}
            onClick={(e) => handleLinkClick(e, paths.audit(report.audit_id))}
            aria-current={view === 'audit' ? 'page' : undefined}
            className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[12px] font-medium ${
              view === 'audit' ? 'bg-ink text-white' : 'text-ink-muted hover:text-ink'
            }`}
          >
            <LayoutPanelLeft className="h-3.5 w-3.5" aria-hidden /> Journey &amp; Findings
          </a>
          <a
            href={paths.dossier(report.audit_id)}
            onClick={(e) => handleLinkClick(e, paths.dossier(report.audit_id))}
            aria-current={view === 'dossier' ? 'page' : undefined}
            className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[12px] font-medium ${
              view === 'dossier' ? 'bg-ink text-white' : 'text-ink-muted hover:text-ink'
            }`}
          >
            <FileSearch className="h-3.5 w-3.5" aria-hidden /> Screen Proof &amp; Dossier
          </a>
        </div>
      </div>
    </div>
  );
}

export function WorkbenchSkeleton() {
  return (
    <div className="mx-auto max-w-[1600px] px-4 py-5 sm:px-6" aria-busy="true" aria-label="Loading audit">
      <div className="skeleton mb-5 h-5 w-80" />
      <div className="grid gap-5 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <div className="panel p-5">
          <div className="skeleton h-5 w-64" />
          <div className="mt-6 flex gap-10">
            {[0, 1, 2].map((i) => (
              <div key={i} className="skeleton h-[340px] w-[168px]" />
            ))}
          </div>
          <div className="skeleton mt-6 h-12 w-full" />
          <div className="skeleton mt-4 h-28 w-full" />
        </div>
        <div className="panel p-5">
          <div className="skeleton h-5 w-56" />
          <div className="mt-5 grid grid-cols-3 gap-2.5">
            {[0, 1, 2].map((i) => (
              <div key={i} className="skeleton h-24" />
            ))}
          </div>
          <div className="skeleton mt-5 h-8 w-full" />
          <div className="skeleton mt-4 h-36 w-full" />
          <div className="skeleton mt-3 h-36 w-full" />
        </div>
      </div>
    </div>
  );
}

export function AuditProcessing({ auditId, onRetry }: { auditId: string; onRetry: () => void }) {
  useEffect(() => {
    const timer = window.setTimeout(onRetry, 3000);
    return () => window.clearTimeout(timer);
  }, [onRetry]);
  return (
    <div className="mx-auto max-w-xl px-4 py-20 text-center">
      <Spinner className="mx-auto h-8 w-8 text-teal" />
      <h1 className="mt-4 text-lg font-semibold text-ink">Analysis in progress</h1>
      <p className="mt-1 text-sm text-ink-muted">
        Audit <span className="font-mono">{auditId}</span> is still being processed. This page refreshes automatically.
      </p>
    </div>
  );
}

export function AuditError({
  state,
  auditId,
  onRetry,
}: {
  state: Extract<AuditState, { status: 'error' }>;
  auditId: string;
  onRetry: () => void;
}) {
  const { presets } = usePresets();
  return (
    <div className="mx-auto max-w-2xl px-4 py-16">
      <div className="panel p-6">
        <div className="flex items-start gap-3">
          <AlertOctagon className="mt-0.5 h-6 w-6 shrink-0 text-cherry" aria-hidden />
          <div>
            <h1 className="text-lg font-semibold text-ink">{state.notFound ? 'Audit not found' : 'Could not load this audit'}</h1>
            <p className="mt-1 text-sm text-ink-muted">
              {state.notFound ? `No audit with ID “${auditId}” exists in the evidence store.` : state.message}
            </p>
          </div>
        </div>
        <div className="mt-5 flex flex-wrap gap-2">
          <button type="button" onClick={onRetry} className="btn-primary">
            <RefreshCw className="h-4 w-4" aria-hidden /> Try again
          </button>
          <a href={paths.landing()} onClick={(e) => handleLinkClick(e, paths.landing())} className="btn-outline">
            Start a new audit
          </a>
        </div>
        {presets.length > 0 && (
          <div className="mt-6 border-t border-hairline pt-4">
            <p className="eyebrow mb-2">Open a seeded reference case study instead</p>
            <div className="flex flex-wrap gap-2">
              {presets.map((p) => (
                <a
                  key={p.id}
                  href={paths.audit(p.id)}
                  onClick={(e) => handleLinkClick(e, paths.audit(p.id))}
                  className="pill pill-teal py-1 hover:bg-teal hover:text-white"
                >
                  {p.title}
                </a>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export function pickInitialFrame(envelope: AuditEnvelope): string {
  const frames = envelope.report.frames;
  return (frames.find((f) => f.boxes.length > 0) ?? frames[0])?.frame_id ?? '';
}
