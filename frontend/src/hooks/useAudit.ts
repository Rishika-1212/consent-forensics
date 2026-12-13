import { useCallback, useEffect, useState } from 'react';
import { ApiError, describeError, getHealth, getPresets, loadAudit } from '../api/client';
import { rememberAudit } from '../lib/browser';
import type { AuditEnvelope, PresetSummary } from '../types/forensics';

export type AuditState =
  | { status: 'loading' }
  | { status: 'ready'; envelope: AuditEnvelope }
  | { status: 'processing'; auditId: string }
  | { status: 'error'; message: string; notFound: boolean };

/** Loads an audit directly from the backend API and records it in "Past Audits". */
export function useAudit(auditId: string): { state: AuditState; reload: () => void } {
  const [state, setState] = useState<AuditState>({ status: 'loading' });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: 'loading' });
    loadAudit(auditId, controller.signal)
      .then((envelope) => {
        if (controller.signal.aborted) return;
        setState({ status: 'ready', envelope });
        rememberAudit({
          audit_id: envelope.report.audit_id,
          session_code: envelope.report.session_code,
          title: envelope.report.title,
        });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        const notFound = error instanceof ApiError && error.status === 404;
        setState({ status: 'error', message: describeError(error), notFound });
      });
    return () => controller.abort();
  }, [auditId, attempt]);

  const reload = useCallback(() => setAttempt((n) => n + 1), []);
  return { state, reload };
}

export type PresetsState = {
  presets: PresetSummary[];
  loading: boolean;
  error: string | null;
  reload: () => void;
};

/** Loads the seeded Golden Case Studies from GET /api/v1/cases/presets. */
export function usePresets(): PresetsState {
  const [presets, setPresets] = useState<PresetSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    getPresets(controller.signal)
      .then((items) => {
        if (!controller.signal.aborted) setPresets(items);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(describeError(err));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [attempt]);

  const reload = useCallback(() => setAttempt((n) => n + 1), []);
  return { presets, loading, error, reload };
}

export type ApiHealth = 'checking' | 'online' | 'offline';

/** Pings /health once on mount. */
export function useApiHealth(): ApiHealth {
  const [health, setHealth] = useState<ApiHealth>('checking');
  useEffect(() => {
    const controller = new AbortController();
    getHealth(controller.signal)
      .then((res) => setHealth(res.status === 'ok' || res.status === 'degraded' ? 'online' : 'offline'))
      .catch(() => {
        if (!controller.signal.aborted) setHealth('offline');
      });
    return () => controller.abort();
  }, []);
  return health;
}
