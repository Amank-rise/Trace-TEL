import axios, {
  type AxiosError,
  type InternalAxiosRequestConfig,
} from 'axios';

const api = axios.create({
  baseURL: '/api/v1',
  withCredentials: true,
  timeout: 60_000,
});

type RetriableRequest = InternalAxiosRequestConfig & { _authRetry?: boolean };
let refreshRequest: Promise<void> | null = null;

api.interceptors.response.use(
  (response) => response,
  async (error: AxiosError<{ detail?: string }>) => {
    const request = error.config as RetriableRequest | undefined;
    const url = request?.url ?? '';
    if (
      error.response?.status !== 401 ||
      !request ||
      request._authRetry ||
      url.includes('/auth/login') ||
      url.includes('/auth/refresh') ||
      url.includes('/auth/logout')
    ) {
      return Promise.reject(error);
    }

    request._authRetry = true;
    refreshRequest ??= axios
      .post('/api/v1/auth/refresh', {}, { withCredentials: true })
      .then(() => undefined)
      .finally(() => {
        refreshRequest = null;
      });
    try {
      await refreshRequest;
      return await api(request);
    } catch (refreshError) {
      return Promise.reject(refreshError);
    }
  },
);

export function errorMessage(error: unknown): string {
  if (axios.isAxiosError<{ detail?: string }>(error)) {
    return error.response?.data?.detail ?? error.message;
  }
  return error instanceof Error ? error.message : 'An unexpected error occurred.';
}

export interface UserProfile {
  user_id: string;
  username: string;
  full_name: string | null;
  role: 'ADMIN' | 'SUPERVISOR' | 'INVESTIGATOR' | 'AUDITOR';
  is_active: boolean;
  created_at: string;
}

export interface CaseRecord {
  case_id: string;
  case_number: string;
  title: string;
  status: string;
  created_by: string | null;
  created_at: string;
}

export interface EvidenceFile {
  file_id: string;
  original_filename: string;
  sha256_hash: string;
  dataset_type: string | null;
  file_size_bytes: number | null;
  total_rows: number | null;
  valid_rows: number | null;
  duplicate_rows: number | null;
  error_rows: number | null;
  uploaded_at: string;
  parser_version: string | null;
}

export interface ColumnMapping {
  source_col: string;
  canonical_field: string | null;
  confidence: number;
  match_method: string;
  candidate_fields: string[];
}

export interface ParserTemplate {
  template_id: string;
  template_name: string;
  operator_name: string | null;
  dataset_type: string | null;
  header_row_index: number;
  delimiter: string;
  timezone_default: string;
  created_at: string;
}

export interface MappingPreview {
  file_id: string;
  proposed_mappings: ColumnMapping[];
  sample_before: Record<string, unknown>[];
  sample_after: Record<string, unknown>[];
}

export interface QualityReport {
  file_id: string;
  total_rows: number;
  valid_rows: number;
  duplicate_rows: number;
  error_rows: number;
  flag_counts: Record<string, number>;
  sample_errors: Record<string, unknown>[];
}

export interface RawEvidenceRow {
  source_row_num: number;
  source_line_num: number;
  raw_values: unknown[];
  normalized_values: Record<string, unknown> | null;
}

export interface RawEvidenceRowsPage {
  file_id: string;
  file_name: string;
  dataset_type: string;
  sha256_hash: string;
  headers: string[];
  total_rows: number;
  matched_rows: number;
  page: number;
  limit: number;
  rows: RawEvidenceRow[];
}

export interface CellSiteReference {
  cell_id_norm: string;
  global_cell_id: string | null;
  radio_technology: string | null;
  source_evidence_file_id: string | null;
  latitude: number | null;
  longitude: number | null;
  azimuth_deg: number | null;
  estimated_range_m: number;
  operator: string | null;
  source_provenance: string | null;
  verification_status: string;
}

export interface CellSitePage {
  total: number;
  items: CellSiteReference[];
  attribution: string | null;
}

export interface AnalyticsSummary {
  evidence_files: number;
  datasets: Record<string, Record<string, number>>;
  quality_totals: Record<string, number>;
  limitations: string[];
}

export interface TopEntitiesResult {
  subscribers: string[];
  cells: string[];
}

export interface EntitySuggestion {
  kind: 'SUBSCRIBER' | 'IMEI' | 'IMSI' | 'IP' | 'CELL';
  value: string;
}

export interface EntitySuggestionResult {
  items: EntitySuggestion[];
}

export interface TimelineEvent {
  dataset_type: 'CDR' | 'IPDR' | 'TOWER';
  timestamp_utc: string | null;
  subscriber_id: string;
  counterparty: string | null;
  cell_ids: string[];
  event_type: string;
  details: Record<string, unknown>;
  validation_flags: string[];
  source_ref: { file_id: string | null; source_row_num: number | null };
}

export interface TimelineResult {
  subscriber_id: string;
  total_matching: number;
  events: TimelineEvent[];
  limitations: string[];
}

