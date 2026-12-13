import { useEffect } from 'react';
import { createPortal } from 'react-dom';
import { AlertTriangle, CheckCircle2, FileSearch, X } from 'lucide-react';
import type { EvidenceFile, QualityReport } from '../lib/api';
import {
  cardClass,
  compactSecondaryButton,
  subCardClass,
  tableBodyRowClass,
  tableHeadRowClass,
  tableWrapClass,
} from '../lib/ui';

const FLAG_DESCRIPTIONS: Record<string, string> = {
  DUPLICATE_ROW: 'Duplicate rows (excluded so analytics counts are not inflated)',
  MISSING_TIMESTAMP: 'Missing timestamp (cannot be placed on timeline or charts)',
  INVALID_TIMESTAMP: 'Unparseable timestamp format',
  INVALID_MSISDN: 'Phone number failed Indian E.164 normalization',
  MISSING_SUBSCRIBER: 'Missing subscriber / party identifier',
  INVALID_IP_ADDRESS: 'Invalid IPv4/IPv6 address',
  INVALID_PORT: 'Port number outside valid 0–65535 range',
  NEGATIVE_DURATION: 'Negative call duration value',
  MISSING_CELL_ID: 'Missing tower / cell ID',
  UNRESOLVED_COLUMNS: 'Contains columns not mapped to canonical schema',
};

export function QualityReportModal({
  quality,
  file,
  onClose,
}: {
  quality: QualityReport;
  file?: EvidenceFile;
  onClose: () => void;
}) {
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  const total = Math.max(0, quality.total_rows);
  const validPct = total > 0 ? Math.round((quality.valid_rows / total) * 100) : 0;
  const flagEntries = Object.entries(quality.flag_counts || {}).sort((a, b) => b[1] - a[1]);

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/75 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label="Evidence Quality Breakdown"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className={`${cardClass} tt-enter max-h-[88vh] w-full max-w-2xl space-y-4 overflow-y-auto`}>
        <div className="flex items-start justify-between gap-3 border-b border-slate-200 pb-3 dark:border-slate-800">
          <div>
            <div className="flex items-center gap-2 font-semibold">
              <FileSearch className="h-4 w-4 text-cyan-500" />
              <span>File Quality Breakdown</span>
            </div>
            {file && (
              <p className="mt-1 font-mono text-xs text-slate-500">
                {file.original_filename} · {file.dataset_type || 'UNCLASSIFIED'}
              </p>
            )}
          </div>
          <button
            type="button"
            className={compactSecondaryButton}
            onClick={onClose}
            aria-label="Close quality breakdown"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>

        <div className="grid gap-3 sm:grid-cols-4">
          <div className={subCardClass}>
            <div className="text-[11px] font-medium text-slate-500">Total rows</div>
            <div className="mt-1 text-xl font-bold tabular-nums">{quality.total_rows}</div>
          </div>
          <div className={subCardClass}>
            <div className="text-[11px] font-medium text-slate-500">Valid rows</div>
            <div className="mt-1 text-xl font-bold tabular-nums text-emerald-500">
              {quality.valid_rows}{' '}
              <span className="text-xs font-normal text-slate-500">({validPct}%)</span>
            </div>
          </div>
          <div className={subCardClass}>
            <div className="text-[11px] font-medium text-slate-500">Duplicates</div>
            <div className="mt-1 text-xl font-bold tabular-nums text-sky-500">{quality.duplicate_rows}</div>
          </div>
          <div className={subCardClass}>
            <div className="text-[11px] font-medium text-slate-500">Rows with errors</div>
            <div className="mt-1 text-xl font-bold tabular-nums text-amber-500">{quality.error_rows}</div>
          </div>
        </div>

        <div>
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
            Validation Flag Breakdown
          </h3>
          {flagEntries.length === 0 ? (
            <div className="mt-2 flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
              <CheckCircle2 className="h-4 w-4 shrink-0" />
              <span>Zero validation issues or duplicate flags were recorded in this file.</span>
            </div>
          ) : (
            <div className={`mt-2 ${tableWrapClass}`}>
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className={tableHeadRowClass}>
                    <th className="px-3 py-2">Flag</th>
                    <th className="px-3 py-2">Rows</th>
                    <th className="px-3 py-2">Meaning</th>
                  </tr>
                </thead>
                <tbody>
                  {flagEntries.map(([flag, count]) => (
                    <tr key={flag} className={tableBodyRowClass}>
                      <td className="px-3 py-2 font-mono font-semibold text-amber-600 dark:text-amber-400">
                        {flag}
                      </td>
                      <td className="px-3 py-2 font-semibold tabular-nums">{count}</td>
                      <td className="px-3 py-2 text-slate-600 dark:text-slate-300">
                        {FLAG_DESCRIPTIONS[flag] || 'Flagged during row normalization'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {quality.sample_errors && quality.sample_errors.length > 0 && (
          <div>
            <h3 className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wider text-slate-500">
              <AlertTriangle className="h-3.5 w-3.5 text-amber-500" />
              Sample Flagged Rows ({quality.sample_errors.length})
            </h3>
            <div className="mt-2 max-h-48 overflow-auto rounded-lg border border-slate-200 bg-slate-50 p-2.5 font-mono text-[11px] dark:border-slate-800 dark:bg-[#050b16]">
              {quality.sample_errors.map((err, idx) => (
                <div key={idx} className="border-b border-slate-200/70 py-1.5 last:border-0 dark:border-slate-800/70">
                  {JSON.stringify(err)}
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>,
    document.body,
  );
}
