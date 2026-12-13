/** Shared presentational primitives for the workbench. */
import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { Check, Copy, ImageOff, X } from 'lucide-react';
import { getClause, type ClauseId } from '../constants/ccpaClauses';
import { copyText } from '../lib/browser';
import type { ScreenFrame, Severity } from '../types/forensics';

/* ------------------------------ Severity ------------------------------ */

export function isRedSeverity(severity: Severity): boolean {
  return severity === 'critical' || severity === 'high';
}

export function severityTone(severity: Severity): 'cherry' | 'gold' {
  return isRedSeverity(severity) ? 'cherry' : 'gold';
}

export const SEVERITY_LABEL: Record<Severity, string> = {
  critical: 'Critical',
  high: 'High',
  medium: 'Friction',
  low: 'Advisory',
};

const SEVERITY_LEVEL: Record<Severity, number> = { low: 1, medium: 2, high: 3, critical: 4 };

export function SeverityGauge({ severity }: { severity: Severity }) {
  const level = SEVERITY_LEVEL[severity];
  const tone = severityTone(severity);
  return (
    <span className="inline-flex items-center gap-1.5" title={`Severity: ${SEVERITY_LABEL[severity]}`}>
      <span className="flex items-end gap-[2px]" aria-hidden>
        {[1, 2, 3, 4].map((i) => (
          <span
            key={i}
            className={`w-[4px] rounded-sm ${i <= level ? (tone === 'cherry' ? 'bg-cherry' : 'bg-gold') : 'bg-hairline'}`}
            style={{ height: 4 + i * 2.5 }}
          />
        ))}
      </span>
      <span className={`font-mono text-[10.5px] font-semibold uppercase tracking-wider ${tone === 'cherry' ? 'text-cherry' : 'text-gold'}`}>
        {SEVERITY_LABEL[severity]}
      </span>
    </span>
  );
}

export function ClauseChip({ clauseId, tone = 'neutral' }: { clauseId: ClauseId; tone?: 'neutral' | 'cherry' | 'gold' }) {
  const clause = getClause(clauseId);
  const toneClass = tone === 'cherry' ? 'pill-cherry' : tone === 'gold' ? 'pill-gold' : 'pill-neutral';
  return (
    <span className={`pill ${toneClass} font-mono text-[10.5px]`} title={clause.citation}>
      {clause.shortCitation}
    </span>
  );
}

/* ------------------------------ Frame image ------------------------------ */

export function frameSrc(frame: ScreenFrame): string | null {
  return frame.image_url ?? frame.fallback_image_url ?? null;
}

export function FrameImage({ frame, className = '', alt }: { frame: ScreenFrame; className?: string; alt?: string }) {
  const [src, setSrc] = useState<string | null>(frameSrc(frame));

  useEffect(() => {
    setSrc(frameSrc(frame));
  }, [frame]);

  if (!src) {
    return (
      <div className={`flex flex-col items-center justify-center gap-1 bg-paper-deep text-ink-faint ${className}`}>
        <ImageOff className="h-5 w-5" aria-hidden />
        <span className="text-[11px]">Frame unavailable</span>
      </div>
    );
  }

  return (
    <img
      src={src}
      alt={alt ?? `Frame ${frame.index}: ${frame.title}`}
      draggable={false}
      className={className}
      onError={() => {
        if (src !== frame.fallback_image_url && frame.fallback_image_url) setSrc(frame.fallback_image_url);
        else setSrc(null);
      }}
    />
  );
}

/* ------------------------------ Copy ------------------------------ */