export interface TopContactsResult {
  subscriber_id: string;
  contacts: Array<{
    contact: string;
    record_count: number;
    total_duration_sec: number;
    first_seen_utc: string | null;
    last_seen_utc: string | null;
    source_ref_count: number;
    source_refs: Array<{ file_id: string | null; source_row_num: number | null }>;
  }>;
  duplicates_excluded: number;
  limitations: string[];
}

export interface TopIPDRDestinationsResult {
  subscriber_id: string;
  destinations: Array<{
    destination_ip: string;
    destination_port: number | null;
    protocol: string | null;
    session_count: number;
    total_bytes: number;
    source_ref_count: number;
    source_refs: Array<{ file_id: string | null; source_row_num: number | null }>;
  }>;
  duplicates_excluded: number;
  invalid_destination_rows: number;
  limitations: string[];
}

export interface TowerObservationsResult {
  total_matching: number;
  observations: Array<{
    subscriber_id: string | null;
    cell_id: string | null;
    timestamp_utc: string | null;
    event_type: string | null;
    sector: string | null;
    validation_flags: string[];
    source_ref: { file_id: string | null; source_row_num: number | null };
    interpretation: string;
  }>;
}

export interface CorrelationFinding {
  finding_id: string;
  rule_code: string;
  rule_description: string | null;
  primary_entity: string | null;
  secondary_entity: string | null;
  time_delta_sec: number | null;
  confidence_note: string | null;
  source_refs_json: Record<string, unknown> | null;
  analyst_status: string;
  analyst_note: string | null;
  reviewed_by: string | null;
  reviewed_at: string | null;
}

export interface FindingsPage {
  total: number;
  page: number;
  page_size: number;
  items: CorrelationFinding[];
}

export interface ReportRecord {
  report_id: string;
  case_id: string;
  report_type: 'PDF' | 'XLSX';
  filter_snapshot_json: Record<string, unknown> | null;
  report_sha256: string | null;
  generated_by: string;
  app_version: string | null;
  generated_at: string;
  has_digital_signature: boolean;
  has_artifact_signature: boolean;
}

export interface ReportSignatureVerification {
  verified: boolean;
  manifest_signature_valid: boolean;
  artifact_signature_valid: boolean;
  algorithm: string;
  key_fingerprint_sha256: string | null;
  report_sha256: string;
}

export interface SourceRef {
  file_id: string | null;
  source_row_num: number | null;
}

export interface InsightsResult {
  subscriber_id: string | null;
  hourly_activity: Array<{
    hour_ist: number;
    label: string;
    cdr_count: number;
    ipdr_count: number;
    tower_count: number;
    is_night: boolean;
  }>;
  night_activity: {
    night_cdr_count: number;
    total_cdr_count: number;
    night_share_pct: number;
    window_label: string;
  };
  call_types: Array<{ call_type: string; count: number }>;
  duration_buckets: Array<{ bucket: string; count: number }>;
  ipdr_protocols: Array<{
    protocol: string;
    session_count: number;
    bytes_uplink: number;
    bytes_downlink: number;
  }>;
  silent_periods: Array<{
    subscriber_id: string;
    start_utc: string;
    end_utc: string;
    duration_hours: number;
    before_dataset: string;
    after_dataset: string;
    before_ref: SourceRef;
    after_ref: SourceRef;
  }>;
  short_duration_bursts: Array<{
    subscriber_id: string;
    call_count: number;
    window_start_utc: string;
    window_end_utc: string;
    source_refs: SourceRef[];
  }>;
  limitations: string[];
}

export interface LinkGraphNode {
  id: string;
  label: string;
  kind: 'SUBSCRIBER' | 'IMEI' | 'CELL' | 'IP';
  alert: boolean;
  degree: number;
}

export interface LinkGraphEdge {
  id: string;
  source: string;
  target: string;
  kind: 'CALL' | 'USES_IMEI' | 'OBSERVED_AT_CELL' | 'IP_SESSION';
  weight: number;
  total_duration_sec: number;
  label: string;
  alert: boolean;
  source_refs: SourceRef[];
}

export interface LinkGraphResult {
  subscriber_id: string | null;
  total_nodes: number;
  truncated: boolean;
  nodes: LinkGraphNode[];
  edges: LinkGraphEdge[];
  limitations: string[];
}

export interface CompareSubscribersResult {
  subscribers: string[];
  per_subscriber: Array<{
    subscriber_id: string;
    cdr_count: number;
    ipdr_count: number;
    tower_count: number;
    unique_contacts: number;
    unique_cells: number;
    imeis: string[];
  }>;
  shared_contacts: Array<{
    contact: string;
    subscriber_counts: Record<string, number>;
    source_refs: SourceRef[];
  }>;
  shared_cells: Array<{
    cell_id: string;
    subscriber_counts: Record<string, number>;
    min_time_delta_sec: number | null;
    source_refs: SourceRef[];
  }>;
  shared_imeis: Array<{
    imei: string;
    subscriber_counts: Record<string, number>;
    source_refs: SourceRef[];
  }>;
  limitations: string[];
}

