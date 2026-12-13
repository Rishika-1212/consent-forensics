import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from 'react';
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from 'lucide-react';

export type ToastVariant = 'success' | 'error' | 'warning' | 'info';

export interface ToastInput {
  title: string;
  description?: string;
  action?: { label: string; onClick: () => void };
  /** ms; 0 keeps the toast until dismissed. */
  duration?: number;
}

interface Toast extends ToastInput {
  id: number;
  variant: ToastVariant;
}

interface ToastApi {
  success: (t: ToastInput) => number;
  error: (t: ToastInput) => number;
  warning: (t: ToastInput) => number;
  info: (t: ToastInput) => number;
  dismiss: (id: number) => void;
}

const ToastContext = createContext<ToastApi | null>(null);

const STYLES: Record<ToastVariant, { icon: typeof Info; bar: string; iconClass: string }> = {
  success: { icon: CheckCircle2, bar: 'bg-teal', iconClass: 'text-teal' },
  error: { icon: XCircle, bar: 'bg-cherry', iconClass: 'text-cherry' },
  warning: { icon: AlertTriangle, bar: 'bg-gold', iconClass: 'text-gold' },
  info: { icon: Info, bar: 'bg-ink', iconClass: 'text-ink' },
};

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const nextId = useRef(1);
  const timers = useRef(new Map<number, number>());

  const dismiss = useCallback((id: number) => {
    setToasts((list) => list.filter((t) => t.id !== id));
    const timer = timers.current.get(id);
    if (timer) window.clearTimeout(timer);
    timers.current.delete(id);
  }, []);

  const push = useCallback(
    (variant: ToastVariant, input: ToastInput) => {
      const id = nextId.current++;
      const duration = input.duration ?? (variant === 'error' ? 8000 : 5000);
      setToasts((list) => [...list.slice(-3), { ...input, id, variant }]);
      if (duration > 0)
        timers.current.set(
          id,
          window.setTimeout(() => dismiss(id), duration),
        );
      return id;
    },
    [dismiss],
  );

  const api = useMemo<ToastApi>(
    () => ({
      success: (t) => push('success', t),
      error: (t) => push('error', t),
      warning: (t) => push('warning', t),
      info: (t) => push('info', t),
      dismiss,
    }),
    [push, dismiss],
  );

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div
        aria-live="polite"
        aria-relevant="additions"
        className="pointer-events-none fixed bottom-4 right-4 z-[80] flex w-[min(92vw,380px)] flex-col gap-2"
      >
        {toasts.map((toast) => {
          const style = STYLES[toast.variant];
          const Icon = style.icon;
          return (
            <div
              key={toast.id}
              role={toast.variant === 'error' ? 'alert' : 'status'}
              className="pointer-events-auto relative flex animate-toast-in gap-3 overflow-hidden rounded-lg border border-hairline bg-white py-3 pl-4 pr-3 shadow-lift"
            >
              <span className={`absolute inset-y-0 left-0 w-1 ${style.bar}`} aria-hidden />
              <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${style.iconClass}`} aria-hidden />
              <div className="min-w-0 flex-1">
                <p className="text-sm font-semibold text-ink">{toast.title}</p>
                {toast.description && <p className="mt-0.5 text-[12.5px] leading-snug text-ink-muted">{toast.description}</p>}
                {toast.action && (
                  <button
                    type="button"
                    onClick={() => {
                      toast.action?.onClick();
                      dismiss(toast.id);
                    }}
                    className="mt-1.5 text-[12.5px] font-semibold text-teal hover:text-teal-hover"
                  >
                    {toast.action.label}
                  </button>
                )}
              </div>
              <button
                type="button"
                onClick={() => dismiss(toast.id)}
                className="self-start rounded p-0.5 text-ink-faint hover:bg-paper hover:text-ink"
                aria-label="Dismiss notification"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error('useToast must be used inside <ToastProvider>');
  return ctx;
}
