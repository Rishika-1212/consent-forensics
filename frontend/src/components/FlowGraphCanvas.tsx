import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { AlertTriangle, ChevronDown, Maximize2, Minus, MousePointerClick, Plus, Route as RouteIcon } from 'lucide-react';
import { getClause, isCcpaClause, type ClauseId } from '../constants/ccpaClauses';
import { clamp, formatINR, formatINRShort, pluralize } from '../lib/format';
import type { AuditReport, ScreenFrame, Transition } from '../types/forensics';
import { FrameImage, severityTone } from './ui';

interface FlowGraphCanvasProps {
  report: AuditReport;
  selectedFrameId: string;
  onSelectFrame: (frameId: string) => void;
}

const NODE_W = 168;
const THUMB_W = 152;
const GAP = 84;
const PAD_X = 28;
const NODE_HEADER_H = 36;
const NODE_FOOTER_H = 64;
const LABEL_ZONE_H = 92;
const MIN_FIT_ZOOM = 0.78;

interface Layout {
  thumbH: number;
  nodeH: number;
  padTop: number;
  width: number;
  height: number;
  nodeX: (index: number) => number;
}

function computeLayout(frames: ScreenFrame[], transitions: Transition[], order: Map<string, number>): Layout {
  const tallest = frames.reduce((max, f) => Math.max(max, f.height / Math.max(1, f.width)), 1.6);
  const thumbH = Math.round(clamp(THUMB_W * tallest, 200, 284));
  const nodeH = NODE_HEADER_H + thumbH + NODE_FOOTER_H + 16;
  const skips = transitions.filter((t) => {
    const a = order.get(t.from_frame_id);
    const b = order.get(t.to_frame_id);
    return a !== undefined && b !== undefined && b !== a + 1;
  }).length;
  const padTop = 24 + Math.min(skips, 4) * 22;
  const n = Math.max(frames.length, 1);
  return {
    thumbH,
    nodeH,
    padTop,
    width: PAD_X * 2 + n * NODE_W + (n - 1) * GAP,
    height: padTop + nodeH + LABEL_ZONE_H,
    nodeX: (index) => PAD_X + index * (NODE_W + GAP),
  };
}

function edgeColor(kind: Transition['kind']): string {
  if (kind === 'trap') return '#DC2626';
  if (kind === 'friction') return '#B45309';
  return '#475569';
}

function clauseList(ids: ClauseId[]): string {
  const ccpa = ids.filter(isCcpaClause).map((id) => getClause(id).clauseNumber);
  return ccpa.length ? `CCPA Clause ${ccpa.join(' & ')}` : ids.map((id) => getClause(id).shortCitation).join(' & ');
}

