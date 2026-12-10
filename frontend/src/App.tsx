import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import {
  Link,
  Navigate,
  Route,
  Routes,
  useNavigate,
  useParams,
} from 'react-router-dom';
import {
  apiClient,
  errorMessage,
  type AnalyticsSummary,
  type CaseRecord,
  type CellSitePage,
  type ColumnMapping,
  type CorrelationFinding,
  type EvidenceFile,
  type FindingsPage,
  type MappingPreview,
  type ParserTemplate,
  type QualityReport,
  type ReportRecord,
  type TimelineResult,
  type TopContactsResult,
  type TopIPDRDestinationsResult,
  type TowerObservationsResult,
  type UserProfile,
} from './lib/api';

const shellClass = 'mx-auto w-full max-w-7xl px-4 py-8';
const cardClass =
  'rounded-xl border border-slate-200 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-800';
const inputClass =
  'w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-500 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100';
const primaryButton =
  'rounded-lg bg-blue-700 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-800 disabled:cursor-not-allowed disabled:opacity-50';
const secondaryButton =
  'rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium hover:bg-slate-100 disabled:opacity-50 dark:border-slate-600 dark:hover:bg-slate-700';

function Message({ children, kind = 'error' }: { children: ReactNode; kind?: 'error' | 'info' }) {
  return (
    <div
      role={kind === 'error' ? 'alert' : 'status'}
      className={`rounded-lg border px-3 py-2 text-sm ${
        kind === 'error'
          ? 'border-red-300 bg-red-50 text-red-800 dark:border-red-800 dark:bg-red-950 dark:text-red-200'
          : 'border-blue-200 bg-blue-50 text-blue-900 dark:border-blue-800 dark:bg-blue-950 dark:text-blue-200'
      }`}
    >
      {children}
    </div>
  );
}

