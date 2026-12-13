import { useEffect, useMemo, useState } from 'react';
import { AlertOctagon, ArrowDownRight, ArrowUpRight, CheckCircle2, Cpu, RefreshCw, XCircle } from 'lucide-react';
import { describeError, loadBenchmark } from '../api/client';
import { classScores } from '../lib/metrics';
import type { BenchmarkConfusionMatrix, BenchmarkEnvelope, BenchmarkMetricValue } from '../types/forensics';
import { Modal, Spinner } from './ui';

const METRIC_META: {
  key: string;
  label: string;
  description: string;
  higherIsBetter: boolean;
}[] = [
  {
    key: 'category_accuracy',
    label: 'Category accuracy',
    description: 'Predicted label (0–8) equals gold across all held-out flows.',
    higherIsBetter: true,
  },
  {
    key: 'statutory_citation_accuracy',
    label: 'Statutory citation accuracy',
    description: 'Exact canonical CCPA Annexure 1 citation match on violation flows.',
    higherIsBetter: true,
  },
  {
    key: 'dpdp_section_6_4_mapping',
    label: 'DPDP Section 6(4) mapping',
    description: 'Exact match on DPDP Act, 2023 — Section 6(4) applicability (all flows).',
    higherIsBetter: true,
  },
  {
    key: 'dpdp_section_6_4_recall',
    label: 'DPDP Section 6(4) recall (positives)',
    description: 'Share of DPDP-positive flows correctly cited under Section 6(4).',
    higherIsBetter: true,
  },
  {
    key: 'clean_flow_false_positives',
    label: 'Clean-flow false positives',
    description: 'Gold-Compliant flows mistakenly flagged as dark patterns.',
    higherIsBetter: false,
  },
  {
    key: 'schema_valid_outputs',
    label: 'Schema-valid outputs',
    description: 'Replies passing strict shared/ccpa_clauses contract validation.',
    higherIsBetter: true,
  },
  {
    key: 'out_of_scope_citations',
    label: 'Out-of-scope citations',
    description: 'Replies referencing GDPR, FTC, or non-6(4) DPDP provisions.',
    higherIsBetter: false,
  },
  {
    key: 'call_errors',
    label: 'Call / transport errors',
    description: 'Requests that failed transport, parsing, or returned HTTP errors.',
    higherIsBetter: false,
  },
];

function fmtMetric(metric: BenchmarkMetricValue | undefined): string {
  if (!metric || metric.value === null) return 'n/a';
  return `${metric.k}/${metric.n} (${(metric.value * 100).toFixed(1)}%)`;
}

