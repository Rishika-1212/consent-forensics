/**
 * Typed API client for the Consent-Forensics FastAPI backend.
 *
 * Base URL: `import.meta.env.VITE_API_BASE_URL` (absolute, no trailing slash). When empty the
 * client calls same-origin `/api/v1/*` (proxied by Vite in dev).
 *
 * Endpoints
 *   GET  /health
 *   GET  /api/v1/cases/presets
 *   POST /api/v1/audits/analyze                multipart: files[] (2–6 images or 1 MP4)
 *   GET  /api/v1/audits/{audit_id}             → AuditResponseSchema
 *   GET  /api/v1/audits/{audit_id}/dossier.pdf → application/pdf
 *   GET  /api/v1/metrics/adaption-benchmark    → BenchmarkResponse
 */
import { getClause, NCH_CHANNELS, type ClauseId } from '../constants/ccpaClauses';
import { getLocalAudit } from '../lib/localForensics';
import type {
  AuditEnvelope,
  AuditListResponse,
  AuditReport,
  AuditStatusResponse,
  BenchmarkEnvelope,
  BenchmarkReport,
  BoundingBox,
  CustodyRecord,
  FrictionLevel,
  HealthResponse,
  LedgerEntry,
  PresetSummary,
  ScreenFrame,
  Severity,
  Transition,
  UploadAccepted,
  Violation,
} from '../types/forensics';

const DEFAULT_PROD_API_BASE_URL = 'https://consent-forensics.onrender.com';

function normalizeApiBaseUrl(raw?: string): string {
  const trimmed = (raw ?? '').trim().replace(/\/+$/, '');
  if (!trimmed) return DEFAULT_PROD_API_BASE_URL;
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  const proto = /^(localhost|127\.0\.0\.1)(:\d+)?$/i.test(trimmed) ? 'http' : 'https';
  return `${proto}://${trimmed}`;
}

export const API_BASE_URL = normalizeApiBaseUrl(import.meta.env.VITE_API_BASE_URL);
export const API_PREFIX = `${API_BASE_URL}/api/v1`;

const parsedTimeout = Number(import.meta.env.VITE_API_TIMEOUT_MS);
export const UPLOAD_TIMEOUT_MS =
  Number.isFinite(parsedTimeout) && parsedTimeout >= 90_000 ? parsedTimeout : 90_000;
const DEFAULT_TIMEOUT_MS = UPLOAD_TIMEOUT_MS;
const UPLOAD_MAX_RETRIES = 1;
const UPLOAD_RETRY_WAIT_MS = 2_000;
const MAX_UPLOAD_IMAGE_WIDTH = 1280;
const UPLOAD_JPEG_QUALITY = 0.82;

export const UPLOAD_LIMITS = {
  minImages: 2,
  maxImages: 6,
  maxImageBytes: 10 * 1024 * 1024,
  maxVideoBytes: 30 * 1024 * 1024,
  imageTypes: ['image/png', 'image/jpeg', 'image/webp'],
  videoTypes: ['video/mp4'],
} as const;

export type ApiErrorKind = 'network' | 'timeout' | 'http' | 'invalid' | 'aborted';

export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number | null;
  readonly hasServerDetail: boolean;

  constructor(message: string, kind: ApiErrorKind, status: number | null = null, hasServerDetail = false) {
    super(message);
    this.name = 'ApiError';
    this.kind = kind;
    this.status = status;
    this.hasServerDetail = hasServerDetail;
  }

  get isUnavailable(): boolean {
    return this.kind === 'network' || this.kind === 'timeout';
  }
}

export function resolveApiUrl(pathOrUrl: string): string {
  if (/^(https?:|data:|blob:)/i.test(pathOrUrl)) return pathOrUrl;
  if (pathOrUrl.startsWith('/')) return `${API_BASE_URL}${pathOrUrl}`;
  return `${API_PREFIX}/${pathOrUrl}`;
}

