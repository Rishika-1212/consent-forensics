/**
 * Minimal History-API router. Routes:
 *   /                         → landing (audit intake + case studies)
 *   /audit/:auditId           → visual journey & findings workspace
 *   /audit/:auditId/dossier   → screen proof & NCH dossier view
 */
import { useSyncExternalStore, type MouseEvent } from 'react';

export type Route =
  | { name: 'landing'; hash: string }
  | { name: 'audit'; auditId: string }
  | { name: 'dossier'; auditId: string }
  | { name: 'not-found'; path: string };

const NAV_EVENT = 'cf:navigate';

export const paths = {
  landing: (): string => '/',
  audit: (auditId: string): string => `/audit/${encodeURIComponent(auditId)}`,
  dossier: (auditId: string): string => `/audit/${encodeURIComponent(auditId)}/dossier`,
};

function safeDecode(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

export function parseRoute(pathname: string, hash = ''): Route {
  const clean = pathname.replace(/\/+$/, '') || '/';
  if (clean === '/') return { name: 'landing', hash: hash.replace(/^#/, '') };
  const match = clean.match(/^\/audit\/([^/]+)(\/dossier)?$/);
  if (match) {
    const auditId = safeDecode(match[1]);
    return match[2] ? { name: 'dossier', auditId } : { name: 'audit', auditId };
  }
  return { name: 'not-found', path: pathname };
}

export function navigate(to: string, options: { replace?: boolean } = {}): void {
  const current = window.location.pathname + window.location.search + window.location.hash;
  if (current === to) return;
  if (options.replace) window.history.replaceState({}, '', to);
  else window.history.pushState({}, '', to);
  window.dispatchEvent(new Event(NAV_EVENT));
  window.scrollTo({ top: 0, behavior: 'auto' });
}

function subscribe(onChange: () => void): () => void {
  window.addEventListener('popstate', onChange);
  window.addEventListener(NAV_EVENT, onChange);
  return () => {
    window.removeEventListener('popstate', onChange);
    window.removeEventListener(NAV_EVENT, onChange);
  };
}

function snapshot(): string {
  return window.location.pathname + window.location.hash;
}

export function useLocationKey(): string {
  return useSyncExternalStore(subscribe, snapshot, () => '/');
}

export function useRoute(): Route {
  const key = useLocationKey();
  const hashIndex = key.indexOf('#');
  const pathname = hashIndex === -1 ? key : key.slice(0, hashIndex);
  const hash = hashIndex === -1 ? '' : key.slice(hashIndex);
  return parseRoute(pathname, hash);
}

/** Intercepts plain left-clicks on internal <a> elements so they use pushState. */
export function handleLinkClick(event: MouseEvent<HTMLAnchorElement>, to: string): void {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
    return;
  }
  event.preventDefault();
  navigate(to);
}
