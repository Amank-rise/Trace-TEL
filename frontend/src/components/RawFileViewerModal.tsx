import { useEffect, useState, type FormEvent } from 'react';
import { createPortal } from 'react-dom';
import { ChevronLeft, ChevronRight, Loader2, Search, X } from 'lucide-react';
import {
  apiClient,
  errorMessage,
  type EvidenceFile,
  type RawEvidenceRowsPage,
} from '../lib/api';
import {
  cardClass,
  compactSecondaryButton,
  dangerAlertClass,
  inputClass,
  tableBodyRowClass,
  tableHeadRowClass,
  tableWrapClass,
} from '../lib/ui';

const PAGE_LIMIT = 100;

function displayCell(value: unknown): string {
  if (value == null) return '';
  return typeof value === 'string' ? value : JSON.stringify(value);
}

export function RawFileViewerModal({
  caseId,
  file,
  onClose,
}: {
  caseId: string;
  file: EvidenceFile;
  onClose: () => void;
}) {
  const [page, setPage] = useState(1);
  const [searchInput, setSearchInput] = useState('');
  const [search, setSearch] = useState('');
  const [showNormalized, setShowNormalized] = useState(false);
  const [data, setData] = useState<RawEvidenceRowsPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    apiClient.get<RawEvidenceRowsPage>(
      `/cases/${caseId}/evidence/${file.file_id}/raw-rows`,
      { params: { page, limit: PAGE_LIMIT, ...(search ? { search } : {}) } },
    )
      .then(({ data: result }) => {
        if (active) setData(result);
      })
      .catch((requestError: unknown) => {
        if (active) setError(errorMessage(requestError));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [caseId, file.file_id, page, search]);

  function applySearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPage(1);
    setSearch(searchInput.trim());
  }

  const pageCount = data ? Math.max(1, Math.ceil(data.matched_rows / data.limit)) : 1;

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 p-2 backdrop-blur-sm sm:p-4"
      role="dialog"
      aria-modal="true"
      aria-label="View original evidence file"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section className={`${cardClass} tt-enter flex max-h-[94vh] w-full max-w-[1500px] flex-col gap-4 overflow-hidden p-4 sm:p-5`}>
        <header className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-200 pb-3 dark:border-slate-800">
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-lg font-semibold">Raw Evidence File</h2>
            <p className="mt-1 break-all font-mono text-xs text-slate-500">{data?.file_name ?? file.original_filename}</p>
            <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px]">
              <span className="rounded-full bg-cyan-500/10 px-2.5 py-1 font-mono font-semibold text-cyan-700 dark:text-cyan-300">
                {data?.dataset_type ?? file.dataset_type ?? 'UNCLASSIFIED'}
              </span>
              <span className="rounded-full bg-slate-500/10 px-2.5 py-1 text-slate-600 dark:text-slate-300">
                {data ? `${data.total_rows.toLocaleString()} source rows` : 'Reading row count…'}
              </span>
            </div>
            <p className="mt-2 break-all font-mono text-[10px] text-slate-500">SHA-256 · {data?.sha256_hash ?? file.sha256_hash}</p>
          </div>
          <button type="button" className={compactSecondaryButton} onClick={onClose} aria-label="Close raw file viewer">
            <X className="h-4 w-4" />
          </button>
        </header>

        <div className="flex flex-wrap items-center justify-between gap-3">
          <form onSubmit={applySearch} className="flex min-w-0 flex-1 gap-2 sm:max-w-xl">
            <label className="relative min-w-0 flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-slate-400" />
              <input
                className={`${inputClass} py-2 pl-8 text-xs`}
                type="search"
                placeholder="Search original headers or values…"
                aria-label="Search raw evidence"
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
              />
            </label>
            <button type="submit" className={compactSecondaryButton}>Search</button>
          </form>
          <button
            type="button"
            className={showNormalized ? 'inline-flex items-center gap-2 rounded-md border border-cyan-500 bg-cyan-500/10 px-3 py-2 text-xs font-medium text-cyan-700 dark:text-cyan-300' : compactSecondaryButton}
            aria-pressed={showNormalized}
            onClick={() => setShowNormalized((value) => !value)}
          >
            {showNormalized ? 'Side-by-side: Raw + Normalized' : 'Show normalized values'}
          </button>
        </div>

        {error && <div role="alert" className={dangerAlertClass}>{error}</div>}
        {search && data && (
          <p className="text-xs text-slate-500">
            {data.matched_rows.toLocaleString()} rows match “{search}”.
          </p>
        )}

        <div className={`${tableWrapClass} min-h-0 flex-1`}>
          {loading ? (
            <div className="flex h-40 items-center justify-center gap-2 text-sm text-slate-500">
              <Loader2 className="h-4 w-4 animate-spin" /> Reading original evidence…
            </div>
          ) : data && data.rows.length > 0 ? (
            <table className="w-full min-w-max text-left text-xs">
              <thead className="sticky top-0 z-10">
                <tr className={tableHeadRowClass}>
                  <th className="whitespace-nowrap px-3 py-2.5">Source line #</th>
                  <th className="whitespace-nowrap px-3 py-2.5">Data row #</th>
                  {data.headers.map((header, index) => (
                    <th key={`${header}-${index}`} className="min-w-36 max-w-72 px-3 py-2.5">
                      {header || `Column ${index + 1} (blank header)`}
                    </th>
                  ))}
                  {showNormalized && <th className="min-w-80 px-3 py-2.5">Normalized fields</th>}
                </tr>
              </thead>
              <tbody>
                {data.rows.map((row) => (
                  <tr key={`${row.source_row_num}-${row.source_line_num}`} className={tableBodyRowClass}>
                    <td className="whitespace-nowrap px-3 py-2.5 font-mono font-semibold">{row.source_line_num}</td>
                    <td className="whitespace-nowrap px-3 py-2.5 font-mono text-slate-500">{row.source_row_num}</td>
                    {data.headers.map((header, index) => (
                      <td key={`${header}-${index}`} className="max-w-72 whitespace-pre-wrap break-all px-3 py-2.5 font-mono">
                        {displayCell(row.raw_values[index])}
                      </td>
                    ))}
                    {showNormalized && (
                      <td className="min-w-80 px-3 py-2.5">
                        {row.normalized_values ? (
                          <dl className="grid gap-x-3 gap-y-1 sm:grid-cols-2">
                            {Object.entries(row.normalized_values).map(([field, value]) => (
                              <div key={field} className="min-w-0">
                                <dt className="inline font-semibold text-cyan-700 dark:text-cyan-300">{field}: </dt>
                                <dd className="inline break-all font-mono">{displayCell(value) || '—'}</dd>
                              </div>
                            ))}
                          </dl>
                        ) : (
                          <span className="text-slate-500">No normalized record is available for this row.</span>
                        )}
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <div className="flex min-h-40 items-center justify-center p-6 text-center text-sm text-slate-500">
              {data?.total_rows === 0 ? 'This evidence file contains no data rows.' : 'No rows match the current search.'}
            </div>
          )}
        </div>

        <footer className="flex flex-wrap items-center justify-between gap-3 text-xs text-slate-500">
          <span>
            {data ? `Page ${data.page} of ${pageCount} · ${data.rows.length} rows shown` : 'Source line numbers include any preamble rows.'}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              className={compactSecondaryButton}
              disabled={loading || page <= 1}
              onClick={() => setPage((value) => Math.max(1, value - 1))}
            >
              <ChevronLeft className="h-3.5 w-3.5" /> Previous
            </button>
            <button
              type="button"
              className={compactSecondaryButton}
              disabled={loading || page >= pageCount}
              onClick={() => setPage((value) => Math.min(pageCount, value + 1))}
            >
              Next <ChevronRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </footer>
        <p className="text-[10px] text-slate-500">Read-only view from the immutable vault. Raw values are displayed as received; normalized values are derived and remain linked to their source row.</p>
      </section>
    </div>,
    document.body,
  );
}