function httpMessage(status: number): string {
  if (status === 404) return 'The requested record was not found on the Consent-Forensics API (HTTP 404)';
  if (status === 413) return 'The upload is larger than the server accepts (HTTP 413)';
  if (status === 429) return 'Too many requests — please wait a moment and retry (HTTP 429)';
  if (status >= 500) return `The Consent-Forensics API is currently unavailable (HTTP ${status})`;
  return `The Consent-Forensics API rejected the request (HTTP ${status})`;
}

function extractApiErrorDetail(body: unknown): string | null {
  if (!body || typeof body !== 'object') return null;
  const obj = body as Record<string, unknown>;
  if (obj.error && typeof obj.error === 'object') {
    const err = obj.error as Record<string, unknown>;
    if (typeof err.message === 'string' && err.message) return err.message;
  }
  if (typeof obj.detail === 'string' && obj.detail) return obj.detail;
  if (typeof obj.message === 'string' && obj.message) return obj.message;
  return null;
}

interface RequestOptions extends Omit<RequestInit, 'signal'> {
  signal?: AbortSignal;
  timeoutMs?: number;
  absolutePath?: boolean;
}

async function request(path: string, options: RequestOptions = {}): Promise<Response> {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, signal, absolutePath = false, ...init } = options;
  const controller = new AbortController();
  let timedOut = false;
  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  const relay = () => controller.abort();
  signal?.addEventListener('abort', relay, { once: true });

  const targetUrl = absolutePath ? `${API_BASE_URL}${path}` : `${API_PREFIX}${path}`;
  try {
    const response = await fetch(targetUrl, { ...init, signal: controller.signal });
    if (!response.ok) {
      let detail: string | null = null;
      try {
        detail = extractApiErrorDetail(await response.clone().json());
      } catch {
        /* non-JSON error body */
      }
      throw new ApiError(detail ?? httpMessage(response.status), 'http', response.status, detail !== null);
    }
    return response;
  } catch (error) {
    if (error instanceof ApiError) throw error;
    if (signal?.aborted) throw new ApiError('Request cancelled', 'aborted');
    if (timedOut) throw new ApiError(`The API did not respond within ${Math.round(timeoutMs / 1000)}s`, 'timeout');
    throw new ApiError('Could not reach the Consent-Forensics API', 'network');
  } finally {
    window.clearTimeout(timer);
    signal?.removeEventListener('abort', relay);
  }
}

async function requestJson<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await request(path, { ...options, headers: { Accept: 'application/json', ...options.headers } });
  try {
    return (await response.json()) as T;
  } catch {
    throw new ApiError('The API returned a malformed JSON response', 'invalid', response.status);
  }
}

/* ------------------------------ Wire Types & Mapper ------------------------------ */

interface ApiBBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

interface ApiUIElement {
  id: string;
  element_type: string;
  label: string;
  is_pre_ticked: boolean;
  visual_weight: number;
  contrast_ratio: number;
  bbox: ApiBBox;
}

interface ApiLineItem {
  label: string;
  amount_inr: number;
  is_hidden_or_added: boolean;
}

interface ApiScreen {
  screen_index: number;
  screen_label: string;
  sha256_hash: string;
  width_px: number;
  height_px: number;
  elements: ApiUIElement[];
  line_items: ApiLineItem[];
  step_total_inr: number | null;
}

interface ApiEdge {
  source_index: number;
  target_index: number;
  action_label: string;
  is_accept_path: boolean;
  click_cost: number;
  price_delta_inr: number;
}

interface ApiViolation {
  clause_id: number;
  category: string;
  ccpa_citation: string;
  dpdp_citation: string | null;
  severity: Severity;
  confidence: number;
  frame_index: number;
  plain_english: string;
  hindi_summary: string;
  bbox: ApiBBox | null;
}

interface ApiFrameAsset {
  screen_index: number;
  filename: string;
  source_sha256: string;
  sha256_hash: string;
  width_px: number;
  height_px: number;
  image_url: string;
  annotated_image_url: string;
}

