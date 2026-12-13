/**
 * Wire + domain types for the Consent-Forensics API (FastAPI, snake_case JSON).
 * Coordinates for bounding boxes are in source-frame pixels (origin top-left).
 */
import type { ClauseId } from '../constants/ccpaClauses';

export type Severity = 'critical' | 'high' | 'medium' | 'low';
export type AuditStatus = 'queued' | 'processing' | 'complete' | 'failed';
export type DataSource = 'api';

export type ElementType =
  | 'primary_accept_cta'
  | 'secondary_decline_control'
  | 'checkbox'
  | 'toggle'
  | 'radio'
  | 'mandatory_consent'
  | 'consent_request'
  | 'price_text'
  | 'fee_line'
  | 'urgency_timer'
  | 'text_link'
  | 'instruction_step'
  | 'banner'
  | 'close_button'
  | 'input_field'
  | 'heading'
  | 'text'
  | 'other';

export interface ElementAttributes {
  element_type: ElementType | string;
  /** OCR'd / VLM-extracted text of the element. */
  text: string;
  is_pre_ticked: boolean;
  /** Relative visual salience on the frame, 0 (invisible) – 1 (dominant). */
  visual_weight: number;
  /** WCAG 2.x contrast ratio of the element's text against its background. */
  contrast_ratio: number;
  tap_target_px?: number;
  font_size_px?: number;
}

export interface BoundingBox {
  box_id: string;
  x: number;
  y: number;
  width: number;
  height: number;
  label: string;
  clause_id: ClauseId;
  severity: Severity;
  confidence: number;
  attributes: ElementAttributes;
}

export interface ScreenFrame {
  frame_id: string;
  /** 1-based position in the captured sequence. */
  index: number;
  title: string;
  step_label: string;
  price_inr: number | null;
  note: string;
  image_url: string | null;
  annotated_image_url?: string | null;
  fallback_image_url?: string;
  width: number;
  height: number;
  sha256: string;
  source_sha256?: string;
  captured_at: string;
  source_filename: string;
  size_bytes: number;
  boxes: BoundingBox[];
}

export type TransitionKind = 'primary' | 'trap' | 'friction';

export interface Transition {
  transition_id: string;
  from_frame_id: string;
  to_frame_id: string;
  action_label: string;
  clicks: number;
  kind: TransitionKind;
  price_delta_inr: number;
  clause_ids: ClauseId[];
  callout?: string;
}

export type FrictionLevel = 'Low' | 'Moderate' | 'High' | 'Severe';

export interface ChoiceAsymmetry {
  score: number;
  accept_clicks: number;
  decline_clicks: number;
  accept_path: string[];
  decline_path: string[];
  friction_level: FrictionLevel;
  verdict: string;
}

export interface PriceDrift {
  base_inr: number;
  final_inr: number;
  delta_inr: number;
  delta_pct: number;
}

export type LedgerKind = 'base' | 'addition' | 'total';

export interface LedgerEntry {
  entry_id: string;
  item: string;
  amount_inr: number;
  kind: LedgerKind;
  description: string;
  clause_id: ClauseId | null;
  frame_id: string | null;
  consented: boolean;
}

export interface Violation {
  violation_id: string;
  clause_id: ClauseId;
  title: string;
  severity: Severity;
  confidence: number;
  summary: string;
  mechanism: string;
  rupee_impact_inr: number;
  evidence: EvidenceRef[];
}

export interface EvidenceRef {
  frame_id: string;
  box_id: string;
}

export interface HindiSummaryPoint {
  text: string;
  clause_id: ClauseId | null;
}

export interface HindiSummary {
  title: string;
  lead: string;
  points: HindiSummaryPoint[];
  remedy: string;
}

export interface CustodyRecord {
  frame_id: string;
  filename: string;
  sha256: string;
  source_sha256?: string;
  size_bytes: number;
  captured_at: string;
  ingested_at: string;
}

export interface AuditReport {
  audit_id: string;
  session_code: string;
  title: string;
  platform_label: string;
  category: string;
  status: AuditStatus;
  created_at: string;
  completed_at: string | null;
  frames: ScreenFrame[];
  transitions: Transition[];
  choice_asymmetry: ChoiceAsymmetry;
  price_drift: PriceDrift;
  ledger: LedgerEntry[];
  violations: Violation[];
  hindi_summary: HindiSummary;
  chain_of_custody: CustodyRecord[];
  dossier_digest_sha256: string;
  analyzed_pattern_count: number;
  is_reference_case?: boolean;
  engines?: {
    extraction: string;
    classifier: string;
    graph: string;
  };
}

