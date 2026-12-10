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
  manifest_json: Record<string, unknown> | null;
  generated_by: string;
  app_version: string | null;
  generated_at: string;
}

export const apiClient = api;