export interface ApiAuditResponse {
  audit_id: string;
  session_title: string;
  input_type: 'images' | 'video' | 'preset';
  created_at: string;
  choice_asymmetry_index: number;
  accept_clicks: number;
  decline_clicks: number;
  initial_price_inr: number | null;
  final_price_inr: number | null;
  price_drift_inr: number;
  screens: ApiScreen[];
  edges: ApiEdge[];
  violations: ApiViolation[];
  dossier_pdf_url: string;
  click_depth_disparity: number;
  cai_breakdown: {
    click_component: number;
    visual_component: number;
    price_component: number;
    weights: Record<string, number>;
    visual_prominence_ratio: number | null;
    formula: string;
  };
  frames: ApiFrameAsset[];
  consumer_summary_en: string;
  consumer_summary_hi: string;
  engines: {
    extraction: string;
    classifier: string;
    graph: string;
  };
  is_reference_case: boolean;
  audit_record_sha256?: string;
}

function isApiAuditResponse(value: unknown): value is ApiAuditResponse {
  if (!value || typeof value !== 'object') return false;
  const r = value as Partial<ApiAuditResponse>;
  return (
    typeof r.audit_id === 'string' &&
    Array.isArray(r.screens) &&
    Array.isArray(r.edges) &&
    Array.isArray(r.violations) &&
    Array.isArray(r.frames)
  );
}

function frictionLevel(score: number): FrictionLevel {
  if (score >= 8.5) return 'Severe';
  if (score >= 6.5) return 'High';
  if (score >= 3.5) return 'Moderate';
  return 'Low';
}

function toClauseId(num: number): ClauseId {
  return `CCPA-${Math.min(8, Math.max(1, num))}` as ClauseId;
}

function matchElement(screen: ApiScreen, normBox: ApiBBox | null): ApiUIElement | undefined {
  if (!normBox || screen.elements.length === 0) return screen.elements[0];
  let best: ApiUIElement | undefined;
  let bestDist = Infinity;
  for (const el of screen.elements) {
    const dx = el.bbox.x - normBox.x;
    const dy = el.bbox.y - normBox.y;
    const d = dx * dx + dy * dy;
    if (d < bestDist) {
      bestDist = d;
      best = el;
    }
  }
  return best;
}

