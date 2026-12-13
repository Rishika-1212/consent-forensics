import { useEffect, useRef, useState } from 'react';
import { BarChart3, ChevronDown, Clock3, History, Plus, Scale, Upload, Wifi, WifiOff } from 'lucide-react';
import { listAudits } from '../api/client';
import { usePresets, type ApiHealth } from '../hooks/useAudit';
import { getRecentAudits } from '../lib/browser';
import { formatINR, formatIST } from '../lib/format';
import { handleLinkClick, paths } from '../lib/router';
import type { AuditSummary, PresetSummary } from '../types/forensics';

export type LandingSection = 'how-it-works' | 'dark-pattern-law';

interface TopControlBarProps {
  variant: 'landing' | 'workbench';
  apiHealth: ApiHealth;
  activeAuditId?: string;
  view?: 'audit' | 'dossier';
  onUpload: () => void;
  onBenchmarks: () => void;
  onSection?: (section: LandingSection) => void;
}

function BrandMark({ subtitle }: { subtitle: string }) {
  return (
    <a
      href={paths.landing()}
      onClick={(e) => handleLinkClick(e, paths.landing())}
      className="group flex min-w-0 shrink items-center gap-3 rounded-md focus-visible:outline-white"
      aria-label="Consent-Forensics home"
    >
      <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg border border-white/15 bg-white/5">
        <Scale className="h-5 w-5 text-white" strokeWidth={1.8} aria-hidden />
      </span>
      <span className="min-w-0">
        <span className="block truncate text-[15px] font-semibold tracking-tight text-white sm:text-base">
          Consent-Forensics <span className="text-white/50">//</span> DarkPattern-Court
        </span>
        <span className="block truncate text-[11.5px] text-slate-400">{subtitle}</span>
      </span>
    </a>
  );
}

function HealthPill({ health }: { health: ApiHealth }) {
  if (health === 'checking') {
    return (
      <span className="hidden shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-white/10 bg-white/5 px-3 py-1 text-[11.5px] text-slate-300 xl:inline-flex">
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-slate-400" aria-hidden />
        Connecting to API…
      </span>
    );
  }
  return health === 'online' ? (
    <span className="hidden shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-white/10 bg-white/5 px-3 py-1 text-[11.5px] text-slate-200 xl:inline-flex">
      <Wifi className="h-3.5 w-3.5 text-teal-line" aria-hidden />
      <span className="hidden 2xl:inline">National Consumer Helpline (NCH) Linked</span>
      <span className="2xl:hidden">NCH Linked</span>
    </span>
  ) : (
    <span
      className="hidden shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border border-gold/40 bg-gold/10 px-3 py-1 text-[11.5px] text-amber-200 xl:inline-flex"
      title="The Consent-Forensics API is unreachable."
    >
      <WifiOff className="h-3.5 w-3.5" aria-hidden />
      API offline
    </span>
  );
}

