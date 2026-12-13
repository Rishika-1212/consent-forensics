import { useId, useMemo, useState, type KeyboardEvent, type ReactNode } from 'react';
import {
  ArrowRight,
  BookOpenText,
  ChevronDown,
  Download,
  FileCheck2,
  Fingerprint,
  Languages,
  ListChecks,
  ScanSearch,
  ShieldCheck,
  TrendingUp,
} from 'lucide-react';
import { CCPA_NOTIFICATION, getClause, isCcpaClause, NCH_CHANNELS } from '../constants/ccpaClauses';
import { useDossierDownload } from '../hooks/useDossierDownload';
import { getUploadHashes } from '../lib/browser';
import { formatINR, formatIST, formatPct, shortHash } from '../lib/format';
import { handleLinkClick, paths } from '../lib/router';
import type { AuditReport, EvidenceRef, ScreenFrame, Violation } from '../types/forensics';
import EvidenceBoundingViewer from './EvidenceBoundingViewer';
import { CopyButton, SeverityGauge, Spinner, frameSrc, severityTone } from './ui';

export type InspectorTab = 'violations' | 'evidence' | 'hindi' | 'dossier';

interface LegalInspectorPanelProps {
  report: AuditReport;
  selectedFrameId: string;
  onSelectFrame: (frameId: string) => void;
  activeTab: InspectorTab;
  onTabChange: (tab: InspectorTab) => void;
  focusBoxId: string | null;
  onFocusEvidence: (ref: EvidenceRef) => void;
}

const TABS: { id: InspectorTab; label: string; icon: typeof ListChecks; lang?: string }[] = [
  { id: 'violations', label: 'What Happened', icon: ListChecks },
  { id: 'evidence', label: 'Screen Proof', icon: ScanSearch },
  { id: 'hindi', label: 'हिंदी में समझें', icon: Languages, lang: 'hi' },
  { id: 'dossier', label: 'NCH PDF Dossier', icon: FileCheck2 },
];

export function frictionWord(score: number): string {
  if (score >= 9) return 'Severe';
  if (score >= 7) return 'High';
  if (score >= 4) return 'Moderate';
  return 'Low';
}

export function ccpaViolationCount(report: AuditReport): number {
  return new Set(report.violations.filter((v) => isCcpaClause(v.clause_id)).map((v) => v.clause_id)).size;
}

/* ------------------------------ KPI strip ------------------------------ */

export function KpiStrip({ report, compact = false }: { report: AuditReport; compact?: boolean }) {
  const { price_drift: drift, choice_asymmetry: cai } = report;
  const ccpa = ccpaViolationCount(report);
  const hasDpdp = report.violations.some((v) => v.clause_id === 'DPDP-6-4');
  const tiles: { overline: string; label: string; value: ReactNode; sub: string; tone: string }[] = [
    {
      overline: 'Price drift',
      label: 'Extra Charged',
      value: (
        <span className="whitespace-nowrap">
          {formatINR(drift.delta_inr, { signed: true })}
          {drift.delta_inr > 0 && <TrendingUp className="ml-1 inline h-4 w-4 align-baseline" aria-hidden />}
        </span>
      ),
      sub: `${formatINR(drift.base_inr)} → ${formatINR(drift.final_inr)} (${formatPct(drift.delta_pct)})`,
      tone: drift.delta_inr > 0 ? 'text-cherry' : 'text-ink',
    },
    {
      overline: 'Choice asymmetry index',
      label: 'Friction to Opt-Out',
      value: (
        <>
          <span className="whitespace-nowrap">{frictionWord(cai.score)}</span>{' '}
          <span className="whitespace-nowrap">({cai.score.toFixed(1)}/10)</span>
        </>
      ),
      sub: cai.verdict,
      tone: cai.score >= 7 ? 'text-gold' : 'text-ink',
    },
    {
      overline: 'Violations',
      label: 'Violations',
      value: `${ccpa} of ${report.analyzed_pattern_count || 8}`,
      sub: `CCPA Annexure 1 Clauses detected${hasDpdp ? ' + DPDP Sec 6(4)' : ''}`,
      tone: ccpa > 0 ? 'text-cherry' : 'text-teal',
    },
  ];
  return (
    <div className={`grid gap-2.5 ${compact ? 'grid-cols-3' : 'grid-cols-1 sm:grid-cols-3'}`}>
      {tiles.map((tile) => (
        <div key={tile.overline} className="rounded-lg border border-hairline bg-paper/50 px-3.5 py-3">
          <p className="eyebrow">{tile.overline}</p>
          <p className="mt-1 text-[12.5px] text-ink-muted">{tile.label}:</p>
          <p className={`text-[20px] font-semibold leading-tight tracking-tight tabular-nums ${tile.tone}`}>{tile.value}</p>
          <p className="mt-1 text-[11px] leading-snug text-ink-muted">{tile.sub}</p>
        </div>
      ))}
    </div>
  );
}