export function mapAuditResponseToReport(raw: ApiAuditResponse): AuditReport {
  const sortedScreens = [...raw.screens].sort((a, b) => a.screen_index - b.screen_index);
  const assetsByIndex = new Map(raw.frames.map((f) => [f.screen_index, f]));
  const frameIdFor = (idx: number) => `f-${idx}`;

  const boxesByFrame = new Map<number, BoundingBox[]>();
  const violationEvidence = new Map<number, { frame_id: string; box_id: string }[]>();

  raw.violations.forEach((v, idx) => {
    const screen = sortedScreens.find((s) => s.screen_index === v.frame_index);
    if (!screen) return;
    const w = screen.width_px;
    const h = screen.height_px;
    const boxId = `b-${v.frame_index}-${idx}`;
    const norm = v.bbox ?? { x: 40, y: 40, width: 920, height: 120 };
    const matched = matchElement(screen, v.bbox);
    const clauseId = toClauseId(v.clause_id);
    const box: BoundingBox = {
      box_id: boxId,
      x: (norm.x / 1000) * w,
      y: (norm.y / 1000) * h,
      width: Math.max(4, (norm.width / 1000) * w),
      height: Math.max(4, (norm.height / 1000) * h),
      label: matched?.label ? matched.label.slice(0, 64) : `${v.category}`,
      clause_id: clauseId,
      severity: v.severity,
      confidence: v.confidence,
      attributes: {
        element_type: matched?.element_type ?? 'other',
        text: matched?.label ?? v.category,
        is_pre_ticked: matched?.is_pre_ticked ?? false,
        visual_weight: matched?.visual_weight ?? 0.25,
        contrast_ratio: matched?.contrast_ratio ?? 4.5,
      },
    };
    const arr = boxesByFrame.get(v.frame_index) ?? [];
    arr.push(box);
    boxesByFrame.set(v.frame_index, arr);
    violationEvidence.set(idx, [{ frame_id: frameIdFor(v.frame_index), box_id: boxId }]);
  });

  const frames: ScreenFrame[] = sortedScreens.map((s) => {
    const asset = assetsByIndex.get(s.screen_index);
    const boxes = boxesByFrame.get(s.screen_index) ?? [];
    const addedFees = s.line_items.filter((li) => li.is_hidden_or_added && li.amount_inr > 0);
    const note =
      boxes.length > 0
        ? `${boxes.length} flagged element${boxes.length > 1 ? 's' : ''}`
        : addedFees.length > 0
          ? `${addedFees.length} added fee row(s)`
          : `${s.elements.length} UI elements extracted`;
    return {
      frame_id: frameIdFor(s.screen_index),
      index: s.screen_index + 1,
      title: s.screen_label,
      step_label: s.screen_label,
      price_inr: s.step_total_inr,
      note,
      image_url: asset?.image_url ? resolveApiUrl(asset.image_url) : null,
      annotated_image_url: asset?.annotated_image_url ? resolveApiUrl(asset.annotated_image_url) : null,
      width: s.width_px,
      height: s.height_px,
      sha256: s.sha256_hash,
      source_sha256: asset?.source_sha256,
      captured_at: raw.created_at,
      source_filename: asset?.filename ?? `frame-${s.screen_index + 1}.png`,
      size_bytes: 0,
      boxes,
    };
  });

  const clausesByFrame = new Map<number, ClauseId[]>();
  raw.violations.forEach((v) => {
    const list = clausesByFrame.get(v.frame_index) ?? [];
    const cid = toClauseId(v.clause_id);
    if (!list.includes(cid)) list.push(cid);
    clausesByFrame.set(v.frame_index, list);
  });

  const transitions: Transition[] = raw.edges
    .filter((e) => e.target_index >= 0 && e.source_index !== e.target_index)
    .map((e, idx) => {
      const cids = clausesByFrame.get(e.target_index) ?? clausesByFrame.get(e.source_index) ?? [];
      const isTrap = e.price_delta_inr > 0 || !e.is_accept_path;
      return {
        transition_id: `t-${idx}`,
        from_frame_id: frameIdFor(e.source_index),
        to_frame_id: frameIdFor(e.target_index),
        action_label: e.action_label,
        clicks: e.click_cost,
        kind: e.price_delta_inr > 0 ? 'trap' : !e.is_accept_path ? 'friction' : 'primary',
        price_delta_inr: e.price_delta_inr,
        clause_ids: isTrap ? cids : [],
        callout: e.price_delta_inr > 0 && cids.length > 0 ? getClause(cids[0]).name : undefined,
      };
    });

  const acceptPath = raw.edges.filter((e) => e.is_accept_path).map((e) => e.action_label);
  const declinePath = raw.edges.filter((e) => !e.is_accept_path).map((e) => e.action_label);

  const baseInr = raw.initial_price_inr ?? 0;
  const finalInr = raw.final_price_inr ?? baseInr;
  const deltaInr = raw.price_drift_inr ?? 0;
  const deltaPct = baseInr > 0 ? (deltaInr / baseInr) * 100 : 0;

  const ledger: LedgerEntry[] = [];
  const seenLabels = new Set<string>();
  sortedScreens.forEach((s) => {
    s.line_items.forEach((li, liIdx) => {
      const key = `${li.label.toLowerCase()}::${li.amount_inr}`;
      if (seenLabels.has(key) && !li.is_hidden_or_added) return;
      seenLabels.add(key);
      const matchingViolation = raw.violations.find((v) => v.frame_index === s.screen_index);
      const cid = li.is_hidden_or_added && matchingViolation ? toClauseId(matchingViolation.clause_id) : null;
      ledger.push({
        entry_id: `l-${s.screen_index}-${liIdx}`,
        item: li.label,
        amount_inr: li.amount_inr,
        kind: li.is_hidden_or_added ? 'addition' : 'base',
        description: li.is_hidden_or_added
          ? cid
            ? `${getClause(cid).shortCitation} (${s.screen_label})`
            : `Added at ${s.screen_label}`
          : `Disclosed at ${s.screen_label}`,
        clause_id: cid,
        frame_id: frameIdFor(s.screen_index),
        consented: !li.is_hidden_or_added,
      });
    });
  });
  if (raw.final_price_inr !== null) {
    ledger.push({
      entry_id: 'l-total',
      item: 'Final Payable Total',
      amount_inr: raw.final_price_inr,
      kind: 'total',
      description: deltaInr > 0 ? `+₹${deltaInr.toFixed(2)} Price Drift` : 'Matches initial displayed total',
      clause_id: null,
      frame_id: frameIdFor(sortedScreens[sortedScreens.length - 1].screen_index),
      consented: deltaInr <= 0,
    });
  }

  const violations: Violation[] = [];
  let addedDpdp = false;
  raw.violations.forEach((v, idx) => {
    const cid = toClauseId(v.clause_id);
    const clause = getClause(cid);
    const refs = violationEvidence.get(idx) ?? [];
    const screen = sortedScreens.find((s) => s.screen_index === v.frame_index);
    const impact = screen
      ? screen.line_items.filter((li) => li.is_hidden_or_added && li.amount_inr > 0).reduce((acc, li) => acc + li.amount_inr, 0)
      : 0;
    violations.push({
      violation_id: `v-${idx}`,
      clause_id: cid,
      title: `${clause.name} (Frame ${v.frame_index + 1})`,
      severity: v.severity,
      confidence: v.confidence,
      summary: v.plain_english,
      mechanism: `Detected by ${raw.engines.classifier} over ${raw.engines.extraction} extraction on "${screen?.screen_label ?? `Screen ${v.frame_index + 1}`}".`,
      rupee_impact_inr: impact,
      evidence: refs,
    });
    if (v.dpdp_citation && !addedDpdp) {
      addedDpdp = true;
      violations.push({
        violation_id: `v-dpdp-${idx}`,
        clause_id: 'DPDP-6-4',
        title: 'Consent Withdrawal Asymmetry (DPDP Sec 6(4))',
        severity: 'high',
        confidence: v.confidence,
        summary: `${v.dpdp_citation}: withdrawing or withholding consent is materially harder than granting it (${raw.accept_clicks} accept click(s) vs ${raw.decline_clicks} decline/withdrawal step(s)).`,
        mechanism: v.plain_english,
        rupee_impact_inr: 0,
        evidence: refs,
      });
    }
  });

  const custody: CustodyRecord[] = raw.frames.map((f) => ({
    frame_id: frameIdFor(f.screen_index),
    filename: f.filename,
    sha256: f.sha256_hash,
    source_sha256: f.source_sha256,
    size_bytes: 0,
    captured_at: raw.created_at,
    ingested_at: raw.created_at,
  }));

  return {
    audit_id: raw.audit_id,
    session_code: raw.audit_id.toUpperCase(),
    title: raw.session_title,
    platform_label: `${raw.engines.extraction} · ${raw.engines.classifier}`,
    category: raw.input_type,
    status: 'complete',
    created_at: raw.created_at,
    completed_at: raw.created_at,
    frames,
    transitions,
    choice_asymmetry: {
      score: raw.choice_asymmetry_index,
      accept_clicks: raw.accept_clicks,
      decline_clicks: raw.decline_clicks,
      accept_path: acceptPath.length ? acceptPath : ['Proceed'],
      decline_path: declinePath.length ? declinePath : ['No explicit decline path detected'],
      friction_level: frictionLevel(raw.choice_asymmetry_index),
      verdict:
        raw.click_depth_disparity > 0
          ? `Decline/opt-out takes ${raw.click_depth_disparity} more step(s) than accepting`
          : 'Symmetrical click depth',
    },
    price_drift: {
      base_inr: baseInr,
      final_inr: finalInr,
      delta_inr: deltaInr,
      delta_pct: deltaPct,
    },
    ledger,
    violations,
    hindi_summary: {
      title: 'हिंदी उपभोक्ता सारांश',
      lead: raw.consumer_summary_hi,
      points: raw.violations.map((v) => ({
        text: v.hindi_summary,
        clause_id: toClauseId(v.clause_id),
      })),
      remedy: `राष्ट्रीय उपभोक्ता हेल्पलाइन ${NCH_CHANNELS.tollFree} पर कॉल करें या ${NCH_CHANNELS.portal} पर शिकायत दर्ज करें और यह डोज़ियर (PDF) संलग्न करें।`,
    },
    chain_of_custody: custody,
    dossier_digest_sha256: raw.audit_record_sha256 || raw.frames.map((f) => f.sha256_hash).join('').slice(0, 64),
    analyzed_pattern_count: 8,
    is_reference_case: raw.is_reference_case,
    engines: raw.engines,
  };
}