export function CopyButton({
  value,
  label = 'Copy',
  copiedLabel = 'Copied',
  className = '',
  compact = false,
}: {
  value: string;
  label?: string;
  copiedLabel?: string;
  className?: string;
  compact?: boolean;
}) {
  const [copied, setCopied] = useState(false);
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  return (
    <button
      type="button"
      onClick={async (event) => {
        event.stopPropagation();
        const ok = await copyText(value);
        if (!ok) return;
        setCopied(true);
        window.clearTimeout(timer.current);
        timer.current = window.setTimeout(() => setCopied(false), 1600);
      }}
      className={`inline-flex shrink-0 items-center gap-1.5 rounded-md border border-hairline bg-white font-medium text-ink-soft transition-colors hover:border-hairline-strong hover:bg-paper ${
        compact ? 'px-1.5 py-1 text-[11px]' : 'px-2.5 py-1.5 text-xs'
      } ${className}`}
      aria-label={copied ? copiedLabel : `${label}: ${value}`}
    >
      {copied ? <Check className="h-3.5 w-3.5 text-teal" aria-hidden /> : <Copy className="h-3.5 w-3.5" aria-hidden />}
      {!compact && <span>{copied ? copiedLabel : label}</span>}
    </button>
  );
}

export function HashLine({ hash, label = 'SHA-256' }: { hash: string; label?: string }) {
  return (
    <div className="flex items-center gap-3 rounded-lg border border-hairline bg-paper px-3 py-2">
      <span className="eyebrow shrink-0">{label}</span>
      <code className="mono-hash min-w-0 flex-1 select-all">{hash}</code>
      <CopyButton value={hash} label="Copy Hash" />
    </div>
  );
}

/* ------------------------------ Modal ------------------------------ */

export function Modal({
  open,
  onClose,
  title,
  subtitle,
  children,
  width = 'max-w-3xl',
  footer,
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  subtitle?: ReactNode;
  children: ReactNode;
  width?: string;
  footer?: ReactNode;
}) {
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const previouslyFocused = document.activeElement as HTMLElement | null;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
      if (event.key === 'Tab' && panelRef.current) {
        const focusables = panelRef.current.querySelectorAll<HTMLElement>(
          'button:not([disabled]), [href], input:not([disabled]), select, textarea, [tabindex]:not([tabindex="-1"])',
        );
        if (focusables.length === 0) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener('keydown', onKey);
    const { overflow } = document.body.style;
    document.body.style.overflow = 'hidden';
    window.requestAnimationFrame(() => panelRef.current?.focus());
    return () => {
      document.removeEventListener('keydown', onKey);
      document.body.style.overflow = overflow;
      previouslyFocused?.focus?.();
    };
  }, [open, onClose]);

  if (!open) return null;

  return createPortal(
    <div className="fixed inset-0 z-[70] flex items-start justify-center overflow-y-auto bg-ink/50 p-3 backdrop-blur-[2px] sm:p-6 md:items-center">
      <button type="button" aria-label="Close dialog" className="fixed inset-0 cursor-default" onClick={onClose} tabIndex={-1} />
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
        className={`relative w-full ${width} animate-fade-in rounded-xl border border-hairline bg-paper shadow-lift outline-none`}
      >
        <div className="flex items-start justify-between gap-4 border-b border-hairline px-5 py-4">
          <div className="min-w-0">
            <h2 id={titleId} className="text-[15px] font-semibold text-ink">
              {title}
            </h2>
            {subtitle && <div className="mt-0.5 text-[12.5px] text-ink-muted">{subtitle}</div>}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1 text-ink-faint hover:bg-paper-deep hover:text-ink"
            aria-label="Close"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="max-h-[calc(100vh-11rem)] overflow-y-auto px-5 py-4 scrollbar-thin">{children}</div>
        {footer && <div className="border-t border-hairline px-5 py-3">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

/* ------------------------------ Misc ------------------------------ */

export function Spinner({ className = 'h-4 w-4' }: { className?: string }) {
  return (
    <svg className={`animate-spin ${className}`} viewBox="0 0 24 24" fill="none" aria-hidden>
      <circle cx="12" cy="12" r="9" stroke="currentColor" strokeOpacity="0.25" strokeWidth="3" />
      <path d="M21 12a9 9 0 0 0-9-9" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  );
}

export function SourceBadge({ source }: { source: 'api' }) {
  return (
    <span className="pill pill-teal" title={`Loaded live from the Consent-Forensics API (${source})`}>
      <span className="h-1.5 w-1.5 rounded-full bg-teal" aria-hidden />
      Live API
    </span>
  );
}
