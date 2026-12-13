/** Browser utilities: clipboard, file saving, and small localStorage stores. */
import type { LocalFileHash, RecentAudit } from '../types/forensics';

export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fall back to execCommand below */
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.position = 'fixed';
  area.style.opacity = '0';
  document.body.appendChild(area);
  area.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  }
  document.body.removeChild(area);
  return ok;
}

export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.rel = 'noopener';
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(url), 30_000);
}

function readJson<T>(key: string, fallback: T): T {
  try {
    const raw = window.localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as T) : fallback;
  } catch {
    return fallback;
  }
}

function writeJson(key: string, value: unknown): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* storage may be full or disabled (private mode); persistence is best-effort */
  }
}

const RECENT_KEY = 'cf.recentAudits.v1';
const HASHES_KEY = 'cf.uploadHashes.v1';
const MAX_RECENT = 8;

export function getRecentAudits(): RecentAudit[] {
  const list = readJson<RecentAudit[]>(RECENT_KEY, []);
  return Array.isArray(list) ? list.filter((r) => typeof r?.audit_id === 'string') : [];
}

export function rememberAudit(entry: Omit<RecentAudit, 'visited_at'>): void {
  const next: RecentAudit[] = [
    { ...entry, visited_at: new Date().toISOString() },
    ...getRecentAudits().filter((r) => r.audit_id !== entry.audit_id),
  ].slice(0, MAX_RECENT);
  writeJson(RECENT_KEY, next);
}

/** Client-side SHA-256 digests of uploaded files, used to cross-check server custody records. */
export function storeUploadHashes(auditId: string, hashes: LocalFileHash[]): void {
  const all = readJson<Record<string, LocalFileHash[]>>(HASHES_KEY, {});
  all[auditId] = hashes;
  const keys = Object.keys(all);
  if (keys.length > 20) delete all[keys[0]];
  writeJson(HASHES_KEY, all);
}

export function getUploadHashes(auditId: string): LocalFileHash[] {
  const all = readJson<Record<string, LocalFileHash[]>>(HASHES_KEY, {});
  return Array.isArray(all[auditId]) ? all[auditId] : [];
}