function isBenchmarkReport(value: unknown): value is BenchmarkReport {
  if (!value || typeof value !== 'object') return false;
  const b = value as Partial<BenchmarkReport>;
  return !!b.heldout && typeof b.heldout.n === 'number' && !!b.systems && typeof b.systems === 'object';
}

/* ------------------------------ Endpoints ------------------------------ */

export async function getHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return requestJson<HealthResponse>('/health', { signal, timeoutMs: 60_000 });
}

/**
 * Silent background wake-up ping fired on mount so free-tier Render instances
 * spin up before the user finishes selecting screenshots.
 */
export async function warmBackend(): Promise<void> {
  try {
    await fetch(`${API_BASE_URL}/api/health`, { method: 'GET', cache: 'no-store', keepalive: true });
  } catch {
    /* silent background wake-up */
  }
}

export async function getPresets(signal?: AbortSignal): Promise<PresetSummary[]> {
  const data = await requestJson<PresetSummary[]>('/cases/presets', { signal, timeoutMs: 15_000 });
  return data.map((p) => ({
    ...p,
    thumbnail_url: resolveApiUrl(p.thumbnail_url),
    audit_url: resolveApiUrl(p.audit_url),
    dossier_pdf_url: resolveApiUrl(p.dossier_pdf_url),
  }));
}

