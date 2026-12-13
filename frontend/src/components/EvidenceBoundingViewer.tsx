import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { ChevronLeft, ChevronRight, Eye, EyeOff, ScanSearch, ShieldAlert, ShieldCheck, ShieldQuestion } from 'lucide-react';
import { getClause } from '../constants/ccpaClauses';
import { sha256Hex } from '../lib/sha256';
import { formatINR, formatIST } from '../lib/format';
import type { AuditReport, BoundingBox, ScreenFrame } from '../types/forensics';
import { FrameImage, HashLine, SEVERITY_LABEL, frameSrc, severityTone } from './ui';

interface EvidenceBoundingViewerProps {
  report: AuditReport;
  selectedFrameId: string;
  onSelectFrame: (frameId: string) => void;
  /** Box to pre-select (e.g. when jumping from a violation card). */
  focusBoxId?: string | null;
  variant?: 'compact' | 'full';
}

type VerifyState = 'idle' | 'checking' | 'verified' | 'mismatch' | 'unavailable';

const LABEL_H = 40;

const ELEMENT_TYPE_LABEL: Record<string, string> = {
  pre_ticked_checkbox: 'Pre-ticked checkbox',
  default_on_toggle: 'Default-on toggle',
  hidden_fee: 'Hidden fee',
  low_contrast_fee: 'Low-contrast fee',
  collapsed_fee_row: 'Collapsed fee row',
  bundled_consent: 'Bundled consent',
  autopay_mandate: 'AutoPay mandate',
  buried_cancel_link: 'Buried cancel link',
  confirmshame_copy: 'Confirm-shaming copy',
  retention_offer: 'Retention offer',
  forced_survey: 'Forced survey',
  countdown_timer: 'Countdown timer',
  primary_cta: 'Primary call-to-action',
};

async function bytesFromSrc(src: string): Promise<Uint8Array> {
  if (src.startsWith('data:')) {
    const comma = src.indexOf(',');
    const header = src.slice(0, comma);
    const payload = src.slice(comma + 1);
    if (header.includes(';base64')) {
      const binary = atob(payload);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      return bytes;
    }
    return new TextEncoder().encode(decodeURIComponent(payload));
  }
  const response = await fetch(src, { mode: 'cors', cache: 'force-cache' });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return new Uint8Array(await response.arrayBuffer());
}

/** Spreads callout labels vertically so they never overlap; returns label centre Y in px. */
function layoutLabels(boxes: BoundingBox[], scale: number, height: number): Map<string, number> {
  const sorted = [...boxes].sort((a, b) => a.y + a.height / 2 - (b.y + b.height / 2));
  const result = new Map<string, number>();
  let cursor = -Infinity;
  for (const box of sorted) {
    const centre = (box.y + box.height / 2) * scale;
    const top = Math.max(centre - LABEL_H / 2, cursor + 6, 0);
    result.set(box.box_id, Math.min(top, height - LABEL_H) + LABEL_H / 2);
    cursor = top + LABEL_H;
  }
  return result;
}

function AttributeRow({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-3 py-1">
      <dt className="font-mono text-[10.5px] text-ink-faint">{label}</dt>
      <dd className="text-right font-mono text-[11px] font-medium text-ink">{children}</dd>
    </div>
  );
}