export interface AuditEnvelope {
  report: AuditReport;
  source: DataSource;
  fetched_at: string;
}

export interface AuditSummary {
  audit_id: string;
  session_title: string;
  input_type: 'images' | 'video' | 'preset';
  is_reference_case: boolean;
  created_at: string;
  choice_asymmetry_index: number;
  accept_clicks: number;
  decline_clicks: number;
  price_drift_inr: number;
  initial_price_inr: number | null;
  final_price_inr: number | null;
  violation_count: number;
  detected_clauses: number[];
  frame_count: number;
  thumbnail_url: string;
  audit_url: string;
  dossier_pdf_url: string;
}

export interface AuditListResponse {
  items: AuditSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface PresetSummary {
  id: string;
  title: string;
  sector: string;
  description: string;
  headline_clauses: number[];
  detected_clauses: number[];
  dpdp_sections: string[];
  choice_asymmetry_index: number;
  price_drift_inr: number;
  initial_price_inr: number | null;
  final_price_inr: number | null;
  accept_clicks: number;
  decline_clicks: number;
  frame_count: number;
  thumbnail_url: string;
  audit_url: string;
  dossier_pdf_url: string;
}

export interface UploadAccepted {
  audit_id: string;
  status: AuditStatus;
  report?: AuditReport;
}

export interface AuditStatusResponse {
  audit_id: string;
  status: AuditStatus;
  progress?: number;
  stage?: string;
  error?: string;
}

export interface HealthResponse {
  status: 'ok' | 'degraded';
  version?: string;
  environment?: string;
  storage_backend?: string;
  storage_reachable?: boolean;
  vlm_configured?: boolean;
  vlm_model?: string | null;
  adaption_configured?: boolean;
  adaption_model?: string | null;
  presets_ready?: boolean;
}

/* ------------------------------ Benchmarks ------------------------------ */

export interface BenchmarkMetricValue {
  k: number;
  n: number;
  value: number | null;
}

export interface BenchmarkConfusionMatrix {
  labels: string[];
  rows: string;
  columns: string;
  matrix: number[][];
  invalid_or_error_by_gold: number[];
  n: number;
}

export interface BenchmarkSystemReport {
  display_name: string;
  model_id: string;
  metrics: Record<string, BenchmarkMetricValue>;
  confusion_matrix: BenchmarkConfusionMatrix;
  latency_ms: {
    n: number;
    median: number | null;
    max: number | null;
  };
}

export interface BenchmarkQualitativeItem {
  flow_id: string;
  platform: string;
  sector: string;
  scenario: string;
  gold: {
    category: string;
    ccpa_citation: string | null;
    dpdp_citation: string | null;
  };
  base?: {
    predicted_category: string;
    ccpa_citation: string | null;
    dpdp_citation: string | null;
    fully_correct: boolean;
    error: string | null;
    validation_errors: string[];
    explanation_excerpt: string;
  };
  fine_tuned?: {
    predicted_category: string;
    ccpa_citation: string | null;
    dpdp_citation: string | null;
    fully_correct: boolean;
    error: string | null;
    validation_errors: string[];
    explanation_excerpt: string;
  };
}

export interface BenchmarkReport {
  run_id: string;
  created_at: string;
  engine: string;
  model: string;
  n_cases: number;
  heldout: {
    file: string;
    sha256: string;
    n: number;
    n_violation: number;
    n_clean: number;
    n_dpdp_positive: number;
  };
  systems: Record<string, BenchmarkSystemReport>;
  qualitative: Record<string, BenchmarkQualitativeItem[]>;
  notes: string[];
}

export interface BenchmarkEnvelope {
  report: BenchmarkReport;
  source: DataSource;
}

/* ------------------------------ Client-side ------------------------------ */

export interface RecentAudit {
  audit_id: string;
  session_code: string;
  title: string;
  visited_at: string;
}

export interface LocalFileHash {
  filename: string;
  sha256: string;
  size_bytes: number;
}
