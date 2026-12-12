import { useEffect, useState, type FormEvent } from 'react';
import { Layers3, Loader2, Search } from 'lucide-react';
import {
  apiClient,
  errorMessage,
  type CommonTowerIdentifierResult,
  type EvidenceFile,
} from '../lib/api';
import {
  cardClass,
  dangerAlertClass,
  primaryButton,
  tableBodyRowClass,
  tableHeadRowClass,
  tableWrapClass,
} from '../lib/ui';
import { EvidenceRowInspector } from './EvidenceRowInspector';

export function TowerCommonDumpsPanel({ caseId }: { caseId: string }) {
  const [files, setFiles] = useState<EvidenceFile[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [result, setResult] = useState<CommonTowerIdentifierResult | null>(null);
  const [loadingFiles, setLoadingFiles] = useState(true);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    setFiles([]);
    setSelected([]);
    setResult(null);
    setError('');
    setLoadingFiles(true);
    apiClient.get<EvidenceFile[]>(`/cases/${caseId}/evidence`)
      .then(({ data }) => {
        if (active) setFiles(data.filter((file) => file.dataset_type === 'TOWER'));
      })
      .catch((requestError: unknown) => {
        if (active) setError(errorMessage(requestError));
      })
      .finally(() => {
        if (active) setLoadingFiles(false);
      });
    return () => { active = false; };
  }, [caseId]);

  function toggle(fileId: string) {
    setSelected((current) => current.includes(fileId)
      ? current.filter((value) => value !== fileId)
      : [...current, fileId]);
    setResult(null);
  }

  async function findCommon(event: FormEvent) {
    event.preventDefault();
    setError('');
    setSearching(true);
    setResult(null);
    try {
      if (selected.length < 2) throw new Error('Select at least two tower-dump files.');
      if (selected.length > 20) throw new Error('Select no more than 20 tower-dump files.');
      const params = new URLSearchParams();
      selected.forEach((fileId) => params.append('file_ids', fileId));
      const { data } = await apiClient.get<CommonTowerIdentifierResult>(
        `/cases/${caseId}/analytics/tower/common-identifiers?${params.toString()}`,
      );
      setResult(data);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setSearching(false);
    }
  }

  return (
    <section className={`${cardClass} space-y-4`}>
      <div className="flex items-start gap-2">
        <Layers3 className="mt-0.5 h-4 w-4 text-cyan-500" />
        <div>
          <h2 className="font-semibold">Multi-Dump Common Identifier Finder</h2>
          <p className="mt-1 text-xs text-slate-500">Find MSISDNs and IMEIs present in every selected tower dump.</p>
        </div>
      </div>
      {error && <div role="alert" className={dangerAlertClass}>{error}</div>}
      {loadingFiles ? (
        <p className="flex items-center gap-2 text-sm text-slate-500"><Loader2 className="h-4 w-4 animate-spin" />Loading tower evidence…</p>
      ) : files.length === 0 ? (
        <p className="text-sm text-slate-500">Upload tower-dump evidence to compare files.</p>
      ) : (
        <form onSubmit={(event) => void findCommon(event)} className="space-y-3">
          <div className="grid gap-2 md:grid-cols-2">
            {files.map((file) => (
              <label key={file.file_id} className="flex cursor-pointer items-start gap-2 rounded-lg border border-slate-200 p-3 text-xs dark:border-slate-700">
                <input
                  type="checkbox"
                  checked={selected.includes(file.file_id)}
                  onChange={() => toggle(file.file_id)}
                  className="mt-0.5 accent-cyan-500"
                />
                <span className="min-w-0">
                  <span className="block break-all font-medium">{file.original_filename}</span>
                  <span className="mt-1 block text-slate-500">{file.total_rows ?? 0} rows · {file.file_id.slice(0, 8)}…</span>
                </span>
              </label>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button type="submit" className={primaryButton} disabled={searching || loadingFiles}>
              {searching ? <Loader2 className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
              {searching ? 'Comparing…' : `Find common identifiers (${selected.length} selected)`}
            </button>
            <span className="text-xs text-slate-500">Select 2–20 files. Matches must occur in every selected dump.</span>
          </div>
        </form>
      )}
      {result && (
        <div className="space-y-3">
          <p className="text-xs text-slate-500">
            Common identifiers found: {result.identifiers.length} · Dumps: {result.selected_files.map((file) => file.original_filename).join(', ')}
          </p>
          {result.identifiers.length === 0 ? (
            <p className="text-sm text-slate-500">No common MSISDNs or IMEIs were found across all selected dumps.</p>
          ) : (
            <div className={tableWrapClass}>
              <table className="w-full min-w-[850px] text-left text-sm">
                <thead>
                  <tr className={tableHeadRowClass}>
                    <th className="px-3 py-2.5">Identifier</th>
                    <th className="px-3 py-2.5">Present in</th>
                    <th className="px-3 py-2.5">First observation delta</th>
                    <th className="px-3 py-2.5">Dump timestamps and source rows</th>
                  </tr>
                </thead>
                <tbody>
                  {result.identifiers.map((item) => (
                    <tr key={`${item.identifier_type}-${item.identifier}`} className={tableBodyRowClass}>
                      <td className="px-3 py-2.5">
                        <span className="mr-2 rounded bg-cyan-500/10 px-1.5 py-0.5 font-mono text-[10px]">{item.identifier_type}</span>
                        <span className="font-mono">{item.identifier}</span>
                      </td>
                      <td className="px-3 py-2.5">{item.dump_count} / {result.selected_files.length}</td>
                      <td className="px-3 py-2.5">{item.first_observation_delta_seconds == null ? '—' : `${item.first_observation_delta_seconds}s`}</td>
                      <td className="px-3 py-2.5">
                        <ul className="space-y-2">
                          {item.files.map((file) => (
                            <li key={file.file_id} className="rounded-md bg-slate-100/70 p-2 text-xs dark:bg-slate-900/70">
                              <p className="mb-1 break-all font-medium">{file.original_filename || file.file_id}</p>
                              <p className="mb-1 text-slate-500">{file.first_seen_utc || 'Time unavailable'} → {file.last_seen_utc || 'Time unavailable'} · {file.source_ref_count} rows</p>
                              {file.source_refs.slice(0, 10).map((source, index) => (
                                <div key={`${source.source_row_num}-${index}`} className="mb-1 flex flex-wrap items-center gap-1">
                                  <span className="font-mono">row {source.source_row_num}</span>
                                  <EvidenceRowInspector caseId={caseId} fileId={source.file_id} rowNum={source.source_row_num} />
                                </div>
                              ))}
                              {file.source_ref_count > 10 && <p className="mt-1 text-slate-500">Showing first 10 source rows.</p>}
                            </li>
                          ))}
                        </ul>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <ul className="list-disc space-y-1 pl-5 text-xs text-slate-500">
            {result.limitations.map((item) => <li key={item}>{item}</li>)}
          </ul>
        </div>
      )}
    </section>
  );
}