export interface TrajectorySite {
  cell_id_norm: string;
  latitude: number;
  longitude: number;
  azimuth_deg: number | null;
  beamwidth_deg: number;
  estimated_range_m: number;
  operator: string | null;
  site_address: string | null;
  verification_status: string;
  source_provenance: string | null;
}

export interface TrajectoryPoint {
  dataset_type: 'CDR' | 'TOWER';
  subscriber_id: string | null;
  cell_id: string;
  timestamp_utc: string | null;
  event_type: string;
  latitude: number;
  longitude: number;
  azimuth_deg: number | null;
  beamwidth_deg: number;
  estimated_range_m: number;
  operator: string | null;
  site_address: string | null;
  verification_status: string;
  source_ref: SourceRef;
}

export interface TrajectoryResult {
  subscriber_id: string | null;
  cell_sites: TrajectorySite[];
  total_matching: number;
  points: TrajectoryPoint[];
  unmapped_cell_ids: string[];
  limitations: string[];
}

export interface ImeiTrackerResult {
  links: Array<{
    subscriber_id: string;
    imei: string;
    finding_types: string[];
    linked_subscribers: string[];
    linked_imeis: string[];
    cdr_count: number;
    tower_hit_count: number;
    first_seen_utc: string | null;
    last_seen_utc: string | null;
    source_ref_count: number;
    source_refs: Array<SourceRef & {
      original_filename: string | null;
      dataset_type: string;
      timestamp_utc: string | null;
    }>;
  }>;
  limitations: string[];
}

export interface CommonTowerIdentifierResult {
  selected_files: Array<{ file_id: string; original_filename: string | null }>;
  identifiers: Array<{
    identifier_type: 'MSISDN' | 'IMEI';
    identifier: string;
    dump_count: number;
    first_observation_delta_seconds: number | null;
    files: Array<{
      file_id: string;
      original_filename: string | null;
      first_seen_utc: string | null;
      last_seen_utc: string | null;
      source_ref_count: number;
      source_refs: Array<SourceRef & { timestamp_utc: string | null }>;
    }>;
  }>;
  limitations: string[];
}

export interface AnalystNoteRecord {
  note_id: string;
  case_id: string;
  entity_type: string | null;
  entity_value: string | null;
  note_text: string;
  is_bookmarked: boolean;
  author_id: string;
  author_username: string | null;
  created_at: string;
}

export interface AuditLogEntry {
  seq_id: number;
  event_time_utc: string;
  actor_id: string | null;
  actor_username: string | null;
  actor_role: string | null;
  client_ip: string | null;
  action_type: string;
  target_resource: string | null;
  outcome: string | null;
  context_json: Record<string, unknown>;
  prev_entry_hash: string;
  entry_hash: string;
}

export interface AuditVerifyResult {
  chain_intact: boolean;
  total_entries: number;
  broken_at_seq_id: number | null;
}

export interface DemoGenerateResult {
  case_id: string;
  case_number: string;
  title: string;
  output_files: Record<string, string>;
  record_counts: Record<string, number>;
}

export interface RoutineTowerCandidate {
  cell_id: string;
  hit_count: number;
  share_pct: number;
  operator: string | null;
  site_address: string | null;
  latitude: number | null;
  longitude: number | null;
  verification_status: string | null;
  source_refs: SourceRef[];
}

export interface RoutineBaseSummary {
  window_label: string;
  total_hits: number;
  primary_tower: RoutineTowerCandidate | null;
  top_towers: RoutineTowerCandidate[];
}

export interface SuspectProfileResult {
  subscriber_id: string;
  summary: {
    cdr_count: number;
    ipdr_count: number;
    tower_count: number;
    unique_contacts: number;
    unique_cells: number;
    imei_count: number;
    night_cdr_share_pct: number;
    first_seen_utc: string | null;
    last_seen_utc: string | null;
  };
  night_base: RoutineBaseSummary;
  day_base: RoutineBaseSummary;
  imeis: Array<{
    imei: string;
    shared_with_subscribers: string[];
    source_refs: SourceRef[];
  }>;
  top_contacts: Array<{
    contact: string;
    call_count: number;
    total_duration_sec: number;
    source_refs: SourceRef[];
  }>;
  top_ipdr_destinations: Array<{
    dst_ip: string;
    dst_port: number | null;
    protocol: string;
    session_count: number;
    bytes_uplink: number;
    bytes_downlink: number;
    source_refs: SourceRef[];
  }>;
  silent_periods: InsightsResult['silent_periods'];
  short_duration_bursts: InsightsResult['short_duration_bursts'];
  correlation_alerts: Array<{
    finding_id: string;
    rule_code: string;
    rule_description: string | null;
    primary_entity: string | null;
    secondary_entity: string | null;
    time_delta_sec: number | null;
    analyst_status: string;
    confidence_note: string | null;
  }>;
  limitations: string[];
}

export const apiClient = api;