function RecentAuditsMenu({ darkButton = false }: { darkButton?: boolean }) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<AuditSummary[]>([]);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setLoading(true);
    listAudits(15, 0, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) setItems(res.items);
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          const local = getRecentAudits();
          setItems(
            local.map((r) => ({
              audit_id: r.audit_id,
              session_title: r.title,
              input_type: 'images',
              is_reference_case: false,
              created_at: r.visited_at,
              choice_asymmetry_index: 1,
              accept_clicks: 0,
              decline_clicks: 0,
              price_drift_inr: 0,
              initial_price_inr: null,
              final_price_inr: null,
              violation_count: 0,
              detected_clauses: [],
              frame_count: 0,
              thumbnail_url: '',
              audit_url: '',
              dossier_pdf_url: '',
            })),
          );
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    const onClick = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setOpen(false);
    document.addEventListener('mousedown', onClick);
    document.addEventListener('keydown', onKey);
    return () => {
      controller.abort();
      document.removeEventListener('mousedown', onClick);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  return (
    <div className="relative" ref={ref}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-haspopup="menu"
        className={
          darkButton
            ? 'btn-ghost-dark px-2.5 py-2 text-[13px]'
            : 'inline-flex items-center gap-1 whitespace-nowrap rounded-md px-2.5 py-1.5 text-[13px] text-slate-200 hover:bg-white/10 hover:text-white'
        }
      >
        <History className="h-3.5 w-3.5" aria-hidden />
        <span className="hidden sm:inline">Recent Audits</span>
        <ChevronDown className={`h-3.5 w-3.5 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden />
      </button>
      {open && (
        <div
          role="menu"
          className="absolute right-0 top-full z-50 mt-2 w-96 animate-fade-in overflow-hidden rounded-xl border border-hairline bg-white text-ink shadow-lift"
        >
          <div className="flex items-center justify-between gap-2 border-b border-hairline px-4 py-2.5">
            <span className="flex items-center gap-2 text-[12.5px] font-semibold">
              <History className="h-4 w-4 text-teal" aria-hidden />
              Recent Audits (PostgreSQL)
            </span>
            <span className="font-mono text-[10.5px] text-ink-faint">created_at ↓</span>
          </div>
          {loading ? (
            <div className="space-y-2 p-3">
              {[0, 1, 2].map((i) => (
                <div key={i} className="skeleton h-12 w-full" />
              ))}
            </div>
          ) : items.length === 0 ? (
            <p className="px-4 py-4 text-[12.5px] text-ink-muted">
              No audit sessions found yet. Upload screenshots or open a reference case study.
            </p>
          ) : (
            <ul className="max-h-80 overflow-y-auto divide-y divide-hairline/60 py-1 scrollbar-thin">
              {items.map((item) => (
                <li key={item.audit_id}>
                  <a
                    role="menuitem"
                    href={paths.audit(item.audit_id)}
                    onClick={(e) => {
                      setOpen(false);
                      handleLinkClick(e, paths.audit(item.audit_id));
                    }}
                    className="flex items-start gap-3 px-4 py-2.5 hover:bg-paper"
                  >
                    <span className="mt-0.5 shrink-0 font-mono text-[11px] font-semibold text-teal">
                      #{item.audit_id.slice(0, 10)}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[13px] font-medium text-ink">{item.session_title}</span>
                      <span className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-ink-faint">
                        <span className="inline-flex items-center gap-1">
                          <Clock3 className="h-3 w-3" aria-hidden />
                          {formatIST(item.created_at)}
                        </span>
                        {item.violation_count > 0 && (
                          <span className="font-mono font-semibold text-cherry">
                            {item.violation_count} finding{item.violation_count > 1 ? 's' : ''}
                          </span>
                        )}
                        {item.price_drift_inr > 0 && (
                          <span className="font-mono text-cherry">
                            +{formatINR(item.price_drift_inr, { decimals: false })}
                          </span>
                        )}
                      </span>
                    </span>
                  </a>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

function PresetSwitcher({
  presets,
  activeAuditId,
  view,
}: {
  presets: PresetSummary[];
  activeAuditId?: string;
  view: 'audit' | 'dossier';
}) {
  if (presets.length === 0) return null;
  return (
    <nav aria-label="Golden case-study presets" className="flex items-center gap-1.5 overflow-x-auto scrollbar-thin">
      {presets.map((preset) => {
        const active = preset.id === activeAuditId?.toLowerCase();
        const to = view === 'dossier' ? paths.dossier(preset.id) : paths.audit(preset.id);
        return (
          <a
            key={preset.id}
            href={to}
            onClick={(e) => handleLinkClick(e, to)}
            aria-current={active ? 'page' : undefined}
            className={`whitespace-nowrap rounded-full border px-3 py-1.5 text-[12px] font-medium transition-colors ${
              active
                ? 'border-transparent bg-paper text-ink shadow-[0_0_0_2px_rgba(0,128,128,0.55)]'
                : 'border-white/15 bg-white/5 text-slate-300 hover:border-white/30 hover:text-white'
            }`}
          >
            <span className="hidden 2xl:inline">{preset.title}</span>
            <span className="2xl:hidden">{preset.sector}</span>
          </a>
        );
      })}
    </nav>
  );
}

export default function TopControlBar({
  variant,
  apiHealth,
  activeAuditId,
  view = 'audit',
  onUpload,
  onBenchmarks,
  onSection,
}: TopControlBarProps) {
  const { presets } = usePresets();

  if (variant === 'landing') {
    return (
      <header className="sticky top-0 z-40 bg-ink text-white shadow-[0_1px_0_rgba(255,255,255,0.06)]">
        <div className="mx-auto flex h-16 max-w-[1400px] items-center gap-4 px-4 sm:px-6">
          <BrandMark subtitle="Indian Digital Consumer Protection" />
          <nav aria-label="Primary" className="ml-auto hidden shrink-0 items-center gap-0.5 lg:flex">
            <button
              type="button"
              onClick={() => onSection?.('how-it-works')}
              className="whitespace-nowrap rounded-md px-2.5 py-1.5 text-[13px] text-slate-200 hover:bg-white/10 hover:text-white"
            >
              How It Works
            </button>
            <button
              type="button"
              onClick={() => onSection?.('dark-pattern-law')}
              className="whitespace-nowrap rounded-md px-2.5 py-1.5 text-[13px] text-slate-200 hover:bg-white/10 hover:text-white"
            >
              <span className="hidden 2xl:inline">Indian </span>Dark Pattern Law (CCPA 2023)
            </button>
            <RecentAuditsMenu />
            <button
              type="button"
              onClick={onBenchmarks}
              className="whitespace-nowrap rounded-md px-2.5 py-1.5 text-[13px] text-slate-200 hover:bg-white/10 hover:text-white"
            >
              Model Benchmarks
            </button>
          </nav>
          <div className="ml-auto flex items-center gap-3 lg:ml-4">
            <HealthPill health={apiHealth} />
            <button type="button" onClick={onUpload} className="btn-primary shrink-0 whitespace-nowrap px-3.5 py-2 text-[13px]">
              <Plus className="h-4 w-4" aria-hidden />
              <span className="hidden sm:inline">Start New Audit</span>
              <span className="sm:hidden">Audit</span>
            </button>
          </div>
        </div>
      </header>
    );
  }

  return (
    <header className="sticky top-0 z-40 bg-ink text-white shadow-[0_1px_0_rgba(255,255,255,0.06)]">
      <div className="mx-auto flex h-16 max-w-[1600px] items-center gap-4 px-4 sm:px-6">
        <BrandMark subtitle="Indian Digital Consumer Protection Workbench · Ver 1.1" />
        <div className="mx-auto hidden min-w-0 lg:block">
          <PresetSwitcher presets={presets} activeAuditId={activeAuditId} view={view} />
        </div>
        <div className="ml-auto flex shrink-0 items-center gap-2 lg:ml-0">
          <RecentAuditsMenu darkButton />
          <button type="button" onClick={onUpload} className="btn-primary px-3 py-2 text-[13px]">
            <Upload className="h-4 w-4" aria-hidden />
            <span className="hidden md:inline">Upload Screens or MP4</span>
            <span className="md:hidden">Upload</span>
          </button>
          <button type="button" onClick={onBenchmarks} className="btn-ghost-dark px-3 py-2 text-[13px]">
            <BarChart3 className="h-4 w-4" aria-hidden />
            <span className="hidden md:inline">Model Benchmarks</span>
            <span className="sr-only md:hidden">Model Benchmarks</span>
          </button>
        </div>
      </div>
      <div className="border-t border-white/10 px-4 py-2 lg:hidden">
        <PresetSwitcher presets={presets} activeAuditId={activeAuditId} view={view} />
      </div>
    </header>
  );
}