function ConfusionGrid({ cm }: { cm: BenchmarkConfusionMatrix }) {
  const scores = useMemo(() => classScores(cm.matrix), [cm.matrix]);
  return (
    <div className="overflow-x-auto scrollbar-thin">
      <table className="border-separate border-spacing-[3px] text-[11px]">
        <thead>
          <tr>
            <th scope="col" className="pr-2 text-left align-bottom font-mono text-[10px] font-medium text-ink-faint">
              gold ↓ / pred →
            </th>
            {cm.labels.map((label, j) => (
              <th
                key={label}
                scope="col"
                title={label}
                className="w-9 text-center font-mono text-[10.5px] font-semibold text-ink-muted"
              >
                C{j}
              </th>
            ))}
            <th scope="col" title="Invalid / error" className="w-9 text-center font-mono text-[10.5px] font-semibold text-cherry">
              INV
            </th>
            <th scope="col" className="pl-2 text-right font-mono text-[10.5px] font-semibold text-ink-muted">
              F1
            </th>
          </tr>
        </thead>
        <tbody>
          {cm.matrix.map((row, i) => {
            const inv = cm.invalid_or_error_by_gold[i] ?? 0;
            const total = row.reduce((a, b) => a + b, 0) + inv || 1;
            return (
              <tr key={cm.labels[i]}>
                <th scope="row" className="whitespace-nowrap pr-2 text-left font-medium text-ink-soft">
                  <span className="mr-1 font-mono text-ink-faint">C{i}</span>
                  {cm.labels[i]}
                </th>
                {row.map((value, j) => {
                  const share = value / total;
                  const diagonal = i === j;
                  const bg =
                    value === 0
                      ? 'rgba(226,224,216,0.35)'
                      : diagonal
                        ? `rgba(0,128,128,${0.15 + share * 0.75})`
                        : `rgba(220,38,38,${0.12 + share * 0.6})`;
                  const fg = value === 0 ? '#94A3B8' : share > 0.5 ? '#FFFFFF' : '#0F172A';
                  return (
                    <td
                      key={`${cm.labels[i]}-${cm.labels[j]}`}
                      className="h-8 w-9 rounded text-center font-mono font-semibold"
                      style={{ background: bg, color: fg }}
                      title={`${cm.labels[i]} → ${cm.labels[j]}: ${value}`}
                    >
                      {value}
                    </td>
                  );
                })}
                <td
                  className="h-8 w-9 rounded text-center font-mono font-semibold"
                  style={{
                    background: inv > 0 ? 'rgba(220,38,38,0.22)' : 'rgba(226,224,216,0.35)',
                    color: inv > 0 ? '#991B1B' : '#94A3B8',
                  }}
                  title={`${cm.labels[i]} → Invalid/Error: ${inv}`}
                >
                  {inv}
                </td>
                <td className="pl-2 text-right font-mono text-ink">{scores[i]?.f1.toFixed(2) ?? '0.00'}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export default function BenchmarkModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [envelope, setEnvelope] = useState<BenchmarkEnvelope | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [which, setWhich] = useState<string>('fine_tuned');
  const [refreshFlag, setRefreshFlag] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    loadBenchmark(controller.signal, refreshFlag)
      .then((env) => {
        if (controller.signal.aborted) return;
        setEnvelope(env);
        const keys = Object.keys(env.report.systems);
        if (keys.length > 0 && !keys.includes(which)) {
          setWhich(keys.includes('fine_tuned') ? 'fine_tuned' : keys[0]);
        }
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(describeError(err));
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false);
          setRefreshFlag(false);
        }
      });
    return () => controller.abort();
  }, [open, attempt]);

  const report = envelope?.report;
  const systemKeys = report ? Object.keys(report.systems) : [];
  const baseSys = report?.systems.base;
  const tunedSys = report?.systems.fine_tuned;
  const activeSys = report?.systems[which] ?? (systemKeys[0] ? report?.systems[systemKeys[0]] : undefined);

  return (
    <Modal
      open={open}
      onClose={onClose}
      width="max-w-5xl"
      title={
        report
          ? `Adaption Model Evaluation — ${report.heldout.file} (n=${report.heldout.n})`
          : 'Adaption Model Evaluation — Held-Out Benchmark'
      }
      subtitle="Live measurements computed by ai_pipeline/evaluate_benchmark.py against locked data/heldout_test.jsonl."
    >
      {loading && !report ? (
        <div className="space-y-3 py-2" aria-busy="true">
          <div className="skeleton h-20 w-full" />
          <div className="skeleton h-56 w-full" />
          <div className="skeleton h-40 w-full" />
        </div>
      ) : error && !report ? (
        <div className="rounded-lg border border-cherry-line bg-cherry-tint p-4 text-sm text-cherry-deep">
          <div className="flex items-start gap-2.5">
            <AlertOctagon className="mt-0.5 h-5 w-5 shrink-0" aria-hidden />
            <div>
              <p className="font-semibold">Benchmark run unavailable</p>
              <p className="mt-1 text-[13px]">{error}</p>
            </div>
          </div>
          <button
            type="button"
            onClick={() => {
              setRefreshFlag(true);
              setAttempt((n) => n + 1);
            }}
            className="btn-primary mt-3"
          >
            <RefreshCw className="h-4 w-4" aria-hidden /> Retry evaluation
          </button>
        </div>
      ) : report ? (
        <div className="space-y-6">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-hairline bg-white px-3.5 py-2.5 text-[12px] text-ink-muted">
            <div>
              Split: <code className="font-mono text-ink">{report.heldout.file}</code> ·{' '}
              <span className="font-mono text-ink">
                n={report.heldout.n} ({report.heldout.n_violation} violation, {report.heldout.n_clean} clean, {report.heldout.n_dpdp_positive} DPDP 6(4))
              </span>{' '}
              · sha256 <code className="font-mono">{report.heldout.sha256.slice(0, 12)}…</code>
            </div>
            <button
              type="button"
              disabled={loading}
              onClick={() => {
                setRefreshFlag(true);
                setAttempt((n) => n + 1);
              }}
              className="inline-flex items-center gap-1 font-semibold text-teal hover:underline disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden /> Re-run benchmark
            </button>
          </div>

          <div className={`grid gap-3 ${systemKeys.length > 1 ? 'sm:grid-cols-2' : ''}`}>
            {systemKeys.map((key) => {
              const sys = report.systems[key];
              const isTuned = key === 'fine_tuned';
              return (
                <div
                  key={key}
                  className={`rounded-lg border p-3.5 ${isTuned ? 'border-teal-line bg-teal-tint/40' : 'border-hairline bg-white'}`}
                >
                  <p className="flex items-center gap-2 text-[13px] font-semibold text-ink">
                    <Cpu className={`h-4 w-4 ${isTuned ? 'text-teal' : 'text-ink-faint'}`} aria-hidden />
                    {sys.display_name}
                  </p>
                  <p className="mt-1 font-mono text-[11px] text-ink-muted">{sys.model_id}</p>
                  <p className="mt-1 text-[11.5px] text-ink-faint">
                    Median latency: {sys.latency_ms.median !== null ? `${Math.round(sys.latency_ms.median)} ms` : 'n/a'} (n={sys.latency_ms.n})
                  </p>
                </div>
              );
            })}
          </div>

          <section>
            <p className="eyebrow mb-2">Measured metrics (k/n)</p>
            <div className="overflow-x-auto rounded-lg border border-hairline bg-white scrollbar-thin">
              <table className="w-full min-w-[560px] text-left text-[12.5px]">
                <thead className="bg-paper text-[11px] uppercase tracking-wider text-ink-muted">
                  <tr>
                    <th scope="col" className="px-3 py-2 font-semibold">
                      Metric
                    </th>
                    {baseSys && (
                      <th scope="col" className="px-3 py-2 text-right font-semibold">
                        Base
                      </th>
                    )}
                    {tunedSys && (
                      <th scope="col" className="px-3 py-2 text-right font-semibold">
                        Adaption
                      </th>
                    )}
                    {baseSys && tunedSys && (
                      <th scope="col" className="px-3 py-2 text-right font-semibold">
                        Δ
                      </th>
                    )}
                  </tr>
                </thead>
                <tbody className="divide-y divide-hairline">
                  {METRIC_META.map((meta) => {
                    const b = baseSys?.metrics[meta.key];
                    const t = tunedSys?.metrics[meta.key];
                    const diffPct =
                      b?.value !== null && b?.value !== undefined && t?.value !== null && t?.value !== undefined
                        ? (t.value - b.value) * 100
                        : null;
                    const improved = diffPct === null ? false : meta.higherIsBetter ? diffPct >= 0 : diffPct <= 0;
                    return (
                      <tr key={meta.key}>
                        <td className="px-3 py-2">
                          <span className="font-medium text-ink">{meta.label}</span>
                          <span className="block text-[11px] text-ink-faint">{meta.description}</span>
                        </td>
                        {baseSys && (
                          <td className="whitespace-nowrap px-3 py-2 text-right font-mono text-ink-muted">{fmtMetric(b)}</td>
                        )}
                        {tunedSys && (
                          <td className="whitespace-nowrap px-3 py-2 text-right font-mono font-semibold text-ink">{fmtMetric(t)}</td>
                        )}
                        {baseSys && tunedSys && (
                          <td
                            className={`whitespace-nowrap px-3 py-2 text-right font-mono font-semibold ${
                              diffPct === 0 ? 'text-ink-muted' : improved ? 'text-teal' : 'text-cherry'
                            }`}
                          >
                            {diffPct !== null ? (
                              <span className="inline-flex items-center gap-0.5">
                                {improved ? <ArrowUpRight className="h-3.5 w-3.5" aria-hidden /> : <ArrowDownRight className="h-3.5 w-3.5" aria-hidden />}
                                {diffPct > 0 ? `+${diffPct.toFixed(1)}` : diffPct.toFixed(1)} pts
                              </span>
                            ) : (
                              'n/a'
                            )}
                          </td>
                        )}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </section>

          {activeSys && (
            <section>
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <p className="eyebrow">9×9 confusion matrix · C0–C8</p>
                {systemKeys.length > 1 && (
                  <div className="inline-flex rounded-md border border-hairline bg-white p-0.5" role="group" aria-label="Model">
                    {systemKeys.map((k) => (
                      <button
                        key={k}
                        type="button"
                        onClick={() => setWhich(k)}
                        aria-pressed={which === k}
                        className={`rounded px-2.5 py-1 text-[12px] font-medium ${which === k ? 'bg-ink text-white' : 'text-ink-muted hover:text-ink'}`}
                      >
                        {report.systems[k].display_name}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              <div className="rounded-lg border border-hairline bg-white p-3">
                <ConfusionGrid cm={activeSys.confusion_matrix} />
                <p className="mt-2 text-[11px] text-ink-faint">
                  Rows = gold labels, columns = model predictions. C0 = Compliant, C1–C8 = CCPA Annexure 1 Clauses 1–8, INV = invalid/error.
                </p>
              </div>
            </section>
          )}

          {Object.keys(report.qualitative).length > 0 && (
            <section className="grid gap-4 md:grid-cols-2">
              {(['wins', 'fine_tuned_failures', 'base_failures', 'regressions'] as const).map((bucket) => {
                const items = report.qualitative[bucket];
                if (!items || items.length === 0) return null;
                const isWin = bucket === 'wins';
                return (
                  <div key={bucket}>
                    <p className={`eyebrow mb-2 ${isWin ? 'text-teal' : 'text-cherry'}`}>{bucket.replace(/_/g, ' ')}</p>
                    <ul className="space-y-2">
                      {items.map((item) => (
                        <li key={`${bucket}-${item.flow_id}`} className="flex gap-2.5 rounded-lg border border-hairline bg-white p-3">
                          {isWin ? (
                            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-teal" aria-hidden />
                          ) : (
                            <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-cherry" aria-hidden />
                          )}
                          <div>
                            <p className="text-[12.5px] font-semibold text-ink">
                              {item.flow_id} · {item.platform} ({item.gold.category})
                            </p>
                            <p className="mt-0.5 text-[12px] leading-snug text-ink-muted">{item.scenario}</p>
                            {item.fine_tuned && (
                              <p className="mt-1 font-mono text-[10.5px] text-ink-faint">
                                Adaption: {item.fine_tuned.predicted_category}
                              </p>
                            )}
                            {item.base && (
                              <p className="font-mono text-[10.5px] text-ink-faint">Base: {item.base.predicted_category}</p>
                            )}
                          </div>
                        </li>
                      ))}
                    </ul>
                  </div>
                );
              })}
            </section>
          )}
        </div>
      ) : (
        <div className="flex items-center gap-2 py-6 text-sm text-ink-muted">
          <Spinner /> Loading benchmark…
        </div>
      )}
    </Modal>
  );
}
