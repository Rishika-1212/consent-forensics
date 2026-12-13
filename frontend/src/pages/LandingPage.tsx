import { useState } from 'react';
import {
  AlertCircle,
  ArrowRight,
  Camera,
  ChevronDown,
  FileCheck2,
  Fingerprint,
  Gavel,
  Landmark,
  RefreshCw,
  ScanSearch,
  ShieldCheck,
} from 'lucide-react';
import {
  ALL_CLAUSE_LIST,
  ANALYZED_PATTERNS,
  ANNEXURE_TOTAL_PATTERNS,
  CCPA_INSTRUMENT,
  CCPA_NOTIFICATION,
  NCH_CHANNELS,
} from '../constants/ccpaClauses';
import { UploadPanel } from '../components/UploadModal';
import { usePresets } from '../hooks/useAudit';
import { formatINR } from '../lib/format';
import { handleLinkClick, paths } from '../lib/router';
import type { PresetSummary } from '../types/forensics';

function CaseStudyCard({ preset }: { preset: PresetSummary }) {
  const clauseLabel = preset.detected_clauses.map((c) => `Cl.${c}`).join(' + ');
  const dpdpLabel = preset.dpdp_sections.length ? ` • DPDP Sec ${preset.dpdp_sections.join(', ')}` : '';
  const driftLabel = preset.price_drift_inr > 0 ? ` • +${formatINR(preset.price_drift_inr, { decimals: false })}` : '';
  return (
    <a
      href={paths.audit(preset.id)}
      onClick={(e) => handleLinkClick(e, paths.audit(preset.id))}
      className="group flex flex-col rounded-xl border border-hairline bg-white p-3 shadow-card transition-[box-shadow,transform] duration-150 hover:-translate-y-0.5 hover:shadow-lift"
    >
      <div className="relative flex h-[150px] items-end justify-center overflow-hidden rounded-lg border border-hairline bg-paper-deep px-3 pt-4">
        <div className="h-[136px] w-[150px] overflow-hidden rounded-t-[22px] border-[5px] border-b-0 border-ink bg-white shadow-card">
          <img src={preset.thumbnail_url} alt={preset.title} className="h-full w-full object-cover object-top" draggable={false} />
        </div>
      </div>
      <h3 className="mt-3 text-[14.5px] font-semibold text-ink">{preset.title}</h3>
      <p className="mt-1.5">
        <span className="pill border-transparent bg-cherry text-white">
          {clauseLabel || 'Forensic Case'}
          {dpdpLabel}
          {driftLabel}
        </span>
      </p>
      <p className="mt-2 text-[12.5px] text-ink-muted">{preset.description}</p>
      <span className="mt-auto inline-flex items-center gap-1 pt-3 text-[12.5px] font-semibold text-teal group-hover:text-teal-hover">
        Open audit #{preset.id.toUpperCase()} ({preset.frame_count} frames · CAI {preset.choice_asymmetry_index.toFixed(1)}){' '}
        <ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" aria-hidden />
      </span>
    </a>
  );
}

const STEPS = [
  {
    icon: Camera,
    title: 'Capture the flow',
    body: 'Upload 2–6 sequential screenshots or one MP4 screen recording of the checkout, loan or cancellation journey.',
  },
  {
    icon: Fingerprint,
    title: 'Seal the evidence',
    body: 'Every frame is SHA-256 hashed on your device and again on ingestion, creating a tamper-evident chain of custody.',
  },
  {
    icon: ScanSearch,
    title: 'Detect & measure',
    body: 'The VLM + Adaption pipeline boxes deceptive UI, maps it to CCPA Annexure 1 clauses, tracks ₹ drift and scores choice asymmetry.',
  },
  {
    icon: FileCheck2,
    title: 'File with NCH',
    body: `Download an annotated dossier with a Hindi summary and file it on the National Consumer Helpline (${NCH_CHANNELS.tollFree}).`,
  },
];

