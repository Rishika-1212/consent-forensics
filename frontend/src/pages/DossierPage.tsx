import { useEffect, useState } from 'react';
import { ArrowRight, Share2 } from 'lucide-react';
import EvidenceBoundingViewer from '../components/EvidenceBoundingViewer';
import { CustodyTable, DossierActionBar, KpiStrip, LedgerTable } from '../components/LegalInspectorPanel';
import { useToast } from '../components/Toaster';
import { getClause } from '../constants/ccpaClauses';
import { useAudit } from '../hooks/useAudit';
import { copyText } from '../lib/browser';
import { handleLinkClick, paths } from '../lib/router';
import type { AuditEnvelope } from '../types/forensics';
import { AuditError, AuditProcessing, Breadcrumbs, WorkbenchSkeleton, pickInitialFrame } from './WorkbenchChrome';

function ShareButton({ auditId, title }: { auditId: string; title: string }) {
  const toast = useToast();
  return (
    <button
      type="button"
      className="btn-outline-teal py-3 sm:w-52"
      onClick={async () => {
        const url = `${window.location.origin}${paths.audit(auditId)}`;
        if (navigator.share && window.matchMedia('(pointer: coarse)').matches) {
          try {
            await navigator.share({ title: `Consent-Forensics audit: ${title}`, url });
            return;
          } catch {
            /* user dismissed the share sheet; fall back to copying */
          }
        }
        const ok = await copyText(url);
        if (ok) toast.success({ title: 'Audit link copied', description: url });
        else toast.error({ title: 'Could not copy the link', description: url });
      }}
    >
      <Share2 className="h-4 w-4" aria-hidden /> Share Audit Link
    </button>
  );
}

function Dossier({ envelope }: { envelope: AuditEnvelope }) {
  const { report } = envelope;
  const [selectedFrameId, setSelectedFrameId] = useState(() => pickInitialFrame(envelope));

  useEffect(() => setSelectedFrameId(pickInitialFrame(envelope)), [envelope]);

  const cited = Array.from(new Set(report.violations.map((v) => v.clause_id)));
  const h = report.hindi_summary;

  return (
    <>
      <Breadcrumbs envelope={envelope} view="dossier" />
      <main className="mx-auto max-w-[1600px] px-4 py-5 sm:px-6">
        <div className="grid items-start gap-5 lg:grid-cols-2">
          <section className="panel" aria-label="Interactive screen proof inspector">
            <div className="panel-header">
              <div>
                <h2 className="panel-title">Interactive Screen Proof Inspector</h2>
                <p className="eyebrow mt-0.5">Hover a box to inspect element attributes</p>
              </div>
            </div>
            <div className="p-4 sm:p-5">
              <EvidenceBoundingViewer report={report} selectedFrameId={selectedFrameId} onSelectFrame={setSelectedFrameId} variant="full" />
            </div>
          </section>

          <section className="panel flex flex-col" aria-label="NCH complaint dossier and price-drift ledger">
            <div className="panel-header">
              <h2 className="panel-title">NCH Complaint Dossier &amp; Price-Drift Ledger</h2>
            </div>
            <div className="space-y-5 p-4 sm:p-5">
              <KpiStrip report={report} />

              <div>
                <p className="eyebrow mb-2">Price-drift ledger</p>
                <LedgerTable report={report} />
              </div>

              <div className="rounded-lg border border-gold-line border-l-4 border-l-gold bg-gold-tint/70 p-4">
                <p className="eyebrow text-gold">Hindi consumer summary</p>
                <p className="mt-1.5 text-[14.5px] leading-[1.85] text-ink" lang="hi">
                  <span className="font-semibold">हिंदी सारांश: </span>
                  {h.lead}
                </p>
              </div>

              <div>
                <p className="eyebrow mb-2">Statutory references</p>
                <div className="flex flex-wrap gap-1.5">
                  {cited.map((id) => {
                    const clause = getClause(id);
                    return (
                      <span key={id} className="pill pill-neutral font-mono text-[11px]" title={clause.definition}>
                        [{clause.citation.replace(/: .*/, '')}]
                      </span>
                    );
                  })}
                </div>
              </div>

              <div>
                <p className="eyebrow mb-2">Chain of custody · SHA-256</p>
                <CustodyTable report={report} />
              </div>

              <a
                href={paths.audit(report.audit_id)}
                onClick={(e) => handleLinkClick(e, paths.audit(report.audit_id))}
                className="inline-flex items-center gap-1 text-[12.5px] font-semibold text-teal hover:text-teal-hover"
              >
                Back to visual journey &amp; plain-language findings <ArrowRight className="h-3.5 w-3.5" aria-hidden />
              </a>
            </div>
            <DossierActionBar report={report} secondary={<ShareButton auditId={report.audit_id} title={report.title} />} />
          </section>
        </div>
      </main>
    </>
  );
}

export default function DossierPage({ auditId }: { auditId: string }) {
  const { state, reload } = useAudit(auditId);
  if (state.status === 'loading') return <WorkbenchSkeleton />;
  if (state.status === 'processing') return <AuditProcessing auditId={state.auditId} onRetry={reload} />;
  if (state.status === 'error') return <AuditError state={state} auditId={auditId} onRetry={reload} />;
  return <Dossier envelope={state.envelope} />;
}