export async function listAudits(limit = 20, offset = 0, signal?: AbortSignal): Promise<AuditListResponse> {
  const data = await requestJson<AuditListResponse>(`/audits?limit=${limit}&offset=${offset}`, {
    signal,
    timeoutMs: 15_000,
  });
  return {
    ...data,
    items: data.items.map((item) => ({
      ...item,
      thumbnail_url: resolveApiUrl(item.thumbnail_url),
      audit_url: resolveApiUrl(item.audit_url),
      dossier_pdf_url: resolveApiUrl(item.dossier_pdf_url),
    })),
  };
}

export async function downloadSampleBundleZip(signal?: AbortSignal): Promise<Blob> {
  const response = await request('/cases/sample-bundle.zip', {
    signal,
    timeoutMs: 30_000,
    headers: { Accept: 'application/zip' },
  });
  const blob = await response.blob();
  if (blob.size < 64) throw new ApiError('Server returned an empty sample archive', 'invalid', response.status);
  return blob;
}

export async function getAuditReport(auditId: string, signal?: AbortSignal): Promise<AuditReport> {
  const local = getLocalAudit(auditId);
  if (auditId.startsWith('aud-local-') && local) return local;
  try {
    const data = await requestJson<unknown>(`/audits/${encodeURIComponent(auditId)}`, { signal });
    if (!isApiAuditResponse(data)) throw new ApiError('Audit response is missing required evidence fields', 'invalid');
    return mapAuditResponseToReport(data);
  } catch (error) {
    if (local) return local;
    throw error;
  }
}

export async function loadAudit(auditId: string, signal?: AbortSignal): Promise<AuditEnvelope> {
  const report = await getAuditReport(auditId, signal);
  return { report, source: 'api', fetched_at: new Date().toISOString() };
}