export default function FlowGraphCanvas({ report, selectedFrameId, onSelectFrame }: FlowGraphCanvasProps) {
  const { frames, transitions, choice_asymmetry: cai, price_drift: drift } = report;
  const order = useMemo(() => new Map(frames.map((f, i) => [f.frame_id, i])), [frames]);
  const layout = useMemo(() => computeLayout(frames, transitions, order), [frames, transitions, order]);

  const viewportRef = useRef<HTMLDivElement>(null);
  const [fitZoom, setFitZoom] = useState(1);
  const [manualZoom, setManualZoom] = useState<number | null>(null);
  const [showPath, setShowPath] = useState(false);
  const zoom = manualZoom ?? fitZoom;

  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    const observer = new ResizeObserver(([entry]) => {
      const available = entry.contentRect.width;
      setFitZoom(clamp(available / layout.width, MIN_FIT_ZOOM, 1));
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [layout.width]);

  useEffect(() => setManualZoom(null), [report.audit_id]);

  const selectedIndex = order.get(selectedFrameId) ?? 0;

  const onKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>) => {
      if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
      event.preventDefault();
      const next = clamp(selectedIndex + (event.key === 'ArrowRight' ? 1 : -1), 0, frames.length - 1);
      onSelectFrame(frames[next].frame_id);
      const button = viewportRef.current?.querySelector<HTMLButtonElement>(`[data-node="${frames[next].frame_id}"]`);
      button?.focus();
      button?.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'smooth' });
    },
    [frames, onSelectFrame, selectedIndex],
  );

  const midY = layout.padTop + NODE_HEADER_H + layout.thumbH / 2;
  const nodeBottom = layout.padTop + layout.nodeH;

  const additions = report.ledger.filter((e) => e.kind === 'addition');
  const driftClauses = Array.from(new Set(additions.map((e) => e.clause_id).filter((c): c is ClauseId => !!c)));
  const trapCallouts = Array.from(new Set(transitions.filter((t) => t.kind === 'trap' && t.callout).map((t) => t.callout)));
  const progression = frames.map((f) => f.price_inr).filter((p): p is number => p !== null);
  const maxClicks = Math.max(cai.decline_clicks, cai.accept_clicks, 1);

  return (
    <section className="panel flex min-w-0 flex-col" aria-label="Visual journey and price tracker">
      <div className="panel-header">
        <div className="min-w-0">
          <h2 className="panel-title">Visual Journey &amp; Price Tracker</h2>
          <p className="eyebrow mt-0.5 truncate">Directed state-transition graph // audit flow</p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <span className="pill pill-neutral">
            {pluralize(frames.length, 'Screen')} • {pluralize(transitions.length, 'Transition')}
          </span>
          <div className="hidden items-center rounded-md border border-hairline sm:flex" role="group" aria-label="Zoom">
            <button
              type="button"
              onClick={() => setManualZoom(clamp(+(zoom - 0.1).toFixed(2), 0.5, 1.4))}
              className="p-1.5 text-ink-muted hover:bg-paper hover:text-ink"
              aria-label="Zoom out"
            >
              <Minus className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setManualZoom(null)}
              className="flex items-center gap-1 border-x border-hairline px-2 py-1 font-mono text-[11px] text-ink-muted hover:bg-paper hover:text-ink"
              title="Fit to width"
            >
              <Maximize2 className="h-3 w-3" aria-hidden />
              {Math.round(zoom * 100)}%
            </button>
            <button
              type="button"
              onClick={() => setManualZoom(clamp(+(zoom + 0.1).toFixed(2), 0.5, 1.4))}
              className="p-1.5 text-ink-muted hover:bg-paper hover:text-ink"
              aria-label="Zoom in"
            >
              <Plus className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </div>

      {/* Graph canvas */}
      <div
        ref={viewportRef}
        className="relative overflow-x-auto overflow-y-hidden bg-[radial-gradient(#E2E0D8_1px,transparent_1px)] [background-size:18px_18px] scrollbar-thin"
        onKeyDown={onKeyDown}
        role="group"
        aria-label="Screen flow. Use left and right arrow keys to move between screens."
      >
        <div style={{ width: layout.width * zoom, height: layout.height * zoom }} className="mx-auto">
          <div className="relative origin-top-left" style={{ width: layout.width, height: layout.height, transform: `scale(${zoom})` }}>
            <svg className="pointer-events-none absolute inset-0" width={layout.width} height={layout.height} aria-hidden>
              <defs>
                {(['trap', 'friction', 'primary'] as const).map((kind) => (
                  <marker
                    key={kind}
                    id={`arrow-${kind}-${report.audit_id}`}
                    viewBox="0 0 10 10"
                    refX="8.5"
                    refY="5"
                    markerWidth="7"
                    markerHeight="7"
                    orient="auto-start-reverse"
                  >
                    <path d="M0 0 L10 5 L0 10 z" fill={edgeColor(kind)} />
                  </marker>
                ))}
              </defs>
              {transitions.map((t, i) => {
                const a = order.get(t.from_frame_id);
                const b = order.get(t.to_frame_id);
                if (a === undefined || b === undefined) return null;
                const color = edgeColor(t.kind);
                const dashed = t.kind === 'trap';
                if (b === a + 1) {
                  const x1 = layout.nodeX(a) + NODE_W + 6;
                  const x2 = layout.nodeX(b) - 6;
                  const cx = (x1 + x2) / 2;
                  return (
                    <g key={t.transition_id}>
                      <line
                        x1={x1}
                        y1={midY}
                        x2={x2}
                        y2={midY}
                        stroke={color}
                        strokeWidth={2}
                        strokeDasharray={dashed ? '6 6' : undefined}
                        className={dashed ? 'animate-dash-flow' : undefined}
                        markerEnd={`url(#arrow-${t.kind}-${report.audit_id})`}
                      />
                      <line
                        x1={cx}
                        y1={midY + 14}
                        x2={cx}
                        y2={nodeBottom + 10}
                        stroke={color}
                        strokeWidth={1}
                        strokeDasharray="2 4"
                        opacity={0.6}
                      />
                    </g>
                  );
                }
                const lift = 18 + (i % 4) * 22;
                const fromX = layout.nodeX(a) + NODE_W / 2;
                const toX = layout.nodeX(b) + NODE_W / 2;
                const top = layout.padTop - 2;
                return (
                  <path
                    key={t.transition_id}
                    d={`M${fromX} ${top} C ${fromX} ${top - lift}, ${toX} ${top - lift}, ${toX} ${top}`}
                    fill="none"
                    stroke={color}
                    strokeWidth={1.8}
                    strokeDasharray={dashed ? '6 6' : '3 4'}
                    className={dashed ? 'animate-dash-flow' : undefined}
                    markerEnd={`url(#arrow-${t.kind}-${report.audit_id})`}
                  />
                );
              })}
            </svg>

            {/* Click-count badges on adjacent edges */}
            {transitions.map((t) => {
              const a = order.get(t.from_frame_id);
              const b = order.get(t.to_frame_id);
              if (a === undefined || b === undefined || b !== a + 1) return null;
              const cx = (layout.nodeX(a) + NODE_W + layout.nodeX(b)) / 2;
              return (
                <span
                  key={`${t.transition_id}-badge`}
                  className={`absolute -translate-x-1/2 rounded-full border bg-white px-1.5 py-px font-mono text-[10px] font-semibold ${
                    t.kind === 'trap'
                      ? 'border-cherry-line text-cherry'
                      : t.kind === 'friction'
                        ? 'border-gold-line text-gold'
                        : 'border-hairline text-ink-muted'
                  }`}
                  style={{ left: cx, top: midY - 26 }}
                >
                  {t.clicks}×
                </span>
              );
            })}

            {/* Screen nodes */}
            {frames.map((frame, i) => {
              const selected = frame.frame_id === selectedFrameId;
              const prev = i > 0 ? frames[i - 1].price_inr : null;
              const delta = frame.price_inr !== null && prev !== null ? frame.price_inr - prev : 0;
              const flags = frame.boxes.length;
              const hasRed = frame.boxes.some((b) => severityTone(b.severity) === 'cherry');
              return (
                <button
                  key={frame.frame_id}
                  type="button"
                  data-node={frame.frame_id}
                  onClick={() => onSelectFrame(frame.frame_id)}
                  aria-pressed={selected}
                  aria-label={`Step ${frame.index}: ${frame.title}${frame.price_inr !== null ? `, ${formatINR(frame.price_inr)}` : ''}, ${flags} flagged elements`}
                  className={`absolute flex flex-col rounded-xl bg-white text-left transition-[box-shadow,transform,border-color] duration-150 hover:-translate-y-0.5 hover:shadow-lift ${
                    selected ? 'border-2 border-teal shadow-[0_0_0_4px_rgba(0,128,128,0.14)]' : 'border border-hairline shadow-card'
                  }`}
                  style={{ left: layout.nodeX(i), top: layout.padTop, width: NODE_W, height: layout.nodeH }}
                >
                  <span className="flex items-center gap-2 px-2.5" style={{ height: NODE_HEADER_H }}>
                    <span
                      className={`grid h-5 w-5 shrink-0 place-items-center rounded-full font-mono text-[10.5px] font-bold ${
                        selected ? 'bg-teal text-white' : 'bg-ink text-white'
                      }`}
                    >
                      {frame.index}
                    </span>
                    <span className="min-w-0 flex-1 truncate text-[12px] font-semibold text-ink">{frame.step_label}</span>
                    {frame.price_inr !== null && (
                      <span className="shrink-0 font-mono text-[11.5px] font-semibold text-ink">{formatINRShort(frame.price_inr)}</span>
                    )}
                  </span>
                  <span
                    className="relative mx-auto block overflow-hidden rounded-lg border border-hairline bg-paper-deep"
                    style={{ width: THUMB_W, height: layout.thumbH }}
                  >
                    <FrameImage frame={frame} className="h-full w-full object-contain" />
                    {frame.boxes.map((box) => (
                      <span
                        key={box.box_id}
                        className={`absolute rounded-[3px] border-[1.5px] ${
                          severityTone(box.severity) === 'cherry' ? 'border-cherry bg-cherry/10' : 'border-gold bg-gold/10'
                        }`}
                        style={{
                          left: `${(box.x / frame.width) * 100}%`,
                          top: `${(box.y / frame.height) * 100}%`,
                          width: `${(box.width / frame.width) * 100}%`,
                          height: `${(box.height / frame.height) * 100}%`,
                        }}
                        aria-hidden
                      />
                    ))}
                    {delta !== 0 && (
                      <span
                        className={`absolute left-1.5 top-1.5 rounded-full px-1.5 py-0.5 font-mono text-[9.5px] font-semibold shadow-card ${
                          delta > 0 ? 'bg-cherry text-white' : 'bg-white text-ink-muted'
                        }`}
                      >
                        {formatINR(delta, { decimals: false, signed: true })}
                      </span>
                    )}
                    {flags > 0 && (
                      <span
                        className={`absolute right-1.5 top-1.5 flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[9.5px] font-semibold text-white ${
                          hasRed ? 'bg-cherry' : 'bg-gold'
                        }`}
                      >
                        <AlertTriangle className="h-2.5 w-2.5" aria-hidden />
                        {flags}
                      </span>
                    )}
                  </span>
                  <span className="block px-2.5 pt-2" style={{ height: NODE_FOOTER_H }}>
                    <span className="block truncate text-[12px] font-semibold text-ink">
                      {frame.index}. {frame.title}
                    </span>
                    <span className="mt-0.5 line-clamp-2 text-[10.5px] leading-snug text-ink-muted">{frame.note}</span>
                  </span>
                </button>
              );
            })}

            {/* Edge callouts */}
            {transitions.map((t, i) => {
              const a = order.get(t.from_frame_id);
              const b = order.get(t.to_frame_id);
              if (a === undefined || b === undefined) return null;
              const adjacent = b === a + 1;
              const cx = adjacent ? (layout.nodeX(a) + NODE_W + layout.nodeX(b)) / 2 : (layout.nodeX(a) + layout.nodeX(b) + NODE_W) / 2;
              const top = adjacent ? nodeBottom + 12 : Math.max(2, layout.padTop - 30 - (i % 4) * 22);
              return (
                <div
                  key={`${t.transition_id}-label`}
                  className="absolute flex -translate-x-1/2 flex-col items-center gap-1 text-center"
                  style={{ left: cx, top, width: NODE_W + GAP - 12 }}
                >
                  <span className="max-w-full truncate rounded-md border border-hairline bg-white px-2 py-0.5 text-[10.5px] font-medium text-ink-soft shadow-card">
                    {t.action_label} <span className="font-mono text-ink-faint">({pluralize(t.clicks, 'click')})</span>
                  </span>
                  {t.price_delta_inr !== 0 && (
                    <span
                      className={`max-w-full animate-callout-in truncate rounded-full px-2 py-0.5 font-mono text-[10.5px] font-semibold ${
                        t.price_delta_inr > 0 && t.kind === 'trap'
                          ? 'bg-cherry text-white'
                          : t.price_delta_inr > 0
                            ? 'border border-cherry-line bg-cherry-tint text-cherry-deep'
                            : 'border border-gold-line bg-gold-tint text-gold'
                      }`}
                      style={{ animationDelay: `${i * 120}ms` }}
                    >
                      {formatINR(t.price_delta_inr, { signed: true })}
                      {t.callout ? ` ${t.callout}` : ''}
                    </span>
                  )}
                  {t.price_delta_inr === 0 && t.kind !== 'primary' && (
                    <span className="max-w-full truncate rounded-full border border-gold-line bg-gold-tint px-2 py-0.5 font-mono text-[10px] font-semibold text-gold">
                      Friction • {clauseList(t.clause_ids)}
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {/* Forensic callouts */}
      <div className="space-y-4 border-t border-hairline p-4 sm:p-5">
        {drift.delta_inr > 0 && (
          <div className="rounded-lg border border-cherry-line bg-cherry-tint px-4 py-3 text-center text-[13.5px] font-medium text-cherry-deep">
            {formatINR(drift.delta_inr, { decimals: !Number.isInteger(drift.delta_inr) })} added without clear consent
            {additions.length > 0 && (
              <span className="font-normal">
                {' '}
                ({additions.map((e) => `${e.item} ${formatINR(e.amount_inr, { decimals: !Number.isInteger(e.amount_inr) })}`).join(' + ')})
              </span>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2">
          {drift.delta_inr !== 0 && (
            <span className="pill whitespace-normal border-transparent bg-cherry py-1 font-mono text-white">
              {formatINR(drift.delta_inr, { signed: true, decimals: false })} {trapCallouts.join(' & ') || 'Price Drift'}
              {driftClauses.length > 0 && ` • ${clauseList(driftClauses)}`}
            </span>
          )}
          <span className="pill pill-gold whitespace-normal py-1 font-mono">
            CAI: {cai.score.toFixed(1)} / 10 • Accept: {pluralize(cai.accept_clicks, 'click')} vs. Decline:{' '}
            {pluralize(cai.decline_clicks, 'click')}
          </span>
          {progression.length > 1 && (
            <span className="pill pill-neutral whitespace-normal py-1 font-mono">{progression.map((p) => formatINRShort(p)).join(' → ')}</span>
          )}
        </div>

        {/* Step-by-step INR Price-Drift Waterfall bar */}
        {progression.length > 0 && (
          <div className="rounded-lg border border-hairline bg-white p-4">
            <div className="flex items-center justify-between gap-2">
              <p className="eyebrow text-ink-muted">Step-by-step INR Price-Drift Waterfall</p>
              <span className="font-mono text-[11px] font-semibold text-ink">
                {formatINR(drift.base_inr, { decimals: false })} → {formatINR(drift.final_inr, { decimals: false })}
              </span>
            </div>
            <div className="mt-3 space-y-2">
              {(() => {
                const maxPrice = Math.max(...progression, 1);
                let prevPrice = frames.find((f) => f.price_inr !== null)?.price_inr ?? 0;
                return frames
                  .filter((f): f is ScreenFrame & { price_inr: number } => f.price_inr !== null)
                  .map((f, idx) => {
                    const stepDelta = idx === 0 ? 0 : f.price_inr - prevPrice;
                    const baseWidth = (Math.min(prevPrice, f.price_inr) / maxPrice) * 100;
                    const deltaWidth = stepDelta > 0 ? (stepDelta / maxPrice) * 100 : 0;
                    const totalWidth = (f.price_inr / maxPrice) * 100;
                    prevPrice = f.price_inr;
                    return (
                      <div key={f.frame_id} className="grid grid-cols-[120px_1fr_92px] items-center gap-2 text-[11.5px]">
                        <span className="truncate font-medium text-ink-soft" title={f.title}>
                          {f.index}. {f.step_label}
                        </span>
                        <div className="flex h-3 overflow-hidden rounded-full bg-paper-deep">
                          {idx === 0 || stepDelta <= 0 ? (
                            <div className="h-full rounded-full bg-ink" style={{ width: `${Math.max(4, totalWidth)}%` }} />
                          ) : (
                            <>
                              <div className="h-full bg-ink/80" style={{ width: `${Math.max(2, baseWidth)}%` }} />
                              <div className="h-full bg-cherry" style={{ width: `${Math.max(2, deltaWidth)}%` }} />
                            </>
                          )}
                        </div>
                        <span className="text-right font-mono tabular-nums text-ink">
                          {formatINR(f.price_inr, { decimals: false })}
                          {stepDelta > 0 && (
                            <span className="ml-1 text-[10px] font-semibold text-cherry">
                              (+{formatINR(stepDelta, { decimals: false })})
                            </span>
                          )}
                        </span>
                      </div>
                    );
                  });
              })()}
            </div>
          </div>
        )}

        <div className="rounded-lg border border-hairline bg-paper/60 p-4">
          <div className="flex items-center justify-between gap-3">
            <p className="eyebrow text-ink-muted">Compare effort to complete vs. remove / cancel</p>
            <MousePointerClick className="h-4 w-4 text-ink-faint" aria-hidden />
          </div>
          <div className="mt-3 space-y-3">
            <div>
              <p className="text-[12.5px] text-ink">
                <span className="font-semibold">To Pay / Accept:</span> {pluralize(cai.accept_clicks, 'Tap')}
                <span className="text-ink-muted"> (symmetrical proceed)</span>
              </p>
              <div className="mt-1.5 h-2.5 rounded-full bg-hairline">
                <div className="h-full rounded-full bg-teal" style={{ width: `${Math.max(6, (cai.accept_clicks / maxClicks) * 100)}%` }} />
              </div>
            </div>
            <div>
              <p className="text-[12.5px] text-ink">
                <span className="font-semibold">To Cancel / Remove:</span> {pluralize(cai.decline_clicks, 'Tap')}
                <span className="text-ink-muted"> ({cai.decline_path.length} distinct interaction points)</span>
              </p>
              <div className="mt-1.5 h-2.5 rounded-full bg-hairline">
                <div className="h-full rounded-full bg-cherry" style={{ width: `${(cai.decline_clicks / maxClicks) * 100}%` }} />
              </div>
            </div>
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <span className="pill pill-neutral whitespace-normal py-1 font-mono">
              Choice Asymmetry: {cai.score.toFixed(1)} / 10 • {cai.friction_level} Friction Disparity
            </span>
            <button
              type="button"
              onClick={() => setShowPath((v) => !v)}
              aria-expanded={showPath}
              className="inline-flex items-center gap-1 text-[12px] font-semibold text-teal hover:text-teal-hover"
            >
              <RouteIcon className="h-3.5 w-3.5" aria-hidden />
              {showPath ? 'Hide' : 'Show'} decline path
              <ChevronDown className={`h-3.5 w-3.5 transition-transform ${showPath ? 'rotate-180' : ''}`} aria-hidden />
            </button>
          </div>
          {showPath && (
            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              <div>
                <p className="eyebrow mb-1.5 text-teal">Accept path</p>
                <ol className="space-y-1">
                  {cai.accept_path.map((step, i) => (
                    <li key={step} className="flex gap-2 text-[12px] text-ink-soft">
                      <span className="font-mono text-teal">{i + 1}.</span>
                      {step}
                    </li>
                  ))}
                </ol>
              </div>
              <div>
                <p className="eyebrow mb-1.5 text-cherry">Decline / cancel path</p>
                <ol className="space-y-1">
                  {cai.decline_path.map((step, i) => (
                    <li key={step} className="flex gap-2 text-[12px] text-ink-soft">
                      <span className="font-mono text-cherry">{i + 1}.</span>
                      {step}
                    </li>
                  ))}
                </ol>
              </div>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