function BoxInspector({ box, index }: { box: BoundingBox; index: number }) {
  const clause = getClause(box.clause_id);
  const tone = severityTone(box.severity);
  const a = box.attributes;
  const contrastFails = a.contrast_ratio < 4.5;
  return (
    <div className={`rounded-lg border bg-white p-3 ${tone === 'cherry' ? 'border-cherry-line' : 'border-gold-line'}`}>
      <div className="flex items-start justify-between gap-2">
        <p className="text-[12.5px] font-semibold text-ink">
          <span className={`mr-1 font-mono ${tone === 'cherry' ? 'text-cherry' : 'text-gold'}`}>{index}.</span>
          {box.label}
        </p>
        <span className={`pill ${tone === 'cherry' ? 'pill-cherry' : 'pill-gold'} font-mono text-[10px]`}>{clause.shortCitation}</span>
      </div>
      <p className="mt-1 line-clamp-2 text-[11.5px] italic text-ink-muted">“{a.text}”</p>
      <dl className="mt-2 divide-y divide-hairline border-t border-hairline">
        <AttributeRow label="element_type">{ELEMENT_TYPE_LABEL[a.element_type] ?? a.element_type}</AttributeRow>
        <AttributeRow label="is_pre_ticked">
          <span className={a.is_pre_ticked ? 'text-cherry' : 'text-teal'}>{String(a.is_pre_ticked)}</span>
        </AttributeRow>
        <AttributeRow label="visual_weight">
          <span className="inline-flex items-center gap-2">
            <span className="h-1.5 w-14 overflow-hidden rounded-full bg-hairline">
              <span className="block h-full rounded-full bg-ink-muted" style={{ width: `${Math.max(3, a.visual_weight * 100)}%` }} />
            </span>
            {a.visual_weight.toFixed(2)}
          </span>
        </AttributeRow>
        <AttributeRow label="contrast_ratio">
          <span className={contrastFails ? 'text-cherry' : 'text-teal'}>
            {a.contrast_ratio.toFixed(2)}:1 {contrastFails ? '· fails WCAG AA' : '· passes AA'}
          </span>
        </AttributeRow>
        {a.font_size_px !== undefined && <AttributeRow label="font_size_px">{a.font_size_px}px</AttributeRow>}
        {a.tap_target_px !== undefined && (
          <AttributeRow label="tap_target_px">
            <span className={a.tap_target_px < 24 ? 'text-gold' : undefined}>{a.tap_target_px}px</span>
          </AttributeRow>
        )}
        <AttributeRow label="confidence">{(box.confidence * 100).toFixed(0)}%</AttributeRow>
        <AttributeRow label="severity">{SEVERITY_LABEL[box.severity]}</AttributeRow>
      </dl>
    </div>
  );
}

