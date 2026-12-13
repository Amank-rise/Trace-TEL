import { useState } from 'react';
import { ChevronUp, Eye, Loader2 } from 'lucide-react';
import { apiClient, errorMessage } from '../lib/api';
import { compactSecondaryButton } from '../lib/ui';

export function EvidenceRowInspector({
  caseId,
  fileId,
  rowNum,
}: {
  caseId: string;
  fileId: string | null;
  rowNum: number | null;
}) {
  const [loading, setLoading] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [row, setRow] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState('');

  async function toggleInspect() {
    if (!fileId || rowNum == null) return;
    if (row) {
      setExpanded((prev) => !prev);
      return;
    }
    setLoading(true);
    setError('');
    try {
      const { data } = await apiClient.get<Record<string, unknown>>(
        `/cases/${caseId}/evidence/${fileId}/row/${rowNum}`,
      );
      setRow(data);
      setExpanded(true);
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="space-y-1">
      <button
        type="button"
        className={compactSecondaryButton}
        disabled={!fileId || rowNum == null || loading}
        onClick={() => void toggleInspect()}
      >
        {loading ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
        ) : expanded ? (
          <ChevronUp className="h-3.5 w-3.5" />
        ) : (
          <Eye className="h-3.5 w-3.5" />
        )}
        {expanded ? `Hide row ${rowNum ?? '—'}` : `Inspect row ${rowNum ?? '—'}`}
      </button>
      {error && <p role="alert" className="max-w-sm text-xs text-rose-500">{error}</p>}
      {expanded && row && (
        <pre className="max-h-48 max-w-xl overflow-auto rounded-md border border-slate-200 bg-slate-50 p-2 text-[11px] dark:border-slate-700 dark:bg-slate-950">
          {JSON.stringify(row, null, 2)}
        </pre>
      )}
    </div>
  );
}