function LawCard({ index }: { index: number }) {
  const clause = ALL_CLAUSE_LIST[index];
  const [open, setOpen] = useState(false);
  const isDpdp = clause.clauseNumber === null;
  return (
    <article className={`flex flex-col rounded-xl border bg-white p-4 shadow-card ${isDpdp ? 'border-teal-line' : 'border-hairline'}`}>
      <div className="flex items-center justify-between gap-2">
        <span className={`pill font-mono text-[10.5px] ${isDpdp ? 'pill-teal' : 'pill-neutral'}`}>{clause.code}</span>
        <span className="text-[12px] text-ink-faint" lang="hi">
          {clause.nameHi}
        </span>
      </div>
      <h3 className="mt-2 text-[14.5px] font-semibold text-ink">
        {isDpdp ? 'DPDP Sec 6(4)' : `Clause ${clause.clauseNumber}`}: {clause.name}
      </h3>
      <p className="mt-1 text-[12.5px] leading-relaxed text-ink-muted">{clause.plainEnglish}</p>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="mt-auto inline-flex items-center gap-1 pt-2 text-[12px] font-semibold text-teal hover:text-teal-hover"
      >
        Statutory definition <ChevronDown className={`h-3.5 w-3.5 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden />
      </button>
      {open && <p className="mt-2 border-t border-hairline pt-2 text-[12px] leading-relaxed text-ink-soft">{clause.definition}</p>}
    </article>
  );
}

export default function LandingPage() {
  const { presets, loading, error, reload } = usePresets();

  return (
    <main>
      <section className="mx-auto max-w-[1080px] px-4 pb-10 pt-10 text-center sm:px-6 sm:pt-12">
        <span className="pill pill-neutral border-hairline-strong px-3 py-1 text-[12px]">
          Central Consumer Protection Authority (CCPA) Guidelines 2023 // DPDP Act Sec 6(4)
        </span>
        <h1 className="mx-auto mt-5 max-w-3xl font-display text-[34px] font-bold leading-[1.12] tracking-tight text-ink sm:text-[44px]">
          Spot hidden fees &amp; subscription traps before you pay.
        </h1>
        <p className="mx-auto mt-4 max-w-2xl text-[15px] leading-relaxed text-ink-soft">
          Upload checkout screenshots or a screen recording. We map every deceptive step to India&apos;s CCPA Dark Patterns Guidelines and
          build an evidentiary NCH-ready complaint dossier in seconds.
        </p>
        <p className="mt-4 flex flex-wrap items-center justify-center gap-x-2 gap-y-1 text-[12.5px] text-ink-muted">
          <Gavel className="h-4 w-4 text-ink-faint" aria-hidden />
          Admissible for National Consumer Helpline (NCH) &amp; Consumer Court filings
          <span aria-hidden>•</span>
          <ShieldCheck className="h-4 w-4 text-ink-faint" aria-hidden />
          Tamper-evident SHA-256 evidence hashing
        </p>

        <div className="mt-8 rounded-2xl border border-hairline bg-white p-3 text-left shadow-lift sm:p-4">
          <UploadPanel variant="inline" />
        </div>
      </section>

      <section className="mx-auto max-w-[1080px] px-4 pb-10 sm:px-6" aria-labelledby="case-studies-heading">
        <h2 id="case-studies-heading" className="text-center text-[16px] font-semibold text-ink">
          Or inspect the seeded Indian dark pattern case studies:
        </h2>

        {loading ? (
          <div className="mt-5 grid gap-4 md:grid-cols-3">
            {[0, 1, 2].map((i) => (
              <div key={i} className="skeleton h-[290px] rounded-xl" />
            ))}
          </div>
        ) : error ? (
          <div className="mt-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gold-line bg-gold-tint px-4 py-3 text-[13px] text-gold">
            <span className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0" aria-hidden />
              Could not load reference case studies from the API ({error}).
            </span>
            <button type="button" onClick={reload} className="inline-flex items-center gap-1 font-semibold hover:underline">
              <RefreshCw className="h-3.5 w-3.5" aria-hidden /> Retry
            </button>
          </div>
        ) : (
          <div className="mt-5 grid gap-4 md:grid-cols-3">
            {presets.map((preset) => (
              <CaseStudyCard key={preset.id} preset={preset} />
            ))}
          </div>
        )}

        <p className="mt-3 text-center text-[11.5px] text-ink-faint">
          Reference case studies are seeded as real PNG frames, SHA-256 hashes, and ReportLab PDFs in Supabase.
        </p>

        <dl className="mt-10 grid grid-cols-2 divide-hairline border-t border-hairline pt-5 md:grid-cols-4 md:divide-x">
          {[
            ['Adaption + VLM', 'Real Multi-Stage Pipeline'],
            [`${ANALYZED_PATTERNS} of ${ANNEXURE_TOTAL_PATTERNS}`, 'CCPA Patterns Analyzed'],
            ['SHA-256', 'Chain-of-Custody Hashing'],
            ['DPDP Sec 6(4)', 'Consent Asymmetry Check'],
          ].map(([value, label]) => (
            <div key={label} className="px-3 py-2 text-center">
              <dt className="sr-only">{label}</dt>
              <dd>
                <span className="block text-[15px] font-semibold text-ink">{value}</span>
                <span className="block text-[12px] text-ink-muted">{label}</span>
              </dd>
            </div>
          ))}
        </dl>
      </section>

      <section id="how-it-works" className="scroll-mt-20 border-y border-hairline bg-white">
        <div className="mx-auto max-w-[1080px] px-4 py-12 sm:px-6">
          <p className="eyebrow text-center">How it works</p>
          <h2 className="mt-2 text-center font-display text-[26px] font-bold text-ink">From screenshot to complaint in four steps</h2>
          <ol className="mt-8 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {STEPS.map((step, i) => {
              const Icon = step.icon;
              return (
                <li key={step.title} className="rounded-xl border border-hairline bg-paper p-4">
                  <div className="flex items-center gap-2">
                    <span className="grid h-8 w-8 place-items-center rounded-lg bg-ink text-white">
                      <Icon className="h-4 w-4" aria-hidden />
                    </span>
                    <span className="font-mono text-[11px] font-semibold text-ink-faint">STEP {i + 1}</span>
                  </div>
                  <h3 className="mt-3 text-[14.5px] font-semibold text-ink">{step.title}</h3>
                  <p className="mt-1 text-[12.5px] leading-relaxed text-ink-muted">{step.body}</p>
                </li>
              );
            })}
          </ol>
        </div>
      </section>

      <section id="dark-pattern-law" className="scroll-mt-20">
        <div className="mx-auto max-w-[1080px] px-4 py-12 sm:px-6">
          <p className="eyebrow text-center">Indian dark pattern law</p>
          <h2 className="mt-2 text-center font-display text-[26px] font-bold text-ink">What the workbench checks for</h2>
          <p className="mx-auto mt-2 max-w-2xl text-center text-[13px] text-ink-muted">
            {CCPA_INSTRUMENT} — Annexure 1, Clauses 1–{ANALYZED_PATTERNS} ({CCPA_NOTIFICATION}), plus the consent-withdrawal test in Section
            6(4) of the Digital Personal Data Protection Act, 2023.
          </p>
          <div className="mt-8 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {ALL_CLAUSE_LIST.map((clause, i) => (
              <LawCard key={clause.id} index={i} />
            ))}
          </div>
        </div>
      </section>

      <footer className="border-t border-hairline bg-white">
        <div className="mx-auto flex max-w-[1080px] flex-col items-center justify-between gap-3 px-4 py-6 text-[12px] text-ink-muted sm:flex-row sm:px-6">
          <p className="flex items-center gap-2">
            <Landmark className="h-4 w-4" aria-hidden />
            Consent-Forensics is a forensic aid for consumers and researchers, not legal advice.
          </p>
          <p>
            National Consumer Helpline:{' '}
            <a href={`tel:${NCH_CHANNELS.tollFree}`} className="font-semibold text-teal hover:text-teal-hover">
              {NCH_CHANNELS.tollFree}
            </a>{' '}
            ·{' '}
            <a href={NCH_CHANNELS.portal} target="_blank" rel="noreferrer" className="font-semibold text-teal hover:text-teal-hover">
              consumerhelpline.gov.in
            </a>
          </p>
        </div>
      </footer>
    </main>
  );
}