export default function EvidenceBoundingViewer({
  report,
  selectedFrameId,
  onSelectFrame,
  focusBoxId = null,
  variant = 'compact',
}: EvidenceBoundingViewerProps) {
  const frames = report.frames;
  const frameIndex = Math.max(
    0,
    frames.findIndex((f) => f.frame_id === selectedFrameId),
  );
  const frame: ScreenFrame | undefined = frames[frameIndex];
  const [activeBoxId, setActiveBoxId] = useState<string | null>(focusBoxId);
  const [hoverBoxId, setHoverBoxId] = useState<string | null>(null);
  const [showLabels, setShowLabels] = useState(true);
  const [verify, setVerify] = useState<VerifyState>('idle');

  const displayH = variant === 'full' ? 470 : 400;

  useEffect(() => {
    setVerify('idle');
    setHoverBoxId(null);
    setActiveBoxId((current) => {
      if (focusBoxId && frame?.boxes.some((b) => b.box_id === focusBoxId)) return focusBoxId;
      if (current && frame?.boxes.some((b) => b.box_id === current)) return current;
      return frame?.boxes[0]?.box_id ?? null;
    });
  }, [frame, focusBoxId]);

  const scale = frame ? displayH / frame.height : 1;
  const displayW = frame ? Math.round(frame.width * scale) : 0;
  const labelCentres = useMemo(
    () => (frame ? layoutLabels(frame.boxes, scale, displayH) : new Map<string, number>()),
    [frame, scale, displayH],
  );

  const go = useCallback(
    (delta: number) => {
      const next = frames[(frameIndex + delta + frames.length) % frames.length];
      if (next) onSelectFrame(next.frame_id);
    },
    [frameIndex, frames, onSelectFrame],
  );

  const runVerify = useCallback(async () => {
    if (!frame) return;
    const src = frameSrc(frame);
    if (!src) {
      setVerify('unavailable');
      return;
    }
    setVerify('checking');
    try {
      const digest = await sha256Hex(await bytesFromSrc(src));
      setVerify(digest.toLowerCase() === frame.sha256.toLowerCase() ? 'verified' : 'mismatch');
    } catch {
      setVerify('unavailable');
    }
  }, [frame]);

  if (!frame) {
    return <p className="p-6 text-sm text-ink-muted">No frames were captured for this audit.</p>;
  }

  const shownBoxId = hoverBoxId ?? activeBoxId;
  const activeBox = frame.boxes.find((b) => b.box_id === activeBoxId) ?? null;

  return (
    <div className="flex flex-col gap-4">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <p className="text-[13px] font-semibold text-ink">
            Frame {frame.index} of {frames.length} · {frame.title}
            {frame.price_inr !== null && <span className="font-mono font-medium text-ink-muted"> · {formatINR(frame.price_inr)}</span>}
          </p>
          <p className="eyebrow mt-0.5">Bounding-box overlay · captured {formatIST(frame.captured_at)}</p>
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setShowLabels((v) => !v)}
            className="hidden items-center gap-1 rounded-md border border-hairline bg-white px-2 py-1.5 text-[11.5px] font-medium text-ink-soft hover:bg-paper sm:inline-flex"
            aria-pressed={showLabels}
          >
            {showLabels ? <EyeOff className="h-3.5 w-3.5" aria-hidden /> : <Eye className="h-3.5 w-3.5" aria-hidden />}
            {showLabels ? 'Hide' : 'Show'} labels
          </button>
          <button
            type="button"
            onClick={() => go(-1)}
            className="rounded-md border border-hairline bg-white p-1.5 text-ink-soft hover:bg-paper"
            aria-label="Previous frame"
          >
            <ChevronLeft className="h-4 w-4" />
          </button>
          <button
            type="button"
            onClick={() => go(1)}
            className="rounded-md border border-hairline bg-white p-1.5 text-ink-soft hover:bg-paper"
            aria-label="Next frame"
          >
            <ChevronRight className="h-4 w-4" />
          </button>
        </div>
      </div>

      {/* Stage */}
      <div className="flex justify-center overflow-x-auto rounded-xl border border-hairline bg-paper-deep/70 px-4 py-6 scrollbar-thin">
        <div
          className={`relative shrink-0 ${showLabels && frame.boxes.length ? 'sm:mr-[212px]' : ''}`}
          style={{ width: displayW, height: displayH }}
        >
          <div className="absolute inset-0 overflow-hidden rounded-[18px] border-[5px] border-ink bg-white shadow-lift">
            <FrameImage frame={frame} className="h-full w-full object-fill" />
          </div>

          {/* Leader lines */}
          {showLabels && frame.boxes.length > 0 && (
            <svg
              className="pointer-events-none absolute left-0 top-0 hidden overflow-visible sm:block"
              width={displayW + 14}
              height={displayH}
              aria-hidden
            >
              {frame.boxes.map((box) => {
                const y1 = (box.y + box.height / 2) * scale;
                const x1 = (box.x + box.width) * scale;
                const y2 = labelCentres.get(box.box_id) ?? y1;
                const color = severityTone(box.severity) === 'cherry' ? '#DC2626' : '#B45309';
                return (
                  <g key={box.box_id}>
                    <path d={`M${x1} ${y1} L${displayW + 2} ${y1} L${displayW + 14} ${y2}`} fill="none" stroke={color} strokeWidth={1.25} />
                    <circle cx={x1} cy={y1} r={2.5} fill={color} />
                  </g>
                );
              })}
            </svg>
          )}

          {/* Responsive SVG bounding-box overlays aligned to normalized 0–1000 space */}
          {frame.boxes.length > 0 && (
            <svg
              viewBox="0 0 1000 1000"
              preserveAspectRatio="none"
              className="pointer-events-none absolute inset-0 h-full w-full"
              aria-hidden
            >
              {frame.boxes.map((box) => {
                const tone = severityTone(box.severity);
                const active = shownBoxId === box.box_id;
                const nx = (box.x / Math.max(1, frame.width)) * 1000;
                const ny = (box.y / Math.max(1, frame.height)) * 1000;
                const nw = (box.width / Math.max(1, frame.width)) * 1000;
                const nh = (box.height / Math.max(1, frame.height)) * 1000;
                const stroke = tone === 'cherry' ? '#DC2626' : '#B45309';
                return (
                  <rect
                    key={`svg-${box.box_id}`}
                    x={nx}
                    y={ny}
                    width={nw}
                    height={nh}
                    rx={6}
                    fill={active ? `${stroke}26` : `${stroke}10`}
                    stroke={stroke}
                    strokeWidth={active ? 6 : 3.5}
                  />
                );
              })}
            </svg>
          )}

          {/* Clickable / hoverable bounding-box hit targets */}
          {frame.boxes.map((box, i) => {
            const tone = severityTone(box.severity);
            const active = shownBoxId === box.box_id;
            const clause = getClause(box.clause_id);
            return (
              <button
                key={box.box_id}
                type="button"
                onMouseEnter={() => setHoverBoxId(box.box_id)}
                onMouseLeave={() => setHoverBoxId(null)}
                onFocus={() => setHoverBoxId(box.box_id)}
                onBlur={() => setHoverBoxId(null)}
                onClick={() => {
                  setActiveBoxId(box.box_id);
                  setHoverBoxId((cur) => (cur === box.box_id ? null : box.box_id));
                }}
                aria-label={`Evidence ${i + 1}: ${box.label}, ${clause.citation}`}
                className={`absolute rounded-[4px] border-2 border-transparent transition-[box-shadow] ${
                  active ? (tone === 'cherry' ? 'shadow-[0_0_0_4px_rgba(220,38,38,0.18)]' : 'shadow-[0_0_0_4px_rgba(180,83,9,0.18)]') : 'hover:bg-white/10'
                }`}
                style={{ left: box.x * scale, top: box.y * scale, width: box.width * scale, height: box.height * scale }}
              >
                <span
                  className={`absolute -left-2.5 -top-2.5 grid h-5 w-5 place-items-center rounded-full font-mono text-[10px] font-bold text-white ${
                    tone === 'cherry' ? 'bg-cherry' : 'bg-gold'
                  }`}
                >
                  {i + 1}
                </span>
              </button>
            );
          })}

          {/* Hover / click tooltip */}
          {shownBoxId &&
            (() => {
              const box = frame.boxes.find((b) => b.box_id === shownBoxId);
              if (!box) return null;
              const below = (box.y + box.height) * scale + 8;
              const fitsBelow = below + 92 < displayH;
              return (
                <div
                  role="tooltip"
                  className="pointer-events-none absolute z-10 w-[220px] animate-fade-in rounded-lg bg-ink px-3 py-2 text-white shadow-lift"
                  style={{
                    left: Math.min(Math.max(0, box.x * scale), Math.max(0, displayW - 220)),
                    top: fitsBelow ? below : Math.max(0, box.y * scale - 100),
                  }}
                >
                  <p className="truncate text-[11.5px] font-semibold">{box.label}</p>
                  <dl className="mt-1 grid grid-cols-2 gap-x-2 gap-y-0.5 font-mono text-[10px] text-slate-300">
                    <dt>is_pre_ticked</dt>
                    <dd className={`text-right ${box.attributes.is_pre_ticked ? 'text-red-300' : 'text-teal-line'}`}>
                      {String(box.attributes.is_pre_ticked)}
                    </dd>
                    <dt>visual_weight</dt>
                    <dd className="text-right text-white">{box.attributes.visual_weight.toFixed(2)}</dd>
                    <dt>contrast_ratio</dt>
                    <dd className={`text-right ${box.attributes.contrast_ratio < 4.5 ? 'text-red-300' : 'text-white'}`}>
                      {box.attributes.contrast_ratio.toFixed(2)}:1
                    </dd>
                  </dl>
                </div>
              );
            })()}

          {/* Callout labels */}
          {showLabels &&
            frame.boxes.map((box, i) => {
              const tone = severityTone(box.severity);
              const clause = getClause(box.clause_id);
              const centre = labelCentres.get(box.box_id) ?? 0;
              return (
                <button
                  key={`${box.box_id}-label`}
                  type="button"
                  onClick={() => setActiveBoxId(box.box_id)}
                  onMouseEnter={() => setHoverBoxId(box.box_id)}
                  onMouseLeave={() => setHoverBoxId(null)}
                  className={`absolute hidden w-[196px] -translate-y-1/2 rounded-md px-2 py-1 text-left text-[11px] font-semibold leading-tight text-white shadow-card sm:block ${
                    tone === 'cherry' ? 'bg-cherry' : 'bg-gold'
                  } ${shownBoxId === box.box_id ? 'ring-2 ring-offset-1 ring-offset-paper-deep ' + (tone === 'cherry' ? 'ring-cherry' : 'ring-gold') : ''}`}
                  style={{ left: displayW + 14, top: centre, minHeight: LABEL_H - 6 }}
                  tabIndex={-1}
                >
                  {i + 1}. {box.label}
                  <span className="block font-mono text-[9.5px] font-medium opacity-90">
                    ({clause.shortCitation}: {clause.name})
                  </span>
                </button>
              );
            })}
        </div>
      </div>

      {/* Element inspection */}
      {frame.boxes.length > 0 ? (
        <div className={variant === 'full' ? 'grid gap-3 lg:grid-cols-[1fr_1.1fr]' : 'grid gap-3'}>
          <div className="space-y-1.5">
            <p className="eyebrow flex items-center gap-1.5">
              <ScanSearch className="h-3.5 w-3.5" aria-hidden /> Flagged elements on this frame
            </p>
            <ul className="space-y-1.5">
              {frame.boxes.map((box, i) => {
                const tone = severityTone(box.severity);
                return (
                  <li key={box.box_id}>
                    <button
                      type="button"
                      onClick={() => setActiveBoxId(box.box_id)}
                      className={`flex w-full items-center gap-2 rounded-md border px-2.5 py-1.5 text-left text-[12px] transition-colors ${
                        activeBoxId === box.box_id ? 'border-teal bg-teal-tint/60' : 'border-hairline bg-white hover:bg-paper'
                      }`}
                    >
                      <span
                        className={`grid h-4 w-4 shrink-0 place-items-center rounded-full font-mono text-[9px] font-bold text-white ${
                          tone === 'cherry' ? 'bg-cherry' : 'bg-gold'
                        }`}
                      >
                        {i + 1}
                      </span>
                      <span className="min-w-0 flex-1 truncate font-medium text-ink">{box.label}</span>
                      <span className="font-mono text-[10.5px] text-ink-faint">{getClause(box.clause_id).shortCitation}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>
          {activeBox && <BoxInspector box={activeBox} index={frame.boxes.indexOf(activeBox) + 1} />}
        </div>
      ) : (
        <div className="flex items-start gap-2.5 rounded-lg border border-teal-line bg-teal-tint/50 px-3 py-2.5 text-[12.5px] text-ink-soft">
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-teal" aria-hidden />
          <span>
            No deceptive elements flagged on this frame. It is preserved as the baseline exhibit
            {frame.price_inr !== null ? ` (${formatINR(frame.price_inr)} shown to the consumer)` : ''}.
          </span>
        </div>
      )}

      {/* Timeline */}
      <div>
        <p className="eyebrow mb-2">Forensic timeline</p>
        <div className="flex gap-2 overflow-x-auto pb-1 scrollbar-thin">
          {frames.map((f) => {
            const selected = f.frame_id === frame.frame_id;
            return (
              <button
                key={f.frame_id}
                type="button"
                onClick={() => onSelectFrame(f.frame_id)}
                aria-pressed={selected}
                className="group w-[112px] shrink-0 text-left"
              >
                <span
                  className={`relative block h-[72px] overflow-hidden rounded-lg border-2 bg-paper-deep ${
                    selected ? 'border-teal' : 'border-hairline group-hover:border-hairline-strong'
                  }`}
                >
                  <FrameImage frame={f} className="h-full w-full object-cover object-top" />
                  {f.boxes.length > 0 && (
                    <span
                      className={`absolute right-1 top-1 rounded-full px-1 font-mono text-[9px] font-bold text-white ${
                        f.boxes.some((b) => severityTone(b.severity) === 'cherry') ? 'bg-cherry' : 'bg-gold'
                      }`}
                    >
                      {f.boxes.length}
                    </span>
                  )}
                </span>
                <span className={`mt-1 block truncate text-[10.5px] ${selected ? 'font-semibold text-ink' : 'text-ink-muted'}`}>
                  Frame {f.index}: {f.step_label}
                  {f.price_inr !== null && ` (${formatINR(f.price_inr, { decimals: false })})`}
                </span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Integrity */}
      <div className="space-y-2">
        <HashLine hash={frame.sha256} label="SHA-256 Integrity Hash" />
        <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
          <button
            type="button"
            onClick={() => void runVerify()}
            disabled={verify === 'checking'}
            className="inline-flex items-center gap-1.5 rounded-md border border-teal-line bg-white px-2.5 py-1 font-semibold text-teal hover:bg-teal-tint disabled:opacity-60"
          >
            <ShieldQuestion className="h-3.5 w-3.5" aria-hidden />
            {verify === 'checking' ? 'Re-hashing frame bytes…' : 'Verify frame integrity'}
          </button>
          {verify === 'verified' && (
            <span className="inline-flex items-center gap-1 font-medium text-teal">
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden /> Re-computed digest matches the custody record.
            </span>
          )}
          {verify === 'mismatch' && (
            <span className="inline-flex items-center gap-1 font-medium text-cherry">
              <ShieldAlert className="h-3.5 w-3.5" aria-hidden /> Digest mismatch — the displayed bytes differ from the sealed frame.
            </span>
          )}
          {verify === 'unavailable' && (
            <span className="text-ink-muted">
              Frame bytes could not be fetched in the browser (CORS or offline); verify against the dossier PDF.
            </span>
          )}
          <span className="ml-auto font-mono text-ink-faint">
            {frame.source_filename} · {frame.width}×{frame.height}
          </span>
        </div>
      </div>
    </div>
  );
}