export async function getAuditStatus(_auditId: string, _signal?: AbortSignal): Promise<AuditStatusResponse> {
  return { audit_id: _auditId, status: 'complete' };
}

export async function waitForAudit(auditId: string, options: { signal?: AbortSignal } = {}): Promise<AuditReport> {
  return getAuditReport(auditId, options.signal);
}

export interface UploadHandle {
  promise: Promise<UploadAccepted>;
  abort: () => void;
}

function isColdStartRetryableError(error: unknown): boolean {
  if (!(error instanceof ApiError)) return false;
  if (error.kind === 'network' || error.kind === 'timeout') return true;
  return error.status === 500 || error.status === 502 || error.status === 503 || error.status === 504;
}

function sleepAbortable(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new ApiError('Upload cancelled', 'aborted'));
      return;
    }
    const timer = window.setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new ApiError('Upload cancelled', 'aborted'));
    };
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

async function compressImageForUpload(file: File): Promise<File> {
  if (file.type === 'video/mp4' || /\.mp4$/i.test(file.name)) return file;
  if (typeof document === 'undefined') return file;

  const objectUrl = URL.createObjectURL(file);
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const image = new Image();
      image.onload = () => resolve(image);
      image.onerror = () => reject(new Error(`Could not decode ${file.name}`));
      image.src = objectUrl;
    });

    const srcWidth = img.naturalWidth || img.width;
    const srcHeight = img.naturalHeight || img.height;
    if (!srcWidth || !srcHeight) return file;

    const scale = srcWidth > MAX_UPLOAD_IMAGE_WIDTH ? MAX_UPLOAD_IMAGE_WIDTH / srcWidth : 1;
    const targetWidth = Math.max(1, Math.round(srcWidth * scale));
    const targetHeight = Math.max(1, Math.round(srcHeight * scale));

    const canvas = document.createElement('canvas');
    canvas.width = targetWidth;
    canvas.height = targetHeight;
    const ctx = canvas.getContext('2d');
    if (!ctx) return file;
    ctx.fillStyle = '#FFFFFF';
    ctx.fillRect(0, 0, targetWidth, targetHeight);
    ctx.drawImage(img, 0, 0, targetWidth, targetHeight);

    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, 'image/jpeg', UPLOAD_JPEG_QUALITY));
    if (!blob) return file;
    if (scale === 1 && blob.size >= file.size) return file;

    const stem = file.name.replace(/\.[^.]+$/, '') || 'screenshot';
    return new File([blob], `${stem}.jpg`, { type: 'image/jpeg', lastModified: file.lastModified });
  } catch {
    return file;
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

function sendUploadAttempt(
  files: File[],
  sessionTitle: string | undefined,
  onProgress: (fraction: number) => void,
  signal: AbortSignal,
): Promise<UploadAccepted> {
  const form = new FormData();
  files.forEach((file, i) => {
    const filename =
      files.length === 1 && (file.type === 'video/mp4' || /\.mp4$/i.test(file.name))
        ? file.name
        : `${String(i + 1).padStart(2, '0')}-${file.name}`;
    form.append('files', file, filename);
  });
  if (sessionTitle?.trim()) {
    form.append('session_title', sessionTitle.trim());
  }

  return new Promise<UploadAccepted>((resolve, reject) => {
    if (signal.aborted) {
      reject(new ApiError('Upload cancelled', 'aborted'));
      return;
    }
    const xhr = new XMLHttpRequest();
    const onAbort = () => xhr.abort();
    signal.addEventListener('abort', onAbort, { once: true });

    const cleanup = () => signal.removeEventListener('abort', onAbort);

    xhr.open('POST', `${API_BASE_URL}/api/analyze`);
    xhr.responseType = 'json';
    xhr.setRequestHeader('Accept', 'application/json');
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        onProgress(Math.min(0.95, event.loaded / event.total));
      }
    };
    xhr.onload = () => {
      cleanup();
      let body: unknown = xhr.response;
      if (body == null && xhr.responseText) {
        try {
          body = JSON.parse(xhr.responseText);
        } catch {
          body = null;
        }
      }
      if (xhr.status >= 200 && xhr.status < 300 && isApiAuditResponse(body)) {
        onProgress(1);
        resolve({
          audit_id: body.audit_id,
          status: 'complete',
          report: mapAuditResponseToReport(body),
        });
        return;
      }
      const detail = extractApiErrorDetail(body);
      reject(new ApiError(detail ?? httpMessage(xhr.status), xhr.status === 0 ? 'network' : 'http', xhr.status || null, detail !== null));
    };
    xhr.onerror = () => {
      cleanup();
      reject(new ApiError('Could not reach the Consent-Forensics API to upload', 'network'));
    };
    xhr.ontimeout = () => {
      cleanup();
      reject(new ApiError('Upload and vision analysis timed out', 'timeout'));
    };
    xhr.onabort = () => {
      cleanup();
      reject(new ApiError('Upload cancelled', 'aborted'));
    };
    xhr.timeout = UPLOAD_TIMEOUT_MS;
    xhr.send(form);
  });
}