/* ------------------------------ Evidence crop ------------------------------ */

export function EvidenceCrop({ frame, boxId, height = 64 }: { frame: ScreenFrame; boxId: string; height?: number }) {
  const box = frame.boxes.find((b) => b.box_id === boxId);
  const src = frameSrc(frame);
  if (!box || !src) return null;
  const pad = 22;
  const vx = Math.max(0, box.x - pad);
  const vy = Math.max(0, box.y - pad);
  const vw = Math.min(frame.width - vx, box.width + pad * 2);
  const vh = Math.min(frame.height - vy, box.height + pad * 2);
  const color = severityTone(box.severity) === 'cherry' ? '#DC2626' : '#B45309';
  return (
    <svg
      viewBox={`${vx} ${vy} ${vw} ${vh}`}
      preserveAspectRatio="xMidYMid meet"
      className="w-full rounded-md border border-hairline bg-white"
      style={{ height }}
      role="img"
      aria-label={`Cropped evidence: ${box.label}`}
    >
      <image href={src} x={0} y={0} width={frame.width} height={frame.height} preserveAspectRatio="none" />
      <rect x={box.x} y={box.y} width={box.width} height={box.height} rx={4} fill={`${color}14`} stroke={color} strokeWidth={2.5} />
    </svg>
  );
}

/* ------------------------------ Violation card ------------------------------ */

