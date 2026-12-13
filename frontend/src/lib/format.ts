const inr2 = new Intl.NumberFormat('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const inr0 = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 });
const pct = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 1 });

/** ₹ amount with Indian digit grouping (₹1,00,000.00). */
export function formatINR(amount: number, options: { decimals?: boolean; signed?: boolean } = {}): string {
  const { decimals = true, signed = false } = options;
  const abs = Math.abs(amount);
  const body = decimals ? inr2.format(abs) : inr0.format(abs);
  const sign = amount < 0 ? '−' : signed ? '+' : '';
  return `${sign}₹${body}`;
}

/** Compact ₹ used on graph nodes: ₹450, ₹57,687. */
export function formatINRShort(amount: number): string {
  return formatINR(amount, { decimals: !Number.isInteger(amount) });
}

export function formatPct(value: number, signed = true): string {
  const sign = value > 0 && signed ? '+' : value < 0 ? '−' : '';
  return `${sign}${pct.format(Math.abs(value))}%`;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

const ist = new Intl.DateTimeFormat('en-IN', {
  timeZone: 'Asia/Kolkata',
  day: '2-digit',
  month: 'short',
  year: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
});

export function formatIST(iso: string | null | undefined): string {
  if (!iso) return '—';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '—';
  return `${ist.format(date)} IST`;
}

export function shortHash(hash: string, head = 10, tail = 6): string {
  if (hash.length <= head + tail + 1) return hash;
  return `${hash.slice(0, head)}…${hash.slice(-tail)}`;
}

export function pluralize(count: number, singular: string, plural = `${singular}s`): string {
  return `${count} ${count === 1 ? singular : plural}`;
}

export function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}