/**
 * Multipart upload to POST /api/analyze with client-side resize/JPEG compression
 * (<= 1280px, 0.85 quality), byte-level progress, and cold-start auto-retry.
 */
export function uploadAudit(
  files: File[],
  onProgress: (fraction: number) => void,
  sessionTitle?: string,
  onStatus?: (status: string) => void,
): UploadHandle {
  const controller = new AbortController();

  const promise = (async (): Promise<UploadAccepted> => {
    const preparedFiles = await Promise.all(files.map(compressImageForUpload));
    if (controller.signal.aborted) {
      throw new ApiError('Upload cancelled', 'aborted');
    }
    for (let attempt = 0; attempt <= UPLOAD_MAX_RETRIES; attempt++) {
      try {
        return await sendUploadAttempt(preparedFiles, sessionTitle, onProgress, controller.signal);
      } catch (error) {
        if (controller.signal.aborted || !isColdStartRetryableError(error) || attempt === UPLOAD_MAX_RETRIES) {
          throw error;
        }
        onStatus?.('Waking analysis server & uploading frames...');
        onProgress(0);
        await sleepAbortable(UPLOAD_RETRY_WAIT_MS, controller.signal);
        try {
          await fetch(`${API_BASE_URL}/api/health`, {
            method: 'GET',
            cache: 'no-store',
            signal: controller.signal,
          });
        } catch {
          if (controller.signal.aborted) {
            throw new ApiError('Upload cancelled', 'aborted');
          }
          /* Proceed with upload retry even if the wake-up health check timed out or errored */
        }
      }
    }
    throw new ApiError('Could not reach the Consent-Forensics API to upload', 'network');
  })();

  return { promise, abort: () => controller.abort() };
}

/** Downloads the sealed NCH dossier as a binary PDF Blob. */
export async function downloadDossierPdf(auditId: string, signal?: AbortSignal): Promise<Blob> {
  const response = await request(`/audits/${encodeURIComponent(auditId)}/dossier.pdf?download=true`, {
    signal,
    timeoutMs: 60_000,
    headers: { Accept: 'application/pdf' },
  });
  const blob = await response.blob();
  const type = response.headers.get('content-type') ?? blob.type;
  if (!type.includes('pdf')) throw new ApiError('Server did not return a PDF document', 'invalid', response.status);
  if (blob.size < 64) throw new ApiError('Server returned an empty PDF', 'invalid', response.status);
  return blob;
}

export async function loadBenchmark(signal?: AbortSignal, refresh = false): Promise<BenchmarkEnvelope> {
  const path = refresh ? '/metrics/adaption-benchmark?refresh=true' : '/metrics/adaption-benchmark';
  const data = await requestJson<unknown>(path, { signal, timeoutMs: 180_000 });
  if (!isBenchmarkReport(data)) throw new ApiError('Benchmark response is malformed', 'invalid');
  return { report: data, source: 'api' };
}

export function describeError(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return 'Something went wrong';
}