function PageTitle({ title, subtitle }: { title: string; subtitle?: string }) {
  return (
    <div className="mb-6">
      <h1 className="text-2xl font-bold">{title}</h1>
      {subtitle && <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">{subtitle}</p>}
    </div>
  );
}

function exportCsv(filename: string, headers: string[], rows: unknown[][]) {
  const cell = (value: unknown) => {
    let text = value == null
      ? ''
      : typeof value === 'string'
        ? value
        : JSON.stringify(value);
    if (/^[=+\-@]/.test(text)) text = `'${text}`;
    return `"${text.replaceAll('"', '""')}"`;
  };
  const content = [headers, ...rows]
    .map((row) => row.map(cell).join(','))
    .join('\r\n');
  const objectUrl = URL.createObjectURL(
    new Blob([`\uFEFF${content}`], { type: 'text/csv;charset=utf-8' }),
  );
  const anchor = document.createElement('a');
  anchor.href = objectUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

function LoginPage({ onLogin }: { onLogin: (profile: UserProfile) => void }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      await apiClient.post('/auth/login', { username, password });
      const { data } = await apiClient.get<UserProfile>('/users/me');
      setPassword('');
      onLogin(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-950 px-4">
      <div className="w-full max-w-md">
        <div className="mb-7 text-center">
          <div className="mb-5 inline-flex rounded-full border border-emerald-500/40 bg-emerald-950 px-3 py-1 text-xs font-bold tracking-widest text-emerald-300">
            AIR-GAPPED LOCAL MODE
          </div>
          <h1 className="text-3xl font-black tracking-tight text-white">TRACE-TEL</h1>
          <p className="mt-2 text-sm text-slate-400">Forensic Analysis Platform</p>
        </div>
        <form onSubmit={submit} className={`${cardClass} space-y-4 border-slate-700 bg-slate-900`}>
          <h2 className="text-lg font-semibold text-white">Sign in</h2>
          {error && <Message>{error}</Message>}
          <label className="block text-sm text-slate-300">
            Username
            <input
              className={`${inputClass} mt-1`}
              autoComplete="username"
              required
              value={username}
              onChange={(event) => setUsername(event.target.value)}
            />
          </label>
          <label className="block text-sm text-slate-300">
            Password
            <input
              className={`${inputClass} mt-1`}
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </label>
          <button className={`${primaryButton} w-full`} disabled={busy}>
            {busy ? 'Signing in…' : 'Sign in'}
          </button>
          <p className="text-center text-xs text-slate-500">
            Authentication uses HttpOnly cookies. Login attempts are audit logged.
          </p>
        </form>
      </div>
    </div>
  );
}

function AppHeader({
  profile,
  onLogout,
}: {
  profile: UserProfile;
  onLogout: () => void;
}) {
  return (
    <header className="sticky top-0 z-10 border-b border-slate-200 bg-white/95 backdrop-blur dark:border-slate-700 dark:bg-slate-900/95">
      <div className="mx-auto flex h-14 max-w-7xl items-center justify-between gap-4 px-4">
        <Link to="/cases" className="font-black tracking-tight text-blue-700 dark:text-blue-300">
          TRACE-TEL <span className="ml-2 text-[10px] tracking-widest text-emerald-700 dark:text-emerald-400">LOCAL</span>
        </Link>
        <div className="flex items-center gap-3 text-sm">
          <span className="hidden text-slate-500 sm:inline">
            {profile.full_name || profile.username} · {profile.role}
          </span>
          <button className={secondaryButton} onClick={onLogout}>Sign out</button>
        </div>
      </div>
    </header>
  );
}

function CaseListPage({ profile }: { profile: UserProfile }) {
  const navigate = useNavigate();
  const [cases, setCases] = useState<CaseRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [creating, setCreating] = useState(false);
  const canCreate = profile.role === 'ADMIN' || profile.role === 'SUPERVISOR';

  async function reload() {
    setLoading(true);
    setError('');
    try {
      const { data } = await apiClient.get<CaseRecord[]>('/cases');
      setCases(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void reload();
  }, []);

  async function createCase(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setCreating(true);
    setError('');
    const form = new FormData(event.currentTarget);
    try {
      const { data } = await apiClient.post<CaseRecord>('/cases', {
        case_number: String(form.get('case_number')).trim(),
        title: String(form.get('title')).trim(),
        description: String(form.get('description')).trim() || null,
      });
      navigate(`/cases/${data.case_id}`);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setCreating(false);
    }
  }

  return (
    <section className={shellClass}>
      <PageTitle title="Investigation cases" subtitle="Case records are visible according to your assigned case access." />
      {error && <div className="mb-4"><Message>{error}</Message></div>}
      {canCreate && (
        <form onSubmit={createCase} className={`${cardClass} mb-6 grid gap-3 md:grid-cols-4`}>
          <h2 className="font-semibold md:col-span-4">Create case</h2>
          <input className={inputClass} name="case_number" required maxLength={100} placeholder="Case number" aria-label="Case number" />
          <input className={inputClass} name="title" required maxLength={500} placeholder="Case title" aria-label="Case title" />
          <input className={inputClass} name="description" placeholder="Description (optional)" aria-label="Description" />
          <button className={primaryButton} disabled={creating}>{creating ? 'Creating…' : 'Create case'}</button>
        </form>
      )}
      {loading ? (
        <p role="status">Loading cases…</p>
      ) : cases.length === 0 ? (
        <div className={cardClass}><p>No cases are currently assigned to this account.</p></div>
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          {cases.map((item) => (
            <Link key={item.case_id} to={`/cases/${item.case_id}`} className={`${cardClass} block hover:border-blue-400`}>
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h2 className="font-semibold">{item.title}</h2>
                  <p className="mt-1 text-sm text-slate-500">{item.case_number}</p>
                </div>
                <span className="rounded-full bg-slate-100 px-2 py-1 text-xs dark:bg-slate-700">{item.status}</span>
              </div>
              <p className="mt-4 text-xs text-slate-500">Created {new Date(item.created_at).toLocaleString()}</p>
            </Link>
          ))}
        </div>
      )}
    </section>
  );
}

type CaseTab = 'evidence' | 'analytics' | 'findings' | 'reports';

function CaseDetailPage({ profile }: { profile: UserProfile }) {
  const { caseId = '' } = useParams();
  const [caseRecord, setCaseRecord] = useState<CaseRecord | null>(null);
  const [tab, setTab] = useState<CaseTab>('evidence');
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    apiClient.get<CaseRecord>(`/cases/${caseId}`)
      .then(({ data }) => { if (active) setCaseRecord(data); })
      .catch((requestError: unknown) => { if (active) setError(errorMessage(requestError)); });
    return () => { active = false; };
  }, [caseId]);

  if (error) return <section className={shellClass}><Message>{error}</Message></section>;
  if (!caseRecord) return <section className={shellClass}><p role="status">Loading case…</p></section>;

  const tabs: { id: CaseTab; label: string }[] = [
    { id: 'evidence', label: 'Evidence' },
    { id: 'analytics', label: 'Analytics' },
    { id: 'findings', label: 'Correlation review' },
    { id: 'reports', label: 'Reports' },
  ];

  return (
    <section className={shellClass}>
      <div className="mb-6 flex flex-wrap items-start justify-between gap-4">
        <div>
          <Link className="text-sm text-blue-700 hover:underline dark:text-blue-300" to="/cases">← All cases</Link>
          <PageTitle title={caseRecord.title} subtitle={`${caseRecord.case_number} · ${caseRecord.status}`} />
        </div>
      </div>
      <div role="tablist" aria-label="Case sections" className="mb-5 flex flex-wrap gap-2 border-b border-slate-200 pb-3 dark:border-slate-700">
        {tabs.map((item) => (
          <button
            key={item.id}
            role="tab"
            aria-selected={tab === item.id}
            className={tab === item.id ? primaryButton : secondaryButton}
            onClick={() => setTab(item.id)}
          >
            {item.label}
          </button>
        ))}
      </div>
      {tab === 'evidence' && <EvidencePanel caseId={caseId} canInvestigate={['ADMIN', 'SUPERVISOR', 'INVESTIGATOR'].includes(profile.role)} />}
      {tab === 'analytics' && <AnalyticsPanel caseId={caseId} />}
      {tab === 'findings' && <FindingsPanel caseId={caseId} canReview={['ADMIN', 'SUPERVISOR', 'INVESTIGATOR'].includes(profile.role)} />}
      {tab === 'reports' && <ReportsPanel caseId={caseId} canGenerate={['ADMIN', 'SUPERVISOR', 'INVESTIGATOR'].includes(profile.role)} />}
    </section>
  );
}

function EvidencePanel({ caseId, canInvestigate }: { caseId: string; canInvestigate: boolean }) {
  const [files, setFiles] = useState<EvidenceFile[]>([]);
  const [cellSites, setCellSites] = useState<CellSitePage | null>(null);
  const [datasetType, setDatasetType] = useState('CDR');
  const [templates, setTemplates] = useState<ParserTemplate[]>([]);
  const [selectedTemplate, setSelectedTemplate] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [selectedFile, setSelectedFile] = useState('');
  const [mappings, setMappings] = useState<ColumnMapping[]>([]);
  const [canonicalFields, setCanonicalFields] = useState<string[]>([]);
  const [quality, setQuality] = useState<QualityReport | null>(null);
  const [templateName, setTemplateName] = useState('');
  const [timezone, setTimezone] = useState('');

  async function reload() {
    try {
      const [evidenceResponse, cellSiteResponse] = await Promise.all([
        apiClient.get<EvidenceFile[]>(`/cases/${caseId}/evidence`),
        apiClient.get<CellSitePage>(`/cases/${caseId}/cell-sites`, {
          params: { page: 1, page_size: 100 },
        }),
      ]);
      setFiles(evidenceResponse.data);
      setCellSites(cellSiteResponse.data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  useEffect(() => { void reload(); }, [caseId]);

  useEffect(() => {
    let active = true;
    apiClient.get<ParserTemplate[]>(`/cases/${caseId}/parser-templates`, {
      params: { dataset_type: datasetType },
    })
      .then(({ data }) => {
        if (!active) return;
        setTemplates(data);
        if (!data.some((item) => item.template_id === selectedTemplate)) {
          setSelectedTemplate('');
        }
      })
      .catch((requestError: unknown) => {
        if (active) setError(errorMessage(requestError));
      });
    return () => { active = false; };
  }, [caseId, datasetType]);

  async function upload(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const file = (form.elements.namedItem('evidence_file') as HTMLInputElement).files?.[0];
    if (!file) return;
    setBusy(true);
    setError('');
    setNotice('');
    setTimezone('');
    const payload = new FormData();
    payload.append('file', file);
    payload.append('dataset_type', datasetType);
    if (selectedTemplate) payload.append('template_id', selectedTemplate);
    try {
      const { data } = await apiClient.post<{
        file_id: string;
        original_filename: string;
        proposed_mappings: ColumnMapping[];
      }>(`/cases/${caseId}/evidence/upload`, payload, { timeout: 10 * 60 * 1000 });
      setSelectedFile(data.file_id);
      setMappings(data.proposed_mappings);
      const schema = await apiClient.get<string[]>(`/cases/${caseId}/schema/${datasetType}`);
      setCanonicalFields(schema.data);
      setNotice(`Uploaded ${data.original_filename}. Confirm the mapping after reviewing every proposed field.`);
      await reload();
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
      form.reset();
    }
  }

  async function openMapping(fileId: string, type: string | null) {
    setBusy(true);
    setError('');
    setQuality(null);
    setTimezone('');
    try {
      const [preview, schema] = await Promise.all([
        apiClient.get<MappingPreview>(`/cases/${caseId}/evidence/${fileId}/mapping-preview`),
        apiClient.get<string[]>(`/cases/${caseId}/schema/${type || 'CDR'}`),
      ]);
      setSelectedFile(fileId);
      setMappings(preview.data.proposed_mappings);
      setCanonicalFields(schema.data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
    }
  }

  async function confirmMapping(event: FormEvent) {
    event.preventDefault();
    if (!selectedFile) return;
    setBusy(true);
    setError('');
    try {
      await apiClient.post(`/cases/${caseId}/evidence/${selectedFile}/confirm-mapping`, {
        column_mappings: mappings,
        save_as_template: templateName.trim().length > 0,
        template_name: templateName.trim() || null,
        timezone_default: timezone.trim() || null,
      });
      setNotice('Mapping confirmed. Normalized records and quality counts were refreshed.');
      setTemplateName('');
      setTimezone('');
      await reload();
      const { data: updatedTemplates } = await apiClient.get<ParserTemplate[]>(
        `/cases/${caseId}/parser-templates`,
        { params: { dataset_type: files.find((item) => item.file_id === selectedFile)?.dataset_type || datasetType } },
      );
      setTemplates(updatedTemplates);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
    }
  }

  async function loadQuality(fileId: string) {
    setError('');
    try {
      const { data } = await apiClient.get<QualityReport>(`/cases/${caseId}/evidence/${fileId}/quality-report`);
      setQuality(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  return (
    <div className="space-y-5">
      {error && <Message>{error}</Message>}
      {notice && <Message kind="info">{notice}</Message>}
      {canInvestigate && (
        <form onSubmit={upload} className={`${cardClass} grid gap-3 md:grid-cols-[1fr_180px_1fr_auto] md:items-end`}>
          <label className="text-sm font-medium">
            Original evidence file
            <input className={`${inputClass} mt-1`} name="evidence_file" type="file" accept=".csv,.tsv,.txt,.xlsx,.xls" required />
          </label>
          <label className="text-sm font-medium">
            Dataset
            <select className={`${inputClass} mt-1`} value={datasetType} onChange={(event) => { setDatasetType(event.target.value); setSelectedTemplate(''); }}>
              <option value="CDR">CDR</option>
              <option value="IPDR">IPDR</option>
              <option value="TOWER">Tower dump</option>
            </select>
          </label>
          <label className="text-sm font-medium">
            Parser template (optional)
            <select className={`${inputClass} mt-1`} value={selectedTemplate} onChange={(event) => setSelectedTemplate(event.target.value)}>
              <option value="">Automatic header mapping</option>
              {templates.map((template) => (
                <option key={template.template_id} value={template.template_id}>
                  {template.template_name}{template.operator_name ? ` · ${template.operator_name}` : ''} · {template.timezone_default}
                </option>
              ))}
            </select>
          </label>
          <button className={primaryButton} disabled={busy}>{busy ? 'Processing…' : 'Upload & normalize'}</button>
          <p className="text-xs text-slate-500 md:col-span-3">
            Original uploads are retained as evidence. Verify the SHA-256 and review mapping and quality before relying on normalized output.
          </p>
        </form>
      )}
      <div className={cardClass}>
        <div className="mb-4 flex items-center justify-between gap-3">
          <h2 className="font-semibold">Evidence register</h2>
          <button className={secondaryButton} onClick={() => void reload()}>Refresh</button>
        </div>
        {files.length === 0 ? <p className="text-sm text-slate-500">No evidence files have been added to this case.</p> : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[780px] text-left text-sm">
              <thead><tr className="border-b text-xs uppercase text-slate-500">
                <th className="py-2 pr-3">Original filename</th><th className="py-2 pr-3">Dataset</th>
                <th className="py-2 pr-3">Rows / valid</th><th className="py-2 pr-3">SHA-256</th><th className="py-2">Actions</th>
              </tr></thead>
              <tbody>
                {files.map((file) => (
                  <tr key={file.file_id} className="border-b border-slate-100 align-top dark:border-slate-700">
                    <td className="py-3 pr-3">{file.original_filename}<div className="text-xs text-slate-500">{new Date(file.uploaded_at).toLocaleString()}</div></td>
                    <td className="py-3 pr-3">{file.dataset_type || 'Unclassified'}</td>
                    <td className="py-3 pr-3">{file.total_rows ?? '—'} / {file.valid_rows ?? '—'}<div className="text-xs text-slate-500">duplicates {file.duplicate_rows ?? '—'} · errors {file.error_rows ?? '—'}</div></td>
                    <td className="max-w-xs break-all py-3 pr-3 font-mono text-xs">{file.sha256_hash}</td>
                    <td className="py-3">
                      <div className="flex flex-wrap gap-2">
                        <button className={secondaryButton} onClick={() => void loadQuality(file.file_id)}>Quality</button>
                        {canInvestigate && <button className={secondaryButton} onClick={() => void openMapping(file.file_id, file.dataset_type)}>Review mapping</button>}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      <div className={cardClass}>
        <h2 className="font-semibold">Case-linked cell-site references</h2>
        <p className="mt-1 text-xs text-slate-500">
          Coordinates are reference estimates or source-provided values; they do not prove a device’s exact location.
        </p>
        {cellSites?.attribution && <p className="mt-2 text-xs text-slate-600 dark:text-slate-300">{cellSites.attribution}</p>}
        {!cellSites || cellSites.items.length === 0 ? (
          <p className="mt-3 text-sm text-slate-500">No cell-site reference records are linked to evidence in this case.</p>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full min-w-[650px] text-left text-sm">
              <thead><tr className="border-b text-xs uppercase text-slate-500"><th className="py-2">Cell ID</th><th className="py-2">Latitude / longitude</th><th className="py-2">Status</th><th className="py-2">Source evidence</th></tr></thead>
              <tbody>
                {cellSites.items.map((site) => (
                  <tr key={site.cell_id_norm} className="border-b border-slate-100 dark:border-slate-700">
                    <td className="py-2 font-mono">{site.cell_id_norm}</td>
                    <td className="py-2">{site.latitude ?? '—'}, {site.longitude ?? '—'}</td>
                    <td className="py-2">{site.verification_status}</td>
                    <td className="py-2 font-mono text-xs">{site.source_evidence_file_id || '—'}<div className="text-slate-500">{site.source_provenance}</div></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {cellSites.total > cellSites.items.length && <p className="mt-2 text-xs text-slate-500">Showing {cellSites.items.length} of {cellSites.total} references.</p>}
          </div>
        )}
      </div>
      {quality && (
        <div className={cardClass}>
          <h2 className="font-semibold">Quality summary</h2>
          <div className="mt-3 grid gap-3 text-sm sm:grid-cols-4">
            <Metric label="Total rows" value={quality.total_rows} />
            <Metric label="Valid rows" value={quality.valid_rows} />
            <Metric label="Duplicates" value={quality.duplicate_rows} />
            <Metric label="Rows with errors" value={quality.error_rows} />
          </div>
          <p className="mt-3 text-xs text-slate-500">Sample row contents are not shown here. Flag counts: {JSON.stringify(quality.flag_counts)}</p>
        </div>
      )}
      {selectedFile && canInvestigate && (
        <form onSubmit={confirmMapping} className={`${cardClass} space-y-4`}>
          <div>
            <h2 className="font-semibold">Review and confirm column mapping</h2>
            <p className="mt-1 text-xs text-slate-500">Unmapped columns are retained in the original file but excluded from these normalized fields. Confirming reprocesses derived data only.</p>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[600px] text-left text-sm">
              <thead><tr className="border-b text-xs uppercase text-slate-500"><th className="py-2">Source column</th><th className="py-2">Canonical field</th><th className="py-2">Match / confidence</th></tr></thead>
              <tbody>
                {mappings.map((mapping, index) => (
                  <tr key={mapping.source_col} className="border-b border-slate-100 dark:border-slate-700">
                    <td className="py-2 font-medium">{mapping.source_col}</td>
                    <td className="py-2">
                      <select
                        className={inputClass}
                        value={mapping.canonical_field ?? ''}
                        onChange={(event) => setMappings((current) => current.map((item, itemIndex) => itemIndex === index
                          ? { ...item, canonical_field: event.target.value || null, match_method: 'manual', confidence: event.target.value ? 1 : 0 }
                          : item))}
                      >
                        <option value="">Do not map</option>
                        {canonicalFields.map((field) => <option key={field} value={field}>{field}</option>)}
                      </select>
                    </td>
                    <td className="py-2 text-xs text-slate-500">{mapping.match_method} · {Math.round(mapping.confidence * 100)}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="text-sm">Timestamp timezone override (optional)
              <input className={`${inputClass} mt-1`} value={timezone} placeholder="Template timezone or Asia/Kolkata" onChange={(event) => setTimezone(event.target.value)} />
            </label>
            <label className="text-sm">Save mapping template (optional)
              <input className={`${inputClass} mt-1`} value={templateName} maxLength={255} onChange={(event) => setTemplateName(event.target.value)} placeholder="Template name" />
            </label>
          </div>
          <div className="flex gap-2">
            <button className={primaryButton} disabled={busy || mappings.length === 0}>{busy ? 'Saving…' : 'Confirm mapping'}</button>
            <button type="button" className={secondaryButton} onClick={() => { setSelectedFile(''); setMappings([]); }}>Close</button>
          </div>
        </form>
      )}
    </div>
  );
}

function Metric({ label, value }: { label: string; value: ReactNode }) {
  return <div className="rounded-lg bg-slate-50 p-3 dark:bg-slate-900"><div className="text-xs text-slate-500">{label}</div><div className="mt-1 text-lg font-semibold">{value}</div></div>;
}

function AnalyticsPanel({ caseId }: { caseId: string }) {
  const [summary, setSummary] = useState<AnalyticsSummary | null>(null);
  const [subscriber, setSubscriber] = useState('');
  const [cellId, setCellId] = useState('');
  const [startTime, setStartTime] = useState('');
  const [endTime, setEndTime] = useState('');
  const [view, setView] = useState<'summary' | 'timeline' | 'cdr' | 'ipdr' | 'tower'>('summary');
  const [timeline, setTimeline] = useState<TimelineResult | null>(null);
  const [contacts, setContacts] = useState<TopContactsResult | null>(null);
  const [destinations, setDestinations] = useState<TopIPDRDestinationsResult | null>(null);
  const [tower, setTower] = useState<TowerObservationsResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    apiClient.get<AnalyticsSummary>(`/cases/${caseId}/analytics/summary`)
      .then(({ data }) => setSummary(data))
      .catch((requestError: unknown) => setError(errorMessage(requestError)));
  }, [caseId]);

  function clearResults() {
    setTimeline(null);
    setContacts(null);
    setDestinations(null);
    setTower(null);
  }

  function dateParams() {
    const params: Record<string, string> = {};
    if (startTime) params.start_utc = new Date(startTime).toISOString();
    if (endTime) params.end_utc = new Date(endTime).toISOString();
    return params;
  }

  async function runAnalysis(event: FormEvent) {
    event.preventDefault();
    setLoading(true);
    setError('');
    clearResults();
    try {
      if (startTime && endTime && new Date(startTime) > new Date(endTime)) {
        throw new Error('The start time must be earlier than or equal to the end time.');
      }
      const params = dateParams();
      if (view === 'timeline' || view === 'cdr' || view === 'ipdr') {
        if (!subscriber.trim()) {
          throw new Error('Enter a subscriber identifier for this analysis.');
        }
        params.subscriber_id = subscriber.trim();
      }
      if (view === 'timeline') {
        const { data } = await apiClient.get<TimelineResult>(`/cases/${caseId}/analytics/timeline`, {
          params: { ...params, limit: 1000 },
        });
        setTimeline(data);
      } else if (view === 'cdr') {
        const { data } = await apiClient.get<TopContactsResult>(`/cases/${caseId}/analytics/cdr/top-contacts`, {
          params: { ...params, limit: 100 },
        });
        setContacts(data);
      } else if (view === 'ipdr') {
        const { data } = await apiClient.get<TopIPDRDestinationsResult>(`/cases/${caseId}/analytics/ipdr/destinations`, {
          params: { ...params, limit: 100 },
        });
        setDestinations(data);
      } else if (view === 'tower') {
        if (!subscriber.trim() && !cellId.trim()) {
          throw new Error('Enter a subscriber identifier or cell ID for tower analysis.');
        }
        if (subscriber.trim()) params.subscriber_id = subscriber.trim();
        if (cellId.trim()) params.cell_id = cellId.trim();
        const { data } = await apiClient.get<TowerObservationsResult>(`/cases/${caseId}/analytics/tower/observations`, {
          params: { ...params, limit: 500 },
        });
        setTower(data);
      }
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="space-y-5">
      {error && <Message>{error}</Message>}
      <div role="tablist" aria-label="Analytical views" className="flex flex-wrap gap-2">
        {([
          ['summary', 'Case summary'],
          ['timeline', 'Unified timeline'],
          ['cdr', 'CDR contacts'],
          ['ipdr', 'IPDR endpoints'],
          ['tower', 'Tower observations'],
        ] as const).map(([key, label]) => (
          <button
            key={key}
            role="tab"
            aria-selected={view === key}
            className={view === key ? primaryButton : secondaryButton}
            onClick={() => { setView(key); setError(''); clearResults(); }}
          >
            {label}
          </button>
        ))}
      </div>
      {view === 'summary' ? (
        <div className={cardClass}>
          <h2 className="font-semibold">Evidence quality overview</h2>
          {!summary ? <p className="mt-3 text-sm text-slate-500">Loading summary…</p> : (
            <>
              <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
                <Metric label="Evidence files" value={summary.evidence_files} />
                {Object.entries(summary.quality_totals).map(([key, value]) => <Metric key={key} label={key.replaceAll('_', ' ')} value={value} />)}
              </div>
              <div className="mt-5 grid gap-3 md:grid-cols-3">
                {Object.entries(summary.datasets).map(([dataset, values]) => (
                  <div key={dataset} className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
                    <h3 className="font-semibold">{dataset}</h3>
                    <p className="mt-1 text-sm text-slate-500">
                      {values.files} files · {values.rows} rows · {values.valid_rows} valid · {values.duplicate_rows} duplicates · {values.error_rows} errors
                    </p>
                  </div>
                ))}
              </div>
              <ul className="mt-4 list-disc space-y-1 pl-5 text-xs text-slate-500">{summary.limitations.map((item) => <li key={item}>{item}</li>)}</ul>
            </>
          )}
        </div>
      ) : (
        <form onSubmit={runAnalysis} className={`${cardClass} grid gap-3 md:grid-cols-2 lg:grid-cols-4`}>
          <label className="text-sm">Subscriber identifier {view === 'tower' ? '(optional if cell ID supplied)' : ''}
            <input className={`${inputClass} mt-1`} required={view !== 'tower'} maxLength={50} value={subscriber} onChange={(event) => { setSubscriber(event.target.value); clearResults(); }} />
          </label>
          {view === 'tower' && (
            <label className="text-sm">Cell ID (optional)
              <input className={`${inputClass} mt-1`} maxLength={100} value={cellId} onChange={(event) => { setCellId(event.target.value); clearResults(); }} />
            </label>
          )}
          <label className="text-sm">From (local time)
            <input className={`${inputClass} mt-1`} type="datetime-local" value={startTime} onChange={(event) => { setStartTime(event.target.value); clearResults(); }} />
          </label>
          <label className="text-sm">To (local time)
            <input className={`${inputClass} mt-1`} type="datetime-local" value={endTime} onChange={(event) => { setEndTime(event.target.value); clearResults(); }} />
          </label>
          <button className={`${primaryButton} self-end`} disabled={loading}>{loading ? 'Searching…' : 'Run analysis'}</button>
          <p className="text-xs text-slate-500 md:col-span-2 lg:col-span-4">
            Date/time inputs are converted to UTC. Results use imported records only; a cell association does not establish exact device coordinates.
          </p>
        </form>
      )}
      {timeline && (
        <div className={cardClass}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold">Unified timeline — {timeline.total_matching} matching records</h2>
            <button className={secondaryButton} onClick={() => exportCsv(
              `timeline-${caseId}.csv`,
              ['timestamp_utc', 'dataset_type', 'subscriber_id', 'counterparty', 'cell_ids', 'event_type', 'details', 'validation_flags', 'source_ref'],
              timeline.events.map((item) => [item.timestamp_utc, item.dataset_type, item.subscriber_id, item.counterparty, item.cell_ids, item.event_type, item.details, item.validation_flags, item.source_ref]),
            )}>Export displayed rows (CSV)</button>
          </div>
          {timeline.total_matching > timeline.events.length && <p className="mb-2 text-xs text-amber-700">Showing first {timeline.events.length} of {timeline.total_matching}; narrow the time range to inspect further.</p>}
          {timeline.events.length === 0 && <p className="py-4 text-sm text-slate-500">No matching records were found.</p>}
          <div className="overflow-x-auto">
            <table className="w-full min-w-[900px] text-left text-sm">
              <thead><tr className="border-b text-xs uppercase text-slate-500"><th className="py-2">Time (UTC)</th><th className="py-2">Dataset</th><th className="py-2">Counterparty</th><th className="py-2">Cell IDs</th><th className="py-2">Event</th><th className="py-2">Source row</th><th className="py-2">Flags</th></tr></thead>
              <tbody>{timeline.events.map((item, index) => (
                <tr key={`${item.source_ref.file_id}-${item.source_ref.source_row_num}-${index}`} className="border-b border-slate-100 dark:border-slate-700">
                  <td className="py-2">{item.timestamp_utc || 'Invalid timestamp'}</td><td className="py-2">{item.dataset_type}</td>
                  <td className="py-2">{item.counterparty || '—'}</td><td className="py-2">{item.cell_ids.join(', ') || '—'}</td>
                  <td className="py-2">{item.event_type}</td><td className="py-2 font-mono text-xs">{item.source_ref.file_id}:{item.source_ref.source_row_num}</td>
                  <td className="py-2 text-xs">{item.validation_flags.join(', ') || '—'}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          <Limitations items={timeline.limitations} />
        </div>
      )}
      {contacts && (
        <div className={cardClass}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold">Top CDR contacts — {contacts.subscriber_id}</h2>
            <button className={secondaryButton} onClick={() => exportCsv(
              `cdr-contacts-${caseId}.csv`,
              ['contact', 'record_count', 'total_duration_sec', 'first_seen_utc', 'last_seen_utc', 'source_ref_count', 'source_refs'],
              contacts.contacts.map((item) => [item.contact, item.record_count, item.total_duration_sec, item.first_seen_utc, item.last_seen_utc, item.source_ref_count, item.source_refs]),
            )}>Export displayed rows (CSV)</button>
          </div>
          <p className="mb-3 text-xs text-slate-500">Duplicate rows excluded: {contacts.duplicates_excluded}. Top {contacts.contacts.length} contacts shown.</p>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[800px] text-left text-sm">
              <thead><tr className="border-b text-xs uppercase text-slate-500"><th className="py-2">Contact</th><th className="py-2">Records</th><th className="py-2">Duration (sec)</th><th className="py-2">First seen (UTC)</th><th className="py-2">Last seen (UTC)</th><th className="py-2">Source refs</th></tr></thead>
              <tbody>{contacts.contacts.map((item) => (
                <tr key={item.contact} className="border-b border-slate-100 dark:border-slate-700">
                  <td className="py-2">{item.contact}</td><td className="py-2">{item.record_count}</td><td className="py-2">{item.total_duration_sec}</td>
                  <td className="py-2">{item.first_seen_utc || '—'}</td><td className="py-2">{item.last_seen_utc || '—'}</td>
                  <td className="py-2"><details><summary className="cursor-pointer">{item.source_ref_count} references</summary><pre className="max-w-md overflow-auto text-xs">{JSON.stringify(item.source_refs, null, 2)}</pre></details></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          {contacts.contacts.length === 0 && <p className="py-4 text-sm text-slate-500">No matching contacts were found.</p>}
          <Limitations items={contacts.limitations} />
        </div>
      )}
      {destinations && (
        <div className={cardClass}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold">IPDR destinations — {destinations.subscriber_id}</h2>
            <button className={secondaryButton} onClick={() => exportCsv(
              `ipdr-destinations-${caseId}.csv`,
              ['destination_ip', 'destination_port', 'protocol', 'session_count', 'total_bytes', 'source_ref_count', 'source_refs'],
              destinations.destinations.map((item) => [item.destination_ip, item.destination_port, item.protocol, item.session_count, item.total_bytes, item.source_ref_count, item.source_refs]),
            )}>Export displayed rows (CSV)</button>
          </div>
          <p className="mb-3 text-xs text-slate-500">Duplicates excluded: {destinations.duplicates_excluded} · invalid destinations excluded: {destinations.invalid_destination_rows}.</p>
          <div className="overflow-x-auto">
            <table className="w-full min-w-[750px] text-left text-sm">
              <thead><tr className="border-b text-xs uppercase text-slate-500"><th className="py-2">Destination IP</th><th className="py-2">Port</th><th className="py-2">Protocol</th><th className="py-2">Sessions</th><th className="py-2">Bytes</th><th className="py-2">Source refs</th></tr></thead>
              <tbody>{destinations.destinations.map((item, index) => (
                <tr key={`${item.destination_ip}-${item.destination_port}-${item.protocol}-${index}`} className="border-b border-slate-100 dark:border-slate-700">
                  <td className="py-2 font-mono">{item.destination_ip}</td><td className="py-2">{item.destination_port ?? '—'}</td>
                  <td className="py-2">{item.protocol || '—'}</td><td className="py-2">{item.session_count}</td><td className="py-2">{item.total_bytes}</td>
                  <td className="py-2"><details><summary className="cursor-pointer">{item.source_ref_count} references</summary><pre className="max-w-md overflow-auto text-xs">{JSON.stringify(item.source_refs, null, 2)}</pre></details></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          {destinations.destinations.length === 0 && <p className="py-4 text-sm text-slate-500">No matching IPDR destinations were found.</p>}
          <Limitations items={destinations.limitations} />
        </div>
      )}
      {tower && (
        <div className={cardClass}>
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-semibold">Tower observations — {tower.total_matching} records</h2>
            <button className={secondaryButton} onClick={() => exportCsv(
              `tower-observations-${caseId}.csv`,
              ['timestamp_utc', 'subscriber_id', 'cell_id', 'event_type', 'sector', 'validation_flags', 'interpretation', 'source_ref'],
              tower.observations.map((item) => [item.timestamp_utc, item.subscriber_id, item.cell_id, item.event_type, item.sector, item.validation_flags, item.interpretation, item.source_ref]),
            )}>Export displayed rows (CSV)</button>
          </div>
          {tower.total_matching > tower.observations.length && <p className="mb-2 text-xs text-amber-700">Showing first {tower.observations.length} of {tower.total_matching}; narrow the time range.</p>}
          <div className="overflow-x-auto">
            <table className="w-full min-w-[800px] text-left text-sm">
              <thead><tr className="border-b text-xs uppercase text-slate-500"><th className="py-2">Time (UTC)</th><th className="py-2">Subscriber</th><th className="py-2">Cell ID</th><th className="py-2">Event</th><th className="py-2">Sector</th><th className="py-2">Source row</th><th className="py-2">Flags</th><th className="py-2">Interpretation</th></tr></thead>
              <tbody>{tower.observations.map((item, index) => (
                <tr key={`${item.source_ref.file_id}-${item.source_ref.source_row_num}-${index}`} className="border-b border-slate-100 dark:border-slate-700">
                  <td className="py-2">{item.timestamp_utc || 'Invalid timestamp'}</td><td className="py-2">{item.subscriber_id || '—'}</td>
                  <td className="py-2">{item.cell_id || '—'}</td><td className="py-2">{item.event_type || '—'}</td><td className="py-2">{item.sector || '—'}</td>
                  <td className="py-2 font-mono text-xs">{item.source_ref.file_id}:{item.source_ref.source_row_num}</td><td className="py-2 text-xs">{item.validation_flags.join(', ') || '—'}</td>
                  <td className="py-2 text-xs">{item.interpretation}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          {tower.observations.length === 0 && <p className="py-4 text-sm text-slate-500">No matching tower observations were found.</p>}
        </div>
      )}
    </div>
  );
}

function Limitations({ items }: { items: string[] }) {
  return (
    <ul className="mt-4 list-disc space-y-1 pl-5 text-xs text-slate-500">
      {items.map((item) => <li key={item}>{item}</li>)}
    </ul>
  );
}

function FindingsPanel({ caseId, canReview }: { caseId: string; canReview: boolean }) {
  const [page, setPage] = useState<FindingsPage | null>(null);
  const [windowSeconds, setWindowSeconds] = useState(300);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function reload() {
    try {
      const { data } = await apiClient.get<FindingsPage>(`/cases/${caseId}/analytics/findings`, { params: { page: 1, page_size: 100 } });
      setPage(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  useEffect(() => { void reload(); }, [caseId]);

  async function runCorrelations() {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const { data } = await apiClient.post(`/cases/${caseId}/analytics/correlations/run`, { window_seconds: windowSeconds });
      setNotice(`Processed ${data.processed_records} records. Added ${data.inserted_count} new leads; ${data.existing_count} already existed.`);
      await reload();
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
    }
  }

  async function review(findingId: string, status: string) {
    const note = window.prompt('Optional analyst note. Do not treat this automated lead as proof.');
    if (note === null) return;
    setError('');
    try {
      await apiClient.patch(`/cases/${caseId}/analytics/findings/${findingId}`, {
        analyst_status: status,
        analyst_note: note.trim() || null,
      });
      await reload();
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  return (
    <div className="space-y-5">
      {error && <Message>{error}</Message>}
      {notice && <Message kind="info">{notice}</Message>}
      {canReview && (
        <div className={`${cardClass} flex flex-wrap items-end gap-3`}>
          <label className="text-sm">Correlation window (seconds)
            <input className={`${inputClass} mt-1 w-44`} type="number" min={1} max={1800} value={windowSeconds} onChange={(event) => setWindowSeconds(Number(event.target.value))} />
          </label>
          <button className={primaryButton} onClick={() => void runCorrelations()} disabled={busy}>{busy ? 'Analyzing…' : 'Run bounded correlation'}</button>
          <p className="basis-full text-xs text-slate-500">Results are candidate leads, source-linked and subject to human review. Oversized runs are rejected, not truncated.</p>
        </div>
      )}
      <div className={cardClass}>
        <div className="mb-4 flex items-center justify-between">
          <h2 className="font-semibold">Findings ({page?.total ?? 0})</h2>
          <button className={secondaryButton} onClick={() => void reload()}>Refresh</button>
        </div>
        {!page || page.items.length === 0 ? <p className="text-sm text-slate-500">No correlation leads are recorded.</p> : (
          <div className="space-y-3">
            {page.items.map((finding) => <FindingCard key={finding.finding_id} finding={finding} canReview={canReview} onReview={review} />)}
            {page.total > page.items.length && <p className="text-xs text-slate-500">Showing the first {page.items.length} findings. Use the API pagination for the remainder.</p>}
          </div>
        )}
      </div>
    </div>
  );
}

function FindingCard({
  finding,
  canReview,
  onReview,
}: {
  finding: CorrelationFinding;
  canReview: boolean;
  onReview: (id: string, status: string) => Promise<void>;
}) {
  return (
    <article className="rounded-lg border border-slate-200 p-4 dark:border-slate-700">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="font-semibold">{finding.rule_code}: {finding.primary_entity || '—'} ↔ {finding.secondary_entity || '—'}</h3>
          <p className="mt-1 text-xs text-slate-500">{finding.rule_description || finding.confidence_note}</p>
        </div>
        <span className="rounded-full bg-amber-100 px-2 py-1 text-xs text-amber-900 dark:bg-amber-950 dark:text-amber-200">{finding.analyst_status}</span>
      </div>
      <details className="mt-3 text-xs">
        <summary className="cursor-pointer font-medium">Source references and caution</summary>
        <p className="my-2 text-slate-600 dark:text-slate-300">{finding.confidence_note}</p>
        <pre className="overflow-auto rounded bg-slate-50 p-2 dark:bg-slate-900">{JSON.stringify(finding.source_refs_json, null, 2)}</pre>
      </details>
      {canReview && (
        <div className="mt-3 flex flex-wrap gap-2">
          {['RELEVANT', 'REQUIRES_VERIFICATION', 'NOT_RELEVANT'].map((status) => (
            <button key={status} className={secondaryButton} onClick={() => void onReview(finding.finding_id, status)}>{status.replaceAll('_', ' ')}</button>
          ))}
        </div>
      )}
    </article>
  );
}

function ReportsPanel({ caseId, canGenerate }: { caseId: string; canGenerate: boolean }) {
  const [reports, setReports] = useState<ReportRecord[]>([]);
  const [reportType, setReportType] = useState<'PDF' | 'XLSX'>('PDF');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  async function reload() {
    try {
      const { data } = await apiClient.get<ReportRecord[]>(`/cases/${caseId}/reports`);
      setReports(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  useEffect(() => { void reload(); }, [caseId]);

  async function generate() {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const { data } = await apiClient.post<ReportRecord & { download_url: string }>(`/cases/${caseId}/reports`, { report_type: reportType });
      setNotice(`Report generated with SHA-256 ${data.report_sha256}.`);
      await reload();
      await download(data.report_id, data.report_type);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setBusy(false);
    }
  }

  async function download(reportId: string, type: string) {
    setError('');
    try {
      const { data } = await apiClient.get<Blob>(`/cases/${caseId}/reports/${reportId}/download`, { responseType: 'blob' });
      const objectUrl = URL.createObjectURL(data);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = `trace-tel-${caseId}-${reportId}.${type.toLowerCase()}`;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (requestError) {
      setError(errorMessage(requestError));
    }
  }

  return (
    <div className="space-y-5">
      {error && <Message>{error}</Message>}
      {notice && <Message kind="info">{notice}</Message>}
      {canGenerate && (
        <div className={`${cardClass} flex flex-wrap items-end gap-3`}>
          <label className="text-sm">Format
            <select className={`${inputClass} mt-1 w-40`} value={reportType} onChange={(event) => setReportType(event.target.value as 'PDF' | 'XLSX')}>
              <option value="PDF">PDF</option><option value="XLSX">Excel workbook</option>
            </select>
          </label>
          <button className={primaryButton} onClick={() => void generate()} disabled={busy}>{busy ? 'Building report…' : 'Generate case report'}</button>
          <p className="basis-full text-xs text-slate-500">Reports include evidence hashes, source-linked finding references, generation metadata and explicit limitations. Downloads are integrity-checked by the server.</p>
        </div>
      )}
      <div className={cardClass}>
        <h2 className="mb-3 font-semibold">Generated reports</h2>
        {reports.length === 0 ? <p className="text-sm text-slate-500">No reports have been generated.</p> : (
          <div className="space-y-3">
            {reports.map((report) => (
              <article key={report.report_id} className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3 last:border-0 dark:border-slate-700">
                <div>
                  <p className="font-medium">{report.report_type} · {new Date(report.generated_at).toLocaleString()}</p>
                  <p className="break-all font-mono text-xs text-slate-500">{report.report_sha256 || 'No artifact hash available'}</p>
                </div>
                <button className={secondaryButton} disabled={!report.report_sha256} onClick={() => void download(report.report_id, report.report_type)}>Download & verify</button>
              </article>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export default function App() {
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [checkingSession, setCheckingSession] = useState(true);
  const [darkMode, setDarkMode] = useState(() => localStorage.getItem('trace-tel-theme') === 'dark');

  useEffect(() => {
    document.documentElement.classList.toggle('dark', darkMode);
    localStorage.setItem('trace-tel-theme', darkMode ? 'dark' : 'light');
  }, [darkMode]);

  useEffect(() => {
    let active = true;
    apiClient.get<UserProfile>('/users/me')
      .then(({ data }) => { if (active) setProfile(data); })
      .catch(() => { if (active) setProfile(null); })
      .finally(() => { if (active) setCheckingSession(false); });
    return () => { active = false; };
  }, []);

  async function logout() {
    try {
      await apiClient.post('/auth/logout');
    } finally {
      setProfile(null);
    }
  }

  if (checkingSession) return <div className="p-8 text-center" role="status">Checking secure session…</div>;
  if (!profile) {
    return (
      <Routes>
        <Route path="*" element={<LoginPage onLogin={setProfile} />} />
      </Routes>
    );
  }

  return (
    <div className="flex min-h-screen flex-col">
      <AppHeader profile={profile} onLogout={() => void logout()} />
      <main className="flex-1">
        <Routes>
          <Route path="/cases" element={<CaseListPage profile={profile} />} />
          <Route path="/cases/:caseId" element={<CaseDetailPage profile={profile} />} />
          <Route path="/" element={<Navigate to="/cases" replace />} />
          <Route path="*" element={<Navigate to="/cases" replace />} />
        </Routes>
      </main>
      <footer className="border-t border-slate-200 px-4 py-3 text-center text-xs text-slate-500 dark:border-slate-700">
        <button className="underline" onClick={() => setDarkMode((value) => !value)}>Toggle {darkMode ? 'light' : 'dark'} theme</button>
        <span className="mx-2">·</span>
        Analytical output is investigative decision support; verify against original evidence.
      </footer>
    </div>
  );
}