function ViolationCard({
  violation,
  report,
  onFocusEvidence,
}: {
  violation: Violation;
  report: AuditReport;
  onFocusEvidence: (ref: EvidenceRef) => void;
}) {
  const [open, setOpen] = useState(false);
  const clause = getClause(violation.clause_id);
  const tone = severityTone(violation.severity);
  const exhibits = violation.evidence
    .map((ref) => ({ ref, frame: report.frames.find((f) => f.frame_id === ref.frame_id) }))
    .filter((e): e is { ref: EvidenceRef; frame: ScreenFrame } => !!e.frame);

  return (
    <article
      className={`relative overflow-hidden rounded-lg border ${
        tone === 'cherry' ? 'border-cherry-line bg-cherry-tint' : 'border-gold-line bg-gold-tint/60'
      }`}
    >
      <span className={`absolute inset-y-0 left-0 w-1 ${tone === 'cherry' ? 'bg-cherry' : 'bg-gold'}`} aria-hidden />
      <div className="py-3.5 pl-5 pr-4">
        <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-1.5">
          <h3 className="text-[14.5px] font-semibold leading-snug text-ink">{clause.citation}</h3>
          <div className="flex items-center gap-3">
            <SeverityGauge severity={violation.severity} />
            <span className="font-mono text-[10.5px] text-ink-faint">{Math.round(violation.confidence * 100)}% conf.</span>
          </div>
        </div>
        <p className="mt-0.5 font-mono text-[10.5px] uppercase tracking-wider text-ink-faint">
          {clause.code} · {violation.title}
        </p>
        <p className="mt-2 text-[13.5px] leading-relaxed text-ink-soft">{violation.summary}</p>
        {violation.rupee_impact_inr > 0 && (
          <p className="mt-2">
            <span className="pill pill-cherry font-mono">Monetary impact: {formatINR(violation.rupee_impact_inr, { signed: true })}</span>
          </p>
        )}

        {exhibits.length > 0 && (
          <div className="mt-3 space-y-2">
            {exhibits.map(({ ref, frame }) => {
              const box = frame.boxes.find((b) => b.box_id === ref.box_id);
              return (
                <div key={`${ref.frame_id}-${ref.box_id}`} className="rounded-md border border-hairline bg-white/80 p-2">
                  <EvidenceCrop frame={frame} boxId={ref.box_id} />
                  <div className="mt-1.5 flex flex-wrap items-center gap-2">
                    <span className="text-[11.5px] font-medium text-ink">
                      Frame {frame.index} · {box?.label ?? frame.title}
                    </span>
                    <span className="ml-auto inline-flex items-center gap-1.5">
                      <Fingerprint className="h-3.5 w-3.5 text-ink-faint" aria-hidden />
                      <code className="font-mono text-[10.5px] text-ink-muted" title={frame.sha256}>
                        {shortHash(frame.sha256)}
                      </code>
                      <CopyButton value={frame.sha256} compact label="Copy SHA-256" />
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => onFocusEvidence(ref)}
                    className="mt-1 inline-flex items-center gap-1 text-[11.5px] font-semibold text-teal hover:text-teal-hover"
                  >
                    Inspect in Screen Proof <ArrowRight className="h-3 w-3" aria-hidden />
                  </button>
                </div>
              );
            })}
          </div>
        )}

        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="mt-3 inline-flex items-center gap-1 text-[12px] font-semibold text-ink-soft hover:text-ink"
        >
          <BookOpenText className="h-3.5 w-3.5" aria-hidden />
          Forensic breakdown &amp; statutory text
          <ChevronDown className={`h-3.5 w-3.5 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden />
        </button>
        {open && (
          <div className="mt-2 space-y-2 rounded-md border border-hairline bg-white/80 p-3 text-[12.5px] leading-relaxed text-ink-soft">
            <p>
              <span className="font-semibold text-ink">Forensic basis. </span>
              {violation.mechanism}
            </p>
            <p>
              <span className="font-semibold text-ink">{clause.citation}. </span>
              {clause.definition}
            </p>
            {clause.exceptions.length > 0 && (
              <p className="text-ink-muted">
                <span className="font-semibold">Exceptions: </span>
                {clause.exceptions.join('; ')}.
              </p>
            )}
          </div>
        )}
        <p className="mt-3 text-[11px] text-ink-faint">
          {clause.instrument}
          {isCcpaClause(clause.id) ? ` · ${CCPA_NOTIFICATION}` : ''}
        </p>
      </div>
    </article>
  );
}

/* ------------------------------ Tabs ------------------------------ */

function HindiSummaryTab({ report }: { report: AuditReport }) {
  const h = report.hindi_summary;
  const fullText = [h.title, h.lead, ...h.points.map((p, i) => `${i + 1}. ${p.text}`), h.remedy].join('\n\n');
  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-gold-line bg-gold-tint/70 p-4" lang="hi">
        <div className="flex items-start justify-between gap-3">
          <p className="eyebrow text-gold" lang="en">
            Hindi consumer summary
          </p>
          <CopyButton value={fullText} label="Copy" />
        </div>
        <h3 className="mt-1 text-[18px] font-semibold text-ink">{h.title}</h3>
        <p className="mt-2 text-[15px] leading-[1.85] text-ink">{h.lead}</p>
        {report.price_drift.delta_inr > 0 && (
          <p className="mt-3 inline-flex flex-wrap items-baseline gap-2 rounded-md bg-white/80 px-3 py-2">
            <span className="text-[13.5px] text-ink-muted">कुल अतिरिक्त वसूली:</span>
            <span className="font-mono text-[20px] font-semibold text-cherry" lang="en">
              {formatINR(report.price_drift.delta_inr, { signed: true })}
            </span>
          </p>
        )}
      </div>
      <ol className="space-y-2.5" lang="hi">
        {h.points.map((point, i) => {
          const clause = point.clause_id ? getClause(point.clause_id) : null;
          return (
            <li key={point.text} className="flex gap-3 rounded-lg border border-hairline bg-white p-3">
              <span
                className="grid h-6 w-6 shrink-0 place-items-center rounded-full bg-ink font-mono text-[11px] font-bold text-white"
                lang="en"
              >
                {i + 1}
              </span>
              <div className="min-w-0">
                <p className="text-[14.5px] leading-[1.8] text-ink">{point.text}</p>
                {clause && (
                  <p className="mt-1 text-[12px] text-ink-muted">
                    {clause.nameHi} ·{' '}
                    <span className="font-mono text-[11px]" lang="en">
                      {clause.shortCitation}
                    </span>
                  </p>
                )}
              </div>
            </li>
          );
        })}
      </ol>
      <div className="flex gap-3 rounded-lg border border-teal-line bg-teal-tint/60 p-3.5" lang="hi">
        <ShieldCheck className="mt-1 h-4 w-4 shrink-0 text-teal" aria-hidden />
        <p className="text-[14px] leading-[1.8] text-ink">{h.remedy}</p>
      </div>
    </div>
  );
}

export function LedgerTable({ report }: { report: AuditReport }) {
  return (
    <div className="overflow-hidden rounded-lg border border-hairline">
      <table className="w-full text-left text-[12.5px]">
        <thead className="bg-paper text-[11px] uppercase tracking-wider text-ink-muted">
          <tr>
            <th scope="col" className="px-3 py-2 font-semibold">
              Item
            </th>
            <th scope="col" className="px-3 py-2 text-right font-semibold">
              Amount
            </th>
            <th scope="col" className="hidden px-3 py-2 font-semibold sm:table-cell">
              Description
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-hairline bg-white">
          {report.ledger.map((entry) => {
            const isTotal = entry.kind === 'total';
            const isAddition = entry.kind === 'addition';
            return (
              <tr key={entry.entry_id} className={isTotal ? 'bg-paper/70' : undefined}>
                <td className={`px-3 py-2 ${isTotal ? 'font-semibold text-ink' : 'text-ink-soft'}`}>
                  {entry.item}
                  <span className="mt-0.5 block text-[11px] text-ink-faint sm:hidden">{entry.description}</span>
                </td>
                <td
                  className={`whitespace-nowrap px-3 py-2 text-right font-mono ${
                    isTotal ? 'font-semibold text-ink' : isAddition ? 'text-cherry' : 'text-ink'
                  }`}
                >
                  {isAddition ? formatINR(entry.amount_inr, { signed: true }) : formatINR(entry.amount_inr)}
                </td>
                <td
                  className={`hidden px-3 py-2 sm:table-cell ${
                    isTotal && !entry.consented ? 'font-semibold text-cherry' : entry.clause_id ? 'text-ink-soft' : 'text-ink-muted'
                  }`}
                >
                  {entry.description}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function CustodyTable({ report }: { report: AuditReport }) {
  const local = useMemo(() => getUploadHashes(report.audit_id), [report.audit_id]);
  const localSet = new Set(local.map((h) => h.sha256.toLowerCase()));
  const showMatch = local.length > 0;
  return (
    <div className="overflow-x-auto rounded-lg border border-hairline scrollbar-thin">
      <table className="w-full min-w-[520px] text-left text-[12px]">
        <thead className="bg-paper text-[11px] uppercase tracking-wider text-ink-muted">
          <tr>
            <th scope="col" className="px-3 py-2 font-semibold">
              Frame
            </th>
            <th scope="col" className="px-3 py-2 font-semibold">
              SHA-256
            </th>
            <th scope="col" className="px-3 py-2 font-semibold">
              Captured
            </th>
            {showMatch && (
              <th scope="col" className="px-3 py-2 font-semibold">
                Client hash
              </th>
            )}
          </tr>
        </thead>
        <tbody className="divide-y divide-hairline bg-white">
          {report.chain_of_custody.map((record) => {
            const frame = report.frames.find((f) => f.frame_id === record.frame_id);
            const matched =
              localSet.has(record.sha256.toLowerCase()) ||
              (record.source_sha256 ? localSet.has(record.source_sha256.toLowerCase()) : false);
            return (
              <tr key={record.frame_id}>
                <td className="px-3 py-2">
                  <span className="font-medium text-ink">#{frame?.index ?? '–'}</span>
                  <span className="block max-w-[150px] truncate font-mono text-[10.5px] text-ink-faint" title={record.filename}>
                    {record.filename}
                  </span>
                </td>
                <td className="px-3 py-2">
                  <span className="flex items-center gap-1.5">
                    <code className="font-mono text-[11px] text-ink-soft" title={record.sha256}>
                      {shortHash(record.sha256, 12, 8)}
                    </code>
                    <CopyButton value={record.sha256} compact label="Copy SHA-256" />
                  </span>
                </td>
                <td className="whitespace-nowrap px-3 py-2 text-[11px] text-ink-muted">{formatIST(record.captured_at)}</td>
                {showMatch && (
                  <td className={`px-3 py-2 text-[11px] font-semibold ${matched ? 'text-teal' : 'text-cherry'}`}>
                    {matched ? '✓ matches upload' : '✗ not in upload'}
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function DossierTab({ report }: { report: AuditReport }) {
  const cited = Array.from(new Set(report.violations.map((v) => v.clause_id)));
  const exhibits = report.violations.reduce((n, v) => n + v.evidence.length, 0);
  return (
    <div className="space-y-5">
      <section>
        <p className="eyebrow mb-2">Price-drift ledger</p>
        <LedgerTable report={report} />
      </section>
      <section>
        <p className="eyebrow mb-2">Chain of custody · SHA-256</p>
        <CustodyTable report={report} />
        <div className="mt-2 flex items-center gap-2 rounded-lg border border-hairline bg-paper px-3 py-2">
          <span className="eyebrow shrink-0">Evidence digest</span>
          <code className="mono-hash min-w-0 flex-1 truncate" title={report.dossier_digest_sha256}>
            {report.dossier_digest_sha256}
          </code>
          <CopyButton value={report.dossier_digest_sha256} compact label="Copy evidence digest" />
        </div>
      </section>
      <section>
        <p className="eyebrow mb-2">Dossier preview</p>
        <div className="rounded-lg border border-hairline bg-white p-4 shadow-card">
          <div className="flex items-start justify-between gap-3 border-b border-hairline pb-3">
            <div>
              <p className="text-[13px] font-semibold text-ink">NCH Complaint Dossier · Session #{report.session_code}</p>
              <p className="text-[11.5px] text-ink-muted">{report.platform_label}</p>
            </div>
            <span className="pill pill-teal font-mono text-[10px]">PDF · A4</span>
          </div>
          <ol className="mt-3 space-y-1.5 text-[12.5px] text-ink-soft">
            <li>
              1. Findings summary — {report.violations.length} findings, CAI {report.choice_asymmetry.score.toFixed(1)}/10
            </li>
            <li>
              2. Annotated evidence — {report.frames.length} frames, {exhibits} exhibits with bounding boxes
            </li>
            <li>3. Cross-step price-drift ledger — {formatINR(report.price_drift.delta_inr, { signed: true })}</li>
            <li>4. Chain of custody — {report.chain_of_custody.length} SHA-256 digests</li>
            <li>5. हिंदी उपभोक्ता सारांश (Hindi consumer summary)</li>
            <li>6. Statutory references &amp; filing guidance (NCH {NCH_CHANNELS.tollFree})</li>
          </ol>
          <div className="mt-3 flex flex-wrap gap-1.5">
            {cited.map((id) => (
              <span key={id} className="pill pill-neutral font-mono text-[10.5px]">
                [{getClause(id).citation.replace(/: .*/, '')}]
              </span>
            ))}
          </div>
          <a
            href={paths.dossier(report.audit_id)}
            onClick={(e) => handleLinkClick(e, paths.dossier(report.audit_id))}
            className="mt-4 inline-flex items-center gap-1 text-[12.5px] font-semibold text-teal hover:text-teal-hover"
          >
            Open full Screen Proof &amp; Dossier view <ArrowRight className="h-3.5 w-3.5" aria-hidden />
          </a>
        </div>
      </section>
    </div>
  );
}

/* ------------------------------ Action bar ------------------------------ */

export function DossierActionBar({ report, secondary }: { report: AuditReport; secondary?: ReactNode }) {
  const { download, busy } = useDossierDownload(report);
  return (
    <div className="border-t border-hairline bg-white px-4 py-3.5 sm:px-5">
      <div className="flex flex-col gap-2 sm:flex-row">
        <button
          type="button"
          onClick={() => void download()}
          disabled={busy}
          className="btn-primary w-full flex-1 py-3 text-[14.5px] shadow-card"
          aria-busy={busy}
        >
          {busy ? <Spinner className="h-4 w-4" /> : <Download className="h-4 w-4" aria-hidden />}
          {busy ? 'Preparing sealed dossier…' : 'Download NCH Complaint Dossier (PDF)'}
        </button>
        {secondary}
      </div>
      <p className="mt-2 text-center text-[11.5px] text-ink-muted">
        Includes SHA-256 integrity hashes &amp; annotated evidence. Admissible for National Consumer Helpline filing.
      </p>
    </div>
  );
}

/* ------------------------------ Panel ------------------------------ */

export default function LegalInspectorPanel({
  report,
  selectedFrameId,
  onSelectFrame,
  activeTab,
  onTabChange,
  focusBoxId,
  onFocusEvidence,
}: LegalInspectorPanelProps) {
  const baseId = useId();

  const onTabKey = (event: KeyboardEvent<HTMLDivElement>) => {
    const index = TABS.findIndex((t) => t.id === activeTab);
    let next = index;
    if (event.key === 'ArrowRight') next = (index + 1) % TABS.length;
    else if (event.key === 'ArrowLeft') next = (index - 1 + TABS.length) % TABS.length;
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = TABS.length - 1;
    else return;
    event.preventDefault();
    onTabChange(TABS[next].id);
    document.getElementById(`${baseId}-tab-${TABS[next].id}`)?.focus();
  };

  const sortedViolations = useMemo(() => {
    const rank = { critical: 0, high: 1, medium: 2, low: 3 } as const;
    return [...report.violations].sort((a, b) => rank[a.severity] - rank[b.severity]);
  }, [report.violations]);

  return (
    <section
      className="panel flex min-w-0 flex-col lg:sticky lg:top-[134px] lg:max-h-[calc(100vh-150px)]"
      aria-label="Plain-language and legal findings"
    >
      <div className="panel-header">
        <div className="min-w-0">
          <h2 className="panel-title">Plain-Language &amp; Legal Findings</h2>
          <p className="eyebrow mt-0.5">Legal &amp; evidence inspector</p>
        </div>
        <span className="pill pill-neutral hidden shrink-0 font-mono text-[10px] uppercase tracking-wide 2xl:inline-flex">
          Audit complete // evidence preserved
        </span>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto scrollbar-thin">
        <div className="px-4 pt-4 sm:px-5">
          <KpiStrip report={report} />
        </div>

        <div
          role="tablist"
          aria-label="Findings views"
          onKeyDown={onTabKey}
          className="sticky top-0 z-10 mt-4 flex gap-0.5 overflow-x-auto border-b border-hairline bg-white px-3 scrollbar-thin sm:px-4"
        >
          {TABS.map((tab) => {
            const selected = tab.id === activeTab;
            const Icon = tab.icon;
            return (
              <button
                key={tab.id}
                id={`${baseId}-tab-${tab.id}`}
                role="tab"
                type="button"
                aria-selected={selected}
                aria-controls={`${baseId}-panel-${tab.id}`}
                tabIndex={selected ? 0 : -1}
                onClick={() => onTabChange(tab.id)}
                lang={tab.lang}
                className={`-mb-px inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap border-b-2 px-2 py-2.5 text-[13px] transition-colors ${
                  selected ? 'border-teal font-semibold text-teal' : 'border-transparent text-ink-muted hover:text-ink'
                }`}
              >
                <Icon className="hidden h-3.5 w-3.5 2xl:block" aria-hidden />
                {selected && tab.id === 'violations' ? `[ ${tab.label} ]` : tab.label}
                {tab.id === 'violations' && (
                  <span className="rounded-full bg-cherry px-1.5 font-mono text-[10px] font-bold text-white">
                    {report.violations.length}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        <div
          id={`${baseId}-panel-${activeTab}`}
          role="tabpanel"
          aria-labelledby={`${baseId}-tab-${activeTab}`}
          className="px-4 py-4 sm:px-5"
        >
          {activeTab === 'violations' && (
            <div className="space-y-3">
              {sortedViolations.length === 0 ? (
                <div className="flex items-start gap-2.5 rounded-lg border border-teal-line bg-teal-tint/50 p-4 text-[13px] text-ink-soft">
                  <ShieldCheck className="mt-0.5 h-4 w-4 text-teal" aria-hidden />
                  No CCPA Annexure 1 (Clauses 1–8) or DPDP Section 6(4) violations were detected in this flow.
                </div>
              ) : (
                sortedViolations.map((v) => (
                  <ViolationCard key={v.violation_id} violation={v} report={report} onFocusEvidence={onFocusEvidence} />
                ))
              )}
            </div>
          )}
          {activeTab === 'evidence' && (
            <EvidenceBoundingViewer
              report={report}
              selectedFrameId={selectedFrameId}
              onSelectFrame={onSelectFrame}
              focusBoxId={focusBoxId}
              variant="compact"
            />
          )}
          {activeTab === 'hindi' && <HindiSummaryTab report={report} />}
          {activeTab === 'dossier' && <DossierTab report={report} />}
        </div>
      </div>

      <DossierActionBar report={report} />
    </section>
  );
}
